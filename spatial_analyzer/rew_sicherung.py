"""G2: Inhaltskontrolle lokaler REW-Sicherungen. Siehe docs/SPECIFICATION.md 3.H."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np

from . import rew_konventionen as rk
from .mdat import MdatParser
from .rew_client import RewApiError, decode_frequency_response


STANDARD_ORDNER = Path.home() / "Desktop" / "HiFi-Projekt" / "Spatial-Sicherungen"


def ordner() -> Path:
    """Ablage der Sicherungen. `SPATIAL_SICHERUNGEN` (absoluter Pfad) ersetzt den Standard."""
    wert = os.environ.get("SPATIAL_SICHERUNGEN", "").strip()
    if not wert:
        return STANDARD_ORDNER
    pfad = Path(wert)
    if not pfad.is_absolute() or ".." in pfad.parts:
        raise RewApiError("SPATIAL_SICHERUNGEN muss ein absoluter Pfad ohne '..' sein")
    return pfad


def digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def ir_digest(samples: np.ndarray) -> str:
    return hashlib.sha256(samples.astype(">f4").tobytes()).hexdigest()


def fr_fingerabdruck(raw: Any, meta: dict[str, Any]) -> dict[str, Any]:
    fr = decode_frequency_response(raw, null_hz_linear=True)
    phase = fr["phase_deg"]
    return {
        "fr": ir_digest(fr["spl_db"]),
        "phase": None if phase is None else ir_digest(phase),
        "raster": ir_digest(fr["freq_hz"]),
        "einheit": fr["unit"], "glaettung": fr["smoothing"],
        "text": digest([meta.get("title"), meta.get("notes") or ""]),
    }


def pruefe_datei(pfad: Path, erwartet: dict[str, Any]) -> str:
    """UUID nur zur Zuordnung. IR separat gegen die unveraenderte API-Antwort pruefen."""
    raw = pfad.read_bytes()
    daten = MdatParser().parse_bytes_all(raw, sicherung=True)
    if daten.skipped or not daten.records or len(daten.records) != len(erwartet):
        raise RewApiError("Sicherung unvollstaendig oder ohne pruefbare Messdaten")
    gesehen: set[str] = set()
    for record in daten.records:
        uid = record.unknown_fields["rew_measurement"]["uuid"]
        ir = record.impulse_response
        if not uid or uid in gesehen or uid not in erwartet:
            raise RewApiError("Sicherung mit fehlender, doppelter oder unbekannter Messung")
        gesehen.add(uid)
        soll = erwartet[uid]
        if ir is None:
            # Die Datei belegt Betrag und Raster. Phase separat vor/nach Save und nach Load per API.
            fr = record.frequency_response
            titel = record.unknown_fields["rew_measurement"]["title"]
            if (fr is None or "ir" in soll or ir_digest(fr.spl_db) != soll.get("fr")
                    or ir_digest(fr.frequency_hz) != soll.get("raster")
                    or digest([titel, record.notes]) != soll.get("text")):
                raise RewApiError(f"Sicherung: Frequenzgang oder Metadaten abweichend bei {uid}")
            continue
        if "ir" not in soll:
            raise RewApiError(f"Sicherung: unerwartete IR bei {uid}")
        # REW b156, docs/belege/rew_rohdaten_b156_20261219.json, ir_rueckweg.
        percent = ir.samples.astype(np.float32) * rk.IR_FAKTOR
        if (ir_digest(percent) != soll["ir"] or ir.start_time_s != soll["start"]
                or abs(ir.sample_interval_s * soll["rate"] - 1.0) > 1e-6):
            raise RewApiError(f"Sicherung: IR oder Zeitbezug abweichend bei {uid}")
    return hashlib.sha256(raw).hexdigest()
