"""Schreiber fuer Mosconi-PICO-8|10-`.SD4`-Dateien: PEQ, Delay, Level, Phase, Hoch-/Tiefpass; nur belegte Kanaele.

Bezug: docs/SPECIFICATION.md Abschnitt 3.F (Exporte, Issue #6). Dieses Modul rechnet nichts
akustisch; es uebersetzt vorgegebene PEQ-Baender in Parameterbytes einer Vorlage.

Belegte Grundlage (lokale Entschluesselung, Tests T00-T42 mit GUI V3.51, 03.12.2026):
- Datei: Text, 65536 Zeilen, je ein Byte 0..255 dezimal (leere Zeilen kommen vor), CRLF.
- PEQ-Satz je Band = 32 Byte, Satzanfang = 9312 + 320*Slot + 32*(Band-1): 20 Byte Koeffizienten
  (Woerter, werden von der GUI beim Laden/Speichern selbst berechnet), danach 12 Parameterbytes:
  +0 Marker (134 PEQ, 133 Tiefton-Shelf, 132 Hochton-Shelf, 127 aus), +3..+4 Frequenz in Hz,
  +5..+6 Q*1024 (unsigned), +7..+8 Gain*1024 (signed), je High-Byte zuerst. +1, +2 (nicht
  entschluesselt) und +9 (von der GUI abgeleitet) bleiben wie in der Vorlage.
- Delay/Level/Phase/Weiche (T44, T44b, T45, T46, GUI V3.51, 03.12.2026), Slot wie beim EQ:
  Delay 1408 + 2*Slot (16 Bit, High zuerst, ms = Wert/192), Level 1280 + Slot ((24 - Wert)*0,5 dB),
  Phase = Bitfeld ab 1392 (Byte 1392 + Slot//8, Bit Slot%8, gesetzt = 180 Grad),
  Hoch-/Tiefpass-Block 2304 + 10*Slot: Byte 0 Typ HP (0xA0 + 4*Steilheit/6 + Charakteristik 0 Linkwitz,
  1 Bessel, 2 Butterworth, 3 Tschebyscheff; Steilheit 0 = aus, 6, 12, 18, 24 dB/Okt.), Bytes 1-2 Hz,
  Byte 5 Typ TP, Bytes 6-7 Hz. Bytes 3/4 und 8/9 bleiben. 6/18 dB und Tschebyscheff per GUI belegt (T49);
  Typ-Bytes, die nicht einzeln per GUI/Datei gesehen wurden, werden gemeldet (auch bei "aus").
- Es werden NUR die Parameterbytes beschrieben; die Koeffizienten der Vorlage bleiben unveraendert.
  Die GUI rechnet sie beim Laden+Speichern neu (belegt durch T10, T40, T41).

Fail-closed:
- Nur Kanaele, deren Slot per GUI belegt ist (Ausgang 1-10, Fotos T42/T43); Slots 4/5 gehoeren zu keinem Ausgang.
- Die Vorlage muss ein gueltiges SD4-Raster haben (Marker aller Baender der Zielslots bekannt).
- Ausgabe nie ueber die Vorlage und nie ueber eine vorhandene Datei (ausser `overwrite=True`).

HARDWARE-GATE: Ein bestandener Offline-Test ist keine Hardwarevalidierung. Ob die GUI beim
Senden die neu berechneten Koeffizienten nimmt, ist nicht belegt. Ablauf: Datei in GUI V3.51 laden,
einmal speichern, dann ans Geraet senden und danach nachmessen. `hardware_validated` bleibt False.
"""

from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeGuard

from spatial_analyzer.atomic_io import publish_new_file

SD4_LINES = 65536
RECORDS_START = 9312
SLOT_STRIDE = 320
BAND_STRIDE = 32
PARAM_OFFSET = 20
BANDS_PER_SLOT = 10

# Ausgangskanal (GUI 1..10) -> Slot (0-basiert); nur per GUI belegte Eintraege (T42-Fotos: Band 1 = 200*(Slot+1) Hz).
# Ausgang 9/10 = Slot 10/11 (T43-Foto: 700 bzw. 900 Hz); die Slots 4/5 gehoeren zu keinem Ausgang (die GUI zeigt dort 'Flat').
PROVEN_CHANNEL_SLOT = {1: 0, 2: 1, 3: 2, 4: 3, 5: 6, 6: 7, 7: 8, 8: 9, 9: 10, 10: 11}
UNPROVEN_NOTE = "Slot-Zuordnung fuer diesen Kanal nicht per GUI belegt"

