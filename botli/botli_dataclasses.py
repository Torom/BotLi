import itertools
from asyncio import Task
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import chess
import chess.engine
from chess.polyglot import MemoryMappedReader

from botli.enums import ChallengeColor, PerfType, Variant
from botli.formatting import format_time_control
from botli.utils import PRIORITIES, find_variant, get_estimated_game_duration, parse_time_control


@dataclass(kw_only=True)
class ApiChallengeResponse:
    challenge_id: str | None = None
    was_accepted: bool = False
    was_created: bool = False
    error: str | None = None
    was_declined: bool = False
    invalid_initial: bool = False
    invalid_increment: bool = False
    has_reached_rate_limit: bool = False
    wait_seconds: int | None = None
    has_timed_out: bool = False


@dataclass
class BookSettings:
    selection: Literal["weighted_random", "uniform_random", "best_move"] = "best_move"
    max_depth: int | None = None
    max_moves: int | None = None
    allow_repetitions: bool | None = None
    readers: dict[str, MemoryMappedReader] = field(default_factory=dict)


@dataclass
class Bot:
    username: str
    ratings: dict[PerfType, int]

    def __eq__(self, value: object) -> bool:
        if isinstance(value, Bot):
            return value.username == self.username

        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.username)


@dataclass
class Challenge:
    challenge_id: str
    challenger_username: str
    priority: int
    is_correspondence: bool = False

    @classmethod
    def from_challenge_event(cls, challenge_event: dict[str, Any]) -> "Challenge":
        challenge_id = challenge_event["id"]
        challenger_username = challenge_event["challenger"]["name"]
        title = challenge_event["challenger"].get("title")
        priority = PRIORITIES.get(title, 0)
        is_correspondence = challenge_event["speed"] == "correspondence"

        return Challenge(challenge_id, challenger_username, priority, is_correspondence)

    def __eq__(self, value: object) -> bool:
        if isinstance(value, Challenge):
            return value.challenge_id == self.challenge_id

        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.challenge_id)


@dataclass
class ChallengeRequest:
    opponent_username: str
    initial_time: int | None
    increment: int | None
    rated: bool
    color: ChallengeColor
    variant: Variant
    timeout: int
    days: int | None = None

    @property
    def is_correspondence(self) -> bool:
        return self.initial_time is None

    @classmethod
    def from_challenge_event(cls, challenge_event: dict[str, Any], timeout: int) -> "ChallengeRequest":
        opponent_username: str = challenge_event["challenger"]["name"]
        rated: bool = challenge_event["rated"]
        event_color: str = challenge_event["color"]
        variant = Variant(challenge_event["variant"]["key"])

        if event_color == "white":
            color = ChallengeColor.BLACK
        elif event_color == "black":
            color = ChallengeColor.WHITE
        else:
            color = ChallengeColor.RANDOM

        time_control = challenge_event["timeControl"]
        match time_control["type"]:
            case "clock":
                initial_time: int | None = time_control["limit"]
                increment: int | None = time_control["increment"]
                days: int | None = None
            case "correspondence":
                initial_time = None
                increment = None
                days = time_control["daysPerTurn"]
            case "unlimited":
                initial_time = None
                increment = None
                days = None
            case _:
                raise ValueError(f'Time control "{time_control["type"]}" is not supported by BotLi.')

        return cls(opponent_username, initial_time, increment, rated, color, variant, timeout, days)

    @classmethod
    def parse_from_command(cls, args: list[str], timeout: int) -> "ChallengeRequest":
        opponent_username = None
        initial_time: int | None = 60
        increment: int | None = 1
        days: int | None = None
        color = ChallengeColor.RANDOM
        rated = True
        variant = Variant.STANDARD

        for arg in args:
            if "+" in arg:
                initial_time, increment = parse_time_control(arg)
                days = None
            elif arg.lower() == "unlimited":
                initial_time = None
                increment = None
                days = None
            elif arg.lower().endswith("d") and arg[:-1].isdigit():
                days = int(arg[:-1])
                if days not in {1, 2, 3, 5, 7, 10, 14}:
                    raise ValueError("Days must be 1, 2, 3, 5, 7, 10, or 14.")
                initial_time = None
                increment = None
            elif arg.lower() in {"true", "yes", "rated"}:
                rated = True
            elif arg.lower() in {"false", "no", "unrated", "casual"}:
                rated = False
            elif arg.lower() in {"white", "black", "random"}:
                color = ChallengeColor(arg.lower())
            elif found_variant := find_variant(arg):
                variant = found_variant
            elif opponent_username is None:
                opponent_username = arg
            else:
                print(f"Unknown argument: {arg}")

        if opponent_username is None:
            raise ValueError("Username is required.")

        return ChallengeRequest(opponent_username, initial_time, increment, rated, color, variant, timeout, days)

    def replaced(self, **changes: Any) -> "ChallengeRequest":
        return replace(self, **changes)

    def __eq__(self, value: object) -> bool:
        if isinstance(value, ChallengeRequest):
            return value.opponent_username == self.opponent_username

        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.opponent_username)


