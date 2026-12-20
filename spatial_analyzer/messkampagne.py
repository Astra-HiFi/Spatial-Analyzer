"""Gefuehrte REW-Messkampagne, Stufe 1: Vorbereitung (docs/SPECIFICATION.md Abschnitt 3.H).

Spatial bringt REW in den Sollzustand einer Kampagne. Was laut Werkzeugprofil belegt per API
setzbar ist, setzt Spatial selbst (ueber `RewWorkspace.setze`: sichern, zuruecklesen,
am Ende wiederherstellen). Alles andere - z. B. Messpegel, Sweep und Schutz unter /measure/*,
ohne REW Pro gesperrt - wird dem Menschen als ein einziger, verstaendlicher Handgriff angesagt
und danach per Lesezugriff geprueft. Ist eine Funktion nicht belegt, faellt Spatial
automatisch auf den Handgriff zurueck (fail-closed). Kein Sweep wird ausgeloest.
"""

from __future__ import annotations

import argparse
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .rew_client import RewApiError, version_reachable
from .rew_workspace import RewSchreibstopp, RewStepError, RewWorkspace
from .sweep_plan import SWEEP_TEST, WOHNZIMMER_SWEEP_LAENGE
from .tool_profile import ToolProfileError

MAX_PEGEL_DBFS = -12.0
MESSPEGEL_DBFS = MAX_PEGEL_DBFS  # fester Messpegel; die Lautstaerke wird am Lautsprecher eingestellt
# Nur eine Einheiten-/Tippfehlerpruefung fuer Raumakustik in Luft:
# Schalldruck in der Groessenordnung des Atmosphaerendrucks ist hier unplausibel.
# Keine Aussage ueber eine sichere Exposition oder die Belastbarkeit des Geraets.
_REFERENZ_ATMOSPHAERE_DB_SPL = 20 * math.log10(101325 / 20e-6)
SCHUTZ_PFAD = "/measure/protection-options"
SCHUTZ_FLAGS = ("splLimitAbort", "clippingAbort", "warnForLowLevels", "warnForHighDistortion", "warnForLowSNR")


class SchutzFehler(ValueError):
    """Keine Startanweisung ohne passenden Pegelschutz."""


def _schutzpunkt(schutz_db: int, messgrenze_db: int) -> Pruefpunkt:
    # REW 5.40 b154: dBSPLLimit ist int32. Die Messgrenze stammt aus dem
    # dokumentierten Eingangsbereich der Kette, nicht aus REWs Schutz-Sollwert.
    if not (type(schutz_db) is int and type(messgrenze_db) is int
            and 0 < schutz_db < messgrenze_db < _REFERENZ_ATMOSPHAERE_DB_SPL):
        raise SchutzFehler("Pegelplan unplausibel. Einheit und Messbereich pruefen. Die positive Schutzgrenze muss unter der belegten Messgrenze liegen (ganze dB SPL).")

    def stimmt(v: Any) -> bool:
        return (isinstance(v, dict) and type(v.get("dBSPLLimit")) is int
                and v["dBSPLLimit"] == schutz_db and all(v.get(k) is True for k in SCHUTZ_FLAGS))

    def beschreibe(v: Any) -> str:
        if not isinstance(v, dict):
            return "Schutzeinstellungen nicht lesbar"
        fehlt = ", ".join(k for k in SCHUTZ_FLAGS if v.get(k) is not True)
        return f"Grenze {v.get('dBSPLLimit')} dB; aus oder unklar: {fehlt or 'nichts'}"

    return Pruefpunkt(
        f"Lautstaerke-Schutz {schutz_db} dB", SCHUTZ_PFAD, stimmt,
        "Im Messen-Fenster > Schutz: SPL-Abbruch, Clipping-Abbruch und Warnungen bei zu leisem Signal, "
        f"hoher Verzerrung und geringem Rauschabstand aktivieren. Messplan: {schutz_db} dB SPL. "
        "Bei niedrigerer Schutzgrenze zuerst den Messplan pruefen. Schutz nicht automatisch anheben.",
        beschreibe=beschreibe,
    )


@dataclass(frozen=True)
class Pruefpunkt:
    name: str
    pfad: str
    pruefe: Callable[[Any], bool]
    anweisung: str
    soll_wert: Any = None
    funktion: str | None = None
    methode: str = "POST"
    hinweis_wenn_ok: str | None = None
    beschreibe: Callable[[Any], str] = repr  # Ist-Zustand in Worten fuer den Menschen


@dataclass
class Ergebnis:
    name: str
    status: str  # ok | gesetzt | handgriff_ok | offen
    ist: Any = None
    meldung: str = ""


@dataclass
class Vorbereitung:
    ergebnisse: list[Ergebnis] = field(default_factory=list)

    @property
    def bereit(self) -> bool:
        return all(e.status != "offen" for e in self.ergebnisse)


