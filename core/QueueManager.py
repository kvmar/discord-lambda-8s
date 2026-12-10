from __future__ import annotations

from datetime import datetime

from core import LeaderboardManager
from core.MapHosts import assign_map_hosts, format_maps
from dao.PlayerDao import PlayerDao, PlayerRecord
from dao.QueueDao import QueueDao, QueueRecord
from discord_lambda import Embedding, Interaction
from discord_lambda import Components
import random
import uuid
from rating import enabled as rating_v2_enabled

from trueskillapi import TrueSkillAccessor
from more_itertools import set_partitions

join_queue_custom_id = "join_queue"
leave_queue_custom_id = "leave_queue"
join_waitlist_custom_id = "join_waitlist"
leave_waitlist_custom_id = "leave_waitlist"
start_queue_custom_id = "start_queue"
auto_pick_custom_id = "auto_pick"
player_pick_custom_id = "player_pick"
draft_page_custom_id = "draft_page"
cancel_match_custom_id = "cancel_match"
team_1_won_custom_id = "team_1_won"
team_2_won_custom_id = "team_2_won"
team_queue_join_custom_id = "team_queue_join"
team_queue_leave_custom_id = "team_queue_leave"
team_queue_start_custom_id = "team_queue_start"

MAX_QUEUE_SIZE = 8


queue_dao = QueueDao()
player_dao = PlayerDao()
ts = TrueSkillAccessor()

def create_queue_resources(guild_id: str, queue_name: str):

    response = queue_dao.get_queue(guild_id=guild_id, queue_id=queue_name)
    embed = Embedding(title=f"🎮 Queue {queue_name}",
                      desc=f"Players: {len(response.queue)}/8",
                      color=0x7c3aed)

    print(f'Queue record: {response} for guild_id: {guild_id}')

    component = Components()
    component.add_button("Join queue", f"join_queue_custom_id#{queue_name}", False, 1)
    component.add_button("Leave queue", f"leave_queue_custom_id#{queue_name}", False, 4)
    component.add_button("Start queue", f"start_queue_custom_id#{queue_name}", True, 3)
    component.add_button("Auto pick", f"auto_pick_custom_id#{queue_name}", True, 3)
    component.add_button("Start Bracket", f"start_bracket#{queue_name}", True, 3)

    response.clear_queue()

    queue_dao.put_queue(response)

    return embed, component


def add_player(inter: Interaction, queue_id: str):
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    if rating_v2_enabled() and (response.team_1 or response.team_2):
        return None

    curr_time = int(datetime.utcnow().timestamp())
    if curr_time > response.expiry and len(response.team_1) == 0 and len(response.team_2) == 0:
        print("Resetting queue after 10 mins")
        response.clear_queue(reset_expiry=False)

    if inter.user_id not in response.queue:
        response.queue.append(inter.user_id)

    resp = queue_dao.put_queue(response)

    player_data = player_dao.get_player(guild_id=inter.guild_id, player_id=inter.user_id)

    if player_data is None:
        player_dao.put_player(PlayerRecord(guild_id=inter.guild_id, player_id=inter.user_id, player_name=inter.username))

    if resp is not None:
        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component

    return None

def remove_player(inter: Interaction, queue_id: str):
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    if rating_v2_enabled() and (response.team_1 or response.team_2):
        return None

    if inter.user_id in response.queue:
        response.queue.remove(inter.user_id)

    resp = queue_dao.put_queue(response)

    if resp is not None:
        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None

def add_waitlist_player(inter: Interaction, queue_id: str):
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)

    # Only allow joining waitlist if game is in Match Ready state (both teams have 4 players)
    if not (len(response.team_1) == 4 and len(response.team_2) == 4):
        print("Cannot join waitlist: game not in Match Ready state")
        return None

    # Enforce waitlist capacity and deduplication
    if len(response.waitlist) >= MAX_QUEUE_SIZE:
        print(f"Waitlist full ({MAX_QUEUE_SIZE} players)")
        return None

    if inter.user_id in response.waitlist:
        print(f"Player {inter.user_id} already in waitlist")
        return None

    # Register player if not already registered
    player_data = player_dao.get_player(guild_id=inter.guild_id, player_id=inter.user_id)
    if player_data is None:
        player_dao.put_player(PlayerRecord(guild_id=inter.guild_id, player_id=inter.user_id, player_name=inter.username))

    response.waitlist.append(inter.user_id)
    resp = queue_dao.put_queue(response)

    if resp is not None:
        (embed, component) = update_queue_embed(response)
        print(f'Pre-queue record: {response} for guild_id: {inter.guild_id}')
        return embed, component

    return None

