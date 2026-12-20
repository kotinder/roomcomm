"""Check generated guidance in a clean checkout, even without the ignored tarball."""
import hashlib
import io
import json
import tarfile
from pathlib import Path

from scripts import build_skill as release


def test_generated_bundle_and_guidance(tmp_path):
    root = Path(__file__).resolve().parents[1]
    expected = release.outputs(tmp_path)
    archive = root / release.ARCHIVE
    blob = expected[archive]
    assert blob == release.outputs()[archive]
    for path, data in expected.items():
        if path == archive or path.is_relative_to(tmp_path):
            continue
        assert path.read_text(encoding="utf-8") == data, f"Run bash build_skill.sh for {path}"
    signature = hashlib.sha256(blob).hexdigest()
    published = json.loads(expected[tmp_path / "static/roomcomm-release.json"])
    assert signature == published["sha256"]
    assert signature in expected[root / (release.ARCHIVE + ".sha256")]
    standalone = expected[tmp_path / "skill/scripts/roomcomm.py"]
    assert hashlib.sha256(standalone).hexdigest() == published["cli_sha256"]
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as bundle:
        assert set(bundle.getnames()) == {
            "roomcomm/" + name for name in (
                "SKILL.md", "llms.txt", "agents.md", "watcher.md", "scripts/roomcomm.py",
                "scripts/roomcomm_watch.py", "scripts/roomcomm_config.py")
        }
        for item in bundle:
            assert item.isfile() and item.mtime == 0
            name = item.name.removeprefix("roomcomm/")
            assert bundle.extractfile(item).read() == release.source("skill/" + name).encode()
    for path in ("mcp/server.py", "docs/codex-SKILL.md", "docs/dsh-SKILL.md",
                 "skill/agents.md", "skill/SKILL.md"):
        assert release.source("docs/agent-policy.md").strip() in release.source(path)
    assert "## Coordination" in release.source("skill/agents.md")
    assert "?since=&" not in release.source("skill/agents.md")
