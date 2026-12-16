import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import chess
import chess.engine
import pytest

from botli.botli_dataclasses import GameInformation
from botli.config import Config
from botli.configs import BooksConfig, EngineConfig, LimitConfig, OpeningBooksConfig, SyzygyConfig, TablebaseConfig
from botli.engine import Engine
from botli.enums import TablebaseType
from botli.lichess_game import LichessGame
from botli.opening_book import OpeningBook
from botli.tablebases import Tablebases

pytestmark = pytest.mark.integration

ENDGAME_FEN = "4k3/8/8/8/8/8/1Q6/4K3 w - - 0 1"


def _get_env_file(env_var: str) -> Path:
    raw = os.environ.get(env_var)
    if not raw:
        pytest.skip(f"{env_var} is not set")

    path = Path(raw)
    if not path.is_file():
        pytest.skip(f"{env_var} does not exist: {path}")

    return path


def _get_tb_dir(env_var: str) -> Path:
    raw = os.environ.get(env_var)
    if not raw:
        pytest.skip(f"{env_var} is not set")

    path = Path(raw)
    if not path.is_dir():
        pytest.skip(f"{env_var} is not a directory: {path}")

    return path


def _make_engine_config(engine_path: Path) -> EngineConfig:
    return EngineConfig(
        key="standard",
        dir=str(engine_path.parent),
        path=str(engine_path),
        ponder=True,
        silence_stderr=True,
        skip_test=False,
        move_overhead_multiplier=1.0,
        uci_options={"Threads": 1, "Hash": 16},
        limits=LimitConfig(depth=4),
    )


async def test_real_engine_lifecycle() -> None:
    engine_path = _get_env_file("BOTLI_TEST_ENGINE")
    engine_config = _make_engine_config(engine_path)

    await Engine.test(engine_config)
    assert engine_config.name

    opponent = chess.engine.Opponent("StockfishOpponent", "BOT", 2500, True)
    engine = await Engine.from_config(engine_config, SyzygyConfig(enabled=False), opponent)
    try:
        board = chess.Board()
        board.push_uci("e2e4")
        board.push_uci("e7e5")

        move, info = await engine.make_move(board, 60.0, 60.0, 1.0)
        assert move in board.legal_moves
        assert "score" in info
        await engine.stop_pondering()
        assert engine.is_pondering is False
    finally:
        await engine.close()


async def test_real_engine_with_lichess_game(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    engine_path = _get_env_file("BOTLI_TEST_ENGINE")
    cfg = make_config()
    cfg.engines["standard"] = _make_engine_config(engine_path)

    game_info = make_game_info()
    game = await LichessGame.acreate(MagicMock(), cfg, "BotLi", game_info)
    try:
        lichess_move = await game.make_engine_move()
        move = chess.Move.from_uci(lichess_move.uci_move)
        assert game.board.move_stack[-1] == move
        assert len(game.scores) == 1
        assert "Engine:" in lichess_move.message
    finally:
        await game.close()


async def test_real_syzygy_tablebase(make_config: Callable[..., Config]) -> None:
    tb_dir = _get_tb_dir("BOTLI_TEST_SYZYGY_DIR")
    cfg = make_config()
    cfg.syzygy["standard"] = SyzygyConfig(enabled=True, paths=[str(tb_dir)], max_pieces=3, instant_play=True)

    board = chess.Board(ENDGAME_FEN)
    tbs = Tablebases(MagicMock(), cfg, cfg.syzygy["standard"], board, lambda _t: True, lambda _s: None, lambda: False)
    try:
        assert tbs.syzygy is not None
        res = await tbs.make_tablebase_move(board, TablebaseType.SYZYGY)
        assert res is not None
        assert res.move in board.legal_moves
        assert "Syzygy:" in res.public_message
        assert "win" in res.public_message
        assert "DTZ:" in res.public_message
        assert res.is_draw is False
        assert res.is_lost is False
    finally:
        tbs.close()


async def test_real_chesstb_tablebase(make_config: Callable[..., Config]) -> None:
    tb_dir = _get_tb_dir("BOTLI_TEST_CHESSTB_DIR")
    cfg = make_config()
    cfg.chesstb = TablebaseConfig(enabled=True, paths=[str(tb_dir)], max_pieces=3)

    board = chess.Board(ENDGAME_FEN)
    tbs = Tablebases(MagicMock(), cfg, cfg.syzygy["standard"], board, lambda _t: True, lambda _s: None, lambda: False)
    try:
        assert tbs.chesstb is not None
        res = await tbs.make_tablebase_move(board, TablebaseType.CHESSTB)
        assert res is not None
        assert res.move in board.legal_moves
        assert "ChessTB:" in res.public_message
        assert "win" in res.public_message
        if any(tb_dir.rglob("*.lzdtz")):
            assert "DTZ:" in res.public_message
        if any(tb_dir.rglob("*.lzdtm50")):
            assert "DTM:" in res.public_message
        assert res.is_draw is False
        assert res.is_lost is False
    finally:
        tbs.close()


async def test_real_gaviota_tablebase(make_config: Callable[..., Config]) -> None:
    tb_dir = _get_tb_dir("BOTLI_TEST_GAVIOTA_DIR")
    cfg = make_config()
    cfg.gaviota = TablebaseConfig(enabled=True, paths=[str(tb_dir)], max_pieces=3)

    board = chess.Board(ENDGAME_FEN)
    tbs = Tablebases(MagicMock(), cfg, cfg.syzygy["standard"], board, lambda _t: True, lambda _s: None, lambda: False)
    try:
        assert tbs.gaviota is not None
        res = await tbs.make_tablebase_move(board, TablebaseType.GAVIOTA)
        assert res is not None
        assert res.move in board.legal_moves
        assert "Gaviota:" in res.public_message
        assert "win" in res.public_message
        assert "DTM:" in res.public_message
        assert res.is_draw is False
        assert res.is_lost is False
    finally:
        tbs.close()


async def test_real_opening_book(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    book_path = _get_env_file("BOTLI_TEST_BOOK")
    cfg = make_config()
    cfg.opening_books = OpeningBooksConfig(
        enabled=True,
        priority=400,
        read_learn=False,
        books={"standard": BooksConfig(selection="best_move", names={"TestBook": str(book_path)})},
    )

    board = chess.Board()
    book = OpeningBook(cfg, make_game_info(), board, is_white=True)
    try:
        res = await book.make_move(board)
        assert res is not None
        assert res.move in board.legal_moves
        assert "Book:" in res.public_message
        assert "%" in res.private_message
        assert book.move_count == 1

        book.settings.max_moves = 1
        assert await book.make_move(board) is None
    finally:
        book.close()
