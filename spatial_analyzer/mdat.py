"""Eigener Python-Parser fuer das REW-.mdat-Datenmodell (nach secs-mdat-Spezifikation).

Wichtiger Hinweis zur Ehrlichkeit (siehe docs/SPECIFICATION.md Abschnitt 2,
"Physikalische Ehrlichkeit", und Zwischenstand-Doku Abschnitt 10.6/11):

Dieses Modul implementiert die *Datenmodell*-Struktur von .mdat-Dateien
(Feldnamen, Pflichtfelder, FieldMeaning-Kennzeichnung, AllocationBudget,
Sweep-vs-RTA-Erkennung) wie sie in `claude/secs_mdat_pruefbericht.md` anhand
der SECS-2R-Referenzimplementierung dokumentiert wurde - OHNE deren Code zu
uebernehmen (reiner Nachbau nach Spezifikation, lizenzrechtlich unproblematisch).

Stand 2026-11-29 (Issue #7): `parse_bytes()`/`parse_bytes_all()` dekodieren
echte REW-`.mdat`-Dateien (Java-Objektserialisierung, eigener Leser in
`javaser.py`) und bilden `roomeqwizard.MeasData` auf `parse_dict()` ab.
Validiert gegen 38 echte Dateien und die REW-API (Details im Docstring von
`parse_bytes_all`). Der folgende Absatz beschreibt den frueheren Stand.

Frueherer Stand: Das Modul dekodierte keinen echten REW-`.mdat`-Binaer-
Byte-Stream (Java-Objektserialisierung). Der exakte Byte-Level-Aufbau der
REW-Java-Serialisierung ist in dieser Recherchephase nicht mit Messdaten
verifiziert worden (siehe offener Punkt G.4 der Spezifikation: "Validierung
des .mdat-Parsers mit einer echten, unveraenderten REW-.mdat-Datei ... ab
Maerz 2027"). `parse_bytes()` ist deshalb bewusst nur ein Platzhalter, der
klar dokumentiert, was fehlt, statt einen unverifizierten Byte-Level-Aufbau
zu erfinden. `parse_dict()` ist der aktuell nutzbare, testbare Pfad: er
arbeitet auf einer bereits dekodierten dict-Repraesentation (z. B. aus einem
JSON-/Text-Export oder aus der REW-API) und implementiert die eigentliche
fachliche Logik (Pflichtfelder, Versions-Fallback, AllocationBudget,
Sweep-Erkennung).

Architektur-Hinweis (Stand 2026-11-22, im Rahmen der Haertungsarbeit vor
Fruehjahr 2027 geprueft): `MdatRecord`/`MdatParser` sind aktuell NICHT mit
`pipeline.py` verdrahtet - die CLI/Pipeline liest eine eigene, einfachere
JSON-Zwischenform direkt ein (siehe Modul-Docstring von `pipeline.py`), nicht
den Weg ueber dieses Modul. `start_time_s` (REWs Zeitbezug, siehe
`MdatImpulseResponse`) bleibt deshalb nach dem Parsen hier zwar erhalten,
fliesst aber noch in keine nachgelagerte Berechnung ein. Das ist kein neuer
Mangel dieser Haertungsarbeit, sondern ein bestehender, hier nur explizit
benannter Architekturzustand.

Haertungsstand `parse_dict()` (Prioritaet 4, GitHub-Issue #7, Stand
2026-11-22): zusaetzlich zu den bereits bestehenden Pflichtfeld-, Versions-
und AllocationBudget-Pruefungen wurde abgesichert, dass fehlerhafte oder
unvollstaendige Eingabestrukturen (falscher Typ statt dict, nicht-numerische
Werte, laengen-inkonsistente Nebenarrays wie `phase_deg`, leere Mess-Arrays)
durchgaengig als `MdatValidationError` erkannt werden, statt als roher,
nicht abgefangener `TypeError`/`ValueError`/`AttributeError` durchzuschlagen.
Das Speicherbudget (`AllocationBudget`) deckt jetzt auch die optionalen
frequency_response-Nebenarrays einzeln ab. Siehe `tests/test_mdat.py`,
Klassen `TestMdatParserMalformedStructures`, `TestMdatParserVersionEdgeCases`
und `TestMdatParserAllocationBudgetEdgeCases`, fuer die konkreten,
deterministischen Regressionsfaelle.

Fruehere Leitplanke (Issue #7, am 2026-11-29 mit echten Dateien aufgehoben):
`parse_bytes()` blieb damals bewusst NICHT implementiert. Diese Haertungsrunde haertet nur den
bereits nutzbaren `parse_dict()`-Pfad gegen fehlerhafte dict-Strukturen -
sie liefert KEINE Byte-Level-Verifikation gegen eine echte REW-.mdat-Datei
und ist kein Ersatz fuer die in Issue #7 beschriebene Validierung, die
fruehestens ab Maerz 2027 moeglich ist, wenn eine echte, unveraenderte
.mdat-Datei vorliegt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import uuid

import numpy as np

from spatial_analyzer.javaser import JavaObject, JavaStreamError, iter_objects, read_stream, unwrap
from spatial_analyzer.models import FieldMeaning

# Pflichtfelder auf oberster Ebene, ohne die eine .mdat-Repraesentation nicht
# als valide gelten kann.
REQUIRED_TOP_LEVEL_FIELDS = ("frequency_spacing",)

DEFAULT_MAX_ALLOCATION_BYTES = 256 * 1024 * 1024  # 256 MiB Schutz-Budget


class MdatValidationError(ValueError):
    """Pflichtfeld fehlt oder Struktur ist ungueltig."""


class AllocationBudgetExceeded(MemoryError):
    """Eine korrupte/boesartige .mdat-Struktur hat ein unplausibel grosses
    Array angefordert; Parsing wird abgebrochen statt den Speicher zu fuellen.
    """


@dataclass
class AllocationBudget:
    """Verfolgt kumulative Array-Allokationen waehrend des Parsens.

    Schuetzt gegen korrupte oder praeparierte Dateien, die z. B. eine
    Array-Laenge von mehreren Milliarden angeben.
    """

    max_bytes: int = DEFAULT_MAX_ALLOCATION_BYTES
    _used_bytes: int = field(default=0, repr=False)

    def charge(self, n_elements: int, dtype_size_bytes: int = 8) -> None:
        if n_elements < 0:
            raise MdatValidationError(f"Negative Array-Laenge: {n_elements}")
        requested = n_elements * dtype_size_bytes
        if self._used_bytes + requested > self.max_bytes:
            raise AllocationBudgetExceeded(
                f"Allokation von {requested} Bytes wuerde Budget "
                f"({self.max_bytes} Bytes) ueberschreiten "
                f"(bereits verbraucht: {self._used_bytes})"
            )
        self._used_bytes += requested

    @property
    def used_bytes(self) -> int:
        return self._used_bytes


@dataclass
class MdatFrequencySpacing:
    valid_start_hz: float
    valid_end_hz: float
    ppo: float | None
    meaning: FieldMeaning = FieldMeaning.CONFIRMED


@dataclass
class MdatFrequencyResponse:
    frequency_hz: np.ndarray
    spl_db: np.ndarray
    phase_deg: np.ndarray | None = None
    unwrapped_phase_deg: np.ndarray | None = None
    group_delay_s: np.ndarray | None = None
    meaning: FieldMeaning = FieldMeaning.CONFIRMED

    def __post_init__(self) -> None:
        self.frequency_hz = np.asarray(self.frequency_hz, dtype=np.float64)
        self.spl_db = np.asarray(self.spl_db, dtype=np.float64)
        if self.frequency_hz.shape != self.spl_db.shape:
            raise MdatValidationError("frequency_hz und spl_db muessen gleich lang sein")


@dataclass
class MdatImpulseResponse:
    """Siehe `claude/secs_mdat_pruefbericht.md` Abschnitt 2 ("src/models.rs")
    fuer die Referenz-Feldliste, an der sich dieser Nachbau orientiert:
    `samples, sample_interval_s, start_time_s, measurement_delay_s,
    spl_offset_db, peak_index`.

    `start_time_s` ist REWs absoluter/relativer Zeitbezug einer Messung
    (z. B. Sekunden seit Messstart oder Unix-Zeitstempel, je nach REW-
    Version/Export - hier bewusst nicht weiter interpretiert, nur verlust-
    frei durchgereicht). Er ist von `measurement_delay_s` (relative
    Verzoegerung innerhalb der Impulsantwort selbst, z. B. aus Mikrofon-
    abstand) zu unterscheiden - beide Felder haben unterschiedliche
    Bedeutung und duerfen nicht verwechselt werden.

    Default `None` (nicht `0.0`): fehlt das Feld in der Eingabe, ist das
    nicht dasselbe wie ein Zeitstempel von exakt Null - `None` macht das
    "fehlt" explizit abfragbar, statt einen Messwert vorzutaeuschen.
    """

    samples: np.ndarray
    sample_interval_s: float
    start_time_s: float | None = None
    measurement_delay_s: float = 0.0
    spl_offset_db: float = 0.0
    peak_index: int | None = None
    meaning: FieldMeaning = FieldMeaning.CONFIRMED


@dataclass
class MdatRoomDimensions:
    length_m: float | None
    width_m: float | None
    height_m: float | None
    meaning: FieldMeaning = FieldMeaning.UNKNOWN


@dataclass
class MdatRecord:
    frequency_spacing: MdatFrequencySpacing
    frequency_response: MdatFrequencyResponse | None
    impulse_response: MdatImpulseResponse | None
    room_dimensions: MdatRoomDimensions | None
    notes: str
    rew_version: str
    rew_version_meaning: FieldMeaning
    unknown_fields: dict[str, Any] = field(default_factory=dict)

    @property
    def is_sweep(self) -> bool:
        """Unterscheidung echter Sinus-Sweep (mit nutzbarer Impulsantwort)
        vs. reiner RTA-/Betragsmessung.

        Heuristik (dokumentiert als Modellannahme, kein verifizierter
        REW-interner Schwellenwert): eine Sweep-Messung hat eine
        Impulsantwort mit mehr als einem Sample und einem klar erkennbaren
        Peak, dessen Betrag deutlich (hier: Faktor >= 3) ueber dem
        Median-Betrag der restlichen Samples liegt. Reine RTA-Messungen
        liefern in der Praxis keine brauchbare Impulsantwort.
        """
        ir = self.impulse_response
        if ir is None or ir.samples.size <= 1:
            return False
        abs_samples = np.abs(ir.samples)
        peak_idx = ir.peak_index if ir.peak_index is not None else int(np.argmax(abs_samples))
        peak_value = abs_samples[peak_idx]
        rest = np.delete(abs_samples, peak_idx)
        if rest.size == 0:
            return True
        median_rest = float(np.median(rest))
        if median_rest <= 0:
            # Haertung (Prioritaet 4, Issue #7): ohne bool() liefert dieser
            # Zweig einen numpy-Skalar (np.bool_) statt eines echten
            # Python-bool - funktional identisch, aber `is False`-Vergleiche
            # (z. B. in Tests) schlagen damit fehl. Konsistent mit dem
            # anderen Return-Pfad unten gemacht.
            return bool(peak_value > 0)
        return bool(peak_value >= 3.0 * median_rest)


@dataclass
class MdatFileResult:
    header: str
    records: list[MdatRecord]
    skipped: list[tuple[str, str]]  # (Messungstitel, Grund)


MDAT_HEADER_PREFIX = "REW Measurement Data File"


def _bool_or_none(value: Any) -> bool | None:
    value = unwrap(value)
    return value if isinstance(value, bool) else None


def _str_or_none(value: Any) -> str | None:
    """Nur echte Strings uebernehmen: verschachtelte Objekt-Arrays mit
    gegenseitigen Referenzen wuerden bei str() exponentiell wachsen."""
    return value if isinstance(value, str) else None


def _java_uuid(value: Any) -> str | None:
    """`java.util.UUID` (mostSigBits/leastSigBits) oder `roomeqwizard.UUID`
    (Feld `value` = long[2]: msb, lsb). REW 5.40 schreibt nur noch `uuid2`
    als `roomeqwizard.UUID`; REW 5.20 schreibt teils beide Felder mit
    identischem Wert (belegt an 35 echten Messungen, 29.11.2026)."""
    if not isinstance(value, JavaObject):
        return None
    msb, lsb = value.fields.get("mostSigBits"), value.fields.get("leastSigBits")
    if msb is None and lsb is None:
        arr = value.fields.get("value")
        if isinstance(arr, np.ndarray) and arr.shape == (2,) and arr.dtype.kind == "i" and arr.dtype.itemsize == 8:
            msb, lsb = int(arr[0]), int(arr[1])
    if not isinstance(msb, int) or not isinstance(lsb, int):
        return None
    return str(uuid.UUID(int=((msb & (2**64 - 1)) << 64) | (lsb & (2**64 - 1))))


def _measurement_uuid(f: dict[str, Any]) -> str | None:
    """UUID aus `uuid` bzw. `uuid2`; widersprechen sich beide, keine UUID
    (lieber keine Zuordnung als eine falsche)."""
    first, second = _java_uuid(f.get("uuid")), _java_uuid(f.get("uuid2"))
    if first and second and first != second:
        return None
    return first or second


def _meas_data_to_dict(meas: JavaObject, header: str) -> dict[str, Any]:
    """Bildet ein `roomeqwizard.MeasData`-Objekt auf die dict-Form von
    `MdatParser.parse_dict()` ab. Nur gegen die REW-API belegte Felder werden
    als Messdaten uebernommen; Zusatzinfos landen in `rew_measurement`."""
    f = meas.fields
    start = unwrap(f.get("startFreq"))
    end = unwrap(f.get("endFreq"))
    is_log = _bool_or_none(f.get("isLogSpaced"))
    data: dict[str, Any] = {
        "frequency_spacing": {
            "valid_start_hz": start,
            "valid_end_hz": end,
            "ppo": unwrap(f.get("ppo")) if is_log else None,
        },
        "notes": _str_or_none(f.get("measNotes")) or "",
    }
    major, minor = unwrap(f.get("rewVersion")), unwrap(f.get("rewSubVersion"))
    if isinstance(major, int) and isinstance(minor, int):
        data["rew_version"] = f"{major}.{minor}"

    spl = f.get("splValues")
    step = unwrap(f.get("freqStep"))
    if (
        is_log is False
        and isinstance(spl, np.ndarray)
        and isinstance(step, float)
        and np.isfinite(step)
        and step > 0
        and isinstance(start, float)
    ):
        data["frequency_response"] = {
            "frequency_hz": start + step * np.arange(spl.size),
            "spl_db": spl,
        }

    ir_data = f.get("irData")
    timing_ref = fdw = None
    if isinstance(ir_data, JavaObject):
        timing_ref = _bool_or_none(ir_data.fields.get("usedTimingRef"))
        fdw = _bool_or_none(ir_data.fields.get("fdwEnabled"))
        sampled = ir_data.fields.get("ir")
        if isinstance(sampled, JavaObject) and isinstance(sampled.fields.get("data"), np.ndarray):
            data["impulse_response"] = {
                "samples": sampled.fields["data"],
                "sample_interval_s": sampled.fields.get("T"),
                "start_time_s": sampled.fields.get("startTime"),
                "measurement_delay_s": ir_data.fields.get("measurementDelay", 0.0),
                "spl_offset_db": ir_data.fields.get("splOffset", 0.0),
                "peak_index": sampled.fields.get("absMaxIndex"),
            }
    data["rew_measurement"] = {
        "file_header": header,
        "title": _str_or_none(f.get("shortDesc")),
        "uuid": _measurement_uuid(f),
        "is_from_rta": _bool_or_none(f.get("isFromRTA")),
        "used_timing_reference": timing_ref,
        "fdw_enabled": fdw,
    }
    return data


class MdatParser:
    """Parser fuer die .mdat-Datenmodell-Struktur (Pflichtfeldprueung,
    Versions-Fallback, AllocationBudget-Schutz).

    `parse_dict()` arbeitet auf einer dekodierten dict-Repraesentation;
    `parse_bytes()`/`parse_bytes_all()` lesen echte REW-`.mdat`-Dateien.
    """

    def __init__(self, max_allocation_bytes: int = DEFAULT_MAX_ALLOCATION_BYTES) -> None:
        self._max_allocation_bytes = max_allocation_bytes

    def parse_dict(
        self, data: dict[str, Any], *, header_rew_version_fallback: str = "unknown"
    ) -> MdatRecord:
        self._check_required_fields(data)
        budget = AllocationBudget(max_bytes=self._max_allocation_bytes)

        freq_spacing = self._parse_frequency_spacing(data["frequency_spacing"])
        freq_response = self._parse_frequency_response(data.get("frequency_response"), budget)
        impulse_response = self._parse_impulse_response(data.get("impulse_response"), budget)
        room_dimensions = self._parse_room_dimensions(data.get("room_dimensions"))

        rew_version = data.get("rew_version")
        if rew_version:
            rew_version_meaning = FieldMeaning.CONFIRMED
        else:
            rew_version = header_rew_version_fallback
            rew_version_meaning = FieldMeaning.INFERRED

        known_keys = {
            "frequency_spacing",
            "frequency_response",
            "impulse_response",
            "room_dimensions",
            "notes",
            "rew_version",
        }
        unknown_fields = {k: v for k, v in data.items() if k not in known_keys}

        if freq_response is None and impulse_response is None:
            raise MdatValidationError(
                "Weder frequency_response noch impulse_response vorhanden - "
                "eine .mdat-Repraesentation ohne jegliche Messdaten ist ungueltig."
            )

        return MdatRecord(
            frequency_spacing=freq_spacing,
            frequency_response=freq_response,
            impulse_response=impulse_response,
            room_dimensions=room_dimensions,
            notes=str(data.get("notes", "")),
            rew_version=str(rew_version),
            rew_version_meaning=rew_version_meaning,
            unknown_fields=unknown_fields,
        )

    def parse_bytes(self, raw: bytes) -> MdatRecord:
        """Dekodiert eine echte REW-`.mdat`-Datei mit genau einer verwertbaren
        Messung. Bei mehreren Messungen `parse_bytes_all()` verwenden."""
        result = self.parse_bytes_all(raw)
        if len(result.records) != 1:
            raise MdatValidationError(
                f"Datei enthaelt {len(result.records)} verwertbare Messungen "
                f"({len(result.skipped)} uebersprungen) - parse_bytes_all() verwenden"
            )
        return result.records[0]

    def parse_bytes_all(self, raw: bytes, *, sicherung: bool = False) -> MdatFileResult:
        """Dekodiert eine echte REW-`.mdat`-Datei (Java-Serialisierung,
        Kopfzeile "REW Measurement Data File V2").

        Belegt am 29.11.2026 gegen 38 echte Dateien (REW 5.20/5.30/5.40) und
        gegen die REW-API derselben Messungen: UUID, IR-Samples (bis auf die
        Peak-Normierung der API, rel. Fehler < 1e-7) und IR-Startzeit exakt;
        linear gespeicherter Frequenzgang exakt. Log gespeicherte
        Frequenzgaenge sind geglaettete Anzeigekurven (bis 42 dB Abweichung
        zur ungeglaetteten API) und werden deshalb NICHT uebernommen.
        Messungen ohne IR und ohne linearen Frequenzgang (z. B. RTA) landen
        mit Grund in `skipped`.
        """
        try:
            items = read_stream(raw)
        except JavaStreamError as exc:
            raise MdatValidationError(f"Kein gueltiger .mdat-Datenstrom: {exc}") from exc
        header = items[0] if items else None
        if not isinstance(header, str) or not header.startswith(MDAT_HEADER_PREFIX):
            shown = header[:80] if isinstance(header, str) else type(header).__name__
            raise MdatValidationError(f"Unbekannte .mdat-Kopfzeile: {shown!r}")
        records: list[MdatRecord] = []
        skipped: list[tuple[str, str]] = []
        # Gemeinsames Budget fuer die ganze Datei: per TC_REFERENCE koennen
        # viele Messungen auf dasselbe Array zeigen; jede Kopie (float64)
        # zaehlt, und mehrfach referenzierte Mess-Arrays werden abgelehnt.
        file_budget = AllocationBudget(max_bytes=self._max_allocation_bytes)
        seen_arrays: set[int] = set()
        for meas in iter_objects(items, "roomeqwizard.MeasData"):
            title = _str_or_none(meas.fields.get("shortDesc")) or "?"
            try:
                data = _meas_data_to_dict(meas, header)
                # Log-Anzeigedaten nur zur Sicherung vergleichen, nie in die Analyse uebernehmen.
                if sicherung and meas.fields.get("irData") is None and meas.fields.get("isLogSpaced") is True:
                    spl = meas.fields.get("splValues")
                    raster = data["frequency_spacing"]
                    ppo, start = raster["ppo"], raster["valid_start_hz"]
                    if (isinstance(spl, np.ndarray) and isinstance(ppo, (float, int)) and ppo > 0
                            and isinstance(start, float)):
                        data["frequency_response"] = {
                            "frequency_hz": start * np.exp2(np.arange(spl.size) / ppo), "spl_db": spl,
                        }
                arrays = [
                    data.get("impulse_response", {}).get("samples"),
                    data.get("frequency_response", {}).get("spl_db"),
                ]
                for arr in arrays:
                    if arr is None:
                        continue
                    if id(arr) in seen_arrays:
                        raise MdatValidationError("Messdaten-Array wird von mehreren Messungen referenziert")
                    seen_arrays.add(id(arr))
                    file_budget.charge(int(arr.size) * (2 if arr is arrays[1] else 1), dtype_size_bytes=8)
                records.append(self.parse_dict(data))
            except MdatValidationError as exc:
                skipped.append((title, str(exc)))
        return MdatFileResult(header=header, records=records, skipped=skipped)

    @staticmethod
    def _check_required_fields(data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            raise MdatValidationError("Eingabedaten muessen ein dict sein")
        missing = [f for f in REQUIRED_TOP_LEVEL_FIELDS if f not in data]
        if missing:
            raise MdatValidationError(f"Pflichtfeld(er) fehlen: {', '.join(missing)}")

    @staticmethod
    def _require_dict(raw: Any, field_label: str) -> dict[str, Any]:
        """Haertung (Prioritaet 4, Issue #7): jeder verschachtelte Record
        (`frequency_spacing`, `frequency_response`, `impulse_response`,
        `room_dimensions`) muss selbst ein dict sein. Ohne diese Pruefung
        wuerde z. B. eine Liste statt eines dicts erst beim ersten
        `raw["key"]`-Zugriff mit einem rohen, nicht abgefangenen `TypeError`
        abbrechen statt mit einer klaren `MdatValidationError`.
        """
        if not isinstance(raw, dict):
            raise MdatValidationError(
                f"{field_label} muss ein dict sein, erhalten: {type(raw).__name__}"
            )
        return raw

    @staticmethod
    def _to_float_or_none(value: Any, field_label: str) -> float | None:
        """Einheitliche, fehlertolerante Zahlkonvertierung fuer optionale
        Skalarfelder. Ohne dieses Hilfsmittel wuerden z. B. ein nicht-
        numerischer `ppo`- oder `measurement_delay_s`-Wert einen rohen
        `ValueError`/`TypeError` nach oben durchreichen statt eine klare,
        auf das jeweilige Feld bezogene `MdatValidationError`."""
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            # Nur den Typ nennen: repr() verschachtelter Strukturen kann
            # beliebig gross werden (Review PR #39).
            raise MdatValidationError(
                f"{field_label} ist nicht in eine Zahl konvertierbar (Typ {type(value).__name__})"
            ) from exc

    @staticmethod
    def _to_int_or_none(value: Any, field_label: str) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise MdatValidationError(
                f"{field_label} ist nicht in eine Ganzzahl konvertierbar (Typ {type(value).__name__})"
            ) from exc

    @staticmethod
    def _parse_frequency_spacing(raw: dict[str, Any]) -> MdatFrequencySpacing:
        raw = MdatParser._require_dict(raw, "frequency_spacing")
        try:
            start = float(raw["valid_start_hz"])
            end = float(raw["valid_end_hz"])
        except (KeyError, TypeError, ValueError) as exc:
            raise MdatValidationError(
                "frequency_spacing braucht valid_start_hz und valid_end_hz als Zahlen"
            ) from exc
        if not (np.isfinite(start) and np.isfinite(end)):
            raise MdatValidationError("valid_start_hz/valid_end_hz muessen endlich sein")
        if start >= end:
            raise MdatValidationError("valid_start_hz muss < valid_end_hz sein")
        ppo = MdatParser._to_float_or_none(raw.get("ppo"), "frequency_spacing.ppo")
        return MdatFrequencySpacing(
            valid_start_hz=start,
            valid_end_hz=end,
            ppo=ppo,
        )

    @staticmethod
    def _parse_frequency_response(
        raw: dict[str, Any] | None, budget: AllocationBudget
    ) -> MdatFrequencyResponse | None:
        if raw is None:
            return None
        raw = MdatParser._require_dict(raw, "frequency_response")
        try:
            freq = np.asarray(raw["frequency_hz"], dtype=np.float64)
            spl = np.asarray(raw["spl_db"], dtype=np.float64)
        except (KeyError, TypeError, ValueError) as exc:
            raise MdatValidationError(
                "frequency_response braucht frequency_hz und spl_db als numerische Arrays"
            ) from exc
        if freq.size == 0 or spl.size == 0:
            raise MdatValidationError(
                "frequency_response.frequency_hz/spl_db duerfen nicht leer sein "
                "(eine Messung ohne Datenpunkte ist keine gueltige frequency_response)"
            )
        budget.charge(freq.size, dtype_size_bytes=8)
        budget.charge(spl.size, dtype_size_bytes=8)
        phase = raw.get("phase_deg")
        unwrapped = raw.get("unwrapped_phase_deg")
        group_delay = raw.get("group_delay_s")
        parsed_optional: dict[str, np.ndarray | None] = {}
        for label, arr in (
            ("phase_deg", phase),
            ("unwrapped_phase_deg", unwrapped),
            ("group_delay_s", group_delay),
        ):
            if arr is None:
                parsed_optional[label] = None
                continue
            try:
                arr_np = np.asarray(arr, dtype=np.float64)
                n_elements = len(arr_np) if arr_np.ndim > 0 else 1
            except (TypeError, ValueError) as exc:
                raise MdatValidationError(
                    f"frequency_response.{label} ist kein numerisches Array (Typ {type(arr).__name__})"
                ) from exc
            if arr_np.shape != freq.shape:
                raise MdatValidationError(
                    f"frequency_response.{label} hat Shape {arr_np.shape}, "
                    f"muss aber zu frequency_hz passen (Shape {freq.shape}) - "
                    "ein Laengenunterschied wuerde nachgelagerte punktweise "
                    "Berechnungen (z. B. to_complex) stillschweigend auf "
                    "falsche Frequenzpunkte beziehen."
                )
            budget.charge(n_elements, dtype_size_bytes=8)
            parsed_optional[label] = arr_np
        return MdatFrequencyResponse(
            frequency_hz=freq,
            spl_db=spl,
            phase_deg=parsed_optional["phase_deg"],
            unwrapped_phase_deg=parsed_optional["unwrapped_phase_deg"],
            group_delay_s=parsed_optional["group_delay_s"],
        )

    @staticmethod
    def _parse_impulse_response(
        raw: dict[str, Any] | None, budget: AllocationBudget
    ) -> MdatImpulseResponse | None:
        if raw is None:
            return None
        raw = MdatParser._require_dict(raw, "impulse_response")
        try:
            samples = np.asarray(raw["samples"], dtype=np.float64)
            sample_interval_s = float(raw["sample_interval_s"])
        except (KeyError, TypeError, ValueError) as exc:
            raise MdatValidationError(
                "impulse_response braucht samples (numerisches Array) und "
                "sample_interval_s (Zahl)"
            ) from exc
        if samples.size == 0:
            raise MdatValidationError(
                "impulse_response.samples darf nicht leer sein (eine Impulsantwort "
                "ohne Samples ist keine gueltige Messung)"
            )
        if not (np.isfinite(sample_interval_s) and sample_interval_s > 0):
            raise MdatValidationError(
                f"impulse_response.sample_interval_s muss endlich und > 0 sein ({sample_interval_s!r})"
            )
        budget.charge(samples.size, dtype_size_bytes=8)
        peak_index = MdatParser._to_int_or_none(
            raw.get("peak_index"), "impulse_response.peak_index"
        )
        if peak_index is not None and not 0 <= peak_index < samples.size:
            raise MdatValidationError(
                f"impulse_response.peak_index {peak_index} liegt ausserhalb von 0..{samples.size - 1}"
            )
        start_time_s = MdatParser._to_float_or_none(
            raw.get("start_time_s"), "impulse_response.start_time_s"
        )
        measurement_delay_s = MdatParser._to_float_or_none(
            raw.get("measurement_delay_s", 0.0), "impulse_response.measurement_delay_s"
        )
        spl_offset_db = MdatParser._to_float_or_none(
            raw.get("spl_offset_db", 0.0), "impulse_response.spl_offset_db"
        )
        return MdatImpulseResponse(
            samples=samples,
            sample_interval_s=sample_interval_s,
            start_time_s=start_time_s,
            measurement_delay_s=measurement_delay_s if measurement_delay_s is not None else 0.0,
            spl_offset_db=spl_offset_db if spl_offset_db is not None else 0.0,
            peak_index=peak_index,
        )

    @staticmethod
    def _parse_room_dimensions(raw: dict[str, Any] | None) -> MdatRoomDimensions | None:
        if raw is None:
            return None
        raw = MdatParser._require_dict(raw, "room_dimensions")
        return MdatRoomDimensions(
            length_m=MdatParser._to_float_or_none(raw.get("length_m"), "room_dimensions.length_m"),
            width_m=MdatParser._to_float_or_none(raw.get("width_m"), "room_dimensions.width_m"),
            height_m=MdatParser._to_float_or_none(
                raw.get("height_m"), "room_dimensions.height_m"
            ),
            meaning=FieldMeaning.CONFIRMED,
        )
