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
import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from spatial_analyzer.rew_client import (
    _Level, _Release, _WorkspaceHttp, _check_uuid, _permission, decode_impulse_response,
)
from spatial_analyzer.tool_profile import REW_PROFIL, ToolProfile, ToolProfileError, load_profile, profil_fuer_version

Transport = Callable[[str, str, Any], Any]



#: REW-Einheit 'percent' der unnormierten IR (GET ...?normalised=false), Faktor exakt in float32.
_IR_PROZENT = np.float32(100)

class RewStepError(RuntimeError):
    """Ein Schritt ist ungueltig (REW-Fehler, Ruecklesen weicht ab, Ergebnis nicht eindeutig)."""


#: REW fuehrt sampleRate als Java-int (Darstellbarkeitsgrenze fuer import_ir, kein Fachgrenzwert).
_JAVA_INT_MAX = 2**31 - 1


def http_transport(base_url: str, timeout_s: float = 60.0) -> Transport:
    return _WorkspaceHttp(base_url, timeout_s)


#: Globale REW-Voreinstellungen, die am Ende auf unerklaerte Aenderungen geprueft werden.
#: Belegt 13.12.2026: Laden einer .mdat uebernimmt z. B. die Raumkurven-Einstellung der Datei global.
VOREINSTELLUNGEN = ("/eq/default-equaliser", "/eq/default-target-settings", "/eq/default-target-level",
                    "/eq/default-room-curve-settings", "/eq/match-target-settings", "/audio/input-cal")


# MT-DG: vor der ersten EQ-Aenderung zusammen sichern (gekoppelte Einstellungen).
EQ_PFADE = ("/eq/match-target-settings", "/eq/configurable-equaliser",
            "/eq/default-equaliser", "/eq/default-target-settings", "/eq/default-target-level")


