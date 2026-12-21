"""Atomares Schreiben von Textdateien (Befunde #19, #28, #33, #35; 09.12.2026).

Erst in eine Temp-Datei im Zielordner schreiben, auf die Platte bringen und
dann per `os.replace` an den Zielort: ein Abbruch hinterlaesst nie eine halb
geschriebene Datei, und eine vorhandene Datei bleibt bis zum Ersetzen intakt.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path


def publish_new_file(source: str, target: Path) -> None:
    """Fertige temporäre Datei im Zielordner ohne Überschreiben veröffentlichen.

    Windows rename verweigert ein vorhandenes Ziel auch bei einem Rennen und
    braucht keine Hardlinks. POSIX rename würde überschreiben. Dort bleibt
    das atomare Anlegen eines Links nötig. Der Aufrufer räumt den ggf. noch
    vorhandenen temporären Namen auf.
    """
    if os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)


def replace_with_retry(source: Path, target: Path) -> None:
    """Überbrückt eine kurze Windows-Dateisperre (#273), höchstens 2 s Wartezeit."""
    for delay in (0.05, 0.1, 0.2, 0.4, 0.5, 0.75):
        try:
            source.replace(target)
            return
        except PermissionError:
            time.sleep(delay)
    source.replace(target)


def atomic_write_text(path: str | Path, text: str, *, newline: str | None = None) -> Path:
    """Schreibt `text` (UTF-8) atomar nach `path` und gibt den Pfad zurueck."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        replace_with_retry(Path(tmp), target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target


def sha256_of(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
