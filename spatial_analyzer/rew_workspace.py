"""REW-Arbeitsumgebung (Stufe W3): einrichten und ausfuehren mit Pflichtkontrollen.

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.H, AGENTS.md Abschnitt 3 Regel 2
(Nutzerentscheidung 13.12.2026: Spatial darf REW vollstaendig bedienen).

Pflichten, hart im Code:
- Jede schreibende Funktion nur, wenn das Werkzeugprofil sie fuer die laufende
  REW-Version als 'belegt' fuehrt (tool_profile.require).
- Einstellungen: vor der ersten Aenderung sichern, nach jedem Setzen zuruecklesen,
  am Ende in umgekehrter Reihenfolge wiederherstellen und erneut zuruecklesen.
- REW-Meldungen: neue REW-Fehler nach einem Schritt machen ihn ungueltig
  (RewStepError); neue Warnungen werden protokolliert.
- Keine Veraenderung der Originalmessungen (Nutzer 13.12.2026): nur selbst angelegte
  Messungen werden geaendert oder geloescht (per UUID). Anwendermessungen sind nur
  Eingang fuer Verarbeitungen, die laut Profil ihre Eingaenge unveraendert lassen;
  Aenderungen an Anwenderdaten nur ueber eine eigene Kopie (`kopie`). Am Ende wird
  geprueft, dass alle Anwendermessungen unveraendert vorhanden sind.
- Keine Vermischung der Arbeitsbereiche: jede eigene Messung traegt im Namen die
  Kennung "[SPATIAL <lauf>] ". Messungen mit dieser Kennung aus frueheren Laeufen
  werden als Reste gemeldet und nicht angefasst.
- Keine Messbefehle (Sweep, Generator): messen erst mit eigener Freigabe und
  Pegelgrenze.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from spatial_analyzer.rew_client import RewApiError, local_http_session, require_local_base_url
from spatial_analyzer.tool_profile import REW_PROFIL, ToolProfile, ToolProfileError, load_profile

Transport = Callable[[str, str, Any], Any]


class RewStepError(RuntimeError):
    """Ein Schritt ist ungueltig (REW-Fehler, Ruecklesen weicht ab, Ergebnis nicht eindeutig)."""


def http_transport(base_url: str, timeout_s: float = 60.0) -> Transport:
    base = require_local_base_url(base_url)
    session = local_http_session()

    def call(method: str, path: str, body: Any = None) -> Any:
        r = session.request(method, f"{base}{path}", json=body, timeout=timeout_s, allow_redirects=False)
        if r.status_code not in (200, 201, 202):
            raise RewApiError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    return call


#: Globale REW-Voreinstellungen, die am Ende auf unerklaerte Aenderungen geprueft werden.
#: Belegt 13.12.2026: Laden einer .mdat uebernimmt z. B. die Raumkurven-Einstellung der Datei global.
VOREINSTELLUNGEN = ("/eq/default-equaliser", "/eq/default-target-settings", "/eq/default-target-level",
                    "/eq/default-room-curve-settings", "/eq/match-target-settings", "/audio/input-cal")


def _key(x: Any) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def _gleich(a: Any, b: Any) -> bool:
    """Ruecklesevergleich: Zahlen relativ 1e-6, sonst exakt."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))
    return a == b


