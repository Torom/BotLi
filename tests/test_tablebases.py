from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import chess
import chess.chesstb
import pytest

from botli.config import Config
from botli.enums import TablebaseType
from botli.tablebases import Tablebases


@dataclass
class FakeChessTBProbe:
    wdl: int | None = None
    wdl50: int | None = None
    dtz: int | None = None
    dtm: int | None = None
    dtm50: int | None = None
    dtc: tuple[int, int] | None = None


def _make_tablebases(config: Config, *, has_mate: bool = False) -> Tablebases:
    return Tablebases(
        MagicMock(),
        config,
        config.syzygy["standard"],
        chess.Board(),
        lambda _t: True,
        lambda _s: None,
        lambda: has_mate,
    )


@pytest.mark.parametrize(
    ("value", "halfmove_clock", "expected"),
    [(10, 0, 2), (10, 90, 2), (10, 91, 1), (0, 50, 0), (-10, 90, -2), (-10, 91, -1)],
)
def test_value_to_wdl_boundaries(value: int, halfmove_clock: int, expected: int) -> None:
    assert Tablebases._value_to_wdl(value, halfmove_clock) == expected


def test_adjust_dtz_metric_rewards_zeroing_moves() -> None:
    assert Tablebases._adjust_dtz_metric(5, 2, 0) == 5 - 10_000
    assert Tablebases._adjust_dtz_metric(-5, -2, 0) == -5 + 10_000
    assert Tablebases._adjust_dtz_metric(5, 2, 10) == 5


