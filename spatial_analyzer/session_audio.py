"""Begleitmikrofon für #147 (docs/SPECIFICATION.md §3.I). Ausschließlich Beobachtung, kein Zugriff auf REW."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from . import session_start
from .atomic_io import atomic_write_text, sha256_of
from .mitschnitt import Mitschnitt, Quelle, SounddeviceQuelle, lies_wav24
from .o1_live import O1Live
from .o1_pruefung import FS, KORR_MIN, REF_NACH, REF_VOR, finde_start
from .sweep_plan import WOHNZIMMER_SWEEP_SAMPLES

SPALTEN = "datei;urteil;art;start_s;ende_s;sicherheit;bemerkung".split(";")
ARTEN = {"Klopfen", "Brummen", "Rascheln", "Clipping", "Aussetzer", "Sonstiges"}


def lese_urteile(raw: bytes, erwartet: dict[str, float]) -> dict[str, dict[str, str]]:
    """A0-a-Format. Nur vollständige, eindeutige Antworten zur aktuellen WAV-Liste."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";", strict=True)
    if next(reader, None) != SPALTEN:
        raise ValueError("A0-a-Kopfzeile fehlt")
    result = {}
    for row in reader:
        if len(row) != len(SPALTEN):
            raise ValueError("Sieben Spalten je Urteil erforderlich")
        name, status, art, start, ende, sicherheit, bemerkung = row
        if name not in erwartet or name in result:
            raise ValueError(f"Fremde oder doppelte Datei: {name}")
        if status not in {"sauber", "stoerung", "nicht_beurteilbar"}:
            raise ValueError(f"Unbekanntes Urteil für {name}")
        if status == "stoerung":
            if art not in ARTEN or not 0 <= float(start) < float(ende) <= erwartet[name]:
                raise ValueError(f"Ungültige Störung oder Zeit für {name}")
        elif art or start or ende:
            raise ValueError(f"Widersprüchliches Urteil für {name}")
        if status == "nicht_beurteilbar":
            if not bemerkung.strip() or sicherheit:
                raise ValueError(f"Grund ohne Sicherheit erforderlich für {name}")
        elif sicherheit not in {"hoch", "mittel", "niedrig"}:
            raise ValueError(f"Sicherheit fehlt für {name}")
        result[name] = dict(zip(SPALTEN, row, strict=True))
    if result.keys() != erwartet.keys():
        raise ValueError("Urteile fehlen")
    return result


def pruefe_eintrag(d: dict[str, Any]) -> None:
    """Auch bei --resume nur eigene einfache Dateinamen unterhalb des Audioordners."""
    for key, muster in (("gruppe", r"[0-9a-f]{32}"), ("datei", r"[0-9a-f]{32}\.wav"),
                        ("sha256", r"[0-9a-f]{64}"), ("auftrag", r"[0-9a-f]{32}")):
        if key == "auftrag" and key not in d:
            continue
        if not isinstance(d.get(key), str) or not re.fullmatch(muster, d[key]):
            raise ValueError(f"ungültiges Audiofeld {key}")
    dauer = d.get("dauer_s")
    if (not isinstance(dauer, (float, int)) or isinstance(dauer, bool) or not math.isfinite(dauer) or dauer < 0
            or not isinstance(d.get("o1"), dict) or d["o1"].get("urteil") not in
            ("sauber", "stoerung", "nicht_beurteilbar") or not isinstance(d.get("messung"), str)
            or d.get("modus") != "beobachten"):
        raise ValueError("ungültige Audiobeobachtung")
    wartezeit = d.get("wartezeit_s", 0)
    if not isinstance(wartezeit, (float, int)) or not math.isfinite(wartezeit) or wartezeit < 0:
        raise ValueError("ungültige Wartezeit")


def astra_offen(d: dict[str, Any]) -> bool:
    return "astra" not in d or d["astra"] == {"urteil": "ausstehend"}


