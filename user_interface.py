import argparse
import asyncio
import logging
import signal
import sys
from contextlib import suppress
from enum import StrEnum
from typing import TypeVar

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import NestedCompleter
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.shortcuts import CompleteStyle

from api import API
from botli_dataclasses import ChallengeRequest
from config import Config
from engine import Engine
from enums import ChallengeColor, PerfType
from event_handler import EventHandler
from game_manager import GameManager
from logo import LOGO
from utils import install_colored_print

COMMANDS = {
    "blacklist": "Temporarily blacklists a user. Use config for permanent blacklisting. Usage: blacklist USERNAME",
    "challenge": "Challenges a player. Usage: challenge USERNAME [TIMECONTROL] [COLOR] [RATED] [VARIANT]",
    "clear": "Clears the challenge queue.",
    "create": "Challenges a player to COUNT game pairs. Usage: create COUNT USERNAME [TIMECONTROL] [RATED] [VARIANT]",
    "help": "Prints this message.",
    "join": "Joins a team. Usage: join TEAM_ID [PASSWORD]",
    "leave": "Leaves tournament. Usage: leave [ID]",
    "matchmaking": "Starts matchmaking mode.",
    "quit": "Exits the bot.",
    "rechallenge": "Challenges the opponent to the last received challenge.",
    "reset": "Resets matchmaking. Usage: reset PERF_TYPE",
    "stop": "Stops matchmaking mode.",
    "tournament": "Joins tournament. Usage: tournament ID [TEAM_ID] [PASSWORD]",
    "whitelist": "Temporarily whitelists a user. Use config for permanent whitelisting. Usage: whitelist USERNAME",
}

EnumT = TypeVar("EnumT", bound=StrEnum)


