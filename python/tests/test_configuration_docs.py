import json
import re
from pathlib import Path

import pytest

from voxwire.core.config import Settings


def test_configuration_table_matches_settings_defaults():
    doc = Path(__file__).resolve().parents[2] / "docs" / "configuration.md"
    if not doc.exists():
        pytest.skip("Repository documentation is not included in the Python package")

    # Only check the server settings table, before the separate SFU table.
    section = doc.read_text(encoding="utf-8").split("\n## ", 1)[0]
    rows = dict(re.findall(r"^\| `([A-Z][A-Z0-9_]*)` \| `([^\x60]*)` \|", section, re.MULTILINE))
    for name, field in Settings.model_fields.items():
        default = field.default
        expected = json.dumps(default, ensure_ascii=False) if isinstance(default, str) else str(default)
        assert name in rows, f"Missing setting in configuration table: {name}"
        assert rows[name] == expected, f"{name}: documented {rows[name]}, expected {expected}"


def test_unknown_dotenv_settings_are_ignored(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("UNKNOWN_LEGACY_SETTING=old-value\nPION_GRPC_URL=localhost:60051\n", encoding="utf-8")
    settings = Settings(_env_file=env_file)
    assert settings.PION_GRPC_URL == "localhost:60051"
    assert "UNKNOWN_LEGACY_SETTING" not in settings.model_dump()
