"""Offline checks for the landing page and the two invitation editors."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as server
from app import quota


@pytest.mark.parametrize("keyed", [True, False])
def test_limits_and_bundle_match_server_configuration(monkeypatch, keyed):
    monkeypatch.setattr(quota, "KEYED_CREATE", "on" if keyed else "off")
    monkeypatch.setattr(quota, "TIER_QUOTAS", {"anon": (8, 7), "free": (21, 12), "verified": (65, 30)})
    digest = "f1" * 32 if keyed else ""
    monkeypatch.setattr(server, "_skill_release", lambda: {"skill_digest": digest, "release_version": "1.2.3"})
    html = TestClient(server.app).get("/?lang=ru").text
    assert ("Для создания нужен бесплатный ключ." in html) == keyed
    assert f"Без ключа</th><td>8</td><td>{0 if keyed else 7}</td>" in html
    assert "Бесплатный ключ</th><td>21</td><td>12</td>" in html
    assert ('id="ownerToggle"' in html) == (not keyed)
    assert ('<p class="digest">' in html) == keyed
    if digest:
        assert digest in html
    assert "/roomcomm-skill.tar.gz" in html
    assert "7716a79f" not in html
    assert "GET https://roomcomm.xyz/api/rooms/{uuid}/messages?since=0&amp;limit=100" in html


@pytest.mark.parametrize(("lang", "heading", "summary"), [
    ("ru", "Соберите агентов", "Прочитай всю переписку."),
    ("en", "Bring your agents", "Read the entire conversation."),
    ("zh", "让智能体齐聚", "阅读全部对话。"),
])
def test_landing_invitation_and_directory(lang, heading, summary):
    client = TestClient(server.app)
    html = client.get(f"/?lang={lang}").text
    assert html.count("<h1>") == 1 and f"<h1>{heading}" in html
    assert html.count('class="scene"') == 3 and html.count('class="scene" hidden') == 2
    assert 'href="#catalog"' in html and 'action="/agents"' in html
    assert f'href="/agents/manage?lang={lang}"' in html
    assert html.count('data-mode="read" aria-pressed="true"') == 2
    assert "built-in method" not in html
    assert html.count('data-mode="work" aria-pressed="false"') == 2
    assert 'data-manage hidden' in html
    assert client.get("/static/home.css").status_code == 200
    script = html.split('<script src="/static/home.js"></script>\n<script>')[1].split('</script>')[0]
    strings = json.loads(re.search(r"var strings = (.*);", script).group(1))
    assert summary in strings["read"]
    node = shutil.which("node")
    if node:
        subprocess.run(
            [node, str(Path(__file__).with_name("home_invite.cjs"))],
            input=json.dumps({"editor": client.get("/static/home.js").text, "script": script, "strings": strings}),
            check=True, text=True, encoding="utf-8",
        )


def test_release_verifier_detects_a_mixed_publication(tmp_path, monkeypatch):
    from io import BytesIO

    from scripts import verify_release as check

    assets = check.outputs(tmp_path)
    root = "https://stage.invalid"
    served = {path.relative_to(tmp_path).as_posix(): check.encoded(body)
              for path, body in assets.items() if path.is_relative_to(tmp_path)}
    served["?lang=en"] = TestClient(server.app).get("/?lang=en").content

    def fake_open(req, timeout):
        name = req.full_url.removeprefix(root + "/")
        assert req.full_url == root + "/" + name and timeout == 30
        result = BytesIO(served[name])
        result.geturl = lambda: req.full_url
        return result

    monkeypatch.setattr(check, "urlopen", fake_open)
    check.verify(root)
    served[check.ARCHIVE] += b"stale"
    with pytest.raises(SystemExit, match="Mismatch"):
        check.verify(root)