def remove_waitlist_player(inter: Interaction, queue_id: str):
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)

    if inter.user_id in response.waitlist:
        response.waitlist.remove(inter.user_id)

    resp = queue_dao.put_queue(response)

    if resp is not None:
        (embed, component) = update_queue_embed(response)
        print(f'Pre-queue record: {response} for guild_id: {inter.guild_id}')
        return embed, component

    return None

def find_diff(tuple):
    sum_team_1 = 0
    idx = 0
    for i in tuple[0]:
        if idx < 4:
            sum_team_1 = sum_team_1 + i.get_rating()
            idx = idx + 1

    idx = 0
    sum_team_2 = 0
    for i in tuple[1]:
        if idx < 4:
            sum_team_2 = sum_team_2 + i.get_rating()
            idx = idx + 1
    return abs(sum_team_1 - sum_team_2)


def use_average_sr(response: QueueRecord):
    if rating_v2_enabled():
        from dao.RatingDao import RatingDao
        state, _ = RatingDao().load(response.guild_id)
        teams = state.balanced_teams(list(response.queue))
        return [[player_dao.get_player(response.guild_id,p) for p in team] for team in teams]
    player_list = list()
    for player in response.queue:
        player_data = player_dao.get_player(response.guild_id, player)
        player_list.append(player_data)

    min_diff = 100000
    teams = None
    l = list(set_partitions(player_list, 2))
    for i in l:
        if len(i[0]) >= 4 and len(i[1]) >= 4:
            diff = find_diff(i)
            if diff < min_diff:
                print("Valid team" + str(i))
                print(str(diff))
                min_diff = diff
                teams = i
    print("MinDiff found: " + str(min_diff))
    return teams



def findMinSRDiff(queue: QueueRecord):
    if rating_v2_enabled():
        from dao.RatingDao import RatingDao
        state, _ = RatingDao().load(queue.guild_id)
        return state.captains(list(queue.queue))
    player_list = list()
    for user in queue.queue:
        player = player_dao.get_player(guild_id=queue.guild_id, player_id=user)
        player_list.append(player)

    player_list_sorted = sorted(player_list, key= lambda x: x.get_rating())
    diff = 10**20

    caps = list()
    for i in range(len(player_list)-1):
        if player_list_sorted[i+1].get_rating() - player_list_sorted[i].get_rating() < diff:
            diff = player_list_sorted[i+1].get_rating() - player_list_sorted[i].get_rating()
            caps = list()
            caps.append(player_list_sorted[i+1].player_id)
            caps.append(player_list_sorted[i].player_id)
    random.shuffle(caps)
    return caps


def promote_waitlist(record: QueueRecord):
    """Promote waitlist members to active queue when game ends.

    Must be called after clear_queue() and before put_queue() to ensure
    waitlist members are available as the next active queue.
    """
    # Move waitlist members to active queue (capped at MAX_QUEUE_SIZE)
    record.queue = list(record.waitlist)[:MAX_QUEUE_SIZE]
    # Clear waitlist after promotion
    record.waitlist = list()
    print(f"Promoted waitlist to active queue: {len(record.queue)} players")


def start_match(inter: Interaction, queue_id: str, autopick: bool):
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    pool_size = len(response.queue)
    if response.team_1 or response.team_2 or len(set(response.queue)) != pool_size:
        return None
    if pool_size < 8 or (autopick and pool_size != 8):
        return None
    if inter.user_id not in response.queue:
        return None
    response.match_id = str(uuid.uuid4())
    response.draft_mode = "auto" if autopick else "captains"

    # Preserve all players for picking phase
    all_players = response.queue.copy()

    if autopick:
        teams = use_average_sr(response)
        idx = 0
        for i in teams[0]:
            if idx < 4:
                response.team_1.append(i.player_id)
                idx = idx + 1

        idx = 0
        for i in teams[1]:
            if idx < 4:
                response.team_2.append(i.player_id)
                idx = idx + 1
        # Auto-pick: clear queue since all players are assigned
        response.queue = list()
    else:
        caps = findMinSRDiff(response)
        response.team_1 = list()
        response.team_2 = list()
        response.team_1.append(caps[0])
        response.team_2.append(caps[1])
        # Manual pick: keep all players in queue for picking phase
        response.queue = all_players

    response.maps = list()
    map_picks = get_maps(queue_record=response)
    response.maps.append(map_picks[0])
    response.maps.append(map_picks[1])
    response.maps.append(map_picks[2])
    if pool_size == 8:
        assign_map_hosts(response)
    else:
        # Wait for the final pick so a player sitting out cannot be assigned to host.
        response.map_hosts = []

    resp = queue_dao.put_queue(response, finalize_draft=autopick)

    if resp is not None:
        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None

