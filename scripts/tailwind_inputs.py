"""The digest of every input of jacked/data/web/css/tailwind.css.

scripts/build_css.sh writes this digest into the header of the CSS file, and
tests/unit/test_web_tailwind_build.py computes it again. A different digest
means that the committed CSS is older than its inputs.

The inputs are the build scripts, the Tailwind config, every page and every
script under jacked/data/web (not the vendored scripts). Line endings are
normalized, so a Windows checkout with CRLF files gives the same digest.

Usage: python scripts/tailwind_inputs.py <repository root>
"""

import hashlib
import sys
from pathlib import Path


def input_paths(root):
    """Every input of the CSS build, sorted by its path from root."""
    root = Path(root)
    web = root / "jacked" / "data" / "web"
    vendor = web / "js" / "vendor"
    paths = {
        root / "scripts" / "build_css.sh",
        root / "scripts" / "tailwind_inputs.py",
        web / "tailwind.config.js",
        *web.glob("*.html"),
        *(p for p in (web / "js").rglob("*.js") if vendor not in p.parents),
    }
    return sorted(paths, key=lambda p: p.relative_to(root).as_posix())


def input_digest(root):
    """The SHA-256 digest of the inputs: each path and the digest of its bytes."""
    root = Path(root)
    digest = hashlib.sha256()
    for path in input_paths(root):
        data = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(path.relative_to(root).as_posix().encode() + b"\n")
        digest.update(hashlib.sha256(data).hexdigest().encode() + b"\n")
    return digest.hexdigest()


if __name__ == "__main__":
    print(input_digest(sys.argv[1]))
