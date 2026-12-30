import json
import logging
import sys

from voxwire.utils.logger import JsonFormatter


def test_json_exception_is_one_line_and_redacts_call_tokens():
    url = "/ws?token=synthetic-secret&side=user"
    try:
        raise RuntimeError(f"connection failed: {url}")
    except RuntimeError:
        record = logging.LogRecord("voxwire", logging.ERROR, __file__, 1, "POST /x failed", (), sys.exc_info())

    line = JsonFormatter().format(record)
    assert len(line.splitlines()) == 1
    assert "synthetic-secret" not in line
    entry = json.loads(line)
    assert entry["message"] == "POST /x failed"
    assert "Traceback (most recent call last)" in entry["exception"]
    assert "RuntimeError: connection failed: /ws?token=***&side=user" in entry["exception"]


def test_json_without_exception_keeps_existing_fields():
    record = logging.LogRecord("voxwire", logging.INFO, __file__, 1, "ready", (), None)
    entry = json.loads(JsonFormatter().format(record))
    assert set(entry) == {"time", "level", "logger", "message"}