class RewWorkspace:
    """Kontextmanager. Beispiel:

        with RewWorkspace(http_transport("http://localhost:4735")) as ws:
            k = ws.import_ir("Sonde", h, 48000)
            ws.setze(f"/measurements/{k}/target-level", -8.5, "messung_zielwerte")
        ws.protokoll  # alle Schritte, Meldungen, Wiederherstellung
    """

    KENNUNG = "[SPATIAL "

    def __init__(self, transport: Transport, profil: ToolProfile | None = None,
                 warte_s: float = 0.1, max_warten_s: float = 60.0, lauf: str | None = None) -> None:
        self._t = transport
        self.lauf = lauf or time.strftime("%Y%m%d-%H%M%S")
        self.praefix = f"{self.KENNUNG}{self.lauf}] "
        self.anwender: dict[str, str] = {}  # uuid -> Titel (nur gelesen)
        self.reste: dict[str, str] = {}  # uuid -> Titel (Spatial-Reste frueherer Laeufe, unberuehrt)
        self.profil = profil or load_profile(REW_PROFIL)
        self._warte_s, self._max_warten_s = warte_s, max_warten_s
        self._setz_warten_s = min(5.0, max_warten_s)
        self._methode: dict[str, str] = {}
        self.version = ""
        self.eigene: dict[str, str] = {}  # uuid -> Titel
        self.kampagne: dict[str, str] = {}  # uuid -> Titel (vom Menschen ausgeloest, benannt, nie geloescht)
        self._gesichert: dict[str, Any] = {}
        self._meldungen: dict[str, set[str]] = {}
        self.protokoll: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- Rahmen
    def __enter__(self) -> RewWorkspace:
        msg = self._t("GET", "/version", None)
        self.version = (msg.get("message", "") if isinstance(msg, dict) else str(msg)).strip()
        self._meldungen = {p: {_key(e) for e in (self._t("GET", p, None) or [])}
                           for p in ("/application/warnings", "/application/errors")}
        self._voreinst = {p: self._lies(p) for p in VOREINSTELLUNGEN}
        for m in self._liste().values():
            uuid, titel = str(m.get("uuid")), str(m.get("title", ""))
            (self.reste if titel.startswith(self.KENNUNG) else self.anwender)[uuid] = titel
        self._log("start", version=self.version, lauf=self.lauf, anwender=dict(self.anwender),
                  reste_frueherer_laeufe=dict(self.reste))
        return self

    def __exit__(self, *exc: Any) -> None:
        fehler: list[str] = []
        for uuid in list(self.eigene):
            try:
                self.loesche(uuid)
            except Exception as x:  # noqa: BLE001 - Aufraeumen soll weiterlaufen
                fehler.append(f"loeschen {uuid}: {x}")
        for pfad, wert in reversed(list(self._gesichert.items())):
            try:
                self._t(self._methode.get(pfad, "POST"), pfad, wert)
                ok = False
                t0 = time.monotonic()
                while not ok:
                    ok = _key(self._t("GET", pfad, None)) == _key(wert)
                    if ok or time.monotonic() - t0 >= self._setz_warten_s:
                        break
                    time.sleep(min(self._warte_s, 0.2) or 0.01)
            except Exception as x:  # noqa: BLE001
                ok = False
                fehler.append(f"wiederherstellen {pfad}: {x}")
            self._log("wiederhergestellt", pfad=pfad, ok=ok)
            if not ok:
                fehler.append(f"wiederherstellen {pfad}: Ruecklesen weicht ab")
        fremd_geaendert = {p: (alt, self._lies(p)) for p, alt in self._voreinst.items()
                           if p not in self._gesichert and _key(self._lies(p)) != _key(alt)}
        if fremd_geaendert:
            # nicht automatisch zuruecksetzen: die Aenderung kann vom Nutzer stammen
            fehler.append(f"globale Voreinstellungen unerklaert veraendert (nicht zurueckgesetzt): {fremd_geaendert}")
        jetzt = {str(m.get("uuid")): str(m.get("title", "")) for m in self._liste().values()}
        veraendert = {u: (t, jetzt.get(u)) for u, t in self.anwender.items() if jetzt.get(u) != t}
        if veraendert:
            fehler.append(f"Anwendermessungen veraendert oder fehlend: {veraendert}")
        self._log("ende", fehler=fehler, anwender_unveraendert=not veraendert,
                  voreinstellungen_unveraendert=not fremd_geaendert)
        if fehler and exc[0] is None:
            raise RewStepError("; ".join(fehler))

    # ---------------------------------------------------------------- Hilfen
    def _lies(self, pfad: str) -> Any:
        try:
            return self._t("GET", pfad, None)
        except Exception as x:  # noqa: BLE001 - nicht lesbar ist ein eigener, stabiler Zustand
            return f"nicht lesbar: {type(x).__name__}"

    def _log(self, schritt: str, **daten: Any) -> None:
        self.protokoll.append({"schritt": schritt, "zeit": time.time(), **daten})

    def _liste(self) -> dict[str, Any]:
        return self._t("GET", "/measurements", None) or {}

    def _erlaube(self, funktion: str) -> None:
        self.profil.require(funktion, self.version)

    def _pruefe_meldungen(self, schritt: str) -> None:
        neue_fehler = []
        for pfad, bekannt in self._meldungen.items():
            for e in self._t("GET", pfad, None) or []:
                k = _key(e)
                if k not in bekannt:
                    bekannt.add(k)
                    art = "fehler" if pfad.endswith("errors") else "warnung"
                    self._log("rew_meldung", art=art, bei=schritt, inhalt=e)
                    if art == "fehler":
                        neue_fehler.append(e)
        if neue_fehler:
            raise RewStepError(f"{schritt}: REW meldet Fehler {neue_fehler}")

    def _uuid(self, index: str) -> str:
        return str(self._liste()[index]["uuid"])

    def _neue_messung(self, vorher: set[str], schritt: str) -> str:
        t0 = time.monotonic()
        while time.monotonic() - t0 < self._max_warten_s:
            neu = set(self._liste()) - vorher
            if len(neu) == 1:
                index = neu.pop()
                uuid = self._uuid(index)
                titel = str(self._liste()[index].get("title", ""))
                self.eigene[uuid] = titel
                if not titel.startswith(self.praefix):
                    titel = self._umbenennen(uuid, self.praefix + titel)
                self._log("neue_messung", bei=schritt, index=index, uuid=uuid, titel=titel)
                return uuid
            if len(neu) > 1:
                raise RewStepError(f"{schritt}: {len(neu)} neue Messungen statt genau einer")
            time.sleep(self._warte_s)
        raise RewStepError(f"{schritt}: keine neue Messung")

    def _umbenennen(self, uuid: str, titel: str) -> str:
        self._erlaube("messung_umbenennen")
        self._t("PUT", f"/measurements/{uuid}", {"title": titel})
        zurueck = str((self._t("GET", f"/measurements/{uuid}", None) or {}).get("title", ""))
        if zurueck != titel:
            raise RewStepError(f"umbenennen {uuid}: Ruecklesen '{zurueck}' statt '{titel}'")
        self.eigene[uuid] = titel
        return titel

    def _index_von(self, uuid: str) -> str:
        for idx, m in self._liste().items():
            if str(m.get("uuid")) == uuid:
                return idx
        raise RewStepError(f"Messung {uuid} nicht gefunden")

    def benenne_kampagnenmessung(self, uuid: str, kurzname: str) -> str:
        """Eine waehrend dieser Sitzung vom Menschen ausgeloeste Messung eindeutig benennen
        (Praefix des Laufs). Nie fuer Messungen, die vor Sitzungsbeginn existierten; nie geloescht."""
        if uuid in self.anwender or uuid in self.reste or uuid in self.eigene:
            raise RewStepError(f"Messung {uuid} bestand vor der Kampagne oder ist Spatial-Rechengut - nicht umbenennen")
        titel = self._umbenennen(uuid, f"{self.praefix}{kurzname}")
        self.eigene.pop(uuid, None)  # _umbenennen traegt ein; Kampagnenmessungen werden nie geloescht
        self.kampagne[uuid] = titel
        self._log("kampagnenmessung_benannt", uuid=uuid, titel=titel)
        return titel

    def verwerfe_kampagnenmessung(self, uuid: str, grund: str) -> None:
        """Einen als 'wiederholen' beurteilten Kampagnen-Fehlversuch aus REW entfernen (Nutzervorgabe
        13.12.2026: in REW stehen am Ende nur die guten Messungen). Nur Messungen dieser Sitzung;
        Kennwerte bleiben im Protokoll."""
        if uuid not in self.kampagne:
            raise RewStepError(f"Messung {uuid} ist keine Kampagnenmessung dieser Sitzung - nicht entfernen")
        self._erlaube("messung_loeschen")
        self._t("DELETE", f"/measurements/{uuid}", None)
        if any(str(m.get("uuid")) == uuid for m in self._liste().values()):
            raise RewStepError(f"verwerfen {uuid}: Messung noch vorhanden")
        self._log("fehlversuch_verworfen", uuid=uuid, titel=self.kampagne.pop(uuid), grund=grund)

    def _nur_eigene(self, uuid: str) -> None:
        if uuid not in self.eigene:
            raise RewStepError(f"Messung {uuid} ist nicht von dieser Arbeitsumgebung angelegt")

    # ---------------------------------------------------------------- Operationen
    def setze(self, pfad: str, wert: Any, funktion: str, methode: str = "POST") -> Any:
        """Einstellung setzen (vorher sichern), zuruecklesen; Abweichung -> RewStepError.
        REW uebernimmt manche Einstellungen verzoegert (HTTP 202, z. B. Geraete, Abtastrate):
        Ruecklesen wird bis zu 5 s (hoechstens max_warten_s) wiederholt, bis der Wert passt."""
        self._erlaube(funktion)
        if pfad.startswith("/measurements/"):
            idx = pfad.split("/")[2]
            uuid = str(self._liste().get(idx, {}).get("uuid", idx))
            self._nur_eigene(uuid)
        elif pfad not in self._gesichert:
            self._gesichert[pfad] = self._t("GET", pfad, None)
            self._methode[pfad] = methode
        self._t(methode, pfad, wert)
        t0 = time.monotonic()
        while True:
            zurueck = self._t("GET", pfad, None)
            if isinstance(wert, dict) and isinstance(zurueck, dict):
                abw = {k: (v, zurueck.get(k)) for k, v in wert.items() if not _gleich(v, zurueck.get(k))}
            else:
                abw = {} if _gleich(wert, zurueck) else {"wert": (wert, zurueck)}
            if not abw or time.monotonic() - t0 >= self._setz_warten_s:
                break
            time.sleep(min(self._warte_s, 0.2) or 0.01)
        self._pruefe_meldungen(f"setze {pfad}")
        self._log("setze", pfad=pfad, wert=wert, zurueck=zurueck)
        if abw:
            raise RewStepError(f"setze {pfad}: Ruecklesen weicht ab {abw}")
        return zurueck

    def import_ir(self, name: str, h: np.ndarray, fs: int) -> str:
        """IR importieren (float32 big-endian, ohne Kalibrierung), Fenster rechteckig ueber die
        ganze IR mit refTime an der Spitze setzen und zuruecklesen. Gibt die UUID zurueck."""
        self._erlaube("ir_import")
        h = np.asarray(h, dtype=np.float64)
        vorher = set(self._liste())
        self._t("POST", "/import/impulse-response-data", {
            "identifier": self.praefix + name, "startTime": 0.0, "sampleRate": int(fs), "splOffset": 0, "applyCal": False,
            "data": base64.b64encode(h.astype(">f4").tobytes()).decode()})
        uuid = self._neue_messung(vorher, f"import {name}")
        self._pruefe_meldungen(f"import {name}")
        pk = int(np.argmax(np.abs(h)))
        self.setze(f"/measurements/{self._index_von(uuid)}/ir-windows", {
            "leftWindowType": "Rectangular", "rightWindowType": "Rectangular",
            "leftWindowWidthms": pk / fs * 1000, "rightWindowWidthms": (h.size - pk) / fs * 1000,
            "refTimems": pk / fs * 1000, "addFDW": False, "addMTW": False}, "ir_fenster_setzen")
        return uuid

    def messungsbefehl(self, uuid: str, befehl: str, parameter: dict | None = None,
                       erzeugt_messung: bool = False) -> str | None:
        """Befehl an einer eigenen Messung (Profil-Kennung 'mcmd:<befehl>')."""
        self._nur_eigene(uuid)
        self._erlaube_kennung(f"mcmd:{befehl}")
        vorher = set(self._liste())
        body: dict[str, Any] = {"command": befehl}
        if parameter:
            body["parameters"] = parameter
        self._t("POST", f"/measurements/{self._index_von(uuid)}/command", body)
        neu = self._neue_messung(vorher, befehl) if erzeugt_messung else None
        self._pruefe_meldungen(befehl)
        self._log("messungsbefehl", uuid=uuid, befehl=befehl, parameter=parameter, neu=neu)
        return neu

    def eq_befehl(self, uuid: str, befehl: str, erzeugt_messung: bool = False) -> str | None:
        """EQ-Befehl an einer eigenen Messung (Profil-Kennung 'eq:<befehl>')."""
        self._nur_eigene(uuid)
        self._erlaube_kennung(f"eq:{befehl}")
        vorher = set(self._liste())
        self._t("POST", f"/measurements/{self._index_von(uuid)}/eq/command", {"command": befehl})
        neu = self._neue_messung(vorher, befehl) if erzeugt_messung else None
        self._pruefe_meldungen(befehl)
        self._log("eq_befehl", uuid=uuid, befehl=befehl, neu=neu)
        return neu

    def prozess(self, uuids: list[str], name: str) -> str:
        """Verarbeitung zu einer neuen Messung (Kennung 'process:<name>').

        Fremde Messungen (z. B. vom Nutzer geladene) duerfen Eingang sein, wenn jeder
        passende Profileintrag 'eingang_unveraendert': true fuehrt (belegt: die
        Verarbeitung erzeugt eine neue Messung und laesst die Eingaenge unveraendert).
        """
        self._erlaube_kennung(f"process:{name}")
        eintraege = [e for e in self.profil.funktionen.values() if f"process:{name}" in e.get("kennungen", [])]
        lesend = all(e.get("eingang_unveraendert") is True for e in eintraege)
        for u in uuids:
            if u not in self.eigene and not lesend:
                self._nur_eigene(u)
            if u not in self.eigene:
                self._log("fremde_eingabe", uuid=u, prozess=name)
        vorher = set(self._liste())
        self._t("POST", "/measurements/process-measurements", {"processName": name, "measurementUUIDs": uuids})
        neu = self._neue_messung(vorher, name)
        self._pruefe_meldungen(name)
        return neu

    def kopie(self, uuid: str) -> str:
        """Eigene Kopie einer Anwendermessung (Original bleibt unveraendert). Nur bei belegtem
        Profileintrag 'messung_kopieren'; die Kopie traegt die Spatial-Kennung."""
        self._erlaube("messung_kopieren")
        vorher = set(self._liste())
        self._t("POST", f"/measurements/{self._index_von(uuid)}/command", {"command": "Response copy"})
        neu = self._neue_messung(vorher, "kopie")
        self._pruefe_meldungen("kopie")
        self._log("kopie", original=uuid, kopie=neu)
        return neu

    def loesche(self, uuid: str) -> None:
        self._nur_eigene(uuid)
        self._erlaube("messung_loeschen")
        self._t("DELETE", f"/measurements/{uuid}", None)
        self.eigene.pop(uuid, None)
        if any(str(m.get("uuid")) == uuid for m in self._liste().values()):
            raise RewStepError(f"loeschen {uuid}: Messung noch vorhanden")
        self._log("geloescht", uuid=uuid)

    def _erlaube_kennung(self, kennung: str) -> None:
        treffer = [n for n, e in self.profil.funktionen.items() if kennung in e.get("kennungen", [])]
        if not treffer:
            raise ToolProfileError(f"REW: '{kennung}' hat keinen Profileintrag (unbelegt)")
        for n in treffer:
            self._erlaube(n)
