import functools
import itertools
import random
import struct
import time
from collections.abc import Awaitable, Callable, Iterable
from operator import itemgetter
from typing import Any

import chess
import chess.chesstb
import chess.engine
import chess.gaviota
import chess.polyglot
import chess.syzygy
from chess.variant import find_variant

from api import API
from botli_dataclasses import BookSettings, GameInformation, LichessMove, MoveResponse, MoveSource, TablebaseResult
from config import Config
from configs import EngineConfig, SyzygyConfig
from engine import Engine
from enums import TablebaseType, Variant


class LichessGame:
    def __init__(
        self,
        api: API,
        config: Config,
        username: str,
        game_info: GameInformation,
        board: chess.Board,
        syzygy_config: SyzygyConfig,
        engine_key: str,
        engine: Engine | None,
    ) -> None:
        self.api = api
        self.config = config
        self.game_info = game_info
        self.board = board
        self.syzygy_config = syzygy_config
        self.engine_key = engine_key
        self.white_time: float = self.game_info.state.get("wtime", 0) / 1000
        self.black_time: float = self.game_info.state.get("btime", 0) / 1000
        self.white_offered_draw: bool = self.game_info.state.get("wdraw", False)
        self.black_offered_draw: bool = self.game_info.state.get("bdraw", False)
        self.increment = (self.game_info.increment_ms or 0) / 1000
        self.is_white = self.game_info.white_name == username
        self.opponent = game_info.black_opponent if self.is_white else game_info.white_opponent
        self.book_settings = self._get_book_settings()
        self.chesstb_tablebase = self._get_chesstb_tablebase()
        self.syzygy_tablebase = self._get_syzygy_tablebase()
        self.gaviota_tablebase = self._get_gaviota_tablebase()
        self.move_sources = self._get_move_sources()

        self.opening_book_counter = 0
        self.opening_explorer_counter = 0
        self.out_of_opening_explorer_counter = 0
        self.cloud_counter = 0
        self.out_of_cloud_counter = 0
        self.chessdb_counter = 0
        self.out_of_chessdb_counter = 0
        self.atomicdb_counter = 0
        self.out_of_atomicdb_counter = 0
        self.move_overhead = self._get_move_overhead(config.engines[engine_key])
        self.engine = engine
        self.scores: list[chess.engine.PovScore] = []
        self.last_message = "No eval available yet."
        self.last_pv: list[chess.Move] = []

    @classmethod
    async def acreate(cls, api: API, config: Config, username: str, game_info: GameInformation) -> "LichessGame":
        board = cls._get_board(game_info)
        is_white = game_info.white_name == username
        engine_key = cls._get_engine_key(config, board, is_white, game_info)
        syzygy_config = cls._get_syzygy_config(config, board)
        engine = (
            None
            if game_info.is_correspondence
            else await Engine.from_config(
                config.engines[engine_key],
                syzygy_config,
                game_info.black_opponent if is_white else game_info.white_opponent,
            )
        )
        return cls(api, config, username, game_info, board, syzygy_config, engine_key, engine)

    @property
    def engine_name(self) -> str:
        return self.config.engines[self.engine_key].name or self.engine_key

    async def _get_engine(self) -> Engine:
        if self.engine is None:
            self.engine = await Engine.from_config(
                self.config.engines[self.engine_key],
                self.syzygy_config,
                self.opponent,
                self.game_info.is_correspondence,
                self.config.correspondence.limits,
            )
        return self.engine

    async def close_engine(self) -> None:
        if self.engine is not None:
            engine = self.engine
            self.engine = None
            await engine.close()

    @staticmethod
    def _get_board(game_info: GameInformation) -> chess.Board:
        if game_info.variant in {Variant.CHESS960, Variant.FROM_POSITION}:
            board = chess.Board(game_info.initial_fen, chess960=True)
        else:
            variant = find_variant(game_info.variant_name)
            board = variant()

        for uci_move in game_info.state["moves"].split():
            board.push_uci(uci_move)

        return board

    @staticmethod
    def _get_engine_key(config: Config, board: chess.Board, is_white: bool, game_info: GameInformation) -> str:
        suffixes: list[str] = []
        if game_info.tournament_id is not None:
            suffixes.append("tournament")
        suffixes.extend(
            (
                "human" if game_info.opponent_is_human else "bot",
                "white" if is_white else "black",
                "rated" if game_info.rated else "casual",
            )
        )

        def check_engine_key(base_name: str) -> str | None:
            for i in range(len(suffixes), -1, -1):
                for p in itertools.permutations(suffixes, i):
                    key = f"{base_name}_{'_'.join(p)}" if p else base_name
                    if key in config.engines:
                        return key

        if board.uci_variant == "chess":
            if game_info.variant == Variant.CHESS960:
                if key := check_engine_key("chess960"):
                    return key

            else:
                if key := check_engine_key(game_info.tc_str):
                    return key

                if key := check_engine_key(game_info.speed):
                    return key

        else:
            for alias in map(str.lower, board.aliases):
                if key := check_engine_key(alias):
                    return key

            if key := check_engine_key("variants"):
                return key

        if key := check_engine_key("standard"):
            return key

        raise RuntimeError(f'No suitable engine for "{board.uci_variant}" configured.')

    @classmethod
    def _get_syzygy_config(cls, config: Config, board: chess.Board) -> SyzygyConfig:
        match board.uci_variant:
            case "chess":
                return config.syzygy["standard"]
            case "antichess":
                return config.syzygy["antichess"]
            case "atomic":
                return config.syzygy["atomic"]
            case _:
                return SyzygyConfig(False, [], 0, False)

    async def make_move(self) -> LichessMove:
        if source_move := await self.make_source_move():
            return source_move

        return await self.make_engine_move()

    async def make_source_move(self) -> LichessMove | None:
        for move_source in self.move_sources:
            if move_response := await move_source():
                self.board.push(move_response.move)

                message = f"{move_response.public_message} {move_response.private_message}".strip()
                self.last_message = move_response.public_message
                self.last_pv = move_response.pv
                return LichessMove(
                    move_response.move.uci(),
                    self._offer_draw(move_response.trusted_eval, move_response.is_draw),
                    self._resign(move_response.trusted_eval, move_response.is_lost),
                    message,
                )

    async def make_engine_move(self) -> LichessMove:
        engine = await self._get_engine()
        move, info = await engine.make_move(self.board, *self.engine_times)

        if "score" in info:
            self.scores.append(info["score"])

        message = f"Engine:  {self._format_move(move):14} {self._format_engine_info(info)}"
        self.last_message = message
        self.last_pv = info.get("pv", [])

        self.board.push(move)

        return LichessMove(move.uci(), self._offer_draw(), self._resign(), message)

    def update(self, game_state_event: dict[str, Any]) -> bool:
        self.white_time = game_state_event.get("wtime", 0) / 1000
        self.black_time = game_state_event.get("btime", 0) / 1000
        self.white_offered_draw = game_state_event.get("wdraw", False)
        self.black_offered_draw = game_state_event.get("bdraw", False)

        moves = game_state_event["moves"].split()
        if len(moves) > len(self.board.move_stack):
            for uci_move in moves[len(self.board.move_stack) :]:
                self.board.push(chess.Move.from_uci(uci_move))
            return True

        return False

    async def takeback(self) -> None:
        self.board.pop()
        if self.is_our_turn:
            self.board.pop()
        self.last_pv.clear()

    @property
    def is_our_turn(self) -> bool:
        return self.is_white == self.board.turn

    @property
    def is_abortable(self) -> bool:
        return len(self.board.move_stack) < 2

    @property
    def has_insufficient_material(self) -> bool:
        return self.board.has_insufficient_material(self.is_white)

    @property
    def own_time(self) -> float:
        return self.white_time if self.is_white else self.black_time

    @property
    def opponent_time(self) -> float:
        return self.black_time if self.is_white else self.white_time

    @property
    def opponent_offered_draw(self) -> bool:
        return self.black_offered_draw if self.is_white else self.white_offered_draw

    @property
    def engine_times(self) -> tuple[float, float, float]:
        if self.is_white:
            if self.white_time > self.move_overhead:
                white_time = self.white_time - self.move_overhead
            else:
                white_time = self.white_time / 2.0

            return white_time, self.black_time, self.increment

        if self.black_time > self.move_overhead:
            black_time = self.black_time - self.move_overhead
        else:
            black_time = self.black_time / 2.0

        return self.white_time, black_time, self.increment

    async def close(self) -> None:
        await self.close_engine()

        for book_reader in self.book_settings.readers.values():
            book_reader.close()

        if self.chesstb_tablebase:
            self.chesstb_tablebase.close()

        if self.syzygy_tablebase:
            self.syzygy_tablebase.close()

        if self.gaviota_tablebase:
            self.gaviota_tablebase.close()

    def _offer_draw(self, is_trusted: bool = True, is_draw: bool | None = None) -> bool:
        if not self.config.offer_draw.enabled:
            return False

        if not self.opponent.is_engine and not self.config.offer_draw.against_humans:
            return False

        if (
            self.config.offer_draw.min_rating is not None
            and self.opponent.rating is not None
            and self.opponent.rating < self.config.offer_draw.min_rating
        ):
            return False

        if (
            not self.game_info.is_correspondence
            and not self.increment
            and self.opponent_time < 30.0
            and self.opponent_time < self.own_time
        ):
            return False

        if is_draw is not None:
            return is_draw

        if not is_trusted:
            return False

        subtrahend = not self.is_white and self.opponent_offered_draw
        if self.board.fullmove_number - subtrahend <= self.config.offer_draw.min_game_length:
            return False

        consecutive_moves = self.config.offer_draw.consecutive_moves
        if len(self.scores) < consecutive_moves or consecutive_moves <= 0:
            return False

        for score in self.scores[-consecutive_moves:]:
            if abs(score.relative.score(mate_score=40_000)) > self.config.offer_draw.score:
                return False

        return True

    def _resign(self, is_trusted: bool = True, is_lost: bool | None = None) -> bool:
        if not self.config.resign.enabled:
            return False

        if not self.opponent.is_engine and not self.config.resign.against_humans:
            return False

        if (
            self.config.resign.min_rating is not None
            and self.opponent.rating is not None
            and self.opponent.rating < self.config.resign.min_rating
        ):
            return False

        if (
            not self.game_info.is_correspondence
            and not self.increment
            and self.opponent_time < 30.0
            and self.opponent_time < self.own_time
        ):
            return False

        if is_lost is not None:
            return is_lost

        if not is_trusted:
            return False

        consecutive_moves = self.config.resign.consecutive_moves
        if len(self.scores) < consecutive_moves or consecutive_moves <= 0:
            return False

        for score in self.scores[-consecutive_moves:]:
            if score.relative.score(mate_score=40_000) > self.config.resign.score:
                return False

        return True

    async def _make_book_move(self) -> MoveResponse | None:
        if self.book_settings.max_depth is not None and self.board.ply() >= self.book_settings.max_depth:
            return

        if self.book_settings.max_moves is not None and self.opening_book_counter >= self.book_settings.max_moves:
            return

        for name, book_reader in self.book_settings.readers.items():
            try:
                entries = list(book_reader.find_all(self.board))
            except struct.error:
                print(f'Skipping book "{name}" due to error.')
                continue

            if not entries:
                continue

            match self.book_settings.selection:
                case "weighted_random":
                    entries.sort(key=lambda entry: random.random() ** (1.0 / entry.weight), reverse=True)
                case "uniform_random":
                    random.shuffle(entries)
                case "best_move":
                    entries.sort(key=lambda entry: entry.weight, reverse=True)

            for entry in entries:
                if self.book_settings.allow_repetitions or not self._is_repetition(entry.move):
                    break
            else:
                continue

            self.opening_book_counter += 1
            weight = entry.weight / sum(entry.weight for entry in entries) * 100.0
            learn = entry.learn if self.config.opening_books.read_learn else 0
            name_str = name if len(self.book_settings.readers) > 1 else ""
            public_message = f"Book:    {self._format_move(entry.move):14}"
            private_message = f"{self._format_book_info(weight, learn)}    {name_str}"
            return MoveResponse(entry.move, public_message, private_message=private_message)

    def _get_book_settings(self) -> BookSettings:
        if not self.config.opening_books.enabled:
            return BookSettings()

        key = self._get_book_key()
        if not key:
            return BookSettings()

        books_config = self.config.opening_books.books[key]
        return BookSettings(
            books_config.selection,
            books_config.max_depth,
            books_config.max_moves,
            books_config.allow_repetitions,
            {name: chess.polyglot.open_reader(path) for name, path in books_config.names.items()},
        )

    def _get_book_key(self) -> str | None:
        suffixes: list[str] = []
        if self.game_info.tournament_id is not None:
            suffixes.append("tournament")
        suffixes.extend(
            (
                "human" if self.game_info.opponent_is_human else "bot",
                "white" if self.is_white else "black",
                "rated" if self.game_info.rated else "casual",
            )
        )

        def check_book_key(base_name: str) -> str | None:
            for i in range(len(suffixes), -1, -1):
                for p in itertools.permutations(suffixes, i):
                    key = f"{base_name}_{'_'.join(p)}" if p else base_name
                    if key in self.config.opening_books.books:
                        return key

        if self.board.uci_variant != "chess":
            for alias in map(str.lower, self.board.aliases):
                if key := check_book_key(alias):
                    return key

            return

        if self.game_info.variant == Variant.CHESS960:
            if key := check_book_key("chess960"):
                return key

        else:
            if key := check_book_key(self.game_info.tc_str):
                return key

            if key := check_book_key(self.game_info.speed):
                return key

        return check_book_key("standard")

    async def _make_opening_explorer_move(self) -> MoveResponse | None:
        if self.out_of_opening_explorer_counter >= 5:
            return

        if self.board.fullmove_number > 25:
            return

        if self.config.online_moves.opening_explorer.only_without_book and self.opening_book_counter > 0:
            return

        if (
            self.config.online_moves.opening_explorer.max_moves is not None
            and self.opening_explorer_counter >= self.config.online_moves.opening_explorer.max_moves
        ):
            return

        if (
            self.config.online_moves.opening_explorer.max_depth is not None
            and self.board.ply() >= self.config.online_moves.opening_explorer.max_depth
        ):
            return

        if not self._has_time(self.config.online_moves.opening_explorer.min_time):
            return

        if self.config.online_moves.opening_explorer.player:
            color = "white" if self.board.turn else "black"
            username = self.config.online_moves.opening_explorer.player
        elif self.config.online_moves.opening_explorer.anti:
            color = "black" if self.board.turn else "white"
            username = self.game_info.black_name if self.board.turn else self.game_info.white_name
        else:
            color = "white" if self.board.turn else "black"
            username = self.game_info.white_name if self.board.turn else self.game_info.black_name

        speeds = self.game_info.speed if self.game_info.variant == Variant.STANDARD else None
        modes = "rated" if self.game_info.rated else None

        start_time = time.perf_counter()
        response = await self.api.get_opening_explorer(
            username,
            self.board.fen(),
            self.game_info.variant,
            color,
            modes,
            speeds,
            self.config.online_moves.opening_explorer.timeout,
        )
        if response is None:
            self.out_of_opening_explorer_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        game_count = response["white"] + response["draws"] + response["black"]
        if game_count < max(self.config.online_moves.opening_explorer.min_games, 1):
            self.out_of_opening_explorer_counter += 1
            return

        for move in response["moves"]:
            move["wins"] = move["white"] if self.board.turn else move["black"]
            move["losses"] = move["black"] if self.board.turn else move["white"]

        if self.config.online_moves.opening_explorer.only_with_wins:
            response["moves"] = list(filter(lambda move: move["wins"] > 0, response["moves"]))

            if not response["moves"]:
                self.out_of_opening_explorer_counter += 1
                return

        self.out_of_opening_explorer_counter = 0
        top_move = self._get_opening_explorer_top_move(response["moves"])
        move = chess.Move.from_uci(top_move["uci"])
        if not self.config.online_moves.opening_explorer.allow_repetitions and self._is_repetition(move):
            return

        self.opening_explorer_counter += 1
        public_message = f"Explore: {self._format_move(move):14}"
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

    async def _make_cloud_move(self) -> MoveResponse | None:
        if self.out_of_cloud_counter >= 5:
            return

        if self.config.online_moves.lichess_cloud.only_without_book and self.opening_book_counter > 0:
            return

        if (
            self.config.online_moves.lichess_cloud.max_moves is not None
            and self.cloud_counter >= self.config.online_moves.lichess_cloud.max_moves
        ):
            return

        if (
            self.config.online_moves.lichess_cloud.max_depth is not None
            and self.board.ply() >= self.config.online_moves.lichess_cloud.max_depth
        ):
            return

        if not self._has_time(self.config.online_moves.lichess_cloud.min_time):
            return

        start_time = time.perf_counter()
        response = await self.api.get_cloud_eval(
            self.board.fen().replace("[", "/").replace("]", ""),
            self.game_info.variant,
            self.config.online_moves.lichess_cloud.timeout,
        )
        if response is None:
            self.out_of_cloud_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        if "error" in response:
            self.out_of_cloud_counter += 1
            return

        if response["depth"] < self.config.online_moves.lichess_cloud.min_eval_depth:
            self.out_of_cloud_counter += 1
            return

        self.out_of_cloud_counter = 0
        pv = [chess.Move.from_uci(uci_move) for uci_move in response["pvs"][0]["moves"].split()]
        if not self.config.online_moves.lichess_cloud.allow_repetitions and self._is_repetition(pv[0]):
            return

        self.cloud_counter += 1
        if "mate" in response["pvs"][0]:
            score = chess.engine.PovScore(chess.engine.Mate(response["pvs"][0]["mate"]), chess.WHITE)
        else:
            score = chess.engine.PovScore(chess.engine.Cp(response["pvs"][0]["cp"]), chess.WHITE)

        if self.config.online_moves.lichess_cloud.trust_eval:
            self.scores.append(score)

        message = f"Cloud:   {self._format_move(pv[0]):14} {self._format_score(score)}    Depth: {response['depth']}"
        return MoveResponse(pv[0], message, pv=pv, trusted_eval=self.config.online_moves.lichess_cloud.trust_eval)

    async def _make_chessdb_move(self) -> MoveResponse | None:
        if self.out_of_chessdb_counter >= 5:
            return

        if self.config.online_moves.chessdb.only_without_book and self.opening_book_counter > 0:
            return

        if (
            self.config.online_moves.chessdb.max_moves is not None
            and self.chessdb_counter >= self.config.online_moves.chessdb.max_moves
        ):
            return

        if (
            self.config.online_moves.chessdb.max_depth is not None
            and self.board.ply() >= self.config.online_moves.chessdb.max_depth
        ):
            return

        if not self._has_time(self.config.online_moves.chessdb.min_time):
            return

        if self.board.piece_count() <= 7:
            return

        start_time = time.perf_counter()
        response = await self.api.get_chessdb_eval(
            self.board.fen(shredder=self.board.chess960),
            self.config.online_moves.chessdb.best_move,
            self.config.online_moves.chessdb.timeout,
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
        if not self.config.online_moves.chessdb.allow_repetitions and self._is_repetition(pv[0]):
            return

        self.chessdb_counter += 1
        score = chess.engine.PovScore(chess.engine.Cp(response["score"]), self.board.turn)
        if self.config.online_moves.chessdb.trust_eval:
            self.scores.append(score)

        message = f"ChessDB: {self._format_move(pv[0]):14} {self._format_score(score)}    Depth: {response['depth']}"
        move = self._to_chess960(pv[0]) if self.board.chess960 else pv[0]
        return MoveResponse(move, message, pv=pv, trusted_eval=self.config.online_moves.chessdb.trust_eval)

    async def _make_atomicdb_move(self) -> MoveResponse | None:
        if self.out_of_atomicdb_counter >= 5:
            return

        if self.config.online_moves.atomicdb.only_without_book and self.opening_book_counter > 0:
            return

        if (
            self.config.online_moves.atomicdb.max_moves is not None
            and self.atomicdb_counter >= self.config.online_moves.atomicdb.max_moves
        ):
            return

        if (
            self.config.online_moves.atomicdb.max_depth is not None
            and self.board.ply() >= self.config.online_moves.atomicdb.max_depth
        ):
            return

        if not self._has_time(self.config.online_moves.atomicdb.min_time):
            return

        start_time = time.perf_counter()
        response = await self.api.get_atomicdb_eval(self.board.fen(), self.config.online_moves.atomicdb.timeout)
        if response is None:
            self.out_of_atomicdb_counter += 1
            self._reduce_own_time(time.perf_counter() - start_time)
            return

        if response["best_move"] is None:
            self.out_of_atomicdb_counter += 1
            return

        self.out_of_atomicdb_counter = 0
        move = chess.Move.from_uci(response["best_move"])
        if not self.config.online_moves.atomicdb.allow_repetitions and self._is_repetition(move):
            return

        self.atomicdb_counter += 1
        if mate := response["moves"][0].get("mate", None):
            score = chess.engine.PovScore(chess.engine.Mate(mate), self.board.turn)
        else:
            score = chess.engine.PovScore(chess.engine.Cp(response["score"]), self.board.turn)

        if self.config.online_moves.atomicdb.trust_eval:
            self.scores.append(score)

        message = (
            f"AtomicD: {self._format_move(move):14} {self._format_score(score)}    Depth: {response['backed_plies']}"
        )
        return MoveResponse(move, message, trusted_eval=self.config.online_moves.atomicdb.trust_eval)

    def _probe_tablebase(self, moves: Iterable[chess.Move], tb_type: TablebaseType) -> TablebaseResult:
        best_move = chess.Move.null()
        best_wdl = -2
        best_metric = 1_000_000
        best_real_distance = 0
        best_opponent_draw_moves = 0
        best_is_dtm = tb_type != TablebaseType.SYZYGY

        board_copy = self.board.copy(stack=False)

        for move in moves:
            board_copy.push(move)

            if board_copy.is_checkmate():
                return TablebaseResult(move, 2, 0, is_dtm=tb_type != TablebaseType.SYZYGY)

            wdl, metric, real_distance, is_dtm = self._probe_position(board_copy, tb_type)

            opponent_draw_moves = 0
            if best_wdl <= 0 and wdl == 0:
                for opponent_move in board_copy.legal_moves:
                    board_copy.push(opponent_move)

                    opponent_wdl, _, _, _ = self._probe_position(board_copy, tb_type)
                    if opponent_wdl == 0:
                        opponent_draw_moves += 1

                    board_copy.pop()

            is_better = (
                not best_move
                or wdl > best_wdl
                or (
                    wdl == best_wdl
                    and (opponent_draw_moves < best_opponent_draw_moves if wdl == 0 else metric < best_metric)
                )
            )
            if is_better:
                best_move = move
                best_wdl = wdl
                best_metric = metric
                best_real_distance = real_distance
                best_opponent_draw_moves = opponent_draw_moves
                best_is_dtm = is_dtm

            board_copy.pop()

        return TablebaseResult(best_move, best_wdl, best_real_distance, best_is_dtm)

    def _probe_position(self, board: chess.Board, tb_type: TablebaseType) -> tuple[int, int, int, bool]:
        match tb_type:
            case TablebaseType.GAVIOTA:
                assert self.gaviota_tablebase
                distance = -self.gaviota_tablebase.probe_dtm(board)
                wdl = self._value_to_wdl(distance, board.halfmove_clock)
                return wdl, distance, distance, True
            case TablebaseType.SYZYGY:
                assert self.syzygy_tablebase
                distance = -self.syzygy_tablebase.probe_dtz(board)
                wdl = self._value_to_wdl(distance, board.halfmove_clock)
                metric = self._adjust_dtz_metric(distance, wdl, board.halfmove_clock)
                return wdl, metric, distance, False
            case TablebaseType.CHESSTB:
                if board.piece_count() <= 2:
                    return 0, 0, 0, True

                assert self.chesstb_tablebase
                probe = self.chesstb_tablebase.probe(board)
                if probe.wdl is None:
                    raise chess.chesstb.MissingTableError("Position not in ChessTB")

                raw_wdl = -probe.wdl
                if probe.wdl50 == 0 and abs(raw_wdl) == 2:
                    wdl = raw_wdl // 2
                elif probe.wdl50 is None and probe.dtm is not None:
                    wdl = self._value_to_wdl(-probe.dtm, board.halfmove_clock)
                else:
                    wdl = raw_wdl

                if probe.dtm50 is not None and wdl in {2, -2}:
                    distance = -probe.dtm50
                    return wdl, distance, distance, True

                if probe.dtm is not None and wdl in {2, -2}:
                    distance = -probe.dtm
                    return wdl, distance, distance, True

                if probe.dtz is not None:
                    distance = -probe.dtz
                    return wdl, self._adjust_dtz_metric(distance, wdl, board.halfmove_clock), distance, False

                if probe.dtm50 is not None or probe.dtm is not None:
                    return wdl, 0, 0, True

                raise chess.chesstb.MissingTableError("No distance table in ChessTB")

    @staticmethod
    def _adjust_dtz_metric(distance: int, wdl: int, halfmove_clock: int) -> int:
        if halfmove_clock == 0:
            if wdl < 0:
                return distance + 10_000

            if wdl > 0:
                return distance - 10_000

        return distance

    async def _make_tablebase_move(self, tb_type: TablebaseType) -> MoveResponse | None:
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

        match self.board.piece_count():
            case pieces if pieces > max_pieces + 1:
                return
            case pieces if pieces == max_pieces + 1:
                if self._has_mate_score():
                    return

                try:
                    result = self._probe_tablebase(self.board.generate_legal_captures(), tb_type)
                except KeyError:
                    return

                if result.wdl < 2:
                    return
            case _:
                if tb_type == TablebaseType.SYZYGY and self._has_mate_score():
                    return

                try:
                    result = self._probe_tablebase(self.board.generate_legal_moves(), tb_type)
                except KeyError:
                    return

        if not result.is_dtm and self._has_mate_score():
            return

        match result.wdl:
            case 2:
                outcome, offer_draw, resign = "win", False, False
            case 1:
                if result.is_dtm:
                    return

                outcome, offer_draw, resign = "cursed win", False, False
            case 0:
                outcome, offer_draw, resign = "draw", True, False
            case -1:
                if result.is_dtm:
                    return

                outcome, offer_draw, resign = "blessed loss", True, False
            case -2:
                outcome, offer_draw, resign = "loss", False, True
            case _:
                return

        egtb_info = self._format_egtb_info(
            outcome, dtz=None if result.is_dtm else result.distance, dtm=result.distance if result.is_dtm else None
        )

        if self.engine:
            await self.engine.stop_pondering(self.board)
        message = f"{label} {self._format_move(result.move):14} {egtb_info}"
        return MoveResponse(result.move, message, is_draw=offer_draw, is_lost=resign)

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

    def _get_chesstb_tablebase(self) -> chess.chesstb.Tablebase | None:
        if not (self.config.chesstb.enabled and self.board.uci_variant == "chess" and self.config.chesstb.paths):
            return

        tablebase = chess.chesstb.open_tablebase(self.config.chesstb.paths[0])

        for path in self.config.chesstb.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    def _get_syzygy_tablebase(self) -> chess.syzygy.Tablebase | None:
        if not (self.syzygy_config.enabled and self.syzygy_config.instant_play and self.syzygy_config.paths):
            return

        tablebase = chess.syzygy.open_tablebase(self.syzygy_config.paths[0], VariantBoard=type(self.board))

        for path in self.syzygy_config.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    def _get_gaviota_tablebase(self) -> chess.gaviota.PythonTablebase | chess.gaviota.NativeTablebase | None:
        if not (self.config.gaviota.enabled and self.board.uci_variant == "chess" and self.config.gaviota.paths):
            return

        tablebase = chess.gaviota.open_tablebase(self.config.gaviota.paths[0])

        for path in self.config.gaviota.paths[1:]:
            tablebase.add_directory(path)

        return tablebase

    async def _make_egtb_move(self) -> MoveResponse | None:
        max_pieces = 8 if self.board.uci_variant == "chess" else 7
        match self.board.piece_count():
            case pieces if pieces > max_pieces + 1:
                return
            case pieces if pieces == max_pieces + 1:
                if not any(self.board.generate_legal_captures()):
                    return

        if not self._has_time(self.config.online_moves.online_egtb.min_time) or self._has_mate_score():
            return

        variant = "standard" if self.board.uci_variant == "chess" else self.board.uci_variant
        assert variant

        start_time = time.perf_counter()
        response = await self.api.get_egtb(self.board.fen(), variant, self.config.online_moves.online_egtb.timeout)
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
        message = f"EGTB:    {self._format_move(move):14} {self._format_egtb_info(outcome, dtz, dtm, dtc)}"
        return MoveResponse(move, message, is_draw=offer_draw, is_lost=resign)

    def _format_move(self, move: chess.Move) -> str:
        if self.board.turn:
            move_number = f"{self.board.fullmove_number}."
            return f"{move_number:4} {self.board.san(move)}"

        move_number = f"{self.board.fullmove_number}..."
        return f"{move_number:6} {self.board.san(move)}"

    def _format_engine_info(self, info: chess.engine.InfoDict) -> str:
        info_score = info.get("score")
        score = f"{self._format_score(info_score):7}" if info_score else 7 * " "

        info_depth = info.get("depth")
        info_seldepth = info.get("seldepth")
        depth_str = f"{info_depth}/{info_seldepth}"
        depth = f"{depth_str:7}" if info_depth and info_seldepth else 7 * " "

        info_nodes = info.get("nodes")
        nodes = f"Nodes: {self._format_number(info_nodes)}" if info_nodes else 14 * " "

        info_nps = info.get("nps")
        nps = f"NPS: {self._format_number(info_nps)}" if info_nps else 12 * " "

        if info_time := info.get("time"):
            minutes, seconds = divmod(round(info_time, 1), 60)
            time_str = f"MT: {minutes:02.0f}:{seconds:004.1f}"
        else:
            time_str = 11 * " "

        info_hashfull = info.get("hashfull")
        hashfull = 13 * " " if info_hashfull is None else f"Hash: {info_hashfull / 10:5.1f} %"

        info_tbhits = info.get("tbhits")
        tbhits = f"TB: {self._format_number(info_tbhits)}" if info_tbhits else ""
        delimiter = 4 * " "

        return delimiter.join((score, depth, nodes, nps, time_str, hashfull, tbhits))

    @staticmethod
    def _format_number(number: int) -> str:
        units: list[tuple[str, int, int]] = [
            ("T", 1_000_000_000_000, 999_950_000_000),
            ("G", 1_000_000_000, 999_950_000),
            ("M", 1_000_000, 999_950),
            ("k", 1_000, 1_000),
        ]

        for suffix, value, threshold in units:
            if number >= threshold:
                return f"{number / value:5.1f} {suffix}"

        return f"{number:5}  "

    def _format_score(self, score: chess.engine.PovScore) -> str:
        if not score.is_mate():
            if cp_score := score.pov(self.board.turn).score():
                cp_score /= 100
                return format(cp_score, "+7.2f")

            return "   0.00"

        return str(score.pov(self.board.turn))

    @staticmethod
    def _format_egtb_info(outcome: str, dtz: int | None = None, dtm: int | None = None, dtc: int | None = None) -> str:
        outcome_str = f"{outcome:>7}"
        dtz_str = f"DTZ: {dtz}" if dtz else ""
        dtm_str = f"DTM: {dtm}" if dtm else ""
        dtc_str = f"DTC: {dtc}" if dtc else ""
        delimiter = 4 * " "

        return delimiter.join(filter(None, [outcome_str, dtz_str, dtm_str, dtc_str]))

    @staticmethod
    def _format_book_info(weight: float, learn: int) -> str:
        base_info = f"{weight:>5.0f} %"
        if not learn:
            return base_info

        win = ((learn >> 10) & 0x3FF) / 10.2
        draw = (learn & 0x3FF) / 10.2
        loss = max(100.0 - win - draw, 0.0)

        return f"{base_info}    Performance: {learn >> 20}    WDL: {win:5.1f} % {draw:5.1f} % {loss:5.1f} %"

    def _get_move_sources(self) -> list[Callable[[], Awaitable[MoveResponse | None]]]:
        sources: list[Callable[[], Awaitable[MoveResponse | None]]] = []

        sources.extend(self._get_endgame_sources())

        opening_sources = self._get_opening_sources()
        opening_sources.sort(key=lambda source: source.priority, reverse=True)

        sources.extend([source.method for source in opening_sources if source.is_available])

        return sources

    def _get_endgame_sources(self) -> list[Callable[[], Awaitable[MoveResponse | None]]]:
        sources: list[Callable[[], Awaitable[MoveResponse | None]]] = []

        if self.chesstb_tablebase:
            sources.append(functools.partial(self._make_tablebase_move, TablebaseType.CHESSTB))

        if self.gaviota_tablebase:
            sources.append(functools.partial(self._make_tablebase_move, TablebaseType.GAVIOTA))

        if self.syzygy_tablebase:
            sources.append(functools.partial(self._make_tablebase_move, TablebaseType.SYZYGY))

        if self.config.online_moves.online_egtb.enabled and self.board.uci_variant in {"chess", "antichess", "atomic"}:
            sources.append(self._make_egtb_move)

        return sources

    def _get_opening_sources(self) -> list[MoveSource]:
        sources: list[MoveSource] = []

        if self.config.opening_books.enabled:
            sources.append(MoveSource(method=self._make_book_move, priority=self.config.opening_books.priority))

        explorer_config = self.config.online_moves.opening_explorer
        if explorer_config.enabled:
            sources.append(
                MoveSource(
                    method=self._make_opening_explorer_move,
                    priority=explorer_config.priority,
                    conditions=[
                        self._check_variant_condition(explorer_config.use_for_variants),
                        self._check_variant_condition(explorer_config.player != "masters"),
                    ],
                )
            )

        cloud_config = self.config.online_moves.lichess_cloud
        if cloud_config.enabled:
            sources.append(
                MoveSource(
                    method=self._make_cloud_move,
                    priority=cloud_config.priority,
                    conditions=[self._check_variant_condition(cloud_config.use_for_variants)],
                )
            )

        chessdb_config = self.config.online_moves.chessdb
        if chessdb_config.enabled:
            sources.append(
                MoveSource(
                    method=self._make_chessdb_move,
                    priority=chessdb_config.priority,
                    conditions=[self.board.uci_variant == "chess"],
                )
            )

        atomicdb_config = self.config.online_moves.atomicdb
        if atomicdb_config.enabled:
            sources.append(
                MoveSource(
                    method=self._make_atomicdb_move,
                    priority=atomicdb_config.priority,
                    conditions=[self.board.uci_variant == "atomic"],
                )
            )

        return sources

    def _check_variant_condition(self, variant_condition: bool) -> bool:
        return self.board.uci_variant == "chess" or variant_condition

    def _get_move_overhead(self, engine_config: EngineConfig) -> float:
        if self.game_info.initial_time_ms is None:
            return 0.0

        return max(self.game_info.initial_time_ms / 60_000 * engine_config.move_overhead_multiplier, 1.0)

    def _has_time(self, min_time: float) -> bool:
        if self.game_info.is_correspondence or len(self.board.move_stack) < 2:
            return True

        if not self.increment:
            min_time += 10.0

        return self.own_time >= min_time

    def _reduce_own_time(self, seconds: float) -> None:
        if len(self.board.move_stack) < 2:
            return

        if self.is_white:
            self.white_time -= seconds
        else:
            self.black_time -= seconds

    def _is_repetition(self, move: chess.Move) -> bool:
        board = self.board.copy()
        board.push(move)
        return board.is_repetition(count=2)

    def _has_mate_score(self) -> bool:
        if not self.scores:
            return False

        mate = self.scores[-1].relative.mate()
        return mate is not None and mate > 0

    def _to_chess960(self, move: chess.Move) -> chess.Move:
        if move.from_square == chess.E1 and self.board.kings & chess.BB_E1:
            if move.to_square == chess.G1 and not self.board.rooks & chess.BB_G1:
                return chess.Move(chess.E1, chess.H1)

            if move.to_square == chess.C1 and not self.board.rooks & chess.BB_C1:
                return chess.Move(chess.E1, chess.A1)

        elif move.from_square == chess.E8 and self.board.kings & chess.BB_E8:
            if move.to_square == chess.G8 and not self.board.rooks & chess.BB_G8:
                return chess.Move(chess.E8, chess.H8)

            if move.to_square == chess.C8 and not self.board.rooks & chess.BB_C8:
                return chess.Move(chess.E8, chess.A8)

        return move
