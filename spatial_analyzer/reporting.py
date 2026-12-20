"""Nachvollziehbare Berichte (JSON/CSV/HTML) mit klarer Trennung von
Messwerten, Modellannahmen und Empfehlungen.

Siehe docs/SPECIFICATION.md Abschnitt 3.F: "Berichte: Nachvollziehbare
CSV-, JSON- und HTML-Berichte mit klarer Trennung von Messwerten,
Modellannahmen und Filterempfehlungen."
"""

from __future__ import annotations

import csv
import html
import io
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from spatial_analyzer.atomic_io import atomic_write_text
from spatial_analyzer.bass_resonance import FitStartSensitivity
from spatial_analyzer.eq_solver import EqProposal, ModeConfirmation, ModeFinding, NoHarmResult, NoHarmStatus
from spatial_analyzer.sub_optimizer import SubOptimizerResult


@dataclass
class MeasurementNote:
    """Ein aus der Eingabe-JSON uebernommener REW-`Notes`-Text, z. B. die
    DSP-Einstellungen von Geraeten, die REW nicht automatisch auslesen kann
    (KEF, Saxx DS 120, ggf. Mosconi - siehe docs/REW_NOTES_TEMPLATE.md).

    Strikt getrennt von `Report.notes`: dort stehen die von der Pipeline
    selbst erzeugten System-/Warnhinweise, hier ausschliesslich der vom
    Nutzer in REW hinterlegte Klartext.
    """

    position_id: str
    channel: str | None  # "l" | "r" | "sub" | None (None = ganze Position)
    text: str