def _audio_ordner(manifest: Path) -> Path:
    return manifest.parent / (manifest.stem + "_audio")


def _widerspruch(d: dict[str, Any], antwort: dict[str, str]) -> bool:
    return {antwort["urteil"], d["o1"]["urteil"]} == {"sauber", "stoerung"}


def pruefe_auftraege(manifest: Path, entries: list[dict[str, Any]]) -> None:
    """Nach der Feldprüfung: eine Aufnahme je Messung und eine Antwort je Auftrag."""
    root = _audio_ordner(manifest)
    auftraege: dict[str, list[dict[str, Any]]] = {}
    positionen: dict[str, str] = {}
    dateien: set[str] = set()
    hashes: set[str] = set()
    for entry in entries:
        d = entry.get("audio")
        if d is None:
            continue
        name = d["datei"]
        if name in dateien or d["sha256"] in hashes:
            raise ValueError(f"WAV mehrfach zugeordnet: {name}")
        dateien.add(name)
        hashes.add(d["sha256"])
        if sha256_of(root / d["gruppe"] / name) != d["sha256"]:
            raise ValueError(f"Originalaufnahme geändert: {name}")
        if astra_offen(d) and ("csv_sha256" in d or "widerspruch" in d):
            raise ValueError(f"Offenes Urteil mit Antwortdaten: {name}")
        if "auftrag" not in d:
            if "astra" in d:
                raise ValueError(f"Astra-Urteil ohne Auftrag: {name}")
            continue  # Pause nach einem Sweep, noch keine Übergabe der Position.
        key = d["auftrag"]
        if positionen.setdefault(key, entry["position_id"]) != entry["position_id"]:
            raise ValueError(f"Verschiedene Positionen im Auftrag {key}")
        auftraege.setdefault(key, []).append(d)

    for key, daten in auftraege.items():
        ziel = root / "Astra" / key
        erwartet = {d["datei"]: d["dauer_s"] for d in daten}
        for d in daten:
            wav = ziel / d["datei"]
            if sha256_of(wav) != d["sha256"]:
                raise ValueError(f"WAV im Auftrag geändert: {wav.name}")
        if {p.name for p in ziel.glob("*.wav")} != set(erwartet):
            raise ValueError(f"WAV-Liste widerspricht Auftrag {key}")
        if all(astra_offen(d) for d in daten):
            continue  # Eine inzwischen eingetroffene CSV erst im Dialog übernehmen.
        raw = (ziel / "A0_URTEILE_ASTRA.csv").read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        try:
            antworten = lese_urteile(raw, erwartet)
        except csv.Error as exc:
            raise ValueError(f"Unlesbare CSV für Auftrag {key}: {exc}") from exc
        for d in daten:
            antwort = antworten[d["datei"]]
            if (d.get("csv_sha256") != digest or d.get("astra") != antwort
                    or d.get("widerspruch") is not _widerspruch(d, antwort)):
                raise ValueError(f"Astra-Antwort widerspricht Auftrag {key} für {d['messung']}")


def sweep_liste() -> Path:
    """Lokal geprüfte REW-Exporte, unabhängig vom Ordner der gewählten WAV."""
    return Path.home() / "Documents" / "Spatial-Kampagnen" / "Messwege" / "sweep_dateien.json"


def _eindeutige_felder(paare: list[tuple[str, Any]]) -> dict[str, Any]:
    daten = dict(paare)
    if len(daten) != len(paare):
        raise ValueError("Doppeltes Feld in der Sweep-Liste")
    return daten


