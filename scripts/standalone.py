"""Build a downloadable, single-file Roomcomm CLI from its three local sources."""
import ast
from pathlib import Path
from textwrap import indent


def _replace(source: str, header: str, replacement: str) -> str:
    """Replace one complete statement, failing on source drift or ambiguity."""
    lines = source.splitlines(keepends=True)
    matches = [
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.stmt) and lines[node.lineno - 1].rstrip() == header
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one statement beginning with {header!r}")
    node = matches[0]
    lines[node.lineno - 1:node.end_lineno] = [replacement.rstrip() + "\n"]
    return "".join(lines)


def render(scripts: Path) -> bytes:
    """Return UTF-8 Python source. Never import or execute a build input."""
    cli = (scripts / "roomcomm.py").read_text(encoding="utf-8-sig")
    config = (scripts / "roomcomm_config.py").read_text(encoding="utf-8-sig")
    watch = (scripts / "roomcomm_watch.py").read_text(encoding="utf-8-sig")

    # Give each helper its own scope. The CLI already enables future annotations.
    config = _replace(config, "from __future__ import annotations", "")
    bootstrap = 'if "config" not in globals():'
    watch = _replace(watch, bootstrap, "")
    watch = _replace(watch, 'if __name__ == "__main__":', "")
    helpers = (
        "def _roomcomm_config():\n"
        + indent(config.rstrip(), "    ")
        + "\n\n    from types import SimpleNamespace\n"
        "    return SimpleNamespace(**locals())\n\n\n"
        "config = _roomcomm_config()\n\n\n"
        "def _roomcomm_watch(argv):\n"
        + indent(watch.rstrip(), "    ")
        # Preserve the listener's own argparse description.
        + "\n\n    __doc__ = _roomcomm_watch.__doc__\n"
        "    return main(argv)\n\n"
    )
    cli = _replace(cli, "        if __package__:", "        main = _roomcomm_watch")
    cli = _replace(cli, bootstrap, helpers)
    return ("#!/usr/bin/env python3\n# Generated from the Roomcomm CLI, config and watcher.\n"
            + cli).encode("utf-8")
