from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from botli.config import Config


def test_default_config_loads_via_from_yaml(default_config_dict: dict[str, Any], tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yml"
    cfg_path.write_text(yaml.safe_dump(default_config_dict), encoding="utf-8")

    cfg = Config.from_yaml(str(cfg_path))
    assert cfg.token == "XXXXXXXXXXXXXXXXXXXXXXXX"
    assert cfg.engines["standard"].name is None
    assert Path(cfg.engines["standard"].path).is_file()
    assert cfg.syzygy["standard"].paths == []
    assert cfg.opening_books.books == {}


def test_token_falls_back_to_env(default_config_dict: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    default_config_dict["token"] = ""
    monkeypatch.setenv("LICHESS_BOT_TOKEN", "env_secret_token")

    cfg = Config.model_validate(default_config_dict)
    assert cfg.token == "env_secret_token"


def test_int_move_overhead_multiplier_accepted_as_float(default_config_dict: dict[str, Any]) -> None:
    default_config_dict["engines"]["standard"]["move_overhead_multiplier"] = 2
    cfg = Config.model_validate(default_config_dict)
    assert cfg.engines["standard"].move_overhead_multiplier == 2.0


def test_numeric_matchmaking_type_keys_stringified(default_config_dict: dict[str, Any]) -> None:
    default_config_dict["matchmaking"]["types"] = {123: {"tc": "3+0"}}
    cfg = Config.model_validate(default_config_dict)
    assert "123" in cfg.matchmaking.types


def test_whitelist_and_blacklist_normalized_to_lowercase_sets(default_config_dict: dict[str, Any]) -> None:
    default_config_dict["whitelist"] = ["UserOne", "USERONE", "UserTwo"]
    default_config_dict["blacklist"] = ["BadBot", "badbot"]

    cfg = Config.model_validate(default_config_dict)
    assert cfg.whitelist == {"userone", "usertwo"}
    assert cfg.blacklist == {"badbot"}


def test_printeval_filtered_from_messages(default_config_dict: dict[str, Any]) -> None:
    default_config_dict["messages"]["greeting"] = " !printeval "
    cfg = Config.model_validate(default_config_dict)
    assert cfg.messages.greeting is None
    assert cfg.messages.goodbye == "Good game, see you next time."


def test_opening_books_validation_when_enabled(default_config_dict: dict[str, Any], tmp_path: Path) -> None:
    book_file = tmp_path / "book.bin"
    book_file.write_bytes(b"\x00" * 16)

    default_config_dict["books"] = {"MyBook": str(book_file)}
    default_config_dict["opening_books"] = {
        "enabled": True,
        "priority": 400,
        "books": {"standard": {"selection": "weighted_random", "names": ["MyBook"]}},
    }

    cfg = Config.model_validate(default_config_dict)
    assert cfg.opening_books.books["standard"].names == {"MyBook": str(book_file)}

    default_config_dict["opening_books"]["books"]["standard"]["names"] = ["UndefinedBook"]
    with pytest.raises(ValidationError):
        Config.model_validate(default_config_dict)

    default_config_dict["books"]["MissingBook"] = str(tmp_path / "missing.bin")
    default_config_dict["opening_books"]["books"]["standard"]["names"] = ["MissingBook"]
    with pytest.raises(ValidationError):
        Config.model_validate(default_config_dict)


def test_syzygy_and_tablebase_paths_checked_only_when_enabled(
    default_config_dict: dict[str, Any], tmp_path: Path
) -> None:
    tb_dir = tmp_path / "tb"
    tb_dir.mkdir()
    default_config_dict["syzygy"]["standard"] = {
        "enabled": True,
        "paths": [str(tb_dir)],
        "max_pieces": 6,
        "instant_play": True,
    }
    cfg = Config.model_validate(default_config_dict)
    assert cfg.syzygy["standard"].paths == [str(tb_dir.resolve())]

    default_config_dict["chesstb"] = {"enabled": True, "paths": [str(tmp_path / "nonexistent")], "max_pieces": 6}
    with pytest.raises(ValidationError):
        Config.model_validate(default_config_dict)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d["matchmaking"].__setitem__("selection", "invalid"),
        lambda d: d["matchmaking"]["types"]["blitz"].__setitem__("tc", "30"),
        lambda d: d["engines"]["standard"].__setitem__("name", "missing_binary"),
    ],
)
def test_invalid_configs_raise_validation_error(default_config_dict: dict[str, Any], mutator: Any) -> None:
    mutator(default_config_dict)
    with pytest.raises(ValidationError):
        Config.model_validate(default_config_dict)
