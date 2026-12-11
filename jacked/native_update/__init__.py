"""Self-contained native bundle detection, verified release download, and atomic self-update."""

from __future__ import annotations

GITHUB_REPO = "jackneil/claude-jacked"
GITHUB_API_LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_BASE_URL = f"https://github.com/{GITHUB_REPO}/releases/download"

ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})

WINDOWS_PUBLISHER = "JackMD LLC"
MAC_TEAM_ID = "H8935EWUM5"
MAC_BUNDLE_ID = "ai.hank.jacked"

BUNDLE_MARKER_NAME = "jacked-bundle.json"
SUMS_ASSET_NAME = "SHA256SUMS.txt"