def sweep_belegt(pfad: Path, bereich: tuple[int, int] | None, samples: int, digest: str) -> bool:
    """Nur eine eindeutige Zuordnung von Plan, Länge und exakter WAV zulassen."""
    if bereich is None or samples != WOHNZIMMER_SWEEP_SAMPLES:
        return False
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8-sig"), object_pairs_hook=_eindeutige_felder)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(daten, list):
        return False
    zuordnung: dict[tuple[int, int, int], str] = {}
    for eintrag in daten:
        if not isinstance(eintrag, dict):
            return False
        band = eintrag.get("bereich_hz")
        n = eintrag.get("samples")
        sha = eintrag.get("sha256")
        if (not isinstance(band, list) or len(band) != 2 or any(type(x) is not int for x in band)
                or not 0 < band[0] < band[1] or type(n) is not int or n <= 0
                or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)):
            return False
        key = (band[0], band[1], n)
        if key in zuordnung or sha in zuordnung.values():
            return False
        zuordnung[key] = sha
    return zuordnung.get((*bereich, samples)) == digest


def o1_abschliessen(daten: dict[str, Any], block: int | None,
                    vorher: dict[str, Any] | None, nachher: dict[str, Any] | None,
                    melden: Callable[[str], None]) -> None:
    """Erst nach beiden REW-Abzügen anzeigen, auch bei manueller Startprüfung."""
    punkte = session_start.sweep_points(block)

    def passt(kette: dict[str, Any] | None) -> bool:
        return (kette is not None and "sweep" not in (kette.get("nicht_abrufbar") or [])
                and all(p.auswerten(kette.get(p.pfad)).status == "ok" for p in punkte.values()))

    u = daten["o1"]
    if daten["sweepbereich_hz"] is not None and not (
        block in (1, 2, 3, 4) and daten["sweepbereich_hz"] == list(session_start.sweep_limits(block))
        and passt(vorher) and passt(nachher)
    ):
        daten["sweepbereich_hz"] = None
        u.update(urteil="nicht_beurteilbar", bemerkung="REW-Bereich oder Länge vor/nach dem Sweep nicht belegt",
                 ereignisse=[e for e in u["ereignisse"] if e["art"] == "Clipping"])
    arten = ", ".join(e["art"] for e in u["ereignisse"])
    melden(f"O1 (Beobachtung) {u['urteil']} {arten} {u['bemerkung']}")


REFERENZEN = ("P01_L_1", "P01_L_2", "P01_L_3")


@dataclass
class Referenz:
    name: str
    rolle: str = "Referenz"
    uuid: str | None = None