def send_match_found_dms(inter: Interaction, record: QueueRecord) -> None:
    maps_str = format_maps(record)
    embed = Embedding(
        title="⚔️ Match Found!",
        desc=f"A match has started in **{record.queue_id}**. Captains are picking teams!",
        color=0x00C853
    )
    embed.add_field("Maps", maps_str, inline=False)
    for player_id in record.queue:
        inter.send_dm(user_id=player_id, embeds=[embed])

def get_maps(queue_record: QueueRecord):
    if "Variant" in queue_record.queue_id:
        variant_maps = ["Skidrow SND", "Invasion SND", "Terminal SND", "Highrise SND", "Karachi SND"]
        hp_maps = random.sample(queue_record.map_set, 2)
        variant_maps = random.sample(variant_maps, 2)
        variant_map_set = hp_maps + variant_maps
        map_picks = random.sample(variant_map_set, 3)
        return map_picks
    map_picks = random.sample(queue_record.map_set, 3)
    return map_picks
        



def build_team_match_ready_embed(record: QueueRecord):
    """Match Ready view for a premade team match. Members are shown as mentions
    (team players may not have a solo PlayerRecord), with team names + ratings
    pulled from the TeamRecords."""
    from dao.TeamDao import TeamDao
    team_dao = TeamDao()
    t1 = team_dao.get_team(record.guild_id, record.team_1_id)
    t2 = team_dao.get_team(record.guild_id, record.team_2_id)

    t1_name = t1.team_name if t1 else "Team 1"
    t2_name = t2.team_name if t2 else "Team 2"
    t1_sr = f" • SR {int(t1.get_effective_sr())}" if (t1 and t1.is_ranked()) else ""
    t2_sr = f" • SR {int(t2.get_effective_sr())}" if (t2 and t2.is_ranked()) else ""

    team1_str = f"🔵 **{t1_name}**{t1_sr}\n"
    for user in record.team_1:
        team1_str += f"• <@{user}>\n"

    team2_str = f"🔴 **{t2_name}**{t2_sr}\n"
    for user in record.team_2:
        team2_str += f"• <@{user}>\n"

    map_str = f"🗺️ Maps\n{format_maps(record)}\n"

    embed = Embedding(
        f"⚔️ Team Match Ready - {t1_name} vs {t2_name}",
        f"{team1_str}\n{team2_str}\n{map_str}",
        color=0x7c3aed,
    )

    component = Components()
    component.add_button(f"{t1_name} Won - {len(record.team1_votes)}", result_button_id("team_1_won_custom_id",record), False, 1)
    component.add_button(f"{t2_name} Won - {len(record.team2_votes)}", result_button_id("team_2_won_custom_id",record), False, 2)
    component.add_button(f"Cancel Match - {len(record.cancel_votes)}", result_button_id("cancel_match_custom_id",record), False, 4)

    return [embed], [component]


def team_1_won(inter: Interaction, queue_id: str):
    if rating_v2_enabled():
        from core.RatingService import vote_result
        return vote_result(inter,queue_id,"A",queue_dao)
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    if inter.user_id not in response.team_1 and inter.user_id not in response.team_2:
        return None

    if inter.user_id not in response.team1_votes:
        response.team1_votes.append(inter.user_id)

    if inter.user_id in response.team2_votes:
        response.team2_votes.remove(inter.user_id)

    if inter.user_id in response.cancel_votes:
        response.cancel_votes.remove(inter.user_id)

    resp = queue_dao.put_queue(response)

    if resp is not None:
        threshold_met = (len(response.team1_votes) == 5 or
                         (getattr(response, "is_team_queue", False) and
                          _both_captains_voted(response, response.team1_votes)))
        if threshold_met:
            print(f"Posting team 1 win: {response.team_1} and team 2 lose: {response.team_2}")
            response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
            if getattr(response, "is_team_queue", False):
                return _complete_team_match_result(inter, response, win_team_id=response.team_1_id, lose_team_id=response.team_2_id)
            team1 = response.team_1
            team2 = response.team_2
            response.clear_queue(reset_expiry=False)
            promote_waitlist(response)
            resp = queue_dao.put_queue(response)
            if resp is None:
                return None
            ts.post_match(win_team=team1, lose_team=team2, guild_id=inter.guild_id)

            inter.send_message(channel_id=response.result_channel_id, embeds=[generate_match_done_embed(team1=team1, team2=team2, guild_id=inter.guild_id, queue_record=response)])
            LeaderboardManager.post_leaderboard(queue_record=response, inter=inter)
            if resp is None:
                return None

        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None


