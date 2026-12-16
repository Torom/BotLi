import os
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, Field, ValidationInfo, field_validator, model_validator


def _none_to_list(value: Any) -> Any:
    return [] if value is None else value


def _none_to_dict(value: Any) -> Any:
    return {} if value is None else value


def _stringify_dict_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}

    return value


NoneToList = Annotated[list[str], BeforeValidator(_none_to_list)]
NoneToDict = Annotated[dict[str, Any], BeforeValidator(_none_to_dict)]


class LimitConfig(BaseModel):
    time: float | None = None
    depth: int | None = None
    nodes: int | None = None

    @property
    def is_configured(self) -> bool:
        return any((self.time, self.depth, self.nodes))


class EngineConfig(BaseModel):
    key: str
    dir: str
    path: str
    ponder: bool
    silence_stderr: bool
    skip_test: bool = False
    move_overhead_multiplier: float
    uci_options: NoneToDict = Field(default_factory=dict)
    limits: Annotated[LimitConfig, BeforeValidator(_none_to_dict)] = Field(default_factory=LimitConfig)
    name: str | None = None


class TablebaseConfig(BaseModel):
    enabled: bool
    paths: NoneToList = Field(default_factory=list)
    max_pieces: int = 0

    @model_validator(mode="after")
    def _validate_paths(self) -> Self:
        if self.enabled:
            for path in self.paths:
                if not os.path.isdir(path):
                    raise ValueError(f'Tablebase directory "{path}" is not a directory.')

        return self


class SyzygyConfig(TablebaseConfig):
    instant_play: bool = False

    @model_validator(mode="after")
    def _normalize_syzygy(self) -> Self:
        if not self.enabled:
            self.paths = []
            self.max_pieces = 0
            self.instant_play = False
        else:
            self.paths = [os.path.abspath(path) for path in self.paths]

        return self


class BooksConfig(BaseModel):
    selection: Literal["weighted_random", "uniform_random", "best_move"]
    max_depth: int | None = None
    max_moves: int | None = None
    allow_repetitions: bool | None = None
    names: dict[str, str]


class OpeningBooksConfig(BaseModel):
    enabled: bool
    priority: int = 0
    read_learn: bool | None = None
    books: dict[str, BooksConfig] = Field(default_factory=dict)


class OpeningExplorerConfig(BaseModel):
    enabled: bool
    priority: int
    player: str | None = None
    only_without_book: bool
    use_for_variants: bool
    allow_repetitions: bool
    min_time: int
    timeout: int
    min_games: int
    only_with_wins: bool
    selection: Literal["performance", "win_rate"]
    anti: bool
    max_depth: int | None = None
    max_moves: int | None = None


class LichessCloudConfig(BaseModel):
    enabled: bool
    priority: int
    only_without_book: bool
    use_for_variants: bool
    allow_repetitions: bool
    trust_eval: bool
    min_eval_depth: int
    min_time: int
    timeout: int
    max_depth: int | None = None
    max_moves: int | None = None


class ChessDBConfig(BaseModel):
    enabled: bool
    priority: int
    only_without_book: bool
    allow_repetitions: bool
    trust_eval: bool
    min_time: int
    timeout: int
    best_move: bool
    max_depth: int | None = None
    max_moves: int | None = None


class AtomicDBConfig(BaseModel):
    enabled: bool
    priority: int
    only_without_book: bool
    allow_repetitions: bool
    trust_eval: bool
    min_time: int
    timeout: int
    max_depth: int | None = None
    max_moves: int | None = None


class OnlineEGTBConfig(BaseModel):
    enabled: bool
    min_time: int
    timeout: int


class OnlineMovesConfig(BaseModel):
    opening_explorer: OpeningExplorerConfig
    lichess_cloud: LichessCloudConfig
    chessdb: ChessDBConfig
    atomicdb: AtomicDBConfig
    online_egtb: OnlineEGTBConfig


class OfferDrawConfig(BaseModel):
    enabled: bool
    score: int
    consecutive_moves: int
    min_game_length: int
    against_humans: bool
    min_rating: int | None = None


class ResignConfig(BaseModel):
    enabled: bool
    score: int
    consecutive_moves: int
    against_humans: bool
    min_rating: int | None = None


class ChallengeOpponentConfig(BaseModel):
    bullet_with_increment_only: bool
    min_increment: int | None = None
    max_increment: int | None = None
    min_initial: int | None = None
    max_initial: int | None = None
    max_estimated_game_duration: int | None = None
    min_days: int | None = None
    allow_unlimited: bool = False
    variants: NoneToList = Field(default_factory=list)
    time_controls: NoneToList = Field(default_factory=list)
    modes: NoneToList = Field(default_factory=list)

    @field_validator("allow_unlimited", mode="before")
    @classmethod
    def _coerce_allow_unlimited(cls, value: Any) -> bool:
        return bool(value)


class ChallengeConfig(BaseModel):
    concurrency: int
    max_takebacks: int
    human: ChallengeOpponentConfig
    bot: ChallengeOpponentConfig


class CorrespondenceConfig(BaseModel):
    limits: Annotated[LimitConfig, BeforeValidator(_none_to_dict)] = Field(default_factory=LimitConfig)


class MatchmakingTypeConfig(BaseModel):
    tc: str
    rated: bool | None = None
    variant: (
        Literal[
            "standard",
            "chess960",
            "crazyhouse",
            "antichess",
            "atomic",
            "horde",
            "kingOfTheHill",
            "racingKings",
            "threeCheck",
        ]
        | None
    ) = None
    weight: float | None = None
    multiplier: int | None = None
    min_rating_diff: int | None = None
    max_rating_diff: int | None = None

    @field_validator("tc")
    @classmethod
    def _validate_tc(cls, value: str) -> str:
        if "+" not in value:
            raise ValueError('Field "tc" must be in "initial_minutes+increment_seconds" format.')

        return value


class MatchmakingConfig(BaseModel):
    delay: int
    timeout: int
    selection: Literal["weighted_random", "sequential", "cyclic"]
    types: Annotated[dict[str, MatchmakingTypeConfig], BeforeValidator(_stringify_dict_keys)]


class TournamentConfig(BaseModel):
    waiting_period: int
    tracked_users: NoneToList = Field(default_factory=list)
    tracked_teams: NoneToList = Field(default_factory=list)
    own_team: str | None = None
    variants: NoneToList = Field(default_factory=list)


class MessagesConfig(BaseModel):
    greeting: str | None = None
    goodbye: str | None = None
    greeting_spectators: str | None = None
    goodbye_spectators: str | None = None

    @field_validator("greeting", "goodbye", "greeting_spectators", "goodbye_spectators")
    @classmethod
    def _filter_printeval(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None and value.strip() == "!printeval":
            print(f'Ignoring message "{info.field_name}": "!printeval" is not allowed in messages.')
            return None

        return value
