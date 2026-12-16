import time
from collections.abc import Callable
from operator import itemgetter
from typing import Any

import chess
import chess.engine

from botli.api import API
from botli.botli_dataclasses import GameInformation, MoveResponse
from botli.config import Config
from botli.configs import AtomicDBConfig, ChessDBConfig, LichessCloudConfig, OpeningExplorerConfig
from botli.enums import Variant
from botli.formatting import format_move, format_score
from botli.utils import is_repetition


class OnlineMoves:
    def __init__(
        self,
        api: API,
        config: Config,
        game_info: GameInformation,
        has_time: Callable[[float], bool],
        reduce_own_time: Callable[[float], None],
        has_book_moves: Callable[[], bool],
    ) -> None:
        self.api = api
        self.config = config
        self.game_info = game_info
        self._has_time = has_time
        self._reduce_own_time = reduce_own_time
        self._has_book_moves = has_book_moves

        self.opening_explorer_counter = 0
        self.out_of_opening_explorer_counter = 0
        self.cloud_counter = 0
        self.out_of_cloud_counter = 0
        self.chessdb_counter = 0
        self.out_of_chessdb_counter = 0
        self.atomicdb_counter = 0
        self.out_of_atomicdb_counter = 0

    def _can_query(
        self,
        board: chess.Board,
        source_config: OpeningExplorerConfig | LichessCloudConfig | ChessDBConfig | AtomicDBConfig,
        move_count: int,
        out_of_count: int,
    ) -> bool:
        if out_of_count >= 5:
            return False

        if source_config.only_without_book and self._has_book_moves():
            return False

        if source_config.max_moves is not None and move_count >= source_config.max_moves:
            return False

        if source_config.max_depth is not None and board.ply() >= source_config.max_depth:
            return False

        return self._has_time(source_config.min_time)

    async def make_opening_explorer_move(self, board: chess.Board) -> MoveResponse | None:
        explorer_config = self.config.online_moves.opening_explorer
        if board.fullmove_number > 25 or not self._can_query(
            board, explorer_config, self.opening_explorer_counter, self.out_of_opening_explorer_counter
        ):
            return

        if explorer_config.player:
            color = "white" if board.turn else "black"
            username = explorer_config.player
        elif explorer_config.anti:
            color = "black" if board.turn else "white"
            username = self.game_info.black_name if board.turn else self.game_info.white_name
        else:
            color = "white" if board.turn else "black"
            username = self.game_info.white_name if board.turn else self.game_info.black_name

        speeds = self.game_info.speed if self.game_info.variant == Variant.STANDARD else None
        modes = "rated" if self.game_info.rated else None

        start_time = time.perf_counter()
        response = await self.api.get_opening_explorer(
            username, board.fen(), self.game_info.variant, color, modes, speeds, explorer_config.timeout
        )
        if response is None:
            self.out_of_opening_explorer_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        game_count = response["white"] + response["draws"] + response["black"]
        if game_count < max(explorer_config.min_games, 1):
            self.out_of_opening_explorer_counter += 1
            return

        for move in response["moves"]:
            move["wins"] = move["white"] if board.turn else move["black"]
            move["losses"] = move["black"] if board.turn else move["white"]

        if explorer_config.only_with_wins:
            response["moves"] = list(filter(lambda move: move["wins"] > 0, response["moves"]))

            if not response["moves"]:
                self.out_of_opening_explorer_counter += 1
                return

        self.out_of_opening_explorer_counter = 0
        top_move = self._get_opening_explorer_top_move(response["moves"])
        move = chess.Move.from_uci(top_move["uci"])
        if not explorer_config.allow_repetitions and is_repetition(board, move):
            return

        self.opening_explorer_counter += 1
        public_message = f"Explore: {format_move(board, move):14}"
        private_message = (
            f"Performance: {top_move['performance']}      "
            f"WDL: {top_move['wins']}/{top_move['draws']}/{top_move['losses']}"
        )
        return MoveResponse(move, public_message, private_message=private_message)

    def _get_opening_explorer_top_move(self, moves: list[dict[str, Any]]) -> dict[str, Any]:
        if self.config.online_moves.opening_explorer.selection == "win_rate":

            def win_rate(move: dict[str, Any]) -> float:
                return move["wins"] / (move["white"] + move["draws"] + move["black"])

            def win_performance(move: dict[str, Any]) -> float:
                return (move["wins"] - move["losses"]) / (move["white"] + move["draws"] + move["black"])

            moves.sort(key=win_rate, reverse=True)
            return max(moves, key=win_performance)

        if self.config.online_moves.opening_explorer.anti:
            return min(moves, key=itemgetter("performance"))

        return max(moves, key=itemgetter("performance"))

    async def make_cloud_move(self, board: chess.Board) -> MoveResponse | None:
        cloud_config = self.config.online_moves.lichess_cloud
        if not self._can_query(board, cloud_config, self.cloud_counter, self.out_of_cloud_counter):
            return

        start_time = time.perf_counter()
        response = await self.api.get_cloud_eval(
            board.fen().replace("[", "/").replace("]", ""), self.game_info.variant, cloud_config.timeout
        )
        if response is None:
            self.out_of_cloud_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        if "error" in response:
            self.out_of_cloud_counter += 1
            return

        if response["depth"] < cloud_config.min_eval_depth:
            self.out_of_cloud_counter += 1
            return

        self.out_of_cloud_counter = 0
        pv = [chess.Move.from_uci(uci_move) for uci_move in response["pvs"][0]["moves"].split()]
        if not cloud_config.allow_repetitions and is_repetition(board, pv[0]):
            return

        self.cloud_counter += 1
        if "mate" in response["pvs"][0]:
            score = chess.engine.PovScore(chess.engine.Mate(response["pvs"][0]["mate"]), chess.WHITE)
        else:
            score = chess.engine.PovScore(chess.engine.Cp(response["pvs"][0]["cp"]), chess.WHITE)

        message = (
            f"Cloud:   {format_move(board, pv[0]):14} {format_score(score, board.turn)}    Depth: {response['depth']}"
        )
        return MoveResponse(pv[0], message, pv=pv, trusted_eval=cloud_config.trust_eval, score=score)

    async def make_chessdb_move(self, board: chess.Board) -> MoveResponse | None:
        chessdb_config = self.config.online_moves.chessdb
        if not self._can_query(board, chessdb_config, self.chessdb_counter, self.out_of_chessdb_counter):
            return

        if board.piece_count() <= 7:
            return

        start_time = time.perf_counter()
        response = await self.api.get_chessdb_eval(
            board.fen(shredder=board.chess960), chessdb_config.best_move, chessdb_config.timeout
        )
        if response is None:
            self.out_of_chessdb_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        if response["status"] != "ok":
            if response["status"] != "unknown":
                print(f"ChessDB: {response['status']}")
            self.out_of_chessdb_counter += 1
            return

        self.out_of_chessdb_counter = 0
        pv = [chess.Move.from_uci(uci_move) for uci_move in response["pv"]]
        if not chessdb_config.allow_repetitions and is_repetition(board, pv[0]):
            return

        self.chessdb_counter += 1
        score = chess.engine.PovScore(chess.engine.Cp(response["score"]), board.turn)

        message = (
            f"ChessDB: {format_move(board, pv[0]):14} {format_score(score, board.turn)}    Depth: {response['depth']}"
        )
        move = self._to_chess960(board, pv[0]) if board.chess960 else pv[0]
        return MoveResponse(move, message, pv=pv, trusted_eval=chessdb_config.trust_eval, score=score)

    async def make_atomicdb_move(self, board: chess.Board) -> MoveResponse | None:
        atomicdb_config = self.config.online_moves.atomicdb
        if not self._can_query(board, atomicdb_config, self.atomicdb_counter, self.out_of_atomicdb_counter):
            return

        start_time = time.perf_counter()
        response = await self.api.get_atomicdb_eval(board.fen(), atomicdb_config.timeout)
        if response is None:
            self.out_of_atomicdb_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        if response["best_move"] is None:
            self.out_of_atomicdb_counter += 1
            return

        self.out_of_atomicdb_counter = 0
        move = chess.Move.from_uci(response["best_move"])
        if not atomicdb_config.allow_repetitions and is_repetition(board, move):
            return

        self.atomicdb_counter += 1
        if mate := response["moves"][0].get("mate", None):
            score = chess.engine.PovScore(chess.engine.Mate(mate), board.turn)
        else:
            score = chess.engine.PovScore(chess.engine.Cp(response["score"]), board.turn)

        message = (
            f"AtomicD: {format_move(board, move):14} {format_score(score, board.turn)}    "
            f"Depth: {response['backed_plies']}"
        )
        return MoveResponse(move, message, trusted_eval=atomicdb_config.trust_eval, score=score)

    @staticmethod
    def _to_chess960(board: chess.Board, move: chess.Move) -> chess.Move:
        if move.from_square == chess.E1 and board.kings & chess.BB_E1:
            if move.to_square == chess.G1 and not board.rooks & chess.BB_G1:
                return chess.Move(chess.E1, chess.H1)

            if move.to_square == chess.C1 and not board.rooks & chess.BB_C1:
                return chess.Move(chess.E1, chess.A1)

        elif move.from_square == chess.E8 and board.kings & chess.BB_E8:
            if move.to_square == chess.G8 and not board.rooks & chess.BB_G8:
                return chess.Move(chess.E8, chess.H8)

            if move.to_square == chess.C8 and not board.rooks & chess.BB_C8:
                return chess.Move(chess.E8, chess.A8)

        return move
