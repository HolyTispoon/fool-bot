"""
**The finished games counted**: who won each, who went first, and what
that adds up to -- `/codex stats`'s three answers (docs/design/codex.md,
"The statistics").

A fold over the game records and nothing else: the winner, the first
seat and the turn are read off the saved match, the players and their
teams off the record, so every game the file still holds is counted and
nothing new is saved. Nothing in the game reads any of it.

**A game somebody played against themself is listed and never counted.**
**A side's place is the order it took its first turn in** -- "P1" went
first -- and never its seat, which is only where it sat in the lobby:
who goes first is drawn at the deal (`RulesEngine.new_match`) or chosen
in the lobby (`CodexGame.first_seat`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from codex.formatting import team_name
from codex.game import VARIANT_LABELS, CodexGame, GameStatus

#: How a name is written where it is shown: a frontend hands in its own
#: escaping.
Show = Callable[[str], str]

#: The widest a name is in the standings' table.
NAME_WIDTH = 16


@dataclass(frozen=True)
class Player:
    user_id: Optional[int]
    name: str
    team: str


@dataclass(frozen=True)
class Side:
    """Who wins or loses together: one player, or a dragon's two."""

    players: tuple[Player, ...]
    #: 1 for the side that took the first turn, 2 for the next.
    place: int
    won: bool

    def holds(self, user_id: int) -> bool:
        return any(player.user_id == user_id for player in self.players)


@dataclass(frozen=True)
class PlayedGame:
    number: int
    variant: str
    #: The turn it ended on.
    turn: int
    #: In the order they went.
    sides: tuple[Side, ...]

    @property
    def is_duel(self) -> bool:
        return self.variant == "duel"

    @property
    def counts(self) -> bool:
        """Whether every seat was somebody else's."""
        ids = [player.user_id for side in self.sides for player in side.players]
        return len(set(ids)) == len(ids)

    def side_of(self, user_id: int) -> Optional[Side]:
        return next((side for side in self.sides if side.holds(user_id)), None)


def _played(game: CodexGame) -> Optional[PlayedGame]:
    match = game.match_state
    if game.status is not GameStatus.FINISHED or not match or match.get("winner") is None:
        return None
    playing = set(game.playing_seats())
    teams = [team for team in ([seat for seat in team if seat in playing] for team in game.teams()) if team]
    first = next((at for at, team in enumerate(teams) if match.get("first", 1) in team), 0)
    sides = tuple(
        Side(
            players=tuple(
                Player(game.seat_user_id(seat), game.seat_name(seat) or f"Player {seat}",
                       team_name(game.player_specs.get(seat, ())))
                for seat in team
            ),
            place=place,
            won=match["winner"] in team,
        )
        for place, team in enumerate(teams[first:] + teams[:first], start=1)
    )
    return PlayedGame(game.game_number, game.variant, match.get("turn", 1), sides)


def played_games(games: Iterable[CodexGame]) -> list[PlayedGame]:
    """Every finished game, the newest first."""
    found = [played for played in map(_played, games) if played is not None]
    return sorted(found, key=lambda played: played.number, reverse=True)


def latest_name(played: Iterable[PlayedGame], user_id: int) -> Optional[str]:
    """What `user_id` was called in the newest of `played`, or `None`
    where they are in none of them."""
    for game in sorted(played, key=lambda one: one.number, reverse=True):
        side = game.side_of(user_id)
        if side is not None:
            return next(player.name for player in side.players if player.user_id == user_id)
    return None


@dataclass
class Record:
    won: int = 0
    lost: int = 0

    def add(self, won: bool) -> None:
        if won:
            self.won += 1
        else:
            self.lost += 1

    @property
    def games(self) -> int:
        return self.won + self.lost

    def __str__(self) -> str:
        return f"{self.won}-{self.lost}"


@dataclass
class Standing:
    user_id: int
    name: str
    overall: Record
    #: The duels alone, by who went first.
    as_first: Record
    as_second: Record