@dataclass
class Report:
    """Strukturierter Bericht einer Analyse-Session.

    Jede Teilmenge ist bewusst getrennt gehalten:
    - `measurement_summary`: reine Messwerte (z. B. gemittelte SPL-Kurven).
    - `mode_confirmations`: raeumlich/zeitlich bestaetigte Modenkandidaten
      (Modellbewertung einer Messung, kein reiner Messwert).
    - `sub_optimizer_result`: Ergebnis der Optimierung (Modellannahme
      70/30-Gewichtung, siehe sub_optimizer.py).
    - `eq_proposals`: Filterempfehlungen (immer FieldMeaning.MODEL).
    - `measurement_notes`: aus der Eingabe-JSON uebernommene REW-`Notes`-
      Texte (DSP-Einstellungen), siehe `MeasurementNote` oben - KEIN
      System-/Statushinweis.
    - `notes`: von der Pipeline selbst erzeugte Freitext-Hinweise (z. B.
      offene Punkte, Warnungen).
    """

    generated_at: str
    room_dimensions_m: tuple[float, float, float] | None
    measurement_summary: dict[str, Any] = field(default_factory=dict)
    mode_confirmations: list[ModeConfirmation] = field(default_factory=list)
    sub_optimizer_result: SubOptimizerResult | None = None
    sub_phase_reliable: bool | None = None
    eq_proposals_l: list[EqProposal] = field(default_factory=list)
    eq_proposals_r: list[EqProposal] = field(default_factory=list)
    measurement_notes: list[MeasurementNote] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Freigabestatus der EQ-Vorschlaege (None nur, wenn nie geprueft wurde -
    # wird im Report wie INCONCLUSIVE behandelt, nie als freigegeben).
    do_no_harm: NoHarmResult | None = None
    # Dritte Pruefebene: reale L+R-Summenmessung vs. komplexe Vorhersage
    # (None, wenn keine `lr`-Messung an sofa_mitte mitgegeben wurde).
    lr_sum_check: dict[str, Any] | None = None
    # Optional channel-specific confirmations; appended to preserve positional constructor compatibility.
    mode_confirmations_l: list[ModeConfirmation] | None = None
    mode_confirmations_r: list[ModeConfirmation] | None = None
    # Entscheidung A (10.12.2026): Bassbefunde als Diagnose statt EQ-Vorschlag.
    bass_eq_suspended: bool = False
    bass_findings_l: list[ModeFinding] | None = None
    bass_findings_r: list[ModeFinding] | None = None
    # #155: raeumliche Abdeckung je Kanal (nur Warnung).
    spatial_coverage: dict[str, Any] | None = None
    # Herkunftsangaben (Analyzer-Stand, Eingabe-Hash, REW-Metadaten aus dem
    # Import). Reine Dokumentation, beeinflusst keine Berechnung.
    provenance: dict[str, Any] | None = None
    decay_reference_id: str | None = None
    decay_fits: dict[str, dict[float, FitStartSensitivity]] = field(default_factory=dict)
    axial_diagnosis: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "room_dimensions_m": self.room_dimensions_m,
            "messwerte": self.measurement_summary,
            "modellannahmen": {
                "mode_confirmations": [
                    {
                        "freq_hz": c.freq_hz,
                        "classification": c.classification,
                        "decay_confirmed": c.decay_confirmed,
                        "q_factor": c.q_factor,
                    }
                    for c in self.mode_confirmations
                ],
                "mode_confirmations_l": (
                    [
                        {"freq_hz": c.freq_hz, "classification": c.classification, "decay_confirmed": c.decay_confirmed, "q_factor": c.q_factor}
                        for c in self.mode_confirmations_l
                    ]
                    if self.mode_confirmations_l is not None else None
                ),
                "mode_confirmations_r": (
                    [
                        {"freq_hz": c.freq_hz, "classification": c.classification, "decay_confirmed": c.decay_confirmed, "q_factor": c.q_factor}
                        for c in self.mode_confirmations_r
                    ]
                    if self.mode_confirmations_r is not None else None
                ),
                "sub_optimizer": (
                    {
                        "phase_reliable": self.sub_phase_reliable,
                        "best_gain_db": self.sub_optimizer_result.best_gain_db,
                        "best_delay_ms": self.sub_optimizer_result.best_delay_ms,
                        "best_polarity_deg": self.sub_optimizer_result.best_polarity_deg,
                        "best_score": self.sub_optimizer_result.best_score,
                        "mode_band_hz": self.sub_optimizer_result.mode_band_hz,
                        "mode_band_rmse_at_best_db": (
                            self.sub_optimizer_result.mode_band_rmse_at_best_db
                        ),
                    }
                    if self.sub_optimizer_result is not None
                    else None
                ),
            },
            "konsistenzpruefung": {"lr_summe": self.lr_sum_check},
            "diagnose_bass": {
                "axiale_sichtbarkeit": self.axial_diagnosis,
                "bass_eq_ausgesetzt": self.bass_eq_suspended,
                "hinweis": (
                    "Diagnose, kein Filtervorschlag (Entscheidung A, #144): Ueberhoehung gegen die "
                    "Zielkurve im Energiemittel; meets_cut_rules ist keine Freigabe und kein Nutzennachweis. "
                    + MODE_LABEL_NOTE
                    + " "
                    + channel_scope_note(self.lr_sum_check)
                ),
                "abklingen_referenz": self.decay_reference_id,
                "fit_start_hinweis": FIT_START_NOTE,
                "befunde_l": [_finding_to_dict(f, self.decay_fits.get("l", {}).get(f.freq_hz))
                              for f in (self.bass_findings_l or [])],
                "befunde_r": [_finding_to_dict(f, self.decay_fits.get("r", {}).get(f.freq_hz))
                              for f in (self.bass_findings_r or [])],
                "raeumliche_abdeckung": self.spatial_coverage,
            },
            "empfehlungen": {
                "freigabe": release_banner(self.do_no_harm)[1],
                "freigabe_status": (
                    self.do_no_harm.status.value if self.do_no_harm else NoHarmStatus.INCONCLUSIVE.value
                ),
                "freigabe_grund": self.do_no_harm.reason if self.do_no_harm else "nicht geprueft",
                "eq_proposals_l": [_proposal_to_dict(p) for p in self.eq_proposals_l],
                "eq_proposals_r": [_proposal_to_dict(p) for p in self.eq_proposals_r],
            },
            "mess_und_dsp_notizen": [
                {"position_id": n.position_id, "channel": n.channel, "text": n.text}
                for n in self.measurement_notes
            ],
            "notes": self.notes,
            "provenance": self.provenance,
        }

    def write_json(self, path: str | Path) -> None:
        atomic_write_text(path, json.dumps(self.to_dict(), indent=2, ensure_ascii=False))

    def write_html(self, path: str | Path) -> None:
        atomic_write_text(path, render_html(self))


