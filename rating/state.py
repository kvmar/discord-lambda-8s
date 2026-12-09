"""Select the persisted model and describe the exact outcome of one result."""
from rating.model import SkillState
from rating.solo import SoloState


def state_type(namespace):
    if namespace == "solo":
        return SoloState
    if namespace == "team":
        return SkillState
    raise ValueError("Unknown rating namespace")


def outcome_fields(state, winners, losers):
    fields = dict(model=state.model_id, schema_version=state.schema_version)
    if isinstance(state, SoloState):
        results = {}
        for player in winners + losers:
            view = state.summary(player)
            results[player] = {key: view[key] for key in ("sr", "rank", "eligible", "delta", "streak")}
        fields.update(
            player_results=results,
            displayed_winner_delta=results[winners[0]]["delta"],
            displayed_loser_delta=results[losers[0]]["delta"],
        )
    return fields
