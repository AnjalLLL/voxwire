from unittest.mock import Mock

import pytest

import voxwire.cli as cli


def _argv(command, *rest):
    # transcript takes a positional session id; the other commands do not
    return [command] + (["abc"] if command == "transcript" else []) + list(rest)


@pytest.fixture
def client_factory(monkeypatch):
    client = Mock()
    for name in ("health", "create_session", "list_sessions", "usage", "get_transcript"):
        getattr(client, name).return_value = {}
    factory = Mock(return_value=client)
    monkeypatch.setattr(cli, "VoxwireClient", factory)
    return factory


@pytest.mark.parametrize("command", ["health", "session", "calls", "usage", "transcript"])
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


@pytest.mark.parametrize("command", ["health", "session", "calls", "usage", "transcript"])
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


@pytest.mark.parametrize("command", ["health", "session", "calls", "usage", "transcript"])
def test_help_does_not_show_api_key(monkeypatch, capsys, command):
    monkeypatch.setenv("VOXWIRE_API_KEY", "secret-value")
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 0
    assert "secret-value" not in capsys.readouterr().out