class UserInterface:
    async def main(self, commands: list[str], config_path: str, allow_upgrade: bool) -> None:
        install_colored_print()
        self.config = Config.from_yaml(config_path)
        print(f"{LOGO} • {self.config.version}", end="", flush=True)

        async with API(self.config) as self.api:
            account = await self.api.get_account()
            username: str = account["username"]

            print(f" • {username}\n")

            self.api.append_user_agent(username)
            await self._handle_bot_status(account.get("title"), allow_upgrade)
            await self._test_engines()
            await self._download_online_blacklists()

            self.game_manager = GameManager(self.api, self.config, username)
            self.event_handler = EventHandler(self.api, self.config, username, self.game_manager)
            self.game_manager_task: asyncio.Task[None] | None = None
            self.event_handler_task: asyncio.Task[None] | None = None
            self.prompt_session: PromptSession[str] | None = None
            self._is_quitting = False

            try:
                asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self.signal_handler)
            except NotImplementedError:
                signal.signal(signal.SIGTERM, self.signal_handler)

            for game in await self.api.get_ongoing_games():
                game["id"] = game["gameId"]
                self.game_manager.on_game_started(game)

            for command in commands:
                await self._handle_command(command)

            self.game_manager_task = asyncio.create_task(self.game_manager.run())
            await self.game_manager.ready_event.wait()

            self.event_handler_task = asyncio.create_task(self.event_handler.run())

            if not sys.stdin.isatty():
                await self.game_manager_task
                return

            self.prompt_session = PromptSession(
                message="> ",
                completer=NestedCompleter.from_nested_dict(dict.fromkeys(COMMANDS.keys())),
                auto_suggest=AutoSuggestFromHistory(),
                complete_style=CompleteStyle.READLINE_LIKE,
            )
            for key in COMMANDS:
                self.prompt_session.history.store_string(key)
            try:
                while True:
                    with patch_stdout(raw=True):
                        command = await self.prompt_session.prompt_async()
                        if command:
                            await self._handle_command(command)
            except (EOFError, KeyboardInterrupt):
                await self._quit()

    async def _handle_bot_status(self, title: str | None, allow_upgrade: bool) -> None:
        if "bot:play" not in await self.api.get_token_scopes(self.config.token):
            print(
                "Your token is missing the bot:play scope. This is mandatory to use BotLi.\n"
                "You can create such a token by following this link:\n"
                "https://lichess.org/account/oauth/token/create?scopes[]=bot:play&description=BotLi"
            )
            sys.exit(1)

        if title == "BOT":
            return

        print("\nBotLi can only be used by BOT accounts!\n")

        if not sys.stdin.isatty() and not allow_upgrade:
            print(
                'Start BotLi with the "--upgrade" flag if you are sure you want to upgrade this account.\n'
                "WARNING: This is irreversible. The account will only be able to play as a BOT."
            )
            sys.exit(1)
        elif sys.stdin.isatty():
            print(
                "This will upgrade your account to a BOT account.\n"
                "WARNING: This is irreversible. The account will only be able to play as a BOT."
            )
            approval = await asyncio.to_thread(input, "Do you want to continue? [y/N]: ")

            if approval.lower() not in {"y", "yes"}:
                print("Upgrade aborted.")
                sys.exit()

        if await self.api.upgrade_account():
            print("Upgrade successful.")
        else:
            print("Upgrade failed.")
            sys.exit(1)

    async def _test_engines(self) -> None:
        for engine_config in self.config.engines.values():
            await Engine.test(engine_config)

    async def _download_online_blacklists(self) -> None:
        for url in self.config.online_blacklists:
            online_blacklist = await self.api.download_blacklist(url) or []
            online_blacklist = [
                username for username in map(str.lower, online_blacklist) if username not in self.config.whitelist
            ]
            self.config.blacklist.extend(online_blacklist)
            print(f'Blacklisted {len(online_blacklist)} users from "{url}".')

    async def _handle_command(self, command: str) -> None:
        words = command.split()
        match words[0]:
            case "blacklist":
                self._blacklist(words)
            case "challenge":
                self._challenge(words)
            case "clear":
                self._clear()
            case "create":
                self._create(words)
            case "join":
                await self._join(words)
            case "leave":
                self._leave(words)
            case "matchmaking" | "m":
                self._matchmaking()
            case "quit" | "exit" | "q":
                await self._quit()
                sys.exit()
            case "rechallenge":
                self._rechallenge()
            case "reset":
                self._reset(words)
            case "stop" | "s":
                self._stop()
            case "tournament" | "t":
                self._tournament(words)
            case "whitelist":
                self._whitelist(words)
            case _:
                self._help()

    def _blacklist(self, command: list[str]) -> None:
        if len(command) != 2:
            print(COMMANDS["blacklist"])
            return

        self.config.blacklist.append(command[1].lower())
        print(f"Added {command[1]} to the blacklist.")

    def _challenge(self, command: list[str]) -> None:
        if len(command) < 2:
            print(COMMANDS["challenge"])
            return

        try:
            challenge_request = ChallengeRequest.parse_from_command(command[1:], 60)
        except ValueError as e:
            print(e)
            return

        self.game_manager.request_challenge(challenge_request)
        print(f"Challenge against {challenge_request.opponent_username} added to the queue.")

    def _clear(self) -> None:
        self.game_manager.challenge_requests.clear()
        print("Challenge queue cleared.")

    def _create(self, command: list[str]) -> None:
        if len(command) < 3:
            print(COMMANDS["create"])
            return

        try:
            count = int(command[1])
        except ValueError:
            print("First argument must be the number of game pairs to create.")
            return

        try:
            challenge_request = ChallengeRequest.parse_from_command(command[2:], 60)
        except ValueError as e:
            print(e)
            return

        challenges: list[ChallengeRequest] = []
        for _ in range(count):
            challenges.extend(
                (
                    challenge_request.replaced(color=ChallengeColor.WHITE),
                    challenge_request.replaced(color=ChallengeColor.BLACK),
                )
            )

        self.game_manager.request_challenge(*challenges)
        print(f"Challenges for {count} game pairs against {challenge_request.opponent_username} added to the queue.")

    async def _join(self, command: list[str]) -> None:
        if len(command) < 2 or len(command) > 3:
            print(COMMANDS["join"])
            return

        password = command[2] if len(command) > 2 else None
        if await self.api.join_team(command[1], password):
            print(f'Joined team "{command[1]}" successfully.')

    def _leave(self, command: list[str]) -> None:
        if len(command) == 1:
            tournament_ids = (
                set(self.game_manager.unstarted_tournaments.keys())
                | set(self.game_manager.tournaments.keys())
                | {t.id_ for t in self.game_manager.tournaments_to_join}
            )

            if not tournament_ids:
                print("You're not currently in any tournaments.")
                return

            if len(tournament_ids) > 1:
                print("You're in multiple tournaments. Please specify the ID.")
                return

            (tournament_id,) = tournament_ids
            self.game_manager.request_tournament_leaving(tournament_id)
            return

        if len(command) > 2:
            print(COMMANDS["leave"])
            return

        self.game_manager.request_tournament_leaving(command[1])

    def _matchmaking(self) -> None:
        print("Starting matchmaking ...")
        self.game_manager.start_matchmaking()

    async def _quit(self) -> None:
        if self._is_quitting:
            return

        self._is_quitting = True
        self.game_manager.stop()
        print("Terminating program ...")
        if self.event_handler_task:
            self.event_handler_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.event_handler_task
        if self.game_manager_task:
            await self.game_manager_task

    def _rechallenge(self) -> None:
        last_challenge_event = self.event_handler.last_challenge_event
        if last_challenge_event is None:
            print("No last challenge available.")
            return

        try:
            challenge_request = ChallengeRequest.from_challenge_event(last_challenge_event, 300)
        except ValueError as e:
            print(e)
            return

        self.game_manager.request_challenge(challenge_request)
        print(f"Challenge against {challenge_request.opponent_username} added to the queue.")

    def _reset(self, command: list[str]) -> None:
        if len(command) != 2:
            print(COMMANDS["reset"])
            return

        try:
            perf_type = self._find_enum(command[1], PerfType)
        except ValueError as e:
            print(e)
            return

        self.game_manager.matchmaking.opponents.reset_release_time(perf_type)
        print("Matchmaking has been reset.")

    def _stop(self) -> None:
        if self.game_manager.stop_matchmaking():
            print("Stopping matchmaking ...")
        else:
            print("Matchmaking isn't currently running ...")

    def _tournament(self, command: list[str]) -> None:
        if len(command) < 2 or len(command) > 4:
            print(COMMANDS["tournament"])
            return

        tournament_id = command[1]
        tournament_team = command[2] if len(command) > 2 else None
        tournament_password = command[3] if len(command) > 3 else None

        self.game_manager.request_tournament_joining(tournament_id, tournament_team, tournament_password)

    def _whitelist(self, command: list[str]) -> None:
        if len(command) != 2:
            print(COMMANDS["whitelist"])
            return

        self.config.whitelist.append(command[1].lower())
        print(f"Added {command[1]} to the whitelist.")

    @staticmethod
    def _help() -> None:
        print("These commands are supported by BotLi:\n")
        for key, value in COMMANDS.items():
            print(f"{key:11}\t\t# {value}")

    @staticmethod
    def _find_enum(name: str, enum_type: type[EnumT]) -> EnumT:
        for enum in enum_type:
            if enum.lower() == name.lower():
                return enum

        raise ValueError(f"{name} is not a valid {enum_type}")

    def signal_handler(self, *_) -> None:
        if self.prompt_session and self.prompt_session.app.is_running:
            self.prompt_session.app.exit(exception=EOFError())
        else:
            self._quit_task = asyncio.create_task(self._quit())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("commands", nargs="*", help="Commands that BotLi executes.")
    parser.add_argument("--config", "-c", default="config.yml", help="Path to config.yml.")
    parser.add_argument("--upgrade", "-u", action="store_true", help="Upgrade account to BOT account.")
    parser.add_argument("--debug", "-d", action="store_true", help="Enable debug logging (excluding engine).")
    parser.add_argument("--debug-engine", action="store_true", help="Enable engine debug logging.")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING)
    logging.getLogger("chess.engine").setLevel(logging.DEBUG if args.debug_engine else logging.WARNING)

    asyncio.run(UserInterface().main(args.commands, args.config, args.upgrade), debug=args.debug)
