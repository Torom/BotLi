import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import chess
import chess.engine
import pytest

from botli.botli_dataclasses import ApiChallengeResponse, Challenge, ChallengeRequest, GameInformation
from botli.challenger import Challenger
from botli.config import Config
from botli.enums import ChallengeColor, DeclineReason, Variant
from botli.game import Game
from botli.game_manager import GameManager
from botli.lichess_game import LichessGame
from botli.online_moves import OnlineMoves


def _make_game(
    config: Config,
    game_info: GameInformation,
    *,
    is_our_turn: bool = False,
    is_abortable: bool = True,
    insufficient_material: bool = False,
    abort_ok: bool = True,
    claim_victory_ok: bool = True,
    claim_draw_ok: bool = True,
) -> tuple[Game, asyncio.Queue[dict[str, Any]], asyncio.Task[None]]:
    api = MagicMock()
    api.abort_game = AsyncMock(return_value=abort_ok)
    api.claim_victory = AsyncMock(return_value=claim_victory_ok)
    api.claim_draw = AsyncMock(return_value=claim_draw_ok)
    api.send_move = AsyncMock()
    api.resign_game = AsyncMock()

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    stream_task = asyncio.create_task(asyncio.sleep(10))

    lichess_game = MagicMock()
    lichess_game.is_our_turn = is_our_turn
    lichess_game.is_abortable = is_abortable
    lichess_game.has_insufficient_material = insufficient_material
    lichess_game.board = chess.Board()
    lichess_game.opponent = chess.engine.Opponent("Opponent", None, 2000, False)
    lichess_game.update.return_value = False
    lichess_game.close = AsyncMock()

    chatter = MagicMock()
    chatter.send_greetings = AsyncMock()
    chatter.send_goodbyes = AsyncMock()
    chatter.send_abortion_message = AsyncMock()
    chatter.send_crash_message = AsyncMock()
    chatter.handle_chat_message = AsyncMock()
    chatter.print_eval = AsyncMock()

    game = Game(api, config, "BotLi", queue, stream_task, game_info, lichess_game, chatter)
    return game, queue, stream_task