DELAY_BASE, LEVEL_BASE, PHASE_BASE, FILTER_BASE, FILTER_STRIDE = 1408, 1280, 1392, 2304, 10
DELAY_STEPS_PER_MS = 192
DELAY_RANGE_MS = (0.0, 5.0)          # belegt 0..5 ms (T44/T44b); darueber nicht getestet
LEVEL_RANGE_DB = (-12.0, 0.0)        # belegt -5,0..+0,5 dB; Aufschlag (+) bewusst nicht erlaubt
FILTER_FC_RANGE_HZ = (20.0, 20000.0)
FILTER_CHAR = {"linkwitz": 0, "bessel": 1, "butterworth": 2, "chebyshev": 3}
FILTER_SLOPES = (0, 6, 12, 18, 24)   # 0 = aus; 6/18 dB und Tschebyscheff per GUI belegt (T49)
# Typ-Bytes, die per GUI/Datei einzeln belegt sind (T05, T05b, T05c, T46, pc.SD4); der Rest folgt der Formel.
PROVEN_FILTER_TYPES = frozenset({162, 165, 166, 167, 168, 170, 174, 175, 176, 177, 179})
CHANNEL_PARAM_KEYS = {"delay_ms", "level_db", "phase_deg", "highpass", "lowpass"}

MARKER_OFF = 127
MARKER_BY_TYPE = {"peq": 134, "lowshelf": 133, "highshelf": 132}
KNOWN_MARKERS = frozenset({127, 128, 132, 133, 134, 136})

# Wertebereiche, die in den vorhandenen Dateien belegt sind (bewusst eng).
FC_RANGE_HZ = (20.0, 20000.0)
Q_RANGE = (0.5, 10.0)
GAIN_RANGE_DB = (-12.0, 12.0)


class Sd4Error(ValueError):
    """Ungueltige Eingabe, Vorlage oder Zielpfad (fail-closed)."""


@dataclass(frozen=True)
class Sd4Report:
    hardware_validated: bool = False
    channels: dict[int, int] = field(default_factory=dict)  # Kanal -> Zahl geschriebener Baender
    bands_written: int = 0
    adjustments: tuple[str, ...] = ()  # Rundungen und Hinweise, die der Aufrufer sehen muss
    note: str = ("Nur Parameterbytes geschrieben. Datei in GUI V3.51 laden, einmal speichern, an das Geraet "
                 "senden, nachmessen. Keine Hardwarevalidierung.")


