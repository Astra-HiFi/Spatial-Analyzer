"""Bestätigung der Mikrofonkalibrierung aus dem bereits gelesenen REW-Eingang (#279)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

from .atomic_io import atomic_write_text
from .provenance import file_sha256

NO_CAL = "No cal file"
UNCALIBRATED = "Mikrofon nicht kalibriert"
LIMITS = (UNCALIBRATED + " – keine Filterfreigabe. Absoluter Klangverlauf, Zielkurve, "
          "Höhen und Tiefbasspegel sind nicht belastbar.")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _input(chain: Any) -> tuple[str, str]:
    if not isinstance(chain, dict):
        raise ValueError("REW-Eingang nicht abrufbar")
    driver = chain.get("driver")
    if isinstance(driver, dict):
        driver = driver.get("driver")
    fields = {"JAVA": ("java_input_device", "java_input_channel"),
              "ASIO": ("asio_device", "asio_input")}.get(str(driver).strip().upper())
    cal = chain.get("input_cal")
    if not fields or not isinstance(cal, dict):
        raise ValueError("Treiber oder Eingangskalibrierung unbekannt")
    keys = ("driver", "sample_rate", *fields)
    if any(chain.get(k) in (None, "", {}) or k in (chain.get("nicht_abrufbar") or []) for k in keys):
        raise ValueError("REW-Eingang unvollständig")
    separate = cal.get("separateCalFileForEachInput")
    selection = cal.get("currentInputSelection")
    if separate is False:
        data = cal.get("calDataAllInputs")
    elif separate is True and isinstance(selection, str) and selection.strip():
        per_input = cal.get("perInputCalData")
        data = per_input.get(selection) if isinstance(per_input, dict) else None
    else:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("calFilePath"), str):
        raise ValueError("Kalibrierdatei des gewählten Eingangs nicht feststellbar")
    return _digest([selection, *(chain[k] for k in keys)]), data["calFilePath"].strip()


def _orientation(path: str) -> int | None:
    match = re.search(r"(?:^|[_ -])(90|0)(?:deg|°)(?:[_. -]|$)", Path(path).name, re.I)
    return int(match[1]) if match else None


def _snapshot(chain: Any) -> dict[str, Any]:
    key, path = _input(chain)
    if path and not Path(path).is_absolute():
        raise ValueError("Kalibrierdatei ohne absoluten Pfad")
    digest = file_sha256(path)
    if path and digest is None:
        raise ValueError("Kalibrierdatei fehlt auf dem Datenträger oder ist nicht lesbar")
    return {"input_id": key, "path_id": _digest(path), "file": Path(path).name if path else None,
            "sha256": digest, "mode": "file" if path else "uncalibrated"}


def validate(record: Any) -> None:
    if not isinstance(record, dict) or record.get("confirmed") is not True:
        raise ValueError("Mikrofonkalibrierung nicht bestätigt")
    angle = record.get("orientation_deg")
    if type(angle) is not int or angle not in (0, 90):
        raise ValueError("Mikrofonausrichtung muss 0° oder 90° sein")
    for key in ("input_id", "path_id"):
        if not re.fullmatch("[0-9a-f]{64}", str(record.get(key))):
            raise ValueError("Mikrofonbestätigung unvollständig")
    name = record.get("file")
    if record.get("mode") == "uncalibrated":
        if name is not None or record.get("sha256") is not None or record["path_id"] != _digest(""):
            raise ValueError("Widersprüchliche Angabe zur fehlenden Kalibrierung")
    elif (record.get("mode") != "file" or not isinstance(name, str) or not name
          or not re.fullmatch("[0-9a-f]{64}", str(record.get("sha256")))):
        raise ValueError("Ungültige Kalibrierdatei")
    elif _orientation(name) not in (None, angle):
        raise ValueError("Kalibrierdatei passt nicht zur Mikrofonausrichtung")


def confirm(chain: Any, previous: dict[str, Any] | None, cache: Path, ask: Callable[[str], str],
            show: Callable[[str], None], angle: int | None = None, reset: bool = False) -> dict[str, Any]:
    current = _snapshot(chain)
    if previous is not None:
        validate(previous)
        if any(previous.get(k) != v for k, v in current.items()) or angle not in (None, previous["orientation_deg"]):
            raise ValueError("Mikrofon, Kalibrierung oder Ausrichtung im Lauf geändert. Messkette wiederherstellen.")
        return previous
    path = cache / (current["input_id"] + ".json")
    saved = None
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        validate(saved)
        if saved["mode"] != current["mode"] and not reset:
            raise ValueError("Kalibrierung mit/ohne Datei gewechselt. Prüfen und mit --mic-neu neu bestätigen.")
        same = all(saved.get(k) == v for k, v in current.items())
        if same and not reset and angle in (None, saved["orientation_deg"]):
            return saved
        show("WARNUNG: Mikrofonbestätigung erneuern. Bisher "
             f"{saved['orientation_deg']}°, {saved['file'] or 'ohne Kalibrierung'}.")
    show(f"Kalibrierdatei: {current['file'] or 'keine'}. 0° zum Lautsprecher, 90° nach oben.")
    if angle is None:
        answer = ask("Mikrofonausrichtung bestätigen [0/90], sonst Pause > ").strip()
        if answer not in ("0", "90"):
            raise ValueError("Ausrichtung nicht bestätigt")
        angle = int(answer)
    if saved and angle != saved["orientation_deg"]:
        show(f"WARNUNG: Ausrichtung wechselt von {saved['orientation_deg']}° auf {angle}°.")
    record = {**current, "orientation_deg": angle, "confirmed": True}
    validate(record)
    word = "JA" if current["file"] else "OHNE"
    if not current["file"]:
        show(LIMITS)
    if ask(f"{angle}°, {current['file'] or 'bewusst ohne Kalibrierung'}? {word} eingeben, sonst Pause > ").strip().upper() != word:
        raise ValueError("Mikrofonkalibrierung nicht bestätigt")
    atomic_write_text(path, json.dumps(record, ensure_ascii=False, indent=2))
    return record


def check_measurement(record: dict[str, Any], chain: Any, meta: Any) -> None:
    """Gegen die gespeicherte Eingangswahl und den aktuellen MeasurementSummary prüfen."""
    validate(record)
    key, path = _input(chain)
    if record["input_id"] != key or record["path_id"] != _digest(path):
        raise ValueError("Messung gehört nicht zur bestätigten Mikrofon-Messkette")
    reported = meta.get("micCalPath") if isinstance(meta, dict) else None
    if not isinstance(reported, str):
        raise ValueError("micCalPath nicht belegt")
    if record["mode"] == "uncalibrated":
        if reported.strip() != NO_CAL:
            raise ValueError("micCalPath widerspricht der Bestätigung ohne Kalibrierung")
    elif not path or Path(reported) != Path(path) or file_sha256(path) != record["sha256"]:
        raise ValueError("micCalPath oder Dateiinhalt weicht von der bestätigten Kalibrierung ab")


def comparison_key(report: dict[str, Any]) -> tuple[Any, ...] | None:
    prov = report.get("provenance")
    source = prov.get("input_provenance") if isinstance(prov, dict) else None
    record = source.get("mic_calibration") if isinstance(source, dict) else None
    try:
        validate(record)
    except ValueError:
        return None
    if not record or record["mode"] != "file":
        return None
    return record["orientation_deg"], record["file"], record["sha256"]