async def test_abortion_task_sets_opponent_unresponsive_only_on_success(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    info = make_game_info()

    game_ok, _, t1 = _make_game(cfg, info, abort_ok=True)
    await game_ok._abortion_task(0)
    assert game_ok.opponent_unresponsive is True
    t1.cancel()

    game_fail, _, t2 = _make_game(cfg, info, abort_ok=False)
    await game_fail._abortion_task(0)
    assert game_fail.opponent_unresponsive is False
    t2.cancel()


async def test_opponent_gone_claim_sets_unresponsive_only_when_api_succeeds(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    info = make_game_info()

    game_win, q1, _ = _make_game(cfg, info, insufficient_material=False, claim_victory_ok=True)
    await q1.put({"type": "opponentGone", "claimWinInSeconds": 0})
    await q1.put({"type": "gameState", "status": "timeout", "winner": "white"})
    await game_win._run_game()
    assert game_win.opponent_unresponsive is True

    game_draw, q2, _ = _make_game(cfg, info, insufficient_material=True, claim_draw_ok=True)
    await q2.put({"type": "opponentGone", "claimWinInSeconds": 0})
    await q2.put({"type": "gameState", "status": "timeout"})
    await game_draw._run_game()
    assert game_draw.opponent_unresponsive is True

    game_race, q3, _ = _make_game(cfg, info, insufficient_material=False, claim_victory_ok=False)
    await q3.put({"type": "opponentGone", "claimWinInSeconds": 0})
    await q3.put({"type": "gameState", "status": "mate", "winner": "white"})
    await game_race._run_game()
    assert game_race.opponent_unresponsive is False


async def test_print_result_message_never_marks_unresponsive_and_tracks_ejected_tournament(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    info = make_game_info(tournament_id="tour123")

    for state in (
        {"status": "noStart", "winner": "white"},
        {"status": "outoftime", "winner": "white"},
        {"status": "timeout", "winner": "white"},
        {"status": "timeout"},
        {"status": "aborted"},
        {"status": "mate", "winner": "white"},
    ):
        game, _, t = _make_game(cfg, info)
        game._print_result_message(state)
        assert game.opponent_unresponsive is False
        t.cancel()

    game_ejected, _, t_ej = _make_game(cfg, info)
    game_ejected._print_result_message({"status": "noStart", "winner": "black"})
    assert game_ejected.ejected_tournament == "tour123"
    t_ej.cancel()


async def test_compute_move_aborts_on_first_move_engine_crash_only_if_abortable(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    info = make_game_info()

    async def crash() -> Any:
        raise chess.engine.EngineTerminatedError("boom")

    game_abort, _, t1 = _make_game(cfg, info, is_abortable=True)
    abort_mock = AsyncMock(return_value=True)
    game_abort.api.abort_game = abort_mock
    assert await game_abort._compute_move(crash) is None
    abort_mock.assert_awaited_once_with("game1234")
    t1.cancel()

    game_raise, _, t2 = _make_game(cfg, info, is_abortable=False)
    with pytest.raises(chess.engine.EngineTerminatedError):
        await game_raise._compute_move(crash)
    t2.cancel()


async def test_lichess_game_source_move_stops_pondering_and_records_trusted_score(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    cfg.online_moves.lichess_cloud.enabled = True
    cfg.online_moves.lichess_cloud.trust_eval = True
    cfg.online_moves.lichess_cloud.min_eval_depth = 15

    api = MagicMock()
    api.get_cloud_eval = AsyncMock(return_value={"depth": 20, "pvs": [{"moves": "e2e4 e7e5", "cp": 35}]})

    engine = MagicMock()
    engine.stop_pondering = AsyncMock()
    engine.close = AsyncMock()

    game = LichessGame(api, cfg, "BotLi", make_game_info(), chess.Board(), cfg.syzygy["standard"], "standard", engine)
    move = await game.make_source_move()

    assert move is not None and move.uci_move == "e2e4"
    engine.stop_pondering.assert_awaited_once()
    assert len(game.scores) == 1
    assert game.scores[0].white().score() == 35

    # Untrusted score is not appended
    cfg.online_moves.lichess_cloud.trust_eval = False
    api.get_cloud_eval = AsyncMock(return_value={"depth": 20, "pvs": [{"moves": "f1b5 a7a6", "cp": 40}]})
    game.board.push_uci("e7e5")
    game.board.push_uci("g1f3")
    game.board.push_uci("b8c6")
    await game.make_source_move()
    assert len(game.scores) == 1
    await game.close()


def test_offer_draw_and_resign_time_pressure_and_score_guards(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    cfg.offer_draw.enabled = True
    cfg.offer_draw.min_game_length = 2
    cfg.offer_draw.consecutive_moves = 2
    cfg.resign.enabled = True
    cfg.resign.consecutive_moves = 2

    board = chess.Board()
    for uci in ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6"):
        board.push_uci(uci)

    game = LichessGame(
        MagicMock(), cfg, "BotLi", make_game_info(increment_ms=0), board, cfg.syzygy["standard"], "standard", None
    )
    game.scores = [
        chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE),
        chess.engine.PovScore(chess.engine.Cp(5), chess.WHITE),
    ]
    assert game._offer_draw() is True

    # Opponent under 30s without increment -> never offer draw or resign
    game.white_time = 100.0
    game.black_time = 20.0
    assert game._offer_draw() is False
    assert game._resign() is False

    # Losing scores when opponent has plenty of time -> resign
    game.black_time = 150.0
    game.scores = [
        chess.engine.PovScore(chess.engine.Cp(-1200), chess.WHITE),
        chess.engine.PovScore(chess.engine.Cp(-1500), chess.WHITE),
    ]
    assert game._resign() is True


async def test_online_moves_chess960_castling_and_deduction(
    make_config: Callable[..., Config], make_game_info: Callable[..., GameInformation]
) -> None:
    cfg = make_config()
    cfg.online_moves.chessdb.enabled = True
    api = MagicMock()
    api.get_chessdb_eval = AsyncMock(return_value=None)

    deductions: list[float] = []
    om = OnlineMoves(api, cfg, make_game_info(), lambda _t: True, deductions.append, lambda: False)

    # Full board (>= 8 pieces): returns None, deducts elapsed time, increments counter up to 5
    board = chess.Board()
    for _ in range(5):
        assert await om.make_chessdb_move(board) is None
    assert om.out_of_chessdb_counter == 5
    assert len(deductions) == 5

    # After 5 misses, API is no longer queried
    await om.make_chessdb_move(board)
    assert api.get_chessdb_eval.await_count == 5

    # Chess960 castling translation: e1g1 -> e1h1 when king on e1, rook on h1 (no rook on g1)
    board_960 = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", chess960=True)
    assert OnlineMoves._to_chess960(board_960, chess.Move.from_uci("e1g1")) == chess.Move.from_uci("e1h1")
    assert OnlineMoves._to_chess960(board_960, chess.Move.from_uci("e1c1")) == chess.Move.from_uci("e1a1")


async def test_game_manager_declines_queued_challenges_from_unresponsive_opponent(
    make_config: Callable[..., Config],
) -> None:
    cfg = make_config()
    api = MagicMock()
    api.decline_challenge = AsyncMock(return_value=True)
    gm = GameManager(api, cfg, "BotLi")

    gm.open_challenges = [
        Challenge("c1", "UnresponsiveUser", 1, False),
        Challenge("c2", "OtherUser", 1, False),
        Challenge("c3", "UnresponsiveUser", 2, True),
    ]
    fake_game = MagicMock()
    fake_game.run = AsyncMock()
    fake_game.info.id_ = "g1"
    fake_game.info.opponent_is_bot = False
    fake_game.info.tournament_id = None
    fake_game.was_aborted = False
    fake_game.ejected_tournament = None
    fake_game.opponent_unresponsive = True
    fake_game.lichess_game.opponent.name = "UnresponsiveUser"

    await gm._run_game_task(fake_game)

    assert [c.challenge_id for c in gm.open_challenges] == ["c2"]
    assert api.decline_challenge.await_args_list == [(("c1", DeclineReason.LATER),), (("c3", DeclineReason.LATER),)]


async def test_game_manager_correspondence_slots_and_challenger_sentinel(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.challenge.concurrency = 1
    api = MagicMock()
    gm = GameManager(api, cfg, "BotLi")

    assert gm.is_busy is False
    gm.reserved_game_spots = 1
    assert gm.is_busy is True

    gm.reserved_game_spots = 0
    entered = asyncio.Event()
    release = asyncio.Event()

    async def worker() -> None:
        async with gm.correspondence_slot():
            entered.set()
            await release.wait()

    task = asyncio.create_task(worker())
    await asyncio.sleep(0)
    gm._grant_correspondence_slots()
    await entered.wait()
    assert gm.active_correspondence_moves == 1
    assert gm.is_busy is True

    release.set()
    await task
    assert gm.active_correspondence_moves == 0

    # Challenger.create exits cleanly on None sentinel
    async def empty_create_challenge(_req: ChallengeRequest, queue: asyncio.Queue[ApiChallengeResponse | None]) -> None:
        try:
            return
        finally:
            queue.put_nowait(None)

    chal_api = MagicMock()
    chal_api.create_challenge = empty_create_challenge
    challenger = Challenger(chal_api)
    req = ChallengeRequest("opp", 60, 1, True, ChallengeColor.WHITE, Variant.STANDARD, 10)
    resp = await asyncio.wait_for(challenger.create(req), timeout=1.0)
    assert resp.success is False
