"""The `aiarena-api` command against a mocked server: respx intercepts httpx without going to the network."""

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from aiarena_api import DEFAULT_BASE_URL, TOKEN_ENV
from aiarena_api.cli import GAMES_FILE, main

BOT_URL = f"{DEFAULT_BASE_URL}/bots/961/"


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TOKEN_ENV, "test")


@pytest.fixture()
def bot_zip(tmp_path: Path) -> Path:
    path = tmp_path / "MyBot_1.2.0.zip"
    path.write_bytes(b"zip-bytes")
    return path


class TestUpdateBot:
    @respx.mock
    def test_the_zip_description_and_flags_are_sent(
        self, tmp_path: Path, bot_zip: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        description = tmp_path / "description.md"
        description.write_text("# MyBot 1.2.0 — a bot", encoding="utf-8")
        route = respx.patch(BOT_URL).mock(return_value=httpx.Response(200, json={}))

        status = main(
            ["update-bot", "961", "--zip", str(bot_zip), "--description", str(description), "--zip-private"]
            + ["--data-public", "--data-enabled"]
        )

        assert status == 0
        body = route.calls.last.request.content
        assert b'name="bot_zip"; filename="MyBot_1.2.0.zip"' in body
        assert b"zip-bytes" in body
        assert 'name="wiki_article_content"\r\n\r\n# MyBot 1.2.0 — a bot'.encode() in body
        assert b'name="bot_zip_publicly_downloadable"\r\n\r\nfalse' in body
        assert b'name="bot_data_publicly_downloadable"\r\n\r\ntrue' in body
        assert b'name="bot_data_enabled"\r\n\r\ntrue' in body
        assert route.calls.last.request.headers["Authorization"] == "Token test"
        assert capsys.readouterr().out == "Updated bot 961\n"

    @respx.mock
    def test_only_what_is_given_is_sent(self, bot_zip: Path) -> None:
        """A flag left out leaves the bot's setting as it is on the site."""
        route = respx.patch(BOT_URL).mock(return_value=httpx.Response(200, json={}))

        assert main(["update-bot", "961", "--zip", str(bot_zip)]) == 0
        body = route.calls.last.request.content
        assert b'name="bot_zip"' in body
        assert b"downloadable" not in body
        assert b"bot_data_enabled" not in body
        assert b"wiki_article_content" not in body

    @respx.mock
    def test_a_flag_alone_is_sent(self) -> None:
        """With no file to upload, httpx sends the fields as a plain form."""
        route = respx.patch(BOT_URL).mock(return_value=httpx.Response(200, json={}))

        assert main(["update-bot", "961", "--data-disabled"]) == 0
        assert route.calls.last.request.content == b"bot_data_enabled=false"

    @respx.mock
    def test_a_refusal_says_why_and_fails(self, bot_zip: Path, capsys: pytest.CaptureFixture[str]) -> None:
        route = respx.patch(BOT_URL).mock(return_value=httpx.Response(400, json={"bot_zip": ["File too large."]}))

        assert main(["update-bot", "961", "--zip", str(bot_zip)]) == 1
        assert route.call_count == 1
        assert capsys.readouterr().err == 'aiarena refused: 400 {"bot_zip":["File too large."]}\n'

    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(["--zip-public", "--zip-private"], id="both of a pair"),
            pytest.param([], id="nothing to change"),
            pytest.param(["--zip", "missing.zip"], id="a missing file"),
        ],
    )
    def test_a_wrong_command_line_is_refused_before_anything_is_sent(self, arguments: list[str]) -> None:
        with respx.mock(assert_all_called=False) as server:
            route = server.patch(BOT_URL)
            with pytest.raises(SystemExit) as exit_info:
                main(["update-bot", "961", *arguments])
        assert exit_info.value.code == 2
        assert not route.called

    def test_no_token_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, bot_zip: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv(TOKEN_ENV)

        with pytest.raises(SystemExit) as exit_info:
            main(["update-bot", "961", "--zip", str(bot_zip)])
        assert exit_info.value.code == 2
        assert TOKEN_ENV in capsys.readouterr().err


NOW = datetime.now(UTC)


