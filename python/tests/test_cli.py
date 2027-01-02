import json
from unittest.mock import Mock

import pytest

import voxwire.cli as cli
from voxwire import VoxwireError


def _argv(command, *rest):
    return [command] + (["abc"] if command in ("transcript", "end") else []) + list(rest)


@pytest.fixture
def client_factory(monkeypatch):
    client = Mock()
    for name in ("health", "create_session", "list_sessions", "list_rooms", "usage", "get_transcript", "end_session"):
        getattr(client, name).return_value = {}
    factory = Mock(return_value=client)
    monkeypatch.setattr(cli, "VoxwireClient", factory)
    return factory


@pytest.mark.parametrize("command", ["health", "session", "calls", "rooms", "usage", "transcript", "end"])
@pytest.mark.parametrize("url", [None, ""])
def test_cli_fallback(monkeypatch, client_factory, command, url):
    if url is None:
        monkeypatch.delenv("VOXWIRE_URL", raising=False)
    else:
        monkeypatch.setenv("VOXWIRE_URL", url)
    monkeypatch.delenv("VOXWIRE_API_KEY", raising=False)
    monkeypatch.setenv("VOXWIRE_API_KEYS", "server-only")
    cli.main(_argv(command))
    client_factory.assert_called_once_with("http://localhost:8000", api_key=None)


@pytest.mark.parametrize("command", ["health", "session", "calls", "rooms", "usage", "transcript", "end"])
def test_cli_env_and_flag_precedence(monkeypatch, client_factory, command):
    monkeypatch.setenv("VOXWIRE_URL", "https://env.example")
    monkeypatch.setenv("VOXWIRE_API_KEY", "env-key")
    cli.main(_argv(command))
    client_factory.assert_called_once_with("https://env.example", api_key="env-key")
    client_factory.reset_mock()
    cli.main(_argv(command, "--url", "https://flag.example", "--api-key", "flag-key"))
    client_factory.assert_called_once_with("https://flag.example", api_key="flag-key")
    client_factory.reset_mock()
    cli.main(_argv(command, "--url", "", "--api-key", ""))
    client_factory.assert_called_once_with("", api_key="")


@pytest.mark.parametrize("command", ["health", "session", "calls", "rooms", "usage", "transcript", "end"])
def test_help_does_not_show_api_key(monkeypatch, capsys, command):
    monkeypatch.setenv("VOXWIRE_API_KEY", "secret-value")
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 0
    assert "secret-value" not in capsys.readouterr().out


@pytest.mark.parametrize("command,method", [
    ("health", "health"),
    ("session", "create_session"),
    ("calls", "list_sessions"),
    ("rooms", "list_rooms"),
    ("usage", "usage"),
    ("transcript", "get_transcript"),
    ("end", "end_session"),
])
@pytest.mark.parametrize("message,status", [("cannot reach server: connection refused", None),
                                            ("GET /api request failed: 503 unavailable", 503)])
def test_cli_client_error(client_factory, capsys, command, method, message, status):
    getattr(client_factory.return_value, method).side_effect = VoxwireError(message, status)
    with pytest.raises(SystemExit) as exc:
        cli.main(_argv(command))
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == message + "\n"


@pytest.mark.parametrize("command,method", [
    ("health", "health"),
    ("session", "create_session"),
    ("calls", "list_sessions"),
    ("rooms", "list_rooms"),
    ("usage", "usage"),
    ("transcript", "get_transcript"),
    ("end", "end_session"),
])
def test_cli_client_success(client_factory, capsys, command, method):
    response = {"status": "ok"}
    getattr(client_factory.return_value, method).return_value = response
    cli.main(_argv(command))
    output = capsys.readouterr()
    assert output.out == json.dumps(response, indent=2) + "\n"
    assert output.err == ""


def test_end_passes_session_id(client_factory):
    cli.main(["end", "call-42"])
    client_factory.return_value.end_session.assert_called_once_with("call-42")


def test_end_requires_session_id(client_factory):
    with pytest.raises(SystemExit) as exc:
        cli.main(["end"])
    assert exc.value.code == 2
    client_factory.assert_not_called()


@pytest.mark.parametrize("command,method,option,number", [
    ("calls", "list_sessions", "--limit", 20),
    ("usage", "usage", "--days", 7),
])
def test_cli_metadata_filter(client_factory, command, method, option, number):
    cli.main([command, option, str(number), "--metadata", "organizationId=o1",
              "--metadata", "tag=a=b", "--metadata", "empty="])
    getattr(client_factory.return_value, method).assert_called_once_with(
        number, metadata={"organizationId": "o1", "tag": "a=b", "empty": ""}
    )


@pytest.mark.parametrize("command", ["calls", "rooms", "usage"])
@pytest.mark.parametrize("value", ["invalid", "=missing-key"])
def test_cli_invalid_metadata_filter(client_factory, capsys, command, value):
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--metadata", value])
    assert exc.value.code == 2
    assert "KEY=VALUE" in capsys.readouterr().err
    client_factory.assert_not_called()


def test_rooms_metadata_and_json_output(client_factory, capsys):
    response = [{"room_id": "room-42"}]
    client_factory.return_value.list_rooms.return_value = response
    cli.main(["rooms", "--metadata", "organizationId=o1", "--metadata", "tag=a=b", "--metadata", "empty="])
    client_factory.return_value.list_rooms.assert_called_once_with(metadata={
        "organizationId": "o1", "tag": "a=b", "empty": "",
    })
    assert capsys.readouterr().out == json.dumps(response, indent=2) + "\n"


def test_rooms_without_metadata(client_factory):
    cli.main(["rooms"])
    client_factory.return_value.list_rooms.assert_called_once_with(metadata=None)
