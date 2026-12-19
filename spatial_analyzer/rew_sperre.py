"""Eine Schreibsperre je Benutzer fuer alle REW-Ports und Spatial-Klone.

Siehe docs/SPECIFICATION.md, Abschnitt 3.H (REW-API-Sicherheit).
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import BinaryIO

from spatial_analyzer.rew_client import RewApiError


def _pfad() -> Path:
    """Fest je Benutzer, bewusst nicht ueber SPATIAL_SICHERUNGEN verschiebbar:
    zwei Prozesse mit verschiedener Einstellung muessen dieselbe Sperre sehen."""
    if os.name != "nt":
        return Path.home() / ".spatial-rew.lock"
    from spatial_analyzer.rew_sicherung import STANDARD_ORDNER

    STANDARD_ORDNER.mkdir(parents=True, exist_ok=True)
    return STANDARD_ORDNER / ".spatial-rew.lock"


def _sperren(datei: BinaryIO) -> None:
    # Nie die Datei loeschen. Ein anderer Prozess koennte sonst eine zweite anlegen.
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(datei.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(datei.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


class Schreibsperre:
    """Nicht wartend. Schliessen des Handles gibt die Betriebssystemsperre frei."""

    def __init__(self) -> None:
        self._datei: BinaryIO | None = None
        self._inhaber: tuple[int, threading.Thread] | None = None

    def __enter__(self) -> None:
        if self._datei is not None:
            raise RewApiError("REW-Schreibsperre bereits aktiv")
        try:
            datei = _pfad().open("a+b")
            try:
                datei.seek(0)
                _sperren(datei)
            except BaseException:
                datei.close()
                raise
        except OSError as exc:
            raise RewApiError(f"REW-Schreibsperre belegt oder nicht verfuegbar: {exc}") from exc
        self._datei = datei
        self._inhaber = (os.getpid(), threading.current_thread())

    def pruefe(self) -> None:
        if self._inhaber != (os.getpid(), threading.current_thread()):
            raise RewApiError("Keine eigene REW-Schreibsperre")

    def __exit__(self, *exc: object) -> None:
        self.pruefe()
        assert self._datei is not None
        self._inhaber = None
        datei, self._datei = self._datei, None
        datei.close()
