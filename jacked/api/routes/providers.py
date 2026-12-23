"""``GET /api/providers``: the providers that jacked supports, and which CLIs are here."""

from __future__ import annotations

from fastapi import APIRouter

from jacked.findbin import find_bin
from jacked.providers import CATALOG

router = APIRouter()


@router.get("/providers")
def list_providers() -> dict:
    """The provider catalog, with ``installed`` for each CLI.

    No path goes in the answer: a path carries the user's home folder. A plain
    ``def``: the search reads the disk, so FastAPI runs it in a worker thread.
    """
    return {
        "providers": [
            {**provider._asdict(), "installed": find_bin(provider.bin) is not None}
            for provider in CATALOG
        ]
    }