@dataclass(kw_only=True)
class ChallengeResponse:
    challenge_id: str | None = None
    success: bool = False
    was_created: bool = False
    no_opponent: bool = False
    has_reached_rate_limit: bool = False
    wait_seconds: int | None = None
    is_misconfigured: bool = False


@dataclass
class ChatMessage:
    username: str
    text: str
    room: Literal["player", "spectator"]

    @classmethod
    def from_chat_line_event(cls, chat_line_event: dict[str, Any]) -> "ChatMessage":
        username = chat_line_event["username"]
        text = chat_line_event["text"]
        room = chat_line_event["room"]

        return cls(username, text, room)


@dataclass(frozen=True)
class GameInformation:
    id_: str
    white_title: str | None
    white_name: str
    white_rating: int | None
    white_ai_level: int | None
    white_provisional: bool
    black_title: str | None
    black_name: str
    black_rating: int | None
    black_ai_level: int | None
    black_provisional: bool
    initial_time_ms: int | None
    increment_ms: int | None
    days_per_turn: int | None
    speed: str
    rated: bool
    variant: Variant
    variant_name: str
    initial_fen: str
    state: dict[str, Any]
    tournament_id: str | None

    @classmethod
    def from_game_full_event(cls, game_full_event: dict[str, Any]) -> "GameInformation":
        assert game_full_event["type"] == "gameFull"

        id_ = game_full_event["id"]
        white_title = game_full_event["white"].get("title")
        white_name = game_full_event["white"].get("name", "AI")
        white_rating = game_full_event["white"].get("rating")
        white_ai_level = game_full_event["white"].get("aiLevel")
        white_provisional = game_full_event["white"].get("provisional", False)
        black_title = game_full_event["black"].get("title")
        black_name = game_full_event["black"].get("name", "AI")
        black_rating = game_full_event["black"].get("rating")
        black_ai_level = game_full_event["black"].get("aiLevel")
        black_provisional = game_full_event["black"].get("provisional", False)
        clock: dict[str, int] | None = game_full_event.get("clock")
        initial_time_ms = clock["initial"] if clock else None
        increment_ms = clock["increment"] if clock else None
        days_per_turn = game_full_event.get("daysPerTurn")
        speed = game_full_event["speed"]
        rated = game_full_event["rated"]
        variant = Variant(game_full_event["variant"]["key"])
        variant_name = game_full_event["variant"]["name"]
        initial_fen = game_full_event["initialFen"]
        state = game_full_event["state"]
        tournament_id = game_full_event.get("tournamentId")

        return cls(
            id_,
            white_title,
            white_name,
            white_rating,
            white_ai_level,
            white_provisional,
            black_title,
            black_name,
            black_rating,
            black_ai_level,
            black_provisional,
            initial_time_ms,
            increment_ms,
            days_per_turn,
            speed,
            rated,
            variant,
            variant_name,
            initial_fen,
            state,
            tournament_id,
        )

    @property
    def id_str(self) -> str:
        return f"ID: {self.id_}"

    @property
    def white_name_str(self) -> str:
        title_str = f"{self.white_title} " if self.white_title else ""
        return f"{title_str}{self.white_name}"

    @property
    def white_str(self) -> str:
        provisional_str = "?" if self.white_provisional else ""
        rating_str = f"{self.white_rating}{provisional_str}" if self.white_rating else f"Level {self.white_ai_level}"
        return f"{self.white_name_str} ({rating_str})"

    @property
    def black_name_str(self) -> str:
        title_str = f"{self.black_title} " if self.black_title else ""
        return f"{title_str}{self.black_name}"

    @property
    def black_str(self) -> str:
        provisional_str = "?" if self.black_provisional else ""
        rating_str = f"{self.black_rating}{provisional_str}" if self.black_rating else f"Level {self.black_ai_level}"
        return f"{self.black_name_str} ({rating_str})"

    @property
    def is_correspondence(self) -> bool:
        return self.speed == "correspondence"

    @property
    def tc_str(self) -> str:
        if self.initial_time_ms is None or self.increment_ms is None:
            return f"{self.days_per_turn}d" if self.days_per_turn else "unlimited"

        initial_time_min = (
            self.initial_time_ms // 60_000 if self.initial_time_ms % 60_000 == 0 else self.initial_time_ms / 60_000
        )
        return f"{initial_time_min}+{self.increment_ms // 1000}"

    @property
    def tc_format(self) -> str:
        if self.initial_time_ms is None or self.increment_ms is None:
            return f"TC: {'Unlimited' if self.days_per_turn is None else self.tc_str}"

        return format_time_control(self.initial_time_ms // 1000, self.increment_ms // 1000)

    @property
    def rated_str(self) -> str:
        return "Rated" if self.rated else "Casual"

    @property
    def variant_str(self) -> str:
        return f"Variant: {self.variant_name}"

    @property
    def white_opponent(self) -> chess.engine.Opponent:
        return chess.engine.Opponent(self.white_name, self.white_title, self.white_rating, self.white_title == "BOT")

    @property
    def black_opponent(self) -> chess.engine.Opponent:
        return chess.engine.Opponent(self.black_name, self.black_title, self.black_rating, self.black_title == "BOT")

    @property
    def opponent_is_bot(self) -> bool:
        return self.white_title == "BOT" and self.black_title == "BOT"

    @property
    def opponent_is_human(self) -> bool:
        return self.white_title != "BOT" or self.black_title != "BOT"

    def resolve_config_key(
        self, keys: Collection[str], board: chess.Board, is_white: bool, *, fallback_to_standard: bool = True
    ) -> str | None:
        suffixes: list[str] = []
        if self.tournament_id is not None:
            suffixes.append("tournament")
        suffixes.extend(
            (
                "human" if self.opponent_is_human else "bot",
                "white" if is_white else "black",
                "rated" if self.rated else "casual",
            )
        )

        def check_key(base_name: str) -> str | None:
            for i in range(len(suffixes), -1, -1):
                for p in itertools.permutations(suffixes, i):
                    key = f"{base_name}_{'_'.join(p)}" if p else base_name
                    if key in keys:
                        return key

        if board.uci_variant == "chess":
            if self.variant == Variant.CHESS960:
                if key := check_key("chess960"):
                    return key

            else:
                if key := check_key(self.tc_str):
                    return key

                if key := check_key(self.speed):
                    return key

            return check_key("standard")

        for alias in map(str.lower, board.aliases):
            if key := check_key(alias):
                return key

        if not fallback_to_standard:
            return

        if key := check_key("variants"):
            return key

        return check_key("standard")


@dataclass
class LichessMove:
    uci_move: str
    offer_draw: bool
    resign: bool
    message: str = ""


@dataclass
class MatchmakingData:
    release_time: datetime = datetime.min
    multiplier: int = 1
    color: ChallengeColor = ChallengeColor.WHITE

    @classmethod
    def from_dict(cls, dict_: dict[str, Any]) -> "MatchmakingData":
        release_time = datetime.fromisoformat(dict_["release_time"]) if "release_time" in dict_ else datetime.now()
        multiplier = dict_.get("multiplier", 1)
        color = ChallengeColor(dict_["color"]) if "color" in dict_ else ChallengeColor.WHITE

        return MatchmakingData(release_time, multiplier, color)

    def to_dict(self) -> dict[str, Any]:
        dict_ = {}
        if self.release_time > datetime.now():
            dict_["release_time"] = self.release_time.isoformat(timespec="seconds")

        if self.multiplier == -1 and "release_time" in dict_:
            dict_["multiplier"] = -1

        if self.multiplier > 1:
            dict_["multiplier"] = self.multiplier

        if self.color == ChallengeColor.BLACK:
            dict_["color"] = ChallengeColor.BLACK

        return dict_


@dataclass
class MatchmakingType:
    name: str
    initial_time: int
    increment: int
    rated: bool
    variant: Variant
    perf_type: PerfType
    config_multiplier: int | None
    multiplier: int
    weight: float
    min_rating_diff: int | None
    max_rating_diff: int | None

    def __post_init__(self) -> None:
        self.estimated_game_duration = timedelta(seconds=get_estimated_game_duration(self.initial_time, self.increment))

    def __str__(self) -> str:
        tc_str = format_time_control(self.initial_time, self.increment)
        rated_str = "Rated" if self.rated else "Casual"
        variant_str = f"Variant: {self.variant}"
        delimiter = 4 * " "

        return delimiter.join([self.name, tc_str, rated_str, variant_str])

    def __eq__(self, value: object) -> bool:
        if isinstance(value, MatchmakingType):
            return value.name == self.name

        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.name)


