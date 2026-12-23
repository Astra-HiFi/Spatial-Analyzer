"""Geführte Python-Mess-Session (`python -m spatial_analyzer.guided_session`).

**Bewusste Ausnahme von raum_akustik.md Rev. 8** (Abschnitt 15.7: "Heute wird
kein Code geschrieben", kein PR vor realen Messdateien ab März 2027): Dieses
Modul wurde auf expliziten Nutzerwunsch jetzt umgesetzt, nicht erst ab März
2027. Es ändert nichts an den übrigen Phase-1-Modulen und greift nicht auf
`smart453_bass` zu (dieses Package existiert laut `docs/SMART453_BASS_SPEC.md`
noch nicht - reiner Recherchestand). Da vor März 2027 ohnehin keine neuen
Messungen möglich sind, kann dieses Modul bis dahin nur gegen Archivdaten,
synthetische Daten oder im `--dry-run`-Modus geprüft werden, nie gegen eine
echte REW-/KEF-Sitzung.

**Zweck:** Begleitet einen manuellen REW-Sweep (das Mikrofon-Umpositionieren
und das Starten des Sweeps bleiben Handarbeit, siehe
`claude/rew_automatisierung_befunde.md`), übernimmt aber die Schritte
daneben: Erkennung der neu entstandenen Messung über die REW-API, einheitliche
Benennung (`P01..P07` bzw. `ABA_A1/B/A2_P01..P07` für das Wohnzimmer-Profil (Rev. 27),
`C01..C09` für das Smart-453-Profil), Sofort-QC (Clipping, Rauschboden,
A1/A2-Drift) und ein lokales Session-Manifest.

**REW-Zugriff (docs/SPECIFICATION.md Abschnitt 2):** Gelesen wird nur mit
`ReadOnlyRewClient` (GET-only). Einzige Ausnahme seit 05.12.2026 (Nutzerwunsch:
alle Daten muessen an der Messung in REW stehen): `rew_notes_writer.RewNotesWriter`
setzt nach jeder bestaetigten, eindeutig erkannten Messung deren Namen und
Notes (`PUT /measurements/<uuid>`, nur `title`/`notes`) und liest beides
zurueck. Ergebnis steht im Manifest-Feld `rew_write`. Keine Sweeps, kein
Speichern, kein Loeschen. Abschaltbar mit `--no-rew-write`.
- Alles wird zusaetzlich in ein lokales `session_manifest.json` protokolliert.
- Der Notes-Text liegt ausserdem als `.txt`-Datei vor (Rueckfall, falls das
  Schreiben in REW scheitert: dann von Hand einfuegen).

Der Sweep selbst wird nicht ausgelöst (kein Pro nötig, kein Risiko falscher
Kanalumschaltung über `rew_api_measurement_session`, siehe
`rew_automatisierung_befunde.md` Abschnitt 1b) - die Verantwortung dafür
bleibt beim Menschen, wie in jeder bisherigen Messserie.

Alle QC-Schwellenwerte (`QcThresholds`) sind bewusst gewählte
Arbeitshypothesen, keine aus Messungen abgeleiteten Werte (Projektregel
"keine Zahlen erfinden", docs/SPECIFICATION.md Abschnitt 2) - vor der ersten
echten Kampagne ab März 2027 zu überprüfen (analog zum offenen Punkt 22 in
`raum_akustik.md`).

**Zwischenspeicher & Fortsetzung (`--resume`):** `session_manifest.json` wird
nicht erst am Sessionende geschrieben, sondern nach JEDEM abgeschlossenen
("bestätigt") oder übersprungenen Schritt atomar (Schreiben in eine
Temp-Datei, danach `Path.replace`, siehe `SessionManifest.write`) neu
geschrieben - ein Absturz oder Stromausfall mitten in der Kampagne verliert
damit höchstens den gerade laufenden Schritt. `--resume <pfad>` liest dieses
Manifest wieder ein, übernimmt Profil/Portzustand/Messweg/`--aba` daraus und
überspringt jeden Schritt mit `status == "completed"`. Ein übersprungener
("skip") Schritt gilt dabei bewusst NICHT als abgeschlossen (`status ==
"skipped"`) und wird bei einem `--resume` erneut angeboten - "übersprungen"
heißt hier "jetzt nicht gemessen", nicht "endgültig verzichtet". Ausnahme in Block 3: Nach B oder A2
wird A1_R am selben Ort nicht nachgeholt (siehe resume_warnings). Eine
A1/A2-Drift-Prüfung (Abschnitt 15.5) nach einer Pause erfordert dieselbe
IR und denselben Frequenzgang. Ohne Nachweis wird die Lücke protokolliert.

**Block-Auswahl (`--block 1..4`, nur Profil `wohnzimmer`):** bildet die vier
Blöcke des Messplans aus raum_akustik.md Abschnitt 16 (Rev. 17) ab. Der Block
legt Messfolge (L/R-Einzelmessung oder A1/B/A2) und Portzustand fest und gibt
beim Start einen Hinweis auf den zugehörigen REW-Sweep-Bereich aus. Der
Sweep-Bereich ist nur ein Hinweis: das Modul liest ihn nicht aus REW zurück
und prüft ihn nicht. Widersprechen explizit gesetzte `--aba`/`--port-state`
dem Block, bricht `main()` mit einer Fehlermeldung ab (statt still zu
überschreiben). Ohne `--block` verhält sich das Modul wie zuvor.

**Setup-Notiz (`--notes`):** freier Text (z. B. KEF-Phasenkorrektur EIN/AUS,
KEF-HP, Saxx-LP, Saxx-Phase, Saxx-Pegelregler-Wert), wird im Manifest
gespeichert und in jeden Notes-Entwurf übernommen. Ohne `--notes` fragt eine
interaktive Session (kein `--dry-run`, kein `--resume`) einmal beim Start
danach, `Enter` überspringt. Bei `--resume` bleibt die gespeicherte Notiz
erhalten, ein neues `--notes` ersetzt sie.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, NoReturn

from spatial_analyzer import mic_calibration as mic, session_start
from uuid import uuid4

import numpy as np

from spatial_analyzer.session_audio import (
    REFERENZEN, AudioBeobachtung, Referenz, astra_offen, o1_abschliessen, pruefe_auftraege, pruefe_eintrag,
)
from spatial_analyzer.sweep_plan import SWEEP_TEST as _SWEEP_TEST
from spatial_analyzer.sweep_plan import WOHNZIMMER_SWEEP_LAENGE
from spatial_analyzer.atomic_io import atomic_write_text, replace_with_retry
from spatial_analyzer.rew_client import (
    DEFAULT_BASE_URL,
    ReadOnlyRewClient,
    RewApiError,
    RewMeasurementMeta,
    find_rew_base_url,
    require_spl,
)
from spatial_analyzer.device_files import DEVICES, capture_device_settings
from spatial_analyzer.models import require_finite_number
from spatial_analyzer.provenance import measurement_identity
from spatial_analyzer.rew_notes_writer import RewNotesWriter

# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionProfile:
    """Eine Mess-Kampagnen-Konfiguration (Positionen, Kanäle, Benennung).

    `channels` wird nur für die Nicht-A-B-A-Einzelmessung verwendet
    (siehe `build_plan`). `supports_aba=False` bedeutet nicht "A-B-A ist
    fachlich sinnlos", sondern nur: für dieses Profil ist die A-B-A-Folge
    (noch) nicht spezifiziert (für `smart453` existiert dafür bisher keine
    Vorgabe in `docs/SMART453_BASS_SPEC.md`).
    """

    name: str
    position_ids: tuple[str, ...]
    channels: tuple[str, ...]
    supports_aba: bool
    aba_prefix: str = "ABA_"
    # Optional: Anweisung je Position, wird vor dem Schritt angezeigt.
    step_hints: tuple[tuple[str, str], ...] = ()
    # Optional: eigene Start-Checkliste statt START_CHECKLIST (Kampagne).
    start_checklist: tuple[str, ...] = ()
    # Optional: Frage je Position nach einer Messnotiz (z. B. geaenderte
    # Einstellung), die in die REW-Notes dieser Messung kommt.
    step_note_prompts: tuple[tuple[str, str], ...] = ()
    # Optional: Geraete-Einstellungen (KEF, Saxx), die einmal zu Sessionbeginn
    # abgefragt werden und in den REW-Notes JEDER Messung stehen.
    settings_fields: tuple[str, ...] = ()
    # Optional: Geraete, deren Einstellungen per Anweisung als Datei gespeichert
    # und automatisch eingelesen werden ("saxx", "mosconi", siehe device_files.py),
    # und Positionen, vor deren Notiz ein Geraet erneut eingelesen wird.
    device_files: tuple[str, ...] = ()
    device_recapture: tuple[tuple[str, str], ...] = ()

    def hint_for(self, position_id: str) -> str | None:
        return dict(self.step_hints).get(position_id)

    def note_prompt_for(self, position_id: str) -> str | None:
        return dict(self.step_note_prompts).get(position_id)


_KEF_VOLUME = "KEF Lautstaerke"
_KEF_SUB = ("KEF Hochpass Hz", "KEF Sub-Out Tiefpass Hz", "KEF Sub-Out Pegel dB", "KEF Sub-Out Polarität")
_KEF_FIELDS = (_KEF_VOLUME, *_KEF_SUB, "KEF Bass Extension", "KEF Phasenkorrektur",
               "KEF Desk-EQ dB", "KEF Wall-EQ dB", "KEF Höhen dB", "KEF Eingang/Messweg")


def _wohnzimmer_profile() -> SessionProfile:
    # P01..P07: Sofamitte + 6 Positionen im Hoerbereich, Messplan
    # raum_akustik.md Rev. 27 (30.11.2026, Abschnitt 16.7; vorher P01..P11).
    # Im Tiefbass sind alle Sofapositionen korreliert (lambda/2 ~ 3,4 m bei
    # 50 Hz); 7 Positionen erfuellen alle Auswerte-Mindestzahlen.
    position_ids = tuple(f"P{i:02d}" for i in range(1, 8))
    return SessionProfile(
        name="wohnzimmer",
        position_ids=position_ids,
        channels=("L", "R"),
        supports_aba=True,
        settings_fields=_KEF_FIELDS,
        device_files=("saxx",),
    )


SESSION2B_PATHS = ("KEFplayer", "APO")

# raum_akustik.md Rev. 52 (16.5), gilt fuer Block 3 und Session 2 Teil b.
_TRIPEL_NEUVERSUCH = ("Neuversuch nur nach neuem Pegelplan und erneuter Schutzpruefung, "
                      "dann L, R und L+R gemeinsam neu messen (Rev. 52).")


def _session2b_profile() -> SessionProfile:
    return SessionProfile(
        name="session2b",
        position_ids=_wohnzimmer_profile().position_ids,
        channels=("L", "R"),
        supports_aba=False,
        device_files=("saxx",),
        settings_fields=("EQ-Pruefprofil (Datei und Hash oder Datum)",),
    )


def _smart453_profile() -> SessionProfile:
    # Kopf-Würfel-Positionen (docs/SMART453_BASS_SPEC.md, "7-9 Kopf-Würfel-
    # Punkte"): hier bewusst generisch als C01..C09 benannt, da die
    # eigentliche Wege-Benennung (front_sub, seat_sub, door_mt_l/r) laut
    # Spec noch nicht im Code existiert (reiner Recherchestand, kein
    # smart453_bass-Package) - dieses Modul referenziert dieses Package
    # bewusst nicht.
    position_ids = tuple(f"C{i:02d}" for i in range(1, 10))
    return SessionProfile(
        name="smart453",
        position_ids=position_ids,
        channels=("MIC",),
        supports_aba=False,
        device_files=("mosconi",),
    )


def _bassdiagnose_profile() -> SessionProfile:
    # Bassdiagnose Wohnzimmer, Sitzung 1 (Messplan_Sitzung_1.md, 05.12.2026):
    # eigener kurzer Abend VOR der Kampagne (Bloecke 1-4), ersetzt keinen Block.
    # Gemessen wird immer die Summe (KEF + Saxx, wie eingestellt), daher kein
    # Kanal-Suffix: der Name in REW ist genau die Positions-ID.
    hints = (
        ("BD-01", "Referenz Hoerplatz: Kopfhoehe ca. 1,0 m, Mikro nach oben, 0,30 m vor der Wand. Ist-Einstellungen."),
        # Einzelquellen und Rohzustand am Hoerplatz (Nutzerfreigabe 07.12.2026, Decay-Analyse und
        # Entscheidungsbericht 28 Hz): Mikro und Sweep-Pegel wie BD-01, nur am Saxx stummschalten
        # (Mute), nie ueber KEF-Einstellungen. Folge B-A-B (BD-01, BD-01K, BD-01W) fuer die komplexe
        # Differenz Saxx = Gesamt - nur KEF; braucht die Timing-Referenz bei allen Sweeps.
        (
            "BD-01L",
            "Nur KEF links, Mikro wie BD-01: REW-Ausgang nur linker Kanal, Saxx stumm (Mute in der "
            "Saxx-Software, sonst nichts aendern). Vorher pruefen: rechter Lautsprecher bleibt still.",
        ),
        ("BD-01R", "Nur KEF rechts, Mikro wie BD-01: REW-Ausgang nur rechter Kanal, Saxx weiter stumm."),
        ("BD-01K", "Nur KEF, Mikro wie BD-01: REW wieder beide Kanaele, Saxx weiter stumm."),
        ("BD-01W", "Wiederholung BD-01: Saxx-Mute aus, sonst alles wie BD-01 (Drift-Kontrolle)."),
        (
            "BD-01ROH",
            "Rohzustand Hoerplatz, Mikro wie BD-01: in der Saxx-Software ALLE EQs (EQ1-EQ9) auf Bypass, "
            "sonst nichts aendern. Nach dem Sweep Saxx-Datei speichern (Beleg), danach EQs zurueck.",
        ),
        # Empfindlichkeit der 24-27-Hz-Kerbe auf eine definierte Mikrofonverschiebung
        # (Nutzerfreigabe 07.12.2026, Nachtrag Entscheidungsbericht 28 Hz); Vergleich mit BD-01/BD-01W.
        (
            "BD-01V",
            "Mikro 15 cm entlang der Couch Richtung Flurseite versetzt (Abstand zum Raumende Flurseite "
            "15 cm kleiner als bei BD-01), gleiche Hoehe, Wandabstand und Ausrichtung. Saxx-EQs wieder wie "
            "BD-01 (Zustand wird nach dem Sweep per Saxx-Datei belegt). Ab hier EQ-Zustand nicht aendern.",
        ),
        (
            "BD-02",
            "Couch 1,6 m vom Raumende Flurseite (gleiche Hoehe/Wandabstand wie BD-01). Nichts verstellen.",
        ),
        ("BD-03", "Couch 2,8 m vom Raumende Flurseite (Raummitte). Nichts verstellen."),
        ("BD-04", "Couch 3,3 m vom Raumende Flurseite (ca. heutiger Platz). Nichts verstellen."),
        ("BD-05", "Couch 4,1 m vom Raumende Flurseite. Nichts verstellen."),
        (
            "BD-06",
            "Saxx Nahfeld: Mikro 1-2 cm vor Membranmitte. NUR JETZT Sweep-Pegel fuer die gepruefte Schutzgrenze senken, "
            "Wert notieren, fuer BD-06 bis BD-08 nicht mehr aendern. Ist-Einstellungen.",
        ),
        (
            "BD-06B",
            "Saxx Nahfeld wie BD-06, nur EQ1 (ca. 28 Hz) auf Bypass. Nach dem Sweep Saxx-Datei speichern "
            "(Beleg), danach EQ1 zurueck.",
        ),
        (
            "BD-07",
            "Saxx Nahfeld wie BD-06 (EQ1 wieder aktiv), KEF Sub-Out-Lowpass auf 80 Hz. Der eingestellte Wert wird nach dem "
            "Sweep abgefragt und automatisch in die REW-Notes geschrieben.",
        ),
        (
            "BD-08",
            "Saxx Nahfeld wie BD-07, zusaetzlich Saxx-Lowpass 80-90 Hz. Der Wert wird nach dem Sweep "
            "abgefragt und automatisch in die REW-Notes geschrieben. Danach ALLES zurueckstellen.",
        ),
    )
    checklist = (
        "Schutzgrenze der Messreihe vorab pruefen (SPL am Mikrofon und Clipping-Abbruch). Sweep-Pegel ab BD-01 fest (einzige Ausnahme: BD-06). "
        "Einzelquellen BD-01L/R/K koennen leiser sein, Pegel trotzdem nicht aendern.",
        "REW: akustische Timing-Referenz bei ALLEN Sweeps an (Referenzausgang KEF links) und "
        "'Adjust clock with acoustic ref' an. Repetitions = 1 (mit Timing-Referenz und USB-Mikro "
        "gesperrt); Rauschabstand nur ueber die Sweeplaenge: Probe-Sweep vor BD-01, "
        "'Signal to noise' >= 40 dB, sonst 1M-Sweep; ab BD-01 Laenge fest. Messbereich wie im Messplan.",
        "Flurtuer angelehnt, NICHT eingerastet: Spalt an der Griffseite messen, hoechstens 5 cm, "
        "bei allen 15 Sweeps unveraendert. Als Tuer-Zustand eingeben, z. B. angelehnt_3cm.",
        "Ist-Zustand KEF-App und Saxx notiert (Messplan_Sitzung_1.md Schritt 0), "
        "Saxx-Phase woertlich vom Display.",
        "KEF-Bassreflexrohr-Zustand stimmt mit --port-state ueberein.",
        "Windows: Audioverbesserungen AUS; REW-Ausgang mit 'EXCL:'; UMIK-1-Pegel 100 %, direkt am PC-USB-Port.",
        "REW: Kalibrierdatei passend zu Mikrofon und Ausrichtung prüfen, kein FDW/MTW, keine Glaettung.",
        "Nach dem ersten Sweep: REW-'Signal to noise' >= 40 dB, sonst Stoerquellen aus.",
        "Saxx-Mute vorher einmal ausprobieren (stumm und wieder an), Stand des Subsonic-Filters notieren.",
    )
    return SessionProfile(
        name="bassdiagnose",
        position_ids=tuple(pid for pid, _ in hints),
        channels=(),
        supports_aba=False,
        step_hints=hints,
        start_checklist=checklist,
        settings_fields=(
            "KEF Lautstaerke",
            "KEF Highpass",
            "KEF Sub-Out Lowpass",
            "KEF Bass Extension",
            "KEF Phasenkorrektur",
            "KEF Wall EQ",
            "KEF Desk EQ",
            "KEF Hoehen",
            "KEF Bassreflexrohr (offen/zu)",
            "REW Sweep-Pegel (dBFS)",
            "Kalibrierdatei",
        ),
        # Saxx-Einstellungen kommen aus der .datdsp-Datei (Anweisung zu Beginn
        # und nach jeder Saxx-Aenderung: BD-01ROH, BD-01V, BD-06B, BD-07, BD-08).
        device_files=("saxx",),
        device_recapture=(
            ("BD-01ROH", "saxx"),
            ("BD-01V", "saxx"),
            ("BD-06B", "saxx"),
            ("BD-07", "saxx"),
            ("BD-08", "saxx"),
        ),
        step_note_prompts=(
            ("BD-06", "Sweep-Pegel fuer BD-06..BD-08 (Wert aus REW, z. B. -18 dBFS)"),
            ("BD-07", "Einstellungen bei BD-07 (z. B. KEF Sub-Out-LP 80 Hz, Rest wie BD-06)"),
            ("BD-08", "Einstellungen bei BD-08 (z. B. KEF Sub-Out-LP 80 Hz + Saxx-LP 85 Hz)"),
        ),
    )


def _sweep_test_profile() -> SessionProfile:
    return SessionProfile(
        name="sweep-vorabtest",
        position_ids=tuple(_SWEEP_TEST),
        channels=("L",),
        supports_aba=False,
        start_checklist=(
            "Vorabtest nur nach Freigabe. P01 fest, KEF + Saxx im Zustand B, Ausgang L.",
            "Ausgangseinstellungen sichern. Kalibrierung, Timing-Referenz, 48 kHz / 24 Bit pruefen.",
            "Pegelfindung und Schutz nach 16.5. Schutzgrenze der Reihe am Mikrofon pruefen. Pegel nicht erhoehen.",
            "50-Hz-Ruhepegel vorher und nachher erfassen. Gleiche Pausen, Start und Ende notieren.",
            "Nur Bandende und Laenge manuell wechseln. Bei Unterbrechung Vergleich neu beurteilen.",
        ),
        step_hints=tuple(
            (step, f"{step} {variant} | P01 fest | L | 15-{end} Hz | {length} | Pegel unveraendert")
            for step, (variant, end, length) in _SWEEP_TEST.items()
        ),
    )


def _sweep_test_error(step: str, chain: dict[str, Any] | None,
                      reference: dict[str, Any] | None) -> str | None:
    _, end, length = _SWEEP_TEST[step]
    chain = chain or {}
    sweep = chain.get("sweep")
    if (not isinstance(sweep, dict) or sweep.get("startFrequency") != 15
            or sweep.get("endFrequency") != end or sweep.get("length") != length):
        return f"REW-Sweep nicht belegt: 15-{end} Hz, {length} erforderlich. Gelesen: {sweep}"
    rate = chain.get("sample_rate")
    if not isinstance(rate, dict) or rate.get("value") != 48000:
        return "48 kHz nicht belegt."
    if _chain_driver(chain) != "ASIO":
        problem = java_channel_error(chain, "L")
        if problem:
            return problem
    if chain.get("level") is None:
        return "Generatorpegel nicht belegt."
    if reference is not None:
        changed = [k for k in chain_changes(reference, chain) if k != "sweep"]
        original = reference.get("sweep")
        if not isinstance(original, dict) or sweep != dict(original, endFrequency=end, length=length):
            changed.append("sweep")
        if changed:
            return "Abweichung von V01: " + ", ".join(changed)
    return None


PROFILES: dict[str, SessionProfile] = {
    "wohnzimmer": _wohnzimmer_profile(),
    "session2b": _session2b_profile(),
    "smart453": _smart453_profile(),
    "bassdiagnose": _bassdiagnose_profile(),
    "sweep-vorabtest": _sweep_test_profile(),
}


@dataclass(frozen=True)
class BlockSpec:
    """Ein Block des Wohnzimmer-Messplans (raum_akustik.md Abschnitt 16).

    `sweep_hint` ist nur ein Hinweis fuer den manuell gestarteten REW-Sweep
    und wird weder aus REW gelesen noch geprueft.
    """

    number: int
    use_aba: bool
    port_state: str
    sweep_hint: str
    description: str
    # Kanalkonfiguration (raum_akustik.md Rev. 49/49b, Punkt 20): Kanal der A-B-A-Folge,
    # zusaetzliche Kanaele nur fuer Zustand B, und Positionen mit L+R-Kontrollsweep.
    aba_channels: tuple[str, ...] = ()
    b_extra_channels: tuple[str, ...] = ()
    lr_control_positions: tuple[str, ...] = ()
    a1_right_positions: tuple[str, ...] = ()
    start_notes: tuple[str, ...] = ()


BLOCKS: dict[int, BlockSpec] = {
    1: BlockSpec(
        1,
        False,
        "stopfen_ein",
        "20 Hz - 20.000 Hz",
        "KEF allein (2.0, Sub-Out aus, Saxx AUS), L und R einzeln, Stopfen drin",
    ),
    2: BlockSpec(
        2,
        True,
        "stopfen_ein",
        "15 Hz - 2.000 Hz (Rev. 33)",
        "A1/B/A2: A = KEF mit aktivem Hochpass, Saxx gemutet; B = KEF + Saxx aktiv; Stopfen drin",
        aba_channels=("L",),
        start_notes=(
            "Kanalkonfiguration (Rev. 49): A-B-A mit Testsignal nur auf L.",
            "Pegelfindung vor Block 2 an P01 mit L+R in B. Reihenspezifische Schutzgrenze und "
            "Reserve für offene Ports, andere Positionen und Messunsicherheit vorab prüfen. "
            "Bei fehlender Reserve die Reihe neu planen. Gleiche Ansteuerung für Block 2, "
            "Block 3 und Session 2 Teil b.",
        ),
    ),
    3: BlockSpec(
        3,
        True,
        "offen",
        "15 Hz - 2.000 Hz (Rev. 33)",
        "A1/B/A2 wie Block 2, Stopfen entfernt (nach einmaligem Stopfen-Ziehen), gleiche Kombination wie Block 2",
        aba_channels=("L",),
        b_extra_channels=("R",),
        lr_control_positions=("P01",),
        a1_right_positions=("P01",),
        start_notes=(
            "Rev. 52: an P01 zuerst A1_L und A1_R mit stummem Saxx. Erst danach Saxx fuer B zuschalten.",
            "Kanalkonfiguration (Rev. 49): A-B-A ueber L; Zustand B zusaetzlich ueber R (Mikrofon nicht "
            "bewegen); an P01 zusaetzlich der L+R-Kontrollsweep B_LR.",
            "Generatorpegel unveraendert aus der Pegelfindung von Block 2 (Rev. 49b). Jeder Sweep mit "
            "akustischer Timing-Referenz (linker Hochtoener).",
        ),
    ),
    4: BlockSpec(
        4,
        False,
        "offen",
        "20 Hz - 20.000 Hz",
        "KEF allein (2.0, Sub-Out aus, Saxx AUS), L und R einzeln, Stopfen entfernt",
    ),
}


def resolve_block(profile: SessionProfile, block: int) -> BlockSpec:
    """Liefert die Block-Vorgabe oder wirft `ValueError` (unbekannter Block
    oder Profil ohne Block-Plan; Bloecke sind nur fuer `wohnzimmer` definiert)."""
    if profile.name != "wohnzimmer":
        raise ValueError(f"--block ist nur fuer das Profil 'wohnzimmer' definiert (nicht {profile.name!r})")
    if block not in BLOCKS:
        raise ValueError(f"Unbekannter Block {block!r} (erwartet 1-4)")
    return BLOCKS[block]


# ---------------------------------------------------------------------------
# Mess-Plan & Benennung
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SessionStep:
    """Ein einzelner geplanter Schritt (eine erwartete neue REW-Messung)."""

    position_id: str
    channel: str | None
    aba_state: str | None  # "A1" | "B" | "A2" | None


def build_measurement_name(
    profile: SessionProfile,
    position_id: str,
    channel: str | None = None,
    aba_state: str | None = None,
) -> str:
    """Benennungsschema: `P01..P07`/`C01..C09` als Basis, `_L`/`_R`-Suffix
    für Einzelkanal-Messungen, `ABA_`-Präfix für die A-B-A-Folge (siehe
    raum_akustik.md Abschnitt 10 Punkt 19: 'Dateinamen getrennt halten')."""
    if profile.name == "session2b":
        control = position_id == "P01" and channel == "LR"
        if (position_id not in profile.position_ids or aba_state is not None
                or (channel not in profile.channels and not control)):
            raise ValueError("Session 2b: L/R an P01-P07, LR nur an P01, kein A-B-A")
        return f"S2_EQ_{channel}_{position_id}"
    if aba_state is not None:
        if not profile.supports_aba:
            raise ValueError(f"Profil {profile.name!r} unterstuetzt keine A-B-A-Folge")
        if aba_state not in ("A1", "B", "A2"):
            raise ValueError(f"Unbekannter A-B-A-Zustand {aba_state!r} (erwartet A1/B/A2)")
        if channel is not None:
            # Rev. 49: Kanal je A-B-A-Zustand; "LR" = L+R-Kontrollsweep (nur Zustand B).
            if channel != "LR" and channel not in profile.channels:
                raise ValueError(f"Kanal {channel!r} nicht in Profil {profile.name!r} vorgesehen")
            if channel == "LR" and aba_state != "B":
                raise ValueError("Der L+R-Kontrollsweep gibt es nur im Zustand B")
            return f"{profile.aba_prefix}{aba_state}_{channel}_{position_id}"
        return f"{profile.aba_prefix}{aba_state}_{position_id}"
    if channel is not None:
        if channel not in profile.channels:
            raise ValueError(f"Kanal {channel!r} nicht in Profil {profile.name!r} vorgesehen")
        return f"{position_id}_{channel}"
    return position_id


def aba_channel_hint(step: SessionStep) -> str | None:
    """Ansage zur Kanalkonfiguration eines A-B-A-Schritts (Rev. 49/49b)."""
    if step.aba_state is None or step.channel is None:
        return None
    if step.channel == "LR":
        return (
            "L+R-Kontrollsweep: Testsignal auf L UND R gleichzeitig, gleicher Generatorpegel wie B_L/B_R "
            "(Rev. 49b), Mikrofon nicht bewegen. Bei drohender Ueberschreitung der Schutzgrenze: Sweep abbrechen, NICHT separat absenken - "
            "L+R gilt dann als nicht bewertbar, im Notes-Feld vermerken (Rev. 49c). " + _TRIPEL_NEUVERSUCH
        )
    if step.channel == "R" and step.aba_state == "A1":
        return (
            "A1_R: Saxx weiter stumm, Testsignal nur auf R. Position, Generatorpegel, KEF-Einstellungen "
            "und linke Timing-Referenz wie bei A1_L beibehalten. Erst danach Saxx fuer B zuschalten."
        )
    if step.channel == "R":
        return "Testsignal nur auf R, Mikrofon seit B_L nicht bewegt, gleicher Generatorpegel."
    if step.aba_state == "A2" and step.position_id not in ("P01", "P04"):
        return (f"A2 an {step.position_id} regulär überspringen. Bei Drift oder zum Nachholen "
                f"mit stummem Saxx nur auf {step.channel} messen (Rev. 32).")
    sub = "Saxx aktiv" if step.aba_state == "B" else "Saxx stumm"
    return f"{sub}. Testsignal nur auf {step.channel}."


def build_plan(
    profile: SessionProfile, use_aba: bool, block_spec: BlockSpec | None = None
) -> list[SessionStep]:
    """Erzeugt die geordnete Liste erwarteter Schritte für eine volle
    Kampagne über alle Positionen des Profils.

    Mit `block_spec` und dessen `aba_channels` (Rev. 49) je Position:
    A1, B und A2 je A-B-A-Kanal, direkt nach B die `b_extra_channels`
    und an `lr_control_positions` der L+R-Kontrollsweep (Kanal "LR")."""
    if use_aba and not profile.supports_aba:
        raise ValueError(f"Profil {profile.name!r} unterstuetzt keine A-B-A-Folge")

    steps: list[SessionStep] = []
    for position_id in profile.position_ids:
        if not use_aba and not profile.channels:
            # Profil ohne Kanalliste: genau eine Messung je Position (Summe).
            steps.append(SessionStep(position_id, None, None))
        elif use_aba and block_spec is not None and block_spec.aba_channels:
            for ch in block_spec.aba_channels:
                steps.append(SessionStep(position_id, ch, "A1"))
                if ch == "L" and position_id in block_spec.a1_right_positions:
                    steps.append(SessionStep(position_id, "R", "A1"))
                steps.append(SessionStep(position_id, ch, "B"))
            for ch in block_spec.b_extra_channels:
                steps.append(SessionStep(position_id, ch, "B"))
            if position_id in block_spec.lr_control_positions:
                steps.append(SessionStep(position_id, "LR", "B"))
            for ch in block_spec.aba_channels:
                steps.append(SessionStep(position_id, ch, "A2"))
        elif use_aba:
            for state in ("A1", "B", "A2"):
                steps.append(SessionStep(position_id, None, state))
        else:
            for channel in profile.channels:
                steps.append(SessionStep(position_id, channel, None))
            if profile.name == "session2b" and position_id == "P01":
                steps.append(SessionStep(position_id, "LR", None))
    return steps


# ---------------------------------------------------------------------------
# Benutzer-Interaktion
# ---------------------------------------------------------------------------


class UserAction(str, Enum):
    CONFIRM = "confirm"
    REPEAT = "repeat"
    SKIP = "skip"
    QUIT = "quit"


_ACTION_KEYS: dict[str, UserAction] = {
    "": UserAction.CONFIRM,
    "r": UserAction.REPEAT,
    "s": UserAction.SKIP,
    "q": UserAction.QUIT,
}

PROMPT_TEXT = "[Enter]=bestaetigen  [r]=wiederholen  [s]=ueberspringen  [q]=Pause (speichern & beenden) > "


def parse_user_action(raw: str) -> UserAction | None:
    return _ACTION_KEYS.get(raw.strip().lower())


def prompt_user_action(input_fn: Callable[[str], str] = input, print_fn: Callable[[str], None] = print) -> UserAction:
    while True:
        raw = input_fn(PROMPT_TEXT)
        action = parse_user_action(raw)
        if action is not None:
            return action
        print_fn(f"Unbekannte Eingabe {raw!r} - bitte [Enter], r, s oder q verwenden.")


# ---------------------------------------------------------------------------
# ID-Erkennung (genau eine neue Messung)
# ---------------------------------------------------------------------------


@dataclass
class IdDetectionResult:
    new_measurements: list[RewMeasurementMeta]
    status: str  # "ok" | "none_found" | "multiple_found"


def detect_new_measurement(
    known_uuids: set[str], current: list[RewMeasurementMeta]
) -> IdDetectionResult:
    """Ordnet die genau eine neue Messung zu. Liefert eine Warnung (Status),
    falls 0 oder > 1 neue Messungen seit `known_uuids` erschienen sind -
    siehe Bauplan-Vorgabe und Risiko in rew_automatisierung_befunde.md
    Abschnitt 1b (Kanaltrennung nicht garantiert dokumentiert)."""
    new = [m for m in current if m.uuid not in known_uuids]
    if len(new) == 0:
        return IdDetectionResult(new, "none_found")
    if len(new) > 1:
        return IdDetectionResult(new, "multiple_found")
    return IdDetectionResult(new, "ok")


# ---------------------------------------------------------------------------
# Sofort-QC
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QcThresholds:
    """Arbeitshypothesen für die Sofort-QC (keine Messwerte, siehe Modul-
    Docstring). `aba_band_hz` folgt raum_akustik.md Abschnitt 15.5
    ('Drift-Check... Band 20-120 Hz')."""

    clip_margin_dbfs: float = 1.0
    min_pretrigger_snr_db: float = 20.0
    aba_drift_max_db: float = 1.0
    aba_band_hz: tuple[float, float] = (20.0, 120.0)
    pretrigger_fraction: float = 0.1  # Anteil der IR-Länge, der als Pre-Trigger gilt


@dataclass
class QcFinding:
    severity: str  # "ok" | "warning"
    check: str
    message: str

    def __str__(self) -> str:
        label = "OK" if self.severity == "ok" else "WARNUNG"
        return f"[{label}] {self.check}: {self.message}"


def check_ir_windows(windows: dict[str, Any]) -> QcFinding:
    """REW-Fensterung der Messung (dekodiert von `ReadOnlyRewClient.get_ir_windows`).

    REW berechnet den Frequenzgang aus der gefensterten IR; mit FDW/MTW
    waere er bereits frequenzabhaengig gefenstert und `import-rew` bricht ab
    (Allow-List, PR #38). Hier nur Warnung, damit der Fehler sofort beim
    Messen auffaellt statt erst beim Import. Nur das belegte `false` ist OK.
    """
    if windows.get("add_fdw") is False and windows.get("add_mtw") is False:
        return QcFinding("ok", "ir_windows", "FDW und MTW in REW aus")
    return QcFinding(
        "warning",
        "ir_windows",
        f"REW-Fensterung zum Messzeitpunkt FDW={windows.get('add_fdw')!r}, MTW={windows.get('add_mtw')!r} - "
        "in REW FDW/MTW ausschalten; import-rew prueft beim Import erneut und bricht ab, falls noch aktiv",
    )


# REW-Text `timingReference` der Impulsantwort. Belegt NUR fuer die deutsche
# REW-Oberflaeche (timing-probe, 29.11.2026, REW 5.40 beta 135): usedTimingRef
# true <-> "Akustische Referenz", false <-> "Keine Timing-Referenz". Der Text
# der englischen Oberflaeche ist nicht belegt und wird deshalb nie als OK
# gewertet, sondern zur Kontrolle ausgegeben.
TIMING_REF_ACOUSTIC_TEXTS: tuple[str, ...] = ("akustische referenz",)
TIMING_REF_NONE_TEXTS: tuple[str, ...] = ("keine timing-referenz",)


def classify_timing_reference(text: Any) -> str:
    """'acoustic' | 'none' | 'unknown' (nur belegte Texte werden eingeordnet)."""
    if not isinstance(text, str):
        return "unknown"
    norm = text.strip().casefold()
    if norm in TIMING_REF_ACOUSTIC_TEXTS:
        return "acoustic"
    if norm in TIMING_REF_NONE_TEXTS:
        return "none"
    return "unknown"


def check_timing_reference(text: Any) -> QcFinding:
    """Sofort-Hinweis zur Acoustic Timing Reference einer Messung. Aendert den
    Timing-QC-Status der Session NICHT (der bleibt ohne Nachweis INCONCLUSIVE)."""
    kind = classify_timing_reference(text)
    if kind == "acoustic":
        return QcFinding("ok", "timing_reference", f"REW meldet {text!r}")
    if kind == "none":
        return QcFinding(
            "warning",
            "timing_reference",
            f"REW meldet {text!r} - Acoustic Timing Reference (linker Hochtoener) und "
            "'Adjust clock with acoustic ref' aktivieren, Messung wiederholen",
        )
    if text is None:
        return QcFinding(
            "warning",
            "timing_reference",
            "REW liefert keinen timingReference-Wert - in REW pruefen, ob die Acoustic Timing Reference aktiv war",
        )
    return QcFinding(
        "warning",
        "timing_reference",
        f"REW-Text {text!r} nicht belegt (nur die deutsche Oberflaeche ist belegt) - "
        "in REW pruefen, ob die Acoustic Timing Reference aktiv war",
    )


def _valid_ir_samples(ir_response: dict[str, Any]) -> np.ndarray:
    samples = np.asarray(ir_response["samples"], dtype=np.float64)
    if samples.size == 0:
        raise ValueError("Impulsantwort ist leer")
    if not np.all(np.isfinite(samples)):
        raise ValueError("Impulsantwort enthaelt NaN/Inf")
    if not np.any(samples):
        raise ValueError("Impulsantwort ist komplett 0")
    return samples


def ir_peak_time_s(ir_response: dict[str, Any]) -> float:
    """Zeit des Betragsmaximums der REW-IR relativ zu t=0 (Sekunden)."""
    samples = _valid_ir_samples(ir_response)
    dt = float(ir_response["sample_interval_s"])
    start = require_finite_number(ir_response.get("start_time_s"), "start_time_s")
    return start + int(np.argmax(np.abs(samples))) * dt


# Fenster um den Peak fuer den Laufzeitvergleich (Arbeitswert): Direktschall
# plus fruehe Anteile; spaete Raumanteile tragen zur Zeitlage nichts bei.
STABILITY_WINDOW_S = 0.02


def relative_delay_s(reference: dict[str, Any], other: dict[str, Any]) -> float:
    """Zeitversatz der IR `other` gegenueber `reference` (Sekunden, positiv =
    spaeter), per Kreuzkorrelation der Fenster um den jeweiligen Peak.

    Robuster als der Vergleich der argmax-Zeiten: springt das Maximum
    zwischen fast gleich hohen Keulen (z. B. Hoch-/Tieftoeneranteil), bleibt
    die Kreuzkorrelation bei der tatsaechlichen Verschiebung der ganzen
    Wellenform."""
    a = _valid_ir_samples(reference)
    b = _valid_ir_samples(other)
    dt_a = float(reference["sample_interval_s"])
    dt_b = float(other["sample_interval_s"])
    if not np.isclose(dt_a, dt_b, rtol=1e-9, atol=0.0):
        raise ValueError("Impulsantworten mit unterschiedlichem Sample-Abstand")
    half = max(int(round(STABILITY_WINDOW_S / dt_a)), 1)
    pa, pb = int(np.argmax(np.abs(a))), int(np.argmax(np.abs(b)))
    a0, b0 = max(pa - half, 0), max(pb - half, 0)
    seg_a, seg_b = a[a0 : pa + half], b[b0 : pb + half]
    n = seg_a.size + seg_b.size - 1
    nfft = 1 << (n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(seg_b, nfft) * np.conj(np.fft.rfft(seg_a, nfft)), nfft)
    corr = np.concatenate([corr[-(seg_a.size - 1) :], corr[: seg_b.size]]) if seg_a.size > 1 else corr[: seg_b.size]
    lag = int(np.argmax(corr)) - (seg_a.size - 1)
    # seg_b[i] ~ seg_a[i - lag]: Ereignis bei Index j in a liegt in b bei j + lag + (a0 - b0).
    t_a = require_finite_number(reference.get("start_time_s"), "start_time_s") + a0 * dt_a
    t_b = require_finite_number(other.get("start_time_s"), "start_time_s") + b0 * dt_b
    return (t_b - t_a) + lag * dt_a


# Stabilitaetstest (Startanleitung Abschnitt 5, 01.12.2026): Arbeitswerte.
STABILITY_SWEEPS = 3
STABILITY_MAX_SPREAD_S = 1e-4

_DEFAULT_OUTPUT_HINT = (
    "Windows: Dolby Atmos / raeumlicher Sound / Audioverbesserungen auf jedem Geraet AUS; "
    "in REW den Ausgang mit 'EXCL:' waehlen (nicht bei Bluetooth)."
)

START_CHECKLIST: tuple[str, ...] = (
    "Schutzgrenze der Messreihe vorab pruefen (SPL am Mikrofon und Clipping-Abbruch).",
    _DEFAULT_OUTPUT_HINT,
    "UMIK-1-Mikrofonpegel in Windows 100 % (alte Messungen liefen mit 52 %).",
    "UMIK-1 direkt am PC-USB-Port, kein Hub, keine Verlaengerung.",
    "REW: Kalibrierdatei passend zu Mikrofon und Ausrichtung prüfen.",
    "REW: Acoustic Timing Reference auf linken Hochtoener + 'Adjust clock with acoustic ref'.",
    "REW: kein FDW/MTW im IR-Fenster.",
    "Stabilitaetstest vorher gemacht? (Option --stabilitaetstest, Starter Option 8)",
    "Zeitbasis-Test (PFLICHT seit raum_akustik Rev. 36, direkt nach Block 1): 10 Sweeps P01-P08-P01 direkt "
    "in REW, als 'Zeitbasis-Test.mdat' gespeichert; Ablauf: Startanleitung, Kontrollinstanz "
    "ZEITBASIS_TEST_SPEZIFIKATION.md",
    "Koordinaten (cm) aller Positionen und der Mitte beider Hochtoener sowie Raumtemperatur notiert "
    "(raum_akustik.md 16.7).",
    "Provenienz: Distortion figures, Eingangs-Polynom und Ausgangs-Polynom speichert die Session selbst; von Hand "
    "notieren nur den Schalter 'Distortion Compensation' an/aus (in der API nicht belegt, neutrales "
    "Polynom heisst nicht 'aus'); REW waehrend der Sitzung nicht aktualisieren (die Versionsnummer "
    "speichert die Session selbst).",
    "Nach dem ersten Sweep REW-'Signal to noise' ablesen. Unter 40 dB Stoerquellen und Signalweg pruefen. "
    "Sweep-Laenge der Reihe beibehalten. Repetitions koennen bei USB-Mikro gesperrt sein.",
)


def record_rew_version(manifest: Any, client: Any, print_fn: Callable[[str], None] = print) -> str | None:
    """Liest die REW-/API-Version (GET /version), gibt sie aus und haengt sie
    an `manifest.rew_versions` an, wenn sie sich gegenueber dem letzten Eintrag
    geaendert hat (z. B. REW-Update zwischen zwei Teilen einer Session).
    Nicht abrufbar: nur ein Hinweis, die Session laeuft weiter."""
    get_version = getattr(client, "get_version", None)
    if not callable(get_version):
        print_fn("Hinweis: REW-Version nicht abrufbar (Client ohne get_version) - bitte von Hand notieren (Help -> About).")
        return None
    try:
        version = get_version()
    except (RewApiError, OSError, ValueError) as exc:
        print_fn(f"Hinweis: REW-Version nicht abrufbar ({exc}) - bitte von Hand notieren (Help -> About).")
        return None
    if not isinstance(version, str) or not version.strip():
        print_fn("Hinweis: REW-Version nicht abrufbar - bitte von Hand notieren (Help -> About).")
        return None
    version = version.strip()
    previous = manifest.rew_versions[-1]["version"] if manifest.rew_versions else None
    if previous is not None and previous != version:
        print_fn(
            f"WARNUNG: REW-Version hat sich geaendert ({previous} -> {version}). "
            "Messungen vor und nach dem Wechsel sind nur eingeschraenkt vergleichbar."
        )
    if previous != version:
        manifest.rew_versions.append({"version": version, "seen_at": _now_iso()})
    print_fn(f"REW-Version: {version} (im Manifest gespeichert)")
    return version


def record_rew_settings(manifest: Any, client: Any, print_fn: Callable[[str], None] = print) -> dict[str, Any] | None:
    """Liest die verzerrungsrelevanten REW-Einstellungen (Figures, Eingangs-/
    Ausgangspolynom; nur GET) und haengt sie an `manifest.rew_settings` an,
    wenn sie sich gegenueber dem letzten Eintrag geaendert haben. Nur Ablage,
    keine Bewertung. Nicht abrufbar: Hinweis, die Session laeuft weiter;
    einzelne fehlende Endpunkte stehen als `null` im Eintrag."""
    getter = getattr(client, "get_distortion_settings", None)
    if not callable(getter):
        print_fn("Hinweis: REW-Verzerrungseinstellungen nicht abrufbar (Client ohne get_distortion_settings) - bitte von Hand notieren.")
        return None
    try:
        settings = getter()
    except (RewApiError, OSError, ValueError) as exc:
        print_fn(f"Hinweis: REW-Verzerrungseinstellungen nicht abrufbar ({exc}) - bitte von Hand notieren.")
        return None
    keys = ("figures", "input_polynomial", "output_polynomial")
    if not isinstance(settings, dict) or set(settings) != set(keys) or all(settings[k] is None for k in keys):
        print_fn("Hinweis: REW-Verzerrungseinstellungen nicht abrufbar - bitte von Hand notieren.")
        return None
    missing = [k for k in keys if settings[k] is None]
    if missing:
        print_fn(f"Hinweis: nicht abrufbar: {', '.join(missing)} - bitte von Hand notieren.")
    previous = manifest.rew_settings[-1]["settings"] if manifest.rew_settings else None
    # Vergleich nur ueber Bloecke, die jetzt UND zuvor abrufbar waren: ein einmaliger
    # Teilausfall (null) ist keine Einstellungsaenderung und erzeugt weder Warnung
    # noch Eintrag. Ein vorher fehlender, jetzt abrufbarer Block wird still ergaenzt.
    changed = previous is not None and any(
        previous[k] is not None and settings[k] is not None and previous[k] != settings[k] for k in keys
    )
    gained = previous is not None and any(previous[k] is None and settings[k] is not None for k in keys)
    if changed:
        print_fn(
            "WARNUNG: REW-Verzerrungseinstellungen haben sich geaendert. "
            "Verzerrungsdaten vor und nach dem Wechsel sind nur eingeschraenkt vergleichbar."
        )
    if previous is None or changed or gained:
        manifest.rew_settings.append({"settings": settings, "seen_at": _now_iso()})
    print_fn("REW-Verzerrungseinstellungen im Manifest gespeichert.")
    return settings


# Provenienzfelder aus dem REW-MeasurementSummary (Stand nach dem Sweep). Belegt am
# echten REW 5.40 Beta 154, 07.12.2026. Achtung: die Felder heissen `micCalPath` /
# `soundcardCalPath`, nicht `micCalFilePath` wie in den Beta-135-Release-Notes.
# Die Kalibrierpfade stehen seit Beta 132 nicht mehr in der .mdat - nur hier.
PROVENANCE_SUMMARY_KEYS = (
    "rewVersion", "sampleRate", "timingReference", "timingOffset", "delay",
    "micCalPath", "soundcardCalPath", "splOffsetdB", "clockAdjustmentPPM",
    "signalToNoisedB", "containingFileName", "containingFilePath",
)

# Bloecke, deren Aenderung zwischen zwei Messungen gemeldet wird (Vergleichbarkeit).
_CHAIN_COMPARE_KEYS = (
    "driver", "sample_rate", "java_input_device", "java_output_device", "java_input_channel",
    "java_output_channel", "java_ref", "asio_device", "asio_input", "asio_output", "asio_ref_input",
    "input_cal", "output_cal", "sweep", "level", "timing_reference", "timing_offset",
    # Schutz-Einstellungen bewusst nicht: sie aendern die Messdaten nicht (stehen aber je Messung im Manifest).
    "sweep_repetitions", "timing_tzero_without_reference",
    "timing_loopback_cal_merge", "timing_acoustic_trim", "timing_wired_trim",
)


# REW meldet beim Java-Treiber nur diesen Namen, wenn das Windows-Standardgeraet genutzt wird.
_DEFAULT_DEVICE_NAMES = frozenset({"Standardgerät", "Default Device", "Default"})


def read_rew_chain(client: Any, print_fn: Callable[[str], None] = print,
                   *, start: bool = False) -> dict[str, Any] | None:
    """Liest die Messkette (Geraete, Kanaele, Samplerate, Kalibrierung, Sweep,
    Pegel, Timing, Schutz; nur GET). Nicht abrufbar: Hinweis, kein Abbruch."""
    getter = getattr(client, "get_chain_settings", None)
    if not callable(getter):
        return None
    try:
        chain = getter(active_only=True, start=start) if isinstance(client, ReadOnlyRewClient) else getter()
    except (RewApiError, OSError, ValueError) as exc:
        print_fn(f"Hinweis: REW-Messkette nicht abrufbar ({exc}) - bitte von Hand notieren.")
        return None
    if not isinstance(chain, dict) or all(v is None for v in chain.values()):
        print_fn("Hinweis: REW-Messkette nicht abrufbar - bitte von Hand notieren.")
        return None
    return chain


def extract_rew_provenance(raw: Any) -> dict[str, Any] | None:
    """Provenienzfelder aus dem MeasurementSummary; fehlende Felder bleiben weg."""
    if not isinstance(raw, dict):
        return None
    picked = {k: raw[k] for k in PROVENANCE_SUMMARY_KEYS if k in raw}
    return picked or None


def chain_changes(previous: dict[str, Any] | None, current: dict[str, Any] | None) -> list[str]:
    """Bloecke, die sich gegenueber der vorigen Messung geaendert haben. Nur Bloecke,
    die beide Male abrufbar waren (ein Teilausfall ist keine Aenderung)."""
    if not previous or not current:
        return []
    return [
        k for k in _CHAIN_COMPARE_KEYS
        if previous.get(k) is not None and current.get(k) is not None and previous[k] != current[k]
    ]


# #147: Welche Messketten-Angaben fuer einen belegten Zustand vorliegen MUESSEN. Fehlt
# eine davon (Abruf gescheitert oder leer), ist der Zustand nicht belegt - das zaehlt nie
# als Uebereinstimmung. Treiberabhaengige Felder des jeweils anderen Treibers sind
# "nicht anwendbar" (REW liefert dort HTTP 400), keine fehlende Angabe.
CHAIN_REQUIRED_KEYS: tuple[str, ...] = ("driver", "sample_rate", "input_cal", "sweep", "level", "timing_reference")
_CHAIN_DRIVER_KEYS: dict[str, tuple[str, ...]] = {
    "JAVA": ("java_input_device", "java_output_device", "java_input_channel", "java_output_channel", "java_ref"),
    "ASIO": ("asio_device", "asio_input", "asio_output"),
}
_CHAIN_DRIVER_OPTIONAL: dict[str, tuple[str, ...]] = {"ASIO": ("asio_ref_input",)}


def _chain_driver(chain: dict[str, Any]) -> str | None:
    value = chain.get("driver")
    if isinstance(value, dict):
        value = value.get("driver")
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


# #147/#278: Die Referenz bleibt links, auch wenn REW für den nächsten
# Sweep auf R oder L+R umgestellt wird. Nur diese vier Felder müssen für
# den späteren Rollennachweis zusätzlich VOR dem Sweep ins Manifest.
_JAVA_ROLE_KEYS = ("driver", "java_output_channel", "java_ref", "timing_reference")
_JAVA_OUTPUT = {"L": "L", "R": "R", "LR": "L+R"}


def java_channel_error(chain: dict[str, Any] | None, channel: str | None) -> str | None:
    """Prüft die Einstellung. Ob der Lautsprecher wirklich spielt, bleibt offen."""
    expected = _JAVA_OUTPUT.get(channel) if isinstance(channel, str) else None
    if not expected:
        return "Kein eindeutiger Sollkanal im Messplan."
    if not isinstance(chain, dict):
        return "REW-Messkette nicht abrufbar."
    failed = chain.get("nicht_abrufbar", [])
    if not isinstance(failed, list) or any(k in failed for k in _JAVA_ROLE_KEYS):
        return "Treiber, Ausgang oder Timing-Referenz nicht abrufbar."
    if chain.get("driver") != {"driver": "Java"}:
        return "Java-Treiber nicht belegt."
    if chain.get("java_output_channel") != {"channel": expected}:
        return f"REW > Messen: Ausgang {expected} wählen."
    if chain.get("timing_reference") != "Acoustic" or chain.get("java_ref") != {"channel": "L"}:
        return "REW > Messen: akustische Timing-Referenz links wählen."
    return None


def java_role_error(before: dict[str, Any] | None, after: dict[str, Any] | None,
                    channel: str | None) -> str | None:
    """Beide Zeitpunkte unabhängig gegen den geplanten Kanal prüfen."""
    for when, chain in (("vor", before), ("nach", after)):
        error = java_channel_error(chain, channel)
        if error:
            return f"Kanalnachweis {when} dem Sweep fehlt. {error}"
    return None


def chain_field_status(chain: dict[str, Any] | None) -> dict[str, list[str]]:
    """Ordnet die verglichenen Messketten-Felder ein (#147):
    `fehlend` = erwartet, aber nicht belegt (sperrt), `nicht_anwendbar` = gehoert zum
    anderen Treiber, `ungeprueft` = optionale Angabe nicht abrufbar (wird genannt, sperrt
    nicht). Ohne Kette ist alles Erwartete fehlend."""
    if not isinstance(chain, dict):
        return {"fehlend": list(CHAIN_REQUIRED_KEYS), "nicht_anwendbar": [], "ungeprueft": []}
    unavailable = chain.get("nicht_abrufbar") or []
    if not isinstance(unavailable, list) or not all(isinstance(k, str) for k in unavailable):
        return {"fehlend": ["nicht_abrufbar"], "nicht_anwendbar": [], "ungeprueft": []}
    failed = set(unavailable)

    def present(key: str) -> bool:
        value = chain.get(key)
        return value not in (None, "", {}, []) and key not in failed

    driver = _chain_driver(chain) if present("driver") else None
    required = list(CHAIN_REQUIRED_KEYS) + list(_CHAIN_DRIVER_KEYS.get(driver or "", ()))
    if driver in _CHAIN_DRIVER_KEYS:
        own = set(_CHAIN_DRIVER_KEYS[driver]) | set(_CHAIN_DRIVER_OPTIONAL.get(driver, ()))
        other = {k for keys in (*_CHAIN_DRIVER_KEYS.values(), *_CHAIN_DRIVER_OPTIONAL.values()) for k in keys}
        not_applicable = sorted(other - own)
    else:
        not_applicable = []
    return {
        "fehlend": [k for k in required if not present(k)],
        "nicht_anwendbar": not_applicable,
        "ungeprueft": [
            k for k in _CHAIN_COMPARE_KEYS if k not in required and k not in not_applicable and not present(k)
        ],
    }


def _short(value: Any) -> str:
    if isinstance(value, dict):
        if set(value) == {"value", "unit"}:
            return f"{value['value']:g} {value['unit']}" if isinstance(value["value"], (int, float)) else str(value["value"])
        if len(value) == 1:
            return str(next(iter(value.values())))
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "nicht abrufbar" if value is None else str(value)


def _cal_name(path: Any) -> str:
    """Nur der Dateiname: die Notes landen in der .mdat, volle Pfade bleiben im Manifest."""
    if not isinstance(path, str) or not path.strip():
        return "keine"
    return re.split(r"[\\/]", path.strip())[-1]


def chain_notes_lines(chain: dict[str, Any] | None, provenance: dict[str, Any] | None) -> list[str]:
    """Kompakte Messketten-Zeilen fuer die REW-Notes (damit sie in der .mdat stehen)."""
    if not chain and not provenance:
        return ["Messkette: nicht abrufbar - von Hand notieren"]
    lines = ["Messkette (REW-API):"]
    if chain:
        driver = _short(chain.get("driver"))
        lines.append(f"  Treiber: {driver}, Samplerate: {_short(chain.get('sample_rate'))}")
        if driver.strip().upper() == "ASIO":
            lines.append(
                f"  ASIO: {_short(chain.get('asio_device'))}, Eingang {_short(chain.get('asio_input'))}, "
                f"Ausgang {_short(chain.get('asio_output'))}, Ref {_short(chain.get('asio_ref_input'))}"
            )
        else:
            lines.append(
                f"  Eingang: {_short(chain.get('java_input_device'))} Kanal {_short(chain.get('java_input_channel'))}; "
                f"Ausgang: {_short(chain.get('java_output_device'))} Kanal {_short(chain.get('java_output_channel'))}"
            )
            if chain.get("java_ref") is not None:
                lines.append(f"  Referenzkanal: {_short(chain['java_ref'])}")
            if any(_short(chain.get(k)) in _DEFAULT_DEVICE_NAMES for k in ("java_input_device", "java_output_device")):
                lines.append("  HINWEIS: Windows-Standardgeraet gewaehlt - echtes Geraet ist nicht dokumentiert, in REW explizit waehlen")
        sweep = chain.get("sweep")
        if isinstance(sweep, dict) and all(k in sweep for k in ("startFrequency", "endFrequency", "length")):
            lines.append(
                f"  Sweep: {sweep.get('startFrequency')}-{sweep.get('endFrequency')} Hz, Laenge {sweep.get('length')}, "
                f"Pegel {_short(chain.get('level'))}"
            )
        else:
            lines.append(f"  Sweep: {_short(sweep)}, Pegel {_short(chain.get('level'))}")
        lines.append(
            f"  Timing-Referenz (Einstellung): {_short(chain.get('timing_reference'))}, "
            f"Offset {_short(chain.get('timing_offset'))}"
        )
        if chain.get("sweep_repetitions") is not None or chain.get("timing_tzero_without_reference") is not None:
            lines.append(
                f"  Wiederholungen: {_short(chain.get('sweep_repetitions'))}, "
                f"t=0 ohne Referenz: {_short(chain.get('timing_tzero_without_reference'))}"
            )
        prot = chain.get("measure_protection")
        if isinstance(prot, dict):
            abort = prot.get("splLimitAbort")
            state = "unbekannt" if not isinstance(abort, bool) else ("an" if abort else "AUS")
            limit = prot.get("dBSPLLimit")
            limit_text = f"{limit} dB" if isinstance(limit, (int, float)) and not isinstance(limit, bool) else "Grenze unbekannt"
            lines.append(f"  SPL-Schutz Messung: {state}, {limit_text}")
    if provenance:
        lines.append(
            f"  Mic-Kal: {_cal_name(provenance.get('micCalPath'))}, "
            f"Soundkarten-Kal: {_cal_name(provenance.get('soundcardCalPath'))}"
        )
        if "timingReference" in provenance:
            lines.append(f"  Timing-Referenz (Messung): {provenance['timingReference']}")
    return lines


def print_start_checklist(
    print_fn: Callable[[str], None] = print, items: tuple[str, ...] | None = None
) -> None:
    if items:
        print_fn("Checkliste vor dem ersten Sweep:")
    else:
        print_fn("Checkliste vor dem ersten Sweep (Startanleitung Abschnitt 5):")
    for item in items or START_CHECKLIST:
        print_fn(f"  [ ] {item}")


@dataclass
class StabilityResult:
    status: str  # "ok" | "warning" | "nicht_beurteilbar" | "abgebrochen"
    peak_times_s: list[float]
    timing_texts: list[Any]
    message: str
    signal_to_noise_db: list[float | None] = field(default_factory=list)


def evaluate_stability(
    peak_times_s: list[float],
    timing_texts: list[Any],
    confirmed_acoustic: list[bool],
    max_spread_s: float = STABILITY_MAX_SPREAD_S,
) -> StabilityResult:
    """Bewertet die Streuung der Zeitlagen (Sekunden, z. B. `relative_delay_s`
    gegenueber der ersten Messung) mehrerer Wiederholmessungen.

    Ohne Timing-Referenz setzt REW t=0 jeder Messung auf den Peak - die
    Streuung waere dann trivial 0. Deshalb wird nur bewertet, wenn jede
    Messung laut REW-Text (belegt) oder Nutzerbestaetigung mit akustischer
    Referenz lief."""
    if len(peak_times_s) < 2:
        return StabilityResult("nicht_beurteilbar", peak_times_s, timing_texts, "zu wenige Messungen")
    if len(confirmed_acoustic) != len(peak_times_s) or not all(confirmed_acoustic):
        return StabilityResult(
            "nicht_beurteilbar",
            peak_times_s,
            timing_texts,
            "nicht jede Messung lief nachweislich mit Acoustic Timing Reference - "
            "ohne Referenz ist die Streuung immer 0 und sagt nichts aus",
        )
    if not all(np.isfinite(peak_times_s)):
        return StabilityResult("nicht_beurteilbar", peak_times_s, timing_texts, "Zeitlage nicht bestimmbar")
    spread = max(peak_times_s) - min(peak_times_s)
    if spread < max_spread_s:
        return StabilityResult(
            "ok", peak_times_s, timing_texts, f"Streuung {spread * 1e3:.3f} ms < {max_spread_s * 1e3:.1f} ms"
        )
    return StabilityResult(
        "warning",
        peak_times_s,
        timing_texts,
        f"Streuung {spread * 1e3:.3f} ms >= {max_spread_s * 1e3:.1f} ms - anderen USB-Port direkt am PC "
        "(kein Hub/Verlaengerung) nehmen und Test wiederholen",
    )


def run_stability_test(
    client: Any,
    *,
    sweeps: int = STABILITY_SWEEPS,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> StabilityResult:
    """Gefuehrter Stabilitaetstest der Timing-Referenz: N Sweeps an P01_L
    direkt in REW, Mikrofon unberuehrt. Zeitlage je Sweep per Kreuzkorrelation
    gegen den ersten Sweep (`relative_delay_s`). Schreibt kein Manifest; die
    Testmessungen muessen danach in REW geloescht werden (API ist GET-only)."""

    snr: list[float | None] = []

    def finish(result: StabilityResult) -> StabilityResult:
        result.signal_to_noise_db = snr
        label = {
            "ok": "OK",
            "warning": "WARNUNG",
            "nicht_beurteilbar": "NICHT BEURTEILBAR",
            "abgebrochen": "ABGEBROCHEN",
        }.get(result.status, result.status)
        print_fn(f"Stabilitaetstest: {label} - {result.message}")
        print_fn("Danach die Testmessungen in REW loeschen (sie gehoeren nicht zur Messung).")
        return result

    def ask(prompt: str) -> str | None:
        try:
            return input_fn(prompt)
        except (EOFError, KeyboardInterrupt):
            return None

    print_fn(
        f"Stabilitaetstest: Mikrofon an P01, {sweeps}x hintereinander P01_L in REW messen "
        "(mit Acoustic Timing Reference), Mikrofon nicht beruehren."
    )
    try:
        known = {m.uuid for m in client.list_measurements()}
    except RewApiError as exc:
        return finish(StabilityResult("abgebrochen", [], [], f"REW-API nicht erreichbar ({exc})"))
    irs: list[dict[str, Any]] = []
    delays: list[float] = []
    texts: list[Any] = []
    confirmed: list[bool] = []
    while len(irs) < sweeps:
        answer = ask(f"Sweep {len(irs) + 1}/{sweeps} in REW fertig? [Enter = ja, q = Abbruch] ")
        if answer is None or answer.strip().lower() == "q":
            return finish(StabilityResult("abgebrochen", delays, texts, "vom Nutzer abgebrochen"))
        try:
            current = client.list_measurements()
        except RewApiError as exc:
            print_fn(f"WARNUNG: REW-API nicht erreichbar ({exc}) - bitte erneut bestaetigen.")
            continue
        detection = detect_new_measurement(known, current)
        known = {m.uuid for m in current}
        if detection.status != "ok":
            print_fn(
                "WARNUNG: keine eindeutige neue Messung erkannt "
                f"({detection.status}) - Sweep wiederholen und erneut bestaetigen."
            )
            continue
        try:
            ir = client.get_impulse_response(detection.new_measurements[0].uuid)
            delay = relative_delay_s(irs[0], ir) if irs else 0.0
        except (RewApiError, KeyError, TypeError, ValueError) as exc:
            print_fn(f"WARNUNG: Impulsantwort nicht verwertbar ({exc}) - Sweep wiederholen.")
            continue
        text = ir.get("timing_reference")
        print_fn(str(check_timing_reference(text)))
        kind = classify_timing_reference(text)
        if kind == "none":
            return finish(
                StabilityResult(
                    "nicht_beurteilbar",
                    delays,
                    texts + [text],
                    "Messung ohne Timing-Referenz - in REW Acoustic Timing Reference aktivieren und Test neu starten",
                )
            )
        if kind == "unknown":
            answer = ask("Zeigt REW bei dieser Messung die akustische Timing-Referenz? [j/n] ")
            is_acoustic = answer is not None and answer.strip().lower() in ("j", "ja", "y", "yes")
        else:
            is_acoustic = True
        raw = getattr(detection.new_measurements[0], "raw", None)
        value: object = raw.get("signalToNoisedB") if isinstance(raw, dict) else None
        snr.append(value if isinstance(value, (int, float)) and not isinstance(value, bool)
                   and math.isfinite(value) else None)
        irs.append(ir)
        delays.append(delay)
        texts.append(text)
        confirmed.append(is_acoustic)
        print_fn(f"Zeitlage gegenueber Sweep 1: {delay * 1e3:+.3f} ms")
    return finish(evaluate_stability(delays, texts, confirmed))


# Sicherheitsabstand vor t=0 der REW-IR fuer das Pre-Trigger-Rauschsegment
# (Arbeitswert): Klirrprodukte eines Sweeps erscheinen kurz vor t=0.
PRETRIGGER_GUARD_S = 0.1


def check_clipping(ir_samples: np.ndarray, thresholds: QcThresholds) -> QcFinding:
    """Derzeit im Ablauf ungenutzt: die REW-API liefert die IR peak-normiert
    (am echten REW V5.20.13 belegt, offener Punkt 21), daher meldet die
    guided session Clipping als nicht pruefbar. Bleibt fuer nicht normierte
    Quellen erhalten.

    Peak-Pruefung. Setzt voraus, dass die IR-Samples auf +-1.0 normiert
    sind ("dBFS"); diese Annahme ist laut raum_akustik.md Abschnitt 15.6
    (offener Punkt 21) fuer die echte REW-Export-Kette NICHT verifiziert -
    bis zur Verifikation ist das Ergebnis ein relativer Arbeitswert, keine
    belastbare Pegelangabe."""
    samples = np.asarray(ir_samples, dtype=np.float64)
    if samples.size == 0:
        return QcFinding("warning", "clipping", "Impulsantwort ist leer - Pruefung nicht moeglich")
    peak = float(np.max(np.abs(samples)))
    if peak <= 0.0:
        return QcFinding("warning", "clipping", "Peak-Amplitude ist 0 - Signal fehlt vermutlich")
    peak_dbfs = 20.0 * np.log10(peak)
    if peak_dbfs >= -thresholds.clip_margin_dbfs:
        return QcFinding(
            "warning",
            "clipping",
            f"Peak bei {peak_dbfs:.1f} dBFS, naeher als {thresholds.clip_margin_dbfs} dB an "
            "Vollausschlag - Wiederholung mit reduziertem Pegel empfohlen",
        )
    return QcFinding("ok", "clipping", f"Peak bei {peak_dbfs:.1f} dBFS, kein Clipping-Verdacht")


def check_pretrigger_noise(
    ir_samples: np.ndarray, thresholds: QcThresholds, pretrigger_end: int | None = None
) -> QcFinding:
    """SNR zwischen Pre-Trigger-Segment (Rauschboden) und Peak (Messregel 5:
    'Stoergeraeusche beachten, verrauschte Messungen wiederholen').

    `pretrigger_end` (optional) begrenzt das Pre-Trigger-Segment zusaetzlich
    hart auf Samples vor diesem Index (z. B. t=0 der REW-IR abzueglich
    Sicherheitsabstand), damit der Peak nie im Rauschsegment liegt."""
    samples = np.asarray(ir_samples, dtype=np.float64)
    pretrigger_n = int(samples.size * thresholds.pretrigger_fraction)
    if pretrigger_end is not None:
        pretrigger_n = min(pretrigger_n, max(int(pretrigger_end), 0))
    if samples.size < 4 or pretrigger_n < 2:
        return QcFinding("warning", "noise_floor", "zu wenige Samples fuer Pre-Trigger-Rauschanalyse")
    pre = samples[:pretrigger_n]
    peak = float(np.max(np.abs(samples)))
    noise_rms = float(np.sqrt(np.mean(pre**2)))
    if peak <= 0.0 or noise_rms <= 0.0:
        # Ein exakt stiller Vorlauf ist bei einer echten Messung nicht plausibel
        # (abgeschnitten oder Null-Signal): SNR unpruefbar ist kein OK.
        return QcFinding(
            "warning", "noise_floor", "Rauschboden exakt 0 (Vorlauf fehlt oder Null-Signal) - SNR nicht pruefbar"
        )
    snr_db = 20.0 * np.log10(peak / noise_rms)
    if not np.isfinite(snr_db):
        return QcFinding("warning", "noise_floor", "SNR nicht endlich - Rauschabstand nicht pruefbar")
    if snr_db < thresholds.min_pretrigger_snr_db:
        return QcFinding(
            "warning",
            "noise_floor",
            f"SNR {snr_db:.1f} dB unter Schwelle {thresholds.min_pretrigger_snr_db} dB - "
            "Stoergeraeusche wahrscheinlich, Wiederholung empfohlen",
        )
    return QcFinding("ok", "noise_floor", f"SNR {snr_db:.1f} dB, kein Rausch-Verdacht")


def check_aba_drift(
    a1_spl_db: np.ndarray,
    a2_spl_db: np.ndarray,
    freqs_hz: np.ndarray,
    thresholds: QcThresholds,
) -> QcFinding:
    """|A2 - A1| im Band `thresholds.aba_band_hz` (raum_akustik.md Abschnitt
    15.5, 'Drift-Check'). Erwartet identisches Frequenzraster fuer A1/A2 -
    eine Interpolation auf ein gemeinsames Raster ist Aufgabe von `grid.py`,
    nicht dieser QC-Pruefung."""
    a1 = np.asarray(a1_spl_db, dtype=np.float64)
    a2 = np.asarray(a2_spl_db, dtype=np.float64)
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    if a1.shape != freqs.shape or a2.shape != freqs.shape:
        return QcFinding("warning", "aba_drift", "A1/A2/freqs haben unterschiedliche Laenge - Pruefung nicht moeglich")

    band_lo, band_hi = thresholds.aba_band_hz
    mask = (freqs >= band_lo) & (freqs <= band_hi)
    if not np.any(mask):
        return QcFinding("warning", "aba_drift", f"keine Frequenzpunkte im Band {thresholds.aba_band_hz} Hz")

    drift = np.abs(a2[mask] - a1[mask])
    if not np.any(np.isfinite(drift)):
        return QcFinding("warning", "aba_drift", "Drift nicht berechenbar (nur NaN/Inf im Band)")
    max_drift = float(np.nanmax(drift))

    if max_drift > thresholds.aba_drift_max_db:
        return QcFinding(
            "warning",
            "aba_drift",
            f"max |A2-A1| = {max_drift:.2f} dB im Band {thresholds.aba_band_hz} Hz, ueber "
            f"Schwelle {thresholds.aba_drift_max_db} dB - Regel raum_akustik.md Rev. 32: diese A2 "
            "uebernehmen ([Enter]); ab jetzt an JEDER weiteren Position A2 mitmessen (nicht mehr "
            "ueberspringen). Trat die Drift erst an P04 auf: A2 an P02/P03 am Blockende mit "
            "Option 7 nachmessen und im Notes-Feld 'A2 nachgemessen' vermerken",
        )
    return QcFinding("ok", "aba_drift", f"max |A2-A1| = {max_drift:.2f} dB im Band, innerhalb Toleranz")


# ---------------------------------------------------------------------------
# Optionaler KEF-DSP-Snapshot (aiokef) / Smart-453-Preset-Abfrage
# ---------------------------------------------------------------------------


def _default_kef_client_factory(host: str) -> Any:
    """Baut den aiokef-Client. **Unverifiziert** (siehe
    rew_automatisierung_befunde.md Abschnitt 3): Klassenname und
    Konstruktorsignatur von `aiokef` sind aus der Foren-/Home-Assistant-
    Dokumentation uebernommen, nie gegen die echte Bibliothek oder ein
    echtes Geraet geprueft - vor dem ersten realen Einsatz pruefen."""
    import aiokef  # type: ignore[import-not-found]

    return aiokef.AsyncKefSpeaker(host)


def read_kef_snapshot(
    host: str,
    client_factory: Callable[[str], Any] | None = None,
    print_fn: Callable[[str], None] = print,
) -> dict[str, Any] | None:
    """Liest den aktuellen KEF-LS50-Wireless-Gen1-DSP-Status ueber `aiokef`
    (siehe rew_automatisierung_befunde.md Abschnitt 3: Mode-namedtuple mit
    desk_mode/wall_mode/phase_correction/high_pass/sub_polarity/
    bass_extension). `client_factory` ist fuer Tests injizierbar (Fake-
    Objekt statt echtem aiokef/echtem Geraet). Jeder Fehler (fehlendes
    Paket, Netzwerk, Timeout) fuehrt zu `None` plus Konsolenhinweis - nie
    zu einem Abbruch der Session (siehe Projektregel: Fallback auf manuelle
    Abfrage statt Absturz)."""
    factory = client_factory or _default_kef_client_factory
    try:
        import asyncio

        async def _read() -> dict[str, Any]:
            speaker = factory(host)
            mode = await speaker.get_mode()
            # Lautstaerke (#147): wirkt auf den Pegel wie der Generator. Fehlt die
            # Abfrage (aeltere Fakes/Bibliothek), bleibt sie None = nicht belegt.
            get_volume: Any = getattr(speaker, "get_volume", None)
            volume: Any = None
            if callable(get_volume):
                coro: Any = get_volume()
                volume = await coro
            return {
                "volume": volume,
                "desk_mode": getattr(mode, "desk_mode", None),
                "wall_mode": getattr(mode, "wall_mode", None),
                "phase_correction": getattr(mode, "phase_correction", None),
                "high_pass": getattr(mode, "high_pass", None),
                "sub_polarity": getattr(mode, "sub_polarity", None),
                "bass_extension": getattr(mode, "bass_extension", None),
            }

        return asyncio.run(_read())
    except ImportError:
        print_fn(
            "Hinweis: 'aiokef' ist nicht installiert - KEF-Snapshot wird ausgelassen "
            "(bitte manuell nach docs/REW_NOTES_TEMPLATE.md eintragen)."
        )
        return None
    except Exception as exc:  # noqa: BLE001 - jeder Fehler ist hier ein Offline-Fallback, kein Absturz
        print_fn(f"Hinweis: KEF-Snapshot ueber {host!r} fehlgeschlagen ({exc}) - wird ausgelassen.")
        return None


def prompt_smart453_preset(input_fn: Callable[[str], str] = input) -> str:
    """Keine automatisierte Mosconi-Preset-Abfrage vorhanden (kein
    dokumentiertes Protokoll, siehe docs/SMART453_BASS_SPEC.md) - manuelle
    Eingabe, analog zum 'Auto'-Block in docs/REW_NOTES_TEMPLATE.md."""
    return input_fn("Aktueller Mosconi-Preset-Name (manuell, kein automatisches Auslesen) > ").strip()


def prompt_device_settings(
    fields: tuple[str, ...],
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> dict[str, str]:
    """Fragt die Geraete-Einstellungen (Messplan Schritt 0) einzeln ab.
    KEF und Saxx sind nicht verlaesslich auslesbar (aiokef unverifiziert, Saxx
    ohne Ausleseschnittstelle), daher Eingabe. Leere Eingabe = 'nicht angegeben'
    (bleibt sichtbar, wird nicht still weggelassen)."""
    print_fn("Geraete-Einstellungen (Ist-Zustand, kommt in die REW-Notes jeder Messung; q = Pause):")
    return {name: (input_fn(f"  {name}: ").strip() or "nicht angegeben") for name in fields}


def _block_settings(profile: SessionProfile, block: int, previous: dict[str, str] | None, cache: Path | None,
                    ask: Callable[[str], str], show: Callable[[str], None],
                    window_checks: dict | None = None) -> dict[str, str]:
    """Nur ausdrücklich bestätigte Angaben übernehmen. Keine Gerätefreigabe daraus ableiten."""
    defaults = previous or {}
    stereo = block in (1, 4)
    sub_defaults = {}
    if cache and cache.is_file() and (stereo or not defaults):
        try:
            stored = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(stored, dict) and all(isinstance(v, str) for v in stored.values()):
                sub_defaults = {k: stored[k] for k in _KEF_SUB if k in stored}
                defaults = defaults or stored
        except (OSError, ValueError):
            show("KEF-Vorbelegung nicht lesbar. Werte neu eingeben.")
    if window_checks is not None:
        defaults = {**defaults, _KEF_VOLUME: str(window_checks["manual"]["volume"])}
    mode = "2.0, Hochpass aus, Sub-Out aus" if stereo else "2.1, Hochpass an, Sub-Out an"
    show("KEF laut Eingabe. Vorbelegung mit Enter bestätigen, - löscht eine optionale Angabe. q pausiert.")
    if ask(f"Block {block}: {mode}. Am Gerät geprüft? Enter = ja, sonst Pause > ").strip():
        raise SessionInterrupted
    result = {"KEF Betriebsart": mode}
    for key in profile.settings_fields:
        if stereo and key in _KEF_SUB:
            continue
        default = defaults.get(key, "").strip()
        if default == "nicht angegeben":
            default = ""
        while True:
            value = ask(f"{key}" + (f" [{default}]" if default else "") + " > ").strip() or default
            if value in ("-", "nicht angegeben"):
                value = ""
            if key == _KEF_VOLUME and value and (
                not value.isascii() or not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= 100
            ):
                show("KEF-Lautstärke am Gerät ablesen. Ganze Zahl von 1 bis 100 eingeben.")
                continue
            if value or key != _KEF_VOLUME:
                result[key] = value or "nicht angegeben"
                break
            show("KEF-Lautstärke ist eine Pflichtangabe.")
    if cache:
        try:
            # Stereo bestaetigt keine Sub-Werte. Nur in der Vorbelegung behalten.
            saved = {**sub_defaults, **result} if stereo else result
            atomic_write_text(cache, json.dumps(saved, ensure_ascii=False))
        except OSError:
            show("KEF-Vorbelegung nicht gespeichert. Die Angaben stehen im Manifest.")
    return result


def _saxx_lpf(lines: list[str]) -> str | None:
    for line in lines:
        if line.startswith("Saxx Lowpass:"):
            if line.endswith("(Bypass)"):
                return "aus"
            if line.endswith("(aktiv)"):
                return "aktiv"
    return None


def prompt_setup_notes(input_fn: Callable[[str], str] = input) -> str | None:
    """Fragt einmal beim Start nach einer freien Setup-Notiz (KEF-Phasenkorrektur,
    KEF-HP, Saxx-LP, Saxx-Phase, Saxx-Pegelregler). Leere Eingabe = keine Notiz."""
    answer = input_fn(
        "Setup-Notiz (KEF-Phasenkorrektur, KEF-HP, Saxx-LP, Saxx-Phase, Saxx-Pegelregler; Enter = ueberspringen): "
    ).strip()
    return answer or None


# ---------------------------------------------------------------------------
# Notes-Text (in REW geschrieben + lokale Datei) & Manifest
# ---------------------------------------------------------------------------


def _description(profile: str, position: str, channel: str | None, aba: str | None,
                 block: int | None, hint: str | None) -> tuple[str, str | None]:
    side = {"L": "links", "R": "rechts", "LR": "links + rechts gleichzeitig"}.get(channel or "", "Summe")
    state = None
    if profile == "smart453":
        text = "Smart 453, Mikrofonmessung im Kopfbereich"
    elif profile == "bassdiagnose":
        text = hint or "Bassdiagnose"
    elif profile == "sweep-vorabtest":
        state = "aktiv"
        text = f"Vorabtest P01, KEF {side} + Saxx {state} (B), {hint or position}"
    elif profile == "session2b":
        state = "aktiv"
        text = f"KEF {side} + Saxx {state} mit EQ" + (" (Kontrollsweep)" if channel == "LR" else "")
    elif block in (1, 4):
        state = "aus"
        text = f"KEF {side} allein, ohne Hochpass, Saxx {state}"
    elif aba in ("A1", "A2", "B"):
        state = "aktiv" if aba == "B" else "stumm"
        label = {"A1": "A1, Vergleich vor B", "A2": "A2, Driftkontrolle nach B",
                 "B": "B_LR, Kontrollsweep" if channel == "LR" else "B"}[aba]
        text = f"KEF {side} mit Hochpass, Saxx {state} ({label})"
    else:
        text = f"Wohnzimmer, KEF {side}"
    return f"{text}, Position {position}", state


def build_notes_text(
    position_id: str,
    channel: str | None,
    aba_state: str | None,
    kef_snapshot: dict[str, Any] | None,
    smart453_preset: str | None,
    port_state: str | None,
    signal_path: str | None,
    block: int | None = None,
    setup_notes: str | None = None,
    operating_state: OperatingState | None = None,
    *,
    header: list[str] | None = None,
    profile_name: str = "wohnzimmer",
    rew_version: str | None = None,
    rew_settings: dict[str, Any] | None = None,
    windows: dict[str, Any] | None = None,
    orientation: int | None = None,
    step_hint: str | None = None,
    step_note: str | None = None,
    qc_findings: list[Any] | None = None,
    device_settings: dict[str, str] | None = None,
    device_file_lines: list[str] | None = None,
    chain_lines: list[str] | None = None,
) -> str:
    """Notes-Text im Stil von `docs/REW_NOTES_TEMPLATE.md`. Wird in REW
    geschrieben (siehe Modul-Docstring) und als `.txt` abgelegt.

    `header`: Kopfzeilen (Profil, Messname, Zeit); `step_hint`: was diese
    Messung ist; `step_note`: Notiz nur zu dieser Messung; `qc_findings`:
    Sofort-QC-Ergebnis."""
    lines = list(header or [])
    description, state = _description(profile_name, position_id, channel, aba_state, block, step_hint)
    lines.insert(1 if lines else 0, f"Gemessen wird: {description} (laut Ablauf)")
    lines.append(f"Position: {position_id}")
    if state:
        lines.append(f"Saxx bei dieser Messung: {state} (laut Ablauf {aba_state or profile_name}, nicht ausgelesen)")
    if profile_name == "wohnzimmer" and block is not None and block in BLOCKS:
        lines.append(f"KEF laut Ablauf: {'2.0, Hochpass aus, Sub-Out aus' if block in (1, 4) else '2.1, Hochpass an, Sub-Out an'}")
        lines.append(f"KEF Bassreflex-Port laut Ablauf: {port_state or BLOCKS[block].port_state}")
    lines.append(f"REW-Version: {rew_version or 'nicht abrufbar'}")
    lines.append("IR-Fenster: " + (json.dumps(windows, ensure_ascii=False, sort_keys=True) if windows else "nicht abrufbar"))
    lines.append("Eingangsoptionen (Hochpass, Invertierung): nicht abrufbar")
    lines.append("Mikrofonausrichtung: " + (f"{orientation}° laut Eingabe" if orientation is not None else "nicht angegeben"))
    lines.append(f"Verzerrungskompensation: Schalter nicht abrufbar, Einstellungen bei Start: {_short(rew_settings)}")
    if step_hint:
        lines.append(f"Beschreibung: {step_hint}")
    if step_note:
        lines.append(f"Messnotiz: {step_note}")
    if block is not None:
        lines.append(f"Block: {block}")
    if channel:
        lines.append(f"Kanal: {channel}")
    if aba_state:
        lines.append(f"A-B-A-Zustand: {aba_state}")
    if port_state:
        lines.append(f"KEF Bassreflex-Port: {port_state}")
    if signal_path:
        lines.append(f"Messweg: {signal_path}")
    if kef_snapshot:
        for key, value in kef_snapshot.items():
            lines.append(f"KEF {key}: {value}")
    elif channel or aba_state:
        lines.append("KEF-Snapshot: nicht verfuegbar" if device_settings else
                     "KEF-Snapshot: nicht verfuegbar - manuell nach REW_NOTES_TEMPLATE.md eintragen")
    if smart453_preset:
        lines.append(f"Mosconi-Preset: {smart453_preset}")
    if setup_notes:
        lines.append(f"Setup-Notiz: {setup_notes}")
    if profile_name == "wohnzimmer" and block:
        lines.append("KEF laut Eingabe:")
        lines.append("  KEF Betriebsart: " + (device_settings or {}).get("KEF Betriebsart", "nicht angegeben"))
        for setting_name in PROFILES[profile_name].settings_fields:
            value = (device_settings or {}).get(setting_name) or "nicht angegeben"
            if setting_name in _KEF_SUB and block in (1, 4):
                value = "nicht anwendbar (2.0)"
            lines.append(f"  {setting_name}: {value}")
    elif device_settings:
        lines.append("Geraete-Einstellungen (Sessionbeginn):")
        lines.extend(f"  {k}: {v}" for k, v in device_settings.items())
    if device_file_lines:
        lines.append("Grundeinstellung aus Gerätedatei, kein Live-Zustand:")
        lines.extend(device_file_lines)
        file_lpf = _saxx_lpf(device_file_lines)
        if operating_state and file_lpf and file_lpf != operating_state.saxx_lpf:
            lines.append("WARNUNG: Saxx-LPF laut Eingabe weicht von der Grundeinstellung der Datei ab.")
    if operating_state is not None:
        lines.extend(operating_state.notes_lines())
    if chain_lines:
        lines.extend(chain_lines)
    if qc_findings is not None:
        if qc_findings:
            lines.extend(f"QC: {f}" for f in qc_findings)
        else:
            lines.append("QC: keine Befunde")
    return "\n".join(lines)


def write_notes_sidecar(notes_dir: str | Path, measurement_name: str, text: str) -> Path:
    directory = Path(notes_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{measurement_name}.txt"
    return atomic_write_text(path, text)


# ---------------------------------------------------------------------------
# Paket B (Rev. 26): Manifest-Version, Betriebszustand, Timing-QC, REW-Metadaten
# ---------------------------------------------------------------------------

# Manifeste ohne `manifest_version` stammen aus dem Vor-Paket-B-Stand (Legacy).
# Sie werden nur gelesen; Fortsetzungen entstehen als separates Manifest.
MANIFEST_VERSION = 2
LEGACY_MANIFEST_VERSION = 1
SUPPORTED_MANIFEST_VERSIONS: tuple[int, ...] = (LEGACY_MANIFEST_VERSION, MANIFEST_VERSION)


class ManifestReadError(ValueError):
    """Manifest-Lesefehler (Format/Version). Getrennt von fachlichen QC-Statuswerten."""
EXPECTED_REW_SAMPLE_RATE = 48000.0

# Frequenzbereich, den jede Messung mindestens abdecken muss: unterer Rand des
# Modenbands und oberer Rand des Referenzbands der Pipeline
# (pipeline.MODE_BAND_HZ[0], pipeline.REFERENCE_BAND_HZ[1]; Test haelt beide gleich).
# Geprueft wird der Datenbereich der Messung (startFreq/endFreq im Summary),
# nicht die Sweep-Einstellung. Alte Sweeps beginnen bei 20,19 Hz (live, 09.12.2026).
REQUIRED_COVERAGE_HZ = (20.0, 2000.0)
SAXX_LPF_CHOICES: tuple[str, ...] = ("aus", "aktiv")
DYNAMIC_EQ_CHOICES: tuple[str, ...] = ("aus", "high active")


class TimingQcStatus(str, Enum):
    """Eigenstaendiger fachlicher QC-Status der Acoustic Timing Reference.

    Bewusst NICHT `NoHarmStatus`: die Do-No-Harm-Freigabe in eq_solver.py
    bleibt unberuehrt. OK ist nur mit einem dokumentierten REW-Nachweis
    moeglich; Standard ist INCONCLUSIVE, eine automatische Hochstufung gibt es nicht.
    """

    OK = "OK"
    INCONCLUSIVE = "INCONCLUSIVE"


# Dokumentierte REW-Felder, die eine Acoustic Timing Reference belegen.
# Stand der Bestandspruefung: KEINE. Die REW-API liefert (Liste und Detail)
# title, notes, date, uuid, containingFileName, containingFilePath,
# containingFileNotes, startFreq, endFreq, inverted, sampleRate, rewVersion,
# splOffsetdB, alignSPLOffsetdB, micCalPath, soundcardCalPath. Freitext
# (notes) gilt nicht als belastbare Quelle.
DOCUMENTED_TIMING_FIELDS: tuple[str, ...] = ()


@dataclass(frozen=True)
class TimingQcResult:
    status: TimingQcStatus
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"status": self.status.value, "reason": self.reason}


def determine_timing_qc(*, legacy: bool) -> TimingQcResult:
    """Bestimmt den Timing-QC-Status. Ohne dokumentiertes REW-Feld ist das
    Ergebnis immer INCONCLUSIVE (keine Hochstufung ohne belastbaren Nachweis).
    Fehlende Timing-Information wird NICHT als Parser- oder Lesefehler behandelt."""
    if legacy:
        return TimingQcResult(
            TimingQcStatus.INCONCLUSIVE,
            "Legacy-Manifest: keine dokumentierte Acoustic Timing Reference",
        )
    if not DOCUMENTED_TIMING_FIELDS:
        return TimingQcResult(
            TimingQcStatus.INCONCLUSIVE,
            "keine dokumentierte REW-Timing-Information verfuegbar",
        )
    return TimingQcResult(
        TimingQcStatus.INCONCLUSIVE,
        "dokumentierte Timing-Felder vorhanden, Auswertung nicht implementiert",
    )


class PhaseEvaluationBlocked(RuntimeError):
    """Phasenabhaengige Auswertung ohne Timing-QC-Status OK."""


def require_phase_evaluation(timing: TimingQcResult) -> None:
    """Sperrt phasenabhaengige Auswertungen, solange der Timing-Status nicht OK ist.
    Nicht phasenabhaengige Diagnostik ist davon nicht betroffen.

    Status Paket B: das Gate ist in guided_session.py bereitgestellt, aber NOCH NICHT
    global integriert. Die Integration in die tatsaechlichen phasenabhaengigen
    Auswerter ist ein offener Punkt fuer Paket C."""
    if timing.status is not TimingQcStatus.OK:
        raise PhaseEvaluationBlocked(
            f"phasenabhaengige Auswertung gesperrt (Timing-QC {timing.status.value}: {timing.reason})"
        )


@dataclass(frozen=True)
class MetadataFinding:
    field: str
    problem: str  # "fehlend" | "ungueltig" | "widerspruechlich"
    message: str


def check_rew_metadata(raw: dict[str, Any] | None, *, confirmed_mic: bool = False) -> list[MetadataFinding]:
    """Prueft die Samplerate (48 kHz). Ohne bestätigte Kette gilt der alte
    Dateinamen-Hinweis (UMIK-1 90°). Mit Bestätigung prüft mic.check_measurement.
    Meldet nur: fehlende oder widerspruechliche Angaben werden NIE ergaenzt.
    Der Timing-Status wird durch diese Pruefung nicht veraendert.
    Eingabe: Mapping (Dict) oder None. Jeder andere Typ wird mit TypeError abgewiesen."""
    if raw is None:
        raw = {}
    elif not isinstance(raw, Mapping):
        raise TypeError(f"REW-Metadaten muessen ein Mapping/Dict sein, nicht {type(raw).__name__}")
    findings: list[MetadataFinding] = []

    sample_rate = raw.get("sampleRate")
    if sample_rate is None:
        findings.append(MetadataFinding("sampleRate", "fehlend", "sampleRate fehlt in den REW-Metadaten"))
    elif (
        isinstance(sample_rate, bool)
        or not isinstance(sample_rate, (int, float))
        or (isinstance(sample_rate, int) and abs(sample_rate) > 10**15)  # float() liefe sonst in OverflowError
    ):
        findings.append(MetadataFinding("sampleRate", "ungueltig", "sampleRate ist keine Zahl"))
    elif float(sample_rate) != EXPECTED_REW_SAMPLE_RATE:
        findings.append(
            MetadataFinding(
                "sampleRate", "widerspruechlich", f"sampleRate {float(sample_rate):g} Hz statt 48000 Hz"
            )
        )

    if confirmed_mic:  # mic.check_measurement hat Datei und Ausrichtung geprüft.
        return findings
    cal = raw.get("micCalPath")
    # REW 5.40 b156 liefert ohne Kalibrierung den Platzhalter aus #279.
    if cal is None or (isinstance(cal, str) and cal.strip() in ("", mic.NO_CAL)):
        findings.append(
            MetadataFinding("micCalPath", "fehlend", "micCalPath fehlt - keine Mikrofonkalibrierung dokumentiert")
        )
    elif not isinstance(cal, str):
        findings.append(MetadataFinding("micCalPath", "ungueltig", "micCalPath ist kein Text"))
    else:
        # Nur der Dateiname wird geprueft und ausgegeben (kein Pfad im Manifest/Log).
        # Erkannt wird UMIK-1 (nicht UMIK-2, nicht UMIK-10) oder der von
        # miniDSP vergebene Dateiname aus der Seriennummer (z. B.
        # "7029991_90deg.txt", belegt an der echten Kalibrierdatei des
        # Projekts). Das Modell ist aus der Seriennummer allein nicht
        # ableitbar (auch andere miniDSP-Modelle haben 7-stellige
        # Seriennummern); ein ausdruecklich anderes UMIK-Modell im Namen
        # wird als widerspruechlich gemeldet.
        file_name = re.split(r"[\\/]", cal)[-1].lower()
        other_umik = re.search(r"umik[-_ ]?(?!1(?!\d))\d+", file_name)
        is_umik1 = re.search(r"umik[-_ ]?1(?!\d)", file_name)
        is_serial_name = re.match(r"\d{3}-?\d{4}(?!\d)", file_name)
        if other_umik or not (is_umik1 or is_serial_name):
            findings.append(
                MetadataFinding("micCalPath", "widerspruechlich", "Kalibrierdatei nicht als UMIK-1 erkennbar")
            )
        # 90-Grad-Kennung nur hinter der Seriennummer suchen: sonst gaelte die
        # 0-Grad-Datei "7090123.txt" wegen der Ziffern der Seriennummer als 90 Grad.
        elif "90" not in (file_name[is_serial_name.end():] if is_serial_name else file_name):
            findings.append(
                MetadataFinding("micCalPath", "widerspruechlich", "UMIK-1 Kalibrierdatei nicht als 90-Grad-Datei erkennbar")
            )
    return findings


def check_frequency_coverage(raw: Mapping[str, Any] | None) -> list[MetadataFinding]:
    """Deckt die Messung den benoetigten Frequenzbereich ab? Nur Hinweis, sperrt nicht.

    REW liefert startFreq/endFreq in jedem MeasurementSummary (live belegt); fehlen
    sie, gibt es keinen Befund (nicht pruefbar ist hier kein Messfehler)."""
    if not isinstance(raw, Mapping):
        return []
    low, high = REQUIRED_COVERAGE_HZ
    values = [raw.get("startFreq"), raw.get("endFreq")]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
        return []
    start, end = float(values[0]), float(values[1])  # type: ignore[arg-type]  # oben geprueft
    if start > low or end < high:
        return [
            MetadataFinding(
                "Frequenzbereich",
                "widerspruechlich",
                f"Messung deckt {start:g}-{end:g} Hz ab, benoetigt {low:g}-{high:g} Hz - Sweep-Bereich in REW pruefen",
            )
        ]
    return []


class OperatingStateError(ValueError):
    """Pflichtangabe zum Betriebszustand fehlt oder ist ungueltig - keine Messung startet."""


@dataclass(frozen=True)
class OperatingState:
    door_state: str
    saxx_lpf: str
    dynamic_eq: str

    def __post_init__(self) -> None:
        # Auch direkte Konstruktion (ohne CLI/Manifest) wird streng geprueft:
        # None, leere Strings und Nicht-Text sowie unbekannte Auswahlwerte werden abgewiesen.
        problems = validate_operating_state(self.door_state, self.saxx_lpf, self.dynamic_eq)
        if problems:
            raise OperatingStateError("ungueltiger Betriebszustand: " + "; ".join(problems))

    def to_dict(self) -> dict[str, str]:
        return {"door_state": self.door_state, "saxx_lpf": self.saxx_lpf, "dynamic_eq": self.dynamic_eq}

    def notes_lines(self) -> list[str]:
        lines = [
            f"Tuer-Zustand: {self.door_state}",
            f"Saxx-LPF: {self.saxx_lpf}",
            f"Dynamic EQ: {self.dynamic_eq}",
        ]
        if self.dynamic_eq == "high active":
            lines.append("WARNUNG: Dynamic EQ aktiv (high active) - Betriebszustand bei Vergleichen beruecksichtigen")
        return lines


def validate_operating_state(door_state: str | None, saxx_lpf: str | None, dynamic_eq: str | None) -> list[str]:
    problems: list[str] = []
    if not isinstance(door_state, str) or not door_state.strip():
        problems.append("--door-state fehlt")
    if not isinstance(saxx_lpf, str) or saxx_lpf not in SAXX_LPF_CHOICES:
        problems.append(f"--saxx-lpf muss einer von {', '.join(SAXX_LPF_CHOICES)} sein")
    if not isinstance(dynamic_eq, str) or dynamic_eq not in DYNAMIC_EQ_CHOICES:
        problems.append(f"--dynamic-eq muss einer von {', '.join(DYNAMIC_EQ_CHOICES)} sein")
    return problems


def prompt_operating_state(
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
    *,
    door_state: str | None = None,
    saxx_lpf: str | None = None,
    dynamic_eq: str | None = None,
    attempts: int = 3,
    lpf_default: Callable[[], str | None] | None = None,
) -> OperatingState:
    """Liefert die Pflicht-Betriebszustaende. Gueltig uebergebene Werte werden
    uebernommen, fehlende oder ungueltige interaktiv abgefragt (kein Default).
    Nach `attempts` fehlgeschlagenen Eingaben: OperatingStateError."""

    def _ask(label: str, choices: tuple[str, ...] | None, current: str | None) -> str:
        if choices is None and isinstance(current, str) and current.strip():
            return current
        if choices is not None and current in choices:
            return current  # type: ignore[return-value]
        hint = f" ({'/'.join(choices)})" if choices else ""
        for _ in range(attempts):
            try:
                answer = input_fn(f"{label}{hint}: ").strip()
            except EOFError as exc:
                # Geschlossene stdin: keine Antwort moeglich -> kontrollierter Abbruch statt Traceback.
                raise OperatingStateError(
                    f"stdin geschlossen - Pflichtangabe {label} nicht erhalten, keine Messung gestartet"
                ) from exc
            if choices is None and answer:
                return answer
            if choices is not None and answer in choices:
                return answer
            print_fn(f"Ungueltige oder leere Angabe fuer {label}.")
        raise OperatingStateError(f"Pflichtangabe {label} nicht erhalten - keine Messung gestartet")

    door = _ask("Tuer-/Raumzustand, z. B. 5cm_keil", None, door_state)
    if saxx_lpf is None and lpf_default:
        default = lpf_default()
        if default:
            saxx_lpf = input_fn(f"Saxx-LPF laut Datei [{default}]. Enter bestätigt, sonst aus/aktiv > ").strip() or default
    return OperatingState(
        door_state=door,
        saxx_lpf=_ask("Saxx-LPF", SAXX_LPF_CHOICES, saxx_lpf),
        dynamic_eq=_ask("Dynamic EQ", DYNAMIC_EQ_CHOICES, dynamic_eq),
    )


def _operating_from_dict(data: dict[str, Any] | None) -> OperatingState | None:
    if not data:
        return None
    try:
        return OperatingState(door_state=data["door_state"], saxx_lpf=data["saxx_lpf"], dynamic_eq=data["dynamic_eq"])
    except (KeyError, TypeError):
        return None


# Bewusst ohne ".json"-Endung: Manifest-Suchen (*.json, *_manifest.json) finden sie nicht.
INTEGRITY_SUFFIX = ".integritaet"
RESUME_EVENTS_UNKNOWN = "unbekannt: Manifest vor #147, fruehere Fortsetzungen nicht protokolliert"


def integrity_sidecar_path(manifest_path: str | Path) -> Path:
    p = Path(manifest_path)
    return p.with_name(p.name + INTEGRITY_SUFFIX)


def write_integrity_sidecar(manifest_path: Path, payload: bytes, run_id: str | None, n_entries: int) -> None:
    """Begleitdatei zur Integritaetspruefung (#147): bei JEDEM Speichern neu, gebunden an
    run_id, Dateiname, SHA-256 und Eintragszahl. Belegt nur, dass das Manifest seit dem
    letzten Speichern durch die Session unveraendert ist - kein Schutz gegen Absicht."""
    doc = {
        "run_id": run_id,
        "manifest_name": manifest_path.name,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "n_entries": n_entries,
        "written_at": _now_iso(),
    }
    side = integrity_sidecar_path(manifest_path)
    tmp = side.with_name(side.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    replace_with_retry(tmp, side)


@dataclass
class SessionManifestEntry:
    measurement_name: str
    position_id: str
    channel: str | None
    aba_state: str | None
    uuid: str | None
    detection_status: str | None
    qc_findings: list[dict[str, str]]
    kef_snapshot: dict[str, Any] | None
    smart453_preset: str | None
    notes_text: str
    timestamp: str
    # "completed" = bestaetigter, ausgewerteter Schritt; "skipped" = bewusst
    # ausgelassen und bei --resume grundsätzlich erneut anzubieten (siehe Modul-Docstring,
    # Abschnitt "Zwischenspeicher & Fortsetzung"). Default haelt bestehende
    # Aufrufstellen ohne `status=` rueckwaertskompatibel.
    status: str = "completed"
    # Befunde der REW-Metadaten-Pruefung (sampleRate, micCalPath). Nur Meldung,
    # beeinflusst weder Status noch Timing-QC.
    metadata_findings: list[dict[str, str]] = field(default_factory=list)
    # Ergebnis des Schreibens von Name/Notes in REW: "ok", "fehler: ...",
    # "aus" (--no-rew-write/--dry-run) oder None (aeltere Manifeste, Skip).
    rew_write: str | None = None
    # Messkette zum Messzeitpunkt (rew_client.CHAIN_SETTINGS_PATHS, Rohwerte) und
    # Provenienzfelder aus dem MeasurementSummary (PROVENANCE_SUMMARY_KEYS).
    # Optional (07.12.2026), aeltere Manifeste haben sie nicht.
    rew_chain: dict[str, Any] | None = None
    rew_channel_before: dict[str, Any] | None = None
    rew_provenance: dict[str, Any] | None = None
    # Anzahl der vor dieser Messung verworfenen Sweeps ([r] oder Verwerfen nach QC/
    # Metadatenpruefung), Wiederholungsstatus. Optional (07.12.2026), None = nicht
    # erfasst (aeltere Manifeste, Skip). Zaehlt nur innerhalb eines Laufs: Verwerfen
    # vor einer Pause (q) und spaeterem --resume ist nicht enthalten.
    discarded_attempts: int | None = None
    audio: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SessionManifest:
    profile: str
    dry_run: bool | None  # Bei Altdateien kann die Angabe fehlen.
    created_at: str
    entries: list[SessionManifestEntry] = field(default_factory=list)
    # Fuer --resume: Modus/Bedingungen der Session, damit eine Fortsetzung
    # sie nicht erneut abfragen oder erraten muss.
    use_aba: bool = False
    port_state: str | None = None
    signal_path: str | None = None
    # Messplan-Block (1-4, nur Profil wohnzimmer) und freie Setup-Notiz
    # (KEF-/Saxx-Einstellungen), beides optional und fuer --resume erhalten.
    block: int | None = None
    setup_notes: str | None = None
    # Paket B (Rev. 26). Ein im Code neu erzeugtes Manifest ist Version 2; ein
    # Manifest ohne Versionsfeld wird beim Laden als Legacy (1) markiert, ohne
    # fehlende Angaben zu ergaenzen.
    manifest_version: int = MANIFEST_VERSION
    run_id: str | None = None
    operating_state: dict[str, str] | None = None
    timing_qc: dict[str, str] | None = None
    predecessor: dict[str, Any] | None = None
    # Nachtraegliche Angaben zu historischen Messungen, getrennt von `entries`.
    nachtraege: list[dict[str, str]] = field(default_factory=list)
    # REW-/API-Version (GET /version) je Sitzungsstart; ein neuer Eintrag nur,
    # wenn sich die Version gegenueber dem letzten geaendert hat. Optional in
    # Version 2 (aeltere V2-Manifeste haben das Feld nicht).
    rew_versions: list[dict[str, str]] = field(default_factory=list)
    # Verzerrungsrelevante REW-Einstellungen (Figures, Ein-/Ausgangspolynom) je
    # Sitzungsstart, neuer Eintrag nur bei Aenderung. Optional in Version 2.
    rew_settings: list[dict[str, Any]] = field(default_factory=list)
    # KEF-/Saxx-Einstellungen zu Sessionbeginn (Profil.settings_fields).
    # Optional in Version 2.
    device_settings: dict[str, str] | None = None
    # Eingelesene Geraete-Dateien (device_files.capture_device_settings),
    # chronologisch; je Geraet gilt der letzte Eintrag. Optional in Version 2.
    device_captures: list[dict[str, Any]] = field(default_factory=list)
    # Zeitpunkte jeder Fortsetzung (--resume) dieser Session (#147). Eine Fortsetzung
    # zwischen B_L und B_LR macht die L+R-Pruefung nicht bewertbar. Optional in Version 2.
    resume_events: list[str] = field(default_factory=list)

    # Hinweise zur Fortsetzung, optional in V2. Keine künstlichen Messeinträge.
    resume_warnings: list[str] = field(default_factory=list)
    mic_calibration: dict[str, Any] | None = None
    start_checks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_legacy(self) -> bool:
        return self.manifest_version < MANIFEST_VERSION

    def add(self, entry: SessionManifestEntry) -> None:
        self.entries.append(entry)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_version": self.manifest_version,
            "run_id": self.run_id,
            "profile": self.profile,
            "dry_run": self.dry_run,
            "created_at": self.created_at,
            "use_aba": self.use_aba,
            "port_state": self.port_state,
            "signal_path": self.signal_path,
            "block": self.block,
            "setup_notes": self.setup_notes,
            "operating_state": self.operating_state,
            "timing_qc": self.timing_qc,
            "predecessor": self.predecessor,
            "nachtraege": self.nachtraege,
            "rew_versions": self.rew_versions,
            "rew_settings": self.rew_settings,
            "device_settings": self.device_settings,
            "device_captures": self.device_captures,
            "resume_events": self.resume_events,
            "resume_warnings": self.resume_warnings,
            **({"mic_calibration": self.mic_calibration} if self.mic_calibration else {}),
            **({"start_checks": self.start_checks} if self.start_checks else {}),
            "entries": [e.to_dict() for e in self.entries],
        }

    def write(self, path: str | Path) -> None:
        """Schreibt das Manifest atomar: zuerst in eine Temp-Datei im selben
        Verzeichnis, dann per `Path.replace` (= `os.replace`, atomarer
        Rename) an den Zielpfad - ein Absturz mitten im Schreiben hinterlaesst
        damit nie eine halb geschriebene/korrupte `session_manifest.json`."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(target.name + ".tmp")
        payload = json.dumps(self.to_dict(), indent=2, ensure_ascii=False).encode("utf-8")
        failed = target
        try:
            tmp_path.write_bytes(payload)
            replace_with_retry(tmp_path, target)
            failed = integrity_sidecar_path(target)
            write_integrity_sidecar(target, payload, self.run_id, len(self.entries))
        except PermissionError as exc:
            raise session_save_error(target, failed) from exc


class SessionSaveError(PermissionError):
    """Dauerhafte Dateisperre nach den Wiederholungen (#273)."""


def session_save_error(target: Path, failed: Path) -> SessionSaveError:
    try:
        entries = json.loads(target.read_bytes())["entries"]
        last = next((e["measurement_name"] for e in reversed(entries)
                     if e.get("status") == "completed"), "noch keiner")
        resume = f'Mit --resume "{target}" fortsetzen.'
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        last = "nicht feststellbar"
        resume = "Kein lesbares Manifest. Dateien sichern und vor dem Neustart prüfen."
    detail = ("Manifest gespeichert, Integritätsnachweis fehlt oder ist veraltet."
              if failed == integrity_sidecar_path(target) else "Letzten Sweep nach dem Fortsetzen prüfen.")
    return SessionSaveError(
        f"Datei gesperrt: {failed}. {detail} Letzter im Manifest gespeicherter Schritt: {last}. "
        f"In REW jetzt Save all. Sperre aufheben. {resume}"
    )


def _validate_manifest_schema(data: dict[str, Any], raw_entries: list[dict[str, Any]]) -> None:
    """Zentrale Schema-Pruefung aller Manifestfelder (Paket B).

    Regeln: Legacy (Version 1) darf optionale Felder weglassen, vorhandene Werte
    muessen aber korrekt typisiert sein. Version 2 verlangt alle Felder. Es gibt
    keine stillen Defaults und keine Korrekturen; jeder Verstoss ist ein
    ManifestReadError (Lesefehler, nie ein QC-Status)."""
    version = data.get("manifest_version", LEGACY_MANIFEST_VERSION)
    strict = version == MANIFEST_VERSION

    def bad(name: str, why: str) -> NoReturn:
        raise ManifestReadError(f"Manifest-Feld {name!r} ungueltig: {why}")

    def required(name: str, container: dict[str, Any]) -> bool:
        """Vorhanden? In Version 2 ist jedes Feld Pflicht, in Legacy optional."""
        if name in container:
            return True
        if strict:
            bad(name, "Pflichtfeld fehlt (Version 2)")
        return False

    def text(name: str, value: Any, *, nullable: bool = False, allowed: tuple[str, ...] | None = None,
             nonempty: bool = False) -> None:
        if value is None:
            if nullable:
                return
            bad(name, "darf nicht leer sein")
        if not isinstance(value, str):
            bad(name, "muss Text sein")
        if nonempty and not value.strip():
            bad(name, "darf nicht leer sein")
        if allowed is not None and value not in allowed:
            bad(name, "unzulaessiger Wert")

    def boolean(name: str, value: Any) -> None:
        if not isinstance(value, bool):
            bad(name, "muss Wahrheitswert sein")

    def dict_or_none(name: str, value: Any) -> None:
        if value is not None and not isinstance(value, dict):
            bad(name, "muss Objekt oder leer sein")

    def list_of_dicts(name: str, value: Any) -> None:
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            bad(name, "muss Liste von Objekten sein")

    # --- Pflicht in allen Versionen -------------------------------------------
    if "profile" not in data:
        bad("profile", "Pflichtfeld fehlt")
    text("profile", data["profile"], allowed=tuple(PROFILES))

    # --- Grundfelder ------------------------------------------------------------
    if required("created_at", data):
        text("created_at", data["created_at"], nonempty=True)
    if required("dry_run", data):
        boolean("dry_run", data["dry_run"])
    if required("use_aba", data):
        boolean("use_aba", data["use_aba"])
    if required("port_state", data):
        text("port_state", data["port_state"], nullable=True, allowed=("stopfen_ein", "teilstopfen", "offen"))
    if required("signal_path", data):
        if data["profile"] == "session2b":
            text("signal_path", data["signal_path"], allowed=SESSION2B_PATHS)
        else:
            text("signal_path", data["signal_path"], nullable=True, allowed=("USB", "Bluetooth"))
    if data["profile"] == "session2b" and (not strict or data.get("port_state") != "offen"):
        bad("profile", "Session 2b erfordert Manifest V2 und offene Ports")
    if required("setup_notes", data):
        text("setup_notes", data["setup_notes"], nullable=True)
    if required("block", data):
        block_value = data["block"]
        if block_value is not None and (
            isinstance(block_value, bool) or not isinstance(block_value, int) or block_value not in BLOCKS
        ):
            bad("block", "nur gueltige Blocknummer 1-4 oder leer")

    # --- Kombinationen Profil / Block / use_aba / port_state ------------------
    # Legacy: fehlende Block-Begleitfelder (None) sind kein Widerspruch; verglichen
    # wird nur, wenn ein Wert gesetzt ist. Version 2 verlangt alle Felder (siehe oben).
    use_aba = data.get("use_aba")
    port_state = data.get("port_state")
    block = data.get("block")
    if use_aba is True and data["profile"] != "wohnzimmer":
        bad("use_aba", "nur fuer Profil wohnzimmer zulaessig")
    if block is not None:
        if data["profile"] != "wohnzimmer":
            bad("block", "nur fuer Profil wohnzimmer zulaessig")
        spec = BLOCKS[block]
        if (strict or use_aba is not None) and use_aba != spec.use_aba:
            bad("block", "widerspricht use_aba")
        if (strict or port_state is not None) and port_state != spec.port_state:
            bad("block", "widerspricht port_state")

    # --- Version-2-Felder -----------------------------------------------------
    if strict:
        required("entries", data)  # Version 2: `entries` ist striktes Pflichtfeld.
        required("run_id", data)
        required("operating_state", data)
        required("timing_qc", data)
        required("predecessor", data)
        required("nachtraege", data)
        if not isinstance(data["run_id"], str) or not data["run_id"].strip():
            bad("run_id", "Pflichtfeld (Version 2) muss ein Text sein")
        # Version 2: `timing_qc` darf nicht `null` sein (kein stilles Neubestimmen).
        if data["timing_qc"] is None:
            bad("timing_qc", "Pflichtfeld (Version 2) darf nicht leer sein")
    else:
        # Legacy: V2-only-Felder duerfen nicht vorhanden sein - auch nicht als null oder leer.
        # Das gilt insbesondere fuer `operating_state`: Legacy-Manifeste lehnen den Schluessel
        # ab, auch wenn sein Wert null ist (Befund I).
        for key in ("run_id", "operating_state", "timing_qc", "predecessor", "nachtraege", "rew_versions", "rew_settings",
                    "device_settings", "device_captures", "resume_events", "resume_warnings", "mic_calibration", "start_checks"):
            if key in data:
                bad(key, "nur in Version 2 zulaessig")

    # Bewusste Unterscheidung (V2): `operating_state: null` ist fuer noch unvollstaendige
    # bzw. unterbrochene Sessions erlaubt. Der Betriebszustand wird beim --resume
    # verbindlich neu abgefragt (main() -> prompt_operating_state), statt ihn stillschweigend
    # zu uebernehmen. Anders als `timing_qc` (unten), das in V2 niemals null sein darf.
    operating = data.get("operating_state")
    if operating is not None:
        if not isinstance(operating, dict):
            bad("operating_state", "muss Objekt oder leer sein")
        if set(operating) != {"door_state", "saxx_lpf", "dynamic_eq"}:
            bad("operating_state", "Schluessel unvollstaendig oder unzulaessig")
        text("operating_state.door_state", operating["door_state"], nonempty=True)
        text("operating_state.saxx_lpf", operating["saxx_lpf"], allowed=SAXX_LPF_CHOICES)
        text("operating_state.dynamic_eq", operating["dynamic_eq"], allowed=DYNAMIC_EQ_CHOICES)

    timing = data.get("timing_qc")
    if timing is not None:
        if not isinstance(timing, dict):
            bad("timing_qc", "muss Objekt oder leer sein")
        if set(timing) != {"status", "reason"}:
            bad("timing_qc", "Schluessel unvollstaendig oder unzulaessig")
        text("timing_qc.status", timing["status"], allowed=tuple(s.value for s in TimingQcStatus))
        text("timing_qc.reason", timing["reason"], nonempty=True)

    pred = data.get("predecessor")
    if pred is not None:
        if not isinstance(pred, dict):
            bad("predecessor", "muss Objekt oder leer sein")
        allowed_keys = {"path", "sha256", "manifest_version", "entries_inherited"}
        if not {"path", "sha256"} <= set(pred) or not set(pred) <= allowed_keys:
            bad("predecessor", "Schluessel unvollstaendig oder unzulaessig")
        text("predecessor.path", pred["path"], nonempty=True)
        text("predecessor.sha256", pred["sha256"], nonempty=True)
        if not re.fullmatch(r"[0-9a-f]{64}", pred["sha256"]):
            bad("predecessor.sha256", "kein SHA-256-Wert")
        # Ganzzahl-Typ erzwingen: JSON 1.0 (Float) wuerde sonst gegen 1 verglichen und
        # stillschweigend als Legacy-Version akzeptiert. In Version 2 ist das Feld Pflicht.
        if "manifest_version" in pred:
            pred_version = pred["manifest_version"]
            if isinstance(pred_version, bool) or not isinstance(pred_version, int) or pred_version not in SUPPORTED_MANIFEST_VERSIONS:
                bad("predecessor.manifest_version", "nicht unterstuetzte Version (nur Ganzzahl)")
        elif strict:
            bad("predecessor.manifest_version", "Pflichtfeld fehlt (Version 2)")
        if "entries_inherited" in pred and (
            isinstance(pred["entries_inherited"], bool)
            or not isinstance(pred["entries_inherited"], int)
            or pred["entries_inherited"] < 0
        ):
            bad("predecessor.entries_inherited", "muss nichtnegative Ganzzahl sein")

    warnings = data.get("resume_warnings", [])
    if not isinstance(warnings, list) or not all(isinstance(w, str) and w.strip() for w in warnings):
        bad("resume_warnings", "muss Liste von Hinweisen (Text) sein")
    if "start_checks" in data:
        checks = data["start_checks"]
        if not isinstance(checks, list) or not all(
            isinstance(item, dict) and item.get("status") in ("bestätigt", "nicht geprüft", "offen")
            for item in checks
        ):
            bad("start_checks", "Liste von Startprüfungen erwartet")
    if "mic_calibration" in data:
        try:
            mic.validate(data["mic_calibration"])
        except ValueError as exc:
            bad("mic_calibration", str(exc))
    resume_events = data.get("resume_events", [])
    if not isinstance(resume_events, list) or not all(isinstance(t, str) and t.strip() for t in resume_events):
        bad("resume_events", "muss Liste von Zeitpunkten (Text) sein")

    rew_versions = data.get("rew_versions", [])
    list_of_dicts("rew_versions", rew_versions)
    for item in rew_versions:
        if set(item) != {"version", "seen_at"}:
            bad("rew_versions", "Schluessel unvollstaendig oder unzulaessig")
        text("rew_versions.version", item["version"], nonempty=True)
        text("rew_versions.seen_at", item["seen_at"], nonempty=True)

    captures = data.get("device_captures", [])
    list_of_dicts("device_captures", captures)
    for item in captures:
        base = {"device", "file", "lines", "read_at", "reason"}
        # sha256 seit 07.12.2026, aeltere Manifeste haben es nicht.
        if set(item) not in (base, base | {"sha256"}):
            bad("device_captures", "Schluessel unvollstaendig oder unzulaessig")
        if "sha256" in item and not (isinstance(item["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
            bad("device_captures.sha256", "kein SHA-256-Wert")
        text("device_captures.device", item["device"], allowed=("saxx", "mosconi"))
        if not isinstance(item["lines"], list) or any(not isinstance(x, str) for x in item["lines"]):
            bad("device_captures.lines", "muss Liste von Texten sein")
    device_settings = data.get("device_settings")
    if device_settings is not None and (
        not isinstance(device_settings, dict)
        or any(not isinstance(k, str) or not isinstance(v, str) for k, v in device_settings.items())
    ):
        bad("device_settings", "muss Objekt mit Textwerten oder null sein")
    rew_settings = data.get("rew_settings", [])
    list_of_dicts("rew_settings", rew_settings)
    for item in rew_settings:
        if set(item) != {"settings", "seen_at"}:
            bad("rew_settings", "Schluessel unvollstaendig oder unzulaessig")
        text("rew_settings.seen_at", item["seen_at"], nonempty=True)
        stored = item["settings"]
        if not isinstance(stored, dict) or set(stored) != {"figures", "input_polynomial", "output_polynomial"}:
            bad("rew_settings.settings", "Schluessel unvollstaendig oder unzulaessig")
        for key, value in stored.items():
            if value is not None and not isinstance(value, dict):
                bad(f"rew_settings.settings.{key}", "muss Objekt oder null sein")

    nachtraege = data.get("nachtraege", [])
    list_of_dicts("nachtraege", nachtraege)
    for item in nachtraege:
        if set(item) != {"source", "target", "text", "timestamp"}:
            bad("nachtraege", "Schluessel unvollstaendig oder unzulaessig")
        text("nachtraege.source", item["source"], allowed=("nachtrag",))
        text("nachtraege.target", item["target"], nonempty=True)
        text("nachtraege.text", item["text"], nonempty=True)
        text("nachtraege.timestamp", item["timestamp"], nonempty=True)

    # --- Eintraege ------------------------------------------------------------
    for index, entry in enumerate(raw_entries):
        where = f"entries[{index}]."
        text(where + "measurement_name", entry.get("measurement_name"), nonempty=True)
        text(where + "position_id", entry.get("position_id"), nonempty=True)
        for key in ("channel", "aba_state", "uuid", "detection_status", "smart453_preset"):
            if required(key, entry):
                text(where + key, entry[key], nullable=True)
        if data["profile"] == "session2b":
            try:
                expected_name = build_measurement_name(
                    PROFILES["session2b"], entry["position_id"], entry.get("channel"), entry.get("aba_state")
                )
            except ValueError as exc:
                bad(where + "channel", str(exc))
            else:
                if entry["measurement_name"] != expected_name:
                    bad(where + "measurement_name", "widerspricht Session 2b")
        for key in ("notes_text", "timestamp"):
            if required(key, entry):
                text(where + key, entry[key])
        if required("status", entry):
            text(where + "status", entry["status"], allowed=("completed", "skipped"))
        for key in ("qc_findings", "metadata_findings"):
            if required(key, entry):
                list_of_dicts(where + key, entry[key])
        # Jedes Element von metadata_findings strukturell pruefen (analog nachtraege).
        for item_index, item in enumerate(entry.get("metadata_findings", [])):
            item_where = f"{where}metadata_findings[{item_index}]."
            if set(item) != {"field", "problem", "message"}:
                bad(item_where.rstrip("."), "Schluessel unvollstaendig oder unzulaessig")
            text(item_where + "field", item["field"], nonempty=True)
            text(item_where + "problem", item["problem"], allowed=("fehlend", "ungueltig", "widerspruechlich"))
            text(item_where + "message", item["message"], nonempty=True)
        if required("kef_snapshot", entry):
            dict_or_none(where + "kef_snapshot", entry["kef_snapshot"])
        # Spaeter ergaenzt (05.12.2026): auch in Version 2 optional, damit
        # vorher geschriebene Manifeste lesbar bleiben.
        if "rew_write" in entry:
            text(where + "rew_write", entry["rew_write"], nullable=True)
        for key in ("rew_chain", "rew_channel_before", "rew_provenance"):
            if key in entry:
                dict_or_none(where + key, entry[key])
        if entry.get("audio") is not None:
            dict_or_none(where + "audio", entry["audio"])
            try:
                pruefe_eintrag(entry["audio"])
                if data["profile"] != "wohnzimmer" or data.get("dry_run") or entry.get("status") != "completed":
                    raise ValueError("Audio nur für übernommene Wohnzimmermessungen")
                name = build_measurement_name(PROFILES["wohnzimmer"], entry["position_id"],
                                              entry.get("channel"), entry.get("aba_state"))
                if name != entry["measurement_name"] or name != entry["audio"]["messung"]:
                    raise ValueError(f"Messname und Mitschnitt müssen zu {name} gehören")
            except ValueError as exc:
                bad(where + "audio", str(exc))
        if "discarded_attempts" in entry:
            value = entry["discarded_attempts"]
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                bad(where + "discarded_attempts", "muss ganze Zahl >= 0 oder null sein")


def load_manifest(path: str | Path) -> SessionManifest:
    """Liest ein zuvor geschriebenes `session_manifest.json` fuer `--resume`
    wieder ein. Fehlende Felder (z. B. `status` in einem vor dieser Funktion
    geschriebenen Manifest) werden mit einem sinnvollen Default aufgefuellt:
    ein Eintrag ohne `status`-Feld stammt aus einer Version, die nur
    bestaetigte Schritte protokolliert hat, gilt also als "completed"."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ManifestReadError("Manifest-Wurzel ist kein Objekt")
    version = data.get("manifest_version", LEGACY_MANIFEST_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version not in SUPPORTED_MANIFEST_VERSIONS:
        raise ManifestReadError(
            f"manifest_version {version!r} nicht unterstuetzt (erlaubt: {', '.join(map(str, SUPPORTED_MANIFEST_VERSIONS))})"
        )
    if not isinstance(data.get("profile"), str):
        raise ManifestReadError("profile fehlt oder ist kein Text")
    raw_entries = data.get("entries", [])
    if not isinstance(raw_entries, list) or any(not isinstance(e, dict) for e in raw_entries):
        raise ManifestReadError("entries ist keine Liste von Eintraegen")
    _validate_manifest_schema(data, raw_entries)
    try:
        pruefe_auftraege(Path(path), raw_entries)
    except (OSError, ValueError) as exc:
        raise ManifestReadError(f"Audiozuordnung prüfen: {exc}") from exc
    entries = [
        SessionManifestEntry(
            measurement_name=e["measurement_name"],
            position_id=e["position_id"],
            channel=e.get("channel"),
            aba_state=e.get("aba_state"),
            uuid=e.get("uuid"),
            detection_status=e.get("detection_status"),
            qc_findings=e.get("qc_findings", []),
            kef_snapshot=e.get("kef_snapshot"),
            smart453_preset=e.get("smart453_preset"),
            notes_text=e.get("notes_text", ""),
            timestamp=e.get("timestamp", ""),
            status=e.get("status", "completed"),
            metadata_findings=e.get("metadata_findings", []),
            rew_write=e.get("rew_write"),
            rew_chain=e.get("rew_chain"),
            rew_channel_before=e.get("rew_channel_before"),
            rew_provenance=e.get("rew_provenance"),
            discarded_attempts=e.get("discarded_attempts"),
            audio=e.get("audio"),
        )
        for e in data.get("entries", [])
    ]
    return SessionManifest(
        profile=data["profile"],
        dry_run=data.get("dry_run"),
        created_at=data.get("created_at", _now_iso()),
        entries=entries,
        use_aba=data.get("use_aba", False),
        port_state=data.get("port_state"),
        signal_path=data.get("signal_path"),
        block=data.get("block"),
        setup_notes=data.get("setup_notes"),
        mic_calibration=data.get("mic_calibration"),
        start_checks=data.get("start_checks", []),
        # Fehlt das Versionsfeld, ist das Manifest Legacy. Die uebrigen Paket-B-Felder
        # bleiben dann bewusst None bzw. leer - keine stillen Defaults.
        manifest_version=version,
        run_id=data.get("run_id"),
        operating_state=data.get("operating_state"),
        timing_qc=data.get("timing_qc"),
        predecessor=data.get("predecessor"),
        nachtraege=data.get("nachtraege", []),
        rew_versions=data.get("rew_versions", []),
        rew_settings=data.get("rew_settings", []),
        device_settings=data.get("device_settings"),
        device_captures=data.get("device_captures", []),
        resume_warnings=data.get("resume_warnings", []),
        # Version-2-Manifest aus der Zeit vor #147: fruehere Fortsetzungen wurden nicht
        # protokolliert. Der Platzhalter macht das dauerhaft sichtbar (L+R nicht bewertbar).
        resume_events=data["resume_events"] if "resume_events" in data
        else ([] if version == LEGACY_MANIFEST_VERSION else [RESUME_EVENTS_UNKNOWN]),
    )


def add_nachtrag(
    manifest: SessionManifest, target_measurement_name: str, text: str, *, timestamp: str | None = None
) -> dict[str, str]:
    """Fuegt eine nachtraegliche Angabe zu einer bestehenden Messung hinzu.

    Die Angabe wird separat in `manifest.nachtraege` gefuehrt (source "nachtrag",
    mit Zeitstempel). Historische Eintraege werden nicht veraendert und gelten
    durch den Nachtrag nicht als vollstaendig dokumentiert.

    Hinweis (Paket B): Es gibt KEINE CLI-Funktion fuer Nachtraege. Die Funktion ist
    nur ueber die Python-API aufrufbar; `nachtraege` wird beim Laden validiert, aber
    nicht ueber `main()` erfasst. Eine CLI ist ein eigener Schritt (ausserhalb Paket B)."""
    if not text.strip():
        raise ValueError("Nachtrag ist leer")
    if not any(e.measurement_name == target_measurement_name for e in manifest.entries):
        raise ValueError(f"Nachtrag verweist auf unbekannte Messung {target_measurement_name!r}")
    item = {
        "source": "nachtrag",
        "target": target_measurement_name,
        "text": text.strip(),
        "timestamp": timestamp or _now_iso(),
    }
    manifest.nachtraege.append(item)
    return item


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Hauptablauf
# ---------------------------------------------------------------------------


def _detect_and_qc(
    *,
    client: ReadOnlyRewClient,
    known_uuids: set[str],
    qc_thresholds: QcThresholds,
    dry_run: bool,
    print_fn: Callable[[str], None],
    choose_fn: Callable[[list[RewMeasurementMeta]], RewMeasurementMeta | None] | None = None,
    seen_messages: set[str] | None = None,
) -> tuple[IdDetectionResult, list[QcFinding], dict[str, Any], set[str]]:
    """Fuehrt ID-Erkennung und Sofort-QC fuer EINE bestaetigte Messung aus.

    Liefert zusaetzlich das aktualisierte `known_uuids`-Set zurueck (immer
    alle aktuell in REW sichtbaren UUIDs, nicht nur die zugeordnete eine) -
    das macht wiederholte Sweeps robust: eine verworfene Wiederholung taucht
    beim naechsten Diff nicht faelschlich als zweite "neue" Messung auf.
    """
    if dry_run:
        print_fn("(--dry-run: keine echte REW-Abfrage)")
        return IdDetectionResult([], "none_found"), [], {}, known_uuids

    try:
        current = client.list_measurements()
    except RewApiError as exc:
        print_fn(f"WARNUNG: REW-API nicht erreichbar ({exc}) - ID-Erkennung ausgelassen.")
        return IdDetectionResult([], "none_found"), [], {}, known_uuids

    id_result = detect_new_measurement(known_uuids, current)
    updated_known = {m.uuid for m in current}

    if id_result.status == "none_found":
        print_fn("WARNUNG: keine neue Messung in REW erkannt.")
        return id_result, [], {}, updated_known
    qc_findings: list[QcFinding] = []
    if id_result.status == "multiple_found":
        print_fn(
            f"WARNUNG: {len(id_result.new_measurements)} neue Messungen erkannt - "
            "bitte manuell zuordnen, automatische QC wird ausgelassen."
        )
        chosen = choose_fn(id_result.new_measurements) if choose_fn is not None else None
        if chosen is None:
            return id_result, [], {}, updated_known
        # In REW angeklickt: eindeutig, die Zuordnung bleibt im Manifest nachvollziehbar.
        qc_findings.append(
            QcFinding(
                "ok", "id_assignment",
                f"von Hand in REW ausgewaehlt ({chosen.uuid}, {len(id_result.new_measurements)} neue Messungen)",
            )
        )
        id_result = IdDetectionResult([chosen], "ok")

    measurement = id_result.new_measurements[0]
    qc_data: dict[str, Any] = {"rew_meta_raw": measurement.raw}

    try:
        freq_response = client.get_frequency_response(measurement.uuid)
        require_spl(freq_response, measurement.title or measurement.uuid)
        qc_data["spl_db"] = np.asarray(freq_response["spl_db"], dtype=np.float64)
        qc_data["freq_hz"] = np.asarray(freq_response["freq_hz"], dtype=np.float64)
    except RewApiError as exc:
        # Kein stilles "completed": fehlt der Frequenzgang, fragt die Session nach.
        qc_findings.append(
            QcFinding("warning", "frequency_response", f"Frequenzgang nicht abrufbar ({exc}) - SPL-QC ausgelassen")
        )

    try:
        ir_response = client.get_impulse_response(measurement.uuid)
        ir = ir_response["samples"]
        qc_data["ir_samples"] = ir
        # Sicherheitsregel 13.12.2026: dauerhafte Identitaet fuer die Revalidierung in import-rew.
        try:
            qc_data["identitaet"] = measurement_identity(measurement.raw, ir_response)
        except (KeyError, TypeError, ValueError):
            qc_data["identitaet"] = None
        # Am echten REW V5.20.13 belegt (28.11.2026): die API liefert die IR
        # auf Peak 1.0 normiert (unit "percent"). `check_clipping` wuerde
        # dann immer 0 dBFS melden - Clipping ist aus der IR nicht pruefbar
        # (raum_akustik.md Abschnitt 15.6, offener Punkt 21).
        qc_findings.append(
            QcFinding(
                "warning",
                "clipping",
                "aus der REW-Impulsantwort nicht pruefbar (REW normiert auf Peak) - "
                "Eingangspegel in REW selbst kontrollieren",
            )
        )
        # REW-IR: t=0 (Peak-Bezug) liegt bei Index -startTime/sampleInterval.
        # Das Rauschsegment endet sicher davor (Abstand PRETRIGGER_GUARD_S).
        t0_index = int(round(
            -require_finite_number(ir_response.get("start_time_s"), "start_time_s") / ir_response["sample_interval_s"]
        ))
        guard = int(round(PRETRIGGER_GUARD_S / ir_response["sample_interval_s"]))
        qc_findings.append(
            check_pretrigger_noise(ir, qc_thresholds, pretrigger_end=t0_index - guard)
        )
        qc_findings.append(check_timing_reference(ir_response.get("timing_reference")))
        qc_data["timing_kind"] = classify_timing_reference(ir_response.get("timing_reference"))
    except RewApiError as exc:
        # Ohne IR fehlen SNR- und Timing-Pruefung: Rueckfrage statt stillem "completed".
        qc_findings.append(
            QcFinding("warning", "impulse_response", f"Impulsantwort nicht abrufbar ({exc}) - IR-QC ausgelassen")
        )

    try:
        windows = client.get_ir_windows(measurement.uuid)
        qc_data["windows"] = windows.get("raw")
        qc_findings.append(check_ir_windows(windows))
    except RewApiError as exc:
        qc_findings.append(
            QcFinding(
                "warning",
                "ir_windows",
                f"REW-Fensterung nicht abrufbar ({exc}) - import-rew setzt den Endpunkt voraus",
            )
        )

    eq_getter = getattr(client, "get_measurement_eq", None)
    if callable(eq_getter):
        try:
            qc_data["rew_eq"] = eq_getter(measurement.uuid)
        except (RewApiError, OSError, ValueError) as exc:
            print_fn(f"Hinweis: REW-Equalizer der Messung nicht abrufbar ({exc}).")

    if seen_messages is not None:
        qc_findings.extend(new_rew_message_findings(client, seen_messages, print_fn))

    for finding in qc_findings:
        print_fn(str(finding))

    return id_result, qc_findings, qc_data, updated_known


def _message_key(kind: str, item: dict[str, Any]) -> str:
    return json.dumps([kind, item.get("time"), item.get("title"), item.get("message")], ensure_ascii=False)


def read_rew_message_keys(client: Any, *, strict: bool = False) -> set[str]:
    """Bereits vorhandene REW-Meldungen (Ausgangsstand vor dem ersten Sweep)."""
    getter = getattr(client, "get_rew_messages", None)
    if not callable(getter):
        if strict:
            raise RewApiError("REW-Meldungen nicht abrufbar.")
        return set()
    try:
        messages: Any = getter()
    except (RewApiError, OSError, ValueError):
        if strict:
            raise
        return set()
    return {_message_key(kind, item) for kind, items in messages.items() for item in items}


def new_rew_message_findings(
    client: Any, seen: set[str], print_fn: Callable[[str], None] = print
) -> list[QcFinding]:
    """Neue Warnungen/Fehler, die REW seit dem letzten Abruf gemeldet hat, als QC-Befund.

    Jede neue Meldung loest die Uebernehmen/Verwerfen-Rueckfrage aus. `seen`
    wird ergaenzt, damit dieselbe Meldung nicht bei jedem Sweep erneut erscheint."""
    getter = getattr(client, "get_rew_messages", None)
    if not callable(getter):
        return []
    try:
        messages: Any = getter()
    except (RewApiError, OSError, ValueError) as exc:
        print_fn(f"Hinweis: REW-Meldungen nicht abrufbar ({exc}).")
        return []
    findings: list[QcFinding] = []
    for kind, items in messages.items():
        label = "Fehler" if kind == "errors" else "Warnung"
        for item in items:
            key = _message_key(kind, item)
            if key in seen:
                continue
            seen.add(key)
            text = " - ".join(str(item.get(k)) for k in ("title", "message") if item.get(k))
            findings.append(QcFinding("warning", "rew_meldung", f"REW-{label}: {text or 'ohne Text'}"))
    return findings


# Sofort-QC-Befunde, die beim Messtag immer erscheinen und deshalb KEINE
# Rueckfrage ausloesen: Clipping ist aus der peak-normierten REW-IR nie
# pruefbar; ein unbelegter (z. B. englischer) Timing-Text ist ein Hinweis.
# Ein fehlender timingReference-Wert (None) zaehlt ebenfalls als unbelegt
# (Warnung im Manifest, aber keine Rueckfrage bei jedem Sweep).
# Die A2-Drift-Warnung beschreibt die Anlage, nicht einen fehlerhaften Sweep:
# A2 wird nach Rev. 32 uebernommen, deshalb ebenfalls keine Verwerfen-Rueckfrage.
EXPECTED_WARNING_CHECKS: tuple[str, ...] = ("clipping", "aba_drift")

KEEP_OR_DISCARD_PROMPT = "[Enter]=uebernehmen  [w]=verwerfen und Sweep wiederholen > "

# #147: Was read_kef_snapshot liefern muss, damit der KEF-Zustand als belegt gilt.
KEF_EXPECTED_KEYS: tuple[str, ...] = (
    "volume", "desk_mode", "wall_mode", "phase_correction", "high_pass", "sub_polarity", "bass_extension",
)
# Zustandsangaben, die die Session NICHT automatisch belegen kann. Sie werden im
# Zustandsnachweis ausdruecklich als ungeprueft genannt, nie als uebereinstimmend.
NOT_AUTOMATICALLY_VERIFIED: tuple[str, ...] = (
    "KEF-Feinparameter (dB-/Hz-Werte zu Desk/Wall/Hoehen, Hochpass- und Sub-Frequenz, Sub-Pegel): "
    "aiokef liefert laut Doku nur Schalterstellungen (unverifiziert)",
    "Saxx-Zustand: nur dokumentarische Angabe, kein ausgelesener Hardware-Nachweis",
    "Mikrofonposition: nicht automatisch verifizierbar",
    "L/R-Kanalzuordnung: eine Vertauschung bleibt in der symmetrischen Summenpruefung unentdeckt",
)


def state_change_reasons(
    rew_chain_changed: list[str],
    kef_before: dict[str, Any] | None,
    kef_after: dict[str, Any] | None,
    *,
    kef_expected: bool,
    chain_before: dict[str, Any] | None = None,
    chain_after: dict[str, Any] | None = None,
    chain_expected: bool = False,
) -> list[str]:
    """Gruende, eine Messung wegen unbestimmten Betriebszustands NICHT zu uebernehmen
    (#147, Regel 19): REW-Messkette oder KEF-Zustand vor und nach dem Sweep verschieden,
    oder eine erwartete Abfrage (REW-Kette, KEF) ist ausgefallen bzw. unvollstaendig.
    Der Sweep lief dann in keinem belegten Zustand; auch als einzelne L-/R-Messung nicht
    verwendbar. Eine fehlende erwartete Angabe gilt nie als Uebereinstimmung."""
    reasons: list[str] = []
    if rew_chain_changed:
        reasons.append(
            "REW-Messkette vor/nach dem Sweep verschieden (" + ", ".join(rew_chain_changed) + ") - Zustand unbestimmt"
        )
    if chain_expected:
        for label, chain in (("vor", chain_before), ("nach", chain_after)):
            missing = chain_field_status(chain)["fehlend"]
            if chain is None:
                reasons.append(f"REW-Messkette {label} dem Sweep nicht abrufbar - Zustand nicht belegt")
            elif missing:
                reasons.append(
                    f"REW-Messkette {label} dem Sweep unvollstaendig (fehlt: {', '.join(missing)}) - Zustand nicht belegt"
                )
    if kef_expected:
        if kef_before is None or kef_after is None:
            reasons.append(
                "KEF-Zustand vor oder nach dem Sweep nicht abrufbar - Zustand nicht belegt "
                "(ohne --kef-host neu starten, wenn die KEF dauerhaft nicht erreichbar ist)"
            )
        elif any(kef_before.get(k) is None or kef_after.get(k) is None for k in KEF_EXPECTED_KEYS):
            missing = sorted(k for k in KEF_EXPECTED_KEYS if kef_before.get(k) is None or kef_after.get(k) is None)
            reasons.append(f"KEF-Zustand unvollstaendig (fehlt: {', '.join(missing)}) - Zustand nicht belegt")
        elif kef_before != kef_after:
            diff = sorted(k for k in set(kef_before) | set(kef_after) if kef_before.get(k) != kef_after.get(k))
            reasons.append(f"KEF-Zustand vor/nach dem Sweep verschieden ({', '.join(diff)}) - Zustand unbestimmt")
    return reasons


def _review_finding(severity: str | None, check: str | None) -> bool:
    return severity != "ok" and not (severity == "warning" and check in EXPECTED_WARNING_CHECKS)


def saved_findings(entry: SessionManifestEntry) -> bool:
    """Gespeicherte Hinweise zur Durchsicht, ohne die Übernahme neu zu bewerten."""
    return entry.status == "completed" and (
        bool(entry.metadata_findings)
        or any(_review_finding(f.get("severity"), f.get("check")) for f in entry.qc_findings)
    )


def _saved_progress(progress: Callable[[str, Any], None], entry: SessionManifestEntry) -> None:
    progress("saved", (entry.measurement_name, entry.status))
    if saved_findings(entry):
        progress("flagged", entry.measurement_name)


def _quality_progress(progress: Callable[[str, Any], None], detection: IdDetectionResult,
                      reasons: list[str]) -> None:
    progress("quality", tuple(reasons))
    progress("foreground", "session" if detection.status == "ok" else "rew")


def discard_reasons(
    id_result: IdDetectionResult,
    qc_findings: list[QcFinding],
    metadata_findings: list[MetadataFinding],
    qc_data: dict[str, Any],
) -> list[str]:
    """Gruende, einen gerade bestaetigten Sweep vor dem Eintrag ins Manifest
    zur Verwerfung anzubieten (Fable-Review 3, Befund 2). Leer = keine Rueckfrage."""
    reasons: list[str] = []
    if id_result.status != "ok":
        reasons.append(f"keine eindeutige REW-Messung ({id_result.status}) - ohne UUID bricht import-rew ab")
    for finding in qc_findings:
        if not _review_finding(finding.severity, finding.check):
            continue
        if finding.check == "timing_reference" and qc_data.get("timing_kind") == "unknown":
            continue
        reasons.append(f"{finding.check}: {finding.message}")
    for finding in metadata_findings:
        reasons.append(f"Metadaten {finding.field}: {finding.message}")
    return reasons


SELECT_IN_REW_PROMPT = "Zugehoerige Messung in REW anklicken, dann [Enter]  [w]=verwerfen > "


def make_rew_selection_chooser(
    client: Any, input_fn: Callable[[str], str], print_fn: Callable[[str], None]
) -> Callable[[list[RewMeasurementMeta]], RewMeasurementMeta | None] | None:
    """Bei mehreren neuen Messungen: Nutzer klickt die richtige in REW an, die
    Session liest die ausgewaehlte UUID (nur GET). Ohne Lesezugriff: None."""
    getter = getattr(client, "get_selected_uuid", None)
    if not callable(getter):
        return None

    def choose(candidates: list[RewMeasurementMeta]) -> RewMeasurementMeta | None:
        by_uuid = {m.uuid: m for m in candidates}
        for m in candidates:
            print_fn(f"  neu: {m.title or '(ohne Titel)'} ({m.uuid})")
        while True:
            if input_fn(SELECT_IN_REW_PROMPT).strip().lower() == "w":
                return None
            try:
                selected: Any = getter()
            except (RewApiError, OSError, ValueError) as exc:
                print_fn(f"Auswahl in REW nicht lesbar ({exc}).")
                continue
            if selected in by_uuid:
                return by_uuid[selected]
            print_fn("Die in REW ausgewaehlte Messung gehoert nicht zu den neuen Messungen - bitte erneut waehlen.")

    return choose


class SessionInterrupted(Exception):
    """Nutzer hat an einer beliebigen Eingabe 'q' gewaehlt (Pause/Abbruch)."""


def quit_aware(input_fn: Callable[[str], str]) -> Callable[[str], str]:
    """Jede Eingabe 'q' beendet die Session sauber (Manifest gespeichert,
    Fortsetzung jederzeit moeglich). Die Aktionsfrage behandelt 'q' selbst."""

    def ask(prompt: str) -> str:
        answer = input_fn(prompt)
        if answer.strip().lower() == "q" and prompt != PROMPT_TEXT:
            raise SessionInterrupted
        return answer

    return ask


def _save_all(path: str | Path) -> str:
    return f"In REW jetzt Save all nach {Path(path).with_suffix('.mdat')}. Erst danach REW schließen."


def _resume_stock(client: Any, manifest: SessionManifest, manifest_path: str | Path,
                  ask: Callable[[str], str], show: Callable[[str], None]) -> list[RewMeasurementMeta]:
    show("Fortsetzung: Mikrofonposition, Lautstärke, Stopfen und Tür prüfen. "
         "Nach längerer Pause die angefangene Position neu messen.")
    done = [e for e in manifest.entries if e.status == "completed"]
    while True:
        current = client.list_measurements()
        ids = {m.uuid for m in current}
        missing = sum(not e.uuid or e.uuid not in ids for e in done)
        if not missing:
            return current
        show(f"{missing} abgeschlossene Messung(en) fehlen in REW. {Path(manifest_path).with_suffix('.mdat')} laden.")
        reply = ask("Enter = erneut prüfen, w = bewusst ohne fehlende Messungen weiter, q = Pause > ")
        if reply.strip().lower() == "w":
            warning = f"Fortgesetzt trotz {missing} fehlender REW-Messung(en). Vor Import wieder laden."
            manifest.resume_warnings.append(warning)
            show(warning)
            return current


def _fr_digest(data: dict[str, Any]) -> str:
    h = hashlib.sha256()
    for key in ("freq_hz", "spl_db"):
        a = np.asarray(data[key], dtype="<f8")
        h.update(str(a.shape).encode("ascii"))
        h.update(a.tobytes())
    return h.hexdigest()


def _reload_a1(client: Any, stock: list[RewMeasurementMeta], entry: SessionManifestEntry) -> dict[str, Any] | None:
    recorded = entry.rew_provenance or {}
    matches = [m for m in stock if m.uuid == entry.uuid]
    if len(matches) != 1 or not entry.uuid or not recorded.get("identitaet"):
        return None
    try:
        ir = client.get_impulse_response(entry.uuid)
        if measurement_identity(matches[0].raw, ir) != recorded["identitaet"]:
            return None
        fr = client.get_frequency_response(entry.uuid)
        # Die Prüfsumme umfasst Frequenzen und Werte, nicht die Einheit.
        require_spl(fr, entry.measurement_name)
        if _fr_digest(fr) == recorded.get("a1_fr_sha256"):
            return fr
    except (RewApiError, ValueError, TypeError, KeyError, OSError):
        pass
    return None


def _warn_triplet(manifest: SessionManifest, show: Callable[[str], None]) -> None:
    channels = {e.channel for e in manifest.entries if e.status == "completed" and e.aba_state == "B"
                and e.position_id == "P01"}
    if manifest.block == 3 and channels and not {"L", "R", "LR"} <= channels:
        show("Pause im B-Tripel an P01: Die L+R-Summenprüfung ist danach gesperrt.")


def print_resume_hint(manifest_path: str | Path, print_fn: Callable[[str], None] = print,
                      profile_name: str = "") -> None:
    print_fn(f"Pause: Manifest gespeichert unter {manifest_path}.")
    print_fn(_save_all(manifest_path))
    if profile_name == "sweep-vorabtest":
        print_fn(f"Vorabtest pausiert. Option 12 zum Fortsetzen. Manifest: {manifest_path}")
        return
    print_fn("")
    print_fn("Jederzeit fortsetzen, auch an einem")
    print_fn("anderen Tag: 'Gefuehrte Mess-Session starten.bat' -> Option 7 -> nur Enter (letzte Session),")
    print_fn(f"oder: python -m spatial_analyzer.guided_session --resume {str(manifest_path)!r}")
    print_fn("Geraete-Einstellungen werden beim Fortsetzen neu eingelesen bzw. bestaetigt.")


def prompt_keep_or_discard(
    reasons: list[str], input_fn: Callable[[str], str] = input, print_fn: Callable[[str], None] = print
) -> str:
    """'keep' oder 'discard'. Nur aufgerufen, wenn es Gruende gibt."""
    print_fn("Achtung, diese Messung hat Auffaelligkeiten:")
    for reason in reasons:
        print_fn(f"  - {reason}")
    while True:
        try:
            raw = input_fn(KEEP_OR_DISCARD_PROMPT)
        except EOFError as exc:
            # Keine Eingabe ist keine Freigabe: sauber pausieren, Messung nicht uebernehmen.
            raise SessionInterrupted from exc
        answer = raw.strip().lower()
        if answer == "":
            return "keep"
        if answer == "w":
            return "discard"
        print_fn(f"Unbekannte Eingabe {raw!r} - bitte [Enter] oder w verwenden.")


def _check_before_sweep(
    manifest: SessionManifest, manifest_path: str | Path, profile: SessionProfile,
    chain_before: dict[str, Any] | None, input_fn: Callable[[str], str], print_fn: Callable[[str], None],
    legacy_mic: bool, mic_announced: bool, mic_cache: Path | None, mic_angle: int | None,
    mic_reset: bool, start_cache: Path | None, start_reset: bool, needed: int,
) -> bool:
    """Mikrofon vor jedem Sweep, Startprüfung auch beim Fortsetzen."""
    check_start = start_cache is not None
    report = manifest.start_checks[-1] if manifest.start_checks else {}
    if not check_start and report.get("status") == "bestätigt":
        try:
            session_start.check_attempt(chain_before, manifest.block, report)
        except ValueError as exc:
            print_fn(f"Pause vor dem Sweep: {exc}")
            raise SessionInterrupted from exc
    elif not check_start and profile.name in ("wohnzimmer", "session2b"):
        sweep = (chain_before or {}).get("sweep")
        length = sweep.get("length") if isinstance(sweep, dict) else None
        if length != WOHNZIMMER_SWEEP_LAENGE:
            print_fn(f"WARNUNG vor dem Sweep: REW-Laenge {length or 'unbekannt'}, "
                     f"Messplan {WOHNZIMMER_SWEEP_LAENGE}. Vor dem Messen in REW pruefen.")
    if not legacy_mic and (mic_cache is not None or manifest.mic_calibration is not None):
        try:
            first_confirmation = manifest.mic_calibration is None
            reset_before_first = (check_start and start_reset and not manifest.entries)
            manifest.mic_calibration = mic.confirm(
                chain_before, None if reset_before_first else manifest.mic_calibration,
                mic_cache or Path(manifest_path).parent,
                input_fn, print_fn, mic_angle, mic_reset,
            )
            if first_confirmation or reset_before_first:
                manifest.write(manifest_path)
            if not mic_announced:
                print_fn(f"Mikrofonausrichtung {manifest.mic_calibration['orientation_deg']}°")
                if manifest.mic_calibration["mode"] == "uncalibrated":
                    print_fn(mic.LIMITS)
                mic_announced = True
        except (OSError, ValueError) as exc:
            print_fn(f"Pause vor dem Sweep: {exc}")
            raise SessionInterrupted from exc
    if start_cache is not None and not legacy_mic:
        try:
            if start_reset and any(e.status == "completed" for e in manifest.entries):
                raise ValueError("Messkette nicht mitten in der Reihe ersetzen.")
            previous = session_start.last_report(manifest.start_checks)
            if start_reset and not manifest.entries:
                previous = None
            if manifest.mic_calibration is None:
                raise ValueError("Keine Mikrofonbestätigung für diese Messreihe.")
            report = session_start.check(
                chain_before, route=manifest.signal_path or "USB", block=manifest.block,
                mic=manifest.mic_calibration, folder=start_cache, before=previous,
                ask=input_fn, show=print_fn, reset=start_reset, needed=needed,
            )
        except (OSError, ValueError) as exc:
            manifest.start_checks.append({"status": "offen", "grund": str(exc)})
            print_fn(f"Pause vor dem Sweep: {exc} Danach mit derselben Sitzung fortsetzen.")
            raise SessionInterrupted from exc
        manifest.start_checks.append(report)
        manifest.write(manifest_path)
    return mic_announced


def _start_progress(client: Any, manifest: SessionManifest, needed: int, chain: dict | None,
                    show: Callable[[str], None], progress: Callable[[str, Any], None],
                    window_start: bool, window_checks: dict | None = None) -> dict | None:
    if not window_start:
        if manifest.start_checks:
            progress("startup", manifest.start_checks[-1])
        return chain
    # Im Fenster können zwischen Vorschau und letzter Bestätigung mehrere Minuten liegen.
    from .session_preparation import verify

    report = session_start.last_report(manifest.start_checks)
    current = read_rew_chain(client, show, start=True)
    try:
        if manifest.block is None:
            raise ValueError("Fensterprüfung nur für einen Wohnzimmerblock.")
        verify(current, report or {}, manifest.block, needed, window_checks)
        if window_checks is not None and report is not None:
            if str(window_checks["manual"]["volume"]) != (manifest.device_settings or {}).get(_KEF_VOLUME):
                raise ValueError("KEF-Lautstärke seit der Vorbereitung geändert. Pegel erneut prüfen.")
            report["selbstpruefung"] = window_checks["manual"]
            report["testmessung"] = window_checks["test"]
    except (OSError, ValueError) as exc:
        manifest.start_checks.append({"status": "offen", "grund": str(exc)})
        show(f"Pause vor dem Sweep: {exc}")
        raise SessionInterrupted from exc
    progress("startup", report)
    return current


def _step_channel(
    manifest: SessionManifest, chain: dict[str, Any] | None, step: SessionStep,
) -> tuple[str | None, dict[str, Any] | None]:
    """ASIO bleibt manuell. Ein Treiberwechsel darf die Java-Prüfung nicht umgehen."""
    driver = _chain_driver(chain or {})
    start = manifest.start_checks[-1] if manifest.start_checks else {}
    previous = next((e for e in reversed(manifest.entries) if e.status == "completed"), None)
    known = (start.get("rew") or {}).get("driver") or start.get("driver")
    if not known and previous and previous.rew_chain:
        known = _chain_driver(previous.rew_chain)
    if known and str(known).upper() != driver:
        return "Treiber seit Beginn geändert oder nicht lesbar. Messkette wiederherstellen.", None
    if driver == "ASIO":
        return None, None
    if step.channel is None:
        return "Kein Sollkanal. Mit q pausieren und für A-B-A den passenden Block wählen.", None
    error = java_channel_error(chain, step.channel)
    if error or chain is None:
        return error, None
    return None, {key: chain[key] for key in _JAVA_ROLE_KEYS}


def _begin_measurement(
    client: ReadOnlyRewClient, writer: Any, known_uuids: set[str],
    check_ids: bool, print_fn: Callable[[str], None],
) -> None:
    # Ein Sweep aus der Einstellphase darf nicht nachträglich dem nun
    # passenden Ausgang zugeordnet werden. Bei unklarem Bestand pausieren.
    if check_ids and isinstance(client, ReadOnlyRewClient):
        try:
            known_uuids.update(client.measurement_ids())
        except RewApiError as exc:
            print_fn(f"Pause vor dem Sweep. REW-Bestand nicht prüfbar ({exc}).")
            raise SessionInterrupted from exc
    if isinstance(writer, RewNotesWriter):
        try:
            writer.begin_step()
        except (RewApiError, ValueError) as exc:
            print_fn(f"REW-Notes fuer diesen Schritt gesperrt: {exc}")


def _sweep_changes(
    manifest: SessionManifest, step: SessionStep, chain_before: dict[str, Any] | None,
    channel_before: dict[str, Any] | None, rew_chain: dict[str, Any] | None,
    print_fn: Callable[[str], None],
) -> tuple[list[str], list[str], str | None]:
    """Innerhalb eines Sweeps immer roh vergleichen. Nur zwischen zwei
    belegten Schritten ist der Ausgang laut Messplan variabel."""
    completed = (e for e in reversed(manifest.entries) if e.status == "completed")
    last = next(completed, None)
    # Bei einer Lücke im Altbestand bleibt die letzte gespeicherte Kette
    # der Vergleichspunkt. Der Eintrag ohne Kette erhält keinen Nachweis.
    previous = last if last and last.rew_chain else next((e for e in completed if e.rew_chain), None)
    previous_chain = previous.rew_chain if previous else None
    role_error = (java_role_error(channel_before, rew_chain, step.channel)
                  if channel_before is not None else None)
    changed_during = chain_changes(chain_before, rew_chain)
    if changed_during:
        finding = QcFinding(
            "warning",
            "chain_during_step",
            "REW-Messkette hat sich waehrend des Schritts geaendert "
            f"({', '.join(changed_during)}) - lief der Sweep mit den gespeicherten Einstellungen?",
        )
        print_fn(str(finding))  # harter Verwerfungsgrund ueber state_change_reasons (#147)
    changed_blocks = chain_changes(previous_chain, rew_chain)
    if ("java_output_channel" in changed_blocks and channel_before is not None
            and not role_error and previous is not None
            and not java_role_error(previous.rew_channel_before, previous_chain, previous.channel)):
        changed_blocks.remove("java_output_channel")
    if changed_blocks:
        reference = "vorigen Messung" if previous is last else "letzten Messung mit gespeicherter Kette"
        print_fn(
            f"WARNUNG: REW-Messkette gegenueber der {reference} geaendert: "
            f"{', '.join(changed_blocks)}. Vergleichbarkeit pruefen."
        )
    return changed_during, changed_blocks, role_error


def check_resume_mode(manifest: SessionManifest, dry_run: bool) -> None:
    """Nur einen eindeutig belegten, unveränderten Sitzungsmodus fortsetzen."""
    if manifest.dry_run is None:
        raise ValueError("Modus im alten Manifest fehlt. Trockenlauf oder echte Messung nicht feststellbar.")
    if manifest.dry_run is not dry_run:
        if manifest.dry_run:
            raise ValueError("Trockenlauf nur mit --dry-run fortsetzen. Für echte Messungen separat starten.")
        raise ValueError("Echte Sitzung nicht als Trockenlauf fortsetzen. Ohne --dry-run erneut öffnen.")


def _has_pending_audio(manifest: SessionManifest) -> bool:
    return any(e.audio is not None and astra_offen(e.audio) for e in manifest.entries)


def _reference_ids(client: Any) -> set[str]:
    if isinstance(client, ReadOnlyRewClient):
        return client.measurement_ids()  # Anders als list_measurements auch bei unlesbaren IDs strikt.
    rows = client.list_measurements()
    ids = {m.uuid for m in rows}
    if len(ids) != len(rows) or not all(ids):
        raise RewApiError("REW-Bestand nicht eindeutig.")
    return ids


def _prepare_references(
    audio: AudioBeobachtung, client: Any, manifest: SessionManifest, path: str | Path,
    profile: SessionProfile, plan: list[SessionStep], needed: int, known: set[str], resume: bool,
    ask: Callable[[str], str], show: Callable[[str], None], mic_cache: Path | None,
    mic_angle: int | None, mic_reset: bool, start_cache: Path | None, start_reset: bool,
    progress: Callable[[str, Any], None] | None, window_start: bool, window_checks: dict | None,
) -> list[RewMeasurementMeta] | None:
    """Drei eigene Referenzen vor dem Plan. Nie Notes schreiben oder Planeinträge erzeugen."""
    from .session_preparation import verify

    step = next((s for s in plan if s.position_id == "P01" and s.channel == "L"), None)
    remaining = needed + len(REFERENZEN)
    previous: set[str] = set()
    final_stock: list[RewMeasurementMeta] | None = None
    messages: set[str] = set()

    def start() -> None:
        if step is None or manifest.block is None or start_cache is None:
            raise ValueError("Für Referenzen sind ein Wohnzimmerblock und die Startprüfung erforderlich.")
        if manifest.mic_calibration is None and any(e.status == "completed" for e in manifest.entries):
            raise ValueError("Keine nachträgliche Mikrofonbestätigung für frühere Messungen.")
        stock = _resume_stock(client, manifest, path, ask, show) if resume else client.list_measurements()
        previous.update(m.uuid for m in stock)
        known.update(previous)
        messages.update(read_rew_message_keys(client, strict=True))
        chain = read_rew_chain(client, show, start=True)
        _check_before_sweep(manifest, path, profile, chain, ask, show, False, False,
                            mic_cache, mic_angle, mic_reset, start_cache, start_reset, remaining)
        if manifest.start_checks[-1]["status"] != "bestätigt" or not (manifest.mic_calibration or {}).get("file"):
            raise ValueError("Referenzen erfordern einen bestätigten Start mit Mikrofonkalibrierung.")
        if progress:
            _start_progress(client, manifest, remaining, chain, show, progress, window_start, window_checks)
            manifest.write(path)

    def check(chain: dict | None, free: int) -> None:
        if step is None or manifest.block is None:
            raise ValueError("P01 links fehlt im Block.")
        _check_before_sweep(manifest, path, profile, chain, ask, show, False, True,
                            mic_cache, mic_angle, False, None, False, free)
        problem, channel = _step_channel(manifest, chain, step)
        if problem or channel is None:
            raise ValueError(problem or "Referenzkanal nicht bestätigt.")
        verify(chain, manifest.start_checks[-1], manifest.block, free, window_checks)
        if read_rew_message_keys(client, strict=True) - messages:
            raise ValueError("Neue REW-Warnung oder Fehlermeldung. In REW prüfen.")

    def measure(ref: Referenz) -> None:
        nonlocal remaining, previous, final_stock
        before = read_rew_chain(client, show, start=True)
        check(before, remaining)
        # Alles bis zur Aufforderung ist Altbestand, auch ein Sweep aus der Einstellphase.
        baseline = _reference_ids(client)
        if not previous <= baseline:
            raise ValueError("REW-Bestand vor der Referenz unvollständig.")
        if before is None or before.get("stock_count") != len(baseline):
            raise ValueError("REW-Bestand seit der Platzprüfung geändert.")
        known.update(baseline)
        ask(f"{ref.name} jetzt einmal manuell in REW messen, nach Sweep-Ende Enter, q pausiert > ")
        after = read_rew_chain(client, show, start=True)
        current = _reference_ids(client)
        added = current - baseline
        if not baseline <= current or len(added) != 1 or added & known:
            raise ValueError(f"{ref.name}: genau eine neue REW-UUID bei unverändertem Altbestand erforderlich.")
        ref.uuid = next(iter(added))
        remaining -= 1
        check(after, remaining)
        if after is None or after.get("stock_count") != len(current):
            raise ValueError("REW-Bestand während der Nachprüfung geändert.")
        if chain_changes(before, after):
            raise ValueError(f"{ref.name}: Messkette während der Referenz geändert.")
        previous = current
        known.update(current)
        if remaining == needed:
            rows: list[RewMeasurementMeta] = client.list_measurements()
            if len(rows) != len(current) or {m.uuid for m in rows} != current:
                raise ValueError("REW-Bestand nach den Referenzen geändert.")
            final_stock = rows

    try:
        audio.vorbereiten(ask, show, start, measure)
        return final_stock
    except SessionInterrupted:
        raise
    except Exception as exc:
        show(f"Audiovorbereitung fehlgeschlagen: {exc}")
        raise SessionInterrupted from exc


def _plan_stock(client: Any, manifest: SessionManifest, path: str | Path, resume: bool, strict: bool,
                ask: Callable[[str], str], show: Callable[[str], None]) -> list[RewMeasurementMeta]:
    try:
        if resume:
            return _resume_stock(client, manifest, path, ask, show)
        return client.list_measurements()
    except RewApiError as exc:
        show(f"WARNUNG: REW-API nicht erreichbar ({exc}) - IDs werden nicht automatisch erkannt.")
        if resume or strict:
            show("Messungen nicht sicher abgrenzbar. Pause.")
            raise SessionInterrupted from exc
        return []


def _record_attempt(
    audio: AudioBeobachtung, name: str, input_fn: Callable[[str], str], print_fn: Callable[[str], None],
) -> tuple[UserAction, dict[str, Any]]:
    try:
        action, beobachtung = audio.aufnehmen(lambda: prompt_user_action(input_fn, print_fn), print_fn)
        beobachtung["messung"] = name
        return action, beobachtung
    except SessionInterrupted:
        raise
    except Exception as exc:
        print_fn(f"Audioaufnahme fehlgeschlagen, Schritt nicht übernommen: {exc}")
        raise SessionInterrupted from exc


def run_guided_session(
    profile: SessionProfile,
    *,
    use_aba: bool,
    client: ReadOnlyRewClient,
    manifest_path: str | Path,
    notes_dir: str | Path,
    kef_host: str | None,
    kef_client_factory: Callable[[str], Any] | None = None,
    qc_thresholds: QcThresholds | None = None,
    dry_run: bool,
    port_state: str | None = "stopfen_ein",
    signal_path: str | None = "USB",
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
    resume_manifest: SessionManifest | None = None,
    block: int | None = None,
    setup_notes: str | None = None,
    ask_setup_notes: bool = False,
    operating_state: OperatingState | None = None,
    predecessor: dict[str, Any] | None = None,
    run_id: str | None = None,
    rew_writer: Any = None,
    ask_device_settings: bool = False,
    device_dir: str | Path | None = None,
    mic_cache: Path | None = None,
    start_cache: Path | None = None,
    start_reset: bool = False,
    mic_angle: int | None = None,
    mic_reset: bool = False,
    ask_pause: bool = False,
    settings_cache: Path | None = None,
    initial_captures: dict[str, dict[str, object] | None] | None = None,
    audio: AudioBeobachtung | None = None,
    progress_fn: Callable[[str, Any], None] | None = None,
    window_start: bool = False,
    window_checks: dict | None = None,
) -> SessionManifest:
    """Führt eine komplette geführte Session über alle Positionen des
    Profils aus (oder bis `[q]` gedrückt wird) und schreibt dabei laufend
    das Manifest, damit bei einem Abbruch nichts verloren geht.

    Paket B: `operating_state` (Tuer-/Saxx-/Dynamic-EQ-Zustand) wird in alle
    neuen Messnotizen uebernommen; die Pflichtabfrage erfolgt in der CLI
    (`main`), nicht hier. Ein Legacy-Manifest (ohne Versionsfeld) wird nie
    beschrieben: die Fortsetzung entsteht als neues Manifest mit neuer
    `run_id` und `predecessor` (Pfad + SHA-256 des Vorgaengers). Ein
    vorhandener Zielpfad wird nie ueberschrieben (`FileExistsError`).

    `resume_manifest` (optional, siehe `load_manifest`/`--resume`): ein
    zuvor geschriebenes Manifest, dessen bereits mit `status == "completed"`
    markierte Schritte übersprungen werden; alle anderen Schritte (auch
    zuvor übersprungene) laufen wie gewohnt. Die zurückgegebene
    `SessionManifest`-Instanz ist in diesem Fall dieselbe (erweiterte)
    Instanz wie `resume_manifest`, nicht eine neue.

    `block` (1-4, nur `wohnzimmer`, siehe `BLOCKS`): muss zu `use_aba` und
    `port_state` passen (sonst `ValueError`) und gibt einen Sweep-Hinweis aus.
    `setup_notes`: freie Notiz fuer Manifest und Notes-Entwuerfe; bei einem
    Resume ersetzt ein uebergebener Wert die gespeicherte Notiz.
    `ask_setup_notes`: fragt (nur wenn `setup_notes` fehlt und kein Resume
    vorliegt) einmal per `input_fn` nach einer Notiz.
    `rew_writer` (z. B. `RewNotesWriter`): setzt Name und Notes jeder
    eindeutig erkannten Messung in REW; None = nicht schreiben."""
    if resume_manifest is not None:
        check_resume_mode(resume_manifest, dry_run)
    qc_thresholds = qc_thresholds or QcThresholds()
    block_spec: BlockSpec | None = None
    if block is not None:
        block_spec = resolve_block(profile, block)
        if use_aba != block_spec.use_aba or port_state != block_spec.port_state:
            raise ValueError(
                f"Block {block} verlangt use_aba={block_spec.use_aba} und port_state={block_spec.port_state!r} "
                f"(erhalten: use_aba={use_aba}, port_state={port_state!r})"
            )
    if profile.name == "session2b":
        if port_state != "offen" or signal_path not in SESSION2B_PATHS:
            raise ValueError("Session 2b erfordert offene Ports und KEFplayer oder APO")
    elif signal_path in SESSION2B_PATHS:
        raise ValueError("KEFplayer und APO sind nur fuer Session 2b vorgesehen")
    if resume_manifest is not None and "session2b" in (resume_manifest.profile, profile.name):
        if resume_manifest.profile != profile.name or resume_manifest.signal_path != signal_path:
            raise ValueError("Session 2b nur mit gleichem Profil und Messweg fortsetzen")
    plan = build_plan(profile, use_aba, block_spec)
    if audio is not None and (dry_run or profile.name != "wohnzimmer"):
        raise ValueError("Audiobeobachtung nur bei realer Wohnzimmer-Session")
    if audio is None and resume_manifest and _has_pending_audio(resume_manifest):
        print_fn("Pause: Offenen Astra-Auftrag mit --audio-sweep und --audio-geraet abschließen.")
        return resume_manifest

    if resume_manifest is not None and resume_manifest.is_legacy:
        # Legacy: das Vorgaenger-Manifest bleibt unangetastet; die Fortsetzung
        # laeuft in einem separaten Manifest mit neuer run_id weiter.
        if predecessor is None:
            raise ValueError("Fortsetzung eines Legacy-Manifests braucht predecessor-Angaben (Pfad, SHA-256)")
        if Path(manifest_path).exists() or Path(manifest_path).resolve() == Path(predecessor["path"]).resolve():
            raise FileExistsError(f"Zielpfad existiert bereits oder ist das Legacy-Manifest: {manifest_path}")
        successor = SessionManifest(
            profile=resume_manifest.profile,
            dry_run=dry_run,
            created_at=_now_iso(),
            use_aba=use_aba,
            port_state=port_state,
            signal_path=signal_path,
            block=block,
            setup_notes=resume_manifest.setup_notes,
            run_id=run_id or uuid4().hex,
            timing_qc=determine_timing_qc(legacy=True).to_dict(),
            predecessor=predecessor,
        )
        # Historische Eintraege werden unveraendert uebernommen (dieselben Objekte, nicht veraendert).
        successor.entries = list(resume_manifest.entries)
        resume_manifest = successor

    if resume_manifest is not None:
        manifest = resume_manifest
        if not dry_run:
            manifest.resume_events.append(_now_iso())
        manifest.use_aba = use_aba
        manifest.port_state = port_state
        manifest.signal_path = signal_path
        manifest.block = block
        if setup_notes is not None:
            manifest.setup_notes = setup_notes
        completed_keys = {
            (e.position_id, e.channel, e.aba_state) for e in manifest.entries if e.status == "completed"
        }
        total = len(plan)
        # Nur die Zusatzkontrolle auslassen. Historische Einträge bleiben unverändert.
        if block_spec and use_aba:
            for pos in block_spec.a1_right_positions:
                if (pos, "R", "A1") not in completed_keys and any(
                    p == pos and state in ("B", "A2") for p, _, state in completed_keys
                ):
                    plan = [s for s in plan if (s.position_id, s.channel, s.aba_state) != (pos, "R", "A1")]
                    warning = f"WARNUNG: A1_R an {pos} fehlt, rechte Kontrolle ohne Saxx nicht auswertbar."
                    print_fn(warning)
                    if warning not in manifest.resume_warnings:
                        manifest.resume_warnings.append(warning)
        remaining = [s for s in plan if (s.position_id, s.channel, s.aba_state) not in completed_keys]
        print_fn(f"Fortsetzung: {len(completed_keys)} von {total} Schritten bereits abgeschlossen.")
        if remaining:
            first = remaining[0]
            first_name = build_measurement_name(profile, first.position_id, first.channel, first.aba_state)
            print_fn(f"Fortsetzung bei: {first_name}")
        else:
            print_fn("Keine weiteren Schritte möglich." if len(plan) < total else
                     "Alle Schritte dieser Kampagne sind bereits abgeschlossen.")
    else:
        if Path(manifest_path).exists():
            raise FileExistsError(f"Zielpfad existiert bereits, wird nicht ueberschrieben: {manifest_path}")
        manifest = SessionManifest(
            profile=profile.name,
            dry_run=dry_run,
            created_at=_now_iso(),
            use_aba=use_aba,
            port_state=port_state,
            signal_path=signal_path,
            block=block,
            setup_notes=setup_notes,
            run_id=run_id or uuid4().hex,
            timing_qc=determine_timing_qc(legacy=False).to_dict(),
        )
        completed_keys = set()
    if progress_fn:
        names = tuple(build_measurement_name(profile, s.position_id, s.channel, s.aba_state) for s in plan)
        progress_fn("plan", (names, str(manifest_path), manifest.block))
        for entry in manifest.entries:
            if entry.status == "completed":
                _saved_progress(progress_fn, entry)
    check_start = (not dry_run and start_cache is not None
                   and (block_spec is not None or profile.name == "session2b"))
    direct = (not dry_run and profile.name == "wohnzimmer"
              and (block_spec is not None or callable(getattr(client, "get_chain_settings", None))))
    input_fn = quit_aware(input_fn)
    try:
        if operating_state is not None:
            manifest.operating_state = operating_state.to_dict()
        if resume_manifest is None and manifest.setup_notes is None and ask_setup_notes:
            manifest.setup_notes = prompt_setup_notes(input_fn)
        # Erstabfrage; bei einer Fortsetzung nur bestaetigen lassen (Geraete
        # koennen seit der Unterbrechung verstellt worden sein).
        if profile.settings_fields and ask_device_settings and (profile.name != "wohnzimmer" or block is not None):
            if profile.name == "wohnzimmer" and block is not None:
                manifest.device_settings = _block_settings(
                    profile, block, manifest.device_settings, settings_cache, input_fn, print_fn, window_checks
                )
            elif manifest.device_settings is None:
                manifest.device_settings = prompt_device_settings(profile.settings_fields, input_fn, print_fn)
            else:
                print_fn("Gespeicherte KEF-/Geraete-Einstellungen:")
                for key, value in manifest.device_settings.items():
                    print_fn(f"  {key}: {value}")
                if input_fn("Noch genau so? [Enter]=ja  [n]=neu eingeben > ").strip().lower() == "n":
                    manifest.device_settings = prompt_device_settings(profile.settings_fields, input_fn, print_fn)
            manifest.write(manifest_path)

        capture_start = len(manifest.device_captures)
        file_lpf: str | None = None

        def capture(kind: str, reason: str) -> None:
            nonlocal file_lpf
            if device_dir is None or dry_run:
                return
            if initial_captures and kind in initial_captures and reason in ("Sessionbeginn", "Fortsetzung"):
                result = initial_captures[kind]
            else:
                result = capture_device_settings(kind, device_dir, reason, input_fn, print_fn)
            if result is not None:
                if kind == "saxx":
                    lines = result["lines"]
                    file_lpf = _saxx_lpf(lines) if isinstance(lines, list) else None
                manifest.device_captures.append(result)
                manifest.write(manifest_path)

        # Zu Beginn und bei jeder Fortsetzung neu einlesen (Stand kann sich geaendert haben).
        for kind in profile.device_files:
            capture(kind, "Fortsetzung" if resume_manifest is not None else "Sessionbeginn")

        op_state = _operating_from_dict(manifest.operating_state)
        if op_state and file_lpf and op_state.saxx_lpf != file_lpf:
            print_fn(f"Widerspruch Saxx-LPF: Eingabe {op_state.saxx_lpf}, Datei {file_lpf}. Am Gerät prüfen.")
            if input_fn("Ist die abweichende Eingabe richtig? ja = bestätigen, sonst Pause > ").strip().lower() != "ja":
                raise SessionInterrupted
        if op_state is not None and op_state.dynamic_eq == "high active":
            print_fn(
                "WARNUNG: Dynamic EQ ist aktiv (high active) - alle Messnotizen dieser Session "
                "tragen diesen Betriebszustand."
            )
        # Timing-QC wird immer neu bestimmt, auch bei einer Fortsetzung: fehlt der Wert,
        # ist er ungueltig oder steht dort OK, gilt ohne belastbaren Nachweis INCONCLUSIVE.
        # Ein gespeichertes OK wird nie unveraendert uebernommen.
        # `stored_timing is not None` ist bewusst: bei einer neuen Session ist der Wert noch
        # nicht gesetzt (keine Meldung). Bei einer Fortsetzung ist er in V2 immer gesetzt
        # (Schema-Pflicht); die Meldung erscheint dann z. B. beim Herabstufen eines OK.
        stored_timing = manifest.timing_qc
        manifest.timing_qc = determine_timing_qc(legacy=manifest.predecessor is not None).to_dict()
        if stored_timing != manifest.timing_qc and stored_timing is not None:
            print_fn("Timing-QC gegenueber gespeichertem Stand neu bestimmt (kein Nachweis vorhanden).")
        gate_hint = (
            "Phasenabhaengige Auswertungen sind gesperrt."
            if manifest.timing_qc["status"] != TimingQcStatus.OK.value
            else "Phasenabhaengige Auswertung freigegeben."
        )
        print_fn(f"Timing-QC: {manifest.timing_qc['status']} - {manifest.timing_qc['reason']}. {gate_hint}")
        current_version = None
        current_settings = None
        if not dry_run:
            current_version = record_rew_version(manifest, client, print_fn)
            current_settings = record_rew_settings(manifest, client, print_fn)

        if block_spec is not None:
            print_fn(f"Block {block_spec.number}: {block_spec.description}")
            print_fn(f"REW-Sweep-Hinweis: {block_spec.sweep_hint}")
            print_fn(f"Soll-Laenge laut Messplan: {WOHNZIMMER_SWEEP_LAENGE}.")
            print_fn(f"Portzustand: {block_spec.port_state}")
            for line in block_spec.start_notes:
                print_fn(line)
        if manifest.setup_notes:
            print_fn(f"Setup-Notiz: {manifest.setup_notes}")
        checklist = profile.start_checklist or None
        if profile.name == "session2b":
            output_hint = (
                "KEFplayer: REW-Sweep-Datei mit geladenem EQ-Profil abspielen. Direkte USB-Sweeps umgehen den Player."
                if signal_path == "KEFplayer" else
                "Ersatzweg Equalizer APO: USB-Ausgang ohne EXCL: verwenden und Wegwechsel dokumentieren."
            )
            output_hint += " Dolby Atmos und raeumlicher Sound AUS. " + (
                "Audioverbesserungen für APO aktiv lassen." if signal_path == "APO" else "Audioverbesserungen AUS."
            )
            checklist = tuple(output_hint if item == _DEFAULT_OUTPUT_HINT else item for item in START_CHECKLIST)
            print_fn("Session 2 Teil b: KEF + Saxx 2.1 mit EQ, Ports offen. G4 und Nulltest vorab pruefen.")
            print_fn("Wie Block 3 messen (15 Hz bis 2 kHz). K3 bis 10 kHz bleibt damit offen.")
            print_fn("Pegelplan einhalten. Gleicher Preamp wie ohne EQ. Messweg und EQ-Profil pruefen.")
            print_fn("Bei Unterbrechung zwischen L/R/L+R an P01 die Summe nicht als belegt werten.")
        needed = sum((s.position_id, s.channel, s.aba_state) not in completed_keys for s in plan)
        if check_start:
            checklist = tuple(item for item in (checklist or START_CHECKLIST)
                              if not item.startswith(("REW: Kalibrierdatei", "UMIK-1")))
        print_start_checklist(print_fn, checklist)

        def audio_abschluss() -> None:
            if audio is None:
                return
            offen: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for eintrag in manifest.entries:
                d = eintrag.audio
                if d is None or eintrag.status != "completed":
                    continue
                if astra_offen(d):
                    offen.setdefault((eintrag.position_id, d.get("auftrag", "")), []).append(d)
            for (pos, _), daten in offen.items():
                try:
                    audio.position(pos, daten, input_fn, print_fn)
                    if any(astra_offen(d) for d in daten):
                        print_fn(f"Pause: Astra-Auftrag für {pos} offen. Mikrofon stehen lassen.")
                        raise SessionInterrupted
                except (OSError, ValueError, EOFError) as exc:
                    print_fn(f"Audioprüfung pausiert: {exc}")
                    raise SessionInterrupted from exc
                manifest.write(manifest_path)

        # Bereits aus dem Manifest bekannte UUIDs zusaetzlich zur frischen
        # REW-Abfrage beruecksichtigen (robust, falls eine fruehere Messung aus
        # der REW-Liste verschwunden sein sollte - sie bleibt dann trotzdem als
        # "bekannt" markiert und wird nicht faelschlich erneut als "neu" erkannt).
        known_uuids: set[str] = {e.uuid for e in manifest.entries if e.uuid}
        audio_abschluss()  # Offene Aufträge vor dem Umstellen auf P01 klären.
        stock = None
        if audio is not None and needed:
            stock = _prepare_references(
                audio, client, manifest, manifest_path, profile, plan, needed, known_uuids,
                resume_manifest is not None, input_fn, print_fn, mic_cache, mic_angle, mic_reset,
                start_cache, start_reset, progress_fn, window_start, window_checks,
            )
            # Die reguläre Startkontrolle muss mit dem bestätigten Stand vergleichen.
            start_reset = mic_reset = False
        # Auch nach einer Wiederholung darf eine zwischenzeitlich fehlende Referenz nie als neu zählen.
        reference_stock = known_uuids.copy() if stock is not None else set()
        if stock is None:
            stock = [] if dry_run else _plan_stock(client, manifest, manifest_path, resume_manifest is not None,
                                                   check_start or audio is not None, input_fn, print_fn)
        known_uuids.update(m.uuid for m in stock)
        # Ausgangsstand der REW-Meldungen: nur danach neu auftretende werden gemeldet.
        seen_messages: set[str] | None = None if dry_run else read_rew_message_keys(client)
        choose_fn = None if dry_run else make_rew_selection_chooser(client, input_fn, print_fn)

        # Nur wiederhergestellte, anhand von IR und Frequenzgang geprüfte A1 übernehmen.
        aba_a1_cache: dict[tuple[str, str | None], dict[str, np.ndarray]] = {}
        # Frühere Sweeps dürfen keine nachträgliche Bestätigung erhalten.
        legacy_mic = manifest.mic_calibration is None and bool(completed_keys)
        mic_announced = False
        if legacy_mic and mic_cache is not None and not dry_run:
            if check_start:
                manifest.start_checks.append({"status": "nicht geprüft", "grund": "Altmanifest"})
                print_fn("Startprüfung für Altmanifest nicht geprüft. Vollständige Checkliste verwenden.")
                print_fn(f"Vor Start mindestens {needed} freie REW-Plätze prüfen.")
                print_start_checklist(print_fn)
            print_fn("Altmanifest ohne Mikrofonbestätigung. Bisherige Kalibrierprüfung bleibt aktiv.")

        if resume_manifest is not None and not dry_run:
            for entry in manifest.entries:
                key_a1 = (entry.position_id, entry.channel)
                if (entry.status == "completed" and entry.aba_state == "A1" and entry.channel == "L"
                        and (*key_a1, "A2") not in completed_keys):
                    loaded = _reload_a1(client, stock, entry)
                    if loaded is not None:
                        aba_a1_cache[key_a1] = loaded
        letzte_position = None
        for sequence, step in enumerate(plan):
            key = (step.position_id, step.channel, step.aba_state)
            if key in completed_keys:
                continue
            if letzte_position != step.position_id:
                audio_abschluss()
                letzte_position = step.position_id

            name = build_measurement_name(profile, step.position_id, step.channel, step.aba_state)
            if progress_fn:
                progress_fn("step", name)
            print_fn(f"\n=== {name} ===")
            hint = profile.hint_for(step.position_id)
            if hint:
                print_fn(hint)
            if profile.name == "session2b":
                if step.channel == "LR":
                    print_fn("L+R-Kontrollsweep nur an P01, beide Kanaele gleichzeitig. Mikrofon nicht bewegen. "
                             "Gleicher Pegel wie L und R. Bei drohender Ueberschreitung der Schutzgrenze "
                             "abbrechen, NICHT separat absenken. L+R dann nicht bewertbar. " + _TRIPEL_NEUVERSUCH)
                else:
                    print_fn(f"Testsignal nur auf {step.channel}. Mikrofon je Position bis zum Kanalwechsel "
                             "und fuer alle zugehoerigen Sweeps unveraendert lassen.")
            channel_hint = aba_channel_hint(step)
            if channel_hint:
                print_fn(channel_hint)
            if progress_fn:
                progress_fn("instruction", channel_hint or hint or name)

            action = UserAction.REPEAT
            discarded = -1  # erster Durchlauf ist kein verworfener Versuch
            while action == UserAction.REPEAT:
                discarded += 1
                # Messkette auch VOR dem Sweep: so faellt eine Aenderung waehrend des
                # Schritts auf (der Stand nach dem Sweep allein belegt den Messzustand nicht).
                sweep_test = profile.name == "sweep-vorabtest" and not dry_run
                if sweep_test:
                    print_fn(hint or name)
                    input_fn("REW einstellen, Ausgang L pruefen. Noch NICHT messen. Enter zur Kontrolle, q Pause > ")
                chain_before = None if dry_run else read_rew_chain(client, lambda _msg: None, start=check_start and not legacy_mic)
                if not dry_run:
                    mic_announced = _check_before_sweep(
                        manifest, manifest_path, profile, chain_before, input_fn, print_fn,
                        legacy_mic, mic_announced, mic_cache, mic_angle, mic_reset,
                        start_cache if check_start else None, start_reset, needed,
                    )
                    if check_start and progress_fn:
                        chain_before = _start_progress(client, manifest, needed, chain_before,
                                                       print_fn, progress_fn, window_start, window_checks)
                        if window_checks is not None:
                            manifest.write(manifest_path)
                    check_start = False
                if sweep_test:
                    first = next((e for e in manifest.entries if e.status == "completed"), None)
                    problem = _sweep_test_error(step.position_id, chain_before, first.rew_chain if first else None)
                    if problem:
                        print_fn(problem)
                        discarded -= 1  # Kein Messversuch vor der Konfigurationspruefung.
                        continue
                channel_before = None
                if direct:
                    problem, channel_before = _step_channel(manifest, chain_before, step)
                    if problem:
                        print_fn(f"Noch nicht messen. {problem}")
                        input_fn("REW einstellen. [Enter] erneut prüfen, [q] Pause > ")
                        discarded -= 1  # Noch kein Sweep, auch beim Kanalwechsel.
                        continue
                if not dry_run:
                    _begin_measurement(client, rew_writer, known_uuids, channel_before is not None, print_fn)
                    if sweep_test:
                        print_fn("Jetzt genau einen Sweep in REW manuell starten. Erst danach Enter.")
                # KEF-Zustand auch VOR dem Sweep (#147): Unterschied vorher/nachher = Messung ungueltig.
                kef_before = (
                    read_kef_snapshot(kef_host, kef_client_factory, print_fn)
                    if profile.name in ("wohnzimmer", "sweep-vorabtest", "session2b") and kef_host and not dry_run
                    else None
                )
                beobachtung = None
                if audio is None:
                    if channel_before is not None:
                        print_fn(f"REW-Ausgang {_short(channel_before['java_output_channel'])}, "
                                 "akustische Referenz links. Jetzt genau einen Sweep messen.")
                    action = UserAction.CONFIRM if dry_run else prompt_user_action(input_fn, print_fn)
                else:
                    action, beobachtung = _record_attempt(audio, name, input_fn, print_fn)
                if dry_run:
                    print_fn("(--dry-run: Bestaetigung wird simuliert)")

                if action == UserAction.QUIT:
                    _warn_triplet(manifest, print_fn)
                    if ask_pause and any(e.position_id == step.position_id and e.status == "completed"
                                         for e in manifest.entries):
                        left = sum(s.position_id == step.position_id and
                                   (s.position_id, s.channel, s.aba_state) not in completed_keys for s in plan[sequence:])
                        if input_fn(f"Noch {left} Sweep(s) an {step.position_id}. Jetzt pausieren? [Enter]=ja, n=weiter > ").strip().lower() == "n":
                            action = UserAction.REPEAT
                            discarded -= 1  # Pausenfrage abgebrochen, kein Sweep verworfen.
                            continue
                    manifest.write(manifest_path)
                    print_fn(f"Session abgebrochen, Manifest gespeichert nach: {manifest_path}")
                    print_resume_hint(manifest_path, print_fn, profile.name)
                    if progress_fn:
                        progress_fn("paused", str(manifest_path))
                    return manifest

                if sweep_test and action == UserAction.SKIP:
                    print_fn("Vorabtest braucht alle sieben Schritte. Pause statt Ueberspringen.")
                    raise SessionInterrupted
                if action == UserAction.SKIP:
                    # Auch ein uebersprungener Schritt wird sofort protokolliert
                    # (Crash-/Abbruchsicherheit, siehe Modul-Docstring); er gilt
                    # bei --resume nicht als abgeschlossen (Ausnahme beim Nachholen siehe A1_R).
                    manifest.add(
                        SessionManifestEntry(
                            measurement_name=name,
                            position_id=step.position_id,
                            channel=step.channel,
                            aba_state=step.aba_state,
                            uuid=None,
                            detection_status=None,
                            qc_findings=[],
                            kef_snapshot=None,
                            smart453_preset=None,
                            notes_text="",
                            timestamp=_now_iso(),
                            status="skipped",
                        )
                    )
                    manifest.write(manifest_path)
                    if progress_fn:
                        progress_fn("saved", (name, "skipped"))
                    break

                if action == UserAction.REPEAT:
                    if not dry_run:
                        try:
                            known_uuids = {m.uuid for m in client.list_measurements()}
                        except RewApiError as exc:
                            print_fn(f"WARNUNG: REW-Messungsliste nach Wiederholung nicht abrufbar ({exc}); UUID-Ausgangsstand bleibt unveraendert.")
                    continue

                # action == CONFIRM
                id_result, qc_findings, qc_data, known_uuids = _detect_and_qc(
                    client=client,
                    known_uuids=known_uuids | reference_stock,
                    qc_thresholds=qc_thresholds,
                    dry_run=dry_run,
                    print_fn=print_fn,
                    choose_fn=choose_fn,
                    seen_messages=seen_messages,
                )

                drift_key = (step.position_id, step.channel)
                if step.aba_state == "A1" and "spl_db" in qc_data:
                    aba_a1_cache[drift_key] = qc_data
                elif step.aba_state == "A2" and not dry_run:
                    a1_data = aba_a1_cache.get(drift_key)
                    if (not a1_data or "spl_db" not in qc_data
                            or not np.array_equal(a1_data["freq_hz"], qc_data["freq_hz"])):
                        drift_finding = QcFinding("warning", "aba_drift",
                            f"{step.position_id}: Drift nicht geprüft. A1/A2 fehlt, verändert oder Raster verschieden.")
                    else:
                        drift_finding = check_aba_drift(
                            a1_data["spl_db"], qc_data["spl_db"], qc_data["freq_hz"], qc_thresholds
                        )
                    print_fn(str(drift_finding))
                    qc_findings.append(drift_finding)

                rew_chain = None if dry_run else read_rew_chain(client, print_fn)
                if beobachtung is not None:
                    o1_abschliessen(beobachtung, manifest.block, chain_before, rew_chain, print_fn)
                rew_provenance = extract_rew_provenance(qc_data.get("rew_meta_raw"))
                if manifest.mic_calibration is not None:
                    rew_provenance = {**(rew_provenance or {}), "mic_orientation_deg": manifest.mic_calibration["orientation_deg"]}
                if qc_data.get("identitaet"):
                    rew_provenance = {**(rew_provenance or {}), "identitaet": qc_data["identitaet"]}
                if step.aba_state == "A1" and "spl_db" in qc_data:
                    rew_provenance = {**(rew_provenance or {}), "a1_fr_sha256": _fr_digest(qc_data)}
                if rew_provenance is not None and "rew_eq" in qc_data:
                    rew_provenance["rew_eq"] = qc_data["rew_eq"]
                changed_during, changed_blocks, role_error = _sweep_changes(
                    manifest, step, chain_before, channel_before, rew_chain, print_fn,
                )

                mic_error = None
                if not dry_run and manifest.mic_calibration is not None:
                    try:
                        mic.check_measurement(manifest.mic_calibration, rew_chain, qc_data.get("rew_meta_raw"))
                    except ValueError as exc:
                        mic_error = str(exc)
                metadata_findings: list[MetadataFinding] = []
                if "rew_meta_raw" in qc_data:
                    metadata_findings = check_rew_metadata(
                        qc_data["rew_meta_raw"], confirmed_mic=manifest.mic_calibration is not None and not mic_error
                    )
                    metadata_findings += check_frequency_coverage(qc_data["rew_meta_raw"])
                    for finding in metadata_findings:
                        print_fn(f"METADATEN {finding.problem.upper()}: {finding.message}")

                kef_snapshot = None
                if profile.name in ("wohnzimmer", "sweep-vorabtest", "session2b") and kef_host and not dry_run:
                    kef_snapshot = read_kef_snapshot(kef_host, kef_client_factory, print_fn)
                state_reasons = state_change_reasons(
                    changed_during, kef_before, kef_snapshot, kef_expected=bool(
                        profile.name in ("wohnzimmer", "sweep-vorabtest", "session2b") and kef_host and not dry_run
                    ),
                    chain_before=chain_before,
                    chain_after=rew_chain,
                    # Nur wenn der Client die Kette ueberhaupt liefern kann (echter RewClient immer).
                    chain_expected=not dry_run and callable(getattr(client, "get_chain_settings", None)),
                )

                if not dry_run:
                    if manifest.start_checks:
                        try:
                            session_start.check_attempt(rew_chain, manifest.block, manifest.start_checks[-1])
                        except ValueError as exc:
                            state_reasons.append(f"Nach dem Sweep: {exc}")
                    if sweep_test:
                        problem = _sweep_test_error(step.position_id, rew_chain, chain_before)
                        if problem:
                            state_reasons.append(problem)
                    if role_error:
                        state_reasons.append(role_error)
                    if mic_error:
                        state_reasons.append(mic_error)
                    reasons = state_reasons + discard_reasons(id_result, qc_findings, metadata_findings, qc_data)
                    if progress_fn:
                        _quality_progress(progress_fn, id_result, reasons)
                    # Ohne eindeutige UUID bricht import-rew spaeter ab; der Schritt darf deshalb
                    # nicht als "completed" ins Manifest (sonst ueberspringt --resume ihn).
                    # Zustandsaenderung waehrend des Schritts (#147): in welchem Zustand der
                    # Sweep lief, ist unbestimmt -> nie uebernehmen, nur wiederholen/ueberspringen.
                    if id_result.status != "ok" or state_reasons:
                        print_fn("Achtung, diese Messung kann nicht uebernommen werden:")
                        for reason in reasons:
                            print_fn(f"  - {reason}")
                        forced_discard = True
                    else:
                        forced_discard = False
                    if forced_discard or (reasons and prompt_keep_or_discard(reasons, input_fn, print_fn) == "discard"):
                        print_fn(
                            "Messung verworfen (nicht im Manifest). Bitte in REW loeschen, Ursache beheben und "
                            "vor einem neuen Versuch die Einstellungen erneut pruefen."
                        )
                        if step.aba_state == "A1":
                            aba_a1_cache.pop(drift_key, None)
                        action = UserAction.REPEAT
                        continue

                smart453_preset = None
                if profile.name == "smart453" and not dry_run:
                    smart453_preset = prompt_smart453_preset(input_fn)

                step_note = None
                note_prompt = profile.note_prompt_for(step.position_id)
                if note_prompt and not dry_run:
                    step_note = input_fn(f"{note_prompt} (q = Pause): ").strip() or None

                for pos, kind in profile.device_recapture:
                    if pos == step.position_id:
                        capture(kind, f"vor {name}, nach Einstellungsaenderung")
                file_lines: list[str] = []
                for kind in profile.device_files:
                    last = next((c for c in reversed(manifest.device_captures[capture_start:]) if c.get("device") == kind), None)
                    if last is not None:
                        file_lines.append(f"({DEVICES[kind].label}-Stand: {last['reason']}, eingelesen {last['read_at']})")
                        file_lines.extend(last["lines"])
                    elif not dry_run:
                        file_lines.append(f"{DEVICES[kind].label}: Einstellungen NICHT eingelesen (uebersprungen)")

                timestamp = _now_iso()
                notes_text = build_notes_text(
                    step.position_id,
                    step.channel,
                    step.aba_state,
                    kef_snapshot,
                    smart453_preset,
                    port_state,
                    signal_path,
                    block,
                    manifest.setup_notes,
                    operating_state=op_state,
                    profile_name=profile.name,
                    rew_version=current_version,
                    rew_settings=current_settings,
                    windows=qc_data.get("windows"),
                    orientation=(manifest.mic_calibration or {}).get("orientation_deg"),
                    header=[
                        f"Messung: {name}",
                        f"Session: {profile.name}, Manifest {Path(manifest_path).name}",
                        f"Zeit: {timestamp}",
                    ],
                    step_hint=hint,
                    step_note=step_note,
                    qc_findings=[str(f) for f in qc_findings],
                    device_settings=manifest.device_settings,
                    device_file_lines=file_lines,
                    chain_lines=(
                        chain_notes_lines(rew_chain, {k: v for k, v in (rew_provenance or {}).items() if k != "identitaet"} or None)
                        + ([f"  GEAENDERT seit voriger Messung: {', '.join(changed_blocks)}"] if changed_blocks else [])
                    )
                    if not dry_run
                    else None,
                )
                try:
                    write_notes_sidecar(notes_dir, name, notes_text)
                except PermissionError as exc:
                    raise session_save_error(Path(manifest_path), Path(notes_dir) / f"{name}.txt") from exc

                uuid = id_result.new_measurements[0].uuid if id_result.status == "ok" else None
                rew_write: str | None = "aus"
                if rew_writer is not None and not dry_run:
                    if uuid is None:
                        rew_write = "fehler: Messung nicht eindeutig erkannt"
                    else:
                        result = rew_writer.write_title_and_notes(uuid, name, notes_text)
                        rew_write = result.status_text()
                    if rew_write == "ok":
                        print_fn(f"REW: Name '{name}' und Notes eingetragen (zurueckgelesen).")
                    else:
                        print_fn(
                            f"WARNUNG: REW-Notes NICHT eingetragen ({rew_write}). Text von Hand einfuegen aus: "
                            f"{Path(notes_dir) / (name + '.txt')}"
                        )
                manifest.add(
                    SessionManifestEntry(
                        measurement_name=name,
                        position_id=step.position_id,
                        channel=step.channel,
                        aba_state=step.aba_state,
                        uuid=uuid,
                        detection_status=id_result.status,
                        qc_findings=[{"severity": f.severity, "check": f.check, "message": f.message} for f in qc_findings],
                        kef_snapshot=kef_snapshot,
                        smart453_preset=smart453_preset,
                        notes_text=notes_text,
                        timestamp=timestamp,
                        status="completed",
                        metadata_findings=[
                            {"field": f.field, "problem": f.problem, "message": f.message} for f in metadata_findings
                        ],
                        rew_write=rew_write,
                        rew_chain=rew_chain,
                        rew_channel_before=channel_before,
                        rew_provenance=rew_provenance,
                        discarded_attempts=discarded,
                        audio=beobachtung,
                    )
                )
                manifest.write(manifest_path)
                if progress_fn:
                    _saved_progress(progress_fn, manifest.entries[-1])

        audio_abschluss()
        manifest.write(manifest_path)
        if profile.name == "session2b":
            print_fn("P08 und P09 separat von Hand je einmal nur L messen. Danach R3 separat halten.")
        return manifest
    except (SessionInterrupted, KeyboardInterrupt, EOFError):
        _warn_triplet(manifest, print_fn)
        manifest.write(manifest_path)
        if audio is not None:
            print_fn("Für Audiobeobachtung beim Fortsetzen --audio-sweep und --audio-geraet erneut angeben.")
        print_resume_hint(manifest_path, print_fn, profile.name)
        if progress_fn:
            progress_fn("paused", str(manifest_path))
        return manifest
    finally:
        if profile.name == "sweep-vorabtest" and not dry_run:
            print_fn("Ruhepegel nachher sichern. REW-Ausgangseinstellungen wiederherstellen und pruefen.")
            print_fn("Vorabtest nur mit Option 12 fortsetzen. Pausen bei der Auswertung kennzeichnen.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def latest_manifest(root: str | Path) -> Path | None:
    candidates = [p for p in Path(root).rglob("*_manifest.json") if p.is_file()]
    return max(candidates, key=lambda p: p.stat().st_mtime, default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spatial_analyzer.guided_session",
        description=(
            "Geführte Mess-Session: begleitet einen manuellen REW-Sweep (ID-Erkennung, "
            "Benennung, Sofort-QC, lokales Manifest). Löst keinen Sweep aus und schreibt "
            "nicht in REW zurück (GET-only, siehe docs/SPECIFICATION.md Abschnitt 2)."
        ),
    )
    parser.add_argument("--gui", action="store_true", help="Geführte Sitzung im Fenster (Tk), gleicher Ablauf")
    parser.add_argument("--raumordner", type=Path, help="Lokaler Ordner mit Raum.json für das Wohnzimmerfenster")
    parser.add_argument("--profile", choices=sorted(PROFILES), default="wohnzimmer")
    parser.add_argument(
        "--aba",
        action="store_true",
        help="A-B-A-Folge mit Saxx-Mute statt L/R-Einzelmessung (nur Profil 'wohnzimmer')",
    )
    parser.add_argument(
        "--block",
        type=int,
        choices=sorted(BLOCKS),
        default=None,
        help=(
            "Messplan-Block 1-4 (nur Profil 'wohnzimmer', raum_akustik.md Abschnitt 16): legt Messfolge und "
            "Portzustand fest (1: L/R, Stopfen ein; 2: A1/B/A2, Stopfen ein; 3: A1/B/A2, offen; 4: L/R, offen) "
            "und gibt den REW-Sweep-Hinweis aus. Widerspruechliche --aba/--port-state brechen ab."
        ),
    )
    parser.add_argument(
        "--notes",
        default=None,
        help=(
            "Freie Setup-Notiz (KEF-Phasenkorrektur, KEF-HP, Saxx-LP, Saxx-Phase, Saxx-Pegelregler), wird im "
            "Manifest gespeichert und in die Notes-Entwuerfe uebernommen. Ohne --notes fragt eine interaktive "
            "Session beim Start einmal nach (Enter = ueberspringen)"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simuliert den Ablauf ohne echte REW-/KEF-Abfragen (fuer Tests/Vorfuehrung)",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=f"REW-API-Basis-URL (Standard: automatisch suchen, Ports 4735-4745; sonst {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--kef-host", default=None, help="Hostname/IP der KEF LS50 Wireless fuer den optionalen DSP-Snapshot"
    )
    parser.add_argument(
        "--port-state",
        default="stopfen_ein",
        choices=["stopfen_ein", "teilstopfen", "offen"],
        help="KEF-Bassreflex-Portzustand fuer das Notes-Protokoll (Standard: stopfen_ein, siehe raum_akustik.md Abschnitt 3)",
    )
    parser.add_argument(
        "--signal-path",
        default="USB",
        choices=["USB", "Bluetooth", *SESSION2B_PATHS],
        help="Messweg (Standard USB). Session 2b: KEFplayer oder APO ausdruecklich angeben.",
    )
    parser.add_argument(
        "--door-state",
        default=None,
        help="Tuer-/Raumzustand der Messung, z. B. 5cm_keil (Pflicht fuer neue Messungen; sonst interaktive Abfrage)",
    )
    parser.add_argument(
        "--saxx-lpf",
        default=None,
        choices=list(SAXX_LPF_CHOICES),
        help="Saxx-Tiefpass: aus oder aktiv (Pflicht fuer neue Messungen; sonst interaktive Abfrage)",
    )
    parser.add_argument(
        "--dynamic-eq",
        default=None,
        choices=list(DYNAMIC_EQ_CHOICES),
        help="Dynamic-EQ-Status: aus oder high active (Pflicht fuer neue Messungen; high active erzeugt eine Warnung)",
    )
    parser.add_argument(
        "--stabilitaetstest",
        action="store_true",
        help=(
            f"Nur den Stabilitaetstest der Timing-Referenz ausfuehren ({STABILITY_SWEEPS}x P01_L direkt in REW, "
            "Streuung < 0,1 ms); schreibt kein Manifest"
        ),
    )
    parser.add_argument("--manifest", default="session_manifest.json", help="Pfad fuer das Session-Manifest (JSON)")
    parser.add_argument(
        "--resume",
        default=None,
        metavar="MANIFEST_PFAD",
        help=(
            "Setzt eine unterbrochene Session fort: liest das angegebene session_manifest.json, "
            "uebernimmt Profil, --aba, --port-state und --signal-path daraus (die entsprechenden "
            "CLI-Flags werden ignoriert), ueberspringt Schritte mit status 'completed' und schreibt "
            "weiter in dieselbe Datei. Trockenlaeufe nur mit --dry-run fortsetzen, echte Sitzungen nur ohne. "
            "Ein Legacy-Manifest mit bekanntem Modus wird nur gelesen: die "
            "Fortsetzung entsteht in einem neuen Manifest mit neuer run_id (--manifest bzw. Standardname)"
        ),
    )
    parser.add_argument(
        "--resume-latest",
        default=None,
        metavar="ORDNER",
        help="Wie --resume, nimmt aber die zuletzt geaenderte *_manifest.json unter ORDNER (rekursiv)",
    )
    parser.add_argument(
        "--device-dir",
        default=None,
        help="Ordner fuer die Saxx-/Mosconi-Dateien (Standard: Unterordner 'Geraete' neben dem Manifest)",
    )
    parser.add_argument(
        "--no-device-files",
        action="store_true",
        help="Saxx-/Mosconi-Einstellungen NICHT per Datei einlesen",
    )
    parser.add_argument(
        "--no-rew-write",
        action="store_true",
        help="Name und Notes NICHT automatisch in REW eintragen (Standard: eintragen, nur title/notes per PUT)",
    )
    parser.add_argument(
        "--notes-dir",
        default="session_notes",
        help="Verzeichnis fuer die Notes-Textbloecke (.txt; Kopie der in REW eingetragenen Notes)",
    )
    parser.add_argument("--audio-sweep", type=Path, help="Audiobeobachtung mit dem gespielten Prüfsweep (WAV, mono, 48 kHz)")
    parser.add_argument("--audio-geraet", type=int, help="Eingangsindex für den parallelen Mitschnitt (sounddevice)")
    parser.add_argument("--mic-ausrichtung", type=int, choices=(0, 90), help="Mikrofonausrichtung in Grad")
    parser.add_argument("--kette-neu", action="store_true", help="Messweg und Pegelplan für neue Reihe bestätigen")
    parser.add_argument("--mic-neu", action="store_true", help="Mikrofonbestätigung für neue Reihe erneuern")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except (SessionSaveError, OperatingStateError) as exc:
        print(exc)
        return 2


def _resume_for_start(parser: argparse.ArgumentParser, args: argparse.Namespace,
                      print_fn: Callable[[str], None]) -> SessionManifest | None:
    """Die Auswahl vor der Portsuche festlegen und bei jedem Start erneut prüfen."""
    if args.resume_latest:
        if args.resume:
            parser.error("--resume und --resume-latest schliessen sich aus")
        found = latest_manifest(args.resume_latest)
        if found is None:
            parser.error(f"--resume-latest: keine *_manifest.json unter {args.resume_latest}")
        print_fn(f"Fortsetzung der letzten Session: {found}")
        args.resume = str(found)
        args.resume_latest = None
    if not args.resume:
        return None
    try:
        manifest = load_manifest(args.resume)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"--resume: Manifest {args.resume!r} nicht lesbar ({exc})")
    try:
        check_resume_mode(manifest, args.dry_run)
    except ValueError as exc:
        parser.error(str(exc))
    if _has_pending_audio(manifest) and (args.audio_sweep is None or args.audio_geraet is None):
        parser.error("Offenen Astra-Auftrag mit --audio-sweep und --audio-geraet abschließen.")
    return manifest


def _main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.gui:
        from .session_gui import run_window

        if args.profile != "wohnzimmer" or args.aba or args.signal_path != "USB":
            parser.error("--gui ist für die vier Wohnzimmerblöcke über USB vorgesehen.")
        if args.stabilitaetstest and (args.resume or args.resume_latest or args.block or args.dry_run):
            parser.error("--stabilitaetstest ist ein eigener Modus")
        _resume_for_start(parser, args, print)
        return run_window(sys.modules[__name__], args, list(sys.argv[1:] if argv is None else argv))
    return _run(parser, args, argv, input, print)


def _run(
    parser: argparse.ArgumentParser, args: argparse.Namespace, argv: list[str] | None,
    input_fn: Callable[[str], str], print_fn: Callable[[str], None],
    progress_fn: Callable[[str, Any], None] | None = None,
) -> int:
    if (args.audio_sweep is None) != (args.audio_geraet is None):
        parser.error("--audio-sweep und --audio-geraet nur zusammen verwenden")
    if args.audio_sweep is not None and (args.dry_run or args.stabilitaetstest or args.audio_geraet < 0):
        parser.error("Audiobeobachtung erfordert eine echte Sitzung und einen gültigen Eingangsindex")
    if args.stabilitaetstest:
        conflicting = [
            flag
            for flag, value in (
                ("--dry-run", args.dry_run),
                ("--resume", args.resume),
                ("--resume-latest", args.resume_latest),
                ("--block", args.block),
                ("--aba", args.aba),
            )
            if value
        ]
        if conflicting:
            parser.error(f"--stabilitaetstest ist ein eigener Modus und nicht kombinierbar mit {', '.join(conflicting)}")

    resume_manifest = _resume_for_start(parser, args, print_fn)
    if progress_fn and resume_manifest is not None and (
        resume_manifest.block != args.block or resume_manifest.profile != "wohnzimmer" or resume_manifest.is_legacy
    ):
        parser.error("Manifest passt nicht zum gewählten Fenster, Block oder Messmodus.")

    from . import rew_client
    print_fn(f"REW-Modul: {rew_client.__file__}")
    try:
        if args.base_url is None:
            args.base_url = DEFAULT_BASE_URL if args.dry_run else find_rew_base_url(host="127.0.0.1")
            if not args.base_url:
                raise rew_client.RewApiError("Keine REW-API auf Port 4735-4745 gefunden.")
            if not args.dry_run:
                print_fn(f"REW-API gefunden: {args.base_url}")
        elif not args.dry_run:
            rew_client.pruefe_einzelinstanz(args.base_url)
    except rew_client.RewApiError as exc:
        print_fn(f"STOPP: {exc}")
        return 2
    if progress_fn and not args.dry_run:
        progress_fn("api", args.base_url)
    if args.stabilitaetstest:
        client = ReadOnlyRewClient(base_url=args.base_url)
        result = (run_stability_test(client, input_fn=input_fn, print_fn=print_fn)
                  if progress_fn else run_stability_test(client))
        if progress_fn:
            progress_fn("stability", result)
        if progress_fn and result.status == "abgebrochen":
            progress_fn("cancelled", None)
        return {"ok": 0, "warning": 1}.get(result.status, 2)

    predecessor: dict[str, Any] | None = None
    run_id: str | None = None
    tokens = list(sys.argv[1:] if argv is None else argv)
    manifest_explicit = any(t == "--manifest" or t.startswith("--manifest=") for t in tokens)
    if resume_manifest is not None:
        if resume_manifest.profile not in PROFILES:
            parser.error(f"--resume: unbekanntes Profil {resume_manifest.profile!r} im Manifest")
        profile_name = resume_manifest.profile
        use_aba = resume_manifest.use_aba
        port_state = resume_manifest.port_state or args.port_state
        signal_path = resume_manifest.signal_path or args.signal_path
        block = resume_manifest.block
        if resume_manifest.is_legacy:
            # Legacy-Manifest: nur lesend laden, Fortsetzung in ein separates Manifest.
            legacy_path = Path(args.resume)
            run_id = uuid4().hex
            predecessor = {
                "path": str(legacy_path.resolve()),
                "sha256": hashlib.sha256(legacy_path.read_bytes()).hexdigest(),
                "manifest_version": resume_manifest.manifest_version,
                "entries_inherited": len(resume_manifest.entries),
            }
            manifest_path = (
                args.manifest
                if manifest_explicit
                else str(legacy_path.with_name(f"{legacy_path.stem}_fortsetzung_{run_id[:8]}.json"))
            )
            print_fn(
                f"Legacy-Manifest (ohne manifest_version): nur lesend geladen, "
                f"{len(resume_manifest.entries)} historische Eintraege bleiben unveraendert. "
                f"Fortsetzung in neues Manifest: {manifest_path}"
            )
        else:
            manifest_path = args.resume
        if not any(t == "--notes-dir" or t.startswith("--notes-dir=") for t in tokens):
            # Notes neben das Manifest (wie beim Start), nicht ins Arbeitsverzeichnis.
            stem = Path(manifest_path).stem.replace("_manifest", "")
            args.notes_dir = str(Path(manifest_path).parent / f"notes_{stem}")
    else:
        profile_name = args.profile
        use_aba = args.aba
        port_state = args.port_state
        signal_path = args.signal_path
        manifest_path = args.manifest
        block = args.block
        if block is not None:
            if profile_name != "wohnzimmer":
                parser.error("--block ist nur fuer --profile wohnzimmer definiert")
            spec = BLOCKS[block]
            tokens = list(sys.argv[1:] if argv is None else argv)
            port_explicit = any(t == "--port-state" or t.startswith("--port-state=") for t in tokens)
            if args.aba and not spec.use_aba:
                parser.error(f"--aba widerspricht --block {block} (Block {block} ist eine L/R-Einzelmessung)")
            if port_explicit and args.port_state != spec.port_state:
                parser.error(
                    f"--port-state {args.port_state} widerspricht --block {block} (verlangt {spec.port_state})"
                )
            use_aba = spec.use_aba
            port_state = spec.port_state

    if profile_name == "session2b":
        if signal_path not in SESSION2B_PATHS:
            parser.error("Session 2b erfordert --signal-path KEFplayer oder APO")
        if any(t == "--port-state" or t.startswith("--port-state=") for t in tokens) and args.port_state != "offen":
            parser.error("Session 2b erfordert offene Ports")
        if any(t == "--signal-path" or t.startswith("--signal-path=") for t in tokens) and args.signal_path != signal_path:
            parser.error("Messweg widerspricht gespeicherter Session 2b")
        port_state = "offen"
    elif signal_path in SESSION2B_PATHS:
        parser.error("KEFplayer und APO sind nur fuer --profile session2b vorgesehen")
    if use_aba and profile_name != "wohnzimmer":
        parser.error("--aba ist derzeit nur fuer --profile wohnzimmer spezifiziert")

    if args.audio_sweep is not None and profile_name != "wohnzimmer":
        parser.error("Audiobeobachtung nur für wohnzimmer")
    if args.audio_sweep is None and resume_manifest and any(e.audio for e in resume_manifest.entries):
        print_fn("Hinweis: Fortsetzung ohne Audiobeobachtung.")

    # Pflicht-Betriebszustand. Eine gespeicherte Session gibt ihn vor; CLI-Werte
    # duerfen ihn nur bestaetigen, nicht ueberschreiben.
    stored_state = None if resume_manifest is None or resume_manifest.is_legacy else _operating_from_dict(
        resume_manifest.operating_state
    )
    given: dict[str, Any] = {
        "door_state": args.door_state,
        "saxx_lpf": args.saxx_lpf,
        "dynamic_eq": args.dynamic_eq,
    }
    if stored_state is not None:
        for key, value in given.items():
            if value is not None and value != getattr(stored_state, key):
                parser.error(f"--{key.replace('_', '-')} widerspricht dem gespeicherten Betriebszustand der Session")
        given = stored_state.to_dict()

    # Dieselbe Pflicht im Dry-run wie im regulaeren Ablauf: fehlende Angaben werden
    # abgefragt, es gibt keine stillen Defaults und keine Session ohne Betriebszustand.
    device_dir = None if args.no_device_files else (args.device_dir or Path(manifest_path).parent / "Geraete")
    initial: dict[str, dict[str, object] | None] = {}

    def file_default() -> str | None:
        if not device_dir or args.dry_run or "saxx" not in PROFILES[profile_name].device_files:
            return None
        reason = "Fortsetzung" if resume_manifest else "Sessionbeginn"
        result = capture_device_settings("saxx", device_dir, reason, quit_aware(input_fn), print_fn)
        initial["saxx"] = result
        lines = result.get("lines") if result else None
        return _saxx_lpf(lines) if isinstance(lines, list) else None

    try:
        operating_state = prompt_operating_state(quit_aware(input_fn), print_fn, lpf_default=file_default, **given)
    except (OperatingStateError, SessionInterrupted, EOFError, KeyboardInterrupt) as exc:
        if progress_fn and isinstance(exc, SessionInterrupted):
            progress_fn("cancelled", None)
            return 0
        if progress_fn:
            print_fn(f"Abbruch: {exc}")
        else:
            print(f"Abbruch: {exc}", file=sys.stderr)
        return 2

    is_resume_in_place = resume_manifest is not None and not resume_manifest.is_legacy
    if not is_resume_in_place and Path(manifest_path).exists():
        parser.error(f"Zielpfad existiert bereits, wird nicht ueberschrieben: {manifest_path}")

    profile = PROFILES[profile_name]
    client = ReadOnlyRewClient(base_url=args.base_url)

    manifest = run_guided_session(
        profile,
        use_aba=use_aba,
        client=client,
        manifest_path=manifest_path,
        notes_dir=args.notes_dir,
        kef_host=args.kef_host,
        qc_thresholds=QcThresholds(),
        dry_run=args.dry_run,
        port_state=port_state,
        signal_path=signal_path,
        resume_manifest=resume_manifest,
        block=block,
        setup_notes=args.notes,
        ask_setup_notes=args.notes is None and resume_manifest is None and not args.dry_run,
        operating_state=operating_state,
        predecessor=predecessor,
        run_id=run_id,
        rew_writer=None if args.no_rew_write else RewNotesWriter(base_url=args.base_url),
        ask_device_settings=not args.dry_run,
        start_cache=session_start.default_folder(),
        start_reset=args.kette_neu,
        mic_cache=Path.home() / "Documents" / "Spatial-Kampagnen" / "Mikrofon",
        mic_angle=args.mic_ausrichtung,
        mic_reset=args.mic_neu,
        ask_pause=True,
        settings_cache=Path.home() / "Documents" / "Spatial-Kampagnen" / "KEF-Vorbelegung.json",
        initial_captures=initial,
        audio=AudioBeobachtung(
            Path(manifest_path), args.audio_sweep, args.audio_geraet,
            sweepbereich=session_start.sweep_limits(block) if block is not None else None,
        ) if args.audio_sweep else None,
        device_dir=device_dir,
        input_fn=input_fn, print_fn=print_fn, progress_fn=progress_fn, window_start=args.gui,
        window_checks=getattr(args, "window_checks", None),
    )
    print_fn(f"Manifest geschrieben nach: {manifest_path} ({len(manifest.entries)} Eintraege)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
