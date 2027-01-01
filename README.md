# aiarena-api

An async Python client for the [aiarena.net](https://aiarena.net) API, the ladder where StarCraft II bots play each
other.

> **Status: alpha.** The API may still change between minor versions.

It does the parts every script against aiarena ends up rewriting:

- **Retries:** server errors and dropped connections are retried with backoff; client errors are raised at once.
  Uploads and match requests are sent once, since the server may have carried out one it failed to answer for.
- **Paging:** list endpoints are read to the end with `async for`, ordered by id so that pages neither repeat nor skip
  rows that change while they are read.
- **Pacing:** an optional cap on requests per minute, shared by every concurrent caller, which tightens on its own
  while the server returns errors. aiarena is run by volunteers, so a long job should use it.
- **Bulk history:** `list_bot_match_participations` reads a bot's whole match history in large pages, ordered so that
  offset paging neither skips nor repeats rows, and shrinks the pages when deep offsets start failing.
- **Types:** responses are typed with TypedDicts that mirror aiarena's serializers (`aiarena_api.schema`).

## Install

```bash
pip install aiarena-api
```

The distribution is `aiarena-api` and the import name is `aiarena_api`. The bare `aiarena` name on PyPI belongs to an
unrelated project.

## Use

Every endpoint needs a token, from [your aiarena profile](https://aiarena.net/profile/token/). Pass it as `token=`, or
set `AIARENA_API_TOKEN`.

```python
import asyncio

from aiarena_api import AiArenaClient


async def main() -> None:
    async with AiArenaClient() as client:
        bot = await client.get_bot(961)
        print(bot["name"], bot["plays_race"]["label"])

        # The bot's last ten games, newest first.
        n = 0
        async for participation in client.list_bot_match_participations(961, newest_first=True, page_size=10):
            print(participation["match"], participation["result"], participation["result_cause"])
            n += 1
            if n == 10:
                break


asyncio.run(main())
```

For a bot you own you can also upload a new version and download its data and match logs:

```python
from pathlib import Path

async with AiArenaClient() as client:
    await client.update_bot(961, bot_zip=Path("build/MyBot.zip"), wiki_article_content="# MyBot\n...")
    data_zip = await client.download_bot_data(961)
    log_zip = await client.download_match_log(participation_id)
```

A supporter of aiarena can request matches, one a call, between any two bots on a map:

```python
async with AiArenaClient() as client:
    match_id = await client.request_match(961, 12, map_id)
```

See [Requesting matches](#requesting-matches) for the limit to keep to.

A long job, such as importing a season, should be paced:

```python
async with AiArenaClient(rate_per_minute=10) as client:
    ...
```

Endpoints without a method of their own are reachable with `client.get(path, params)`, `client.paginate(path, params)`
and `client.count(path, params)`, which take a path relative to `https://aiarena.net/api/`. An absolute URL is accepted
only on the API's own server, because every request carries your token; fetch anything else, such as a replay's
signed download URL, with a plain HTTP client.

## Command line

`aiarena-api` does what a bot's workflows need without writing Python, with the token in `AIARENA_API_TOKEN`.

### Uploading a bot

`aiarena-api update-bot` uploads a new version of a bot you own, for a release workflow. It sends only what it is
given, so a setting left out stays as it is on the site:

```bash
uvx aiarena-api update-bot 961 --zip build/MyBot_1.2.0.zip --description description.md --zip-private --data-enabled
```

`--description` replaces the bot's wiki article with the file's Markdown. The settings come in pairs:
`--zip-public` or `--zip-private`, `--data-public` or `--data-private`, and `--data-enabled` or `--data-disabled`,
whether the bot is given its data in its games. A refusal prints the server's reason and exits with 1.

### A bot's recent games

`aiarena-api bot-games` fetches the games of a bot you own that finished in the last hours, `--hours`, 24 by default,
for a workflow that checks them, such as one that reports the bot's crashes:

```bash
uvx aiarena-api bot-games 961 --hours 26 --out games
```

It writes `games/games.json`, and unpacks each game's log, which only the bot's owner may download, into a folder
named by its match, `games/5030848/`, holding the bot's `stdout.log` and `stderr.log`. `--out` must be a new or an
empty folder. `games.json` lists the games oldest first, from the bot's side:

```json
{
  "bot": 961,
  "since": "2026-12-29T05:17:00+00:00",
  "games": [
    {
      "match": 5030848,
      "participation": 10061696,
      "finished": "2026-12-29T21:44:10.123456Z",
      "map": "PylonAIE_v4",
      "opponent": "AnotherBot",
      "result": "loss",
      "result_cause": "crash",
      "game_steps": 9000,
      "log": "5030848"
    }
  ]
}
```

`result` and `result_cause` are the participation's, as `ParticipationResult` and `ResultCause` in `schema.py` list
them. `log` is the log's folder, or null when no log could be fetched: aiarena keeps none, or cleaned it up meanwhile,
or the token's user does not own the bot. A message on stderr says which, game by game. A game is in the window by
when it finished, and the listing reads a week further back, since a ladder match can wait for its round for days
before it is played.

### Requesting matches

`aiarena-api request-match` requests matches of a bot against each opponent on each map, `--count` times over, 1 by
default. This requests 2 opponents x 2 maps x 3 = 12 matches:

```bash
uvx aiarena-api request-match 961 --opponents 12 34 --maps PylonAIE_v4 MagannathaAIE_v2 --count 3
```

Bots are given by id, maps by id or by their exact name on aiarena. It says on stderr how many matches it is about to
request, then prints a line on stdout for each one requested: the match's id, the opponent and the map, separated by
tabs.

- **Disabled maps:** aiarena keeps the maps it no longer uses, and its API takes requests on them. A disabled map's name
  is refused before anything is requested, since it is easily an old version's; give its id to request it all the same.
- **Supporters only:** aiarena takes match requests over its API only from its supporters, bronze tier or higher, and
  refuses others with a 403 that says so.
- **Keep to your limit:** aiarena limits how many matches a user may request in 30 days. The defaults in its source are
  80 for bronze, 200 for silver and 600 for gold; its
  [match request page](https://aiarena.net/requestmatch/) shows yours and how many are left. The API does not appear to
  enforce the limit, and neither does this package, so count your requests and stay within it: the matches run on
  machines that volunteers provide.
- **A failure ends the command:** it prints the server's reason and how many matches were requested, and exits with 1.
  The ids printed until then are of matches that will be played. A request is never repeated, so after a timeout or a
  server error, check on aiarena whether the match was created before requesting it again.
- **No bot data is kept:** a requested match does not update either bot's stored data.

## Develop

```bash
uv sync
uv run pytest
uv run ruff check
```

Releases are made by tagging: the version is read from the latest git tag.