def _num(v: Any) -> TypeGuard[float]:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_sd4_text(text: str) -> list[str]:
    """Zerlegt SD4-Text in 65536 Zeilen (leer oder Dezimalzahl 0..255); sonst Sd4Error."""
    lines = text.split("\r\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if len(lines) != SD4_LINES:
        raise Sd4Error(f"Keine gueltige SD4-Datei: {len(lines)} statt {SD4_LINES} Zeilen (CRLF erwartet).")
    for i, s in enumerate(lines):
        if s == "":
            continue
        if not s.isascii() or not s.isdigit() or not 0 <= int(s) <= 255:
            raise Sd4Error(f"Keine gueltige SD4-Datei: Zeile {i + 1} ist kein Byte 0..255.")
    return lines


def read_sd4(path: str | Path) -> list[str]:
    try:
        text = Path(path).read_bytes().decode("ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise Sd4Error(f"SD4-Datei nicht lesbar: {exc}") from exc
    return parse_sd4_text(text)


def _val(lines: list[str], addr: int) -> int:
    return int(lines[addr]) if lines[addr] != "" else 0


def _record_start(slot: int, band: int) -> int:
    return RECORDS_START + SLOT_STRIDE * slot + BAND_STRIDE * band


def _check_template(lines: list[str], slots: set[int]) -> None:
    for slot in sorted(slots):
        for band in range(BANDS_PER_SLOT):
            a = _record_start(slot, band) + PARAM_OFFSET
            if lines[a] == "" or int(lines[a]) not in KNOWN_MARKERS:
                raise Sd4Error(
                    f"Vorlage passt nicht zum Raster: Slot {slot} Band {band + 1} hat unbekannten Marker "
                    f"({lines[a]!r}); Vorlage muss eine mit GUI V3.51 gespeicherte Mosconi-Datei sein."
                )


def _half_up(x: float) -> int:
    return math.floor(x + 0.5)  # kaufmaennisch, nicht Python-Banker-Rundung (31,5 -> 32, 32,5 -> 33)


def _encode_band(band: Any, where: str, notes: list[str] | None = None) -> tuple[int, int, int, int]:
    """(Marker, Frequenz Hz, Q*1024, Gain*1024 als 16-Bit-Zweierkomplement).

    Die Datei speichert die Frequenz in ganzen Hz (belegt); Abweichungen > 0,05 Hz bzw. > 0,001 bei Q und
    Gain werden in `notes` gemeldet. Shelf: Marker und Gain sind belegt (T41), die Bedeutung von Q
    (Flanke) nicht - das wird ebenfalls gemeldet.
    """
    if not isinstance(band, dict) or not {"fc_hz", "gain_db", "q"} <= set(band) or set(band) - {"fc_hz", "gain_db", "q", "type"}:
        raise Sd4Error(f"{where}: Band braucht fc_hz, gain_db, q (optional type).")
    typ = band.get("type", "peq")
    if typ not in MARKER_BY_TYPE:
        raise Sd4Error(f"{where}: type muss einer von {tuple(MARKER_BY_TYPE)} sein.")
    for key, (lo, hi) in (("fc_hz", FC_RANGE_HZ), ("q", Q_RANGE), ("gain_db", GAIN_RANGE_DB)):
        v = band[key]
        if not _num(v) or not lo <= v <= hi:
            raise Sd4Error(f"{where}: {key} muss eine Zahl in [{lo:g}, {hi:g}] sein (erhalten: {v!r}).")
    f, q, g = _half_up(band["fc_hz"]), _half_up(band["q"] * 1024), _half_up(band["gain_db"] * 1024)
    if notes is not None:
        if abs(f - band["fc_hz"]) > 0.05:
            notes.append(f"{where}: fc {band['fc_hz']:g} Hz wird als {f} Hz gespeichert (Datei kennt nur ganze Hz).")
        if abs(q / 1024 - band["q"]) > 0.001 or abs(g / 1024 - band["gain_db"]) > 0.001:
            notes.append(f"{where}: Q/Gain auf 1/1024 gerundet ({q / 1024:.4f} / {g / 1024:.4f} dB).")
        if typ != "peq":
            notes.append(f"{where}: Shelf - Marker und Gain belegt, Bedeutung von Q (Flanke) nicht verifiziert.")
    return MARKER_BY_TYPE[typ], f, q, g & 0xFFFF


def patch_peq(lines: list[str], peq_by_channel: dict[int, list[dict[str, Any]]]) -> tuple[list[str], Sd4Report]:
    """Schreibt PEQ-Baender in eine Kopie der Vorlagenzeilen.

    Je angegebenem Kanal werden die Baender 1..n belegt; die uebrigen Baender des Kanals werden
    ausgeschaltet (Marker 127, Gain 0). Andere Kanaele und alle Koeffizienten bleiben unveraendert.
    """
    if not isinstance(peq_by_channel, dict) or not peq_by_channel:
        raise Sd4Error("peq_by_channel muss ein nicht leeres Objekt Kanal -> Bandliste sein.")
    if len(lines) != SD4_LINES:
        raise Sd4Error("Vorlage hat nicht 65536 Zeilen.")
    slots: dict[int, int] = {}
    for ch, bands in peq_by_channel.items():
        if isinstance(ch, bool) or not isinstance(ch, int) or not 1 <= ch <= 10:
            raise Sd4Error(f"Kanal {ch!r} ungueltig (1..10).")
        if ch not in PROVEN_CHANNEL_SLOT:
            raise Sd4Error(f"Kanal {ch}: {UNPROVEN_NOTE}.")
        if not isinstance(bands, list) or len(bands) > BANDS_PER_SLOT:
            raise Sd4Error(f"Kanal {ch}: Bandliste fehlt oder hat mehr als {BANDS_PER_SLOT} Baender.")
        slots[ch] = PROVEN_CHANNEL_SLOT[ch]
    notes: list[str] = []
    encoded = {ch: [_encode_band(b, f"Kanal {ch} Band {i + 1}", notes) for i, b in enumerate(bands)]
               for ch, bands in peq_by_channel.items()}
    for ch, enc in encoded.items():
        first: dict[tuple[int, int, int, int], int] = {}
        for i, e in enumerate(enc, start=1):
            if e in first:
                notes.append(f"Kanal {ch} Band {i}: nach Quantisierung identisch mit Band {first[e]} "
                             "(Wirkung addiert sich) - pruefen.")
            else:
                first[e] = i
    _check_template(lines, set(slots.values()))
    out = list(lines)
    written = 0
    for ch, slot in slots.items():
        for band in range(BANDS_PER_SLOT):
            p = _record_start(slot, band) + PARAM_OFFSET
            if band < len(encoded[ch]):
                marker, f, q, g = encoded[ch][band]
                out[p] = str(marker)
                out[p + 3], out[p + 4] = str(f >> 8), str(f & 255)
                out[p + 5], out[p + 6] = str(q >> 8), str(q & 255)
                out[p + 7], out[p + 8] = str(g >> 8), str(g & 255)
                written += 1
            else:
                out[p] = str(MARKER_OFF)
                out[p + 7] = out[p + 8] = "0"
    return out, Sd4Report(channels={ch: len(b) for ch, b in peq_by_channel.items()}, bands_written=written,
                          adjustments=tuple(notes))


def _encode_filter(spec: Any, where: str, notes: list[str]) -> tuple[int, int | None]:
    """(Typ-Byte, Frequenz Hz oder None bei 'aus')."""
    if not isinstance(spec, dict) or set(spec) - {"type", "slope_db", "fc_hz"} or "slope_db" not in spec:
        raise Sd4Error(f"{where}: braucht slope_db (0, 6, 12, 18 oder 24), type und fc_hz (bei slope_db > 0).")
    slope = spec["slope_db"]
    typ = spec.get("type", "butterworth")
    if isinstance(slope, bool) or slope not in FILTER_SLOPES:
        raise Sd4Error(f"{where}: slope_db muss 0, 6, 12, 18 oder 24 sein.")
    if typ not in FILTER_CHAR:
        raise Sd4Error(f"{where}: type muss einer von {tuple(FILTER_CHAR)} sein (linkwitz, bessel, butterworth, chebyshev).")
    byte = 0xA0 + 4 * (slope // 6) + FILTER_CHAR[typ]
    if byte not in PROVEN_FILTER_TYPES:
        notes.append(f"{where}: Typ-Byte {byte} folgt der Formel, ist aber nicht einzeln per GUI belegt.")
    if slope == 0:
        return byte, None
    fc = spec.get("fc_hz")
    lo, hi = FILTER_FC_RANGE_HZ
    if not _num(fc) or not lo <= fc <= hi:
        raise Sd4Error(f"{where}: fc_hz muss eine Zahl in [{lo:g}, {hi:g}] sein (erhalten: {fc!r}).")
    f = _half_up(fc)
    if abs(f - fc) > 0.05:
        notes.append(f"{where}: fc {fc:g} Hz wird als {f} Hz gespeichert.")
    return byte, f


def patch_channel_params(lines: list[str], params_by_channel: dict[int, dict[str, Any]]) -> tuple[list[str], tuple[str, ...]]:
    """Schreibt Delay, Level, Phase und Hoch-/Tiefpass je Ausgang in eine Kopie der Vorlage.

    Je Kanal sind alle Felder optional; nicht genannte Felder bleiben wie in der Vorlage.
    """
    if not isinstance(params_by_channel, dict) or not params_by_channel:
        raise Sd4Error("channels muss ein nicht leeres Objekt Kanal -> Parameter sein.")
    if len(lines) != SD4_LINES:
        raise Sd4Error("Vorlage hat nicht 65536 Zeilen.")
    out, notes = list(lines), []
    for ch, spec in params_by_channel.items():
        if isinstance(ch, bool) or not isinstance(ch, int) or ch not in PROVEN_CHANNEL_SLOT:
            raise Sd4Error(f"Kanal {ch!r}: {UNPROVEN_NOTE}.")
        if not isinstance(spec, dict) or not spec or set(spec) - CHANNEL_PARAM_KEYS:
            raise Sd4Error(f"Kanal {ch}: erlaubte Felder {sorted(CHANNEL_PARAM_KEYS)}, mindestens eines.")
        slot, where = PROVEN_CHANNEL_SLOT[ch], f"Kanal {ch}"
        if "delay_ms" in spec:
            d = spec["delay_ms"]
            if not _num(d) or not DELAY_RANGE_MS[0] <= d <= DELAY_RANGE_MS[1]:
                raise Sd4Error(f"{where}: delay_ms muss eine Zahl in {DELAY_RANGE_MS} sein (erhalten: {d!r}).")
            v = _half_up(d * DELAY_STEPS_PER_MS)
            if abs(v / DELAY_STEPS_PER_MS - d) > 0.001:
                notes.append(f"{where}: Delay {d:g} ms wird als {v / DELAY_STEPS_PER_MS:.4f} ms gespeichert (Schritt 1/192 ms).")
            a = DELAY_BASE + 2 * slot
            out[a], out[a + 1] = str(v >> 8), str(v & 255)
        if "level_db" in spec:
            lv = spec["level_db"]
            if not _num(lv) or not LEVEL_RANGE_DB[0] <= lv <= LEVEL_RANGE_DB[1]:
                raise Sd4Error(f"{where}: level_db muss eine Zahl in {LEVEL_RANGE_DB} sein (erhalten: {lv!r}).")
            v = _half_up(24 - lv * 2)
            if abs((24 - v) * 0.5 - lv) > 0.001:
                notes.append(f"{where}: Level {lv:g} dB wird als {(24 - v) * 0.5:g} dB gespeichert (Schritt 0,5 dB).")
            out[LEVEL_BASE + slot] = str(v)
        if "phase_deg" in spec:
            ph = spec["phase_deg"]
            if isinstance(ph, bool) or ph not in (0, 180):
                raise Sd4Error(f"{where}: phase_deg muss 0 oder 180 sein (erhalten: {ph!r}).")
            a, bit = PHASE_BASE + slot // 8, 1 << (slot % 8)
            cur = _val(out, a)
            out[a] = str((cur | bit) if ph == 180 else (cur & ~bit))
        for key, off in (("highpass", 0), ("lowpass", 5)):
            if key in spec:
                byte, f = _encode_filter(spec[key], f"{where} {key}", notes)
                a = FILTER_BASE + FILTER_STRIDE * slot + off
                out[a] = str(byte)
                if f is not None:
                    out[a + 1], out[a + 2] = str(f >> 8), str(f & 255)
    return out, tuple(notes)


def write_sd4(path: str | Path, lines: list[str], *, template: str | Path | None = None, overwrite: bool = False) -> Path:
    """Schreibt die Zeilen als SD4 (ASCII, CRLF). Nie ueber die Vorlage, nie still ueber eine vorhandene Datei."""
    parse_sd4_text("\r\n".join(lines) + "\r\n")  # Formatpruefung vor dem Schreiben
    p = Path(path)
    if template is not None and p.resolve() == Path(template).resolve():
        raise Sd4Error("Ausgabe darf nicht die Vorlage sein (Original nie ueberschreiben).")
    if p.exists() and not overwrite:
        raise Sd4Error(f"{p} existiert bereits (overwrite=False).")
    # Erst in eine Temp-Datei im Zielordner, dann atomar an den Zielort: ein Schreibfehler (z. B. Platte voll)
    # hinterlaesst nie eine halbe Datei und zerstoert bei overwrite nicht die vorhandene gute Datei.
    fd, tmp = tempfile.mkstemp(prefix=".sd4_", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(("\r\n".join(lines) + "\r\n").encode("ascii"))
        if overwrite:
            os.replace(tmp, p)
        else:
            try:
                publish_new_file(tmp, p)  # scheitert, wenn das Ziel inzwischen existiert
            except FileExistsError as exc:
                raise Sd4Error(f"{p} existiert bereits (overwrite=False).") from exc
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return p


def export_sd4(template: str | Path, output: str | Path, *, peq: dict[int, list[dict[str, Any]]] | None = None,
               channels: dict[int, dict[str, Any]] | None = None, overwrite: bool = False) -> Sd4Report:
    """PEQ und/oder Kanalparameter (Delay, Level, Phase, Weiche) in eine Kopie der Vorlage schreiben."""
    if not peq and not channels:
        raise Sd4Error("Nichts zu schreiben: peq und/oder channels angeben.")
    lines = read_sd4(template)
    adjustments: tuple[str, ...] = ()
    report = Sd4Report()
    if peq:
        lines, report = patch_peq(lines, peq)
        adjustments = report.adjustments
    if channels:
        lines, notes = patch_channel_params(lines, channels)
        adjustments = adjustments + notes
    write_sd4(output, lines, template=template, overwrite=overwrite)
    return Sd4Report(channels=report.channels, bands_written=report.bands_written, adjustments=adjustments)


def export_peq_sd4(template: str | Path, output: str | Path, peq_by_channel: dict[int, list[dict[str, Any]]],
                   *, overwrite: bool = False) -> Sd4Report:
    """Vorlage lesen, PEQ patchen, neue Datei schreiben. Gibt den Bericht zurueck (hardware_validated=False)."""
    lines = read_sd4(template)
    out, report = patch_peq(lines, peq_by_channel)
    write_sd4(output, out, template=template, overwrite=overwrite)
    return report
