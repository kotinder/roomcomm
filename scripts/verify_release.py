"""Read back the public release without installing it or contacting any room."""
import argparse
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

if __package__:
    from .build_skill import ARCHIVE, ROOT, VERSION, encoded, outputs
else:
    from build_skill import ARCHIVE, ROOT, VERSION, encoded, outputs


def verify(origin):
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or parsed.username):
        raise SystemExit("Pass only the HTTPS origin")
    base = origin.rstrip("/")

    def get(path):
        req = Request(base + "/" + path, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
        with urlopen(req, timeout=30) as reply:
            if reply.geturl() != req.full_url:
                raise SystemExit(f"Unexpected redirect on {path}")
            return reply.read(4 * 1024 * 1024)

    with TemporaryDirectory() as folder:
        root = Path(folder)
        assets = outputs(root)
        for path, data in assets.items():
            if path.is_relative_to(root):
                name = path.relative_to(root).as_posix()
                if get(name) != encoded(data):
                    raise SystemExit(f"Mismatch on {name}")
                print("OK", name)
        sha = hashlib.sha256(assets[ROOT / ARCHIVE]).hexdigest()
        home = get("?lang=en")
        if sha.encode() not in home or VERSION.encode() not in home:
            raise SystemExit("Landing page and published bundle disagree")
        print("OK", VERSION, sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="HTTPS origin to verify after deployment")
    verify(parser.parse_args().origin)
