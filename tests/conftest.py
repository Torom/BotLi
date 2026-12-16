import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from botli.botli_dataclasses import GameInformation
from botli.config import Config
from botli.enums import Variant


def build_game_info(
    *,
    variant: Variant = Variant.STANDARD,
    variant_name: str = "Standard",
    tournament_id: str | None = None,
    rated: bool = True,
    white_title: str | None = "BOT",
    black_title: str | None = "BOT",
    increment_ms: int | None = 0,
    speed: str = "blitz",
) -> GameInformation:
    return GameInformation(
        id_="game1234",
        white_title=white_title,
        white_name="BotLi",
        white_rating=2500,
        white_ai_level=None,
        white_provisional=False,
        black_title=black_title,
        black_name="Opponent",
        black_rating=2500,
        black_ai_level=None,
        black_provisional=False,
        initial_time_ms=180_000,
        increment_ms=increment_ms,
        days_per_turn=None,
        speed=speed,
        rated=rated,
        variant=variant,
        variant_name=variant_name,
        initial_fen="startpos",
        state={"status": "started", "moves": "", "wtime": 180_000, "btime": 180_000, "wdraw": False, "bdraw": False},
        tournament_id=tournament_id,
    )


def build_tournament_info(tid: str, *, started: bool = True, accepted: bool = True) -> dict[str, Any]:
    now = datetime.now(UTC)
    starts_at = (now - timedelta(minutes=5)) if started else (now + timedelta(minutes=10))
    return {
        "id": tid,
        "fullName": f"Arena {tid}",
        "startsAt": starts_at.isoformat(),
        "minutes": 30,
        "nbPlayers": 10,
        "verdicts": {"accepted": accepted},
    }


@pytest.fixture
def dummy_engine_dir(tmp_path: Path) -> Path:
    engine_dir = tmp_path / "engines"
    engine_dir.mkdir()
    engine_bin = engine_dir / "engine_executable"
    engine_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    engine_bin.chmod(engine_bin.stat().st_mode | stat.S_IXUSR)
    return engine_dir


@pytest.fixture
def default_config_dict(dummy_engine_dir: Path) -> dict[str, Any]:
    default_path = Path(__file__).resolve().parent.parent / "config.yml.default"
    with default_path.open(encoding="utf-8") as file:
        data: dict[str, Any] = yaml.safe_load(file)

    data["engines"]["standard"]["dir"] = str(dummy_engine_dir)
    return data


@pytest.fixture
def make_config(default_config_dict: dict[str, Any]) -> Callable[..., Config]:
    def _make(**overrides: Any) -> Config:
        data = {**default_config_dict, **overrides}
        return Config.model_validate(data)

    return _make


@pytest.fixture
def make_game_info() -> Callable[..., GameInformation]:
    return build_game_info


@pytest.fixture
def make_tournament_info() -> Callable[..., dict[str, Any]]:
    return build_tournament_info