def sollzustand(ausgang: str, eingang: str, kalibrierdatei: str | None, timing: str = "Acoustic",
                sweep_laenge: str = "256k", kanal: str = "L+R", ref_kanal: str = "L", *,
                schutz_db: int, messgrenze_db: int) -> list[Pruefpunkt]:
    """Sollzustand einer Kampagne. kalibrierdatei=None: Funktionstest ohne Messmikrofon (kein akustischer Befund)."""
    def kal_ok(v: Any) -> bool:
        pfad = ((v or {}).get("calDataAllInputs") or {}).get("calFilePath", "")
        return (pfad or "") == (kalibrierdatei or "")
    return [
        Pruefpunkt("Abtastrate 48 kHz", "/audio/samplerate", lambda v: float((v or {}).get("value", 0)) == 48000.0,
                   "In REW: Einstellungen > Soundkarte > Abtastrate auf 48 kHz stellen.",
                   {"value": 48000.0, "unit": "Hz"}, "audio_ausgang_samplerate",
                   beschreibe=lambda v: f"{float((v or {}).get('value', 0)) / 1000:g} kHz"),
        Pruefpunkt(f"Ausgang {ausgang}", "/audio/java/output-device", lambda v: (v or {}).get("device") == ausgang,
                   f"In REW: Einstellungen > Soundkarte > Ausgabegeraet '{ausgang}' waehlen.",
                   {"device": ausgang}, "audio_ausgang_samplerate", beschreibe=lambda v: f"'{(v or {}).get('device')}'"),
        Pruefpunkt(f"Eingang {eingang}", "/audio/java/input-device", lambda v: (v or {}).get("device") == eingang,
                   f"In REW: Einstellungen > Soundkarte > Eingabegeraet '{eingang}' waehlen.",
                   {"device": eingang}, "audio_eingang_treiber", beschreibe=lambda v: f"'{(v or {}).get('device')}'"),
        Pruefpunkt("Mikrofon-Kalibrierdatei", "/audio/input-cal", kal_ok,
                   "In REW: Einstellungen > Kal.-Dateien > Mikrofon-Kalibrierdatei waehlen." if kalibrierdatei
                   else "In REW: Einstellungen > Kal.-Dateien > Mikrofon-Kalibrierdatei leeren.",
                   None, None, "PUT",
                   None if kalibrierdatei else "Ohne Kalibrierdatei: nur Funktionstest, kein akustischer Befund.",
                   beschreibe=lambda v: f"Datei '{((v or {}).get('calDataAllInputs') or {}).get('calFilePath') or 'keine'}'"),
        Pruefpunkt(f"Messpegel {MESSPEGEL_DBFS:g} dBFS", "/measure/level",
                   lambda v: abs(float((v or {}).get("value", 99.0)) - MESSPEGEL_DBFS) < 0.05
                   and (v or {}).get("unit") == "dBFS",
                   f"Im Messen-Fenster: Pegel genau {MESSPEGEL_DBFS:g} dBFS einstellen. Ansteuerung vorab pruefen und dokumentieren.",
                   beschreibe=lambda v: f"{(v or {}).get('value')} {(v or {}).get('unit')}"),
        _schutzpunkt(schutz_db, messgrenze_db),
        Pruefpunkt(f"Sweep {sweep_laenge}, 0-20000 Hz", "/measure/sweep/configuration",
                   lambda v: isinstance(v, dict) and v.get("length") == sweep_laenge
                   and type(v.get("startFrequency")) in (int, float) and v["startFrequency"] == 0
                   and type(v.get("endFrequency")) in (int, float) and v["endFrequency"] == 20000
                   and v.get("fillSilenceWithDither") is False,
                   f"In REW: Messen-Fenster > Laenge {sweep_laenge}, Start 0 Hz, Ende 20000 Hz.",
                   beschreibe=lambda v: f"Laenge {(v or {}).get('length')}, {(v or {}).get('startFrequency')}-{(v or {}).get('endFrequency')} Hz"),
        Pruefpunkt(f"Timing-Referenz {TIMING_NAMEN.get(timing, timing)}", "/measure/timing/reference",
                   lambda v: str(v) == timing, TIMING_ANWEISUNG.get(timing, f"Im Messen-Fenster: Timing-Referenz '{timing}'."),
                   beschreibe=lambda v: f"'{TIMING_NAMEN.get(str(v), v)}'"),
        Pruefpunkt("Eine Messung je Klick", "/measure/number-of-repetitions", lambda v: v == 1,
                   "Im Messen-Fenster: Wiederholungen auf 1 stellen.", beschreibe=lambda v: f"{v} Wiederholungen"),
        Pruefpunkt("Sweep ohne Wiederholung", "/measure/sweep/repetitions", lambda v: v == 1,
                   "Im Messen-Fenster: Sweep-Wiederholungen auf 1 stellen.", beschreibe=lambda v: f"{v}"),
        Pruefpunkt("Einzelmessung", "/measure/measurement-mode", lambda v: v == "Single",
                   "Im Messen-Fenster: Messmodus 'Einzeln' (Single) waehlen.", beschreibe=lambda v: f"'{v}'"),
        Pruefpunkt("Wiedergabe durch REW", "/measure/playback-mode", lambda v: v == "From REW",
                   "Im Messen-Fenster: Wiedergabe 'von REW' waehlen (keine Datei).", beschreibe=lambda v: f"'{v}'"),
        Pruefpunkt("Startverzoegerung 0", "/measure/start-delay", lambda v: v in (0, 0.0),
                   "Im Messen-Fenster: Startverzoegerung auf 0 stellen.", beschreibe=lambda v: f"{v} s"),
        *optionen_soll(kanal, ref_kanal, timing),
    ]


def _gleich_wert(soll: Any) -> Callable[[Any], bool]:
    return lambda v: v == soll


def optionen_soll(kanal: str, ref_kanal: str, timing: str) -> list[Pruefpunkt]:
    """Alle uebrigen per GET lesbaren Mess- und Audiooptionen mit festem Sollwert (Nutzervorgabe
    13.12.2026: 'einfach alles muss stimmen'). Werte = REW-Standard fuer eine Einzelmessung mit
    einem Eingang; Abweichung -> Handgriff. Name, Pfad, Sollwert, Anweisung."""
    p: list[tuple[str, str, Any, str]] = [
        (f"Mess-Ausgang {kanal}", "/audio/java/output-channel", {"channel": kanal},
         f"Im Messen-Fenster: Ausgang (Kanal) '{kanal}' waehlen."),
        ("Treiber Java", "/audio/driver", {"driver": "Java"}, "Einstellungen > Soundkarte: Treiber 'Java' waehlen."),
        ("Keine Ausgangs-Kalibrierdatei", "/audio/output-cal", None, "Einstellungen > Kal.-Dateien: Soundkarten-Kalibrierung leeren."),
        ("Eingang nicht C-bewertet, eine Kal.-Datei", "/audio/input-cal", None,
         "Einstellungen > Kal.-Dateien: 'C-bewertet' aus, 'eigene Datei je Eingang' aus."),
        ("32-Bit nicht als 24-Bit", "/audio/configuration", {"treat32Bitas24Bit": False},
         "Einstellungen > Soundkarte: '32-Bit als 24-Bit behandeln' aus."),
        ("Dither vor dem Sweep", "/measure/play-dither-before-sweep", True, "Im Messen-Fenster: 'Dither vor dem Sweep' ein."),
        ("Rauschboden mitmessen", "/measure/capture-noise-floor", True, "Im Messen-Fenster: 'Rauschboden erfassen' ein."),
        ("Relative Zeitlage erhalten", "/measure/preserve-relative-timing", True,
         "Im Messen-Fenster: 'relative Zeitlage erhalten' ein."),
        ("Keine Pause zwischen Messungen", "/measure/between-measurements-delay", 0,
         "Im Messen-Fenster: Pause zwischen Messungen 0."),
        ("Keine Kanalfolge", "/measure/sequential-channels", {"channels": []},
         "Im Messen-Fenster: keine Kanaele fuer die Folge-Messung auswaehlen."),
        ("Zweiter Ausgang nicht invertiert", "/measure/invert-second-output", False,
         "Im Messen-Fenster: 'zweiten Ausgang invertieren' aus."),
        ("Kein LFE-Tiefpass", "/measure/use-lfe-end-frequency", False, "Im Messen-Fenster: LFE-Endfrequenz aus."),
        ("Kein LFE -10 dB", "/measure/lfe-minus-10-db", False, "Im Messen-Fenster: 'LFE -10 dB' aus."),
        ("Mehrfacheingang: kein Ausrichten", "/measure/align-individual-measurements", False,
         "Im Messen-Fenster (mehrere Eingaenge): 'Einzelmessungen ausrichten' aus."),
        ("Mehrfacheingang: kein Vektormittel", "/measure/vector-average-individual-measurements", False,
         "Im Messen-Fenster (mehrere Eingaenge): 'Vektormittel' aus."),
        ("Mehrfacheingang: Gesamtmittel an", "/measure/no-overall-average", False,
         "Im Messen-Fenster (mehrere Eingaenge): 'kein Gesamtmittel' aus."),
        ("Mehrfacheingang: Gruppenmittel", "/measure/use-group-averages", True,
         "Im Messen-Fenster (mehrere Eingaenge): 'Gruppenmittel verwenden' ein."),
        ("UMIK-X-Module nicht mitteln", "/measure/average-umikx-modules", False, "Im Messen-Fenster: 'UMIK-X-Module mitteln' aus."),
        ("Kein Zeitversatz", "/measure/timing/offset", 0.0, "Im Messen-Fenster > Timing: Versatz 0."),
        ("Loopback-Kal nicht mischen", "/measure/timing/reference/looback-cal/merge", False,
         "Im Messen-Fenster > Timing: Loopback-Kalibrierung zusammenfuehren aus."),
        ("Bittiefe mindestens 16 Bit", "/audio/java/format", None, "Einstellungen > Soundkarte: Bittiefe 16 oder 24 Bit."),
        ("Keine Eingangs-Verzerrungskompensation", "/audio/input-distortion-compensation-polynomial", None,
         "Einstellungen > Verzerrung: Eingangs-Kompensation zuruecksetzen (neutral)."),
        ("Keine Ausgangs-Verzerrungskompensation", "/audio/output-distortion-compensation-polynomial", None,
         "Einstellungen > Verzerrung: Ausgangs-Kompensation zuruecksetzen (neutral)."),
    ]
    if timing == "Acoustic":
        p += [
            (f"Referenz-Ausgang {ref_kanal}", "/audio/java/ref-output-channel", {"channel": ref_kanal},
             f"Im Messen-Fenster > Timing-Referenz: Referenz-Ausgang '{ref_kanal}' (immer derselbe Lautsprecher)."),
            ("Akustische Referenz ohne Trimmung", "/measure/timing/reference/acoustic/trim", 0.0,
             "Im Messen-Fenster > Timing-Referenz: Trimmung 0."),
        ]
    def kompensationen(v: Any) -> dict:
        komp = v.get("compensations") if isinstance(v, dict) else None
        return komp if isinstance(komp, dict) else {}

    def neutral(v: Any) -> bool:
        komp = kompensationen(v)
        return bool(komp) and all(
            isinstance(k, dict) and k.get("polyCoefficients") == [1.0]
            and k.get("polyPhases", [0.0]) in ([0.0], [])
            for k in komp.values())

    def repr_kurz(v: Any) -> str:
        return f"{v!r}"[:80]

    def beschreibe_kompensation(v: Any) -> str:
        return repr_kurz(v) if kompensationen(v) else "Kompensation unbekannt"

    def bittiefe(v: Any) -> bool:
        return int((v or {}).get("inputBits", 0)) >= 16 and int((v or {}).get("outputBits", 0)) >= 16

    def ohne_ausgangskal(v: Any) -> bool:
        return not (((v or {}).get("calData") or {}).get("calFilePath"))

    def eingangskal_einfach(v: Any) -> bool:
        return (v or {}).get("inputDeviceIsCWeighted") is False and (v or {}).get("separateCalFileForEachInput") is False

    erg = []
    for name, pfad, soll, anweisung in p:
        pr = {"/audio/output-cal": ohne_ausgangskal, "/audio/input-cal": eingangskal_einfach,
              "/audio/input-distortion-compensation-polynomial": neutral,
              "/audio/output-distortion-compensation-polynomial": neutral,
              "/audio/java/format": bittiefe}.get(pfad) or _gleich_wert(soll)
        erg.append(Pruefpunkt(name, pfad, pr, anweisung,
                              beschreibe=beschreibe_kompensation if pr is neutral else repr_kurz))
    erg.append(Pruefpunkt("Mikrofon-Kanal", "/audio/java/input-channel", lambda v: isinstance(v, dict) and "channel" in v,
                          "Einstellungen > Soundkarte: Eingangskanal waehlen.",
                          hinweis_wenn_ok="Ob der Mikrofon-Kanal stimmt, zeigt erst die erste Messung (kommt der Ton an?)."))
    return erg


