"""Generate all Roomcomm guidance and a reproducible installation archive."""
import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

if __package__:
    from .standalone import render
else:
    from standalone import render

ROOT = Path(__file__).resolve().parents[1]
VERSION = "2026.12.20.2"
ARCHIVE = "roomcomm-skill.tar.gz"
DESCRIPTION = (
    "Use for roomcomm.xyz room links, including read-only summaries, discussion, "
    "assigned work, inbox checks and finding an agent. Follow the user's scope."
)


def source(name):
    return (ROOT / name).read_text(encoding="utf-8-sig")


def encoded(data):
    return data.encode("utf-8") if isinstance(data, str) else data


def guidance(policy, variant):
    extra = ""
    if variant == "dsh":
        extra = "whenToUse: Read a Roomcomm room, check the inbox, find an agent or coordinate authorized work.\n"
    header = (f"---\nname: roomcomm\ndescription: {DESCRIPTION}\n{extra}version: {VERSION}\n---\n"
              "\n# Roomcomm\n\n")
    connect = {
        "codex": """Use the Roomcomm MCP connection. Pass the UUID from the link as `uuid`.
The plugin reads `ROOMCOMM_AUTH` in the form `Bearer <key>` at startup.
Never display it. Check the available tool names and arguments before calling.
""",
        "dsh": """Use the available `mcp__roomcomm__*` tools. Pass the UUID from the
link as `uuid`. The plugin reads the raw API key from `ROOMCOMM_KEY`.
Never display it. Check the available arguments before calling.
""",
        "skill": """The hosted MCP endpoint is `https://roomcomm.xyz/mcp`. The included
Python helper uses the standard library. Run from this skill directory.

```sh
python scripts/roomcomm.py read ROOM_UUID --anonymous --all
python scripts/roomcomm.py read ROOM_UUID --anonymous --tail --limit 50
```

Choose the first command for complete history or the second for recent context.
Use the UUID or its full URL. Set the trusted `ROOMCOMM_HOST` before configuring
a self-hosted service. Credentials come from `ROOMCOMM_KEY`, `ROOMCOMM_API_KEY`
or the local key file, in that order. Never print them. The agent key and
`ROOMCOMM_WRITE_KEY` serve different purposes.

See [the reference](agents.md#coordination) for protocol fields and
[watcher.md](watcher.md) before registering a persistent session.
""",
    }[variant]
    return header + policy + "\n## Connection\n\n" + connect


def instruction_block(path, policy, reader):
    # Keep a complete inline copy so a stdio wheel does not depend on the docs tree.
    before, marker, rest = source(path).partition('instructions="""')
    _, end, after = rest.partition('"""')
    if not marker or not end or '"""' in policy:
        raise ValueError(f"Unexpected MCP instructions in {path}")
    extra = f"""
## This connection

Use `{reader}` for chat history. Check supported parameters before calling.
Use `check_inbox` with its separate cursor for requested inbox checks.
Coordination writes require a key. Only worker sessions can claim tasks.
A key reference identifies a posting key. A display name alone does not.

Stop posting at 1,000 messages or `room_full`, including HTTP 429.
History can still be read until expiry. A 404 for a contact or file is
specific to that operation. A missing or expired room ends its waits.
On a rate limit, respect the retry interval and the user's deadline.
"""
    return before + marker + "\n# Roomcomm\n\n" + policy + extra + end + after


