from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from botli.botli_dataclasses import Challenge
from botli.challenge_validator import ChallengeValidator
from botli.config import Config
from botli.enums import DeclineReason


def _make_challenge_event(
    *,
    id_: str = "chal1",
    speed: str = "blitz",
    variant: str = "standard",
    rated: bool = True,
    challenger_id: str = "opponent",
    challenger_name: str = "Opponent",
    title: str | None = None,
    limit: int = 180,
    increment: int = 0,
    tc_type: str = "clock",
    days_per_turn: int = 3,
) -> dict[str, Any]:
    if tc_type == "clock":
        time_control: dict[str, Any] = {"type": "clock", "limit": limit, "increment": increment}
    elif tc_type == "correspondence":
        time_control = {"type": "correspondence", "daysPerTurn": days_per_turn}
    else:
        time_control = {"type": tc_type}

    return {
        "id": id_,
        "speed": speed,
        "variant": {"key": variant},
        "rated": rated,
        "challenger": {"id": challenger_id, "name": challenger_name, "title": title},
        "timeControl": time_control,
    }


def _validator(config: Config, *, reserved_slots: int = 0) -> ChallengeValidator:
    gm = MagicMock()
    gm.tournaments.reserved_slots = reserved_slots
    return ChallengeValidator(config, gm)


def test_ultrabullet_always_declined(make_config: Callable[..., Config]) -> None:
    validator = _validator(make_config())
    reason = validator.get_decline_reason(_make_challenge_event(speed="ultraBullet", limit=15))
    assert reason == DeclineReason.TIME_CONTROL


def test_deactivated_bots_or_humans_return_specific_reason(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.challenge.bot.modes = []
    validator = _validator(cfg)
    assert validator.get_decline_reason(_make_challenge_event(title="BOT")) == DeclineReason.NO_BOT
    assert validator.get_decline_reason(_make_challenge_event(title=None)) is None

    cfg2 = make_config()
    cfg2.challenge.human.time_controls = []
    validator2 = _validator(cfg2)
    assert validator2.get_decline_reason(_make_challenge_event(title=None)) == DeclineReason.ONLY_BOT

    cfg3 = make_config()
    cfg3.challenge.human.modes = []
    cfg3.challenge.bot.modes = []
    validator3 = _validator(cfg3)
    assert validator3.get_decline_reason(_make_challenge_event(title="BOT")) == DeclineReason.GENERIC


def test_whitelist_overrides_blacklist_and_mode_restrictions(make_config: Callable[..., Config]) -> None:
    cfg = make_config(whitelist=["vipuser"], blacklist=["vipuser", "blockeduser"])
    validator = _validator(cfg)

    assert validator.get_decline_reason(_make_challenge_event(challenger_id="vipuser", rated=False)) is None
    assert validator.get_decline_reason(_make_challenge_event(challenger_id="blockeduser")) == DeclineReason.GENERIC


def test_tournament_concurrency_exhaustion_declines_live_only(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.challenge.concurrency = 1
    cfg.challenge.human.time_controls.append("correspondence")
    validator = _validator(cfg, reserved_slots=1)

    assert validator.get_decline_reason(_make_challenge_event(speed="blitz")) == DeclineReason.LATER
    assert validator.get_decline_reason(_make_challenge_event(speed="correspondence", tc_type="correspondence")) is None


def test_clock_bounds_and_exact_time_control(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.challenge.human.min_initial = 60
    cfg.challenge.human.max_initial = 600
    cfg.challenge.human.min_increment = 1
    cfg.challenge.human.max_increment = 5
    cfg.challenge.human.max_estimated_game_duration = 10
    cfg.challenge.human.bullet_with_increment_only = True
    cfg.challenge.human.time_controls = ["25+0", "bullet", "blitz"]
    validator = _validator(cfg)

    assert validator.get_decline_reason(_make_challenge_event(limit=30, increment=2)) == DeclineReason.TOO_FAST
    assert validator.get_decline_reason(_make_challenge_event(limit=900, increment=2)) == DeclineReason.TOO_SLOW
    assert validator.get_decline_reason(_make_challenge_event(limit=180, increment=0)) == DeclineReason.TOO_FAST
    assert validator.get_decline_reason(_make_challenge_event(limit=180, increment=10)) == DeclineReason.TOO_SLOW
    # 540 * 1.33 + 5 * 104.77 = 1242s -> round(1242 / 60) = 21 min > 10 min
    assert validator.get_decline_reason(_make_challenge_event(limit=540, increment=5)) == DeclineReason.TOO_SLOW
    # Bullet without increment when bullet_with_increment_only=True
    cfg.challenge.human.min_increment = None
    assert (
        validator.get_decline_reason(_make_challenge_event(speed="bullet", limit=60, increment=0))
        == DeclineReason.TOO_FAST
    )
    # Exact 25+0 accepted even though speed="classical" is not in list, if within bounds
    cfg.challenge.human.max_initial = None
    cfg.challenge.human.max_estimated_game_duration = None
    assert validator.get_decline_reason(_make_challenge_event(speed="classical", limit=1500, increment=0)) is None


def test_correspondence_and_unlimited_rules(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.challenge.human.time_controls = ["correspondence"]
    cfg.challenge.human.min_days = 3
    cfg.challenge.human.allow_unlimited = False
    validator = _validator(cfg)

    assert (
        validator.get_decline_reason(
            _make_challenge_event(speed="correspondence", tc_type="correspondence", days_per_turn=2)
        )
        == DeclineReason.TOO_FAST
    )
    assert (
        validator.get_decline_reason(
            _make_challenge_event(speed="correspondence", tc_type="correspondence", days_per_turn=3)
        )
        is None
    )
    assert (
        validator.get_decline_reason(_make_challenge_event(speed="correspondence", tc_type="unlimited"))
        == DeclineReason.TIME_CONTROL
    )


def test_challenge_priority_ranks_titled_humans_over_untitled_over_bots() -> None:
    gm = Challenge.from_challenge_event(_make_challenge_event(id_="1", title="GM"))
    im = Challenge.from_challenge_event(_make_challenge_event(id_="2", title="IM"))
    human = Challenge.from_challenge_event(_make_challenge_event(id_="3", title=None))
    bot = Challenge.from_challenge_event(_make_challenge_event(id_="4", title="BOT"))

    ordered = sorted([bot, human, im, gm], key=lambda c: c.priority)
    assert [c.challenge_id for c in ordered] == ["1", "2", "3", "4"]