#: Nicht ueber REW lesbar (Windows/Geraet/Raum): einmal je Lauf ansagen und bestaetigen lassen.
#: Ob es passt, zeigt indirekt die erste Messung (Rauschabstand, Uebersteuerungs-Abbruch).
WINDOWS_CHECKLISTE = (
    "Windows: Mikrofon-Lautstaerke hoch (80-100 %) - Einstellungen > System > Sound > Eingabe.",
    "Windows: Audioverbesserungen und Rauschunterdrueckung fuer das Mikrofon AUS (gleiche Stelle, Eingabegeraet).",
    "Lautsprecher: normale Unterhaltungslautstaerke, waehrend der Kampagne nicht mehr verstellen.",
    "Keine anderen Programme mit Ton (Musik, Videos), Benachrichtigungstoene aus.",
    "Raum ruhig: Fenster zu, Fernseher, Lueftung und Geraete mit Geraeusch aus.",
)


def windows_checkliste(ws: RewWorkspace, eingabe: Callable[[str], str] = input,
                       ausgabe: Callable[[str], None] = print) -> None:
    ausgabe("Ausserhalb von REW (kann Spatial nicht lesen) - bitte einmal pruefen:")
    for i, punkt in enumerate(WINDOWS_CHECKLISTE, 1):
        ausgabe(f"  {i}. {punkt}")
    vorher = _messungs_ids(ws)
    eingabe("Alles erledigt? Enter druecken. ")
    ws._log("checkliste_ausserhalb_rew", punkte=list(WINDOWS_CHECKLISTE), bestaetigt=True)
    nachher = _messungs_ids(ws)
    zu_frueh = sorted(nachher - vorher) if vorher is not None and nachher is not None else []
    if zu_frueh:  # Nutzertest 14.12.2026: 7 Messungen in REW, waehrend Spatial noch auf Enter wartete
        ausgabe(f"ACHTUNG In REW wurde schon gemessen ({len(zu_frueh)} Messung(en)), während Spatial noch auf "
                "Enter wartete. Diese Messungen zählen nicht und bleiben unverändert in REW. "
                "Ab jetzt erst nach der Ansage hier messen.")
        ws._log("messungen_vor_start", anzahl=len(zu_frueh))
        ws.registriere_nutzermessungen(zu_frueh, "vor Start (Checkliste)")


def _messungs_ids(ws: RewWorkspace) -> set[str] | None:
    try:
        return {str(m.get("uuid")) for m in (ws._liste() or {}).values()}
    except Exception:  # noqa: BLE001 - nur ein Hinweis, nie ein Abbruchgrund
        return None


#: Begruendung: Bluetooth- und USB-Latenz schwankt; ohne Timing-Referenz sind Laufzeiten zwischen
#: Messungen nicht vergleichbar (L/R, Summen, Subwoofer). REW-Wert -> Bezeichnung fuer den Menschen.
TIMING_NAMEN = {"None": "keine", "Acoustic": "akustisch", "Loopback": "Loopback", "Wired": "Kabel"}
TIMING_ANWEISUNG = {
    "Acoustic": "Im Messen-Fenster: bei 'Timing-Referenz' 'Akustisch' waehlen. Als Referenz-Ausgang denselben "
                "Lautsprecher (bzw. den Kanal, der zuerst gemessen wird) einstellen.",
    "None": "Im Messen-Fenster: bei 'Timing-Referenz' 'Keine' waehlen.",
}


def _setzbar(ws: RewWorkspace, p: Pruefpunkt) -> bool:
    if p.funktion is None or p.soll_wert is None:
        return False
    try:
        ws.profil.require(p.funktion, ws.version)
        return True
    except ToolProfileError:
        return False


