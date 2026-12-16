import asyncio
from contextlib import suppress
from typing import Any

from botli.api import API
from botli.botli_dataclasses import Challenge
from botli.challenge_validator import ChallengeValidator
from botli.config import Config
from botli.game_manager import GameManager


class EventHandler:
    def __init__(self, api: API, config: Config, username: str, game_manager: GameManager) -> None:
        self.api = api
        self.username = username
        self.game_manager = game_manager
        self.challenge_validator = ChallengeValidator(config, game_manager)
        self.last_challenge_event: dict[str, Any] | None = None

    async def run(self) -> None:
        event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task = asyncio.create_task(self.api.get_event_stream(event_queue))
        try:
            while event := await event_queue.get():
                match event["type"]:
                    case "challenge":
                        if event["challenge"]["challenger"]["name"] == self.username:
                            continue

                        self.last_challenge_event = event["challenge"]
                        self._print_challenge_event(event["challenge"])

                        if decline_reason := self.challenge_validator.get_decline_reason(event["challenge"]):
                            print(123 * "‾")
                            await self.api.decline_challenge(event["challenge"]["id"], decline_reason)
                            continue

                        self.game_manager.add_challenge(Challenge.from_challenge_event(event["challenge"]))
                        print("Challenge added to queue.")
                        print(123 * "‾")
                    case "gameStart":
                        self.game_manager.on_game_started(event["game"])
                    case "gameFinish":
                        continue
                    case "challengeDeclined":
                        opponent_name = event["challenge"]["destUser"]["name"]

                        if opponent_name == self.username:
                            continue

                        print(f"{opponent_name} declined challenge: {event['challenge']['declineReason']}")
                    case "challengeCanceled":
                        if event["challenge"]["challenger"]["name"] == self.username:
                            continue

                        self.game_manager.remove_challenge(Challenge.from_challenge_event(event["challenge"]))
                        self._print_challenge_event(event["challenge"])
                        print("Challenge has been canceled.")
                        print(123 * "‾")
                    case _:
                        print(event)
        finally:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    @staticmethod
    def _print_challenge_event(challenge_event: dict[str, Any]) -> None:
        id_str = f"ID: {challenge_event['id']}"
        title = challenge_event["challenger"].get("title") or ""
        name = challenge_event["challenger"]["name"]
        rating = challenge_event["challenger"]["rating"]
        provisional = "?" if challenge_event["challenger"].get("provisional") else ""
        challenger_str = f"Challenger: {title}{' ' if title else ''}{name} ({rating}{provisional})"
        time_control = challenge_event["timeControl"]
        if "show" in time_control:
            tc_str = f"TC: {time_control['show']}"
        elif "daysPerTurn" in time_control:
            tc_str = f"TC: {time_control['daysPerTurn']}d"
        else:
            tc_str = "TC: Unlimited"
        rated_str = "Rated" if challenge_event["rated"] else "Casual"
        color_str = f"Color: {challenge_event['color'].capitalize()}"
        variant_str = f"Variant: {challenge_event['variant']['name']}"

        print(123 * "_")
        print(" • ".join([id_str, challenger_str, tc_str, rated_str, color_str, variant_str]))