RELEASED_TEXT = (
    "FREIGEGEBEN (SAFE) - Do-No-Harm-Pruefung bestanden; Vorhersage aus Messdaten, "
    "nicht am Geraet bestaetigt. Geltungsbereich (#169): geprueft an {n} Messpositionen, je Band "
    "und im Gesamtband; nicht abgedeckt sind Schaden nur im Bass-Raummittel und schmalbandiger Schaden"
)

# Issue #169 (R7): Wortlaut der Diagnose - Messung, Modell und Deutung getrennt.
MODE_LABEL_NOTE = (
    "Kandidaten, nicht bestaetigt. Befunde stammen aus dem Positionsmittel (Energiemittel) und koennen "
    "an einzelnen Positionen anders ausfallen. Etiketten: mode_candidate = raeumlich konsistenter "
    "Kandidat, der zusaetzlich innerhalb +-2 Hz einer axialen Mode aus den eingegebenen Raummassen "
    "liegt; das trifft auch zufaellig zu (Kontrollinstanz D4: etwa 14 % des Bands 30-200 Hz, "
    "abhaengig von den Raummassen) und ist kein Nachweis einer Raummode. "
    "mode_candidate_unmodeled = raeumlich konsistent ohne passende axiale Modellfrequenz. "
    "spatially_inconsistent = raeumlich uneinheitlich. Aus dem Positionsanteil allein folgt "
    "keine Ursache. Auch eine Raummode kann nur an wenigen Positionen sichtbar sein. "
    "unclassified = nicht entscheidbar. Abklingpruefung: hat kein Beweisgewicht; sie ergab in Pruefdaten fast nur ja oder "
    "unbekannt, und auch ein nein widerlegt eine Mode nicht belastbar."
)
CHANNEL_ONLY_NOTE = (
    "Ohne bewertete reale L+R-Messung gelten alle Aussagen nur je Kanal (L und R einzeln), "
    "nicht fuer die Summe L+R."
)
LR_CHECKED_NOTE = (
    "Befunde und Filter gelten je Kanal; die Summe L+R ist nur im Konsistenz-Check "
    "(Vorhersage gegen reale L+R-Messung, siehe dort) geprueft."
)


def channel_scope_note(lr_sum_check: dict[str, Any] | None) -> str:
    """#169 (W5): Kanalbezug der Aussagen; ohne ausgewertete L+R-Messung immer 'nur je Kanal'."""
    if isinstance(lr_sum_check, dict) and "band_hz" in lr_sum_check:
        return LR_CHECKED_NOTE
    return CHANNEL_ONLY_NOTE


def release_banner(result: NoHarmResult | None) -> tuple[str, str]:
    """(CSS-Klasse, Klartext) fuer den Freigabestatus. Alles ausser SAFE
    ist deutlich als NICHT FREIGEGEBEN gekennzeichnet."""
    if result is None:
        return "release-inconclusive", "UNGEPRUEFT / NICHT FREIGEGEBEN (Do-No-Harm-Pruefung nicht durchgefuehrt)"
    if result.status is NoHarmStatus.SAFE:
        # Issue #164: Freigabe ist eine Vorhersage aus Messdaten, keine Geraetebestaetigung.
        return "release-safe", RELEASED_TEXT.format(n=result.n_positions)
    if result.status is NoHarmStatus.UNSAFE:
        return "release-unsafe", "NICHT FREIGEGEBEN / UNSAFE - Schaden erkannt: " + result.reason
    return "release-inconclusive", "UNGEPRUEFT / NICHT FREIGEGEBEN (INCONCLUSIVE): " + result.reason