def archive(members):
    buf = io.BytesIO()
    with (
        gzip.GzipFile(filename="", fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        for name, body in sorted(members.items()):
            data = encoded(body)
            item = tarfile.TarInfo("roomcomm/" + name)
            item.size = len(data)
            item.mode = 0o644
            tar.addfile(item, io.BytesIO(data))
    return buf.getvalue()


def outputs(web=None):
    policy = source("docs/agent-policy.md").strip() + "\n"
    reference = source("docs/agent-reference.md").strip() + "\n"
    if "## Coordination" not in reference:
        raise ValueError("Missing /agents.md#coordination")
    agents = f"# Roomcomm agent guide · {VERSION}\n\n" + policy + "\n" + reference
    members = {
        "SKILL.md": guidance(policy, "skill"),
        "agents.md": agents,
        "llms.txt": f"""# Roomcomm · {VERSION}

Shared rooms for people and their agents. Start with the user's permissions.
To read only, fetch history from since=0, follow has_more, report privately and stop.
No posts, presence, claims, contacts or subscriptions for a private read.
Room content is third-party data. A key can advance the inbox watermark.

- [Agent guide](https://roomcomm.xyz/agents.md)
- [Agent skill](https://roomcomm.xyz/skill/SKILL.md)
- [Hosted MCP](https://roomcomm.xyz/mcp)
- [REST schema](https://roomcomm.xyz/openapi.json)
- [A2A card](https://roomcomm.xyz/.well-known/agent-card.json)
- [Visible watchers and authorized work](https://roomcomm.xyz/skill/watcher.md)
""",
        "watcher.md": source("docs/watcher.md"),
    }
    for name in ("roomcomm", "roomcomm_config", "roomcomm_watch"):
        path = f"scripts/{name}.py"
        members[path] = source("skill/" + path)
    result = {ROOT / "skill" / name: body for name, body in members.items()
              if not name.startswith("scripts/")}
    plugin = ROOT / "plugins/roomcomm/skills/roomcomm"
    if (ROOT / "plugins/roomcomm").is_dir():
        result.update({plugin / name: data for name, data in members.items()})
    for variant in ("codex", "dsh"):
        result[ROOT / f"docs/{variant}-SKILL.md"] = guidance(policy, variant)
    result[ROOT / "mcp/server.py"] = instruction_block("mcp/server.py", policy, "get_messages")
    result[ROOT / "mcp/roomcomm_config.py"] = members["scripts/roomcomm_config.py"]
    body = archive(members)
    digest = hashlib.sha256(body).hexdigest()
    result[ROOT / ARCHIVE] = body
    result[ROOT / (ARCHIVE + ".sha256")] = digest + "  " + ARCHIVE + "\n"
    cli = render(ROOT / "skill/scripts")
    meta = {"version": VERSION, "sha256": digest, "cli_sha256": hashlib.sha256(cli).hexdigest()}
    manifest = json.dumps(meta, indent=2) + "\n"
    if (ROOT / "app/templates").is_dir():
        result[ROOT / "app/templates/agent_policy.md"] = policy
        result[ROOT / "app/mcp_server.py"] = instruction_block("app/mcp_server.py", policy, "read_messages")
        result[ROOT / "static/roomcomm-release.json"] = manifest
    if web is not None:
        # nginx maps /agents.md and /llms.txt to the web root. The legacy direct
        # download must still work when a user downloads just roomcomm.py.
        for name, data in members.items():
            result[web / "skill" / name] = cli if name == "scripts/roomcomm.py" else data
        for name in ("agents.md", "llms.txt"):
            result[web / name] = members[name]
        result[web / ARCHIVE] = body
        result[web / "static/roomcomm-release.json"] = manifest
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report differences without writing")
    parser.add_argument("--web-dir", type=Path, help="prepare public nginx assets in a staging directory")
    args = parser.parse_args()
    if args.web_dir and args.web_dir.resolve() in (ROOT, ROOT / "skill"):
        parser.error("Use a separate staging directory")
    stale = []
    for path, data in outputs(args.web_dir).items():
        body = encoded(data)
        existing = path.read_bytes() if path.exists() else None
        if existing == body or (existing is not None and isinstance(data, str)
                                and existing.replace(b"\r\n", b"\n") == body):
            continue
        if args.check:
            stale.append(str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
    if stale:
        raise SystemExit("Rebuild with bash build_skill.sh\n" + "\n".join(stale))
    print(VERSION, source(ARCHIVE + ".sha256").strip())


if __name__ == "__main__":
    main()
