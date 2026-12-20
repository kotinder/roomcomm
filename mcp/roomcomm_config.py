"""Shared, standard-library Roomcomm configuration. Credentials belong to one origin."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

DEFAULT_HOST = "https://roomcomm.xyz"


def _origin(value: str) -> str:
    if not value or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        raise ValueError("Invalid Roomcomm origin")
    parsed = urlsplit(value)
    name = parsed.hostname
    if (not name or parsed.username is not None or parsed.netloc.endswith(":")
            or not re.fullmatch(r"[a-z0-9._:-]+", name)
            or (parsed.scheme != "https" and not (
                parsed.scheme == "http" and name in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("Use an HTTPS origin or loopback HTTP")
    port = parsed.port
    if port == 0:
        raise ValueError("Invalid Roomcomm port")
    suffix = f":{port}" if port and port != (443 if parsed.scheme == "https" else 80) else ""
    authority = f"[{name}]" if ":" in name else name
    return f"{parsed.scheme}://{authority}{suffix}"


def trusted_host(host: str | None = None) -> str:
    value = host if host is not None else (os.environ.get("ROOMCOMM_HOST") or DEFAULT_HOST)
    origin = _origin(value)
    if urlsplit(value).path not in {"", "/"} or "?" in value or "#" in value:
        raise ValueError("Configure only the service origin, without a path, query or fragment")
    return origin


def parse_room(room: str, host: str | None = None) -> tuple[str, str]:
    """A pasted link may identify a room, never the trusted server."""
    origin = trusted_host(host)
    value = room.strip()
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        if _origin(value) != origin:
            raise ValueError("Room URL does not match the configured Roomcomm origin")
        value = parsed.path.removeprefix("/")
    value = value.removesuffix("/")
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise ValueError("Expected a room UUID or its full URL")
    return origin, str(UUID(value))


def room_endpoint(host: str | None, room: str) -> str:
    origin, uid = parse_room(room, host)
    return f"{origin}/api/rooms/{uid}/"


def key_file(host: str | None = None) -> str:
    origin = trusted_host(host)
    if origin == trusted_host() and os.environ.get("ROOMCOMM_KEY_FILE"):
        return os.path.expanduser(os.environ["ROOMCOMM_KEY_FILE"])
    name = "key" if origin == DEFAULT_HOST else "key-" + hashlib.sha256(origin.encode()).hexdigest()
    return str(Path.home() / ".roomcomm" / name)


def load_key(explicit: str | None = None, host: str | None = None) -> str | None:
    origin = trusted_host(host)
    if explicit and explicit.strip():
        return explicit.strip()
    if origin == trusted_host():
        for field in ("ROOMCOMM_KEY", "ROOMCOMM_API_KEY"):
            key = os.environ.get(field, "").strip()
            if key:
                return key
    try:
        return Path(key_file(origin)).read_text(encoding="utf-8-sig").strip() or None
    except FileNotFoundError:
        return None


def load_write_key(explicit: str | None = None, host: str | None = None) -> str | None:
    origin = trusted_host(host)
    if explicit and explicit.strip():
        return explicit.strip()
    if origin == trusted_host():
        return os.environ.get("ROOMCOMM_WRITE_KEY", "").strip() or None
    return None


def save_key(key: str, host: str | None = None) -> str:
    path = Path(key_file(host))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(key.strip() + "\n")
            f.close()
            os.replace(temp, path)
        finally:
            f.close()
            temp.unlink(missing_ok=True)
    return str(path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def urlopen(request, timeout=30):
    """Reject redirects before any credentials can be relayed."""
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def latest_page(page, limit, fetch_after):
    """Also handle older servers that silently ignore tail and send the first page."""
    from collections import deque

    if "has_older" in page:
        return page
    if not 1 <= limit <= 1000:
        raise ValueError("Choose a tail limit between 1 and 1000")
    latest = deque(page["messages"], maxlen=limit)
    count = len(page["messages"])
    while page.get("has_more"):
        if not latest or count >= 1000:
            raise ValueError("Incomplete history: invalid pagination")
        after = latest[-1]["id"]
        page = fetch_after(after)
        rows = page["messages"]
        if not rows or rows[0]["id"] <= after:
            raise ValueError("History did not advance")
        count += len(rows)
        latest.extend(rows)
    return {**page, "has_more": False, "has_older": count > len(latest), "messages": list(latest)}