FIT_START_NOTE = (
    "Abklingen ab Hüllkurvenmaximum an der Referenzposition. T60-Schätzungen in Sekunden "
    "ab −5, −10 und −15 dB über jeweils 20 dB. S = |T(−5) − T(−15)| / T(−10). "
    "Unter 10 % unauffällig, ab 10 % erhöht, ab 25 % Warnung. "
    "Ein kleiner Wert belegt keine verlässliche Abklingzeit. Die Fits dienen nur der Diagnose."
)


def _finding_to_dict(f: ModeFinding, fit: FitStartSensitivity | None) -> dict[str, Any]:
    return {
        "freq_hz": f.freq_hz,
        "ueberhoehung_db": f.excess_db,
        "classification": f.classification,
        "decay_confirmed": f.decay_confirmed,
        "meets_cut_rules": f.meets_cut_rules,
        "abdeckung": f.abdeckung,
        "fit_start": asdict(fit) if fit is not None else None,
        "meaning": f.meaning.value,
    }


def _proposal_to_dict(p: EqProposal) -> dict[str, Any]:
    return {
        "type": p.filter.type,
        "fc_hz": p.filter.fc,
        "gain_db": p.filter.gain_db,
        "q": p.filter.q,
        "reason": p.reason,
        "meaning": p.meaning.value,
    }


def write_frequency_table_csv(
    path: str | Path, freq_hz: np.ndarray, columns: dict[str, np.ndarray]
) -> None:
    """Schreibt eine frequenzindizierte Tabelle (z. B. gemittelte SPL,
    Zielkurve, Streuung) als CSV."""
    freq_hz = np.asarray(freq_hz, dtype=np.float64)
    for name, values in columns.items():
        values = np.asarray(values)
        if values.shape != freq_hz.shape:
            raise ValueError(f"Spalte {name!r} hat eine andere Laenge als freq_hz")

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(["freq_hz", *columns.keys()])
    for i, f in enumerate(freq_hz):
        row = [f"{f:.4f}"]
        for values in columns.values():
            v = values[i]
            row.append("" if (isinstance(v, float) and np.isnan(v)) else f"{v:.4f}")
        writer.writerow(row)
    atomic_write_text(path, buffer.getvalue(), newline="")


def _axial_html(diagnosis: dict[str, Any]) -> str:
    if not diagnosis:
        return ""
    e = html.escape
    counts = ", ".join(f"{e(label)} ({n})" for label, n in diagnosis["bilanz"].items())
    result = f'<h3>Axiale Sichtbarkeit je Position</h3><p>{e(diagnosis["hinweis"])}</p>'
    if not counts:
        return result

    def value(x: float | None) -> str:
        return "–" if x is None else f"{x:.4g}"

    rows = []
    for case in diagnosis["faelle"]:
        reasons = list(case["gruende"])
        if case["abklingproblem"] and case["abklingproblem"] not in reasons:
            reasons.append(case["abklingproblem"])
        rows.append(
            f'<tr><td>{e(case["position"])}</td><td>{e(case["quelle"].upper())}</td>'
            f'<td>{e(case["mode"])}</td><td>{value(case["modell_hz"])}</td>'
            f'<td>{value(case["peak_hz"])}</td><td>{value(case["quellkopplung_min"])}</td>'
            f'<td>{value(case["abklingzeit_s"])}</td><td>{e(case["status"])}</td>'
            f'<td>{e(", ".join(reasons))}</td></tr>'
        )
    return (
        f"{result}<details><summary>{counts}</summary><table><tr><th>Position</th><th>Quelle</th>"
        "<th>Achse/Ordnung</th><th>Modell (Hz)</th><th>Peak (Hz)</th><th>Min. Quellkopplung</th>"
        "<th>Abklingzeit (s)</th><th>Beobachtung</th><th>Gründe</th></tr>"
        + "".join(rows) + "</table></details>"
    )