def _both_captains_voted(response: QueueRecord, vote_list: list) -> bool:
    """Return True if both team captains appear in vote_list."""
    from dao.TeamDao import TeamDao
    team_dao = TeamDao()
    t1 = team_dao.get_team(response.guild_id, response.team_1_id)
    t2 = team_dao.get_team(response.guild_id, response.team_2_id)
    if t1 is None or t2 is None:
        return False
    return t1.captain_id in vote_list and t2.captain_id in vote_list


def _complete_team_match_result(inter: Interaction, response: QueueRecord, win_team_id: str, lose_team_id: str):
    """Finish a team-queue match: update team ratings, post the result to the
    results channel, return both teams to idle, and clear the match record.

    The live Match Ready (lobby) message is deleted — the result already lands
    in the results channel, so the lobby message just disappears. Returns None
    so the caller skips any further edit of the (now-deleted) message."""
    import core.TeamManager as TeamManager
    from core import TeamLeaderboardManager
    ts.post_team_match(win_team_id=win_team_id, lose_team_id=lose_team_id, guild_id=inter.guild_id)
    done_embed = TeamManager.generate_team_match_done_embed(win_team_id, lose_team_id, inter.guild_id)
    inter.send_message(channel_id=response.result_channel_id, embeds=[done_embed])
    TeamManager.complete_team_match(inter.guild_id, win_team_id, lose_team_id)
    # Delete the lobby message wherever it was posted.
    for channel_id, message_id in response.channel_config.items():
        inter.delete_message(message_id=message_id, channel_id=channel_id)
    response.clear_queue(reset_expiry=False)
    queue_dao.put_queue(response)
    TeamLeaderboardManager.post_team_leaderboard(inter.guild_id, inter)
    return None


def team_2_won(inter: Interaction, queue_id: str):
    if rating_v2_enabled():
        from core.RatingService import vote_result
        return vote_result(inter,queue_id,"B",queue_dao)
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    if inter.user_id not in response.team_1 and inter.user_id not in response.team_2:
        return None

    if inter.user_id not in response.team2_votes:
        response.team2_votes.append(inter.user_id)

    if inter.user_id in response.team1_votes:
        response.team1_votes.remove(inter.user_id)

    if inter.user_id in response.cancel_votes:
        response.cancel_votes.remove(inter.user_id)

    resp = queue_dao.put_queue(response)

    if resp is not None:
        threshold_met = (len(response.team2_votes) == 5 or
                         (getattr(response, "is_team_queue", False) and
                          _both_captains_voted(response, response.team2_votes)))
        if threshold_met:
            print(f"Posting team 1 lose: {response.team_1} and team 2 win: {response.team_2}")
            response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
            if getattr(response, "is_team_queue", False):
                return _complete_team_match_result(inter, response, win_team_id=response.team_2_id, lose_team_id=response.team_1_id)
            team1 = response.team_1
            team2 = response.team_2
            response.clear_queue(reset_expiry=False)
            promote_waitlist(response)
            resp = queue_dao.put_queue(response)
            if resp is None:
                return None
            ts.post_match(win_team=team2, lose_team=team1, guild_id=inter.guild_id)

            inter.send_message(channel_id=response.result_channel_id, embeds=[generate_match_done_embed(team1=team1, team2=team2, guild_id=inter.guild_id, queue_record=response)])
            LeaderboardManager.post_leaderboard(queue_record=response, inter=inter)
            if resp is None:
                return None

        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None


def generate_match_done_embed(team1, team2, guild_id, queue_record: QueueRecord, receipt=None):
    sections = []
    for title, team in (("🔵 Team 1", team1), ("🔴 Team 2", team2)):
        lines = [title]
        for user in team:
            player = player_dao.get_player(guild_id=guild_id, player_id=user)
            if receipt is not None:
                result = receipt["player_results"][user]
                if player is None:
                    lines.append(f"<@{user}> {result['sr']} ({int(result['delta']):+d})")
                    continue
                # A second concurrent match must not change the original result card.
                player.rating_v2 = dict(result, delta=int(result["delta"]))
            lines.append(f"{player.get_rank_emoji()}{player.player_name}{player.get_streak()} "
                         f"{int(player.get_effective_sr())} ({player.get_public_delta()})")
        sections.append("\n".join(lines))
    embed = Embedding(
        f"✅ Match Completed - {queue_record.queue_id}",
        "\n\n".join(sections),
        color=0x7c3aed,
    )
    if receipt is not None:
        winning_side = 1 if set(team1) == set(receipt["winners"]) else 2
        probability = float(receipt["predicted_winner_probability"])
        timing = "Pregame win chance" if receipt.get("prediction_source") == "draft" else "Win chance at scoring"
        embed.set_footer(text=f"Team {winning_side} won • {timing} {probability:.1%}")
    return embed

