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

LABELS = {
    "high_pass": "Eingangshochpass", "invert": "Invertierung", "mapping": "L/R-Zuordnung (Index → Hardwarekanal)",
    "input": "Eingang", "output": "Ausgang", "channel": "Eingangskanal",
    "output_cal": "Ausgangskalibrierung", "level": "Sweep-Pegel (dBFS)",
    "mic": "Mikrofon / Kalibrierdatei / Ausrichtung",
}


def default_folder() -> Path:
    return Path.home() / "Documents" / "Spatial-Kampagnen" / "Messwege"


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


def _mapping(rows: object) -> dict[str, str]:
    error = "REW > Soundkarte: L/R-Zuordnung nicht eindeutig. Ausgangskanäle prüfen."
    if not isinstance(rows, list):
        raise ValueError(error)
    mapping = {}
    indices: set[int] = set()
    hardware: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(error)
        label, index, target = row.get("channelLabel"), row.get("index"), row.get("hardwareChannel")
        if (type(index) is not int or index < 1 or index in indices
                or type(target) is not int or target < 1 or target in hardware):
            raise ValueError(error)
        indices.add(index)
        hardware.add(target)
        if label in ("L", "R"):
            if label in mapping:
                raise ValueError(error)
            mapping[label] = f"{index} → {target}"
    if set(mapping) != {"L", "R"}:
        raise ValueError(error)
    return mapping


def _capacity(chain: dict, needed: int) -> dict[str, int]:
    maximum, stock = chain.get("max_measurements"), chain.get("stock_count")
    if (type(maximum) is not int or maximum <= 0 or type(stock) is not int or stock < 0
            or {"max_measurements", "stock_count"}.intersection(chain.get("nicht_abrufbar") or [])):
        raise ValueError("REW: Platzlimit oder Bestand nicht lesbar. Messungsliste prüfen.")
    if maximum - stock < needed:
        raise ValueError(f"REW: {maximum - stock} freie Plätze, {needed} benötigt. Messungen sichern "
                         "und vor dem Fortsetzen Platz für den restlichen Block schaffen.")
    return dict(maximum=maximum, stock=stock, needed=needed)


def sweep_limits(block: int | None) -> tuple[int, int]:
    return (20, 20000) if block in (1, 4) else (15, 2000)


def sweep_points(block: int | None) -> dict[str, Pruefpunkt]:
    """Getrennte Anzeigen für zwei Vorgaben aus derselben GET-Antwort."""
    start, end = sweep_limits(block)
    return {
        "sweep_length": Pruefpunkt(
            "Sweep-Länge", "sweep",
            lambda v: isinstance(v, dict) and v.get("length") == WOHNZIMMER_SWEEP_LAENGE,
            f"REW > Messen: Länge {WOHNZIMMER_SWEEP_LAENGE} wählen.",
        ),
        "sweep": Pruefpunkt(
            "Frequenzbereich", "sweep",
            lambda v: (isinstance(v, dict) and v.get("startFrequency") == start
                       and v.get("endFrequency") == end),
            f"REW > Messen: {start}–{end} Hz wählen.",
        ),
    }


def profile_points(block: int | None) -> dict[str, Pruefpunkt]:
    """Die Zeilen der Vorbereitung und der Start prüfen dieselben Werte."""
    return {
        "sample_rate": Pruefpunkt(
            "Abtastrate", "sample_rate", lambda v: v == {"value": 48000, "unit": "Hz"},
            "REW > Einstellungen > Soundkarte: 48 kHz wählen.",
        ),
        **sweep_points(block),
        "timing_reference": Pruefpunkt(
            "Zeitbezug", "timing_reference", lambda v: v == "Acoustic",
            "REW > Messen: akustische Timing-Referenz wählen.",
        ),
        "java_ref": Pruefpunkt(
            "Referenzkanal", "java_ref", lambda v: v == {"channel": "L"},
            "REW > Messen: Referenz links wählen.",
        ),
    }


def _level(chain: dict) -> float:
    raw = chain.get("level")
    level = raw.get("value") if isinstance(raw, dict) else None
    if ("level" in (chain.get("nicht_abrufbar") or []) or not isinstance(raw, dict)
            or raw.get("unit") != "dBFS" or level is None or type(level) not in (int, float)
            or not math.isfinite(level) or level > 0):
        raise ValueError("REW > Messen: Sweep-Pegel in dBFS prüfen.")
    return level


def check_protection(chain: dict, plan: list[int]) -> None:
    protection = _schutzpunkt(*plan)
    if ("measure_protection" in (chain.get("nicht_abrufbar") or [])
            or protection.auswerten(chain.get("measure_protection")).status != "ok"):
        raise ValueError(protection.anweisung)


