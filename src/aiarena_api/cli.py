"""The `aiarena-api` command, for what a bot's release workflow does without writing Python."""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from aiarena_api.client import TOKEN_ENV, AiArenaClient

# What `update-bot` can change, by the names its arguments are read into.
_BOT_CHANGES = (
    "zip",
    "description",
    "zip_publicly_downloadable",
    "data_publicly_downloadable",
    "data_enabled",
)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line `argv`, the process's own by default, and return the exit status."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not os.environ.get(TOKEN_ENV):
        parser.error(f"no aiarena API token: set {TOKEN_ENV}")
    if all(getattr(args, change) is None for change in _BOT_CHANGES):
        parser.error("nothing to change: give --zip, --description or one of the flags")
    for path in (args.zip, args.description):
        if path is not None and not path.is_file():
            parser.error(f"{path} is not a file")
    return asyncio.run(_update_bot(args))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aiarena-api", description=f"Change things on aiarena.net, with the token in {TOKEN_ENV}."
    )
    commands = parser.add_subparsers(dest="command", required=True)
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
    return parser


def _add_switch(
    parser: argparse.ArgumentParser, dest: str, true_flag: tuple[str, str], false_flag: tuple[str, str]
) -> None:
    """Add two flags, each a name and its help, that set `dest` to True and to False, and leave it None if neither is
    given, so that it is not sent."""
    pair = parser.add_mutually_exclusive_group()
    for (name, help_text), value in ((true_flag, True), (false_flag, False)):
        pair.add_argument(name, dest=dest, action="store_const", const=value, help=help_text)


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
