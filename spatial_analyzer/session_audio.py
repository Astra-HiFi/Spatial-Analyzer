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
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from .atomic_io import atomic_write_text, sha256_of
from .mitschnitt import Mitschnitt, Quelle, SounddeviceQuelle, lies_wav24
from .o1_live import O1Live
from .o1_pruefung import FS, KORR_MIN, REF_NACH, REF_VOR, finde_start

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


class AudioBeobachtung:
    """Eine neue Aufnahmegruppe pro Start. Nur übernommene Versuche gehen an Astra."""

    def __init__(self, manifest: Path, sweep: Path, geraet: int, *,
                 quelle: Callable[[], Quelle] | None = None):
        self.root = manifest.parent / (manifest.stem + "_audio")
        self.gruppe = uuid4().hex
        self.ordner = self.root / self.gruppe
        self.sweep = sweep
        self.quelle = quelle or (lambda: SounddeviceQuelle(geraet))
        self.live: O1Live | None = None

    def vorbereiten(self, fragen: Callable[[str], str], melden: Callable[[str], None]) -> None:
        import soundfile as sf

        raw = self.sweep.read_bytes()
        signal, rate = sf.read(io.BytesIO(raw))
        if (rate != FS or signal.ndim != 1 or not signal.size or not np.isfinite(signal).all()
                or not np.any(signal)):
            raise ValueError("Prüfsweep muss ein endliches Monosignal bei 48 kHz sein")
        self.ordner.mkdir(parents=True, exist_ok=False)
        quelle = self.quelle()
        melden(f"Audio nur beobachten. Eingang {quelle.name}. P01 links, identischer Sweep wie {self.sweep}.")
        if fragen("Pegelplan, SPL- und Clipping-Abbruch geprüft? Nur ja startet 10 s Ruheaufnahme > ").strip().lower() != "ja":
            raise ValueError("Pegelplan und Schutz nicht bestätigt")
        refs = []
        ruhe = np.empty(0)
        for name in ("Ruhe", "P01_L_1", "P01_L_2", "P01_L_3"):
            with Mitschnitt(quelle, self.ordner, name) as m:
                if name == "Ruhe":
                    time.sleep(11.0)  # Reserve fuer Geraetestart; geprueft werden >= 10 s
                else:
                    time.sleep(REF_VOR)
                    fragen(f"{name} jetzt einmal manuell in REW messen, nach Sweep-Ende Enter, q pausiert > ")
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
        self.live = O1Live(signal, ruhe, refs)
        atomic_write_text(self.ordner / "referenzen.json", json.dumps({
            "pruefsweep": self.sweep.name, "sha256": hashlib.sha256(raw).hexdigest(),
            "geraet": quelle.name, "modus": "beobachten",
        }, indent=2))
        self.geraet = quelle.name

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
        melden(f"O1 (Beobachtung) {u.urteil} {', '.join(ev.art for ev in u.ereignisse)} {u.bemerkung}")
        return action, {"modus": "beobachten", "gruppe": self.gruppe, "datei": e.datei,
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
            d["auftrag"] = auftrag
        if {p.name for p in ziel.glob("*.wav")} != set(erwartet):
            raise ValueError("Fremde WAV im Astra-Auftrag")
        csv_pfad = ziel / "A0_URTEILE_ASTRA.csv"
        melden(f"{pos} – Mikrofon stehen lassen. Astra prüft {len(daten)} WAVs in {ziel.resolve()}")
        melden(f"Antwort im A0-a-Format als {csv_pfad.name}")
        beginn = time.monotonic()
        try:
            while True:
                antwort = fragen("Enter liest CSV, s = ohne Urteil weiter, q = Pause > ").strip().lower()
                if antwort == "s":
                    for d in daten:
                        d["astra"] = {"urteil": "ausstehend"}
                    melden("Keine Astra-Antwort. Nachträglich prüfen.")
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
                d["widerspruch"] = {u["urteil"], d["o1"]["urteil"]} == {"sauber", "stoerung"}
                hinweis = " (Widerspruch zu O1)" if d["widerspruch"] else ""
                melden(f"{d['messung']} – Astra (Beobachtung) {u['urteil']} {u['art']}{hinweis}")
        finally:
            dauer = time.monotonic() - beginn
            for d in daten:
                d["wartezeit_s"] = d.get("wartezeit_s", 0.0) + dauer
            melden(f"Wartezeit für {pos}: {dauer:.1f} s")