def check_attempt(chain: dict | None, block: int | None, report: dict) -> None:
    """Vor und nach jedem Versuch nur gegen den bestätigten Startstand prüfen."""
    if report.get("status") != "bestätigt":
        return  # ASIO und Altbestand ohne Startprüfung bleiben manuell.
    plan, saved = report.get("plan"), report.get("rew")
    if not isinstance(plan, list) or len(plan) != 2 or not isinstance(saved, dict):
        raise ValueError("Startprüfung unvollständig. Messkette erneut prüfen.")
    if not chain or "sweep" in (chain.get("nicht_abrufbar") or []):
        raise ValueError("REW-Messkette oder Sweep nicht lesbar. Einstellungen prüfen.")
    check_protection(chain, plan)
    if _level(chain) != saved.get("level"):
        raise ValueError("Sweep-Pegel weicht vom bestätigten Pegelplan ab. Messreihe prüfen.")
    for point in sweep_points(block).values():
        if point.auswerten(chain.get(point.pfad)).status != "ok":
            raise ValueError(point.anweisung)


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

    output_channel = field("java_output_channel", "channel")
    if not isinstance(output_channel, str) or not output_channel.strip():
        raise ValueError("REW > Messen: Ausgangskanal prüfen.")
    sweep = field("sweep")
    points = profile_points(block).values()
    failures = [p.anweisung for p in points if p.auswerten(field(p.pfad)).status == "offen"]
    if failures:
        raise ValueError(" ".join(failures))
    level = _level(chain)
    channel = field("java_input_channel", "channel")
    if type(channel) is not int or channel < 1:
        raise ValueError("REW > Soundkarte: Eingangskanal prüfen.")
    cal = field("output_cal", "calData")
    if not isinstance(cal, dict) or not isinstance(cal.get("calFilePath"), str):
        raise ValueError("REW > Kal.-Dateien: Ausgangskalibrierung nicht lesbar.")
    high_pass, invert = field("input_options", "highPass"), field("input_options", "invert")
    if type(high_pass) is not bool or type(invert) is not bool:
        raise ValueError("REW > Soundkarte: Eingangshochpass und Invertierung prüfen.")
    mapping = _mapping(field("java_mapping", "mapping"))
    return dict(high_pass=high_pass, invert=invert, mapping=mapping, driver="Java",
                input=device("java_input_device"), output=device("java_output_device"),
                channel=channel, output_cal=cal["calFilePath"], level=level, mic=mic,
                rate=48000, length=sweep["length"], timing="Acoustic L")


def previous_check(path: Path, route: str, before: dict | None, reset: bool) -> dict | None:
    old = before if before and before.get("status") != "nicht geprüft" else None
    if old is None and path.exists() and not reset:
        old = json.loads(path.read_text(encoding="utf8"))
    if old is not None and (not isinstance(old, dict) or old.get("route") != route
                            or not isinstance(old.get("rew"), dict)
                            or not isinstance(old.get("plan"), list) or len(old["plan"]) != 2
                            or not isinstance(old.get("windows"), dict)):
        raise ValueError("Ungültige Vorbelegung. Neue Reihe mit --kette-neu bestätigen.")
    return old


def read_driver(chain: dict | None) -> str:
    driver = (chain or {}).get("driver")
    if not isinstance(driver, dict) or "driver" in ((chain or {}).get("nicht_abrufbar") or []):
        raise ValueError("REW-Treiber nicht lesbar. Einstellungen > Soundkarte prüfen.")
    return driver.get("driver", "")


def last_report(checks: list[dict]) -> dict | None:
    return next((v for v in reversed(checks) if v["status"] != "offen"), None)


def check(chain: dict | None, *, route: str, block: int | None, mic: dict,
          folder: Path, before: dict | None, ask: Callable[[str], str],
          show: Callable[[str], None], needed: int, reset: bool = False) -> dict:
    driver = read_driver(chain)
    if driver == "ASIO":
        if before and before.get("rew"):
            raise ValueError("Treiber seit Beginn geändert. Messkette wiederherstellen.")
        show(f"ASIO: Startprüfung nicht live geprüft. Messkette, Pegel und {needed} freie REW-Plätze prüfen.")
        return {"status": "nicht geprüft", "route": route, "driver": "ASIO"}
    if driver != "Java" or chain is None:
        raise ValueError("Unbekannter REW-Treiber. Einstellungen > Soundkarte prüfen.")
    capacity = _capacity(chain, needed)
    current = _snapshot(chain, block, mic)
    path = cache_path(folder, route)
    old = previous_check(path, route, before, reset)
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
    check_protection(chain, plan)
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
            if key in ("high_pass", "invert"):
                value = "ein" if value else "aus"
            elif key == "mapping":
                value = ", ".join(f"{side} {value[side]}" for side in ("L", "R"))
            elif key == "mic":
                value = f"{mic['file'] or 'ohne Datei'}, {mic['orientation_deg']}°"
            show(f"{label}: {value if value != '' else 'keine'}")
        if current["high_pass"]:
            show("Achtung: Der Eingangshochpass verändert die Bassmessung. REW > Soundkarte prüfen.")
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
    manual: list[str] = []
    if sys.platform != "win32" or any(not current[k].startswith("EXCL:") for k in ("input", "output")):
        manual.append("Betriebssystem-Abtastrate")
    report = dict(status="bestätigt", route=route, rew=current, plan=plan, windows=volumes,
                  confirmed_windows=volumes if changed else confirmed, ungeprueft=manual)
    if changed:
        atomic_write_text(path, json.dumps(report, ensure_ascii=False, allow_nan=False))
    # Der Bestand gehört nur ins Manifest, nie in den Vergleich der Messwege.
    report["capacity"] = capacity
    show("REW-Messkette bestätigt." + (" Nicht geprüft: " + ", ".join(manual) + "." if manual else ""))
    return report
