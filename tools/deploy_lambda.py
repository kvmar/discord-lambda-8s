"""Deploy the reviewed archive and layer while preserving the function configuration."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from rating.storage import storage_target
from tools.validate_rating_storage import validate_table_description


MANAGED_VARIABLES = ("APP_ID", "PUBLIC_KEY", "BOT_TOKEN", "BOT_ENV", "VENMO_TOKEN",
                     "RATING_TABLE", "RATING_SEASON", "RATING_SOLO_SEASON")

# Settings this release inherits when it publishes a new function version.
# AWS can change status, timestamps, and runtime-version metadata during a write.
INHERITED_SETTINGS = (
    "Runtime", "Architectures", "Handler", "Role", "MemorySize", "Timeout",
    "Description", "PackageType", "VpcConfig", "DeadLetterConfig", "KMSKeyArn",
    "TracingConfig", "FileSystemConfigs", "EphemeralStorage", "LoggingConfig",
)


def merged_variables(configuration, supplied):
    environment = configuration.get("Environment", {})
    if environment.get("Error"):
        raise ValueError("Cannot read the function environment; check Lambda/KMS permissions")
    result = dict(environment.get("Variables", {}))
    for name in MANAGED_VARIABLES:
        if supplied.get(name):
            result[name] = supplied[name]
    for name in ("RATING_SEASON", "RATING_SOLO_SEASON"):
        if name not in result:
            continue  # Preserve the application's defaults, including solo following the team season.
        value = result[name]
        if not value.strip() or value != value.strip() or len(value) > 64 or "#" in value:
            raise ValueError(f"{name} must be 1–64 characters, without # or outer whitespace")
    if result.get("RATING_SYSTEM") not in (None, "", "v2"):
        raise ValueError("Remove the incompatible RATING_SYSTEM setting before deploying")
    return result


def check_rating_storage(variables):
    table_name, sort_key = storage_target(variables)
    response = subprocess.run(
        ["aws", "dynamodb", "describe-table", "--region", "us-east-1",
         "--table-name", table_name, "--output", "json"],
        check=True, stdout=subprocess.PIPE,
    )
    validate_table_description(json.loads(response.stdout), sort_key)
    print(f"Validated {table_name} for ratings (guild_id, {sort_key}).")


def updated_layers(current, published):
    # Replace only this account/region/layer, preserving the order of other layers.
    prefix, version = published.rsplit(":", 1)
    if ":layer:" not in prefix or not version.isdigit():
        raise ValueError("Invalid published layer version ARN")
    layers = []
    replaced = False
    for entry in current:
        arn = entry["Arn"]
        if arn.rsplit(":", 1)[0] == prefix:
            if not replaced:
                layers.append(published)
                replaced = True
        else:
            layers.append(arn)
    if not replaced:
        layers.append(published)
    if len(layers) > 5:
        raise ValueError("Adding the dependency layer would exceed Lambda's five-layer limit")
    return layers


def revision_for_code_upload(before, settled, request):
    """Use a fresh revision only if it still describes the intended release."""
    if settled.get("LastUpdateStatus") != "Successful":
        raise RuntimeError("Lambda configuration changed after the update settled")
    if settled.get("CodeSha256") != before["CodeSha256"]:
        raise RuntimeError("Lambda code changed during deployment; stopping before upload")
    for setting in INHERITED_SETTINGS:
        if settled.get(setting) != before.get(setting):
            raise RuntimeError(f"Lambda {setting} changed during deployment; stopping before upload")
    environment = settled.get("Environment", {})
    if environment.get("Error") or environment.get("Variables", {}) != request["Environment"]["Variables"]:
        raise RuntimeError("Cannot verify the deployed Lambda environment; stopping before upload")
    if [layer["Arn"] for layer in settled.get("Layers", [])] != request["Layers"]:
        raise RuntimeError("Lambda layers differ from the requested release; stopping before upload")
    revision = settled.get("RevisionId")
    if not revision:
        raise RuntimeError("Lambda did not return a revision for the code upload")
    return revision


def aws(*arguments):
    # Configuration may contain secrets. Keep all successful AWS responses off stdout.
    writes_environment = arguments[0] == "update-function-configuration"
    result = subprocess.run(
        ["aws", "lambda", *arguments], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if writes_environment else None,
    )
    if writes_environment and result.returncode:
        raise RuntimeError("Lambda configuration update failed; check revision, permissions and size")
    result.check_returncode()
    return json.loads(result.stdout) if result.stdout.strip() else None


def deploy(function, supplied, layer=None, archive=None):
    if layer is not None and not archive.is_file():
        raise ValueError("Source archive does not exist")
    aws("wait", "function-updated-v2", "--function-name", function)
    current = aws("get-function-configuration", "--function-name", function, "--output", "json")
    variables = merged_variables(current, supplied)
    if current.get("Runtime") != "python3.9" or current.get("Architectures") != ["x86_64"]:
        raise ValueError("The dependency layer build requires a Python 3.9 x86_64 function")
    check_rating_storage(variables)
    if layer is None:
        return  # Read-only preflight, before any deployment job publishes or registers.
    if not current.get("CodeSha256"):
        raise RuntimeError("Cannot verify the current Lambda code hash; stopping before deployment")
    request = dict(FunctionName=function, RevisionId=current["RevisionId"],
                   Environment={"Variables": variables},
                   Layers=updated_layers(current.get("Layers", []), layer))
    # mkstemp inside TemporaryDirectory creates a private file; secrets never enter argv.
    with tempfile.TemporaryDirectory() as directory:
        with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as stream:
            json.dump(request, stream)
        aws("update-function-configuration", "--cli-input-json", "file://" + stream.name,
            "--query", "RevisionId", "--output", "json")
    aws("wait", "function-updated-v2", "--function-name", function)
    settled = aws("get-function-configuration", "--function-name", function, "--output", "json")
    revision = revision_for_code_upload(current, settled, request)
    aws("update-function-code", "--function-name", function, "--revision-id", revision,
        "--zip-file", "fileb://" + str(archive.resolve()), "--publish",
        "--query", "Version", "--output", "json")
    aws("wait", "function-updated-v2", "--function-name", function)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("function")
    parser.add_argument("--layer")
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if bool(args.layer) != bool(args.archive):
        parser.error("--layer and --archive must be used together")
    deploy(args.function, os.environ, args.layer, args.archive)
