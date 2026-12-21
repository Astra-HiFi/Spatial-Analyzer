"""Startprüfung der geführten Sitzung. Liest einen vorhandenen REW-Schnappschuss.

Siehe docs/SPECIFICATION.md, Startprüfung der geführten Sitzung (#278).
"""
from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from importlib import import_module
import warnings

from .atomic_io import atomic_write_text
from .startpruefung import Pruefpunkt, _schutzpunkt
from .sweep_plan import WOHNZIMMER_SWEEP_LAENGE

HAND = ("Eingangshochpass und Invertierung", "L/R-Zuordnung", "freie REW-Plätze")
LABELS = {
    "input": "Eingang", "output": "Ausgang", "channel": "Eingangskanal",
    "output_cal": "Ausgangskalibrierung", "level": "Sweep-Pegel (dBFS)",
    "mic": "Mikrofon / Kalibrierdatei / Ausrichtung",
}


def cache_path(folder: Path, route: str) -> Path:
    return folder / (sha256(route.encode()).hexdigest() + ".json")


def windows_levels(devices: dict[str, str]) -> dict[str, int]:
    """Nur aktive Endpunkte derselben Richtung mit eindeutigem Anzeigenamen."""
    values = {}
    if sys.platform != "win32":
        return values
    try:
        AudioUtilities = import_module("pycaw.pycaw").AudioUtilities
    except Exception:  # Auch fehlende COM-Initialisierung darf die Sitzung nicht sperren.
        return values
    for flow, key in enumerate(("output", "input")):
        name = devices[key].removeprefix("EXCL:").strip()
        try:
            with warnings.catch_warnings():
                # pycaw liest auch optionale Geräteeigenschaften, die fehlen können.
                warnings.filterwarnings("ignore", "COMError attempting to get property", UserWarning)
                matches = [d for d in AudioUtilities.GetAllDevices(flow, 1) if d.FriendlyName == name]
            if len(matches) == 1:
                volume = matches[0].EndpointVolume
                scalar = volume.GetMasterVolumeLevelScalar()
                if 0 <= scalar <= 1 and not volume.GetMute():
                    values[key] = round(scalar * 100)
        except Exception:
            # COM-Fehler und beim Lesen entfernte Geräte sind kein Messwert.
            continue
    return values


def _snapshot(chain: dict, block: int | None, mic: dict) -> dict:
    def field(key, part=None):
        value = chain.get(key)
        if part:
            value = value.get(part) if isinstance(value, dict) else None
        if key in (chain.get("nicht_abrufbar") or []) or value is None:
            raise ValueError(f"REW: {key} nicht lesbar. Einstellungen > Soundkarte prüfen.")
        return value

    def device(key):
        name = field(key, "device")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"REW: {key} fehlt. Einstellungen > Soundkarte prüfen.")
        return name.strip()

    start, end = (20, 20000) if block in (1, 4) else (15, 2000)
    output_channel = field("java_output_channel", "channel")
    if not isinstance(output_channel, str) or not output_channel.strip():
        raise ValueError("REW > Messen: Ausgangskanal prüfen.")
    sweep = field("sweep")
    points = [
        Pruefpunkt("Abtastrate", "sample_rate", lambda v: v == {"value": 48000, "unit": "Hz"},
                   "REW > Einstellungen > Soundkarte: 48 kHz wählen."),
        Pruefpunkt("Sweep", "sweep", lambda v: isinstance(v, dict)
                   and v.get("length") == WOHNZIMMER_SWEEP_LAENGE
                   and v.get("startFrequency") == start and v.get("endFrequency") == end,
                   f"REW > Messen: {start}–{end} Hz, Länge {WOHNZIMMER_SWEEP_LAENGE}."),
        Pruefpunkt("Zeitbezug", "timing_reference", lambda v: v == "Acoustic",
                   "REW > Messen: akustische Timing-Referenz wählen."),
        Pruefpunkt("Referenzkanal", "java_ref", lambda v: v == {"channel": "L"},
                   "REW > Messen: Referenz links wählen."),
    ]
    failures = [p.anweisung for p in points if p.auswerten(field(p.pfad)).status == "offen"]
    if failures:
        raise ValueError(" ".join(failures))
    level = field("level", "value")
    if (field("level", "unit") != "dBFS" or type(level) not in (int, float)
            or not math.isfinite(level) or level > 0):
        raise ValueError("REW > Messen: Sweep-Pegel in dBFS prüfen.")
    channel = field("java_input_channel", "channel")
    if type(channel) is not int or channel < 1:
        raise ValueError("REW > Soundkarte: Eingangskanal prüfen.")
    cal = field("output_cal", "calData")
    if not isinstance(cal, dict) or not isinstance(cal.get("calFilePath"), str):
        raise ValueError("REW > Kal.-Dateien: Ausgangskalibrierung nicht lesbar.")
    return dict(driver="Java", input=device("java_input_device"), output=device("java_output_device"),
                channel=channel, output_cal=cal["calFilePath"], level=level, mic=mic,
                rate=48000, length=sweep["length"], timing="Acoustic L")