async def test_chesstb_dtm50_and_all_metrics_displayed(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.chesstb.max_pieces = 6
    tbs = _make_tablebases(cfg)

    fake_tb = MagicMock()
    fake_tb.probe_wdl.return_value = -2
    fake_tb.probe.return_value = FakeChessTBProbe(wdl=-2, wdl50=-2, dtz=-5, dtm50=-12, dtc=(-2, -7))
    tbs.chesstb = fake_tb

    board = chess.Board("4k3/8/8/8/8/8/1Q6/4K3 w - - 0 1")
    res = await tbs.make_tablebase_move(board, TablebaseType.CHESSTB)

    assert res is not None
    assert res.is_draw is False
    assert res.is_lost is False
    assert "win" in res.public_message
    assert "DTZ: 5" in res.public_message
    assert "DTM: 12" in res.public_message
    assert "DTC: 7" in res.public_message


async def test_chesstb_dtz_fallback_and_cursed_win(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.chesstb.max_pieces = 6
    tbs = _make_tablebases(cfg)

    fake_tb = MagicMock()
    # raw_wdl = 2, wdl50 = 0 -> wdl = 1 (cursed win), dtm50 = -120 should NOT be used for wdl == 1
    fake_tb.probe_wdl.return_value = -2
    fake_tb.probe.return_value = FakeChessTBProbe(wdl=-2, wdl50=0, dtz=-8, dtm50=-120)
    tbs.chesstb = fake_tb

    board = chess.Board("4k3/8/8/8/8/8/1Q6/4K3 w - - 0 1")
    res = await tbs.make_tablebase_move(board, TablebaseType.CHESSTB)

    assert res is not None
    assert "cursed win" in res.public_message
    assert "DTZ: 8" in res.public_message
    assert "DTM:" not in res.public_message


async def test_chesstb_k_vs_k_returns_draw(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.chesstb.max_pieces = 6
    tbs = _make_tablebases(cfg)
    tbs.chesstb = MagicMock()

    board = chess.Board("8/8/8/8/8/2K5/8/k7 w - - 0 1")
    res = await tbs.make_tablebase_move(board, TablebaseType.CHESSTB)

    assert res is not None
    assert res.is_draw is True
    assert "draw" in res.public_message


async def test_chesstb_missing_table_and_missing_distance_raise(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.chesstb.max_pieces = 6
    tbs = _make_tablebases(cfg)

    fake_tb = MagicMock()
    fake_tb.probe.return_value = FakeChessTBProbe(wdl=None)
    tbs.chesstb = fake_tb

    board = chess.Board("4k3/8/8/8/8/8/1Q6/4K3 w - - 0 1")
    with pytest.raises(chess.chesstb.MissingTableError):
        tbs._probe_position(board, chess.Move.from_uci("c3d3"), TablebaseType.CHESSTB)

    fake_tb.probe.return_value = FakeChessTBProbe(wdl=-2, wdl50=-2, dtz=None, dtm50=None, dtm=None)
    with pytest.raises(chess.chesstb.MissingTableError):
        tbs._probe_position(board, chess.Move.from_uci("c3d3"), TablebaseType.CHESSTB)


async def test_drawn_endgame_prefers_fewest_opponent_draw_moves(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.syzygy["standard"].max_pieces = 6
    tbs = _make_tablebases(cfg)

    board = chess.Board("4k3/8/8/8/8/8/4R3/4K3 w - - 0 1")
    move_a = chess.Move.from_uci("e2e3")
    move_b = chess.Move.from_uci("e2d2")

    after_a = board.copy(stack=False)
    after_a.push(move_a)
    fen_a = after_a.fen().split(" ", 1)[0]

    after_b = board.copy(stack=False)
    after_b.push(move_b)
    fen_b = after_b.fen().split(" ", 1)[0]

    # move_a gives opponent 2 drawing replies; move_b gives opponent 1 drawing reply -> move_b preferred.
    b_replies = list(after_b.legal_moves)
    after_b_reply0 = after_b.copy(stack=False)
    after_b_reply0.push(b_replies[0])
    fen_b_reply0 = after_b_reply0.fen().split(" ", 1)[0]

    draw_fens = {fen_a, fen_b, fen_b_reply0}
    a_replies = list(after_a.legal_moves)
    for r in a_replies[:2]:
        tmp = after_a.copy(stack=False)
        tmp.push(r)
        draw_fens.add(tmp.fen().split(" ", 1)[0])

    fake_syzygy = MagicMock()

    def probe_by_fen(b: chess.Board) -> int:
        piece_fen = b.fen().split(" ", 1)[0]
        if piece_fen in draw_fens:
            return 0

        return 10

    fake_syzygy.probe_wdl.side_effect = probe_by_fen
    fake_syzygy.probe_dtz.side_effect = probe_by_fen
    tbs.syzygy = fake_syzygy

    res = tbs._probe_tablebase(board, [move_a, move_b], TablebaseType.SYZYGY)
    assert res.move == move_b
    fake_syzygy.probe_dtz.assert_not_called()


async def test_max_pieces_plus_one_capture_and_mate_score_guards(make_config: Callable[..., Config]) -> None:
    cfg = make_config()
    cfg.syzygy["standard"].max_pieces = 3
    tbs = _make_tablebases(cfg, has_mate=False)

    fake_syzygy = MagicMock()
    # Opponent loses in 4 -> distance = 4 -> wdl = 2
    fake_syzygy.probe_wdl.return_value = -2
    fake_syzygy.probe_dtz.return_value = -4
    tbs.syzygy = fake_syzygy

    # 4 pieces (max_pieces + 1) with a capture available -> probes captures and plays wdl == 2
    board_with_capture = chess.Board("8/8/8/8/8/2K5/1Q1p4/k7 w - - 0 1")
    res = await tbs.make_tablebase_move(board_with_capture, TablebaseType.SYZYGY)
    assert res is not None and res.move in {chess.Move.from_uci("b2d2"), chess.Move.from_uci("c3d2")}

    # 4 pieces (max_pieces + 1) when wdl is only 1 (cursed win, > 100 halfmoves after capture resets clock) -> ignored
    fake_syzygy.probe_wdl.return_value = -1
    fake_syzygy.probe_dtz.return_value = -101
    board_halfmove = chess.Board("8/8/8/8/8/2K5/1Q1p4/k7 w - - 10 1")
    assert await tbs.make_tablebase_move(board_halfmove, TablebaseType.SYZYGY) is None

    # Syzygy skipped when engine already has mate score
    tbs_mate = _make_tablebases(cfg, has_mate=True)
    tbs_mate.syzygy = fake_syzygy
    board_3pc = chess.Board("4k3/8/8/8/8/8/1Q6/4K3 w - - 0 1")
    assert await tbs_mate.make_tablebase_move(board_3pc, TablebaseType.SYZYGY) is None

    # Gaviota (with DTM) still plays even if engine has mate score
    cfg.gaviota.max_pieces = 5
    tbs_mate_gav = _make_tablebases(cfg, has_mate=True)
    fake_gaviota = MagicMock()
    fake_gaviota.probe_dtm.return_value = -5
    tbs_mate_gav.gaviota = fake_gaviota
    res_gav: Any = await tbs_mate_gav.make_tablebase_move(board_3pc, TablebaseType.GAVIOTA)
    assert res_gav is not None and "DTM: 5" in res_gav.public_message


async def test_chesstb_wdl_first_skips_full_probe_on_draws_and_non_best_moves(
    make_config: Callable[..., Config],
) -> None:
    cfg = make_config()
    cfg.chesstb.max_pieces = 6
    tbs = _make_tablebases(cfg)

    board = chess.Board("4k3/8/8/8/8/8/4R3/4K3 w - - 0 1")
    move_draw1 = chess.Move.from_uci("e2e3")
    move_draw2 = chess.Move.from_uci("e2d2")
    move_loss = chess.Move.from_uci("e2f2")

    fake_tb = MagicMock()
    fake_tb.probe_wdl.side_effect = lambda b: 2 if b.piece_at(chess.F2) else 0
    tbs.chesstb = fake_tb

    # Drawn position -> full probe() is NEVER called
    res_draw = tbs._probe_tablebase(board, [move_draw1, move_draw2, move_loss], TablebaseType.CHESSTB)
    assert res_draw.wdl == 0
    fake_tb.probe.assert_not_called()

    # Winning position -> full probe() called ONLY for the single winning candidate
    move_win = chess.Move.from_uci("e2e4")
    fake_tb.probe_wdl.side_effect = lambda b: -2 if b.piece_at(chess.E4) else 2
    fake_tb.probe.return_value = FakeChessTBProbe(wdl=-2, wdl50=-2, dtm50=-10)
    res_win = tbs._probe_tablebase(board, [move_win, move_loss, move_draw1], TablebaseType.CHESSTB)
    assert res_win.move == move_win
    assert fake_tb.probe.call_count == 1
