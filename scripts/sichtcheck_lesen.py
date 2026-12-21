"""Letztes bestätigtes Bild der lokalen REW-Sichtcheck-Seite lesen, ohne REW zu bedienen."""

import argparse
import base64
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def read_frame(folder: Path) -> tuple[dict, bytes]:
    """Bei ungeklärtem oder zu altem Stand kein Bild weitergeben."""
    status_file = folder / "Status.json"
    raw = status_file.read_bytes()
    status = json.loads(raw)
    if not isinstance(status, dict) or status.get("state") not in ("window", "monitor"):
        raise ValueError("Keine laufende Bildübergabe")
    if type(status.get("frame")) is not int or status["frame"] < 1:
        raise ValueError("Ungültige Bildnummer")
    if not isinstance(status.get("captured"), str) or not status["captured"].endswith("Z"):
        raise ValueError("UTC-Zeit fehlt")
    stamp = datetime.fromisoformat(status["captured"])
    png = (folder / "Aktuell.png").read_bytes()
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(png).hexdigest() != status.get(
        "sha256"
    ):
        raise ValueError("Bild und Status passen noch nicht zusammen")
    if status_file.read_bytes() != raw:
        raise ValueError("Bildwechsel beim Lesen")
    if not 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() <= 20:
        raise ValueError("Kein aktuelles Bild in den letzten 20 Sekunden")
    return status, png


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "folder", type=Path, nargs="?", default=Path(__file__).parent / "Astra-Sichtcheck"
    )
    parser.add_argument("--bild", action="store_true", help="Geprüftes Bild als data-URL ausgeben")
    args = parser.parse_args()
    try:
        status, png = read_frame(args.folder)
    except (OSError, ValueError, OverflowError) as exc:
        print(f"Sichtcheck ausgesetzt · {exc}", file=sys.stderr)
        return 1
    if args.bild:
        print("data:image/png;base64," + base64.b64encode(png).decode("ascii"))
    else:
        print(json.dumps(status))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
