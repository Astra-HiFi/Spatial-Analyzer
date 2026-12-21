"""Export im Equalizer-APO-Textformat (Issue #60), gelesen von KEFplayer.

Bezug: docs/SPECIFICATION.md Abschnitt 3.F (Exporte). Das Modul liest nur ein
fertiges, validiertes `filter_export`-Dokument (Vertrag 1.1) und uebersetzt es.
Es rechnet nichts am Do-No-Harm-Urteil: die Freigabe kommt ausschliesslich aus
`filter_export.is_device_released`. Kopplung zu KEFplayer nur ueber die Datei,
kein gemeinsamer Code.

Format::

    Preamp: -X dB
    Channel: L
    Filter 1: ON PK Fc <Hz> Hz Gain <dB> dB Q <Q>
    Channel: R
    ...

Festlegungen (Issue #60, offene Punkte):
- Nur Peaking-Filter (PK). Shelves werden abgelehnt: APO kennt LS/HS (feste Flanke) und LSC/HSC (Q-Form)
  mit unterschiedlicher Fc-Definition; die Abbildung auf unser RBJ-Modell ist nicht gegen Equalizer APO
  verifiziert (KEFplayer vermerkt dasselbe). Die Pipeline erzeugt heute ohnehin keine Shelves.
- Nur KEF-Satellitenziel; Subwoofer-/Auto-Ziele werden nie als APO exportiert.
- Standard fail-closed: nur `approval.status == RELEASED` (SAFE) wird geschrieben.
  Mit `allow_unreleased=True` entsteht eine Datei nur fuer die Sichtung, nie fuer den Einsatz:
  `#`-Kopfzeilen "NICHT FREIGEGEBEN", danach eine Sperrzeile `NICHT_FREIGEGEBEN: ...` ohne `#`
  (KEFplayer `parse_apo` lehnt unbekannte Zeilen ab, die Datei ist dort nicht ladbar) und alle
  Filterzeilen als `OFF` (Equalizer APO und KEFplayer ueberspringen OFF-Filter; APO ignoriert
  unbekannte Zeilen, die Filter wirken dort also auch dann nicht). Werte bleiben lesbar.
- Ein gemeinsamer Preamp vor den Kanaelen, so dass der hoechste Betragsgang
  beider Kanaele <= 0 dB ist. Er wird aus den bereits GERUNDETEN Filtern
  berechnet, damit die Rundung kein Clipping erzeugt.
- Rundung: Fc und Gain auf 2, Q auf 3 Nachkommastellen (wie der REW-Export).
- Delay wird nicht exportiert (nicht Teil des filter_export-Vertrags).
- Freigegebene Dateien enthalten keine Kommentarzeilen. KEFplayer liest `#`-Zeilen als Kommentar
  (geprueft gegen `parse_apo`, 03.12.2026); ein Kopfkommentar allein wuerde eine nicht freigegebene
  Datei also nicht sperren. Deshalb Sperrzeile + `OFF` (oben) und `_NICHT_FREIGEGEBEN` im Dateinamen.
- Ein freigegebener, absichtlich flacher Export (keine Filter) ist kein APO-Export (Fehler).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from spatial_analyzer.atomic_io import publish_new_file

from spatial_analyzer.biquad_preview import PeakingFilter
from spatial_analyzer.exporters import auto_preamp_db
from spatial_analyzer.filter_export import SATELLITE_TARGETS, is_device_released, validate_filter_export

_APO_TYPE_CODE = {"peq": "PK"}


class ApoExportError(ValueError):
    """Export nicht erlaubt oder nicht darstellbar (fail-closed)."""


def _rounded_filters(items: list[dict[str, Any]]) -> list[PeakingFilter]:
    out: list[PeakingFilter] = []
    for d in items:
        if d["type"] not in _APO_TYPE_CODE:
            raise ApoExportError(
                f"Filtertyp {d['type']!r} ist im APO-Export nicht vorgesehen (Shelves: Abbildung auf APO nicht verifiziert)."
            )
        out.append(PeakingFilter(d["type"], round(float(d["fc_hz"]), 2), round(float(d["gain_db"]), 2),
                                 round(float(d["q"]), 3)))
    return out


UNRELEASED_GUARD_LINE = "NICHT_FREIGEGEBEN: Sperrzeile - diese Datei nicht laden (nur Sichtung)"


def _filter_line(index: int, f: PeakingFilter, state: str = "ON") -> str:
    return f"Filter {index}: {state} {_APO_TYPE_CODE[f.type]} Fc {f.fc:.2f} Hz Gain {f.gain_db:.2f} dB Q {f.q:.3f}"


def build_apo_text(doc: Any, *, allow_unreleased: bool = False, force_off: bool = False) -> str:
    """Baut den APO-Text aus einem filter_export-Dokument.

    Wirft ApoExportError, wenn das Ziel kein KEF-Satellit ist oder das Dokument
    nicht freigegeben ist (ausser `allow_unreleased=True`).
    """
    validate_filter_export(doc)
    if doc["target_device"] not in SATELLITE_TARGETS:
        raise ApoExportError(f"APO-Export nur fuer KEF-Satelliten, nicht fuer {doc['target_device']!r}.")
    released = not force_off and is_device_released(doc)
    if not released and not allow_unreleased:
        raise ApoExportError(
            f"Export nicht freigegeben (approval {doc['approval']['status']}, "
            f"do_no_harm {doc['approval']['do_no_harm']}); kein APO-Export."
        )
    channels = {
        "L": _rounded_filters(doc["filters"]["eq_proposals_l"]),
        "R": _rounded_filters(doc["filters"]["eq_proposals_r"]),
    }
    if not any(channels.values()):
        raise ApoExportError("Keine Filter zum Exportieren.")
    preamp = auto_preamp_db(channels["L"], channels["R"])
    lines: list[str] = []
    if not released:
        lines += [
            "# NICHT FREIGEGEBEN - nur zur Sichtung, nicht fuer den Einsatz.",
            f"# approval={doc['approval']['status']} do_no_harm={doc['approval']['do_no_harm']}",
            "# Alle Filter stehen auf OFF; die naechste Zeile sperrt das Laden im KEFplayer.",
            UNRELEASED_GUARD_LINE,
        ]
    state = "ON" if released else "OFF"
    if released:
        lines.append(f"Preamp: {preamp:.2f} dB")
    else:
        # Issue #166: Sichtungsdatei darf auch global nichts bewirken (APO wendet Preamp an).
        lines += [f"# berechneter Preamp (nicht aktiv): {preamp:.2f} dB", "Preamp: 0.00 dB"]
    for name, filters in channels.items():
        if not filters:
            continue
        lines.append(f"Channel: {name}")
        lines += [_filter_line(i, f, state) for i, f in enumerate(filters, start=1)]
    return "\n".join(lines) + "\n"


def export_apo_txt(path: str | Path, doc: Any, *, allow_unreleased: bool = False, overwrite: bool = False, force_off: bool = False) -> Path:
    """Schreibt den APO-Text (UTF-8, LF) und gibt den TATSAECHLICH geschriebenen Pfad zurueck.

    Nicht freigegebene Exporte landen unter `<stem>_NICHT_FREIGEGEBEN<suffix>`. Ueberschreibt nur mit
    `overwrite=True`.
    """
    text = build_apo_text(doc, allow_unreleased=allow_unreleased, force_off=force_off)
    p = Path(path)
    if (force_off or not is_device_released(doc)) and "NICHT_FREIGEGEBEN" not in p.stem:
        p = p.with_name(f"{p.stem}_NICHT_FREIGEGEBEN{p.suffix}")  # nie als normale Datei ladbar aussehen
    if p.exists() and not overwrite:
        raise ApoExportError(f"{p} existiert bereits (overwrite=False).")
    # Atomar wie write_sd4: erst Temp-Datei im Zielordner, dann an den Zielort. Ein Schreibfehler hinterlaesst
    # keine halbe Datei und laesst eine vorhandene Datei unveraendert. Ohne overwrite per publish_new_file (scheitert,
    # wenn das Ziel inzwischen entstanden ist: kein Ueberschreiben per Race).
    fd, tmp = tempfile.mkstemp(prefix=".apo_", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if overwrite:
            os.replace(tmp, p)
        else:
            try:
                publish_new_file(tmp, p)
            except FileExistsError as exc:
                raise ApoExportError(f"{p} existiert bereits (overwrite=False).") from exc
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return p
