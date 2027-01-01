"""The `aiarena-api` command, for what a bot's workflows do without writing Python."""

import argparse
import asyncio
import io
import json
import math
import os
import sys
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from aiarena_api.client import TOKEN_ENV, AiArenaClient
from aiarena_api.schema import Match, MatchParticipation

# What `update-bot` can change, by the names its arguments are read into.
_BOT_CHANGES = (
    "zip",
    "description",
    "zip_publicly_downloadable",
    "data_publicly_downloadable",
    "data_enabled",
)

# `bot-games` finds a game by when it finished, but matches are listed by when they were created, so the listing reads
# this far past the start of the window, to catch a match created before it that finished inside it. A ladder match
# waits for its round: of 766,561 between 2025-02 and 2026-10, half finished 7 hours or more after they were created,
# one in a thousand 39 hours or more, and the slowest after 113 hours.
_LONGEST_FROM_CREATED_TO_FINISHED = timedelta(days=7)

# `bot-games` reads about a week of each listing's newest rows, so it asks for pages smaller than the client's.
_RECENT_PAGE_SIZE = 100

# The file `bot-games` writes into its folder.
GAMES_FILE = "games.json"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line `argv`, the process's own by default, and return the exit status."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not os.environ.get(TOKEN_ENV):
        parser.error(f"no aiarena API token: set {TOKEN_ENV}")
    if args.command == "update-bot":
        _check_update_bot(parser, args)
        return asyncio.run(_update_bot(args))
    if args.command == "request-match":
        _check_request_match(parser, args)
        return asyncio.run(_request_match(args))
    _check_bot_games(parser, args)
    return asyncio.run(_bot_games(args))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aiarena-api", description=f"Change and read things on aiarena.net, with the token in {TOKEN_ENV}."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _add_update_bot(commands)
    _add_bot_games(commands)
    _add_request_match(commands)
    return parser


def _add_update_bot(commands: Any) -> None:
    update_bot = commands.add_parser(
        "update-bot",
        help="change a bot you own",
        description="Change a bot the token's user owns, sending only what is given. An upload is sent once: a timeout"
        " can come after the server has stored it.",
    )
    update_bot.add_argument("bot_id", type=int, help="the bot's id, as in the address of its page")
    update_bot.add_argument("--zip", type=Path, help="a new zip of the bot")
    update_bot.add_argument(
        "--description",
        type=Path,
        help="a Markdown file to replace the bot's wiki article with; every send adds a revision",
    )
    _add_switch(
        update_bot,
        "zip_publicly_downloadable",
        ("--zip-public", "anyone may download the bot's zip"),
        ("--zip-private", "only you may download the bot's zip"),
    )
    _add_switch(
        update_bot,
        "data_publicly_downloadable",
        ("--data-public", "anyone may download the bot's data"),
        ("--data-private", "only you may download the bot's data"),
    )
    _add_switch(
        update_bot,
        "data_enabled",
        ("--data-enabled", "the bot is given its data in its games"),
        ("--data-disabled", "the bot is given no data in its games"),
    )


def _add_bot_games(commands: Any) -> None:
    bot_games = commands.add_parser(
        "bot-games",
        help="fetch a bot's recent games and their logs",
        description=f"Write the games of a bot that finished in the last hours to {GAMES_FILE} in a folder, and unpack"
        " each game's log, which only the bot's owner may download, into a folder of its own named by its match.",
    )
    bot_games.add_argument("bot_id", type=int, help="the bot's id, as in the address of its page")
    bot_games.add_argument(
        "--hours", type=float, default=24.0, help="how far back to look, by when a game finished (%(default)s)"
    )
    bot_games.add_argument("--out", type=Path, required=True, help="the folder to write to, new or empty")


def _add_request_match(commands: Any) -> None:
    request_match = commands.add_parser(
        "request-match",
        help="request matches of a bot against others",
        description="Request matches of a bot against each opponent on each map, --count times over: 3 opponents on 2"
        " maps with --count 2 are 12 matches. The token's user must be an aiarena supporter. aiarena limits the"
        " matches a user may request in 30 days, and this command does not check the limit: keep to it yourself.",
        epilog="Prints a line for each match requested: its id, the opponent and the map, separated by tabs. Each"
        " request is sent once, and the first that fails ends the command.",
    )
    request_match.add_argument("bot_id", type=int, help="the bot's id, as in the address of its page")
    request_match.add_argument(
        "--opponents", type=int, nargs="+", action="extend", required=True, metavar="BOT_ID", help="the opponents' ids"
    )
    request_match.add_argument(
        "--maps",
        nargs="+",
        action="extend",
        required=True,
        metavar="MAP",
        help="the maps, each by its id or its exact name on aiarena; a disabled map only by its id",
    )
    request_match.add_argument(
        "--count", type=int, default=1, help="how many matches against each opponent on each map (%(default)s)"
    )


