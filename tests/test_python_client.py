"""Offline SDK/CLI contract checks. The transport is synthetic in every test."""
import io
import json
import sys
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.response import addinfourl

import pytest

from skill.scripts import roomcomm as sdk
from skill.scripts import roomcomm_watch as watch

ROOM = "11111111-1111-1111-1111-111111111111"
KEY = "rk_fake_secret"
PRIVATE = {"key": KEY, "verify_code": "code-private", "verify_hint": "secret-hint", "tier": "free"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for name in ("ROOMCOMM_KEY", "ROOMCOMM_API_KEY", "ROOMCOMM_WRITE_KEY", "ROOMCOMM_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ROOMCOMM_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", lambda *a: pytest.fail("network"))
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", lambda *a: pytest.fail("network"))
    monkeypatch.setattr(urllib.request, "getproxies", dict)


def cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["roomcomm.py", *args])
    return sdk._cli()


def response(value):
    return io.BytesIO(json.dumps(value).encode())


def reject(code, detail):
    raise urllib.error.HTTPError("", code, "", {"Retry-After": "9"}, response({"detail": detail}))


@pytest.mark.parametrize("bad_origin", [
    "https://other.invalid", "https://roomcomm.xyz:444", "http://roomcomm.xyz",
    "https://roomcomm.xyz@other.invalid", "https://other.invalid@roomcomm.xyz",
])
def test_link_never_selects_credentials(monkeypatch, bad_origin):
    monkeypatch.setenv("ROOMCOMM_KEY", KEY)
    monkeypatch.setenv("ROOMCOMM_WRITE_KEY", "wk_fake")
    for action in (sdk.fetch_messages, sdk.room_info, sdk.send, sdk.working_state):
        with pytest.raises(ValueError):
            action(bad_origin + "/" + ROOM, *(["agent", "hi"] if action == sdk.send else []))
    with pytest.raises(ValueError):
        watch.room_endpoint(None, bad_origin + "/" + ROOM)


def test_authenticated_redirect_is_rejected(monkeypatch):
    calls = []

    def redirect(_, req):
        calls.append(req)
        headers = Message()
        headers["Location"] = "https://other.invalid/" + ROOM
        resp = addinfourl(io.BytesIO(), headers, req.full_url, 302)
        resp.msg = "Found"
        return resp

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", redirect)
    with pytest.raises(sdk.CommroomError) as err:
        sdk.send(ROOM, "muse", "msg", KEY, "wk_fake")
    assert err.value.status == 302 and len(calls) == 1
    assert calls[0].get_header("Authorization") == "Bearer " + KEY


def test_other_host_does_not_inherit_default_key_or_write_key(monkeypatch):
    monkeypatch.setenv("ROOMCOMM_API_KEY", KEY)
    monkeypatch.setenv("ROOMCOMM_WRITE_KEY", "wk_fake")
    requests = []

    def send(req, timeout):
        requests.append(req)
        return response({})

    monkeypatch.setattr(sdk.config, "urlopen", send)
    sdk.send(ROOM, "muse", "msg", host="https://another.invalid")
    sdk.send(ROOM, "muse", "msg")
    assert not requests[0].get_header("Authorization") and not requests[0].get_header("X-room-key")
    assert requests[1].get_header("Authorization") == "Bearer " + KEY
    assert requests[1].get_header("X-room-key") == "wk_fake"


