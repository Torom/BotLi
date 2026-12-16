import asyncio
from asyncio import Task
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from botli.api import API
from botli.botli_dataclasses import Tournament, TournamentRequest
from botli.config import Config


class TournamentManager:
    def __init__(
        self, api: API, config: Config, on_change: Callable[[], None], on_matchmaking_delay: Callable[[int], None]
    ) -> None:
        self.api = api
        self.config = config
        self._on_change = on_change
        self._on_matchmaking_delay = on_matchmaking_delay

        self.is_running = True
        self.requests: deque[TournamentRequest] = deque()
        self.ids_to_leave: deque[str] = deque()
        self.unstarted: dict[str, Tournament] = {}
        self.to_join: deque[Tournament] = deque()
        self.active: dict[str, Tournament] = {}
        self.track_task: Task[None] | None = None

    @property
    def active_count(self) -> int:
        return len(self.active)

    @property
    def reserved_slots(self) -> int:
        return len(self.active) + len(self.to_join)

    @property
    def all_ids(self) -> set[str]:
        return set(self.unstarted) | set(self.active) | {t.id_ for t in self.to_join}

    def start_tracking(self) -> None:
        if self.config.tournament.tracked_users or self.config.tournament.tracked_teams:
            self.track_task = asyncio.create_task(self._track_tournaments())

    async def shutdown(self) -> None:
        self.is_running = False
        if self.track_task:
            self.track_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.track_task

        for tournament in self.unstarted.values():
            tournament.cancel()

        for tournament in self.active.values():
            tournament.cancel()
            await self.api.withdraw_tournament(tournament.id_)

    def request_joining(self, tournament_id: str, team: str | None, password: str | None) -> None:
        self.requests.append(TournamentRequest(tournament_id, team, password))
        self._on_change()

    def request_leaving(self, tournament_id: str) -> None:
        self.ids_to_leave.append(tournament_id)
        self._on_change()

    async def process_pending(self, is_busy: Callable[[], bool]) -> None:
        while self.ids_to_leave:
            await self._leave_tournament_id(self.ids_to_leave.popleft())

        while self.requests:
            await self._process_tournament_request(self.requests.popleft())

        while self.to_join and not is_busy():
            await self._join_tournament(self.to_join.popleft())

    async def register_external(self, tournament_id: str) -> None:
        if tournament_id in self.active:
            return

        tournament_info = await self.api.get_tournament_info(tournament_id)
        tournament = Tournament.from_tournament_info(tournament_info, self.config.tournament.waiting_period)
        tournament.end_task = asyncio.create_task(self._tournament_end_task(tournament))
        self.active[tournament.id_] = tournament
        print(f'External joined tournament "{tournament.name}" detected.')

    def on_ejected(self, tournament_id: str | None) -> None:
        if tournament_id and (tournament := self.active.pop(tournament_id, None)):
            tournament.cancel()
            print(f'Ignoring tournament "{tournament_id}" after failure to start the game.')

    async def _track_tournaments(self) -> None:
        while self.is_running:
            tournament_infos: list[dict[str, Any]] = []
            for user in self.config.tournament.tracked_users:
                tournament_infos.extend(info for info in await self.api.get_user_tournaments(user))

            for team_id in self.config.tournament.tracked_teams:
                tournament_infos.extend(info for info in await self.api.get_team_tournaments_created(team_id))
                tournament_infos.extend(info for info in await self.api.get_team_tournaments_started(team_id))

            known_ids = self.all_ids
            tournaments: list[Tournament] = []
            for tournament_info in tournament_infos:
                if tournament_info["id"] in known_ids:
                    continue

                if tournament_info["variant"]["key"] not in self.config.tournament.variants:
                    continue

                if "teamBattle" in tournament_info and (
                    self.config.tournament.own_team is None
                    or self.config.tournament.own_team not in tournament_info["teamBattle"]["teams"]
                ):
                    continue

                tournaments.append(
                    Tournament.from_tournament_info(
                        await self.api.get_tournament_info(tournament_info["id"]), self.config.tournament.waiting_period
                    )
                )

            tournaments.sort(key=lambda tournament: tournament.seconds_to_finish, reverse=True)
            tournaments.sort(key=lambda tournament: tournament.player_count, reverse=True)

            for tournament in tournaments:
                if not tournament.allowed_to_play:
                    continue

                if tournament.is_team_battle:
                    tournament.team = self.config.tournament.own_team

                if tournament.seconds_to_start <= 0.0:
                    self.to_join.append(tournament)
                    self._on_change()
                    continue

                tournament.start_task = asyncio.create_task(self._tournament_start_task(tournament))
                self.unstarted[tournament.id_] = tournament
                print(f'Added tournament "{tournament.name}". Waiting for its start time to join.')

            await asyncio.sleep(900)

    async def _process_tournament_request(self, tournament_request: TournamentRequest) -> None:
        if tournament_request.id_ in self.all_ids:
            return

        tournament_info = await self.api.get_tournament_info(tournament_request.id_)
        if not tournament_info:
            print(f'Tournament "{tournament_request.id_}" not found.')
            return

        tournament = Tournament.from_tournament_info(tournament_info, self.config.tournament.waiting_period)
        tournament.team = tournament_request.team
        tournament.password = tournament_request.password

        if not tournament.allowed_to_play:
            print(f'We don\'t fulfill the requirements for "{tournament.name}".')
            return

        if tournament.seconds_to_start <= 0.0:
            self.to_join.append(tournament)
            return

        tournament.start_task = asyncio.create_task(self._tournament_start_task(tournament))
        self.unstarted[tournament.id_] = tournament
        print(f'Added tournament "{tournament.name}". Waiting for its start time to join.')

    async def _join_tournament(self, tournament: Tournament) -> None:
        if tournament.seconds_to_finish <= 0.0:
            print(f'Tournament "{tournament.name}" is already finished.')
            return

        if await self.api.join_tournament(tournament.id_, tournament.team, tournament.password):
            tournament.end_task = asyncio.create_task(self._tournament_end_task(tournament))
            self.active[tournament.id_] = tournament
            print(f'Joined tournament "{tournament.name}". Awaiting games ...')

    async def _leave_tournament_id(self, tournament_id: str) -> None:
        if tournament := self.unstarted.pop(tournament_id, None):
            tournament.cancel()
            print(f'Removed unstarted tournament "{tournament.name}".')

        if tournament := self.active.pop(tournament_id, None):
            await self.api.withdraw_tournament(tournament_id)
            tournament.cancel()
            print(f'Left tournament "{tournament.name}".')

        for tournament in list(self.to_join):
            if tournament.id_ == tournament_id:
                self.to_join.remove(tournament)
                print(f'Removed unjoined tournament "{tournament.name}".')

        self._on_matchmaking_delay(1)

    async def _tournament_start_task(self, tournament: Tournament) -> None:
        await asyncio.sleep(tournament.seconds_to_start)

        del self.unstarted[tournament.id_]
        self.to_join.append(tournament)
        print(f'Tournament "{tournament.name}" has started.')
        self._on_change()

    async def _tournament_end_task(self, tournament: Tournament) -> None:
        await asyncio.sleep(tournament.seconds_to_finish)

        del self.active[tournament.id_]
        print(f'Tournament "{tournament.name}" has ended.')
        self._on_matchmaking_delay(self.config.matchmaking.delay)
        self._on_change()
