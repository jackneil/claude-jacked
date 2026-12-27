"""The service's CPU meter: the version route feeds the line that doctor prints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from jacked.api.main import app
from jacked.service.cpu_meter import cpu_line


def test_doctor_can_read_the_numbers_that_the_version_route_sends(monkeypatch):
    """The two sides name the same fields. Without this, a rename on the route
    makes doctor treat every service as an old one and print nothing."""
    monkeypatch.setattr("jacked.version_check.check_version_cached", lambda *a, **k: None)
    line = cpu_line(TestClient(app).get("/api/version"))
    assert line is not None
    assert line.startswith("[bold]Service CPU:[/bold] ")
