"""Herkunftsangaben (Provenance) fuer Import und Bericht.

Zweck: Ergebnisse bleiben ueber REW-Versionen, Kalibrierdateien und
Analyzer-Staende hinweg nachvollziehbar (Forschungsfrage 30, REW-5.40-
Hinweise in docs/REW_540_HINWEISE.md). Bezug: docs/SPECIFICATION.md
Abschnitt 3.A (Datenimport) und 3.F (Berichte).

Reine Dokumentation: Nichts hier beeinflusst Berechnung, Gates oder
Exporte. Nicht ermittelbare Angaben werden als `None` eingetragen, nie
geraten.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
from pathlib import Path
from typing import Any

from spatial_analyzer import __version__

# Von REW `GET /measurements/{uuid}` uebernommene Felder (REW-Name -> Schluessel).
REW_META_FIELDS: dict[str, str] = {
    "rewVersion": "rew_version",
    "sampleRate": "sample_rate_hz",
    "micCalPath": "mic_cal_file",
    "soundcardCalPath": "soundcard_cal_file",
    "date": "date",
}


def file_sha256(path: str | Path | None) -> str | None:
    """SHA-256 einer lokal lesbaren Datei, sonst None."""
    if not path:
        return None
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except (OSError, ValueError):
        return None


def _basename(path: str) -> str:
    """Dateiname unabhaengig vom Pfadtrenner (REW liefert Windows-Pfade)."""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5, check=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def analyzer_build_info() -> dict[str, Any]:
    """Version und (falls aus einem Git-Arbeitsbaum gestartet) Commit des Analyzers."""
    repo = Path(__file__).resolve().parent.parent
    commit = _git(["rev-parse", "HEAD"], repo) if (repo / ".git").exists() else None
    dirty: bool | None = None
    if commit:
        status = _git(["status", "--porcelain", "--untracked-files=no"], repo)
        dirty = None if status is None else bool(status)
    return {
        "analyzer_version": __version__,
        "git_commit": commit or None,
        "git_dirty": dirty,
        "python_version": platform.python_version(),
    }


def measurement_provenance(meta: dict[str, Any] | None, ir_windows_raw: dict[str, Any] | None) -> dict[str, Any]:
    """Herkunft einer REW-Messung aus Metadaten und IR-Fenstern.

    `meta` ist die Antwort von `GET /measurements/{uuid}` (oder None, wenn
    nicht abrufbar). Der Hash der Mikrofon-Kalibrierdatei wird nur
    berechnet, wenn der von REW gemeldete Pfad lokal lesbar ist; ausgegeben
    wird nur der Dateiname, nie der volle Pfad.
    """
    result: dict[str, Any] = {key: None for key in REW_META_FIELDS.values()}
    mic_cal_full: str | None = None
    soundcard_cal_full: str | None = None
    if isinstance(meta, dict):
        for rew_key, key in REW_META_FIELDS.items():
            value = meta.get(rew_key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                result[key] = value
        if isinstance(meta.get("micCalPath"), str):
            mic_cal_full = meta["micCalPath"]
        if isinstance(meta.get("soundcardCalPath"), str):
            soundcard_cal_full = meta["soundcardCalPath"]
    # Datenschutz: nur Dateinamen, keine lokalen Pfade (Benutzername) in Ausgaben.
    for key in ("mic_cal_file", "soundcard_cal_file"):
        value = result[key]
        result[key] = _basename(value) if isinstance(value, str) and value else None
    result["mic_cal_sha256"] = file_sha256(mic_cal_full)
    # Auch die Soundkarten-Kalibrierung: eine spaeter geaenderte Datei waere sonst
    # nicht nachweisbar ("Not applicable" o. ae. ist keine lesbare Datei -> None).
    result["soundcard_cal_sha256"] = file_sha256(soundcard_cal_full)
    result["ir_windows"] = dict(ir_windows_raw) if isinstance(ir_windows_raw, dict) else None
    return result


# --- Identitaet einer Messung (Sicherheitsregel 13.12.2026) ---------------------------
# REW-UUIDs sind ausschliesslich sitzungsgebundene Zugriffsschluessel: REW vergibt beim
# Laden einer .mdat ohne gespeicherte UUID (REW 5.20) jedes Mal eine neue, kopierte
# Dateien tragen gleiche UUIDs. Dauerhafte Identitaet: Fingerabdruck der Messdaten +
# Merkmale, bei jeder neuen Sitzung (import-rew) erneut geprueft.
UUID_ROLLE = "sitzungsgebundener Zugriffsschluessel, keine dauerhafte Identitaet"


def ir_fingerprint(ir: dict[str, Any]) -> str:
    """SHA-256 der Impulsantwort, wie `RewClient.get_impulse_response` sie liefert
    (Samples float64, Startzeit, Abtastintervall, Normierungsflag)."""
    import numpy as np

    samples = np.ascontiguousarray(np.asarray(ir["samples"], dtype="<f8"))
    head = f"{float(ir['start_time_s'])!r}|{float(ir['sample_interval_s'])!r}|{bool(ir.get('normalised', True))}|"
    return hashlib.sha256(head.encode("ascii") + samples.tobytes()).hexdigest()


def measurement_identity(meta: dict[str, Any] | None, ir: dict[str, Any]) -> dict[str, Any]:
    """Identitaetsblock fuer das Session-Manifest (`rew_provenance.identitaet`)."""
    meta = meta if isinstance(meta, dict) else {}
    return {
        "ir_sha256": ir_fingerprint(ir),
        "date": meta.get("date") if isinstance(meta.get("date"), str) else None,
        "uuid_rolle": UUID_ROLLE,
    }