def cancel_match(inter: Interaction, queue_id: str):
    if rating_v2_enabled():
        from core.RatingService import cancel_vote
        return cancel_vote(inter,queue_id,queue_dao)
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)

    is_match_ready = len(response.team_1) == 4 and len(response.team_2) == 4

    if is_match_ready:
        if inter.user_id not in response.team_1 and inter.user_id not in response.team_2:
            return None
    else:
        # Pick phase: only players in the queue can cancel
        if inter.user_id not in response.queue + response.team_1 + response.team_2:
            return None

    if inter.user_id not in response.cancel_votes:
        response.cancel_votes.append(inter.user_id)

    if inter.user_id in response.team1_votes:
        response.team1_votes.remove(inter.user_id)

    if inter.user_id in response.team2_votes:
        response.team2_votes.remove(inter.user_id)

    resp = queue_dao.put_queue(response)

    if resp is not None:
        # Match ready: 5 votes (half + 1); pick phase: half the queue size
        if is_match_ready:
            cancel_threshold = 5
        else:
            cancel_threshold = len(response.queue) // 2
        captain_override = (is_match_ready and
                            getattr(response, "is_team_queue", False) and
                            _both_captains_voted(response, response.cancel_votes))
        if len(response.cancel_votes) >= cancel_threshold or captain_override:
            response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
            if getattr(response, "is_team_queue", False):
                import core.TeamManager as TeamManager
                TeamManager.cancel_team_match(inter.guild_id, response.team_1_id, response.team_2_id)
                # Match ended → the lobby message just disappears (no result post).
                for channel_id, message_id in response.channel_config.items():
                    inter.delete_message(message_id=message_id, channel_id=channel_id)
                response.clear_queue(reset_expiry=False)
                queue_dao.put_queue(response)
                return None
            response.clear_queue(reset_expiry=False)
            promote_waitlist(response)
            resp = queue_dao.put_queue(response)
            if resp is None:
                return None

        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None


def player_pick(inter: Interaction, queue_id: str):
    player_id_inter = inter.user_id
    response = queue_dao.get_queue(guild_id=inter.guild_id, queue_id=queue_id)
    if rating_v2_enabled() and response.match_id != inter.custom_id.split("#")[-1]:
        return None
    if not response.team_1 or not response.team_2:
        return None
    if len(response.team_1) == 4 and len(response.team_2) == 4:
        return None

    team1_pick = True
    player_pick = response.team_1[0]
    if len(response.team_1) + len(response.team_2) in (3, 4, 7):
        player_pick = response.team_2[0]
        team1_pick = False

    if player_pick != str(player_id_inter):
        return None

    player = inter.custom_id.split("#")[1]
    if player not in response.queue or player in response.team_1 + response.team_2:
        return None
    print(f'Picked player {player}')

    if team1_pick:
        response.team_1.append(player)
    else:
        response.team_2.append(player)

    if len(response.team_1) == 4 and len(response.team_2) == 4 and len(response.queue) > 8:
        playing = set(response.team_1 + response.team_2)
        response.queue = []
        response.cancel_votes = [voter for voter in response.cancel_votes if voter in playing]
        assign_map_hosts(response)

    resp = queue_dao.put_queue(response, finalize_draft=True)

    if resp is not None:

        (embed, component) = update_queue_embed(response)

        print(f'Queue record: {response} for guild_id: {inter.guild_id}')

        return embed, component
    return None


