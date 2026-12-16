import builtins
import sys
import textwrap
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, cast

import chess
import chess.variant
from rich.console import Console

from botli.enums import Variant

GAME_COLORS = (None, "cyan", "green", "yellow", "magenta", "blue", "bright_red")

game_color: ContextVar[str | None] = ContextVar("game_color", default=None)
_original_print = builtins.print


def install_colored_print() -> None:
    console = Console(markup=False, highlight=False, emoji=False, soft_wrap=True)

    def colored_print(
        *values: object, sep: str | None = " ", end: str | None = "\n", file: Any = None, flush: bool = False
    ) -> None:
        if (color := game_color.get()) and file is None and console.is_terminal:
            separator = " " if sep is None else sep
            ending = "\n" if end is None else end
            console.print(separator.join(map(str, values)), end=ending, style=color)
            if flush:
                sys.stdout.flush()
            return

        _original_print(*values, sep=sep, end=end, file=file, flush=flush)

    builtins.print = cast(Any, colored_print)


ALIASES = {
    Variant.STANDARD: ["Standard", "Chess", "Classical", "Normal", "Std"],
    Variant.ANTICHESS: ["Antichess", "Anti"],
    Variant.ATOMIC: ["Atomic", "Atom"],
    Variant.CHESS960: ["Chess960", "960", "FRC"],
    Variant.CRAZYHOUSE: ["Crazyhouse", "House", "ZH"],
    Variant.HORDE: ["Horde"],
    Variant.KING_OF_THE_HILL: ["KOTH", "kingOfTheHill", "Hill"],
    Variant.RACING_KINGS: ["Racing", "Race", "racingkings"],
    Variant.THREE_CHECK: ["Three-check", "Threecheck", "3-check", "3check"],
}

PRIORITIES = {
    "BOT": 1,
    "LM": -1,
    "WNM": -2,
    "WCM": -3,
    "CM": -4,
    "NM": -5,
    "WFM": -6,
    "FM": -7,
    "WIM": -8,
    "IM": -9,
    "WGM": -10,
    "GM": -11,
}

UCI_VARIANTS: dict[str, type[chess.Board]] = {
    "chess": chess.Board,
    "antichess": chess.variant.AntichessBoard,
    "atomic": chess.variant.AtomicBoard,
    "crazyhouse": chess.variant.CrazyhouseBoard,
    "horde": chess.variant.HordeBoard,
    "kingofthehill": chess.variant.KingOfTheHillBoard,
    "racingkings": chess.variant.RacingKingsBoard,
    "3check": chess.variant.ThreeCheckBoard,
}


def find_variant(name: str) -> Variant | None:
    for variant, aliases in ALIASES.items():
        if any(name.lower() == alias.lower() for alias in aliases):
            return variant


def get_estimated_game_duration(initial: int, increment: int) -> float:
    return max(initial, 3) * 1.33 + increment * 104.77


def get_future_timestamp(seconds: int) -> str:
    return (datetime.now() + timedelta(seconds=seconds)).isoformat(sep=" ", timespec="seconds")


def is_repetition(board: chess.Board, move: chess.Move) -> bool:
    board_copy = board.copy()
    board_copy.push(move)
    return board_copy.is_repetition(count=2)


def ml_print(prefix: str, suffix: str) -> None:
    if len(prefix) + len(suffix) <= 123:
        print(prefix + suffix)
        return

    width = max(123 - len(prefix), 1)
    indentation = " " * len(prefix)
    lines = textwrap.wrap(suffix, width=width, break_long_words=False, break_on_hyphens=False)
    if not lines:
        print(prefix)
        return

    print(prefix + lines[0])
    for line in lines[1:]:
        print(indentation + line)


def parse_time_control(time_control: str) -> tuple[int, int]:
    initial_time_str, increment_str = time_control.split("+")
    initial_time = int(float(initial_time_str) * 60) if initial_time_str else 0
    increment = int(increment_str) if increment_str else 0
    return initial_time, increment