def _key(x: Any) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def _gleich(a: Any, b: Any) -> bool:
    """Ruecklesevergleich: Zahlen relativ 1e-6, sonst exakt."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        try:
            return (math.isfinite(a) and math.isfinite(b)
                    and abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b)))
        except OverflowError:
            return False
    return a == b


class RewWorkspace:
    """Kontextmanager. Beispiel mit unabhaengig belegten UUID-Pfaden (in b154 gesperrt):

        with RewWorkspace(http_transport("http://localhost:4735")) as ws:
            k = ws.import_ir("Sonde", h, 48000)
            ws.setze(f"/measurements/{k}/target-level", -8.5, "messung_zielwerte")
        ws.protokoll  # alle Schritte, Meldungen, Wiederherstellung
    """

    IR_ABRUF = "path:GET /measurements/{uuid}/impulse-response?normalised=false"
    KENNUNG = "[SPATIAL "

    def __init__(self, transport: Transport, profil: ToolProfile | None = None,
                 warte_s: float = 0.1, max_warten_s: float = 60.0, lauf: str | None = None) -> None:
        self._t = transport
        self._active_release: _Release | None = None
        self._new_target: str | None = None
        self._vor_sweep: set[str] | None = None
        self.lauf = lauf or time.strftime("%Y%m%d-%H%M%S")
        self.praefix = f"{self.KENNUNG}{self.lauf}] "
        self.anwender: dict[str, str] = {}  # uuid -> Titel (nur gelesen)
        self.nutzer_neu: dict[str, str] = {}  # uuid -> Schritt; vom Menschen im Messfenster ausgeloest (nie geloescht)
        self.unklar: dict[str, str] = {}  # uuid -> Schritt; neu, aber Zuordnung unbelegt (nie geloescht)
        self.reste: dict[str, str] = {}  # uuid -> Titel (Spatial-Reste frueherer Laeufe, unberuehrt)
        self._profil_fest = profil is not None
        self.profil = profil or load_profile(REW_PROFIL)
        self._warte_s, self._max_warten_s = warte_s, max_warten_s
        self._setz_warten_s = min(5.0, max_warten_s)
        self._methode: dict[str, str] = {}
        self.version = ""
        self.eigene: dict[str, str] = {}  # uuid -> Titel
        self._quellen: dict[str, tuple[bytes, int]] = {}  # SHA-256 der Importbytes und Hz
        self.kampagne: dict[str, str] = {}  # uuid -> Titel (vom Menschen ausgeloest, benannt, nie geloescht)
        self._gesichert: dict[str, Any] = {}
        self._meldungen: dict[str, set[str]] = {}
        self.protokoll: list[dict[str, Any]] = []

    def _schreibe(self, stufe: _Level, methode: str, pfad: str, wert: Any,
                  *, ziel: str | None = None, neu: bool = False) -> Any:
        if ziel is not None:
            if ziel in self.anwender or ziel in self.reste:
                raise RewStepError("Anwendermessungen und Reste sind schreibgeschuetzt")
            if neu:
                if (methode != "PUT" or ziel != self._new_target
                        or ziel in self.eigene or ziel in self.kampagne):
                    raise RewStepError("Keine neue Messung")
            elif ziel not in self.kampagne or methode != "DELETE":
                self._nur_eigene(ziel)
        elif stufe is _Level.S2 and pfad not in self._gesichert:
            raise RewStepError("Keine gesicherte Einstellung")
        freigabe = _Release(stufe, ziel, issuer=self)
        kennung = _permission(methode, pfad, wert, freigabe)
        self._log("schreibfreigabe", stufe=stufe.name, kennung=kennung, uuid=ziel)
        if isinstance(self._t, _WorkspaceHttp):
            self._active_release = freigabe
            try:
                return self._t._call(methode, pfad, wert, freigabe)
            finally:
                self._active_release = None
        return self._t(methode, pfad, wert)

    # ---------------------------------------------------------------- Rahmen
    def __enter__(self) -> RewWorkspace:
        msg = self._t("GET", "/version", None)
        self.version = (msg.get("message", "") if isinstance(msg, dict) else str(msg)).strip()
        if not self._profil_fest and self.profil.version != self.version:
            self.profil = profil_fuer_version(self.version)  # unbekannte Version -> require scheitert
        self._meldungen = {p: {_key(e) for e in self._meldeliste(p)}
                           for p in ("/application/warnings", "/application/errors")}
        self._voreinst = {p: self._lies(p) for p in VOREINSTELLUNGEN}
        liste = self._liste()
        uuids = [str(m.get("uuid")) for m in liste.values()]
        if len(set(uuids)) != len(uuids):
            # Live b156 (19.12.2026): dieselbe .mdat zweimal geladen ergibt Messungen mit gleicher UUID.
            doppelt = sorted({u for u in uuids if uuids.count(u) > 1})
            raise RewStepError(f"REW enthaelt Messungen mit gleicher UUID {doppelt} (Datei doppelt geladen?). "
                               "Doppelte Messungen in REW selbst entfernen, dann neu starten.")
        for m in liste.values():
            uuid, titel = str(m.get("uuid")), str(m.get("title", ""))
            (self.reste if titel.startswith(self.KENNUNG) else self.anwender)[uuid] = titel
        self._log("start", version=self.version, lauf=self.lauf, anwender=dict(self.anwender),
                  reste_frueherer_laeufe=dict(self.reste))
        return self

    def pruefe_leeren_start(self) -> None:
        """Vor dem ersten Schritt des MT-DG-Referenzlaufs aufrufen. Nie REW leeren."""
        if self.anwender or self.reste or self._liste():
            raise RewStepError("Referenzlauf erfordert leere REW-Sitzung")

    def __exit__(self, *exc: Any) -> None:
        fehler: list[str] = []

        def meldungen(schritt: str) -> None:
            try:
                self._pruefe_meldungen(schritt)
            except Exception as x:
                fehler.append(f"{schritt}: {x}")

        meldungen("vor Aufraeumen")
        for uuid in list(self.eigene):
            try:
                self._loesche_eigene(uuid)
            except Exception as x:  # noqa: BLE001 - Aufraeumen soll weiterlaufen
                fehler.append(f"loeschen {uuid}: {x}")
        wiederhergestellt = True
        for pfad, wert in reversed(list(self._gesichert.items())):
            meldungen(f"vor wiederherstellen {pfad}")
            try:
                self._schreibe(_Level.S2, self._methode.get(pfad, "POST"), pfad, wert)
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
            meldungen(f"wiederherstellen {pfad}")
            self._log("wiederhergestellt", pfad=pfad, ok=ok)
            if not ok:
                wiederhergestellt = False
                fehler.append(f"wiederherstellen {pfad}: Ruecklesen weicht ab")
        # Gekoppelte EQ-Werte erst nach der letzten Wiederherstellung beurteilen.
        for pfad in EQ_PFADE:
            if pfad in self._gesichert and _key(self._lies(pfad)) != _key(self._gesichert[pfad]):
                wiederhergestellt = False
                fehler.append(f"EQ-Endvergleich weicht ab: {pfad}")
        fremd_geaendert = [p for p, alt in self._voreinst.items()
                           if p not in self._gesichert and _key(self._lies(p)) != _key(alt)]
        if fremd_geaendert:
            fehler.append(f"globale Voreinstellungen unerklaert veraendert (nicht zurueckgesetzt): {fremd_geaendert}")
        anwender_ok = False
        try:
            jetzt = {m["uuid"]: m.get("title", "") for m in self._liste().values()}
            veraendert = [u for u, t in self.anwender.items() if jetzt.get(u) != t]
            if veraendert:
                fehler.append(f"Anwendermessungen veraendert oder fehlend: {veraendert}")
            anwender_ok = not veraendert
            # Abnahme m (externer Befund 19.12.): Kampagnenmessungen am Ende auf Existenz und Titel pruefen.
            kampagne_falsch = [u for u, t in self.kampagne.items() if jetzt.get(u) != t]
            if kampagne_falsch:
                fehler.append(f"Kampagnenmessungen veraendert oder fehlend: {kampagne_falsch}")
            # Abnahme j: nicht zugeordnete neue Messungen bleiben in REW (nicht geloescht) und werden gemeldet.
            # Befund Astra 19.12.: auch Messungen, deren Anlage nie zugeordnet wurde (z. B. Timeout nach
            # erfolgreichem Import-POST, spaete Prozessantwort), gegen den Startbestand abgleichen.
            bekannt = (set(self.anwender) | set(self.reste) | set(self.kampagne) | set(self.eigene)
                       | set(self.nutzer_neu))
            for u in jetzt:
                if u not in bekannt and u not in self.unklar:
                    self.unklar[u] = "Abschluss: neu seit Start, keinem Schritt zugeordnet"
            verwaist = sorted(u for u in self.unklar if u in jetzt)
            if verwaist:
                fehler.append(f"Neue Messungen ohne eindeutige Zuordnung in REW belassen (nicht geloescht): {verwaist}")
        except Exception as x:
            fehler.append(f"Messungsliste am Ende: {x}")
        version = self._lies("/version")
        ende = (version.get("message") if isinstance(version, dict) else version)
        if not isinstance(ende, str) or not ende.strip() or ende.strip() != self.version:
            fehler.append(f"REW-Version am Ende abweichend oder unbekannt: {ende}")
        meldungen("Abschluss")
        self._log("ende", fehler=fehler, version=ende, anwender_unveraendert=anwender_ok,
                  voreinstellungen_unveraendert=wiederhergestellt and not fremd_geaendert)
        if fehler:
            if exc[1] is not None:
                exc[1].add_note("REW-Abschluss: " + "; ".join(fehler))
            else:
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
        daten = self._t("GET", "/measurements", None)
        if not isinstance(daten, dict):
            raise RewStepError("Messungsliste nicht lesbar")
        return daten

    def _erlaube(self, funktion: str) -> None:
        self.profil.require(funktion, self.version)

    def _meldeliste(self, pfad: str) -> list[dict[str, Any]]:
        daten = self._t("GET", pfad, None)
        if not isinstance(daten, list) or any(not isinstance(e, dict) for e in daten):
            raise RewStepError(f"{pfad}: ungueltige Meldungsliste")
        return daten

    def _pruefe_meldungen(self, schritt: str) -> None:
        neue_fehler = []
        for pfad, bekannt in self._meldungen.items():
            for e in self._meldeliste(pfad):
                k = _key(e)
                if k not in bekannt:
                    bekannt.add(k)
                    art = "fehler" if pfad.endswith("errors") else "warnung"
                    self._log("rew_meldung", art=art, bei=schritt, inhalt=e)
                    if art == "fehler":
                        neue_fehler.append(e)
        if neue_fehler:
            raise RewStepError(f"{schritt}: REW meldet Fehler {neue_fehler}")

    def _bestand(self) -> dict[str, str]:
        bestand = {i: m.get("uuid") for i, m in self._liste().items()}
        if (any(not isinstance(u, str) or not u.strip() for u in bestand.values())
                or len(set(bestand.values())) != len(bestand)):
            raise RewStepError("Messungs-UUID fehlt oder ist nicht eindeutig")
        return bestand

    def _neue_messung(self, vorher: dict[str, str], schritt: str, *,
                      erwarteter_titel: str | None = None, ergebnisindex: str | None = None,
                      quelle: tuple[bytes, int] | None = None) -> str:
        t0 = time.monotonic()
        while time.monotonic() - t0 < self._max_warten_s:
            bestand = self._bestand()
            if any(bestand.get(i) != u for i, u in vorher.items()):
                raise RewStepError(f"{schritt}: Messungsbestand hat sich geaendert")
            # Der Ergebnisindex ist nur eine zusaetzliche Konsistenzkontrolle
            # der Prozessantwort. Das Ziel stammt aus der UUID-Differenz.
            neu = set(bestand.values()) - set(vorher.values())
            if len(neu) == 1:
                uuid = neu.pop()
                index = next(i for i, u in bestand.items() if u == uuid)
                self._pruefe_uuid(uuid, bestand)
                messung = self._t("GET", f"/measurements/{uuid}", None)
                titel = messung.get("title") if isinstance(messung, dict) else None
                zugeordnet = (titel == erwarteter_titel if erwarteter_titel is not None
                               else index == ergebnisindex)
                if not isinstance(titel, str) or not zugeordnet or messung.get("uuid") != uuid:
                    raise RewStepError(f"{schritt}: Eigentum nicht nachgewiesen")
                if quelle is not None:
                    self._pruefe_ir(uuid, quelle)
                    self._quellen[uuid] = quelle
                if not titel.startswith(self.praefix):
                    titel = self._umbenennen(uuid, self.praefix + titel, set(vorher.values()))
                self.eigene[uuid] = titel
                self._log("neue_messung", bei=schritt, index=index, uuid=uuid, titel=titel)
                return uuid
            if neu:
                self._merke_unklar(neu, schritt)
                raise RewStepError(f"{schritt}: {len(neu)} neue Messungen statt genau einer")
            time.sleep(self._warte_s)
        raise RewStepError(f"{schritt}: keine neue Messung")

    def _merke_unklar(self, uuids: set[str], schritt: str) -> None:
        """Abnahme j (externer Befund 19.12.): Neue Messungen ohne eindeutige Zuordnung festhalten.
        Sie werden nie geloescht (Eigentum unbelegt), aber am Sitzungsende gemeldet."""
        for u in uuids:
            if u not in self.eigene and u not in self.kampagne:
                self.unklar[u] = schritt
                self._log("unklare_neue_messung", uuid=u, bei=schritt)

    def _merke_unklar_seit(self, vorher: dict[str, str], schritt: str) -> None:
        try:
            neu = set(self._bestand().values()) - set(vorher.values())
        except Exception:  # noqa: BLE001 - Bestand nicht lesbar: am Ende erneut gemeldet
            self._log("unklare_neue_messung", uuid=None, bei=schritt, grund="Bestand nicht lesbar")
            return
        self._merke_unklar(neu, schritt)

    def _umbenennen(self, uuid: str, titel: str, vorher: set[str]) -> str:
        self._erlaube("messung_umbenennen")
        self._pruefe_meldungen("vor umbenennen")
        bestand = self._bestand()
        self._pruefe_uuid(uuid, bestand)
        if uuid in vorher or set(bestand.values()) != vorher | {uuid}:
            raise RewStepError("Keine eindeutige neue Messung")
        self._new_target = uuid
        try:
            self._schreibe(_Level.S2, "PUT", f"/measurements/{uuid}", {"title": titel}, ziel=uuid, neu=True)
        finally:
            self._new_target = None
        zurueck = str((self._t("GET", f"/measurements/{uuid}", None) or {}).get("title", ""))
        if zurueck != titel:
            raise RewStepError(f"umbenennen {uuid}: Ruecklesen '{zurueck}' statt '{titel}'")
        self._pruefe_meldungen("umbenennen")
        return titel

    @staticmethod
    def _pruefe_uuid(uuid: str, bestand: dict[str, str]) -> None:
        try:
            _check_uuid(uuid)
        except ValueError as exc:
            raise RewStepError(f"UUID {uuid} als Pfad nicht eindeutig") from exc
        if uuid in bestand or uuid not in bestand.values():
            raise RewStepError(f"UUID {uuid} fehlt oder ist als Pfad nicht eindeutig")

    def _pruefe_ir(self, uuid: str, quelle: tuple[bytes, int]) -> None:
        self._erlaube_kennung(self.IR_ABRUF)
        ir = decode_impulse_response(self._t("GET", f"/measurements/{uuid}/impulse-response?normalised=false", None))
        self._pruefe_meldungen(f"IR-Identitaet {uuid}")
        digest = hashlib.sha256(ir["samples"].astype(">f4").tobytes()).digest()
        if (digest, ir["sample_rate_hz"]) != quelle or ir["start_time_s"] != 0:
            raise RewStepError(f"Messung {uuid}: IR oder Zeitbasis weicht vom Import ab")

    def _pruefe_ziel(self, uuid: str, bestand: dict[str, str]) -> None:
        self._pruefe_uuid(uuid, bestand)
        if uuid not in self._quellen:
            raise RewStepError(f"Messung {uuid}: kein belegter Quelldaten-Hash")
        self._pruefe_ir(uuid, self._quellen[uuid])

    def _uuid_einstellung(self, funktion: str, methode: str, muster: str) -> None:
        # {id} belegt keinen UUID-Pfad. Schreiben und Ruecklesen getrennt verlangen.
        eintrag = self.profil.require(funktion, self.version)
        if f"path:{methode} {muster}" not in eintrag.get("kennungen", []):
            raise ToolProfileError(f"Einstellung unbelegt: {methode} {muster}")
        pfad = muster.replace("{id}", "{uuid}")
        for verb in (methode, "GET"):
            if f"path:{verb} {pfad}" not in eintrag.get("kennungen", []):
                raise ToolProfileError(f"UUID-Zugriff unbelegt: {verb} {pfad}")

    def kampagnenbestand(self) -> set[str]:
        """Unmittelbar vor der manuellen Messung, einmalig fuer das Benennen."""
        self._vor_sweep = None
        self._vor_sweep = set(self._bestand().values())
        return self._vor_sweep.copy()

    def registriere_nutzermessungen(self, uuids: list[str], schritt: str) -> None:
        """Im Messfenster (nach `kampagnenbestand`) neu aufgetauchte, vom Menschen ausgeloeste
        Messungen festhalten. Sie gehoeren dem Anwender: nie loeschen, am Ende nicht 'unklar'."""
        for uuid in uuids:
            if uuid in self.anwender or uuid in self.reste or uuid in self.eigene:
                raise RewStepError(f"Messung {uuid} ist keine neue Nutzermessung")
            self.nutzer_neu.setdefault(uuid, schritt)
        self._log("nutzermessungen", uuids=list(uuids), messschritt=schritt)

    def benenne_kampagnenmessung(self, uuid: str, kurzname: str) -> str:
        """Eine waehrend dieser Sitzung vom Menschen ausgeloeste Messung eindeutig benennen
        (Praefix des Laufs). Nie fuer Messungen, die vor Sitzungsbeginn existierten; nie geloescht."""
        if uuid in self.anwender or uuid in self.reste or uuid in self.eigene:
            raise RewStepError(f"Messung {uuid} bestand vor der Kampagne oder ist Spatial-Rechengut - nicht umbenennen")
        vorher, self._vor_sweep = self._vor_sweep, None
        if vorher is None:
            raise RewStepError("Keine eindeutige neue Kampagnenmessung")
        titel = self._umbenennen(uuid, f"{self.praefix}{kurzname}", vorher)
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
        self._pruefe_meldungen("vor verwerfen")
        self._pruefe_uuid(uuid, self._bestand())
        self._schreibe(_Level.S2, "DELETE", f"/measurements/{uuid}", None, ziel=uuid)
        if any(str(m.get("uuid")) == uuid for m in self._liste().values()):
            raise RewStepError(f"verwerfen {uuid}: Messung noch vorhanden")
        self._log("fehlversuch_verworfen", uuid=uuid, titel=self.kampagne.pop(uuid), grund=grund)
        self._pruefe_meldungen("verwerfen")

    def _nur_eigene(self, uuid: str) -> None:
        if uuid not in self.eigene:
            raise RewStepError(f"Messung {uuid} ist nicht von dieser Arbeitsumgebung angelegt")

    # ---------------------------------------------------------------- Operationen
    def setze(self, pfad: str, wert: Any, funktion: str, methode: str = "POST") -> Any:
        """Einstellung setzen (vorher sichern), zuruecklesen; Abweichung -> RewStepError.
        REW uebernimmt manche Einstellungen verzoegert (HTTP 202, z. B. Geraete, Abtastrate):
        Ruecklesen wird bis zu 5 s (hoechstens max_warten_s) wiederholt, bis der Wert passt."""
        eintrag = self.profil.require(funktion, self.version)
        muster = re.sub(r"^/measurements/[a-zA-Z0-9-]+/", "/measurements/{id}/", pfad)
        if ("{" in pfad or f"path:{methode} {muster}" not in eintrag.get("kennungen", [])
                or funktion in ("ir_import", "messung_loeschen", "messung_umbenennen")):
            raise ToolProfileError(f"{methode} {pfad} nicht als Einstellung fuer {funktion} erlaubt")
        self._pruefe_meldungen(f"vor setze {pfad}")
        uuid = None
        if pfad.startswith("/measurements/"):
            uuid = pfad.split("/")[2]
            self._nur_eigene(uuid)
            self._uuid_einstellung(funktion, methode, muster)
            self._pruefe_ziel(uuid, self._bestand())
        elif pfad in EQ_PFADE and pfad not in self._gesichert:
            alt = {p: self._t("GET", p, None) for p in EQ_PFADE}
            if any(not isinstance(v, dict) or not v for p, v in alt.items() if p != "/eq/default-target-level"):
                raise RewStepError("EQ-Sicherung unvollstaendig")
            pegel = alt["/eq/default-target-level"]
            if type(pegel) not in (int, float) or not np.isfinite(pegel):
                raise RewStepError("EQ-Sicherung: Zielpegel fehlt")
            self._gesichert.update(alt)
        elif pfad not in self._gesichert:
            self._gesichert[pfad] = self._t("GET", pfad, None)
            self._methode[pfad] = methode
        self._schreibe(_Level.S2, methode, pfad, wert, ziel=uuid)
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

    @staticmethod
    def _pruefe_ir_eingabe(h: Any, fs: Any) -> tuple[np.ndarray, int]:
        """Befund 19.12. (extern): Ungepruefte Eingaben erreichten REW. Bei fs=0 landete die IR
        erst in REW, danach brach pk / fs ab und liess eine halb angelegte Messung zurueck.
        Deshalb alles vor dem ersten REW-Zugriff pruefen."""
        # Befund Astra 19.12. (2): fs=10**400 ist eine positive ganze Zahl, REW rechnet daraus aber
        # kein gueltiges sampleInterval (Abbruch nach dem Import, ohne Bereinigung). REW fuehrt
        # sampleRate als Java-int -> obere Grenze 2**31 - 1 (Darstellbarkeit, kein Fachgrenzwert).
        if (isinstance(fs, (bool, np.bool_)) or not isinstance(fs, (int, np.integer))
                or not 0 < fs <= _JAVA_INT_MAX):
            raise ValueError(f"Abtastrate muss eine positive ganze Zahl bis {_JAVA_INT_MAX} sein, war {fs!r}")
        if isinstance(h, np.ndarray):
            arr = h
        else:
            # Befund Astra 19.12. (2): np.asarray([True, 0.]) ergibt [1., 0.]; bool und str daher
            # vor der Typableitung pro Wert pruefen (wie ImpulseResponseData, #253).
            roh = np.asarray(h, dtype=object)
            if roh.ndim != 1:
                raise ValueError("IR muss ein nichtleeres 1D-Signal sein")
            for x in roh:
                if isinstance(x, (bool, np.bool_)) or not isinstance(x, (int, float, np.integer, np.floating)):
                    raise ValueError(f"IR muss reelle Zahlen enthalten (war {x!r})")
            try:
                arr = np.array([float(x) for x in roh], dtype=np.float64)
            except OverflowError:
                raise ValueError("IR liegt ausserhalb des float32-Bereichs (Ueberlauf beim Import)") from None
        if arr.dtype.kind not in "iuf":
            raise ValueError(f"IR muss reelle Zahlen enthalten (dtype {arr.dtype})")
        arr = arr.astype(np.float64)
        if arr.ndim != 1 or arr.size == 0:
            raise ValueError("IR muss ein nichtleeres 1D-Signal sein")
        if not np.all(np.isfinite(arr)):
            raise ValueError("IR enthaelt NaN oder Inf")
        if np.max(np.abs(arr)) > np.finfo(np.float32).max:
            raise ValueError("IR liegt ausserhalb des float32-Bereichs (Ueberlauf beim Import)")
        return arr, int(fs)

    def import_ir(self, name: str, h: np.ndarray, fs: int) -> str:
        """IR importieren (float32 big-endian, ohne Kalibrierung), Fenster rechteckig ueber die
        ganze IR mit refTime an der Spitze setzen und zuruecklesen. Gibt die UUID zurueck."""
        h, fs = self._pruefe_ir_eingabe(h, fs)
        self._erlaube("ir_import")
        self._uuid_einstellung("ir_fenster_setzen", "POST", "/measurements/{id}/ir-windows")
        self._erlaube_kennung(self.IR_ABRUF)
        self._pruefe_meldungen(f"vor import {name}")
        vorher = self._bestand()
        roh = h.astype(">f4").tobytes()
        self._schreibe(_Level.S1, "POST", "/import/impulse-response-data", {
            "identifier": self.praefix + name, "startTime": 0.0, "sampleRate": int(fs), "splOffset": 0, "applyCal": False,
            "data": base64.b64encode(roh).decode()})
        # REW liefert die IR bei normalised=false in "percent": bitgenau float32(h) * 100
        # (live belegt an b156, 48/44,1 kHz, docs/belege/rew_rohdaten_b156_20261219.json).
        # Der Identitaetsvergleich erwartet deshalb diese Werte, weiter exakt per SHA-256.
        erwartet = (h.astype(np.float32) * _IR_PROZENT).astype(">f4").tobytes()
        uuid = self._neue_messung(vorher, f"import {name}", erwarteter_titel=self.praefix + name,
                                  quelle=(hashlib.sha256(erwartet).digest(), int(fs)))
        self._pruefe_meldungen(f"import {name}")
        pk = int(np.argmax(np.abs(h)))
        self.setze(f"/measurements/{uuid}/ir-windows", {
            "leftWindowType": "Rectangular", "rightWindowType": "Rectangular",
            # Rechts bis zum letzten Sample: REW kuerzt laenger angeforderte Breiten auf (n - 1 - pk) / fs
            # (live b156, docs/belege/rew_rohdaten_b156_20261219.json), das Ruecklesen wuerde sonst abweichen.
            "leftWindowWidthms": pk / fs * 1000, "rightWindowWidthms": (h.size - 1 - pk) / fs * 1000,
            "refTimems": pk / fs * 1000, "addFDW": False, "addMTW": False}, "ir_fenster_setzen")
        return uuid

    def messungsbefehl(self, uuid: str, befehl: str, parameter: dict | None = None,
                       erzeugt_messung: bool = False) -> str | None:
        """Befehl an einer eigenen Messung (Profil-Kennung 'mcmd:<befehl>')."""
        self._nur_eigene(uuid)
        self._erlaube_kennung(f"mcmd:{befehl}", uuid_pfad=True)
        if erzeugt_messung and befehl != "Minimum phase version":
            raise RewStepError(f"{befehl}: Zuordnung der Ableitung nicht belegt")
        self._pruefe_meldungen(f"vor {befehl}")
        vorher = self._bestand()
        self._pruefe_ziel(uuid, vorher)
        body: dict[str, Any] = {"command": befehl}
        if parameter:
            body["parameters"] = parameter
        self._schreibe(_Level.S1 if erzeugt_messung else _Level.S2, "POST",
                       f"/measurements/{uuid}/command", body, ziel=uuid)
        neu = None
        if erzeugt_messung:
            neu = self._neue_messung(vorher, befehl, erwarteter_titel=self.eigene[uuid] + "-MP")
        self._pruefe_meldungen(befehl)
        self._log("messungsbefehl", uuid=uuid, befehl=befehl, parameter=parameter, neu=neu)
        return neu

    def eq_befehl(self, uuid: str, befehl: str, erzeugt_messung: bool = False) -> str | None:
        """EQ-Befehl an einer eigenen Messung (Profil-Kennung 'eq:<befehl>')."""
        self._nur_eigene(uuid)
        self._erlaube_kennung(f"eq:{befehl}", uuid_pfad=True)
        if erzeugt_messung:
            raise RewStepError(f"{befehl}: Zuordnung der EQ-Ableitung nicht belegt")
        self._pruefe_meldungen(f"vor {befehl}")
        self._pruefe_ziel(uuid, self._bestand())
        self._schreibe(_Level.S2, "POST", f"/measurements/{uuid}/eq/command", {"command": befehl}, ziel=uuid)
        self._pruefe_meldungen(befehl)
        self._log("eq_befehl", uuid=uuid, befehl=befehl, neu=None)
        return None

    def prozess(self, uuids: list[str], name: str) -> str:
        """Verarbeitung zu einer neuen Messung (Kennung 'process:<name>').

        Fremde Messungen (z. B. vom Nutzer geladene) duerfen Eingang sein, wenn jeder
        passende Profileintrag 'eingang_unveraendert': true fuehrt (belegt: die
        Verarbeitung erzeugt eine neue Messung und laesst die Eingaenge unveraendert).
        """
        self._erlaube_kennung(f"process:{name}")
        if (not isinstance(uuids, list) or not uuids or not all(isinstance(u, str) for u in uuids)
                or len(set(uuids)) != len(uuids)):
            raise RewStepError("Prozess braucht eine nichtleere Liste eindeutiger UUIDs")
        uuids = uuids.copy()
        eintraege = [e for e in self.profil.funktionen.values() if f"process:{name}" in e.get("kennungen", [])]
        lesend = all(e.get("eingang_unveraendert") is True for e in eintraege)
        for u in uuids:
            if u not in self.eigene and not lesend:
                self._nur_eigene(u)
            if u not in self.eigene:
                self._log("fremde_eingabe", uuid=u, prozess=name)
        vorher = self._bestand()
        for uuid in uuids:
            self._pruefe_uuid(uuid, vorher)
        self._pruefe_meldungen(f"vor {name}")
        antwort = self._schreibe(_Level.S1, "POST", "/measurements/process-measurements",
                          {"processName": name, "measurementUUIDs": uuids})
        # Z7: Nur das Ergebnis genau dieses Prozesses darf umbenannt und geloescht werden.
        pid = re.search(r"\bID \d+\b", str((antwort or {}).get("message", "")))
        if not pid:
            raise RewStepError(f"{name}: Prozess-ID fehlt")
        ende = time.monotonic() + self._max_warten_s
        while time.monotonic() < ende:
            res = self._t("GET", "/measurements/process-result", None) or {}
            prozessname = str(res.get("processName", ""))
            if (prozessname.startswith(name) and prozessname.endswith(pid.group())
                    and res.get("message") == "Completed"):
                break
            self._pruefe_meldungen(name)
            time.sleep(self._warte_s)
        else:
            self._merke_unklar_seit(vorher, name)
            raise RewStepError(f"{name}: kein passendes Prozessergebnis")
        ergebnisse = res.get("results")
        if not isinstance(ergebnisse, dict) or len(ergebnisse) != 1:
            self._merke_unklar_seit(vorher, name)
            raise RewStepError(f"{name}: Prozessergebnis nicht eindeutig")
        neu = self._neue_messung(vorher, name, ergebnisindex=next(iter(ergebnisse)))
        self._pruefe_meldungen(name)
        return neu

    def kopie(self, uuid: str) -> str:
        """Kopien bleiben bis zum Nachweis der Zuordnung gesperrt."""
        self._erlaube("messung_kopieren")
        raise RewStepError("Response copy: Zuordnung der Kopie nicht belegt")

    def loesche(self, uuid: str) -> None:
        self._pruefe_meldungen("vor loeschen")
        self._loesche_eigene(uuid)

    def _loesche_eigene(self, uuid: str) -> None:
        self._nur_eigene(uuid)
        self._erlaube("messung_loeschen")
        self._pruefe_uuid(uuid, self._bestand())
        if uuid in self._quellen:
            self._pruefe_ir(uuid, self._quellen[uuid])
        self._schreibe(_Level.S2, "DELETE", f"/measurements/{uuid}", None, ziel=uuid)
        # Abnahme l (externer Befund 19.12.): Eigentum erst nach bestaetigter Loeschung aufgeben;
        # sonst geht der Nachweis verloren, wenn REW die Messung behaelt oder die Liste nicht lesbar ist.
        if any(str(m.get("uuid")) == uuid for m in self._liste().values()):
            raise RewStepError(f"loeschen {uuid}: Messung noch vorhanden")
        self.eigene.pop(uuid, None)
        self._quellen.pop(uuid, None)
        self._log("geloescht", uuid=uuid)
        self._pruefe_meldungen("loeschen")

    def _erlaube_kennung(self, kennung: str, *, uuid_pfad: bool = False) -> None:
        treffer = [n for n, e in self.profil.funktionen.items() if kennung in e.get("kennungen", [])]
        if not treffer:
            raise ToolProfileError(f"REW: '{kennung}' hat keinen Profileintrag (unbelegt)")
        for n in treffer:
            eintrag = self.profil.require(n, self.version)
            if uuid_pfad and f"uuid:{kennung}" not in eintrag["kennungen"]:
                raise ToolProfileError(f"UUID-Zugriff unbelegt: {kennung}")