def standings(played: Iterable[PlayedGame]) -> list[Standing]:
    """Everybody's record over the games that count, the most wins
    first, then the fewest losses."""
    counted = [game for game in played if game.counts]
    found: dict[int, Standing] = {}
    for game in counted:
        for side in game.sides:
            for player in side.players:
                row = found.setdefault(player.user_id, Standing(
                    player.user_id, latest_name(counted, player.user_id), Record(), Record(), Record()))
                row.overall.add(side.won)
                if game.is_duel:
                    (row.as_first if side.place == 1 else row.as_second).add(side.won)
    return sorted(found.values(), key=lambda row: (-row.overall.won, row.overall.lost, row.name.casefold()))


def first_record(played: Iterable[PlayedGame]) -> Record:
    """How whoever went first did, over the duels that count."""
    found = Record()
    for game in played:
        if game.is_duel and game.counts:
            found.add(game.sides[0].won)
    return found


def duels_between(played: Iterable[PlayedGame], one: int, other: int) -> list[PlayedGame]:
    return [game for game in played
            if game.is_duel and game.counts and game.side_of(one) and game.side_of(other)]


# -- The words ----------------------------------------------------------------


def _side_words(side: Side, show: Show) -> str:
    names = " and ".join(f"{show(player.name)} ({player.team})" for player in side.players)
    return f"{names} [P{side.place}]"


def game_line(game: PlayedGame, show: Show = str) -> str:
    """"**46**: ann (Blood Anarchs) [P2] beat bo (Moss Sentinels) [P1] on turn 14"."""
    winner = next(side for side in game.sides if side.won)
    losers = ", ".join(_side_words(side, show) for side in game.sides if not side.won)
    kind = "" if game.is_duel else f" ({VARIANT_LABELS[game.variant]})"
    test = "" if game.counts else " -- a test game, not counted"
    return f"**{game.number}**{kind}: {_side_words(winner, show)} beat {losers} on turn {game.turn}{test}"


def standings_lines(rows: Iterable[Standing]) -> list[str]:
    """The standings as a table in a fixed-width face: a heading, then a
    row a player."""
    lines = [f"{'Player':<{NAME_WIDTH}} {'W-L':>6} {'Win%':>5} {'as P1':>6} {'as P2':>6}"]
    for row in rows:
        share = f"{100 * row.overall.won / row.overall.games:.0f}%"
        lines.append(f"{row.name[:NAME_WIDTH]:<{NAME_WIDTH}} {str(row.overall):>6} {share:>5} "
                     f"{str(row.as_first):>6} {str(row.as_second):>6}")
    return lines


def versus_lines(duels: list[PlayedGame], one: int, other: int, show: Show = str) -> list[str]:
    """Two players' duels: the score, each one's as P1, the score by the
    teams they played -- the most played first -- then every game."""
    names = {who: show(latest_name(duels, who)) for who in (one, other)}
    score, first = Record(), {one: Record(), other: Record()}
    by_teams: dict[tuple[str, str], Record] = {}
    played: Counter = Counter()
    for game in duels:
        mine, theirs = game.side_of(one), game.side_of(other)
        score.add(mine.won)
        opener = one if mine.place == 1 else other
        first[opener].add(game.side_of(opener).won)
        teams = (mine.players[0].team, theirs.players[0].team)
        by_teams.setdefault(teams, Record()).add(mine.won)
        played[teams] += 1
    lines = [
        f"**{names[one]} {score} {names[other]}**",
        f"Going first: {names[one]} {first[one]}, {names[other]} {first[other]}",
        "",
        f"**By deck** ({names[one]}'s first)",
        *(f"{mine} {by_teams[mine, theirs]} {theirs}" for (mine, theirs), _ in played.most_common()),
        "",
        "**Games**",
        *(game_line(game, show) for game in duels),
    ]
    return lines
