"""The `aiarena-api` command against a mocked server: respx intercepts httpx without going to the network."""

from pathlib import Path

import httpx
import pytest
import respx

from aiarena_api import DEFAULT_BASE_URL, TOKEN_ENV
from aiarena_api.cli import main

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