def vorbereiten(ws: RewWorkspace, punkte: list[Pruefpunkt], eingabe: Callable[[str], str] = input,
                ausgabe: Callable[[str], None] = print, max_versuche: int = 3) -> Vorbereitung:
    """Jeden Prueftpunkt lesen; setzen (belegt) oder als Handgriff ansagen und nachpruefen."""
    erg = Vorbereitung()
    for p in punkte:
        ist = ws._lies(p.pfad)
        if p.pruefe(ist):
            erg.ergebnisse.append(Ergebnis(p.name, "ok", ist, p.hinweis_wenn_ok or ""))
            if p.hinweis_wenn_ok:
                ausgabe(f"HINWEIS {p.hinweis_wenn_ok}")
            continue
        if _setzbar(ws, p):
            try:
                ist = ws.setze(p.pfad, p.soll_wert, p.funktion, p.methode)  # type: ignore[arg-type]
                if p.pruefe(ist):
                    erg.ergebnisse.append(Ergebnis(p.name, "gesetzt", ist, "von Spatial eingestellt"))
                    ausgabe(f"OK   {p.name}  (von Spatial eingestellt)")
                    continue
            except RewSchreibstopp:
                raise
            except RewStepError as x:
                ausgabe(f"...  {p.name}: Einstellen per Spatial gescheitert ({x}) - bitte von Hand.")
        for versuch in range(1, max_versuche + 1):
            ausgabe(f"TUN  {p.anweisung}")
            eingabe("     Fertig? Enter druecken. ")
            ist = ws._lies(p.pfad)
            if p.pruefe(ist):
                erg.ergebnisse.append(Ergebnis(p.name, "handgriff_ok", ist, f"nach Versuch {versuch}"))
                ausgabe(f"OK   {p.name}")
                break
            ausgabe(f"NOCH NICHT: {p.name} - in REW steht noch: {p.beschreibe(ist)}.")
        else:
            erg.ergebnisse.append(Ergebnis(p.name, "offen", ist, "nach Handgriff nicht erreicht"))
            ausgabe(f"OFFEN {p.name} - die Kampagne startet nicht, solange das offen ist.")
    ws._log("vorbereitung", ergebnisse=[e.__dict__ for e in erg.ergebnisse], bereit=erg.bereit)
    ok = sum(e.status != "offen" for e in erg.ergebnisse)
    ausgabe(f"{ok} von {len(erg.ergebnisse)} Einstellungen stimmen.")
    ausgabe("BEREIT fuer die erste Messung." if erg.bereit else "NICHT BEREIT - siehe OFFEN oben.")
    return erg


# ---------------------------------------------------------------------------
# Stufe 2: Messen (Mensch klickt in REW auf "Messen"), Erkennen, Sofortpruefung
# ---------------------------------------------------------------------------

#: Arbeitshypothese wie guided_session.QcThresholds (vor der ersten echten Kampagne zu belegen).
MIN_SNR_DB = 20.0
TIMING_TEXTE = {"None": ("keine timing-referenz",), "Acoustic": ("akustische referenz",)}


#: Jeder Handgriff einzeln, mit Ort der Klickstelle (Bedienung ohne Vorkenntnisse).
MESS_SCHRITTE = (
    "1. In REW oben links auf 'Messen' klicken (Mikrofon-Symbol). Das Messen-Fenster geht auf.",
    "2. Im Messen-Fenster unten rechts auf 'Start' klicken.",
    "3. Still sein, bis der Pfeifton (tief nach hoch, einige Sekunden) aufhoert.",
    "4. Zeigt REW danach ein Hinweisfenster (z. B. 'Geringer Rauschabstand'): dort auf 'OK' klicken.",
)
#: Unter MIN_SNR_DB + KNAPP_DB gilt eine gute Messung als knapp: Hinweis fuer die naechste Position.
KNAPP_DB = 3.0
#: So weit unter der Schwelle kommt das Signal vermutlich gar nicht an (Ausgang/Eingang pruefen).
KEIN_SIGNAL_DB = 8.0


@dataclass
class Messbefund:
    uuid: str | None
    titel: str = ""
    urteil: str = "wiederholen"  # gut | wiederholen
    gruende: list[str] = field(default_factory=list)
    werte: dict[str, Any] = field(default_factory=dict)


def warte_auf_messung(ws: RewWorkspace, bekannt: set[str], timeout_s: float = 600.0,
                      takt_s: float = 1.0, uhr: Callable[[], float] | None = None,
                      schlaf: Callable[[float], None] | None = None) -> list[str]:
    """Wartet, bis neue Messungen erscheinen; liefert deren UUIDs (leer bei Zeitablauf)."""
    import time as _t
    uhr = uhr or _t.monotonic
    schlaf = schlaf or _t.sleep
    t0 = uhr()
    while True:
        neu = [str(m.get("uuid")) for m in (ws._liste() or {}).values() if str(m.get("uuid")) not in bekannt]
        if neu:
            schlaf(min(takt_s, 2.0))  # REW schreibt die Messung noch fertig
            return [str(m.get("uuid")) for m in (ws._liste() or {}).values() if str(m.get("uuid")) not in bekannt]
        if uhr() - t0 >= timeout_s:
            return []
        schlaf(takt_s)


def sofortpruefung(ws: RewWorkspace, uuid: str, punkte: list[Pruefpunkt], timing_soll: str = "Acoustic",
                   min_snr_db: float = MIN_SNR_DB) -> Messbefund:
    """Nur lesend. Urteil 'gut' nur, wenn alle Pruefungen bestehen; jeder Grund in einfachen Worten."""
    m = ws._lies(f"/measurements/{uuid}") or {}
    b = Messbefund(uuid, str(m.get("title", "")))
    snr = m.get("signalToNoisedB")
    b.werte.update({"signalToNoisedB": snr, "sampleRate": m.get("sampleRate"), "timingReference": m.get("timingReference")})
    if not (type(snr) is int or (type(snr) is float and math.isfinite(snr))):
        b.gruende.append("REW nennt keinen Rauschabstand - Messung pruefen.")
    elif snr < min_snr_db - KEIN_SIGNAL_DB:
        b.gruende.append(f"Ton kommt kaum an ({snr:.1f} dB, nötig {min_snr_db:.1f} dB). -> Signalweg und Stoerquellen pruefen. "
                         "Kein Pfeifton zu hören? Dann ist der falsche Lautsprecher gewählt.")
    elif snr < min_snr_db:
        b.gruende.append(f"Knapp zu leise ({snr:.1f} dB, nötig {min_snr_db:.1f} dB). -> Stoerquellen und Messweg pruefen.")
    sr = m.get("sampleRate")
    if not isinstance(sr, (int, float)) or float(sr) != 48000.0:
        b.gruende.append(f"Falsche Abtastrate ({sr}) - Einstellungen pruefen.")
    tr = str(m.get("timingReference", "")).strip().casefold()
    if tr not in TIMING_TEXTE.get(timing_soll, ()):
        b.gruende.append(f"Timing-Referenz '{m.get('timingReference')}' passt nicht zur Vorgabe '{timing_soll}'.")
    w = ws._lies(f"/measurements/{uuid}/ir-windows")
    if not isinstance(w, dict) or not all(type(w.get(k)) is bool for k in ("addFDW", "addMTW")):
        b.gruende.append("Fensterzustand nicht belegt - FDW und MTW pruefen.")
    elif w["addFDW"] or w["addMTW"]:
        b.gruende.append("In REW ist eine frequenzabhaengige Fensterung (FDW/MTW) aktiv - ausschalten.")
    for p in punkte:  # Kette noch im Sollzustand? (Bluetooth-Geraete schaltet REW teils selbst um)
        ist = ws._lies(p.pfad)
        if p.pfad == SCHUTZ_PFAD:
            b.werte["schutz_nach_messung"] = ist
        if not p.pruefe(ist):
            b.gruende.append(f"Einstellung hat sich geaendert: {p.name}. Erst wieder einstellen, dann wiederholen.")
    b.urteil = "gut" if not b.gruende else "wiederholen"
    ws._log("sofortpruefung", uuid=uuid, urteil=b.urteil, gruende=b.gruende, werte=b.werte)
    return b