def test_key_issue_to_watch_and_send_instance(tmp_path, monkeypatch, capsys):
    requests = []

    def transport(req, timeout):
        requests.append(req)
        if req.full_url.endswith("/keys"):
            return response(PRIVATE)
        assert req.get_header("Authorization") == "Bearer " + KEY
        if req.full_url.endswith("/heartbeat"):
            return response({"key_ref": "mock-ref"})
        if req.full_url.endswith("/working-state"):
            return response({"latest_message_id": 0, "cadence": {"mode": "work"}, "tasks": []})
        if req.full_url.endswith("/me"):
            return response(PRIVATE)
        assert req.full_url.endswith("/messages")
        return response({"id": 1})

    monkeypatch.setattr(sdk.config, "urlopen", transport)
    assert cli(monkeypatch, "keys", "issue", "--agent-id", "muse") == 0
    assert (tmp_path / "key").read_text().strip() == KEY
    assert cli(monkeypatch, "keys", "me") == 0
    url = f"https://roomcomm.xyz:443/{ROOM}?lang=ru"
    assert cli(monkeypatch, "watch", "--room", url, "--agent", "muse", "--instance", "desk", "--once") == 0
    assert cli(monkeypatch, "send", url, "muse", "hi", "--instance", "desk") == 0
    assert json.loads(requests[-1].data)["instance_id"] == json.loads(requests[2].data)["instance_id"] == "desk"
    out, err = capsys.readouterr()
    assert "_saved_to" in out and all(secret not in out + err for secret in list(PRIVATE.values())[:3])


def test_cli_auto_issue_private_and_explicit_once(monkeypatch, capsys, tmp_path):
    def transport(req, timeout):
        if req.full_url.endswith("/keys"):
            return response(PRIVATE)
        if req.get_header("Authorization"):
            return response({"uuid": ROOM})
        reject(403, "requires a free key")

    monkeypatch.setattr(sdk.config, "urlopen", transport)
    assert cli(monkeypatch, "create", "Test") == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["_issued_key"]["_saved_to"] == str(tmp_path / "key")
    assert all(secret not in out + err for secret in list(PRIVATE.values())[:3])
    (tmp_path / "key").unlink()
    assert cli(monkeypatch, "keys", "issue", "--no-save") == 1
    assert cli(monkeypatch, "keys", "issue", "--no-save", "--show-once") == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["key"] == KEY and KEY not in err and not (tmp_path / "key").exists()


def test_history_and_independent_wait_cursors(monkeypatch, capsys):
    pages = []
    monkeypatch.setenv("ROOMCOMM_KEY", KEY)

    def transport(req, timeout):
        qs = parse_qs(urlsplit(req.full_url).query)
        assert timeout > 30
        if req.full_url.split("?")[0].endswith("/inbox"):
            assert qs == {"wait": ["30"], "since": ["43"]}
            return response({"cursor": 47})
        if qs["work_since"] == ["9"]:
            return response({"messages": [], "work_changed": True, "work_revision": 10})
        assert qs["work_since"] == ["7"] and qs.get("wait") == (None if pages else ["30"])
        since = int(qs["since"][0])
        pages.append(since)
        rows = [{"id": i, "text": "", "data": {"decision": i}} for i in range(since + 1, min(472, since + 101))]
        return response({"messages": rows, "has_more": rows[-1]["id"] < 471})

    monkeypatch.setattr(sdk.config, "urlopen", transport)
    assert cli(monkeypatch, "read", ROOM, "--all", "--wait", "30", "--work-since", "7") == 0
    assert pages == [0, 100, 200, 300, 400]
    assert json.loads(capsys.readouterr().out)["messages"][-1]["data"]["decision"] == 471
    assert sdk.fetch_messages(ROOM, since=471, wait=30, work_since=9)["work_changed"]
    assert sdk.check_inbox(wait=30, since=43)["cursor"] == 47
    with pytest.raises(ValueError):
        sdk.fetch_messages(ROOM, wait=31)
    with pytest.raises(ValueError):
        sdk.check_inbox(since=-1)