def _add_switch(
    parser: argparse.ArgumentParser, dest: str, true_flag: tuple[str, str], false_flag: tuple[str, str]
) -> None:
    """Add two flags, each a name and its help, that set `dest` to True and to False, and leave it None if neither is
    given, so that it is not sent."""
    pair = parser.add_mutually_exclusive_group()
    for (name, help_text), value in ((true_flag, True), (false_flag, False)):
        pair.add_argument(name, dest=dest, action="store_const", const=value, help=help_text)


# --- update-bot


def _check_update_bot(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if all(getattr(args, change) is None for change in _BOT_CHANGES):
        parser.error("nothing to change: give --zip, --description or one of the flags")
    for path in (args.zip, args.description):
        if path is not None and not path.is_file():
            parser.error(f"{path} is not a file")


async def _update_bot(args: argparse.Namespace) -> int:
    description = None if args.description is None else args.description.read_text(encoding="utf-8")
    async with AiArenaClient() as client:
        try:
            await client.update_bot(
                args.bot_id,
                bot_zip=args.zip,
                wiki_article_content=description,
                bot_zip_publicly_downloadable=args.zip_publicly_downloadable,
                bot_data_publicly_downloadable=args.data_publicly_downloadable,
                bot_data_enabled=args.data_enabled,
            )
        except httpx.HTTPStatusError as error:
            # The server says why it refused, such as a zip over the owner's size limit.
            print(f"aiarena refused: {error.response.status_code} {error.response.text}", file=sys.stderr)
            return 1
    print(f"Updated bot {args.bot_id}")
    return 0


# --- bot-games


def _check_bot_games(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not math.isfinite(args.hours) or args.hours <= 0:
        parser.error("--hours must be a number more than 0")
    out: Path = args.out
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        parser.error(f"{out} is not a new or empty folder")


async def _bot_games(args: argparse.Namespace) -> int:
    since = datetime.now(UTC) - timedelta(hours=args.hours)
    args.out.mkdir(parents=True, exist_ok=True)
    async with AiArenaClient() as client:
        try:
            games = await _finished_games(client, args.bot_id, since=since, out=args.out)
        except httpx.HTTPStatusError as error:
            print(f"aiarena refused: {error.response.status_code} {error.response.text}", file=sys.stderr)
            return 1
    listing = {"bot": args.bot_id, "since": since.isoformat(), "games": games}
    (args.out / GAMES_FILE).write_text(json.dumps(listing, indent=2) + "\n", encoding="utf-8")
    logs = sum(1 for game in games if game["log"] is not None)
    if games and not logs:
        # aiarena hands a bot's logs only to its owner, and lists no log to anyone else.
        print(f"none of the games has a log: does the token's user own bot {args.bot_id}?", file=sys.stderr)
    print(
        f"Wrote {len(games)} games of bot {args.bot_id} that finished since {since:%Y-%m-%d %H:%M} UTC to {args.out},"
        f" {logs} with their logs"
    )
    return 0


async def _finished_games(client: AiArenaClient, bot_id: int, *, since: datetime, out: Path) -> list[dict[str, Any]]:
    """The bot's games that finished since `since`, oldest first, each game's log unpacked into `out`."""
    matches = await _matches_finished_since(client, bot_id, since=since)
    if not matches:
        return []
    oldest = matches[0]["id"]
    participations: dict[int, MatchParticipation] = {}
    async for participation in client.list_bot_match_participations(
        bot_id, newest_first=True, page_size=_RECENT_PAGE_SIZE
    ):
        if participation["match"] < oldest:
            break
        participations[participation["match"]] = participation
    map_names: dict[int, str] = {}
    games: list[dict[str, Any]] = []
    for match in matches:
        participation = participations.get(match["id"])
        if participation is None:
            print(f"match {match['id']}: bot {bot_id} has no participation in it, left out", file=sys.stderr)
            continue
        if match["map"] not in map_names:
            map_names[match["map"]] = (await client.get_map(match["map"]))["name"]
        log = await _unpack_log(client, participation, out / str(match["id"]))
        games.append(_game(match, participation, map_name=map_names[match["map"]], log=log))
    return games


async def _matches_finished_since(client: AiArenaClient, bot_id: int, *, since: datetime) -> list[Match]:
    """The bot's matches whose result came in since `since`, oldest first."""
    matches: list[Match] = []
    async for match in client.list_bot_matches(bot_id, newest_first=True, page_size=_RECENT_PAGE_SIZE):
        if datetime.fromisoformat(match["created"]) < since - _LONGEST_FROM_CREATED_TO_FINISHED:
            break
        result = match["result"]
        if result is not None and datetime.fromisoformat(result["created"]) >= since:
            matches.append(match)
    return sorted(matches, key=lambda match: match["id"])


async def _unpack_log(client: AiArenaClient, participation: MatchParticipation, folder: Path) -> str | None:
    """Unpack the participation's log into `folder`, and return the folder's name, or None if there is no log."""
    if not participation["match_log"]:
        return None
    try:
        archive = await client.download_match_log(participation["id"])
    except httpx.HTTPStatusError as error:
        # The log can be cleaned up between the listing and the download.
        if error.response.status_code not in (403, 404):
            raise
        print(f"match {participation['match']}: its log is gone ({error.response.status_code})", file=sys.stderr)
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as log_zip:
            log_zip.extractall(folder)
    except zipfile.BadZipFile:
        print(f"match {participation['match']}: its log is not a zip, left out", file=sys.stderr)
        return None
    return folder.name


def _game(match: Match, participation: MatchParticipation, *, map_name: str, log: str | None) -> dict[str, Any]:
    """One game as `games.json` lists it, from the bot's side."""
    result = match["result"]
    assert result is not None
    opponent = result["bot2_name"] if participation["participant_number"] == 1 else result["bot1_name"]
    return {
        "match": match["id"],
        "participation": participation["id"],
        "finished": result["created"],
        "map": map_name,
        "opponent": opponent,
        "result": participation["result"],
        "result_cause": participation["result_cause"],
        "game_steps": result["game_steps"],
        "log": log,
    }


# --- request-match


def _check_request_match(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.count < 1:
        parser.error("--count must be 1 or more")
    if args.bot_id in args.opponents:
        parser.error(f"bot {args.bot_id} cannot play against itself")


async def _request_match(args: argparse.Namespace) -> int:
    async with AiArenaClient() as client:
        try:
            map_ids, disabled = await _map_ids(client, args.maps)
        except httpx.HTTPStatusError as error:
            print(f"aiarena refused: {error.response.status_code} {error.response.text}", file=sys.stderr)
            return 1
        if disabled:
            print(
                f"aiarena has disabled {', '.join(disabled)}: nothing was requested. Give a disabled map by its id to"
                " request it all the same",
                file=sys.stderr,
            )
            return 1
        unknown = [name for name in args.maps if name not in map_ids]
        if unknown:
            print(f"aiarena has no map named {', '.join(unknown)}: nothing was requested", file=sys.stderr)
            return 1
        # Every pairing is requested once before any is repeated, so that a failure partway leaves them about even.
        pairings = [(opponent, map_name) for opponent in args.opponents for map_name in args.maps]
        matches = pairings * args.count
        print(
            f"Requesting {len(matches)} matches: opponents {len(args.opponents)} x maps {len(args.maps)}"
            f" x count {args.count}",
            file=sys.stderr,
        )
        for requested, (opponent, map_name) in enumerate(matches):
            try:
                match_id = await client.request_match(args.bot_id, opponent, map_ids[map_name])
            except (httpx.HTTPStatusError, httpx.TransportError) as error:
                _print_failed_request(error)
                print(
                    f"Requested {requested} of {len(matches)} matches, and stopped at bot {opponent} on {map_name}",
                    file=sys.stderr,
                )
                return 1
            # Flushed, so that the id of a match already requested is not lost if the command is killed.
            print(match_id, opponent, map_name, sep="\t", flush=True)
    print(f"Requested {len(matches)} matches", file=sys.stderr)
    return 0


async def _map_ids(client: AiArenaClient, maps: Sequence[str]) -> tuple[dict[str, int], list[str]]:
    """The id of each of `maps`, which are ids or names, leaving out a name aiarena does not have, and the names, with
    their ids, of those it has disabled.

    aiarena keeps every map it has used, and the match request endpoint takes a disabled one, which its website does
    not offer. An old version's name is easily given for the current one's, so a name is checked; an id is taken as
    it is.
    """
    map_ids = {name: int(name) for name in maps if name.isdecimal()}
    disabled: list[str] = []
    names = set(maps) - map_ids.keys()
    if names:
        async for item in client.list_maps():
            if item["name"] in names:
                map_ids[item["name"]] = item["id"]
                if not item["enabled"]:
                    disabled.append(f"{item['name']} (id {item['id']})")
    return map_ids, disabled


def _print_failed_request(error: httpx.HTTPStatusError | httpx.TransportError) -> None:
    """Say why a match request failed, and whether the match may exist all the same."""
    if isinstance(error, httpx.HTTPStatusError):
        print(f"aiarena refused: {error.response.status_code} {error.response.text}", file=sys.stderr)
        if error.response.status_code < 500:
            return
    else:
        print(f"no answer from aiarena: {error!r}", file=sys.stderr)
    print(
        "The match may have been requested all the same: check on aiarena before requesting it again", file=sys.stderr
    )
