"""Selbstprüfung und lokale Geometrie (docs/SPECIFICATION.md, #284). Keine Gerätebedienung."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_text
from .session_preparation import Value

TEST_SNR_DB = 40
SHARED = {"door", "marks", "height"}
DERIVED = ("P02", "P03", "P05", "P06", "P07")


def number(raw: str) -> float:
    if not re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", raw.strip()):
        raise ValueError(raw)
    result = float(raw.replace(",", "."))
    if not math.isfinite(result):
        raise ValueError(raw)
    return result


def valid_input(key: str, raw: str, limit: float | None = None) -> float:
    v = number(raw)
    if key == "temperature" and 15 <= v <= 30:
        return v
    if key == "volume" and v.is_integer() and 1 <= v <= 100:
        return int(v)
    if key == "spl" and limit is not None and 0 < v < limit:
        return v
    raise ValueError(raw)


def measured(result: Any) -> dict[str, Value]:
    """Nur angenommene Wiederholungen, schlechtester Störabstand. Keine Ersatzwerte."""
    timing = noise = Value()
    if result and result.status in ("ok", "warning"):
        peaks = result.peak_times_s
        if len(peaks) >= 2 and all(math.isfinite(x) for x in peaks):
            spread = (max(peaks) - min(peaks)) * 1000
            timing = Value(f"{spread:.5g} ms", "ok" if result.status == "ok" else "error")
            snr = result.signal_to_noise_db
            if len(snr) == len(peaks) and all(
                type(x) in (int, float) and math.isfinite(x) for x in snr
            ):
                worst = min(snr)
                noise = Value(f"{worst:g} dB", "ok" if worst >= TEST_SNR_DB else "error")
    return {"stability": timing, "snr": noise}


def fields(block: int, equal: bool) -> dict[str, str]:
    rows = {"P01": "xyh", "P04": "xy", "HL": "xyh", "HR": "y" if equal else "xyh"}
    if block in (2, 3):
        rows["P08"] = "xy"
    if block == 3:
        rows["P09"] = "xy"
    return rows


def _vector(raw: Any, count: int) -> tuple[float, ...]:
    if not isinstance(raw, list) or len(raw) != count or not all(
        type(x) in (int, float) and math.isfinite(x) for x in raw
    ):
        raise ValueError("cm")
    return tuple(raw)


@dataclass(frozen=True)
class Room:
    bounds: dict[str, float]
    offsets: dict[str, tuple[float, ...]]
    low: float

    @classmethod
    def load(cls, path: Path) -> Room:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("Raum.json")
        dimensions = _vector(data["dimensions_cm"], 3)
        offsets = {k: _vector(data["offsets_cm"][k], 2) for k in DERIVED}
        low = _vector([data["low_height_cm"]], 1)[0]
        if min(dimensions) <= 0 or not 0 < low < dimensions[2]:
            raise ValueError("cm")
        return cls(dict(zip("xyh", dimensions)), offsets, low)

    def positions(self, raw: dict[str, str], block: int, equal: bool) -> dict:
        def take(point, axis, fallback=None):
            entry = raw.get(f"{point}.{axis}", "").strip()
            try:
                value = number(entry) if entry else fallback
                if value is not None and 0 < value < self.bounds[axis]:
                    return value
            except ValueError:
                pass
            raise ValueError(f"{point} · {axis} ∈ (0, {self.bounds[axis]:g}) cm")

        result = {}
        for point, axes in fields(block, equal).items():
            row = {a: take(point, a) for a in axes}
            if point == "P04":
                row["h"] = result["P01"]["h"]
            if point in ("P08", "P09"):
                row["h"] = self.low
            if point == "HR" and equal:
                row.update(x=result["HL"]["x"], h=result["HL"]["h"])
            result[point] = dict(row, quelle="gemessen", übernommen="xh" if axes == "y" else
                                 "h" if axes == "xy" else "")
        for point, offset in self.offsets.items():
            origin = result["P01"]
            axes = {a: take(point, a, origin[a] + d) for a, d in zip("xyh", (*offset, 0))}
            changed = "".join(a for a in axes if raw.get(f"{point}.{a}", "").strip())
            result[point] = dict(axes, quelle="überschrieben" if changed else "berechnet",
                                 überschrieben=changed)
        return result


@dataclass
class Checklist:
    folder: Path
    answers: dict[int, dict] = field(default_factory=dict)
    result: Any = None
    reference: str = ""
    room: Room | None = None
    raw: dict[str, str] = field(default_factory=dict)
    equal: bool | None = None
    load_error: str = ""

    def __post_init__(self):
        profile = self.folder / "Raum.json"
        if not profile.exists():
            return
        try:
            self.room = Room.load(profile)
            saved = self.folder / "Abstaende.json"
            if saved.exists():
                data = json.loads(saved.read_text(encoding="utf-8-sig"))
                if (not isinstance(data, dict) or type(data["equal"]) is not bool
                        or not isinstance(data["raw"], dict)
                        or not all(isinstance(x, str) for x in data["raw"].values())):
                    raise ValueError(saved.name)
                self.raw, self.equal = data["raw"], data["equal"]
        except (OSError, TypeError, ValueError, KeyError, OverflowError) as exc:
            self.load_error = str(exc) or profile.name

    def save_positions(self, block: int, raw: dict[str, str], equal: bool):
        if self.room is None or type(equal) is not bool:
            raise ValueError("Raum.json")
        data = {**self.raw, **raw}
        positions = self.room.positions(data, block, equal)
        atomic_write_text(self.folder / "Abstaende.json",
                          json.dumps(dict(raw=data, equal=equal), ensure_ascii=False, indent=2))
        self.raw, self.equal = data, equal
        self.answers.setdefault(block, {})["distances"] = positions
        for n, answers in self.answers.items():
            if n != block:
                answers.pop("distances", None)

    def bucket(self, block: int, key: str) -> dict:
        return self.answers.setdefault(0 if key in SHARED else block, {})

    def current(self, block: int) -> dict:
        return {**self.answers.get(0, {}), **self.answers.get(block, {})}

    def invalidate(self):
        self.answers.clear()
        self.result = None
        self.reference = ""

    def observe(self, signature: str):
        if self.reference and self.reference != signature:
            self.invalidate()
        self.reference = signature

    def edit(self, block: int, key: str, value: object | None):
        answers = self.bucket(block, key)
        if answers.get(key) != value and key in {
            "angle", "height", "usb", "volume", "input", "output", "effects", "clock", "options"
        }:
            self.result = None
            self.answers.setdefault(block, {}).pop("spl", None)
        if value is None:
            answers.pop(key, None)
        else:
            answers[key] = value

    def report(self, block: int, signature: str) -> dict:
        """Eine unveränderliche Momentaufnahme für den Arbeitsthread, ohne UI-Texte."""
        values = measured(self.result)
        if (not signature or signature != self.reference
                or any(value.status != "ok" for value in values.values())):
            raise ValueError("Stabilität und Störabstand für diesen Aufbau erneut prüfen.")
        return {
            "signature": signature,
            "manual": deepcopy(self.current(block)),
            "test": {
                "peak_times_s": list(self.result.peak_times_s),
                "signal_to_noise_db": list(self.result.signal_to_noise_db),
                "status": self.result.status,
            },
        }
