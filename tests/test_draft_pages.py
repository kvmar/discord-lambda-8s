from types import SimpleNamespace

from core import ButtonManager, QueueManager


def test_every_candidate_is_pickable_across_valid_discord_pages(
    mocker, mock_interaction, mock_player_dao, queue_record_picking
):
    record = queue_record_picking
    record.queue = [f"p{i}" for i in range(48)]
    record.team_1, record.team_2 = [record.queue[4]], [record.queue[31]]
    record.match_id = "draft-1"
    dao = mocker.patch.object(ButtonManager, "queue_dao")
    dao.get_queue_or_none.return_value = record
    _, rows = QueueManager.update_queue_embed(record)
    seen = []
    for page in range(3):
        assert 1 <= len(rows) <= 5
        assert all(1 <= len(row.components) <= 5 for row in rows)
        buttons = [button for row in rows for button in row.components]
        seen.extend(button["custom_id"].split("#")[1] for button in buttons
                    if button["custom_id"].startswith("player_pick#") and not button["disabled"])
        previous = next(button for button in buttons if button["label"] == "Previous")
        following = next(button for button in buttons if button["label"] == "Next")
        assert previous["disabled"] == (page == 0)
        assert following["disabled"] == (page == 2)
        if not following["disabled"]:
            mock_interaction.custom_id = following["custom_id"]
            ButtonManager.button_flow_tree(mock_interaction)
            reply = mock_interaction.send_followup.call_args.kwargs
            assert reply["ephemeral"]
            rows = reply["components"]

    assert seen == [pid for pid in record.queue if pid not in record.team_1 + record.team_2]
    dao.put_queue.assert_not_called()
    # A saved page from a previous match cannot open the current draft.
    record.match_id = "another-draft"
    ButtonManager.button_flow_tree(mock_interaction)
    assert "components" not in mock_interaction.send_followup.call_args.kwargs


def test_full_waiting_roster_can_be_displayed_within_embed_limit(
    mock_player_dao, queue_record_waiting
):
    record = queue_record_waiting
    record.queue = [str(i) for i in range(180)]
    player = SimpleNamespace(player_name="🎮" * 32, get_rank_emoji=lambda: "🥇", get_streak=lambda: "")
    mock_player_dao.get_player.side_effect = None
    mock_player_dao.get_player.return_value = player

    embeds, _ = QueueManager.update_queue_embed(record)
    description = embeds[0].desc
    assert "180/8" in description and "more" in description
    assert len(description.encode("utf-16-le")) // 2 <= 4096
    assert len(record.queue) == 180