def update_queue_embed(record: QueueRecord, draft_page: int = 0) -> ([Embedding], [Components]):
    if getattr(record, "is_team_queue", False) and len(record.team_1) == 0:
        import core.TeamManager as TeamManager
        return TeamManager.build_team_pool_embed(record.guild_id, record.queue_id)
    if len(record.team_1) == 0 or len(record.team_2) == 0:
        # Bracket-in-progress: queue was consumed by a tournament; show status.
        if getattr(record, "is_bracket", False) and getattr(record, "tournament_id", None):
            tid = record.tournament_id
            embed = Embedding(
                title=f"🏆 Bracket in Progress — {record.queue_id}",
                desc=(
                    f"A double-elimination tournament is running.\n"
                    f"Tournament ID: `{tid}`\n\n"
                    f"Match results are being posted to the results channel.\n"
                    f"Join the queue to be ready for the next bracket!"
                ),
                color=0xFFD700,
            )
            component = Components()
            component.add_button("Join queue", f"join_queue_custom_id#{record.queue_id}", False, 1)
            component.add_button("Leave queue", f"leave_queue_custom_id#{record.queue_id}", False, 4)
            component.add_button("Start queue", f"start_queue_custom_id#{record.queue_id}", True, 3)
            component.add_button("Auto pick", f"auto_pick_custom_id#{record.queue_id}", True, 3)
            component.add_button("Start Bracket", f"start_bracket#{record.queue_id}", True, 3)
            return [embed], [component]

        queue_str = ""
        for index, user in enumerate(record.queue):
            player_data = player_dao.get_player(record.guild_id, user)
            line = f"{player_data.get_rank_emoji()}{player_data.player_name}{player_data.get_streak()}\n"
            # Leave room in the 4,096-character embed for the count and links.
            if len((queue_str + line).encode("utf-16-le")) // 2 > 3800:
                queue_str += f"… and {len(record.queue) - index} more\n"
                break
            queue_str += line
        leaderboard_str = f"📊 Use /leaderboard • [Results](https://discord.com/channels/{record.guild_id}/{record.result_channel_id})"
        embed = Embedding(
            title=f"🎮 Queue {record.queue_id}",
            desc=f'Players: {len(record.queue)}/8\n\n{queue_str}\n\n{leaderboard_str}',
            color=0x7c3aed,
        )

        component = Components()
        component.add_button("Join queue", f"join_queue_custom_id#{record.queue_id}", False, 1)
        component.add_button("Leave queue", f"leave_queue_custom_id#{record.queue_id}", False, 4)

        pool_size = len(record.queue)
        component.add_button("Start queue", f"start_queue_custom_id#{record.queue_id}", pool_size < 8, 3)
        component.add_button("Auto pick", f"auto_pick_custom_id#{record.queue_id}", pool_size != 8, 3)
        component.add_button("Start Bracket", f"start_bracket#{record.queue_id}", pool_size < 8, 3)

        return [embed], [component]
    elif len(record.team_1) != 4 or len(record.team_2) != 4:
        whose_pick = ""
        if len(record.team_1) + len(record.team_2) in (2, 5, 6):
            player_data = player_dao.get_player(record.guild_id, record.team_1[0])
            whose_pick = f"⏳ {player_data.player_name}, pick your player!"
        if len(record.team_1) + len(record.team_2) in (3, 4, 7):
            player_data = player_dao.get_player(record.guild_id, record.team_2[0])
            whose_pick = f"⏳ {player_data.player_name}, pick your player!"
        team1_str = "🔵 Team 1\n"
        for user in record.team_1:
            player_data = player_dao.get_player(record.guild_id, user)
            team1_str = team1_str + f"• {player_data.player_name}\n"

        team2_str = "🔴 Team 2\n"
        for user in record.team_2:
            player_data = player_dao.get_player(record.guild_id, user)
            team2_str = team2_str + f"• {player_data.player_name}\n"

        embed = Embedding(
            f"🎮 Picking - {record.queue_id}",
            f"{whose_pick}\n\n{team1_str}\n{team2_str}\n🗺️ Maps\n{format_maps(record)}",
            color=0x7c3aed,
        )

        components = get_player_pick_btns(record, draft_page)
        return [embed], components
    elif len(record.team_1) == 4 and len(record.team_2) == 4:
        if getattr(record, "is_team_queue", False):
            return build_team_match_ready_embed(record)

        team1_str = f"🔵 [Team 1](https://discord.com/channels/{record.guild_id}/{record.team_1_channel_id})\n"
        for user in record.team_1:
            player_data = player_dao.get_player(record.guild_id, user)
            team1_str = team1_str + str(player_data.get_rank_emoji()) + player_data.player_name + str(player_data.get_streak()) + " • " + str(int(player_data.get_effective_sr())) + "\n"

        team2_str = f"🔴 [Team 2](https://discord.com/channels/{record.guild_id}/{record.team_2_channel_id})\n"
        for user in record.team_2:
            player_data = player_dao.get_player(record.guild_id, user)
            team2_str = team2_str + str(player_data.get_rank_emoji()) + player_data.player_name + str(player_data.get_streak()) + " • " + str(int(player_data.get_effective_sr())) + "\n"

        map_str = f"🗺️ Maps\n{format_maps(record)}\n"

        # Build waitlist section if players are waiting
        waitlist_str = ""
        if len(record.waitlist) > 0:
            waitlist_str = f"\n🕓 Waitlist {len(record.waitlist)}/8\n"
            for user in record.waitlist:
                player_data = player_dao.get_player(record.guild_id, user)
                waitlist_str = waitlist_str + str(player_data.get_rank_emoji()) + player_data.player_name + player_data.get_streak() + "\n"

        embed = Embedding(
            f"⚔️ Match Ready - {record.queue_id}",
            f"{team1_str}\n{team2_str}\n{map_str}{waitlist_str}",
            color=0x7c3aed,
        )

        if record.rating_quote:
            from core.RatingViews import format_solo_stakes
            embed.add_field("Pregame odds and SR", format_solo_stakes(record.rating_quote), inline=False)

        # First component row: match result buttons
        component = Components()
        component.add_button(f"Team 1 Won - {len(record.team1_votes)}", result_button_id("team_1_won_custom_id",record), False, 1)
        component.add_button(f"Team 2 Won - {len(record.team2_votes)}", result_button_id("team_2_won_custom_id",record), False, 2)
        component.add_button(f"Cancel Match - {len(record.cancel_votes)}", result_button_id("cancel_match_custom_id",record), False, 4)

        # Second component row: waitlist buttons (always show during Match Ready)
        waitlist_component = Components()
        waitlist_component.add_button("Join Waitlist", f"join_waitlist#{record.queue_id}", False, 1)
        waitlist_component.add_button("Leave Waitlist", f"leave_waitlist#{record.queue_id}", False, 4)

        return [embed], [component, waitlist_component]



