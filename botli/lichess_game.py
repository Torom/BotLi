import functools
from collections.abc import Awaitable, Callable
from typing import Any

import chess
import chess.engine
from chess.variant import find_variant

from botli.api import API
from botli.botli_dataclasses import GameInformation, LichessMove, MoveResponse, MoveSource
from botli.config import Config
from botli.configs import EngineConfig, OfferDrawConfig, ResignConfig, SyzygyConfig
from botli.engine import Engine
from botli.enums import Variant
from botli.formatting import format_engine_info, format_move
from botli.online_moves import OnlineMoves
from botli.opening_book import OpeningBook
from botli.tablebases import Tablebases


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

        self.opening_book = OpeningBook(config, game_info, board, self.is_white)
        self.tablebases = Tablebases(
            api, config, syzygy_config, board, self._has_time, self._reduce_own_time, self._has_mate_score
        )
        self.online_moves = OnlineMoves(
            api, config, game_info, self._has_time, self._reduce_own_time, lambda: self.opening_book.move_count > 0
        )
        self.move_sources = self._get_move_sources()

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
        if key := game_info.resolve_config_key(config.engines, board, is_white):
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
                return SyzygyConfig(enabled=False)

    async def make_move(self) -> LichessMove:
        if source_move := await self.make_source_move():
            return source_move

        return await self.make_engine_move()

    async def make_source_move(self) -> LichessMove | None:
        for move_source in self.move_sources:
            if move_response := await move_source():
                if self.engine:
                    await self.engine.stop_pondering()

                if move_response.score is not None and move_response.trusted_eval:
                    self.scores.append(move_response.score)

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

        message = f"Engine:  {format_move(self.board, move):14} {format_engine_info(info, self.board.turn)}"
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
        self.opening_book.close()
        self.tablebases.close()

    def _is_draw_or_resign_allowed(self, rule_config: OfferDrawConfig | ResignConfig) -> bool:
        if not rule_config.enabled:
            return False

        if not self.opponent.is_engine and not rule_config.against_humans:
            return False

        if (
            rule_config.min_rating is not None
            and self.opponent.rating is not None
            and self.opponent.rating < rule_config.min_rating
        ):
            return False

        if (
            not self.game_info.is_correspondence
            and not self.increment
            and self.opponent_time < 30.0
            and self.opponent_time < self.own_time
        ):
            return False

        return True

    def _offer_draw(self, is_trusted: bool = True, is_draw: bool | None = None) -> bool:
        if not self._is_draw_or_resign_allowed(self.config.offer_draw):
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
        if not self._is_draw_or_resign_allowed(self.config.resign):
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

    def _get_move_sources(self) -> list[Callable[[], Awaitable[MoveResponse | None]]]:
        sources: list[Callable[[], Awaitable[MoveResponse | None]]] = []

        sources.extend(self.tablebases.get_sources(self.board))

        opening_sources = self._get_opening_sources()
        opening_sources.sort(key=lambda source: source.priority, reverse=True)

        sources.extend([source.method for source in opening_sources if source.is_available])

        return sources

    def _get_opening_sources(self) -> list[MoveSource]:
        sources: list[MoveSource] = []

        if self.config.opening_books.enabled:
            sources.append(
                MoveSource(
                    method=functools.partial(self.opening_book.make_move, self.board),
                    priority=self.config.opening_books.priority,
                )
            )

        explorer_config = self.config.online_moves.opening_explorer
        if explorer_config.enabled:
            sources.append(
                MoveSource(
                    method=functools.partial(self.online_moves.make_opening_explorer_move, self.board),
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
                    method=functools.partial(self.online_moves.make_cloud_move, self.board),
                    priority=cloud_config.priority,
                    conditions=[self._check_variant_condition(cloud_config.use_for_variants)],
                )
            )

        chessdb_config = self.config.online_moves.chessdb
        if chessdb_config.enabled:
            sources.append(
                MoveSource(
                    method=functools.partial(self.online_moves.make_chessdb_move, self.board),
                    priority=chessdb_config.priority,
                    conditions=[self.board.uci_variant == "chess"],
                )
            )

        atomicdb_config = self.config.online_moves.atomicdb
        if atomicdb_config.enabled:
            sources.append(
                MoveSource(
                    method=functools.partial(self.online_moves.make_atomicdb_move, self.board),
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

    def _has_mate_score(self) -> bool:
        if not self.scores:
            return False

        mate = self.scores[-1].relative.mate()
        return mate is not None and mate > 0