class AudioBeobachtung:
    """Eine neue Aufnahmegruppe pro Start. Nur übernommene Versuche gehen an Astra."""

    def __init__(self, manifest: Path, sweep: Path, geraet: int, *,
                 sweepbereich: tuple[int, int] | None = None,
                 quelle: Callable[[], Quelle] | None = None):
        self.root = _audio_ordner(manifest)
        self.gruppe = uuid4().hex
        self.ordner = self.root / self.gruppe
        self.sweep = sweep
        self.sollbereich = sweepbereich
        self.sweepbereich: tuple[int, int] | None = None
        self.quelle = quelle or (lambda: SounddeviceQuelle(geraet))
        self.live: O1Live | None = None

    def vorbereiten(self, fragen: Callable[[str], str], melden: Callable[[str], None],
                    start: Callable[[], None], messen: Callable[[Referenz], None]) -> None:
        """Die Sitzung prüft REW und fordert jeden Sweep an. Erst die vollständige Gruppe gilt."""
        self.live = None
        self.sweepbereich = None
        self.ordner.mkdir(parents=True, exist_ok=False)
        referenzen = [Referenz(name) for name in REFERENZEN]
        meta: dict[str, Any] = {"modus": "beobachten"}

        def speichern(gueltig: bool) -> None:
            meta["gueltig"] = gueltig
            meta["referenzen"] = [dict(asdict(r), gueltig=gueltig) for r in referenzen]
            atomic_write_text(self.ordner / "referenzen.json", json.dumps(meta, indent=2))

        speichern(False)
        try:
            start()
            live = self._referenzen(fragen, melden, messen, referenzen, meta)
            speichern(True)
            self.live = live
        finally:
            if self.live is None:
                self.sweepbereich = None
                speichern(False)

    def _referenzen(self, fragen: Callable[[str], str], melden: Callable[[str], None],
                    messen: Callable[[Referenz], None], referenzen: list[Referenz],
                    meta: dict[str, Any]) -> O1Live:
        import soundfile as sf

        raw = self.sweep.read_bytes()
        signal, rate = sf.read(io.BytesIO(raw))
        if (rate != FS or signal.ndim != 1 or not signal.size or not np.isfinite(signal).all()
                or not np.any(signal)):
            raise ValueError("Prüfsweep muss ein endliches Monosignal bei 48 kHz sein")
        # Dieselben Bytes dekodieren und prüfen, auch bei erneuter Vorbereitung.
        digest = hashlib.sha256(raw).hexdigest()
        liste = sweep_liste()
        belegt = sweep_belegt(liste, self.sollbereich, len(signal), digest)
        if belegt:
            self.sweepbereich = self.sollbereich
        else:
            melden(f"O1 ohne Stimme: Prüfsweep für diesen Block nicht belegt ({liste}). "
                   "Mitschnitte und WAV-Prüfung durch Astra bleiben aktiv.")
        quelle = self.quelle()
        meta.update(pruefsweep=self.sweep.name, sha256=digest, samples=len(signal),
                    sollbereich_hz=self.sollbereich, sweep_datei_belegt=belegt,
                    sweepbereich_hz=self.sweepbereich, geraet=quelle.name)
        melden(f"Audio nur beobachten. Eingang {quelle.name}. P01 links, identischer Sweep wie {self.sweep}.")
        if fragen("Pegelplan, SPL- und Clipping-Abbruch geprüft? Nur ja startet 10 s Ruheaufnahme > ").strip().lower() != "ja":
            raise ValueError("Pegelplan und Schutz nicht bestätigt")
        refs = []
        ruhe = np.empty(0)
        for ref in (None, *referenzen):
            name = ref.name if ref is not None else "Ruhe"
            with Mitschnitt(quelle, self.ordner, name) as m:
                if ref is None:
                    time.sleep(11.0)  # Reserve fuer Geraetestart; geprueft werden >= 10 s
                else:
                    time.sleep(REF_VOR)
                    messen(ref)
                    if not ref.uuid:
                        raise ValueError(f"{name}: REW-Zuordnung fehlt")
                    time.sleep(REF_NACH)
            e = m.ergebnis
            if (e is None or e.ueberlauf_gesamt or not e.empfaenger_vollstaendig
                    or e.empfaenger_fehler or e.quelle_fehler or sha256_of(self.ordner / e.datei) != e.sha256):
                raise ValueError(f"{name}: Aufnahme unvollständig")
            x, rate = lies_wav24(self.ordner / e.datei)
            if rate != FS or not np.any(x):
                raise ValueError(f"{name}: ungültige Aufnahme")
            if name == "Ruhe":
                if len(x) < 10 * FS:
                    raise ValueError("Weniger als 10 s Ruhe")
                ruhe = x
            else:
                start, guete = finde_start(x, signal)
                if (guete < KORR_MIN or start < REF_VOR * FS
                        or len(x) - start - len(signal) < REF_NACH * FS):
                    raise ValueError(f"{name}: Sweep nicht sicher oder Vor-/Nachlauf zu kurz")
                refs.append(x)
        self.geraet = quelle.name
        return O1Live(signal, ruhe, refs, sweepbereich=self.sweepbereich)

    def aufnehmen(self, aktion: Callable[[], Any], melden: Callable[[str], None]) -> tuple[Any, dict[str, Any]]:
        if self.live is None:
            raise ValueError("Referenzen fehlen")
        emp = self.live.empfaenger()
        quelle = self.quelle()
        if quelle.name != self.geraet:
            raise ValueError("Audioeingang seit den Referenzen geändert")
        with Mitschnitt(quelle, self.ordner, uuid4().hex, bei_stueck=emp.bei_stueck) as m:
            time.sleep(REF_VOR)
            melden("Mitschnitt läuft. Jetzt einen Sweep manuell starten, erst nach Sweep-Ende bestätigen.")
            action = aktion()
            time.sleep(REF_NACH)
        e = m.ergebnis
        if e is None:
            raise ValueError("Mitschnitt fehlt")
        u = self.live.urteil(emp, e)
        return action, {"modus": "beobachten", "gruppe": self.gruppe, "datei": e.datei,
                        "sweepbereich_hz": list(self.sweepbereich) if self.sweepbereich else None,
                        "sha256": e.sha256, "dauer_s": e.dauer_s, "o1": asdict(u)}

    def position(self, pos: str, daten: list[dict[str, Any]], fragen: Callable[[str], str],
                 melden: Callable[[str], None]) -> None:
        """WAVs ohne O1-Befund bereitstellen. Bei Pause bleiben offene Aufträge im Manifest."""
        if not daten:
            return
        for d in daten:
            pruefe_eintrag(d)
        auftrag = daten[0].get("auftrag") or uuid4().hex
        ziel = self.root / "Astra" / auftrag
        ziel.mkdir(parents=True, exist_ok=True)
        erwartet = {}
        for d in daten:
            name = d["datei"]
            wav = ziel / name
            original = self.root / d["gruppe"] / name
            if sha256_of(original) != d["sha256"]:
                raise ValueError(f"Originalaufnahme geändert: {name}")
            if not wav.exists():
                with wav.open("xb") as f:
                    f.write(original.read_bytes())
            if sha256_of(wav) != d["sha256"] or name in erwartet:
                raise ValueError(f"Geänderte oder doppelte Aufnahme {name}")
            erwartet[name] = d["dauer_s"]
        if {p.name for p in ziel.glob("*.wav")} != set(erwartet):
            raise ValueError("Fremde WAV im Astra-Auftrag")
        for d in daten:
            d["auftrag"] = auftrag
        csv_pfad = ziel / "A0_URTEILE_ASTRA.csv"
        melden(f"{pos} – Mikrofon stehen lassen. Astra prüft {len(daten)} WAVs in {ziel.resolve()}")
        melden(f"Antwort im A0-a-Format als {csv_pfad.name}")
        beginn = time.monotonic()
        try:
            while True:
                antwort = fragen("Enter liest CSV, s = ausstehend speichern und pausieren, q = Pause > ").strip().lower()
                if antwort == "s":
                    for d in daten:
                        d["astra"] = {"urteil": "ausstehend"}
                    melden("Keine Astra-Antwort. Mikrofon stehen lassen.")
                    return
                if antwort:
                    melden("Bitte Enter, s oder q verwenden.")
                    continue
                try:
                    raw = csv_pfad.read_bytes()
                    urteile = lese_urteile(raw, erwartet)
                except (OSError, ValueError, csv.Error) as exc:
                    melden(f"Astra-CSV noch nicht gültig: {exc}")
                    continue
                break
            for d in daten:
                if sha256_of(ziel / d["datei"]) != d["sha256"]:
                    raise ValueError("WAV während der Prüfung geändert")
            digest = hashlib.sha256(raw).hexdigest()
            for d in daten:
                u = urteile[d["datei"]]
                d["astra"] = u
                d["csv_sha256"] = digest
                d["widerspruch"] = _widerspruch(d, u)
                hinweis = " (Widerspruch zu O1)" if d["widerspruch"] else ""
                melden(f"{d['messung']} – Astra (Beobachtung) {u['urteil']} {u['art']}{hinweis}")
        finally:
            dauer = time.monotonic() - beginn
            for d in daten:
                d["wartezeit_s"] = d.get("wartezeit_s", 0.0) + dauer
            melden(f"Wartezeit für {pos}: {dauer:.1f} s")