def render_html(report: Report) -> str:
    """Einfacher, abhaengigkeitsfreier HTML-Bericht (reines String-
    Templating, kein externes Template-Framework)."""
    e = html.escape

    def mode_rows(confirmations: list[ModeConfirmation]) -> str:
        rows = []
        for c in confirmations:
            decay = "unbekannt" if c.decay_confirmed is None else ("ja" if c.decay_confirmed else "nein")
            rows.append(
                f"<tr><td>{c.freq_hz:.1f} Hz</td><td>{e(c.classification)}</td>"
                f"<td>{decay}</td><td>{'' if c.q_factor is None else f'{c.q_factor:.2f}'}</td></tr>"
            )
        return "\n".join(rows) or "<tr><td colspan='4'><em>keine</em></td></tr>"

    if report.mode_confirmations_l is None or report.mode_confirmations_r is None:
        mode_sections_html = (
            "<h2>Modellannahmen: Modenkandidaten (nicht bestaetigt)</h2>"
            '<div class="model-banner">Alle Werte in diesem Abschnitt sind Modellbewertungen '
            f"(raeumliche Konsistenz + Abklinganalyse), keine direkten Messwerte. {e(MODE_LABEL_NOTE)}</div>"
            "<table><tr><th>Frequenz</th><th>Klassifikation</th><th>Abklingpruefung (ohne Beweisgewicht)</th><th>Q</th></tr>"
            f"{mode_rows(report.mode_confirmations)}</table>"
        )
    else:
        mode_sections_html = (
            "<h2>Modellannahmen: Modenkandidaten L (nicht bestaetigt)</h2>"
            f'<div class="model-banner">Kanalgetrennte Modellbewertungen, keine direkten Messwerte. {e(MODE_LABEL_NOTE)}</div>'
            "<table><tr><th>Frequenz</th><th>Klassifikation</th><th>Abklingpruefung (ohne Beweisgewicht)</th><th>Q</th></tr>"
            f"{mode_rows(report.mode_confirmations_l)}</table>"
            "<h2>Modellannahmen: Modenkandidaten R (nicht bestaetigt)</h2>"
            "<table><tr><th>Frequenz</th><th>Klassifikation</th><th>Abklingpruefung (ohne Beweisgewicht)</th><th>Q</th></tr>"
            f"{mode_rows(report.mode_confirmations_r)}</table>"
        )

    def fit_cell(fit: FitStartSensitivity | None) -> str:
        if fit is None:
            return "nicht beurteilbar (keine Referenz-IR)"
        times = " / ".join("–" if t is None else f"{t:.3f}" for t in (fit.t5_s, fit.t10_s, fit.t15_s))
        if fit.sensitivity is None:
            return f"{times} s<br>nicht beurteilbar (Fit fehlt)"
        label = {"UNAUFFAELLIG": "unauffällig", "ERHOEHT": "erhöht", "WARNUNG": "Warnung"}[fit.status]
        return f"{times} s<br>S = {fit.sensitivity:.2%} ({label})"

    def finding_rows(findings: list[ModeFinding] | None, channel: str) -> str:
        rows = []
        for f in findings or []:
            decay = "unbekannt" if f.decay_confirmed is None else ("ja" if f.decay_confirmed else "nein")
            rows.append(
                f"<tr><td>{f.freq_hz:.1f} Hz</td><td>{f.excess_db:+.1f} dB</td><td>{e(f.classification)}</td>"
                f"<td>{fit_cell(report.decay_fits.get(channel, {}).get(f.freq_hz))}</td>"
                f"<td>{decay}</td><td>{'ja' if f.meets_cut_rules else 'nein'}</td><td>{e(f.abdeckung or '-')}</td></tr>"
            )
        return "\n".join(rows) or "<tr><td colspan='7'><em>keine</em></td></tr>"

    bass_head = (
        "<tr><th>Frequenz</th><th>Ueberhoehung</th><th>Klassifikation</th>"
        "<th>T60 ab −5 / −10 / −15 dB und Fit-Start-Sensitivität</th>"
        "<th>Abklingpruefung (ohne Beweisgewicht)</th><th>erfuellt Cut-Regeln</th><th>Raeumliche Abdeckung</th></tr>"
    )
    bass_html = (
        '<div class="model-banner">Bass-EQ ausgesetzt (Entscheidung A, #144): Diese Befunde sind Diagnose, '
        "kein Filtervorschlag. Die EQ-Tabellen unten enthalten keine Modenband-Filter. "
        "Ueberhoehung = Modellwert (Energiemittel minus Zielkurve), kein direkter Messwert. "
        f"{e(MODE_LABEL_NOTE)}</div>"
        if report.bass_eq_suspended
        else ""
    ) + (
        f"<p>{e(FIT_START_NOTE)} Referenz: {e(report.decay_reference_id or 'unbekannt')}</p>"
        f"<h3>L</h3><table>{bass_head}{finding_rows(report.bass_findings_l, 'l')}</table>"
        f"<h3>R</h3><table>{bass_head}{finding_rows(report.bass_findings_r, 'r')}</table>"
    )

    def proposal_rows(proposals: list[EqProposal]) -> str:
        rows = []
        for p in proposals:
            rows.append(
                f"<tr><td>{e(p.filter.type)}</td><td>{p.filter.fc:.1f} Hz</td>"
                f"<td>{p.filter.gain_db:+.1f} dB</td><td>{p.filter.q:.2f}</td>"
                f"<td>{e(p.reason)}</td></tr>"
            )
        return "\n".join(rows) or "<tr><td colspan='5'><em>keine</em></td></tr>"

    sub = report.sub_optimizer_result
    sub_html = (
        f"<p>Pegel: {sub.best_gain_db:+.1f} dB, Delay: {sub.best_delay_ms:.1f} ms, "
        f"Polaritaet: {sub.best_polarity_deg:.0f} Grad, Score: {sub.best_score:.3f}<br>"
        f"RMSE im Modenband {sub.mode_band_hz[0]:.0f}-{sub.mode_band_hz[1]:.0f} Hz: "
        f"{sub.mode_band_rmse_at_best_db:.2f} dB "
        f"(<strong>Hinweis:</strong> Interferenzeffekt, nicht als behobene Mode interpretieren)</p>"
        if sub is not None
        else "<p><em>Keine Subwoofer-Optimierung in diesem Bericht.</em></p>"
    )

    absolute_level_hint = report.measurement_summary.get("absolutpegel_hinweis")
    absolute_level_html = (
        f"<p><strong>Hinweis Absolutpegel:</strong> {e(absolute_level_hint)}</p>" if absolute_level_hint else ""
    )

    if sub is not None and report.sub_phase_reliable is False:
        sub_html = "<p><strong>Sub-Kandidat nicht belastbar</strong></p>" + sub_html

    def measurement_note_rows() -> str:
        rows = []
        channel_labels: dict[str | None, str] = {"l": "L", "r": "R", "sub": "Sub", "lr": "L+R"}
        for n in report.measurement_notes:
            channel_label = channel_labels.get(n.channel, "Position (gesamt)")
            rows.append(
                f"<tr><td>{e(n.position_id)}</td><td>{e(channel_label)}</td>"
                f"<td>{e(n.text)}</td></tr>"
            )
        return "\n".join(rows) or "<tr><td colspan='3'><em>keine</em></td></tr>"

    banner_class, banner_text = release_banner(report.do_no_harm)
    lr = report.lr_sum_check
    integ = ((lr or {}).get("zustandsnachweis") or {}).get("manifest_integritaet")
    integ_html = (
        f"<br>Manifest-Integritaet: <strong>{e(str(integ.get('status')))}</strong> - {e(str(integ.get('grund')))} "
        f"<em>({e(str(integ.get('grenze')))})</em>"
        if isinstance(integ, dict)
        else ""
    )
    if lr is None:
        lr_html = (
            "<p><em>Keine reale L+R-Summenmessung (<code>lr</code> an sofa_mitte) mitgegeben.</em></p>"
        )
    elif "band_hz" not in lr:
        lr_html = (
            f"<p><strong>Status: {e(str(lr.get('status')))}</strong> - {e(str(lr.get('grund', '')))}{integ_html}</p>"
        )
    else:
        lr_html = (
            f"<p><strong>Status: {e(str(lr.get('status')))}</strong> - {e(str(lr.get('grund', '')))}{integ_html}<br>"
            f"Band {lr['band_hz'][0]:.0f}-{lr['band_hz'][1]:.0f} Hz (Rev. 49), {lr['n_points']} Rasterpunkte: "
            f"RMSE {lr['rmse_db']:.2f} dB, max. |Differenz| {lr['max_abs_diff_db']:.2f} dB "
            f"(Vorhersage minus Messung).<br><strong>Hinweis:</strong> Konsistenz-Check - grosse Abweichungen "
            f"deuten auf verletzte Zeitbasis oder Nichtlinearitaeten (z. B. Limiter) hin, nicht automatisch auf "
            f"einen Messfehler.</p>"
        )
    notes_html = "".join(f"<li>{e(n)}</li>" for n in report.notes) or "<li><em>keine</em></li>"

    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>Spatial Analyzer Bericht - {e(report.generated_at)}</title>
