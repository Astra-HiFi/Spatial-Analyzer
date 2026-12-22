"""Leseansicht der Startprüfung für den Messabend (docs/SPECIFICATION.md, 3.I).

Keine Vorbelegung schreiben und keine Rückfrage stellvertretend beantworten.
Nur der Sitzungsablauf bestätigt die Messkette und schreibt das Manifest.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import mic_calibration as mic, rew_client, session_start as start
from .rew_sperre import Schreibsperre
from .startpruefung import SCHUTZ_FLAGS


@dataclass(frozen=True)
class Value:
    actual: str = ""
    status: str = "unknown"
    target: str = ""


@dataclass
class Comparison:
    values: dict[str, Value] = field(default_factory=dict)
    problem: str = ""
    port: str = ""
    limit: int | None = None
    signature: str = ""

    @property
    def ready(self) -> bool:
        """Nur der Einstieg in die Rückfragen, keine Messfreigabe."""
        return not self.problem and self.values.get("chain", Value()).status in ("ok", "pending")


def _part(data, name):
    return data.get(name) if isinstance(data, dict) else None


def _describe(key: str, data) -> str:
    if key == "sweep_length":
        return str(_part(data, "length") or "")
    if key == "sweep":
        low, high = _part(data, "startFrequency"), _part(data, "endFrequency")
        return f"{low}–{high} Hz" if low is not None and high is not None else ""
    if key == "sample_rate":
        rate, unit = _part(data, "value"), _part(data, "unit")
        return f"{rate} {unit}" if rate is not None and unit else ""
    if key == "java_ref":
        return str(_part(data, "channel") or "")
    return str(data or "")


def _calibration(chain: dict) -> dict:
    current = mic._snapshot(chain)
    if not current["file"]:
        raise ValueError("REW > Kal.-Dateien: Mikrofondatei laden. Diagnose ohne Datei nur in der Konsole.")
    return current


def _same_mic(current: dict, previous: dict) -> bool:
    # Die tatsächliche Ausrichtung ist kein aus REW auslesbarer Wert.
    return all(previous.get(key) == value for key, value in current.items())


def compare(chain: dict, *, block: int, needed: int, folder: Path, route: str = "USB",
            before: dict | None = None, reset: bool = False) -> Comparison:
    result = Comparison()
    values = result.values
    missing = chain.get("nicht_abrufbar") or []

    def read(key):
        return None if key in missing else chain.get(key)

    def stop(message):
        if not result.problem:
            result.problem = str(message)

    for key, point in start.profile_points(block).items():
        raw = read(point.pfad)
        text = _describe(key, raw)
        ok = point.auswerten(raw).status == "ok"
        values[key] = Value(text, "ok" if ok else "error" if text else "unknown")
        if not ok:
            stop(point.anweisung)
    maximum, stock = read("max_measurements"), read("stock_count")
    free = str(maximum - stock) if type(maximum) is int and type(stock) is int else ""
    try:
        start._capacity(chain, needed)
        values["capacity"] = Value(free, "ok")
    except ValueError as exc:
        values["capacity"] = Value(free, "error" if free else "unknown")
        stop(exc)

    try:
        old = start.previous_check(start.cache_path(folder, route), route, before, reset)
    except (ValueError, OSError) as exc:
        stop(exc)
        old = None
    plan = old["plan"] if old else None
    protection = read("measure_protection")
    limit = _part(protection, "dBSPLLimit")
    actual = f"{limit} dB SPL" if type(limit) is int else ""
    result.limit = limit if type(limit) is int else None
    target = f"{plan[0]} dB SPL" if plan else ""
    try:
        if plan:
            start.check_protection(chain, plan)
        elif not actual or any(_part(protection, k) is not True for k in SCHUTZ_FLAGS):
            raise ValueError("REW > Messen > Schutz: Schutzgrenze, Abbruch und Warnungen prüfen.")
        values["protection"] = Value(actual, "ok" if plan else "pending", target)
    except ValueError as exc:
        values["protection"] = Value(actual, "error" if actual else "unknown", target)
        stop(exc)

    try:
        driver = start.read_driver(chain)
        values["driver"] = Value(driver, "ok" if driver == "Java" else "unknown")
        if driver != "Java" or (before and before.get("driver") == "ASIO"):
            raise ValueError("REW > Soundkarte: Für die Fensterprüfung ist der Java-Treiber erforderlich.")
        for key, source in (("mic_device", "java_input_device"), ("out_device", "java_output_device")):
            name = _part(read(source), "device")
            if isinstance(name, str) and name.strip():
                field = "input" if key == "mic_device" else "output"
                expected = (old or {}).get("rew", {}).get(field)
                values[key] = Value(name.strip(), "ok" if name.strip() == expected else "pending", expected or "")
        current = _calibration(chain)
        saved = (old or {}).get("rew", {})
        same = _same_mic(current, saved.get("mic", {}))
        values["file"] = Value(current["file"], "ok" if same else "pending")
        snapshot = start._snapshot(chain, block, current)
        changed = [k for k in snapshot if k != "mic" and snapshot[k] != saved.get(k)]
        if not same:
            changed.append("mic")
        if before and changed:
            if not same:
                values["file"] = Value(current["file"], "error")
            values["chain"] = Value(", ".join(changed), "error")
            raise ValueError("Messkette seit Beginn geändert: " + ", ".join(changed))
        values["chain"] = Value(f'{snapshot["level"]} dBFS', "pending" if changed else "ok")
        levels = start.windows_levels(snapshot)
        result.signature = signature(snapshot, levels, limit)
        confirmed = (old or {}).get("confirmed_windows", {})
        if not isinstance(confirmed, dict):
            raise ValueError("Ungültige Windows-Vorbelegung.")
        for key in ("input", "output"):
            target = f"{confirmed[key]} %" if key in confirmed else ""
            state = "unknown"
            if key in levels:
                state = "pending" if not old else (
                    "warning" if key in changed or confirmed.get(key) != levels[key] else "ok")
            values[key] = Value(f"{levels[key]} %" if key in levels else "", state, target)
    except (ValueError, OSError) as exc:
        stop(exc)
    return result


def read(base_url: str | None, **options) -> Comparison:
    """Ein Durchgang, nur GET über den profilgebundenen Transport."""
    with Schreibsperre():
        if base_url is None:
            base_url = rew_client.find_rew_base_url(host="127.0.0.1", timeout_s=0.25)
            if not base_url:
                raise rew_client.RewApiError("Keine REW-API auf Port 4735–4745. API in REW einschalten.")
        else:
            rew_client.pruefe_einzelinstanz(base_url)
        client = rew_client.ReadOnlyRewClient(base_url=base_url, timeout_s=1.0)
        try:
            version = client.get_version()
            chain = client.get_chain_settings(active_only=True, start=True)
            if client.get_version() != version:
                raise rew_client.RewApiError("REW-Version während der Prüfung geändert.")
        finally:
            client._session.close()
    result = compare(chain, **options)
    result.values["version"] = Value(version, "pending")
    result.port = base_url.rsplit(":", 1)[-1]
    return result


def signature(snapshot: dict, levels: dict, limit: int | None) -> str:
    # Ohne nachträglich abgefragten Mikrofonwinkel und ohne dynamischen REW-Bestand.
    devices = dict(snapshot, mic={k: snapshot["mic"].get(k) for k in ("input_id", "path_id", "sha256")})
    return json.dumps([devices, levels, limit], sort_keys=True)


def verify(chain: dict | None, report: dict, block: int, needed: int,
           checklist: dict | None = None) -> None:
    """Unmittelbar nach allen Rückfragen den tatsächlichen Stand neu prüfen."""
    if not chain or start.read_driver(chain) != "Java" or report.get("status") != "bestätigt":
        raise ValueError("Keine bestätigte REW-Messkette. Startprüfung wiederholen.")
    start._capacity(chain, needed)
    start.check_protection(chain, report["plan"])
    previous = report["rew"]
    if (not _same_mic(_calibration(chain), previous["mic"])
            or start._snapshot(chain, block, previous["mic"]) != previous):
        raise ValueError("Messkette nach der Bestätigung geändert. Einstellungen wiederherstellen.")
    if checklist is not None:
        if (previous["mic"].get("orientation_deg") != 90
                or signature(previous, start.windows_levels(previous), report["plan"][0]) != checklist["signature"]):
            raise ValueError("Messkette oder Ausrichtung seit dem Test geändert. Vorbereitung wiederholen.")
