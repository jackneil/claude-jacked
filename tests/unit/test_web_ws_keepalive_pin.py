"""The page's WebSocket keepalive constant matches the server ping interval.

websocket.js replaces an OPEN socket that receives no message for 2.5 times
_WS_KEEPALIVE_INTERVAL_MS. The server sends a ping every WS_KEEPALIVE_INTERVAL
seconds (jacked/api/main.py). If the two drift apart, every page can drop
healthy sockets. This test reads both files as text, so it needs no node.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WEBSOCKET_JS = REPO / "jacked" / "data" / "web" / "js" / "websocket.js"
MAIN_PY = REPO / "jacked" / "api" / "main.py"


def test_the_keepalive_constant_matches_the_server_interval():
    """The page's silence limit is built on the server ping interval; the two must agree."""
    server = re.search(r"^WS_KEEPALIVE_INTERVAL = (\d+)\b", MAIN_PY.read_text(encoding="utf-8"), re.M)
    page = re.search(r"^const _WS_KEEPALIVE_INTERVAL_MS = ([\d_]+);",
                     WEBSOCKET_JS.read_text(encoding="utf-8"), re.M)
    assert server, "WS_KEEPALIVE_INTERVAL not found in jacked/api/main.py"
    assert page, "_WS_KEEPALIVE_INTERVAL_MS not found in websocket.js"
    assert int(page.group(1).replace("_", "")) == int(server.group(1)) * 1000
