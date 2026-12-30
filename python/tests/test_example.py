import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[2]
APP = ROOT / "examples" / "voice-agents" / "app.py"


def test_example_serves_only_the_sdk_folder():
    spec = importlib.util.spec_from_file_location("voice_agents_app", APP)
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    handler = app.Handler.__new__(app.Handler)  # no socket: only the path mapping is under test
    page = str(APP.parent / "index.html")

    assert Path(handler.translate_path("/sdk/index.js")) == ROOT / "js" / "src" / "index.js"
    for path in ("/sdk/../../.env", "/sdk//etc/hosts", "/sdk/../srcs/x", "/sdk/a/../../../README.md"):
        assert handler.translate_path(path) == page
