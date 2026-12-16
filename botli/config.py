import os
import subprocess
import sys
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, BeforeValidator, Field, model_validator

from botli.configs import (
    ChallengeConfig,
    CorrespondenceConfig,
    EngineConfig,
    MatchmakingConfig,
    MessagesConfig,
    NoneToList,
    OfferDrawConfig,
    OnlineMovesConfig,
    OpeningBooksConfig,
    ResignConfig,
    SyzygyConfig,
    TablebaseConfig,
    TournamentConfig,
)


def _get_version() -> str:
    try:
        output = subprocess.check_output(
            ["git", "show", "-s", "--date=format:%Y%m%d", "--format=%cd", "HEAD"], stderr=subprocess.DEVNULL
        )
        commit_date = output.decode("utf-8").strip()
        output = subprocess.check_output(["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL)
        commit_sha = output.decode("utf-8").strip()[:7]
        return f"{commit_date}-{commit_sha}"
    except (FileNotFoundError, subprocess.CalledProcessError):
        return "nogit"


def _normalize_usernames(value: Any) -> list[str]:
    if not value:
        return []

    return [username.lower() for username in value]


NormalizedUsernames = Annotated[list[str], BeforeValidator(_normalize_usernames)]


class Config(BaseModel):
    url: str = "https://lichess.org"
    token: str
    engines: dict[str, EngineConfig]
    syzygy: dict[str, SyzygyConfig]
    gaviota: TablebaseConfig
    chesstb: TablebaseConfig
    opening_books: OpeningBooksConfig
    online_moves: OnlineMovesConfig
    offer_draw: OfferDrawConfig
    resign: ResignConfig
    challenge: ChallengeConfig
    correspondence: CorrespondenceConfig
    matchmaking: MatchmakingConfig
    tournament: TournamentConfig
    messages: MessagesConfig = Field(default_factory=MessagesConfig)
    whitelist: NormalizedUsernames = Field(default_factory=list)
    blacklist: NormalizedUsernames = Field(default_factory=list)
    online_blacklists: NoneToList = Field(default_factory=list)
    version: str = Field(default_factory=_get_version)

    @classmethod
    def from_yaml(cls, yaml_path: str) -> "Config":
        with open(yaml_path, encoding="utf-8") as yaml_input:
            try:
                yaml_config = yaml.safe_load(yaml_input)
            except Exception as e:
                print(f"There appears to be a syntax problem with your {yaml_path}", file=sys.stderr)
                raise e

        if not isinstance(yaml_config, dict):
            raise TypeError(f'Config in "{yaml_path}" must be a YAML mapping.')

        return cls.model_validate(yaml_config)

    @model_validator(mode="before")
    @classmethod
    def _prepare_raw_config(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        data = dict(data)
        if not data.get("token") and "LICHESS_BOT_TOKEN" in os.environ:
            data["token"] = os.environ["LICHESS_BOT_TOKEN"]

        if data.get("messages") is None:
            data["messages"] = {}

        if isinstance(engines := data.get("engines"), dict):
            data["engines"] = cls._resolve_engines(engines)

        if isinstance(opening_books := data.get("opening_books"), dict):
            data["opening_books"] = cls._resolve_opening_books(opening_books, data.get("books") or {})

        return data

    @staticmethod
    def _resolve_engines(engines: dict[str, Any]) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for key, settings in engines.items():
            if not isinstance(settings, dict):
                resolved[key] = settings
                continue

            if "path" in settings:
                resolved[key] = {"key": key, **settings}
                continue

            engine_dir = settings.get("dir")
            engine_name = settings.get("name")
            if isinstance(engine_dir, str) and isinstance(engine_name, str):
                if not os.path.isdir(engine_dir):
                    raise ValueError(f'Your engine dir "{engine_dir}" is not a directory.')

                engine_path = os.path.abspath(os.path.join(engine_dir, engine_name))
                if not os.path.isfile(engine_path):
                    raise ValueError(f'The engine "{engine_path}" file does not exist.')

                if not os.access(engine_path, os.X_OK):
                    raise ValueError(
                        f'The engine "{engine_path}" doesnt have execute (x) permission. Try: chmod +x {engine_path}'
                    )

                resolved[key] = {**settings, "key": key, "path": engine_path, "name": None}
            else:
                resolved[key] = {**settings, "key": key}

        return resolved

    @staticmethod
    def _resolve_opening_books(opening_books: dict[str, Any], book_paths: Any) -> dict[str, Any]:
        if not opening_books.get("enabled"):
            return {"enabled": False, "priority": 0, "read_learn": None, "books": {}}

        raw_books = opening_books.get("books")
        if not isinstance(raw_books, dict):
            return opening_books

        defined_books = book_paths if isinstance(book_paths, dict) else {}
        resolved_books: dict[str, Any] = {}
        for section, settings in raw_books.items():
            if not isinstance(settings, dict):
                resolved_books[section] = settings
                continue

            names = settings.get("names")
            if isinstance(names, list):
                resolved_names: dict[str, str] = {}
                for book_name in names:
                    if book_name not in defined_books:
                        raise ValueError(f'The book "{book_name}" is not defined in the books section.')

                    book_path = defined_books[book_name]
                    if not isinstance(book_path, str) or not os.path.isfile(book_path):
                        raise ValueError(f'The book "{book_name}" at "{book_path}" does not exist.')

                    resolved_names[book_name] = book_path

                resolved_books[section] = {**settings, "names": resolved_names}
            else:
                resolved_books[section] = settings

        return {**opening_books, "books": resolved_books}