<style>
body {{ font-family: sans-serif; margin: 2em; color: #222; }}
h1, h2 {{ border-bottom: 1px solid #ccc; padding-bottom: 0.2em; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 1.5em; }}
th, td {{ border: 1px solid #ccc; padding: 4px 8px; text-align: left; }}
.model-banner {{ background: #fff3cd; padding: 0.5em; border-radius: 4px; }}
.release-safe {{ background: #d4edda; padding: 0.6em; border-radius: 4px; font-weight: bold; }}
.release-unsafe {{ background: #f8d7da; padding: 0.6em; border-radius: 4px; font-weight: bold; }}
.release-inconclusive {{ background: #ffe5b4; padding: 0.6em; border-radius: 4px; font-weight: bold; }}
</style>
</head>
<body>
<h1>Spatial Analyzer Bericht</h1>
<p>Erstellt: {e(report.generated_at)}</p>
<p>Raummasse: {e(str(report.room_dimensions_m)) if report.room_dimensions_m else "unbekannt"} m
(<em>Modellwert fuer theoretische Modenkandidaten, kein Messwert</em>)</p>

<h2>Messwerte</h2>
{absolute_level_html}<pre>{e(json.dumps(report.measurement_summary, indent=2, ensure_ascii=False))}</pre>

<h2>Mess- &amp; DSP-Notizen (aus REW)</h2>
<p><em>Vom Nutzer im REW-`Notes`-Feld hinterlegter Klartext (z. B. KEF-/Saxx-/Mosconi-
Einstellungen, die REW nicht automatisch auslesen kann - siehe
docs/REW_NOTES_TEMPLATE.md). Kein System-Hinweis der Pipeline, siehe
Abschnitt "Hinweise" unten dafuer.</em></p>
<table>
<tr><th>Position</th><th>Kanal</th><th>Notiz</th></tr>
{measurement_note_rows()}
</table>

{mode_sections_html}

<h2>Modellannahmen: Subwoofer-Optimierung</h2>
<div class="model-banner">70/30-Zielfunktion ist eine bewusst gewaehlte
Gewichtung, kein gemessener oder abgeleiteter Wert.</div>
{sub_html}

<h2>Konsistenzpruefung: L+R-Summe (dritte Pruefebene)</h2>
{lr_html}
<p><strong>{e(channel_scope_note(lr))}</strong></p>

<h2>Diagnose Bass (Modenband)</h2>
{bass_html}
{_axial_html(report.axial_diagnosis)}

<h2>Freigabestatus der EQ-Vorschlaege</h2>
<div class="{banner_class}">{e(banner_text)}</div>

<h2>Empfehlungen: EQ-Vorschlaege L</h2>
<table>
<tr><th>Typ</th><th>Fc</th><th>Gain</th><th>Q</th><th>Begruendung</th></tr>
{proposal_rows(report.eq_proposals_l)}
</table>

<h2>Empfehlungen: EQ-Vorschlaege R</h2>
<table>
<tr><th>Typ</th><th>Fc</th><th>Gain</th><th>Q</th><th>Begruendung</th></tr>
{proposal_rows(report.eq_proposals_r)}
</table>

<h2>Hinweise</h2>
<ul>
{notes_html}
</ul>
</body>
</html>
"""
