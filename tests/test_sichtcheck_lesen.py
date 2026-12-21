"""Lokale Bildschirmübergabe ohne Geräte, REW oder echte Desktopbilder."""

import base64
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.sichtcheck_lesen import read_frame

# Ein künstliches Pixel, kein Screenshot.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.fixture
def sample(tmp_path):
    def write(age=0, **fields):
        when = datetime.now(timezone.utc) - timedelta(seconds=age)
        status = dict(
            state="monitor",
            frame=1,
            sha256=hashlib.sha256(PNG).hexdigest(),
            captured=when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        )
        status.update(fields)
        (tmp_path / "Status.json").write_text(json.dumps(status), encoding="utf-8")
        (tmp_path / "Aktuell.png").write_bytes(PNG)
        return tmp_path

    return write


@pytest.mark.parametrize("source", ["window", "monitor"])
def test_current_frame(sample, source):
    path = sample(state=source)
    status, data = read_frame(path)
    assert data == PNG
    assert status["state"] == source
    reader = Path(__file__).parents[1] / "scripts" / "sichtcheck_lesen.py"
    result = subprocess.run(
        [sys.executable, "-B", str(reader), str(path), "--bild"], check=True, capture_output=True
    )
    assert result.stdout.strip() == b"data:image/png;base64," + base64.b64encode(PNG)


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "stopped"},
        {"state": "browser"},
        {"frame": 0},
        {"frame": True},
        {"sha256": "0" * 64},
        {"captured": "alt"},
        {"age": 21},
        {"age": -60},
    ],
)
def test_reject_invalid_frame(sample, fields):
    with pytest.raises(ValueError):
        read_frame(sample(**fields))


def test_reject_status_change_during_read(sample, monkeypatch):
    path = sample()
    original = Path.read_bytes

    def read_bytes(file):
        if file.name == "Aktuell.png":
            (path / "Status.json").write_text('{"state":"stopped"}', encoding="utf-8")
        return original(file)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with pytest.raises(ValueError, match="Bildwechsel"):
        read_frame(path)
