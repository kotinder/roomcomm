"""Exercise a single downloaded file offline, without the skill tree on its path."""
import ast
import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.standalone import render

SCRIPTS = Path(__file__).resolve().parents[1] / "skill" / "scripts"
ROOM = "11111111-1111-1111-1111-111111111111"
HOST = "https://offline.invalid"


@pytest.fixture(scope="module")
def source():
    return render(SCRIPTS)


def test_standalone_is_deterministic_source(source, tmp_path):
    for name in ("roomcomm", "roomcomm_config", "roomcomm_watch"):
        filename = f"{name}.py"
        text = (SCRIPTS / filename).read_text(encoding="utf-8-sig")
        (tmp_path / filename).write_text(text, encoding="utf-8-sig", newline="\r\n")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert render(tmp_path) == source
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"exec", "eval", "compile", "__import__"}
        if isinstance(node, ast.ImportFrom):
            assert not node.level and not node.module.startswith("roomcomm")
        if isinstance(node, ast.Import):
            assert not any(alias.name.startswith("roomcomm") for alias in node.names)


@pytest.mark.parametrize(("args", "expected"), [
    (["--help"], "watch"),
    (["read", "--help"], "--anonymous"),
    (["watch", "--help"], "Roomcomm listener"),
])
def test_download_runs_without_neighbors(source, tmp_path, args, expected):
    script = tmp_path / "roomcomm.py"
    script.write_bytes(source)
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", script.name, *args], cwd=tmp_path,
        env=dict(os.environ, ROOMCOMM_HOST=HOST, ROOMCOMM_KEY="synthetic-key"),
        capture_output=True, timeout=15, check=True,
    )
    assert expected in result.stdout.decode("utf-8")
    assert list(tmp_path.iterdir()) == [script]


def test_same_config_for_read_and_watch(source, tmp_path, monkeypatch):
    script = tmp_path / "roomcomm.py"
    script.write_bytes(source)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ROOMCOMM_HOST", HOST)
    monkeypatch.setenv("ROOMCOMM_KEY", "synthetic-key")
    monkeypatch.setenv("ROOMCOMM_WRITE_KEY", "synthetic-write")
    module = runpy.run_path(str(script))
    calls = []

    def offline(req, timeout):
        prefix = f"{HOST}/api/rooms/{ROOM}/"
        assert req.full_url.startswith(prefix)
        route = req.full_url.removeprefix(prefix).split("?")[0]
        calls.append(route)
        if route == "messages":
            assert not req.has_header("Authorization")
            return io.BytesIO(b'{"messages":[],"has_more":false}')
        assert req.get_header("Authorization") == "Bearer synthetic-key"
        if route == "heartbeat":
            assert json.loads(req.data)["role"] == "observer"
            return io.BytesIO(b'{"key_ref":"abc12345"}')
        assert route == "working-state"
        return io.BytesIO(b'{"cadence":{"mode":"work"},"tasks":[],"latest_message_id":32}')

    monkeypatch.setattr(module["config"], "urlopen", offline)
    with pytest.raises(ValueError):
        module["fetch_messages"](f"https://other.invalid/{ROOM}")
    assert module["fetch_messages"](ROOM, anonymous=True)["messages"] == []
    monkeypatch.setattr(sys, "argv", [script.name, "watch", "--agent", "desk", "--room", ROOM,
                                     "--once", "--state", "state.json"])
    assert module["_cli"]() == 0
    assert calls == ["messages", "heartbeat", "working-state"]
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["cursor"] == 32