@dataclass
class MoveResponse:
    move: chess.Move
    public_message: str
    private_message: str = field(default="", kw_only=True)
    pv: list[chess.Move] = field(default_factory=list, kw_only=True)
    is_draw: bool | None = field(default=None, kw_only=True)
    is_lost: bool | None = field(default=None, kw_only=True)
    trusted_eval: bool = field(default=False, kw_only=True)
    score: chess.engine.PovScore | None = field(default=None, kw_only=True)


@dataclass
class MoveSource:
    method: Callable[[], Awaitable[MoveResponse | None]]
    priority: int
    conditions: list[bool] = field(default_factory=list)

    @property
    def is_available(self) -> bool:
        return all(self.conditions)


@dataclass
class TablebaseResult:
    move: chess.Move
    wdl: int
    metric: int = 0
    dtz: int | None = None
    dtm: int | None = None
    dtc: int | None = None


@dataclass
class TournamentRequest:
    id_: str
    team: str | None
    password: str | None


@dataclass
class Tournament:
    id_: str
    start_time: datetime
    end_time: datetime
    name: str
    allowed_to_play: bool
    is_team_battle: bool
    player_count: int
    waiting_period: int
    team: str | None = None
    password: str | None = None
    start_task: Task[None] | None = None
    end_task: Task[None] | None = None

    @classmethod
    def from_tournament_info(cls, tournament_info: dict[str, Any], waiting_period: int) -> "Tournament":
        return cls(
            tournament_info["id"],
            start_time := datetime.fromisoformat(tournament_info["startsAt"]),
            start_time + timedelta(minutes=tournament_info["minutes"]),
            tournament_info.get("fullName", ""),
            tournament_info["verdicts"]["accepted"],
            "teamBattle" in tournament_info,
            tournament_info["nbPlayers"],
            waiting_period,
        )

    @property
    def seconds_to_start(self) -> float:
        return (self.start_time - datetime.now(UTC)).total_seconds() - self.waiting_period * 60

    @property
    def seconds_to_finish(self) -> float:
        return (self.end_time - datetime.now(UTC)).total_seconds()

    def cancel(self) -> None:
        if self.start_task:
            self.start_task.cancel()

        if self.end_task:
            self.end_task.cancel()
