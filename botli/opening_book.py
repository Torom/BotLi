import random
import struct

import chess
import chess.polyglot

from botli.botli_dataclasses import BookSettings, GameInformation, MoveResponse
from botli.config import Config
from botli.formatting import format_book_info, format_move
from botli.utils import is_repetition


class OpeningBook:
    def __init__(self, config: Config, game_info: GameInformation, board: chess.Board, is_white: bool) -> None:
        self.config = config
        self.move_count = 0
        self.settings = self._get_settings(game_info, board, is_white)

    async def make_move(self, board: chess.Board) -> MoveResponse | None:
        if self.settings.max_depth is not None and board.ply() >= self.settings.max_depth:
            return

        if self.settings.max_moves is not None and self.move_count >= self.settings.max_moves:
            return

        for name, book_reader in self.settings.readers.items():
            try:
                entries = list(book_reader.find_all(board))
            except struct.error:
                print(f'Skipping book "{name}" due to error.')
                continue

            if not entries:
                continue

            match self.settings.selection:
                case "weighted_random":
                    entries.sort(key=lambda entry: random.random() ** (1.0 / entry.weight), reverse=True)
                case "uniform_random":
                    random.shuffle(entries)
                case "best_move":
                    entries.sort(key=lambda entry: entry.weight, reverse=True)

            for entry in entries:
                if self.settings.allow_repetitions or not is_repetition(board, entry.move):
                    break
            else:
                continue

            self.move_count += 1
            weight = entry.weight / sum(entry.weight for entry in entries) * 100.0
            learn = entry.learn if self.config.opening_books.read_learn else 0
            name_str = name if len(self.settings.readers) > 1 else ""
            public_message = f"Book:    {format_move(board, entry.move):14}"
            private_message = f"{format_book_info(weight, learn)}    {name_str}"
            return MoveResponse(entry.move, public_message, private_message=private_message)

    def _get_settings(self, game_info: GameInformation, board: chess.Board, is_white: bool) -> BookSettings:
        if not self.config.opening_books.enabled:
            return BookSettings()

        key = game_info.resolve_config_key(self.config.opening_books.books, board, is_white, fallback_to_standard=False)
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

    def close(self) -> None:
        for book_reader in self.settings.readers.values():
            book_reader.close()
