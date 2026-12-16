import asyncio
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from botli.botli_dataclasses import Bot, MatchmakingType
from botli.challenge_validator import ChallengeValidator
from botli.config import Config
from botli.enums import ChallengeColor, DeclineReason, PerfType, Variant
from botli.exceptions import NoOpponentError
from botli.game_manager import GameManager
from botli.opponents import Opponents
from botli.tournament_manager import TournamentManager


def _make_mm_type(*, min_diff: int | None = None, max_diff: int | None = None) -> MatchmakingType:
    return MatchmakingType(
        name="blitz",
        initial_time=180,
        increment=0,
        rated=True,
        variant=Variant.STANDARD,
        perf_type=PerfType.BLITZ,
        config_multiplier=None,
        multiplier=1,
        weight=1.0,
        min_rating_diff=min_diff,
        max_rating_diff=max_diff,
    )


def test_opponents_filter_bots_prefers_025_or_075_expected_score() -> None:
    mm_type = _make_mm_type(min_diff=50, max_diff=400)
    user_ratings = {PerfType.BLITZ: 2000}

    # +191 Elo ~ expected score 0.25/0.75 (best match), +350 within bounds, +30 filtered out (min_diff=50)
    bot_close_025 = Bot("BestMatch", {PerfType.BLITZ: 2191})
    bot_far = Bot("FarMatch", {PerfType.BLITZ: 2350})
    bot_too_close = Bot("TooClose", {PerfType.BLITZ: 2030})
    bot_no_perf = Bot("NoBlitz", {PerfType.BULLET: 2200})

    filtered = Opponents._filter_bots([bot_too_close, bot_far, bot_no_perf, bot_close_025], mm_type, user_ratings)
    assert filtered == [bot_close_025, bot_far]

    with pytest.raises(NoOpponentError):
        Opponents._filter_bots([bot_too_close, bot_no_perf], mm_type, user_ratings)


def test_opponents_timeout_and_color_alternation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    opponents = Opponents(delay=10, username="BotLi")
    mm_type = _make_mm_type()
    bot = Bot("RivalBot", {PerfType.BLITZ: 2200})

    result = opponents.get_opponent([bot], mm_type, {PerfType.BLITZ: 2000})
    assert result == (bot, ChallengeColor.WHITE)

    # Winning/successful white game flips next color to BLACK even if release_time is in future
    opponents.add_timeout(success=True, game_duration=timedelta(seconds=30))
    data = opponents.opponent_dict["RivalBot"][PerfType.BLITZ]
    assert data.color == ChallengeColor.BLACK
    assert opponents.get_opponent([bot], mm_type, {PerfType.BLITZ: 2000}) == (bot, ChallengeColor.BLACK)

    # Failed challenge resets to WHITE and doubles multiplier
    opponents.add_timeout(success=False, game_duration=timedelta(seconds=30))
    assert data.color == ChallengeColor.WHITE
    assert data.multiplier == 2

    # Reset release time brings it back to now
    opponents.reset_release_time(PerfType.BLITZ)
    assert data.release_time <= datetime.now()


def test_opponents_load_and_atomic_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    mm_file = tmp_path / "BotLi_matchmaking.json"
    mm_file.write_text("{invalid json", encoding="utf-8")

    opponents = Opponents(delay=10, username="BotLi")
    assert len(opponents.opponent_dict) == 0

    with patch("builtins.open", side_effect=PermissionError("no access")):
        loaded = opponents._load(str(mm_file))
    assert len(loaded) == 0

    opponents.opponent_dict["OtherBot"][PerfType.BLITZ].multiplier = 4
    opponents._save(str(mm_file))
    assert mm_file.exists()
    assert not (tmp_path / "BotLi_matchmaking.json.tmp").exists()
    assert json.loads(mm_file.read_text(encoding="utf-8"))["OtherBot"]["blitz"]["multiplier"] == 4


async def test_tournament_manager_lifecycle(
    make_config: Callable[..., Config], make_tournament_info: Callable[..., dict[str, Any]]
) -> None:
    cfg = make_config()
    cfg.challenge.concurrency = 1

    api = MagicMock()
    api.get_tournament_info = AsyncMock(side_effect=lambda tid: make_tournament_info(tid, started=True))
    api.join_tournament = AsyncMock(return_value=True)
    api.withdraw_tournament = AsyncMock(return_value=True)

    changes = 0
    delays: list[int] = []

    def on_change() -> None:
        nonlocal changes
        changes += 1

    tm = TournamentManager(api, cfg, on_change, delays.append)

    tm.request_joining("t1", "team1", "pw")
    assert changes == 1
    await tm.process_pending(lambda: False)
    assert tm.active_count == 1
    assert tm.reserved_slots == 1
    assert tm.all_ids == {"t1"}
    api.join_tournament.assert_awaited_once_with("t1", "team1", "pw")

    # Queued when busy, and ChallengeValidator treats reserved_slots as blocking live challenges
    tm.request_joining("t2", None, None)
    await tm.process_pending(lambda: True)
    assert tm.active_count == 1
    assert tm.reserved_slots == 2
    assert tm.all_ids == {"t1", "t2"}

    gm = MagicMock(spec=GameManager)
    gm.tournaments = tm
    validator = ChallengeValidator(cfg, gm)
    assert (
        validator.get_decline_reason(
            {
                "speed": "blitz",
                "challenger": {"id": "u1", "title": None},
                "variant": {"key": "standard"},
                "rated": True,
                "timeControl": {"type": "clock", "limit": 180, "increment": 0},
            }
        )
        == DeclineReason.LATER
    )

    tm.request_leaving("t1")
    tm.request_leaving("t2")
    await tm.process_pending(lambda: False)
    assert tm.active_count == 0
    assert tm.reserved_slots == 0
    api.withdraw_tournament.assert_awaited_once_with("t1")
    assert 1 in delays

    await tm.register_external("t3")
    assert tm.active_count == 1
    tm.on_ejected("t3")
    assert tm.active_count == 0

    api.get_tournament_info = AsyncMock(side_effect=lambda tid: make_tournament_info(tid, started=False))
    tm.request_joining("t4", None, None)
    await tm.process_pending(lambda: False)
    await tm.register_external("t5")
    await tm.shutdown()
    await asyncio.sleep(0)
    api.withdraw_tournament.assert_awaited_with("t5")
    start_task = tm.unstarted["t4"].start_task
    assert start_task is not None and start_task.cancelled()