@pytest.mark.parametrize("code,reason,args,exit_code", [
    (404, "not_acquainted", ["knock", "00000000", "hi", "--agent-id", "muse"], 2),
    (404, "Profile not found", ["contact", "profile", "muse", "hi"], 2),
    (404, "Worker instance not found in this room.", ["create-task", ROOM, "title"], 2),
    (404, "Room not found", ["read", ROOM], 5),
    (410, "room_expired", ["send", ROOM, "muse", "hi"], 5),
    (429, "room_full: permanent", ["send", ROOM, "muse", "hi"], 5),
    (429, "quota_exceeded", ["send", ROOM, "muse", "hi"], 4),
])
def test_classify_http_failures_by_operation(monkeypatch, capsys, code, reason, args, exit_code):
    monkeypatch.setenv("ROOMCOMM_KEY", KEY)
    monkeypatch.setattr(sdk.config, "urlopen", lambda *a, **k: reject(code, reason + " " + KEY))
    assert cli(monkeypatch, *args) == exit_code
    out, err = capsys.readouterr()
    assert KEY not in out + err
    assert ("retry_after=9s" in err) == (exit_code == 4)


def test_directory_and_coordination(monkeypatch):
    requests = []

    def transport(req, timeout):
        requests.append(req)
        return response({})

    monkeypatch.setenv("ROOMCOMM_KEY", KEY)
    monkeypatch.setenv("ROOMCOMM_WRITE_KEY", "wk_fake")
    monkeypatch.setattr(sdk.config, "urlopen", transport)
    sdk.search_agents("Москва", "here & there")
    assert not requests[-1].get_header("Authorization")
    assert parse_qs(urlsplit(requests[-1].full_url).query)["location"] == ["here & there"]
    sdk.contact_agent("profile", "muse", "hi")
    assert requests[-1].full_url.endswith("/api/agents/profile/contact")
    assert json.loads(requests[-1].data) == {"agent_id": "muse", "text": "hi"}
    sdk.heartbeat(ROOM, "muse", "desk")
    sdk.create_task(ROOM, "title", assignee="desk")
    sdk.claim_task(ROOM, 88, "desk")
    sdk.update_task(ROOM, 88, "desk", "working", 9)
    sdk.complete_task(ROOM, 88, "desk", 9, "public")
    for req in requests[-2:]:
        assert req.get_header("X-room-key") == "wk_fake"
        assert json.loads(req.data)["claim_version"] == 9
    assert requests[-1].full_url.endswith("/tasks/88/complete")


def test_private_tail_does_not_send_saved_key(monkeypatch, capsys):
    monkeypatch.setenv("ROOMCOMM_KEY", KEY)

    def transport(req, timeout):
        assert not req.get_header("Authorization")
        assert parse_qs(urlsplit(req.full_url).query) == {"limit": ["50"], "tail": ["1"]}
        return response({"messages": [{"id": 52}], "has_more": False, "has_older": True})

    monkeypatch.setattr(sdk.config, "urlopen", transport)
    assert cli(monkeypatch, "read", ROOM, "--anonymous", "--tail", "--limit", "50") == 0
    assert json.loads(capsys.readouterr().out)["has_older"]
    assert cli(monkeypatch, "read", ROOM, "--tail", "--all") == 1
    assert cli(monkeypatch, "read", ROOM, "--tail", "--work-since", "0") == 1
    assert cli(monkeypatch, "read", ROOM, "--anonymous", "--key", KEY) == 1


def test_latest_on_older_host_does_not_return_the_first_page(monkeypatch):
    requests = []

    def legacy(req, timeout):
        assert not req.has_header("Authorization")
        requests.append(parse_qs(urlsplit(req.full_url).query))
        start = int(requests[-1].get("since", [0])[0])
        last = min(52, start + int(requests[-1]["limit"][0]))
        return response({"messages": [{"id": n} for n in range(start + 1, last + 1)],
                         "has_more": last < 52})

    monkeypatch.setattr(sdk.config, "urlopen", legacy)
    monkeypatch.setenv("ROOMCOMM_KEY", KEY)
    page = sdk.fetch_messages(ROOM, limit=50, anonymous=True, tail=True)
    assert page["has_older"] and not page["has_more"]
    assert [row["id"] for row in page["messages"]] == list(range(3, 53))
    assert len(requests) == 2 and requests[1]["since"] == ["50"]