def check(chain: dict | None, *, route: str, block: int | None, mic: dict,
          folder: Path, before: dict | None, ask: Callable[[str], str],
          show: Callable[[str], None], reset: bool = False) -> dict:
    driver = (chain or {}).get("driver")
    if not isinstance(driver, dict) or "driver" in ((chain or {}).get("nicht_abrufbar") or []):
        raise ValueError("REW-Treiber nicht lesbar. Einstellungen > Soundkarte prüfen.")
    if driver.get("driver") == "ASIO":
        if before and before.get("rew"):
            raise ValueError("Treiber seit Beginn geändert. Messkette wiederherstellen.")
        show("ASIO: Startprüfung nicht live geprüft. Messkette und Pegel von Hand prüfen.")
        return {"status": "nicht geprüft", "route": route, "driver": "ASIO"}
    if driver.get("driver") != "Java" or chain is None:
        raise ValueError("Unbekannter REW-Treiber. Einstellungen > Soundkarte prüfen.")
    current = _snapshot(chain, block, mic)
    path = cache_path(folder, route)
    old = before if before and before.get("status") != "nicht geprüft" else None
    if old is None and path.exists() and not reset:
        old = json.loads(path.read_text(encoding="utf8"))
    if old is not None and (not isinstance(old, dict) or old.get("route") != route
                            or not isinstance(old.get("rew"), dict)
                            or not isinstance(old.get("plan"), list) or len(old["plan"]) != 2
                            or not isinstance(old.get("windows"), dict)):
        raise ValueError("Ungültige Vorbelegung. Neue Reihe mit --kette-neu bestätigen.")
    if before and before.get("driver") == "ASIO":
        raise ValueError("Treiber seit Beginn geändert. Messkette wiederherstellen.")
    saved = (old or {}).get("rew", {})
    changed = [key for key in current if saved.get(key) != current[key]]
    if before and changed:
        raise ValueError("Messkette seit Beginn geändert: " + ", ".join(changed))
    if old:
        plan = old["plan"]
    else:
        raw = ask("Pegelplan: Schutzgrenze und höhere kalibrierte Messgrenze in dB SPL (zwei ganze Zahlen) > ")
        if len(raw.split()) != 2 or not all(n.isdecimal() for n in raw.split()):
            raise ValueError("Beide Grenzen aus dem Pegelplan erforderlich.")
        plan = list(map(int, raw.split()))
    protection = _schutzpunkt(*plan)
    if ("measure_protection" in (chain.get("nicht_abrufbar") or [])
            or protection.auswerten(chain.get("measure_protection")).status != "ok"):
        raise ValueError(protection.anweisung)
    volumes = windows_levels(current)
    confirmed = (old or {}).get("confirmed_windows", {})
    if not isinstance(confirmed, dict):
        raise ValueError("Ungültige Windows-Vorbelegung.")
    for key in ("input", "output"):
        if key not in volumes:
            show(f"Windows-Lautstärke {LABELS[key]} nicht geprüft. Gerät und Stummschaltung prüfen.")
        elif old and (confirmed.get(key) != volumes[key] or key in changed):
            show(f"Windows > Sound > {LABELS[key]}: jetzt {volumes[key]} %, "
                 f"bestätigt {confirmed.get(key, 'nicht geprüft')}.")
    if changed:
        show(f"Messweg {route}, Java, 48 kHz, {current['length']}, akustische Referenz links.")
        for key, label in LABELS.items():
            if key not in changed:
                continue
            value = current[key]
            if key == "mic":
                value = f"{mic['file'] or 'ohne Datei'}, {mic['orientation_deg']}°"
            show(f"{label}: {value if value != '' else 'keine'}")
        if "mic" in changed and not mic["file"]:
            show("Keine Mikrofondatei. Nur Diagnose, keine Filterfreigabe.")
        for key, pct in volumes.items():
            show(f"Windows {LABELS[key]}: {pct} %")
        show("Standardgerät, primären Treiber und eingebautes Mikrofon auf Verwechslung prüfen. "
             "Windows > Sound > Eingabe: Mikrofonverbesserungen prüfen.")
        if sys.platform == "win32" and not current["output"].startswith("EXCL:") and route != "APO":
            show("Kein EXCL: am Ausgang. Sound > Weitere Soundeinstellungen > Gerät > "
                 "Eigenschaften > Erweitert > exklusiven Zugriff prüfen.")
        show(f"REW > Messen: Schutz {plan[0]} dB SPL, Messgrenze {plan[1]} dB SPL.")
        if ask("Ist das deine Messkette laut Pegelplan? JA, sonst Pause > ").strip().upper() != "JA":
            raise ValueError("Messkette nicht bestätigt. REW-Einstellungen prüfen und erneut starten.")
    manual: list[str] = list(HAND)
    if sys.platform != "win32" or any(not current[k].startswith("EXCL:") for k in ("input", "output")):
        manual.append("Betriebssystem-Abtastrate")
    report = dict(status="bestätigt", route=route, rew=current, plan=plan, windows=volumes,
                  confirmed_windows=volumes if changed else confirmed, ungeprueft=manual)
    if changed:
        atomic_write_text(path, json.dumps(report, ensure_ascii=False, allow_nan=False))
    show("REW-Messkette bestätigt. Nicht geprüft: " + ", ".join(manual) + ".")
    return report
