import getpass
import sys
from collections.abc import Callable

import httpx
import pytest
import respx
from pydantic import SecretStr

from belgian_transit_mcp import cli, server
from belgian_transit_mcp.config import (
    DELIJN_KEY_HEADER,
    DELIJN_KEY_URL,
    DELIJN_SEARCH_URL,
    IRAIL_BASE_URL,
    STIB_BASE_URL,
)
from belgian_transit_mcp.credentials import read_key, save_key
from tests.conftest import FakeKeyring, mock_delijn, mock_irail, mock_stations, mock_stib

pytestmark = pytest.mark.usefixtures("restore_logging")

TEST_URL = f"{DELIJN_SEARCH_URL}/zoek/haltes/Groenplaats"
KEY = "typed-key"


@pytest.fixture(autouse=True)
def _no_environment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DELIJN_API_KEY", "IRAIL_RATE_PER_SEC", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)

    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(server.RateLimiter, "acquire", acquire)


@pytest.fixture
def type_key(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Pretend to be a terminal in which someone types this at the key prompt."""

    def set_answer(answer: str) -> None:
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
        monkeypatch.setattr(getpass, "getpass", lambda _prompt: answer)

    return set_answer


@pytest.fixture
def no_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_prompt: str) -> str:
        raise AssertionError("asked for a key")

    monkeypatch.setattr(getpass, "getpass", fail)


def test_no_arguments_starts_the_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(server, "main", lambda: calls.append("started"))
    monkeypatch.setattr(sys, "argv", ["belgian-transit-mcp"])
    assert cli.main() == 0
    assert calls == ["started"]
    assert capsys.readouterr().out == ""


def test_invalid_settings_are_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("IRAIL_RATE_PER_SEC", "fast")
    assert cli.main(["check"]) == 1
    assert "IRAIL_RATE_PER_SEC" in capsys.readouterr().err


class TestSetup:
    def test_saves_a_working_key(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        route = mock_delijn(respx_mock)
        type_key(f" {KEY}\n")
        assert cli.main(["setup"]) == 0
        assert route.call_count == 1
        assert route.calls.last.request.headers[DELIJN_KEY_HEADER] == KEY
        assert read_key() == SecretStr(KEY)
        output = capsys.readouterr()
        assert DELIJN_KEY_URL in output.out
        assert KEY not in output.out + output.err

    def test_tests_the_typed_key_and_not_the_one_in_the_environment(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        route = mock_delijn(respx_mock)
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        type_key(KEY)
        assert cli.main(["setup"]) == 0
        assert route.calls.last.request.headers[DELIJN_KEY_HEADER] == KEY
        assert "DELIJN_API_KEY is also set here. It is ignored" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (httpx.Response(401, json={"message": "Unauthorized"}), "rejected the API key"),
            (httpx.Response(403), "Could not test the key: De Lijn returned HTTP 403"),
            (httpx.Response(200, json={}), "unexpected shape"),
        ],
    )
    def test_keeps_the_old_key_if_the_new_one_fails(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        capsys: pytest.CaptureFixture[str],
        response: httpx.Response,
        message: str,
    ) -> None:
        save_key(SecretStr("old-key"))
        respx_mock.get(TEST_URL).mock(return_value=response)
        type_key(KEY)
        assert cli.main(["setup"]) == 1
        assert read_key() == SecretStr("old-key")
        output = capsys.readouterr()
        assert message in output.err
        assert "Nothing was saved" in output.err
        assert KEY not in output.out + output.err

    def test_rejected_key_is_not_saved(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        fake_keyring: FakeKeyring,
    ) -> None:
        respx_mock.get(TEST_URL).respond(401)
        type_key(KEY)
        assert cli.main(["setup"]) == 1
        assert fake_keyring.passwords == {}

    def test_empty_input(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        type_key(" ")
        assert cli.main(["setup"]) == 1
        assert "No key entered" in capsys.readouterr().err

    @pytest.mark.parametrize("key", ["bad key", "bad\nkey", "bäd-key"])
    def test_key_that_does_not_fit_in_a_header(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        fake_keyring: FakeKeyring,
        capsys: pytest.CaptureFixture[str],
        key: str,
    ) -> None:
        type_key(key)
        assert cli.main(["setup"]) == 1
        output = capsys.readouterr()
        assert "characters that a key can't have" in output.err
        assert key not in output.out + output.err
        assert fake_keyring.passwords == {}

    def test_does_not_send_the_key_to_a_redirect(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        fake_keyring: FakeKeyring,
    ) -> None:
        elsewhere = respx_mock.get("https://example.com/").respond(200, json={"aantalHits": 1})
        respx_mock.get(TEST_URL).respond(302, headers={"Location": "https://example.com/"})
        type_key(KEY)
        assert cli.main(["setup"]) == 1
        assert not elsewhere.called
        assert fake_keyring.passwords == {}

    @pytest.mark.usefixtures("no_prompt")
    @pytest.mark.parametrize("stdin_is_terminal", [False, True])
    def test_needs_a_terminal(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        stdin_is_terminal: bool,
    ) -> None:
        # Windows reports the null device as a terminal, so stdin alone isn't enough.
        monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin_is_terminal, raising=False)
        assert cli.main(["setup"]) == 1
        assert "interactive terminal" in capsys.readouterr().err

    @pytest.mark.usefixtures("no_prompt")
    def test_broken_store_points_to_the_variable(
        self,
        fake_keyring: FakeKeyring,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(FakeKeyring, "priority", 0)
        assert cli.main(["setup"]) == 1
        error = capsys.readouterr().err
        assert "no usable credential store" in error
        assert "DELIJN_API_KEY" in error

    def test_store_that_fails_on_save(
        self,
        respx_mock: respx.MockRouter,
        type_key: Callable[[str], None],
        fake_keyring: FakeKeyring,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        mock_delijn(respx_mock)
        fake_keyring.error = OSError(f"cannot store {KEY}")
        type_key(KEY)
        assert cli.main(["setup"]) == 1
        error = capsys.readouterr().err
        assert "was not saved" in error
        assert KEY not in error


class TestShow:
    def test_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        assert cli.main(["setup", "--show"]) == 0
        output = capsys.readouterr().out
        assert "environment variable" in output
        assert "env-key" not in output

    def test_stored_key_wins_over_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        save_key(SecretStr("stored-key"))
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        assert cli.main(["setup", "--show"]) == 0
        output = capsys.readouterr().out
        assert "from the system's credential store" in output
        assert "It is ignored" in output
        assert "env-key" not in output

    def test_from_the_store(self, capsys: pytest.CaptureFixture[str]) -> None:
        save_key(SecretStr("stored-key"))
        assert cli.main(["setup", "--show"]) == 0
        output = capsys.readouterr().out
        assert "credential store" in output
        assert "stored-key" not in output

    def test_not_set(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["setup", "--show"]) == 0
        assert "not set" in capsys.readouterr().out

    def test_broken_store(
        self, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_keyring.error = OSError("locked")
        assert cli.main(["setup", "--show"]) == 0
        assert "credential store failed (OSError)" in capsys.readouterr().out


class TestReset:
    def test_removes_only_the_stored_key(
        self, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_keyring.passwords["other-app", "someone"] = "other"
        save_key(SecretStr("stored-key"))
        assert cli.main(["setup", "--reset"]) == 0
        assert fake_keyring.passwords == {("other-app", "someone"): "other"}
        assert "Removed" in capsys.readouterr().out

    def test_says_when_the_environment_variable_applies(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        save_key(SecretStr("stored-key"))
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        assert cli.main(["setup", "--reset"]) == 0
        assert "DELIJN_API_KEY is set here" in capsys.readouterr().out

    def test_nothing_stored(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["setup", "--reset"]) == 0
        assert "no stored" in capsys.readouterr().out

    def test_broken_store(
        self, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_keyring.error = OSError("locked")
        assert cli.main(["setup", "--reset"]) == 1
        assert "credential store failed" in capsys.readouterr().err


class TestCheck:
    @pytest.fixture(autouse=True)
    def irail(self, respx_mock: respx.MockRouter) -> None:
        mock_stations(respx_mock)
        mock_irail(respx_mock, "/liveboard", "departures")
        mock_irail(respx_mock, "/connections", "trips_depart")
        mock_irail(respx_mock, "/vehicle", "train_running")
        mock_irail(respx_mock, "/disturbances", "disturbances")
        mock_stib(respx_mock)

    def test_all_work(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["check"]) == 0
        assert sorted(capsys.readouterr().out.splitlines()) == [
            "[ ok ] STIB/MIVB: 8 stops, waiting times at 26 platforms, 19 messages",
            "[ ok ] departures: 7 trains from Gent-Sint-Pieters in the next hour",
            "[ ok ] disruptions: 5 messages",
            "[ ok ] stations: 715 stations",
            "[ ok ] train: EC 9250 with 10 stops",
            "[ ok ] trips: 6 trips from Gent-Sint-Pieters to Brussel-Centraal/Bruxelles-Central",
            "[skip] De Lijn: not configured. To set a key, run `belgian-transit-mcp setup` in a "
            "terminal, or set DELIJN_API_KEY.",
        ]

    def test_stored_de_lijn_key(
        self,
        respx_mock: respx.MockRouter,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        save_key(SecretStr("stored-key"))
        route = mock_delijn(respx_mock)
        assert cli.main(["check"]) == 0
        assert route.calls.last.request.headers[DELIJN_KEY_HEADER] == "stored-key"
        assert "[ ok ] De Lijn: 12 stops match Groenplaats" in capsys.readouterr().out

    def test_only_de_lijn_gets_the_key(self, respx_mock: respx.MockRouter) -> None:
        save_key(SecretStr("stored-key"))
        mock_delijn(respx_mock)
        assert cli.main(["check"]) == 0
        hosts = {
            call.request.url.host
            for call in respx_mock.calls
            if DELIJN_KEY_HEADER in call.request.headers
        }
        assert hosts == {"api.delijn.be"}

    def test_rejected_de_lijn_key_fails(
        self,
        respx_mock: respx.MockRouter,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("DELIJN_API_KEY", "env-key")
        respx_mock.get(TEST_URL).respond(401)
        assert cli.main(["check"]) == 1
        output = capsys.readouterr()
        assert "[fail] De Lijn: De Lijn rejected the API key." in output.out
        assert output.out.count("[ ok ]") == 6
        assert "env-key" not in output.out + output.err

    def test_broken_store_does_not_stop_the_check(
        self, fake_keyring: FakeKeyring, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_keyring.error = OSError("locked")
        assert cli.main(["check"]) == 0
        output = capsys.readouterr()
        assert "credential store failed (OSError)" in output.err
        assert "[skip] De Lijn" in output.out

    def test_one_failure_does_not_hide_the_others(
        self, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/disturbances").respond(403)
        assert cli.main(["check"]) == 1
        output = capsys.readouterr().out
        assert "[fail] disruptions: iRail returned HTTP 403." in output
        assert output.count("[ ok ]") == 5

    def test_stib_failure(
        self, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        respx_mock.get(f"{STIB_BASE_URL}/rt/WaitingTimes").respond(429)
        assert cli.main(["check"]) == 1
        output = capsys.readouterr().out
        assert "[fail] STIB/MIVB: The limit for STIB/MIVB data is reached" in output
        assert output.count("[ ok ]") == 5

    def test_no_train_to_follow(
        self, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
    ) -> None:
        respx_mock.get(f"{IRAIL_BASE_URL}/connections").respond(
            200, json={"timestamp": "1798114756", "connection": []}
        )
        assert cli.main(["check"]) == 1
        assert "[fail] train: No train from Gent-Sint-Pieters" in capsys.readouterr().out