FENSTERTITEL = "Spatial - geführte Messung"
REW_TITEL_ANFANG = "REW V"
ANTEIL_REW = 0.62  # linker Bildschirmteil fuer REW, rechts Spatial


def _win_fenster(titel_anfang: str) -> int:
    """Erstes sichtbares Fenster, dessen Titel so beginnt (Windows), sonst 0."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    gefunden: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # pyright: ignore[reportAttributeAccessIssue]  # nur Windows
    def je_fenster(hwnd: int, _: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.startswith(titel_anfang):
                gefunden.append(hwnd)
                return False
        return True

    user32.EnumWindows(je_fenster, 0)
    return gefunden[0] if gefunden else 0


def fenster_anordnen(eigener_titel: str = FENSTERTITEL) -> bool:
    """REW links, Spatial rechts daneben (Nutzertest 13.12.2026: 'muss man auf REW oder das
    schwarze Fenster schauen?'). Nur Fensterlage, keine REW-Einstellung; scheitert still."""
    import sys
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        ctypes.windll.kernel32.SetConsoleTitleW(eigener_titel)  # type: ignore[attr-defined]
        import time as _t
        _t.sleep(0.3)  # Terminal uebernimmt den Titel verzoegert
        rect = wintypes.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
        breite, hoehe = rect.right - rect.left, rect.bottom - rect.top
        grenze = rect.left + int(breite * ANTEIL_REW)
        rew, eigen = _win_fenster(REW_TITEL_ANFANG), _win_fenster(eigener_titel)
        for hwnd, x, w in ((rew, rect.left, grenze - rect.left), (eigen, grenze, rect.right - grenze)):
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE (aus Vollbild holen)
                user32.MoveWindow(hwnd, x, rect.top, w, hoehe, True)
        return bool(rew and eigen)
    except Exception:  # noqa: BLE001 - reine Bequemlichkeit, nie ein Abbruchgrund
        return False


def fenster_nach_vorne(eigener_titel: str = FENSTERTITEL) -> None:
    """Holt das Spatial-Fenster nach vorne (Windows; sonst nichts). Nutzertest 13.12.2026:
    das Fenster lag hinter REW und die Ansagen wurden nie gesehen."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = _win_fenster(eigener_titel) or ctypes.windll.kernel32.GetConsoleWindow()  # type: ignore[attr-defined]
        if hwnd:
            user32.keybd_event(0x12, 0, 0, 0)  # Alt kurz druecken: Windows erlaubt dann den Fokuswechsel
            user32.keybd_event(0x12, 0, 2, 0)
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
    except Exception:  # noqa: BLE001
        pass


class Anzeige:
    """Bildschirm der Kampagne (Nutzertest 13.12.2026: fortlaufender Text war unuebersichtlich).
    Mit `leeren` wird das Fenster je Schritt geleert und nur Fortschritt, letzte Meldung und
    der aktuelle Handgriff gezeigt; ohne `leeren` (Tests) wird nur zeilenweise ausgegeben."""

    def __init__(self, ausgabe: Callable[[str], None] = print, leeren: Callable[[], None] | None = None,
                 positionen: int = 1) -> None:
        self.ausgabe, self.leeren = ausgabe, leeren
        self.status = ["offen"] * positionen
        self.letzte: list[str] = []

    def fortschritt(self) -> str:
        zeichen = {"offen": "○", "jetzt": "●", "gut": "✓", "abbruch": "✗"}
        return "Messungen:  " + "  ".join(f"{i} {zeichen[s]}" for i, s in enumerate(self.status, 1))

    def zeige(self, jetzt: list[str]) -> None:
        if self.leeren is not None:
            self.leeren()
            self.ausgabe("SPATIAL - geführte Messung")
            self.ausgabe(self.fortschritt())
            self.ausgabe("-" * 40)
        for z in self.letzte:
            self.ausgabe(z)
        if self.letzte and jetzt:
            self.ausgabe("")
        for z in jetzt:
            self.ausgabe(z)


#: Ab der ersten guten Messung einer Kampagne bleibt die Lautstaerke fest (Nutzertest 14.12.2026:
#: "lauter stellen" mitten in der Kampagne macht Positionen und Vorher/Nachher unvergleichbar).
#: Bis dahin dient die erste Position als Pegelprobe; ihre Fehlversuche werden verworfen.
RAT_LAUTSTAERKE_FEST = ("-> Lautstärke NICHT verstellen (sonst sind die Messungen nicht vergleichbar). Ruhe "
                        "herstellen; Lautsprecher noch an und verbunden? Dann wiederholen. Reicht es nicht: "
                        "Strg+C, Pegelplan pruefen, Kampagne neu starten.")


def _rat_bei_fester_lautstaerke(gruende: list[str]) -> list[str]:
    neu = []
    for g in gruende:
        if g.startswith("Knapp zu leise"):
            g = g.split(" -> ")[0] + " " + RAT_LAUTSTAERKE_FEST
        elif g.startswith("Ton kommt kaum an"):
            g = (g.split(" -> ")[0] + " Lautsprecher aus, im Standby oder Bluetooth getrennt? " + RAT_LAUTSTAERKE_FEST)
        neu.append(g)
    return neu


def messen(ws: RewWorkspace, punkte: list[Pruefpunkt], ansage: str, eingabe: Callable[[str], str] | None = None,
           ausgabe: Callable[[str], None] = print, timing_soll: str = "Acoustic", max_versuche: int = 3,
           warten: Callable[[set[str]], list[str]] | None = None, kurzname: str | None = None,
           anzeige: Anzeige | None = None, nummer: int = 1, von: int = 1, verwerfen: bool = True,
           lautstaerke_fest: bool = False) -> Messbefund:
    """Eine Messposition: Handgriff ansagen, auf genau eine neue Messung warten, sofort pruefen.
    Die Messung gehoert dem Nutzer und wird nicht veraendert. `lautstaerke_fest`: eine fruehere
    Position war gut - dann nie "lauter stellen" raten."""
    warten = warten or (lambda bek: warte_auf_messung(ws, bek))
    anzeige = anzeige or Anzeige(ausgabe)
    if 0 < nummer <= len(anzeige.status):
        anzeige.status[nummer - 1] = "jetzt"
    befund = Messbefund(None)
    for versuch in range(1, max_versuche + 1):
        schutz = [p for p in punkte if p.pfad == SCHUTZ_PFAD]
        schutz_vorher = ws._lies(SCHUTZ_PFAD)
        if len(schutz) != 1 or not schutz[0].pruefe(schutz_vorher):
            raise SchutzFehler("Schutz vor Messung nicht bestaetigt. Nicht starten, Einstellungen pruefen.")
        bekannt = ws.kampagnenbestand()
        anzeige.zeige([
            f"JETZT  Messung {nummer} von {von}" + (f"  (Versuch {versuch} von {max_versuche})" if versuch > 1 else ""),
            f"   {ansage}",
            "   1. In REW links oben: 'Messen'",
            "   2. Im Messen-Fenster unten rechts: 'Start'",
            "   3. Still sein, bis der Ton aus ist",
            "   4. Hinweisfenster von REW? -> 'OK'",
            "   Hier nichts drücken - Spatial meldet sich.",
        ])
        if eingabe is not None:  # nur Tests: simuliert den Klick in REW
            eingabe("")
        neu = warten(bekannt)
        fenster_nach_vorne()
        if neu:  # vom Menschen ausgeloest: dem Anwender zuordnen (Abschluss-Abgleich, nie loeschen)
            ws.registriere_nutzermessungen(list(neu), f"Messung {nummer} Versuch {versuch}")
        if len(neu) != 1:
            befund = Messbefund(None, gruende=["Keine neue Messung gefunden." if not neu else
                                                f"{len(neu)} neue Messungen gleichzeitig - bitte nur eine Messung starten."])
            anzeige.letzte = [f"Letzte Messung: WIEDERHOLEN - {befund.gruende[0]}"]
            continue
        befund = sofortpruefung(ws, neu[0], punkte, timing_soll)
        befund.werte["schutz_vor_messung"] = schutz_vorher
        if not schutz[0].pruefe(befund.werte.get("schutz_nach_messung")):
            raise SchutzFehler("Schutz nach Messung nicht bestaetigt. Messung ungueltig, Kampagne gestoppt.")
        if lautstaerke_fest:
            befund.gruende = _rat_bei_fester_lautstaerke(befund.gruende)
        if kurzname:
            try:
                befund.titel = ws.benenne_kampagnenmessung(neu[0], f"{kurzname} V{versuch} {befund.urteil}")
            except RewSchreibstopp:
                raise
            except (RewStepError, ToolProfileError) as x:
                ausgabe(f"(Hinweis: Messung konnte in REW nicht benannt werden: {x})")
        if befund.urteil == "gut":
            snr = befund.werte["signalToNoisedB"]
            anzeige.letzte = [f"Messung {nummer}: GUT ({snr:.1f} dB Rauschabstand)."]
            if snr < MIN_SNR_DB + KNAPP_DB:
                if lautstaerke_fest:
                    anzeige.letzte.append("   Das war knapp. Lautstärke trotzdem nicht mehr verstellen - sonst sind "
                                          "die Messungen nicht vergleichbar. Auf Ruhe achten.")
                else:
                    anzeige.letzte.append("   Das war knapp. Stoerquellen pruefen. Bei Pegelwechsel neu planen "
                                          "und Kampagne neu starten.")
            if 0 < nummer <= len(anzeige.status):
                anzeige.status[nummer - 1] = "gut"
            if anzeige.leeren is None:
                anzeige.zeige([])
            return befund
        anzeige.letzte = ["Letzte Messung: WIEDERHOLEN"] + [f"   {g}" for g in befund.gruende]
        if verwerfen and befund.uuid and befund.uuid in ws.kampagne:
            try:
                ws.verwerfe_kampagnenmessung(befund.uuid, "; ".join(befund.gruende))
                anzeige.letzte.append("   (Der Fehlversuch wurde aus REW entfernt.)")
            except RewSchreibstopp:
                raise
            except (RewStepError, ToolProfileError) as x:
                anzeige.letzte.append(f"   (Fehlversuch konnte nicht entfernt werden: {x})")
    if 0 < nummer <= len(anzeige.status):
        anzeige.status[nummer - 1] = "abbruch"
    anzeige.letzte = [f"Messung {nummer}: ABGEBROCHEN nach {max_versuche} Versuchen."] + \
                     [f"   {g}" for g in befund.gruende] + ["   Ursache klären, bevor es weitergeht."]
    if anzeige.leeren is None:
        anzeige.zeige([])
    return befund


def _bericht_speichern(bericht: dict[str, Any], ordner: str | None) -> str | None:
    import json
    from pathlib import Path
    try:
        ziel = Path(ordner) if ordner else Path.home() / "Documents" / "Spatial-Kampagnen"
        ziel.mkdir(parents=True, exist_ok=True)
        datei = ziel / f"kampagne_{bericht['lauf']}.json"
        with open(datei, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(bericht, fh, indent=1, ensure_ascii=False, default=str)
        return str(datei)
    except OSError:
        return None



def rew_erreichbar(url: str, timeout_s: float = 2.0) -> bool:
    """True, wenn die REW-API unter `url` auf GET /version antwortet."""
    return version_reachable(url, timeout_s)


def warte_auf_rew(url: str, max_warten_s: float, *, pruefe: Callable[[str], bool] = rew_erreichbar,
                  schlafe: Callable[[float], None] = time.sleep, takt_s: float = 2.0) -> bool:
    """Wartet, bis REW mit laufendem API-Server erreichbar ist (REW startet langsamer als das Skript)."""
    if pruefe(url):
        return True
    print(f"Warte auf REW (API-Server {url}) ... REW starten bzw. Startdialog schliessen. "
          f"Hoechstens {max_warten_s:.0f} s, Abbruch mit Strg+C.", flush=True)
    gewartet = 0.0
    while gewartet < max_warten_s:
        schlafe(takt_s)
        gewartet += takt_s
        if pruefe(url):
            print("REW erreichbar.", flush=True)
            return True
    print(f"FEHLER REW-API unter {url} nach {max_warten_s:.0f} s nicht erreichbar. "
          "REW starten, API-Server pruefen (Einstellungen > API, Port 4735) und neu aufrufen.", flush=True)
    return False

def _jbl_reihe(ws: RewWorkspace, a: argparse.Namespace, punkte: list[Pruefpunkt]) -> int:
    """Ein Ort, sieben manuelle Sweeps. Keine Mittelung verschiedener Varianten."""
    pfad = "/measure/sweep/configuration"
    original = ws._lies(pfad)
    if not isinstance(original, dict) or not all(k in original for k in
            ("length", "startFrequency", "endFrequency", "fillSilenceWithDither")):
        print("REW-Ausgangszustand unbekannt. Abbruch.")
        return 2
    anzeige = Anzeige(print, None, len(SWEEP_TEST))
    messungen = []
    try:
        for i, (step, (variant, end, length)) in enumerate(SWEEP_TEST.items(), 1):
            label = f"{step} {variant} / {length} / 15-{end} Hz"
            print(label, "- JBL und Laptop nicht bewegen.")
            sweep = Pruefpunkt(label, pfad,
                               lambda v, e=end, n=length: isinstance(v, dict) and v.get("length") == n
                               and v.get("startFrequency") == 15 and v.get("endFrequency") == e
                               and v.get("fillSilenceWithDither") is False,
                               f"REW > Messen: {length}, Start 15 Hz, Ende {end} Hz. Dither in der Stille aus.")
            checks = [sweep if p.pfad == pfad else p for p in punkte]
            if not vorbereiten(ws, checks if i == 1 else [sweep]).bereit:
                return 2
            if i == 1:
                windows_checkliste(ws)
                print("Laptopmikrofon unkalibriert. Nur Funktionstest mit extern geprueftem Pegel, unveraendert lassen.")
            for punkt in checks:
                if not punkt.pruefe(ws._lies(punkt.pfad)):
                    print("Abbruch vor dem Sweep. Abweichung:", punkt.name)
                    return 2
            b = messen(ws, checks, label + " / L+R, Position fest.", timing_soll=a.timing,
                       kurzname=f"{step}_{variant}", anzeige=anzeige, nummer=i, von=7,
                       lautstaerke_fest=True, max_versuche=1, verwerfen=False)
            messungen.append(dict(schritt=step, variante=variant, laenge=length, start_hz=15, ende_hz=end,
                                  titel=b.titel, urteil=b.urteil, gruende=b.gruende, werte=b.werte))
            if b.urteil != "gut":
                print("Reihe unvollstaendig. Ursache klaeren und mit V01 neu beginnen.")
                return 1
        print("7 von 7 Schritten bestanden. Nur Funktionstest.")
        return 0
    finally:
        print("REW-Sweep manuell wiederherstellen und pruefen:", original)
        datei = _bericht_speichern(dict(lauf=ws.lauf, profil="JBL-Vorabtest", rew=ws.version,
                                         schutz_db_spl=a.schutz_db, messgrenze_db_spl=a.messgrenze_db,
                                         ausgang=a.ausgang, eingang=a.eingang, vorher=original,
                                         messungen=messungen, protokoll=ws.protokoll), a.berichtordner)
        print(f"Bericht: {datei}" if datei else "WARNUNG: Bericht nicht gespeichert.")


def main(argv: list[str] | None = None) -> int:
    """Funktionstest/Kampagne: python -m spatial_analyzer.messkampagne --ausgang ... --eingang ... --positionen 3"""
    ap = argparse.ArgumentParser(description="Gefuehrte REW-Messkampagne (Vorbereitung + Messen mit Sofortpruefung)")
    ap.add_argument("--ausgang", required=True, help="REW-Ausgabegeraet, genau wie in REW angezeigt")
    ap.add_argument("--eingang", required=True, help="REW-Eingabegeraet, genau wie in REW angezeigt")
    ap.add_argument("--kalibrierdatei", default=None, help="Mikrofon-Kalibrierdatei; ohne: nur Funktionstest")
    ap.add_argument("--timing", default="Acoustic", choices=sorted(TIMING_TEXTE),
                    help="Timing-Referenz (Standard akustisch: Laufzeiten bleiben vergleichbar)")
    ap.add_argument("--positionen", type=int, default=3)
    ap.add_argument("--url", default="http://localhost:4735")
    ap.add_argument("--rew-warten", type=float, default=180.0,
                    help="Sekunden, die auf den REW-API-Server gewartet wird (REW spaeter geoeffnet)")
    ap.add_argument("--berichtordner", default=None,
                    help="Ordner fuer den Kampagnenbericht (Standard: Dokumente/Spatial-Kampagnen)")
    ap.add_argument("--schutz-db", type=int, help="Vorab festgelegte REW-Abbruchgrenze der Reihe in dB SPL")
    ap.add_argument("--messgrenze-db", type=int, help="Belegte obere Messgrenze vor Clipping in ganzen dB SPL")
    ap.add_argument("--jbl-vorabtest", action="store_true", help="Sieben JBL-Sweeps am festen Ort")
    a = ap.parse_args(argv)
    from . import rew_client
    print(f"REW-Modul: {rew_client.__file__}")
    if a.jbl_vorabtest and a.kalibrierdatei:
        ap.error("JBL-Vorabtest nur mit Laptopmikrofon.")
    befunde: list[Messbefund] = []
    try:
        try:
            if a.messgrenze_db is None:
                a.messgrenze_db = int(input("Belegte Messgrenze vor Clipping (dB SPL, leer = Abbruch): "))
            if a.schutz_db is None:
                a.schutz_db = int(input("Geplante Schutzgrenze dieser Reihe (dB SPL, leer = Abbruch): "))
        except (EOFError, ValueError):
            print("Keine gueltige Pegelplanung. Kampagne startet nicht.")
            return 2
        punkte = sollzustand(a.ausgang, a.eingang, a.kalibrierdatei, a.timing,
                             sweep_laenge=WOHNZIMMER_SWEEP_LAENGE,
                             schutz_db=a.schutz_db, messgrenze_db=a.messgrenze_db)
        if not warte_auf_rew(a.url, a.rew_warten):
            return 3
        rew_client.pruefe_einzelinstanz(a.url)
        fenster_anordnen()  # Nutzertest 14.12.2026: schon bei Vorbereitung und Checkliste nebeneinander
        fenster_nach_vorne()
        return _kampagne(a, punkte, befunde)
    except (SchutzFehler, RewApiError, RewStepError, ToolProfileError) as exc:
        if rew_antwortet_nicht(exc):  # R2: auch als Schreibstopp (z. B. Zeitablauf in der Sicherung)
            print(REW_HAENGT_MELDUNG)
            print(f"   (technisch: {exc})")
        else:
            print(f"STOPP: {exc}")
        for hinweis in getattr(exc, "__notes__", ()):
            if hinweis.startswith("REW-Abschluss:"):
                print(hinweis)
        return 2
    except KeyboardInterrupt:
        print("\nAbgebrochen mit Strg+C. REW wurde noch nicht verändert.", flush=True)
        return 130


#: GP3 (Generalprobe 19.12.2026): REW 90 s angehalten -> nur "Read timed out" ohne Handlungsanweisung.
#: R2 (Astra 19.12.): nur Belegtes sagen - ob ein Teilbericht entstand, meldet _teilbericht selbst;
#: der Zustand der Messungen steht in den REW-Abschluss-Hinweisen bzw. ist in REW zu pruefen.
REW_HAENGT_MELDUNG = "\n".join((
    "STOPP: REW antwortet nicht oder die Verbindung zu REW ist abgebrochen.",
    "   REW nicht schließen und nicht neu messen. Warten, bis REW wieder reagiert.",
    "   Danach in REW prüfen: Messungen mit '[SPATIAL' und deine eigenen Messungen.",
    "   Die Kampagne erst neu starten, wenn REW wieder normal läuft.",
))

_VERBINDUNG = ("timed out", "ConnectTimeout", "ReadTimeout", "Connection refused", "Max retries exceeded",
               "ConnectionError", "RemoteDisconnected", "Connection aborted")


def rew_antwortet_nicht(exc: BaseException) -> bool:
    """Zeitablauf oder Verbindungsabbruch zur REW-API irgendwo in der Fehlerkette (auch hinter einem
    Schreibstopp, der die Ursache nur als Text oder als __context__ traegt)."""
    gesehen: set[int] = set()
    kette: BaseException | None = exc
    while kette is not None and id(kette) not in gesehen:
        gesehen.add(id(kette))
        if any(s in f"{type(kette).__name__} {kette}" for s in _VERBINDUNG):
            return True
        kette = kette.__cause__ or kette.__context__
    return False


def _teilbericht(ws: RewWorkspace, a: argparse.Namespace, befunde: list[Messbefund], grund: str) -> None:
    """GP2 (Generalprobe 19.12.2026): auch nach Abbruch festhalten, welche Positionen schon gemessen sind."""
    bericht = {"lauf": ws.lauf, "abgebrochen": grund, "schutz_db_spl": a.schutz_db,
               "messgrenze_db_spl": a.messgrenze_db,
               "geraete": {"ausgang": a.ausgang, "eingang": a.eingang, "timing": a.timing,
                           "positionen": a.positionen, "rew": ws.version},
               "messungen": [{"titel": b.titel, "urteil": b.urteil, "gruende": b.gruende, "werte": b.werte}
                             for b in befunde],
               "protokoll": ws.protokoll}
    datei = _bericht_speichern(bericht, a.berichtordner)
    print(f"Teilbericht ({len(befunde)} von {a.positionen} Positionen): {datei}" if datei
          else "WARNUNG: Teilbericht nicht gespeichert.", flush=True)


def abbruch_meldung(protokoll: list[dict[str, Any]]) -> str:
    """Meldung nach Strg+C: nur behaupten, was das Protokoll des Arbeitsbereichs belegt (Review #212)."""
    ende = next((e for e in reversed(protokoll) if e.get("schritt") == "ende"), None)
    if ende is None:
        return ("Abgebrochen mit Strg+C, bevor Spatial fertig aufräumen konnte. Bitte in REW prüfen: "
                "Einstellungen (Messpegel, Geräte) und Messungen mit '[SPATIAL'.")
    if ende.get("fehler"):
        return ("Abgebrochen mit Strg+C. Zurücksetzen UNVOLLSTÄNDIG - bitte in REW prüfen: "
                + "; ".join(str(f) for f in ende["fehler"]))
    return ("Abgebrochen mit Strg+C. Spatial hat seine REW-Einstellungen zurückgesetzt; "
            "deine Messungen in REW sind unverändert.")


def _kampagne(a: argparse.Namespace, punkte: list[Pruefpunkt], befunde: list[Messbefund]) -> int:
    from .rew_workspace import http_transport
    arbeitsbereich = RewWorkspace(http_transport(a.url))
    gespeichert = False
    try:
        with arbeitsbereich as ws:
            ws._log("pegelplan", schutz_db_spl=a.schutz_db, messgrenze_db_spl=a.messgrenze_db,
                    generator_dbfs=MESSPEGEL_DBFS)
            if a.jbl_vorabtest:
                # R1 (Astra 19.12.): _jbl_reihe schreibt ihren Bericht selbst im finally - nie ueberschreiben.
                gespeichert = True
                return _jbl_reihe(ws, a, punkte)
            if not vorbereiten(ws, punkte).bereit:
                return 2
            windows_checkliste(ws)
            if not a.kalibrierdatei:
                print("HINWEIS Ohne kalibriertes Messmikrofon wirkt die SPL-Abschaltung nicht verlaesslich: "
                      "nur Funktionstest mit extern geprueftem Pegel, keine akustische Freigabe.")
            import os
            def leeren() -> None:
                os.system("cls" if os.name == "nt" else "clear")

            anzeige = Anzeige(print, leeren, a.positionen)
            fenster_anordnen()
            anzeige.letzte = ["Vorbereitung: REW ist richtig eingestellt."]
            for i in range(1, a.positionen + 1):
                ansage = (f"Messmikrofon an Position {i} laut Messplan stellen, Spitze zur Decke." if a.kalibrierdatei
                          else "Nichts verstellen - das Mikrofon ist im Laptop.")
                befunde.append(messen(ws, punkte, ansage, timing_soll=a.timing, kurzname=f"Pos{i}",
                                      anzeige=anzeige, nummer=i, von=a.positionen,
                                      lautstaerke_fest=any(b.urteil == "gut" for b in befunde)))
            gut = sum(b.urteil == "gut" for b in befunde)
            anzeige.letzte = [f"Messung {i}: {'gut' if b.urteil == 'gut' else 'NICHT gut'}"
                              for i, b in enumerate(befunde, 1)]
            bericht: dict[str, Any] = {"lauf": ws.lauf, "kalibrierdatei": a.kalibrierdatei,
                                       "schutz_db_spl": a.schutz_db, "messgrenze_db_spl": a.messgrenze_db,
                                       "geraete": {"ausgang": a.ausgang, "eingang": a.eingang, "timing": a.timing,
                                                   "positionen": a.positionen, "rew": ws.version},
                                       "messungen": [{"titel": b.titel, "urteil": b.urteil, "gruende": b.gruende,
                                                      "werte": b.werte} for b in befunde]}
            try:
                from . import kampagne_auswertung as ka
                gute = [(b.uuid, f"Pos{i}") for i, b in enumerate(befunde, 1) if b.urteil == "gut" and b.uuid]
                aw = ka.auswerten(ka.lies_kurven(ws, [u for u, _ in gute], [p for _, p in gute]),
                                  gleiche_stelle=not a.kalibrierdatei)
                anzeige.letzte += [""] + ka.seite(aw)
                bericht["auswertung"] = ka.als_json(aw)
            except Exception as x:  # noqa: BLE001 - Auswertung darf das Ergebnis der Messungen nicht verdecken
                anzeige.letzte += ["", f"AUSWERTUNG nicht moeglich: {x}"]
                bericht["auswertung_fehler"] = str(x)
            bericht["protokoll"] = ws.protokoll
            datei = _bericht_speichern(bericht, a.berichtordner)
            gespeichert = datei is not None
            if datei:
                anzeige.letzte.append(f"   Bericht: {datei}")
            anzeige.zeige([f"ERGEBNIS: {gut} von {len(befunde)} Messungen gut.",
                           "   " + ("Alles in Ordnung." if gut == len(befunde)
                                    else "Nicht alle Messungen waren gut - Ursache klären, bevor ausgewertet wird."),
                           "   In REW heißen die Messungen '[SPATIAL ...] Pos1', 'Pos2' usw.",
                           "",
                           "Fertig. Zum Schließen eine beliebige Taste drücken."])
    except KeyboardInterrupt:
        print("\n" + abbruch_meldung(arbeitsbereich.protokoll), flush=True)
        if not gespeichert and arbeitsbereich.version:
            _teilbericht(arbeitsbereich, a, befunde, "Strg+C")
        return 130
    except BaseException as exc:
        if not gespeichert and arbeitsbereich.version:
            _teilbericht(arbeitsbereich, a, befunde, f"{type(exc).__name__}: {exc}")
        raise
    return 0 if gut == len(befunde) else 1


if __name__ == "__main__":
    raise SystemExit(main())