def hours_ago(hours: float) -> str:
    """A time `hours` before now, as the server writes one."""
    return (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def made_up_match(match_id: int, *, created: float, finished: float | None, bot_seat: int = 1) -> dict[str, Any]:
    """A match of bot 961 created and finished the given hours ago, None for a match still playing, the bot in seat
    `bot_seat` against Opponent."""
    names = ("MyBot", "Opponent") if bot_seat == 1 else ("Opponent", "MyBot")
    result = None
    if finished is not None:
        result = {"created": hours_ago(finished), "bot1_name": names[0], "bot2_name": names[1], "game_steps": 9000}
    return {"id": match_id, "map": 7, "created": hours_ago(created), "result": result}


def made_up_participation(
    match_id: int, *, result: str = "loss", cause: str = "game_rules", log: bool = True, seat: int = 1
) -> dict[str, Any]:
    """Bot 961's side of a match, its id ten times the match's."""
    match_log = f"https://aiarena.net/media/{match_id}.zip" if log else None
    return {
        "id": match_id * 10,
        "match": match_id,
        "participant_number": seat,
        "result": result,
        "result_cause": cause,
        "match_log": match_log,
    }


def log_zip(stdout: str) -> bytes:
    """A match log as aiarena serves it: a zip of the bot's logs folder."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as log_files:
        log_files.writestr("stdout.log", stdout)
        log_files.writestr("stderr.log", "")
    return archive.getvalue()


def serve(
    server: respx.Router,
    matches: list[dict[str, Any]],
    participations: list[dict[str, Any]],
    *,
    more_matches: bool = False,
) -> dict[str, respx.Route]:
    """Serve bot 961's matches and participations, newest first, and its one map. With `more_matches`, the page of
    matches links to a next one, which serves the same matches again."""
    next_page = f"{DEFAULT_BASE_URL}/matches/?offset=50" if more_matches else None
    return {
        "matches": server.get(f"{DEFAULT_BASE_URL}/matches/").mock(
            return_value=httpx.Response(200, json={"next": next_page, "results": matches})
        ),
        "participations": server.get(f"{DEFAULT_BASE_URL}/match-participations/").mock(
            return_value=httpx.Response(200, json={"count": len(participations), "results": participations})
        ),
        "map": server.get(f"{DEFAULT_BASE_URL}/maps/7/").mock(
            return_value=httpx.Response(200, json={"id": 7, "name": "PylonAIE_v4"})
        ),
    }


def read_games(out: Path) -> dict[str, Any]:
    return json.loads((out / GAMES_FILE).read_text(encoding="utf-8"))


class TestBotGames:
    def test_the_games_that_finished_in_the_window_are_written_with_their_logs(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A match is in the window by when it finished. The listing reads a week past the window's start, for a
        match created days before it, and stops at the first match created earlier."""
        out = tmp_path / "games"
        matches = [
            made_up_match(106, created=1, finished=None),
            made_up_match(105, created=2, finished=1.5),
            made_up_match(104, created=26, finished=25.5),
            made_up_match(103, created=60, finished=23, bot_seat=2),
            made_up_match(102, created=100, finished=99),
            made_up_match(101, created=200, finished=199),
        ]
        participations = [
            made_up_participation(106),
            made_up_participation(105, cause="crash"),
            made_up_participation(104),
            made_up_participation(103, result="win", log=False, seat=2),
            made_up_participation(102),
        ]
        with respx.mock() as server:
            routes = serve(server, matches, participations, more_matches=True)
            log_route = server.get(f"{DEFAULT_BASE_URL}/match-participations/1050/match-log/").mock(
                return_value=httpx.Response(200, content=log_zip("Traceback (most recent call last):\n"))
            )

            assert main(["bot-games", "961", "--out", str(out)]) == 0

        assert routes["matches"].call_count == 1
        assert routes["map"].call_count == 1
        assert log_route.call_count == 1
        listing = read_games(out)
        assert listing["bot"] == 961
        assert [game["match"] for game in listing["games"]] == [103, 105]
        assert listing["games"][0] == {
            "match": 103,
            "participation": 1030,
            "finished": hours_ago(23),
            "map": "PylonAIE_v4",
            "opponent": "Opponent",
            "result": "win",
            "result_cause": "game_rules",
            "game_steps": 9000,
            "log": None,
        }
        assert (listing["games"][1]["result_cause"], listing["games"][1]["log"]) == ("crash", "105")
        assert (out / "105" / "stdout.log").read_text(encoding="utf-8") == "Traceback (most recent call last):\n"
        assert (out / "105" / "stderr.log").exists()
        assert capsys.readouterr().out.startswith("Wrote 2 games of bot 961 that finished since ")

    def test_a_log_gone_since_the_listing_is_left_out(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        out = tmp_path / "games"
        with respx.mock() as server:
            serve(server, [made_up_match(104, created=2, finished=1)], [made_up_participation(104)])
            server.get(f"{DEFAULT_BASE_URL}/match-participations/1040/match-log/").mock(
                return_value=httpx.Response(404)
            )

            assert main(["bot-games", "961", "--out", str(out)]) == 0

        assert read_games(out)["games"][0]["log"] is None
        errors = capsys.readouterr().err
        assert "match 104: its log is gone (404)" in errors
        assert "does the token's user own bot 961?" in errors

    def test_a_match_without_the_bot_s_participation_is_left_out(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out = tmp_path / "games"
        with respx.mock(assert_all_called=False) as server:
            serve(server, [made_up_match(104, created=2, finished=1)], [])

            assert main(["bot-games", "961", "--out", str(out)]) == 0

        assert read_games(out)["games"] == []
        assert "match 104: bot 961 has no participation in it" in capsys.readouterr().err

    def test_no_games_in_the_window_write_an_empty_listing(self, tmp_path: Path) -> None:
        out = tmp_path / "games"
        with respx.mock(assert_all_called=False) as server:
            routes = serve(server, [made_up_match(101, created=200, finished=199)], [])

            assert main(["bot-games", "961", "--hours", "6", "--out", str(out)]) == 0

        assert read_games(out)["games"] == []
        assert not routes["participations"].called

    def test_a_refusal_says_why_and_fails(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        with respx.mock() as server:
            server.get(f"{DEFAULT_BASE_URL}/matches/").mock(return_value=httpx.Response(403, text="Forbidden"))

            assert main(["bot-games", "961", "--out", str(tmp_path / "games")]) == 1

        assert capsys.readouterr().err == "aiarena refused: 403 Forbidden\n"

    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(["--hours", "0"], id="no hours"),
            pytest.param(["--hours", "nan"], id="hours not a number"),
            pytest.param(["--hours", "inf"], id="endless hours"),
            pytest.param(["--out", "{folder_with_a_file}"], id="a folder that holds a file"),
            pytest.param([], id="no folder"),
        ],
    )
    def test_a_wrong_command_line_is_refused_before_anything_is_sent(
        self, tmp_path: Path, arguments: list[str]
    ) -> None:
        folder_with_a_file = tmp_path / "old"
        folder_with_a_file.mkdir()
        (folder_with_a_file / GAMES_FILE).write_text("{}", encoding="utf-8")
        arguments = [argument.format(folder_with_a_file=folder_with_a_file) for argument in arguments]
        if "--out" not in arguments and arguments:
            arguments += ["--out", str(tmp_path / "games")]
        with respx.mock(assert_all_called=False) as server:
            route = server.get(url__startswith=DEFAULT_BASE_URL)
            with pytest.raises(SystemExit) as exit_info:
                main(["bot-games", "961", *arguments])
        assert exit_info.value.code == 2
        assert not route.called


REQUEST_URL = f"{DEFAULT_BASE_URL}/match-requests/request_single/"


def created(match_id: int) -> httpx.Response:
    return httpx.Response(201, json={"message": "Match requested successfully", "match_id": match_id})


class TestRequestMatch:
    @respx.mock
    def test_each_opponent_is_requested_on_each_map_count_times(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Every pairing is requested once before any is repeated."""
        route = respx.post(REQUEST_URL).mock(side_effect=[created(match_id) for match_id in range(101, 109)])

        assert main(["request-match", "961", "--opponents", "12", "34", "--maps", "7", "8", "--count", "2"]) == 0

        once = [b"bot1=961&bot2=12&map=7", b"bot1=961&bot2=12&map=8", b"bot1=961&bot2=34&map=7"]
        once.append(b"bot1=961&bot2=34&map=8")
        assert [call.request.content for call in route.calls] == once * 2
        output = capsys.readouterr()
        assert output.out.splitlines()[:3] == ["101\t12\t7", "102\t12\t8", "103\t34\t7"]
        assert len(output.out.splitlines()) == 8
        assert output.err == "Requesting 8 matches: opponents 2 x maps 2 x count 2\nRequested 8 matches\n"

    @respx.mock
    def test_a_map_is_found_by_its_name(self, capsys: pytest.CaptureFixture[str]) -> None:
        maps = [{"id": 7, "name": "PylonAIE_v4", "enabled": True}, {"id": 8, "name": "PylonAIE", "enabled": True}]
        respx.get(f"{DEFAULT_BASE_URL}/maps/").mock(return_value=httpx.Response(200, json={"results": maps}))
        route = respx.post(REQUEST_URL).mock(side_effect=[created(101), created(102)])

        assert main(["request-match", "961", "--opponents", "12", "--maps", "PylonAIE", "9"]) == 0

        assert [call.request.content[-5:] for call in route.calls] == [b"map=8", b"map=9"]
        assert capsys.readouterr().out == "101\t12\tPylonAIE\n102\t12\t9\n"

    def test_an_unknown_map_name_requests_nothing(self, capsys: pytest.CaptureFixture[str]) -> None:
        with respx.mock(assert_all_called=False) as server:
            maps = [{"id": 7, "name": "PylonAIE_v4", "enabled": True}]
            server.get(f"{DEFAULT_BASE_URL}/maps/").mock(return_value=httpx.Response(200, json={"results": maps}))
            route = server.post(REQUEST_URL)

            assert main(["request-match", "961", "--opponents", "12", "--maps", "PylonAIE_v4", "Pylon"]) == 1

        assert not route.called
        assert capsys.readouterr().err == "aiarena has no map named Pylon: nothing was requested\n"

    def test_a_disabled_map_s_name_requests_nothing(self, capsys: pytest.CaptureFixture[str]) -> None:
        with respx.mock(assert_all_called=False) as server:
            maps = [{"id": 7, "name": "PylonAIE_v4", "enabled": True}, {"id": 8, "name": "PylonAIE", "enabled": False}]
            server.get(f"{DEFAULT_BASE_URL}/maps/").mock(return_value=httpx.Response(200, json={"results": maps}))
            route = server.post(REQUEST_URL)

            assert main(["request-match", "961", "--opponents", "12", "--maps", "PylonAIE_v4", "PylonAIE"]) == 1

        assert not route.called
        assert "aiarena has disabled PylonAIE (id 8): nothing was requested" in capsys.readouterr().err

    @respx.mock
    def test_a_refused_map_listing_says_why_and_fails(self, capsys: pytest.CaptureFixture[str]) -> None:
        respx.get(f"{DEFAULT_BASE_URL}/maps/").mock(return_value=httpx.Response(403, text="Forbidden"))

        assert main(["request-match", "961", "--opponents", "12", "--maps", "PylonAIE_v4"]) == 1
        assert capsys.readouterr().err == "aiarena refused: 403 Forbidden\n"

    @respx.mock
    def test_a_refusal_partway_keeps_the_ids_requested_and_fails(self, capsys: pytest.CaptureFixture[str]) -> None:
        refusal = httpx.Response(403, json={"message": "You need to be a supporter to use this feature."})
        route = respx.post(REQUEST_URL).mock(side_effect=[created(101), refusal, created(103)])

        assert main(["request-match", "961", "--opponents", "12", "34", "56", "--maps", "7"]) == 1

        assert route.call_count == 2
        output = capsys.readouterr()
        assert output.out == "101\t12\t7\n"
        assert 'aiarena refused: 403 {"message":"You need to be a supporter to use this feature."}\n' in output.err
        assert "Requested 1 of 3 matches, and stopped at bot 34 on 7\n" in output.err
        assert "may have been requested" not in output.err

    @respx.mock
    @pytest.mark.parametrize(
        ("failure", "message"),
        [
            pytest.param(httpx.Response(502, text="Bad Gateway"), "aiarena refused: 502 Bad Gateway", id="a 502"),
            pytest.param(httpx.ReadTimeout(""), "no answer from aiarena: ReadTimeout('')", id="a timeout"),
        ],
    )
    def test_a_request_that_may_have_been_carried_out_is_not_repeated(
        self, failure: httpx.Response | Exception, message: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        route = respx.post(REQUEST_URL).mock(side_effect=[created(101), failure, created(103)])

        assert main(["request-match", "961", "--opponents", "12", "--maps", "7", "--count", "3"]) == 1

        assert route.call_count == 2
        output = capsys.readouterr()
        assert output.out == "101\t12\t7\n"
        assert message in output.err
        assert "The match may have been requested all the same" in output.err

    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(["--maps", "7"], id="no opponent"),
            pytest.param(["--opponents", "12"], id="no map"),
            pytest.param(["--opponents", "12", "--maps", "7", "--count", "0"], id="no matches"),
            pytest.param(["--opponents", "12", "961", "--maps", "7"], id="the bot against itself"),
        ],
    )
    def test_a_wrong_command_line_is_refused_before_anything_is_sent(self, arguments: list[str]) -> None:
        with respx.mock(assert_all_called=False) as server:
            route = server.route(url__startswith=DEFAULT_BASE_URL)
            with pytest.raises(SystemExit) as exit_info:
                main(["request-match", "961", *arguments])
        assert exit_info.value.code == 2
        assert not route.called
