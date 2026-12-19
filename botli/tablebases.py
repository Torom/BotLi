import functools
import time
from collections.abc import Awaitable, Callable, Iterable

import chess
import chess.chesstb
import chess.gaviota
import chess.syzygy

from botli.api import API
from botli.botli_dataclasses import MoveResponse, TablebaseResult
from botli.config import Config
from botli.configs import SyzygyConfig
from botli.enums import TablebaseType
from botli.formatting import format_egtb_info, format_move


class Tablebases:
    def __init__(
        self,
        api: API,
        config: Config,
        syzygy_config: SyzygyConfig,
        board: chess.Board,
        has_time: Callable[[float], bool],
        reduce_own_time: Callable[[float], None],
        has_mate_score: Callable[[], bool],
    ) -> None:
        self.api = api
        self.config = config
        self.syzygy_config = syzygy_config
        self._has_time = has_time
        self._reduce_own_time = reduce_own_time
        self._has_mate_score = has_mate_score

        self.chesstb = self._open_chesstb(board)
        self.syzygy = self._open_syzygy(board)
        self.gaviota = self._open_gaviota(board)

    def get_sources(self, board: chess.Board) -> list[Callable[[], Awaitable[MoveResponse | None]]]:
        sources: list[Callable[[], Awaitable[MoveResponse | None]]] = []

        if self.chesstb:
            sources.append(functools.partial(self.make_tablebase_move, board, TablebaseType.CHESSTB))

        if self.gaviota:
            sources.append(functools.partial(self.make_tablebase_move, board, TablebaseType.GAVIOTA))

        if self.syzygy:
            sources.append(functools.partial(self.make_tablebase_move, board, TablebaseType.SYZYGY))

        if self.config.online_moves.online_egtb.enabled and board.uci_variant in {"chess", "antichess", "atomic"}:
            sources.append(functools.partial(self.make_online_egtb_move, board))

        return sources

    async def make_tablebase_move(self, board: chess.Board, tb_type: TablebaseType) -> MoveResponse | None:
        match tb_type:
            case TablebaseType.CHESSTB:
                max_pieces = self.config.chesstb.max_pieces
                label = "ChessTB:"
            case TablebaseType.GAVIOTA:
                max_pieces = self.config.gaviota.max_pieces
                label = "Gaviota:"
            case TablebaseType.SYZYGY:
                max_pieces = self.syzygy_config.max_pieces
                label = "Syzygy: "

        match board.piece_count():
            case pieces if pieces > max_pieces + 1:
                return
            case pieces if pieces == max_pieces + 1:
                if self._has_mate_score():
                    return

                try:
                    result = self._probe_tablebase(board, board.generate_legal_captures(), tb_type)
                except KeyError:
                    return

                if result.wdl < 2:
                    return
            case _:
                if tb_type == TablebaseType.SYZYGY and self._has_mate_score():
                    return

                try:
                    result = self._probe_tablebase(board, board.generate_legal_moves(), tb_type)
                except KeyError:
                    return

        if result.dtm is None and self._has_mate_score():
            return

        match result.wdl:
            case 2:
                outcome, offer_draw, resign = "win", False, False
            case 1:
                if result.dtz is None:
                    return

                outcome, offer_draw, resign = "cursed win", False, False
            case 0:
                outcome, offer_draw, resign = "draw", True, False
            case -1:
                if result.dtz is None:
                    return

                outcome, offer_draw, resign = "blessed loss", True, False
            case -2:
                outcome, offer_draw, resign = "loss", False, True
            case _:
                return

        egtb_info = format_egtb_info(outcome, result.dtz, result.dtm, result.dtc)
        message = f"{label} {format_move(board, result.move):14} {egtb_info}"
        return MoveResponse(result.move, message, is_draw=offer_draw, is_lost=resign)

    async def make_online_egtb_move(self, board: chess.Board) -> MoveResponse | None:
        max_pieces = 8 if board.uci_variant == "chess" else 7
        match board.piece_count():
            case pieces if pieces > max_pieces + 1:
                return
            case pieces if pieces == max_pieces + 1:
                if not any(board.generate_legal_captures()):
                    return

        if not self._has_time(self.config.online_moves.online_egtb.min_time) or self._has_mate_score():
            return

        variant = "standard" if board.uci_variant == "chess" else board.uci_variant
        assert variant

        start_time = time.perf_counter()
        response = await self.api.get_egtb(board.fen(), variant, self.config.online_moves.online_egtb.timeout)
        if response is None:
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        outcome: str = response["category"]
        if outcome == "unknown":
            return

        uci_move: str = response["moves"][0]["uci"]
        dtz: int | None = -response["moves"][0]["dtz"] if response["moves"][0]["dtz"] is not None else None
        dtm: int | None = -response["moves"][0]["dtm"] if response["moves"][0]["dtm"] is not None else None
        dtc: int | None = -response["moves"][0]["dtc"] if response["moves"][0]["dtc"] is not None else None
        offer_draw = outcome in {"draw", "blessed loss"}
        resign = outcome == "loss"
        move = chess.Move.from_uci(uci_move)
        message = f"EGTB:    {format_move(board, move):14} {format_egtb_info(outcome, dtz, dtm, dtc)}"
        return MoveResponse(move, message, is_draw=offer_draw, is_lost=resign)

    def _probe_tablebase(
        self, board: chess.Board, moves: Iterable[chess.Move], tb_type: TablebaseType
    ) -> TablebaseResult:
        if tb_type == TablebaseType.GAVIOTA:
            return self._probe_tablebase_single_pass(board, moves, tb_type)

        board_copy = board.copy(stack=False)
        best_raw_wdl = -3
        candidate_moves: list[chess.Move] = []

        for move in moves:
            board_copy.push(move)

            if board_copy.is_checkmate():
                return TablebaseResult(move, 2, dtm=0)

            raw_wdl = self._probe_wdl(board_copy, tb_type)
            if raw_wdl > best_raw_wdl:
                best_raw_wdl = raw_wdl
                candidate_moves = [move]
            elif raw_wdl == best_raw_wdl:
                candidate_moves.append(move)

            board_copy.pop()

        if not candidate_moves:
            return TablebaseResult(chess.Move.null(), -2, 1_000_000)

        if best_raw_wdl == 0:
            return self._select_best_draw_move(board_copy, candidate_moves, tb_type)

        best = TablebaseResult(chess.Move.null(), -2, 1_000_000)
        for move in candidate_moves:
            board_copy.push(move)
            current = self._probe_position(board_copy, move, tb_type)
            if not best.move or current.wdl > best.wdl or (current.wdl == best.wdl and current.metric < best.metric):
                best = current
            board_copy.pop()

        return best

    def _select_best_draw_move(
        self, board_copy: chess.Board, candidate_moves: list[chess.Move], tb_type: TablebaseType
    ) -> TablebaseResult:
        if len(candidate_moves) == 1:
            return TablebaseResult(candidate_moves[0], 0)

        best_move = candidate_moves[0]
        best_opponent_draw_moves = 1_000_000

        for move in candidate_moves:
            board_copy.push(move)
            opponent_draw_moves = 0
            for opponent_move in board_copy.legal_moves:
                board_copy.push(opponent_move)

                if self._probe_wdl(board_copy, tb_type) == 0:
                    opponent_draw_moves += 1

                board_copy.pop()

            if opponent_draw_moves < best_opponent_draw_moves:
                best_move = move
                best_opponent_draw_moves = opponent_draw_moves

            board_copy.pop()

        return TablebaseResult(best_move, 0)

    def _probe_tablebase_single_pass(
        self, board: chess.Board, moves: Iterable[chess.Move], tb_type: TablebaseType
    ) -> TablebaseResult:
        best = TablebaseResult(chess.Move.null(), -2, 1_000_000)
        best_opponent_draw_moves = 0

        board_copy = board.copy(stack=False)

        for move in moves:
            board_copy.push(move)

            if board_copy.is_checkmate():
                return TablebaseResult(move, 2, dtm=0)

            current = self._probe_position(board_copy, move, tb_type)

            opponent_draw_moves = 0
            if best.wdl <= 0 and current.wdl == 0:
                for opponent_move in board_copy.legal_moves:
                    board_copy.push(opponent_move)

                    if self._probe_wdl(board_copy, tb_type) == 0:
                        opponent_draw_moves += 1

                    board_copy.pop()

            is_better = (
                not best.move
                or current.wdl > best.wdl
                or (
                    current.wdl == best.wdl
                    and (
                        opponent_draw_moves < best_opponent_draw_moves
                        if current.wdl == 0
                        else current.metric < best.metric
                    )
                )
            )
            if is_better:
                best = current
                best_opponent_draw_moves = opponent_draw_moves

            board_copy.pop()

        return best

    def _probe_wdl(self, board: chess.Board, tb_type: TablebaseType) -> int:
        match tb_type:
            case TablebaseType.GAVIOTA:
                assert self.gaviota
                distance = -self.gaviota.probe_dtm(board)
                return self._value_to_wdl(distance, board.halfmove_clock)
            case TablebaseType.SYZYGY:
                assert self.syzygy
                return -self.syzygy.probe_wdl(board)
            case TablebaseType.CHESSTB:
                if board.piece_count() <= 2:
                    return 0

                assert self.chesstb
                wdl = self.chesstb.probe_wdl(board)
                if wdl is None:
                    raise chess.chesstb.MissingTableError("Position not in ChessTB")

                return -wdl

    def _probe_position(self, board: chess.Board, move: chess.Move, tb_type: TablebaseType) -> TablebaseResult:
        match tb_type:
            case TablebaseType.GAVIOTA:
                assert self.gaviota
                distance = -self.gaviota.probe_dtm(board)
                wdl = self._value_to_wdl(distance, board.halfmove_clock)
                return TablebaseResult(move, wdl, distance, dtm=distance)
            case TablebaseType.SYZYGY:
                assert self.syzygy
                distance = -self.syzygy.probe_dtz(board)
                wdl = self._value_to_wdl(distance, board.halfmove_clock)
                metric = self._adjust_dtz_metric(distance, wdl, board.halfmove_clock)
                return TablebaseResult(move, wdl, metric, dtz=distance)
            case TablebaseType.CHESSTB:
                if board.piece_count() <= 2:
                    return TablebaseResult(move, 0)

                assert self.chesstb
                probe = self.chesstb.probe(board)
                if probe.wdl is None:
                    raise chess.chesstb.MissingTableError("Position not in ChessTB")

                raw_wdl = -probe.wdl
                if probe.wdl50 == 0 and abs(raw_wdl) == 2:
                    wdl = raw_wdl // 2
                elif probe.wdl50 is None and probe.dtm is not None:
                    wdl = self._value_to_wdl(-probe.dtm, board.halfmove_clock)
                else:
                    wdl = raw_wdl

                dtz = -probe.dtz if probe.dtz is not None else None
                dtc = -probe.dtc[1] if probe.dtc is not None else None

                if probe.dtm50 is not None and wdl in {2, -2}:
                    dtm = -probe.dtm50
                    return TablebaseResult(move, wdl, dtm, dtz=dtz, dtm=dtm, dtc=dtc)

                if dtz is not None:
                    metric = self._adjust_dtz_metric(dtz, wdl, board.halfmove_clock)
                    return TablebaseResult(move, wdl, metric, dtz=dtz, dtc=dtc)

                if probe.dtm50 is not None or probe.dtm is not None:
                    return TablebaseResult(move, wdl, dtc=dtc)

                raise chess.chesstb.MissingTableError("No distance table in ChessTB")

    @staticmethod
    def _adjust_dtz_metric(distance: int, wdl: int, halfmove_clock: int) -> int:
        if halfmove_clock == 0:
            if wdl < 0:
                return distance + 10_000

            if wdl > 0:
                return distance - 10_000

        return distance

    @staticmethod
    def _value_to_wdl(value: int, halfmove_clock: int) -> int:
        if value > 0:
            if value + halfmove_clock <= 100:
                return 2

            return 1

        if value < 0:
            if value - halfmove_clock >= -100:
                return -2

            return -1

        return 0

    def _open_chesstb(self, board: chess.Board) -> chess.chesstb.Tablebase | None:
        if not (self.config.chesstb.enabled and board.uci_variant == "chess" and self.config.chesstb.paths):
            return

        tablebase = chess.chesstb.open_tablebase(self.config.chesstb.paths[0])

        for path in self.config.chesstb.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    def _open_syzygy(self, board: chess.Board) -> chess.syzygy.Tablebase | None:
        if not (self.syzygy_config.enabled and self.syzygy_config.instant_play and self.syzygy_config.paths):
            return

        tablebase = chess.syzygy.open_tablebase(self.syzygy_config.paths[0], VariantBoard=type(board))

        for path in self.syzygy_config.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    def _open_gaviota(self, board: chess.Board) -> chess.gaviota.PythonTablebase | chess.gaviota.NativeTablebase | None:
        if not (self.config.gaviota.enabled and board.uci_variant == "chess" and self.config.gaviota.paths):
            return

        tablebase = chess.gaviota.open_tablebase(self.config.gaviota.paths[0])

        for path in self.config.gaviota.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    def close(self) -> None:
        if self.chesstb:
            self.chesstb.close()

        if self.syzygy:
            self.syzygy.close()

        if self.gaviota:
            self.gaviota.close()
