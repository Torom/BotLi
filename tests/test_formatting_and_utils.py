from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import chess
import chess.engine
import chess.variant
import pytest

from botli.botli_dataclasses import GameInformation
from botli.chatter import Chatter
from botli.enums import Variant
from botli.formatting import (
    format_book_info,
    format_egtb_info,
    format_engine_info,
    format_move,
    format_number,
    format_score,
    format_time_control,
)
from botli.utils import find_variant, is_repetition, ml_print, parse_time_control


def test_format_move_and_score() -> None:
    board = chess.Board()
    assert format_move(board, chess.Move.from_uci("e2e4")) == "1.   e4"
    board.push_uci("e2e4")
    assert format_move(board, chess.Move.from_uci("e7e5")) == "1...   e5"

    score = chess.engine.PovScore(chess.engine.Cp(125), chess.WHITE)
    assert format_score(score, chess.WHITE) == "  +1.25"
    assert format_score(score, chess.BLACK) == "  -1.25"
    zero_score = chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)
    assert format_score(zero_score, chess.WHITE) == "   0.00"


def test_format_number_engine_egtb_and_book_info() -> None:
    assert format_number(42) == "   42  "
    assert format_number(1_500) == "  1.5 k"
    assert format_number(2_500_000) == "  2.5 M"

    score = chess.engine.PovScore(chess.engine.Cp(100), chess.WHITE)
    engine_str = format_engine_info(
        {
            "score": score,
            "depth": 20,
            "seldepth": 30,
            "nodes": 1_500,
            "nps": 2_000,
            "time": 1.2,
            "hashfull": 500,
            "tbhits": 3,
        },
        chess.WHITE,
    )
    assert "+1.00" in engine_str
    assert "20/30" in engine_str
    assert "Hash:  50.0 %" in engine_str
    assert "TB:     3  " in engine_str

    egtb_str = format_egtb_info("win", dtz=12, dtm=15, dtc=8)
    assert "DTZ: 12" in egtb_str
    assert "DTM: 15" in egtb_str
    assert "DTC: 8" in egtb_str

    assert "100 %" in format_book_info(100.0, 0)
    assert "Performance:" in format_book_info(50.0, (2400 << 20) | (510 << 10) | 306)


@pytest.mark.parametrize(
    ("initial_sec", "inc", "expected"),
    [(15, 0, "TC: ¼+0"), (30, 1, "TC: ½+1"), (45, 2, "TC: ¾+2"), (180, 0, "TC: 3+0"), (90, 5, "TC: 1.5+5")],
)
def test_format_time_control(initial_sec: int, inc: int, expected: str) -> None:
    assert format_time_control(initial_sec, inc) == expected


@pytest.mark.parametrize(("tc", "expected"), [("3+1", (180, 1)), ("0.5+0", (30, 0)), ("+1", (0, 1)), ("3+", (180, 0))])
def test_parse_time_control(tc: str, expected: tuple[int, int]) -> None:
    assert parse_time_control(tc) == expected


def test_find_variant_and_is_repetition() -> None:
    assert find_variant("960") == Variant.CHESS960
    assert find_variant("KOTH") == Variant.KING_OF_THE_HILL
    assert find_variant("unknown") is None

    board = chess.Board()
    for uci in ("g1f3", "g8f6", "f3g1", "f6g8"):
        board.push_uci(uci)
    assert is_repetition(board, chess.Move.from_uci("g1f3")) is True
    assert is_repetition(board, chess.Move.from_uci("e2e4")) is False


def test_ml_print_handles_long_prefix_and_empty_suffix(capsys: pytest.CaptureFixture[str]) -> None:
    ml_print("x" * 130, "hello world")
    ml_print("x" * 130, "")
    out = capsys.readouterr().out
    assert "hello" in out
    assert "world" in out


def test_resolve_config_key_variants_and_suffixes(make_game_info: Callable[..., GameInformation]) -> None:
    info_std = make_game_info(tournament_id="t1", white_title=None, black_title="BOT", rated=True, speed="blitz")
    keys = {"blitz_tournament_human_white_rated", "blitz", "standard"}
    assert info_std.resolve_config_key(keys, chess.Board(), True) == "blitz_tournament_human_white_rated"
    assert info_std.resolve_config_key({"3+0", "blitz"}, chess.Board(), True) == "3+0"
    assert info_std.resolve_config_key({"standard"}, chess.Board(), True) == "standard"

    info_960 = make_game_info(variant=Variant.CHESS960, variant_name="Chess960")
    assert info_960.resolve_config_key({"chess960", "blitz", "standard"}, chess.Board(), True) == "chess960"

    info_anti = make_game_info(variant=Variant.ANTICHESS, variant_name="Antichess")
    anti_board = chess.variant.AntichessBoard()
    assert (
        info_anti.resolve_config_key({"variants", "standard"}, anti_board, True, fallback_to_standard=True)
        == "variants"
    )
    assert info_anti.resolve_config_key({"variants", "standard"}, anti_board, True, fallback_to_standard=False) is None


def test_chatter_get_cpu_handles_none_freq_and_strips_newline(tmp_path: Path) -> None:
    with (
        patch("os.path.exists", return_value=False),
        patch("platform.processor", return_value="x86_64"),
        patch("psutil.cpu_count", side_effect=[4, 8]),
        patch("psutil.cpu_freq", return_value=None, create=True),
    ):
        assert Chatter._get_cpu() == "x86_64 4c/8t"

    with (
        patch("os.path.exists", return_value=False),
        patch("platform.processor", return_value="arm"),
        patch("botli.chatter.psutil", SimpleNamespace(cpu_count=lambda logical=True: 8 if logical else 4)),
    ):
        assert Chatter._get_cpu() == "arm 4c/8t"

    cpuinfo_path = tmp_path / "cpuinfo"
    cpuinfo_path.write_text("model name\t: Intel(R) Core(TM) i7 CPU\n", encoding="utf-8")
    orig_open = open
    with (
        patch("os.path.exists", return_value=True),
        patch("builtins.open", return_value=orig_open(cpuinfo_path, encoding="utf-8")),
    ):
        assert Chatter._get_cpu() == "Intel Core i7 CPU"