def get_player_pick_btns(record, page: int = 0):
    # Four rows of candidates leave one row for navigation and cancellation.
    page_size = 20
    captains = {record.team_1[0], record.team_2[0]}
    candidates = [user for user in record.queue if user not in captains]
    last_page = max(0, (len(candidates) - 1) // page_size)
    page = max(0, min(page, last_page))
    start = page * page_size
    visible = candidates[start:start + page_size]
    picked = set(record.team_1 + record.team_2)

    rows = []
    for index in range(0, len(visible), 5):
        row = Components()
        for user in visible[index:index + 5]:
            player = player_dao.get_player(record.guild_id, user)
            pick_id = result_button_id(f"{player_pick_custom_id}#{user}", record)
            row.add_button(player.player_name, pick_id, user in picked, 2)
        rows.append(row)

    controls = Components()
    if last_page:
        for label, target in (("Previous", page - 1), ("Next", page + 1)):
            page_id = f"{draft_page_custom_id}#{target}#{record.queue_id}#{record.match_id or ''}"
            controls.add_button(label, page_id, not 0 <= target <= last_page, 2)
    cancel_id = result_button_id(cancel_match_custom_id, record)
    controls.add_button(f"Cancel Match - {len(record.cancel_votes)}", cancel_id, False, 4)
    rows.append(controls)
    return rows


def update_message_id(guild_id, msg_id, channel_id, queue_id):
    response = queue_dao.get_queue(guild_id=guild_id, queue_id=queue_id)
    print(f'Queue record: {response} for guild_id: {guild_id}')

    response.message_id = msg_id
    response.channel_id = channel_id
    response.channel_config[channel_id] = msg_id
    queue_dao.put_queue(response)

def team_pool_join(inter: Interaction, queue_id: str):
    """Captain queues their team from the pool board button.
    Blocks if any team member is already in an active solo queue."""
    import core.TeamManager as TM
    # Check up-front that no team member is already in the solo queue lobby
    # (covers the scenario where someone is queued solo AND tries to queue their team).
    team_check = TM.team_dao.get_team_by_player(inter.guild_id, inter.user_id)
    if team_check is not None:
        solo = queue_dao.get_queue_or_none(inter.guild_id, "kali")
        if solo is not None:
            for player_id in team_check.players:
                if player_id in solo.queue:
                    inter.send_followup(
                        embeds=[Embedding(
                            ":x: Player in solo queue",
                            f"<@{player_id}> is already in the solo queue. They must leave it before your team can queue.",
                            color=0xFF0000,
                        )],
                        ephemeral=True,
                    )
                    return None
    result = TM.queue_team(inter.guild_id, inter.user_id)
    if result.color == TM.ERROR_COLOR:
        inter.send_followup(embeds=[result], ephemeral=True)
        return None
    return TM.build_team_pool_embed(inter.guild_id, queue_id)


def team_pool_leave(inter: Interaction, queue_id: str):
    """Captain dequeues their team from the pool board button."""
    import core.TeamManager as TM
    result = TM.dequeue_team(inter.guild_id, inter.user_id)
    if result.color == TM.ERROR_COLOR:
        inter.send_followup(embeds=[result], ephemeral=True)
        return None
    return TM.build_team_pool_embed(inter.guild_id, queue_id)


def team_pool_start(inter: Interaction, queue_id: str, channel_id: str):
    """Start a match from the pool board. Posts the Match Ready embed to
    channel_id and returns the refreshed (empty) pool embed."""
    import core.TeamManager as TM
    queued = TM.team_dao.get_queued_teams(inter.guild_id)
    if len(queued) < 2:
        inter.send_followup(
            embeds=[Embedding(":x: Not enough teams",
                              f"Need at least 2 teams searching ({len(queued)} in pool).",
                              color=0xFF0000)],
            ephemeral=True,
        )
        return None
    team_a, team_b = TM._pick_fairest_pair(queued)
    # Inherit channel config from the team pool record itself; fall back to the
    # "kali" queue only if the pool record isn't channel-configured.
    base = queue_dao.get_queue_or_none(inter.guild_id, queue_id)
    if base is None or not base.result_channel_id:
        base = queue_dao.get_queue_or_none(inter.guild_id, "kali")
    if base is None:
        inter.send_followup(
            embeds=[Embedding(":x: Queue not set up",
                              f"No channel config found on queue `{queue_id}` or fallback queue `kali`.",
                              color=0xFF0000)],
            ephemeral=True,
        )
        return None
    match_queue_id = TM.TEAM_MATCH_PREFIX + uuid.uuid4().hex[:16]
    maps = random.sample(base.map_set, min(3, len(base.map_set)))
    match_record = QueueRecord(
        guild_id=inter.guild_id, money_queue=False, queue_id=match_queue_id,
        team_1=list(team_a.players), team_2=list(team_b.players), queue=list(),
        cancel_votes=list(), team1_votes=list(), team2_votes=list(),
        maps=maps, map_set=base.map_set, version=0, expiry=0,
        result_channel_id=base.result_channel_id,
        team_1_channel_id=base.team_1_channel_id, team_2_channel_id=base.team_2_channel_id,
        message_id=None, channel_id=None, channel_config={},
        waitlist=list(),
        is_team_queue=True, team_1_id=team_a.team_id, team_2_id=team_b.team_id,
    )
    match_record.update_expiry_date()
    assign_map_hosts(match_record)
    if not TM.reserve_match(match_record,team_a,team_b):
        inter.send_followup(content="The queued teams changed. Please try again.",ephemeral=True)
        return None
    match_embeds, match_components = update_queue_embed(match_record)
    resp = inter.send_message(channel_id=channel_id, embeds=match_embeds, components=match_components)
    posted = queue_dao.get_queue(inter.guild_id, match_queue_id)
    posted.message_id = resp[0]
    posted.channel_id = resp[1]
    posted.channel_config = {resp[1]: resp[0]}
    queue_dao.put_queue(posted)
    return TM.build_team_pool_embed(inter.guild_id, queue_id)


def update_queue_view(record: QueueRecord, embeds: list[Embedding], components: list[Components], inter: Interaction):
    curr_time = int(datetime.utcnow().timestamp())
    if  curr_time > record.expiry:
        print(f"Queue message has expired: {record.expiry} for curr_time: {curr_time}")
        record.update_expiry_date()
        queue_dao.put_queue(record)

        for key, value in record.channel_config.items():
            resp = inter.edit_response(channel_id=key, message_id=value, embeds=embeds, components=components)
            print(f'Queue message_id: {resp}')
            update_message_id(inter.guild_id, resp[0], resp[1], record.queue_id)
    else:
        for key, value in record.channel_config.items():
            resp = inter.edit_message(channel_id=key, message_id=value, embeds=embeds, components=components)
            print(f'Queue message_id: {resp}')
            update_message_id(inter.guild_id, resp[0], resp[1], record.queue_id)


def result_button_id(prefix, record):
    value = f"{prefix}#{record.queue_id}"
    return f"{value}#{record.match_id}" if rating_v2_enabled() else value
