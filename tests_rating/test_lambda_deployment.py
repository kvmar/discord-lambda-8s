import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import deploy_lambda


LAYER = "arn:aws:lambda:us-east-1:123456789012:layer:deps"
OTHER = "arn:aws:lambda:us-east-1:234567890123:layer:deps:8"
VARS = {"RATING_TABLE": "ratings", "CUSTOM": 'a,b="c"', "BOT_TOKEN": "token,with=punctuation"}


def configuration():
    return {"RevisionId": "before", "Runtime": "python3.9", "Architectures": ["x86_64"],
            "Environment": {"Variables": dict(VARS)}, "Layers": [{"Arn": OTHER}, {"Arn": LAYER + ":2"}]}


class DeploymentTest(unittest.TestCase):
    def test_overrides_and_defaults_preserve_unrelated_configuration(self):
        current = configuration()
        current["Environment"]["Variables"]["RATING_SOLO_SEASON"] = "existing"
        merged = deploy_lambda.merged_variables(current, {"RATING_SEASON": "new", "RATING_SOLO_SEASON": "",
                                                          "BOT_TOKEN": "", "UNRELATED": "runner-only"})
        self.assertEqual(merged, dict(VARS, RATING_SEASON="new", RATING_SOLO_SEASON="existing"))
        self.assertEqual(deploy_lambda.merged_variables(configuration(), {}), VARS)

    def test_refuses_hidden_configuration_and_invalid_seasons_before_writes(self):
        with self.assertRaises(ValueError):
            deploy_lambda.merged_variables({"Environment": {"Error": {"ErrorCode": "AccessDenied"}}}, VARS)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "source.zip"
            archive.touch()
            for name in ("RATING_SEASON", "RATING_SOLO_SEASON"):
                for value in ("invalid#key", "a" * 65, "  ", " leading"):
                    with self.subTest(name=name, value=value), patch.object(
                        deploy_lambda, "aws", side_effect=[None, configuration()]
                    ) as cli:
                        with self.assertRaisesRegex(ValueError, name):
                            deploy_lambda.deploy("bot", {name: value}, LAYER + ":3", archive)
                        self.assertEqual([c.args[0] for c in cli.call_args_list], ["wait", "get-function-configuration"])

    def test_layer_replacement_preserves_order_and_limit(self):
        last = "arn:aws:lambda:us-east-1:123456789012:layer:last:4"
        old = [{"Arn": arn} for arn in [OTHER, LAYER + ":2", last]]
        self.assertEqual(deploy_lambda.updated_layers(old, LAYER + ":3"), [OTHER, LAYER + ":3", last])
        self.assertEqual(deploy_lambda.updated_layers([], LAYER + ":1"), [LAYER + ":1"])
        with self.assertRaisesRegex(ValueError, "five-layer"):
            deploy_lambda.updated_layers([{"Arn": last}] * 5, LAYER + ":3")

    def test_read_only_preflight_checks_target_build(self):
        with patch.object(deploy_lambda, "aws", side_effect=[None, configuration()]) as cli, \
                patch.object(deploy_lambda, "check_rating_storage") as storage:
            deploy_lambda.deploy("bot", {})
            self.assertEqual([c.args[0] for c in cli.call_args_list], ["wait", "get-function-configuration"])
            storage.assert_called_once_with(VARS)
        for field, unsupported in (("Architectures", ["arm64"]), ("Runtime", "python3.12")):
            with self.subTest(field=field), patch.object(deploy_lambda, "aws", side_effect=[
                None, dict(configuration(), **{field: unsupported})
            ]):
                with self.assertRaisesRegex(ValueError, "Python 3.9 x86_64"):
                    deploy_lambda.deploy("bot", {})

    def test_preflight_validates_the_table_runtime_will_use(self):
        cases = [
            ({}, {"BOT_ENV": "DEV"}, "QueueTable", "queue_id"),
            ({}, {"BOT_ENV": "PROD"}, "QueueTableProd", "queue_id"),
            (VARS, {"BOT_ENV": "PROD", "RATING_TABLE": ""}, "ratings", "record_id"),
            (VARS, {"RATING_TABLE": "override"}, "override", "record_id"),
        ]
        for live, settings, name, key in cases:
            response = {"Table": {"TableStatus": "ACTIVE", "KeySchema": [
                {"AttributeName": "guild_id", "KeyType": "HASH"},
                {"AttributeName": key, "KeyType": "RANGE"}],
                "AttributeDefinitions": [{"AttributeName": k, "AttributeType": "S"} for k in ("guild_id", key)]}}
            current = dict(configuration(), Environment={"Variables": live})
            with self.subTest(table=name), patch.object(deploy_lambda, "aws", side_effect=[None, current]), \
                    patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(response).encode())) as describe:
                deploy_lambda.deploy("bot", settings)
                args = describe.call_args.args[0]
                self.assertEqual(args[:3], ["aws", "dynamodb", "describe-table"])
                self.assertEqual(args[args.index("--table-name") + 1], name)

    def test_wrong_shared_key_aborts_before_upload(self):
        current = dict(configuration(), Environment={"Variables": {"BOT_ENV": "PROD"}})
        response = {"Table": {"TableStatus": "ACTIVE", "KeySchema": [
            {"AttributeName": "guild_id", "KeyType": "HASH"}, {"AttributeName": "record_id", "KeyType": "RANGE"}]}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(deploy_lambda, "aws", side_effect=[None, current]) as cli, \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(response).encode())):
            archive = Path(tmp) / "source.zip"
            archive.touch()
            with self.assertRaisesRegex(ValueError, "queue_id"):
                deploy_lambda.deploy("bot", {}, LAYER + ":3", archive)
            self.assertEqual([c.args[0] for c in cli.call_args_list], ["wait", "get-function-configuration"])

    def test_configuration_published_before_code_with_revision_guards(self):
        calls = []
        request_paths = []

        def cli(*args):
            calls.append(args)
            if args[0] == "get-function-configuration":
                return configuration()
            if args[0] == "update-function-configuration":
                path = Path(args[args.index("--cli-input-json") + 1][len("file://"):])
                request_paths.append(path)
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(payload, {
                    "FunctionName": "bot", "RevisionId": "before",
                    "Layers": [OTHER, LAYER + ":3"],
                    "Environment": {"Variables": dict(VARS, RATING_SOLO_SEASON="solo-A")},
                })
                return "after"

        with tempfile.TemporaryDirectory() as tmp, patch.object(deploy_lambda, "aws", side_effect=cli), \
                patch.object(deploy_lambda, "check_rating_storage") as storage:
            archive = Path(tmp) / "source.zip"
            archive.touch()
            deploy_lambda.deploy("bot", {"RATING_SOLO_SEASON": "solo-A"}, LAYER + ":3", archive)
            storage.assert_called_once_with(dict(VARS, RATING_SOLO_SEASON="solo-A"))
            self.assertEqual([args[0] for args in calls], [
                "wait", "get-function-configuration", "update-function-configuration",
                "wait", "update-function-code", "wait",
            ])
            update = calls[4]
            self.assertEqual(update[update.index("--revision-id") + 1], "after")
            self.assertEqual(update[update.index("--zip-file") + 1], "fileb://" + str(archive.resolve()))
            self.assertIn("--publish", update)
            self.assertNotIn(VARS["BOT_TOKEN"], repr(calls))
            self.assertFalse(request_paths[0].exists())

    def test_config_error_suppresses_cli_payload(self):
        result = subprocess.CompletedProcess([], 1, b"", VARS["BOT_TOKEN"].encode())
        with patch.object(subprocess, "run", return_value=result) as run:
            with self.assertRaisesRegex(RuntimeError, "configuration update failed") as caught:
                deploy_lambda.aws("update-function-configuration")
            self.assertNotIn(VARS["BOT_TOKEN"], str(caught.exception))
            self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)
