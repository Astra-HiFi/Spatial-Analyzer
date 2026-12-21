"""Zentraler REW-Transport. ReadOnlyRewClient bleibt strikt GET-only.

Schreibende Fachoperationen nur in RewWorkspace und RewNotesWriter.
UUIDs sind Sitzungsschluessel. Der Versionsabruf ist der einzige Bootstrap.
Siehe docs/SPECIFICATION.md Abschnitte 2 und 3.H sowie docs/REW_G1.md.
"""

from __future__ import annotations

import base64
import re
import binascii
import json
import math
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import requests

from spatial_analyzer import rew_konventionen as rk
from spatial_analyzer.tool_profile import (
    ToolProfile,
    ToolProfileError,
    alle_profile,
    load_profile,
    profil_fuer_version,
)

DEFAULT_BASE_URL = "http://localhost:4735"
_ALLOWED_METHOD = "GET"


class RewApiError(RuntimeError):
    """Fehler bei der Kommunikation mit der REW-API."""


class RewOhneIR(RewApiError):
    """b156: HTTP 400 fuer Messungen ohne Impulsantwort."""


# REW weicht auf einen hoeheren Port aus, wenn 4735 belegt ist (beobachtet
# 05.12.2026: "API server laeuft auf Port 4737").
CANDIDATE_PORTS = tuple(range(4735, 4746))

# Messkette je Messung (nur GET). Belegt am echten REW 5.40 Beta 154, 07.12.2026.
# Nicht im MeasurementSummary enthalten: Geraete, Kanaele, Sweep, Pegel, Schutz.
CHAIN_SETTINGS_PATHS: dict[str, str] = {
    "driver": "/audio/driver",
    "sample_rate": "/audio/samplerate",
    "java_input_device": "/audio/java/input-device",
    "java_output_device": "/audio/java/output-device",
    "java_input_channel": "/audio/java/input-channel",
    "java_output_channel": "/audio/java/output-channel",
    "asio_device": "/audio/asio/device",
    "asio_input": "/audio/asio/input",
    "asio_output": "/audio/asio/output",
    "asio_ref_input": "/audio/asio/ref-input",
    "input_cal": "/audio/input-cal",
    "output_cal": "/audio/output-cal",
    "sweep": "/measure/sweep/configuration",
    "level": "/measure/level",
    "timing_reference": "/measure/timing/reference",
    "timing_offset": "/measure/timing/offset",
    "measure_protection": "/measure/protection-options",
    "generator_protection": "/generator/protection",
    # Belegt am echten REW 5.40 Beta 154, 09.12.2026 (Antworten: 1, "IR Peak", false, 0.0, 0.0).
    # "looback" ist REWs eigene Schreibweise im Pfad.
    "sweep_repetitions": "/measure/sweep/repetitions",
    "timing_tzero_without_reference": "/measure/timing/reference/none/tzero",
    "timing_loopback_cal_merge": "/measure/timing/reference/looback-cal/merge",
    "timing_acoustic_trim": "/measure/timing/reference/acoustic/trim",
    "timing_wired_trim": "/measure/timing/reference/wired/trim",
}


# REW laeuft immer auf demselben Rechner. Jede andere Adresse wird abgewiesen,
# ebenso Proxys aus Umgebungsvariablen (trust_env=False) und HTTP-Weiterleitungen
# (allow_redirects=False), damit keine Anfrage den Rechner verlaesst.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def require_local_base_url(base_url: str) -> str:
    """Gibt die Basis-URL ohne Schluss-Slash zurueck, wenn sie lokal ist (http, Loopback).

    Wirft RewApiError fuer jede andere Adresse (anderer Host, https, Pfad, Zugangsdaten).
    """
    base = base_url.rstrip("/")
    try:
        parts = urlsplit(base)
        port = parts.port
    except ValueError as exc:
        raise RewApiError(f"ungueltige REW-Adresse {base_url!r}") from exc
    host = (parts.hostname or "").lower()
    if (parts.scheme != "http" or host not in _LOOPBACK_HOSTS or parts.username or parts.password
            or parts.path or parts.query or parts.fragment or port is None):
        raise RewApiError(
            f"REW-Adresse {base_url!r} abgelehnt: nur http://localhost:<port> "
            "(oder 127.0.0.1 / [::1]) ist erlaubt"
        )
    return base


def local_http_session() -> requests.Session:
    """HTTP-Session fuer die lokale REW-API: ignoriert Proxy-Umgebungsvariablen."""
    session = requests.Session()
    session.trust_env = False
    return session


class _Level(Enum):
    L = "lesen"
    S1 = "anlegen"
    S2 = "aendern"
    S3 = "Schall erzeugen"  # in G1 ausnahmslos gesperrt


@dataclass(frozen=True)
class _Release:
    level: _Level
    target: str | None = None
    notes: bool = False
    issuer: Any = None

    def consume(self, session: Any, base: str, path: str, body: Any) -> None:
        """Nur der ausstellende Fachweg kann eine einmalige Sendung freigeben."""
        from .rew_notes_writer import RewNotesWriter
        from .rew_workspace import RewWorkspace

        expected = RewNotesWriter if self.notes else RewWorkspace
        if not isinstance(self.issuer, expected) or self.issuer._active_release is not self:
            raise RewApiError("Keine aktive Freigabe des Fachwegs")
        self.issuer._sperre.pruefe()
        self.issuer._active_release = None
        if isinstance(self.issuer, RewNotesWriter):
            if (self.issuer._session is not session or self.issuer._reader._session is not session
                    or self.issuer._base_url != base):
                raise RewApiError("Notes-Freigabe fuer andere REW-Instanz")
            return
        ws = self.issuer
        if not isinstance(ws._t, _WorkspaceHttp) or ws._t.session is not session or ws._t.base != base:
            raise RewApiError("Workspace-Freigabe fuer andere REW-Instanz")
        if path == "/measurements/command":
            if ws._datei_aktiv != (body["command"], body["parameters"][0]):
                raise RewApiError("Keine aktive Dateifreigabe")
            return
        if self.target is not None:
            if (self.target in ws.anwender or self.target in ws.reste
                    or self.target not in ws.eigene and self.target not in ws.kampagne
                    and self.target != ws._new_target):
                raise RewApiError("Keine eigene Messungs-UUID fuer diesen Schreibzugriff")
            ws._pruefe_uuid(self.target, ws._bestand())
        elif path == "/measurements/process-measurements":
            bestand = ws._bestand()
            for uuid in body["measurementUUIDs"]:
                ws._pruefe_uuid(uuid, bestand)
        elif self.level is _Level.S2 and path not in ws._gesichert:
            raise RewApiError("Einstellung nicht gesichert")


def _check_uuid(value: Any) -> None:
    ReadOnlyRewClient._require_uuid(value)
    if f"/measurements/{value}" in _COLLECTION_GET or value == "process-measurements":
        raise ValueError("Messungen brauchen eine eindeutige UUID, keinen Index oder Pfad")



def _profil_treffer(profile: ToolProfile, method: str, key: str) -> tuple[str, list[str]]:
    """Profilfunktionen zu einer Kennung (UUID-Kennungen vor generischen Pfaden)."""
    if method == "GET" and "/measurements/{id}" in key:
        # Explizite UUID-Kennungen (Workspace) haben Vorrang vor generischen Pfaden.
        specific = key.replace("{id}", "{uuid}")
        if any(specific in e.get("kennungen", []) for e in profile.funktionen.values()):
            key = specific
    matches = [name for name, e in profile.funktionen.items() if key in e.get("kennungen", [])]
    # Derselbe Profilpfad mit ppo ist eine andere, gesperrte Funktion.
    if key == "path:GET /measurements/{id}/frequency-response":
        matches = [name for name in matches if name == "fr_abruf_ohne_parameter"]
    return key, matches

def _http_uuid(value: str) -> None:
    # REW verwendet UUIDs in Standardform. Insbesondere sind reservierte
    # Routen wie /measurements/selected-uuid keine Messungsziele.
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise RewApiError("REW-HTTP erfordert eine vollstaendige UUID")


# Feste Sammlungspfade sind keine Messungs-UUIDs. Auch sie brauchen eine
# eigene positive GET-Kennung im Werkzeugprofil.
_COLLECTION_GET = frozenset({
    "/measurements/max-measurements",
    "/measurements/selected-uuid", "/measurements/process-result", "/measurements/commands",
    "/measurements/process-commands", "/measurements/arithmetic-functions", "/measurements/eq/commands",
})


#: Abnahme k (externer Befund 19.12.): Der Wert von "smoothing" ging ungeprueft an REW.
#: REW /doc.json (b154) nennt nur das Beispiel "1/12"; zugelassen sind die Glaettungsstufen
#: der REW-Oberflaeche. Andere Werte bleiben gesperrt, bis sie belegt sind.
_SMOOTHING_WERTE = frozenset({"None", "1/1", "1/2", "1/3", "1/6", "1/12", "1/24", "1/48", "Var", "Psy", "ERB"})


def _permission(method: str, path: str, body: Any, release: _Release | None) -> str:
    """Exakte Profilkennung; keine Ableitung einer Schreibfreigabe aus dem HTTP-Verb."""
    if method == "GET" and body is None and release is None:
        if path == "/version":
            return "version"
        if path in _COLLECTION_GET:
            return "path:GET " + path
        if path.startswith("/measurements/"):
            uuid, sep, suffix = path[len("/measurements/"):].partition("/")
            _check_uuid(uuid)
            path = "/measurements/{id}" + sep + suffix
        return "path:GET " + path
    if release is None or release.level not in (_Level.S1, _Level.S2):
        raise RewApiError("Keine Schreibfreigabe (S3 gesperrt)")
    if isinstance(body, dict) and {"measurementIndices", "measurementIndex"} & body.keys():
        raise RewApiError("Messungsindizes nicht erlaubt")
    if release.target is not None:
        _check_uuid(release.target)
        target = "/measurements/" + release.target
        if method == "PUT" and path == target and isinstance(body, dict):
            keys = {"title", "notes"} if release.notes else {"title"}
            if (set(body) == keys and all(isinstance(v, str) for v in body.values())
                    and release.level is (_Level.S1 if release.notes else _Level.S2)):
                return "path:PUT /measurements/{id}"
        if not release.notes and release.level is _Level.S2:
            if method == "DELETE" and path == target and body is None:
                return "path:DELETE /measurements/{id}"
            if method == "POST" and path in {target + "/" + k for k in (
                    "ir-windows", "target-settings", "target-level", "filters")}:
                return "path:POST /measurements/{uuid}" + path[len(target):]
            if method == "POST" and isinstance(body, dict):
                if path == target + "/eq/command" and body == {"command": "Match target"}:
                    return "uuid:eq:Match target"
                if (path == target + "/command" and body.get("command") == "Smooth"
                        and set(body) <= {"command", "parameters"}
                        and isinstance(body.get("parameters", {}), dict)
                        and set(body.get("parameters", {})) <= {"smoothing"}
                        and body.get("parameters", {}).get("smoothing", "None") in _SMOOTHING_WERTE):
                    return "uuid:mcmd:Smooth"
        if (release.level is _Level.S1 and not release.notes and method == "POST"
                and path == target + "/command" and isinstance(body, dict)
                and body.get("command") == "Minimum phase version" and set(body) <= {"command", "parameters"}
                and isinstance(body.get("parameters", {}), dict)
                and set(body.get("parameters", {})) <= {"append lf tail", "append hf tail", "include cal", "replicate data"}
                and all(type(x) is bool for x in body.get("parameters", {}).values())):
            return "uuid:mcmd:Minimum phase version"
    elif release.level is _Level.S1 and method == "POST" and isinstance(body, dict):
        if path == "/import/impulse-response-data" and set(body) == {
                "identifier", "startTime", "sampleRate", "splOffset", "applyCal", "data"}:
            return "path:POST " + path
        if (path == "/measurements/process-measurements" and set(body) == {"processName", "measurementUUIDs"}
                and body["processName"] == "RMS average" and isinstance(body["measurementUUIDs"], list)
                and body["measurementUUIDs"]):
            for uuid in body["measurementUUIDs"]:
                _check_uuid(uuid)
            if len(set(body["measurementUUIDs"])) != len(body["measurementUUIDs"]):
                raise RewApiError("Doppelte Prozess-UUID")
            return "process:RMS average"
    elif (release.level is _Level.S2 and not release.notes and method == "POST"
          and path == "/measurements/command" and isinstance(body, dict)
          and set(body) == {"command", "parameters"} and body["command"] in ("Save all", "Load")
          and isinstance(body["parameters"], list) and len(body["parameters"]) == 1
          and isinstance(body["parameters"][0], str)):
        ziel = Path(body["parameters"][0])
        if ziel.is_absolute() and ziel.name == "sicherung.mdat" and ".." not in ziel.parts:
            return "mscmd:" + body["command"]
    elif release.level is _Level.S2 and (method, path) in _SETTINGS:
        return f"path:{method} {path}"
    raise RewApiError(f"REW-Zugriff nicht freigegeben: {method} {path}")


_SETTINGS = {
    ("POST", "/audio/java/output-device"), ("POST", "/audio/samplerate"), ("PUT", "/audio/input-cal"),
    ("POST", "/eq/match-target-settings"), ("POST", "/eq/configurable-equaliser"),
    ("POST", "/eq/default-equaliser"), ("POST", "/eq/default-target-settings"),
    ("POST", "/eq/default-target-level"),
}


def _send(session: Any, base: str, timeout: float, method: str, path: str,
          body: Any = None, release: _Release | None = None) -> Any:
    """Nur lokale Anfragen. Auch der Rueckweg beim Aufraeumen wird geprueft."""
    base = require_local_base_url(base)
    key = _permission(method, path, body, release)
    if release is not None:
        release.consume(session, base, path, body)
    if key != "version":
        if (path.startswith("/measurements/") and path not in _COLLECTION_GET
                and path not in ("/measurements/process-measurements", "/measurements/command")):
            _http_uuid(path.split("/")[2])
        if path == "/measurements/process-measurements" and method == "POST":
            for uuid in body["measurementUUIDs"]:
                _http_uuid(uuid)
        # Vorpruefung ohne Netz: ist die Kennung in irgendeinem Profil freigegeben?
        if not any(_profil_treffer(pr, method, key)[1] for pr in alle_profile(lader=load_profile)):
            raise RewApiError(f"REW: {key} ohne Profilfreigabe")
        version = _send(session, base, timeout, "GET", "/version")
        try:
            msg = version.json() if version.status_code == 200 else None
        except ValueError as exc:
            raise RewApiError("REW-Version nicht belegbar") from exc
        if not isinstance(msg, dict) or not isinstance(msg.get("message"), str):
            raise RewApiError("REW-Version nicht belegbar")
        # Profil der laufenden Version; unbekannte Version -> require scheitert (fail-closed).
        if release is not None and getattr(release.issuer, "version", "") not in ("", msg["message"]):
            raise RewApiError("REW-Version seit Freigabe geaendert")
        profile = profil_fuer_version(msg["message"], lader=load_profile)
        key, matches = _profil_treffer(profile, method, key)
        if not matches:
            raise RewApiError(f"REW: {key} ohne Profilfreigabe")
        try:
            for name in matches:
                profile.require(name, msg["message"])
        except ToolProfileError as exc:
            raise RewApiError(str(exc)) from exc
    try:
        return session.request(method=method, url=base + path, timeout=timeout, allow_redirects=False,
                               **({"json": body} if body is not None else {}))
    except requests.RequestException as exc:
        raise RewApiError(f"{method} {path} fehlgeschlagen: {exc}") from exc


class _WorkspaceHttp:
    """Der frei aufrufbare Transport akzeptiert ausschliesslich L."""

    def __init__(self, base_url: str, timeout_s: float = 60.0) -> None:
        self.base = require_local_base_url(base_url)
        self.session = local_http_session()
        self.timeout = timeout_s

    def __call__(self, method: str, path: str, body: Any = None) -> Any:
        return self._call(method, path, body, None)

    def _call(self, method: str, path: str, body: Any, release: _Release | None) -> Any:
        r = _send(self.session, self.base, self.timeout, method, path, body, release)
        if path == "/measurements/command" and r.status_code != {"Save all": rk.SAVE_ALL_STATUS, "Load": rk.LOAD_STATUS}[body["command"]]:
            raise RewApiError(f"Unerwarteter Status beim Dateibefehl: {r.status_code}")
        if (method == "GET" and r.status_code == rk.OHNE_IR_STATUS
                and path.endswith((rk.IR_ROH, "/ir-windows"))):
            try:
                error = r.json()
            except ValueError:
                error = None
            message = error.get("message") if isinstance(error, dict) else None
            uid = path.split("/")[2]
            if isinstance(message, str) and re.search(
                    rf" at index [0-9]+ uuid {re.escape(uid)} {re.escape(rk.OHNE_IR_ENDE)}\Z", message):
                raise RewOhneIR(f"HTTP {r.status_code}: {message}")
        if r.status_code not in (200, 201, 202):
            raise RewApiError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None


def version_reachable(base_url: str, timeout_s: float) -> bool:
    base = require_local_base_url(base_url)
    with local_http_session() as session:
        try:
            return _send(session, base, timeout_s, "GET", "/version").status_code == 200
        except RewApiError:
            return False


def find_rew_base_url(host: str = "localhost", ports: tuple[int, ...] = CANDIDATE_PORTS,
                      timeout_s: float = 1.0) -> str | None:
    """Sucht die laufende REW-API (nur GET /version). None, wenn keine antwortet.

    Nur lokale Adressen, keine Proxys, keine Weiterleitungen.
    """
    session = local_http_session()
    gefunden = []
    try:
        for port in dict.fromkeys(ports):
            base = require_local_base_url(f"http://{host}:{port}")
            try:
                response = _send(session, base, timeout_s, "GET", "/version")
            except RewApiError:
                continue
            if response.status_code != 200:
                continue
            try:
                info = json.loads(response.text)
            except ValueError:
                continue
            version = info.get("message") if isinstance(info, dict) else None
            if isinstance(version, str) and re.fullmatch(r"[0-9].* API [0-9.]+", version):
                gefunden.append(base)
        if len(gefunden) > 1:
            raise RewApiError(f"Mehrere REW-Instanzen gefunden: {gefunden}. Nur eine starten.")
        return gefunden[0] if gefunden else None
    finally:
        session.close()


def pruefe_einzelinstanz(base_url: str) -> None:
    """Messabend: expliziter Port und bekannte Ausweichports, ausschliesslich GET."""
    ziel = urlsplit(require_local_base_url(base_url))
    assert ziel.port is not None
    host = "[::1]" if ziel.hostname == "::1" else "127.0.0.1"
    gefunden = find_rew_base_url(host, (ziel.port, *CANDIDATE_PORTS), timeout_s=0.5)
    if not gefunden or urlsplit(gefunden).port != ziel.port:
        raise RewApiError("Keine eindeutige REW-Instanz am gewaehlten Port")


@dataclass(frozen=True)
class RewMeasurementMeta:
    uuid: str
    title: str
    is_sweep: bool
    raw: dict[str, Any]


class ReadOnlyRewClient:
    """GET-only-Client fuer die REW-API.

    Absichtlich keine Methoden fuer schreibende/prozessauslösende Aufrufe.
    Die interne Anfrage ruft ausschliesslich GET im zentralen Transport auf.
    """

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout_s: float = 5.0) -> None:
        self._base_url = require_local_base_url(base_url)
        self._timeout_s = timeout_s
        self._session = local_http_session()

    def _request(self, path: str, *, raw: bool = False) -> Any:
        url = f"{self._base_url}{path}"
        response = _send(self._session, self._base_url, self._timeout_s, _ALLOWED_METHOD, path)
        if response.status_code != 200:
            raise RewApiError(f"GET {url} -> HTTP {response.status_code}")
        if raw:
            return response.content
        try:
            return response.json()
        except ValueError as exc:
            raise RewApiError(f"GET {url} lieferte kein gueltiges JSON") from exc

    def measurement_ids(self) -> set[str]:
        """Strikter Bestand fuer die Notes-Ausnahme. Keine still uebersprungenen Eintraege."""
        data = self._request("/measurements")
        if isinstance(data, dict) and "measurements" in data:
            data = data["measurements"]
        if isinstance(data, dict):
            data = list(data.values())
        if not isinstance(data, list):
            raise RewApiError("Messungsliste nicht lesbar")
        ids: set[str] = set()
        for item in data:
            uuid = item.get("uuid") if isinstance(item, dict) else None
            if not isinstance(uuid, str) or uuid in ids:
                raise RewApiError("Messungs-UUID fehlt oder ist doppelt")
            _http_uuid(uuid)
            ids.add(uuid)
        return ids

    def list_measurements(self) -> list[RewMeasurementMeta]:
        data = self._request("/measurements")
        items = self._normalize_measurement_items(data)
        result = []
        for item in items:
            uuid = item.get("uuid") or item.get("id")
            if not uuid:
                continue
            result.append(
                RewMeasurementMeta(
                    uuid=str(uuid),
                    title=item.get("title", ""),
                    # Achtung: REW V5.20.13 liefert `hasImpulseResponse` in
                    # /measurements nicht (28.11.2026 belegt) - dort ist
                    # is_sweep daher immer False und nicht aussagekraeftig.
                    is_sweep=bool(item.get("hasImpulseResponse", False)),
                    raw=item,
                )
            )
        return result

    @staticmethod
    def _normalize_measurement_items(data: Any) -> list[dict[str, Any]]:
        """Vereinheitlicht die `/measurements`-Antwort auf eine Liste von Dicts.

        Unterstuetzt: Liste, `{"measurements": [...]}` und das von REW 5.40
        beta 112 beobachtete Dictionary-Format `{"1": {...}, "2": {...}}`.
        Der Dictionary-Schluessel ist ein veraenderlicher Index und wird nie
        als UUID verwendet; Eintraege ohne `uuid`/`id` werden uebersprungen.
        """
        if isinstance(data, dict) and "measurements" in data:
            data = data["measurements"]
        if isinstance(data, dict):
            data = list(data.values())
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def get_version(self) -> str:
        """REW- und API-Version als Text, z. B. "5.40 Beta 135 API 0.9.8"
        (Format `{"message": ...}` am echten REW belegt, 27.11.2026)."""
        data = self._request("/version")
        message = data.get("message") if isinstance(data, dict) else None
        if not isinstance(message, str) or not message.strip():
            raise RewApiError("/version lieferte keine Versionsangabe")
        return message.strip()

    def get_distortion_settings(self) -> dict[str, Any]:
        """Verzerrungsrelevante REW-Einstellungen (nur GET), fuer die Provenienz.

        Liefert `figures` (/rta/distortion-configuration), `input_polynomial`
        und `output_polynomial` (/audio/{input,output}-distortion-compensation-
        polynomial; Rohantwort, z. B. {"compensations": {"2": {...}}}). Ein
        nicht abrufbarer Endpunkt ergibt `None` an dieser Stelle - nie einen
        Default und nie einen Abbruch. Am echten REW 5.40 Beta 154 belegt
        (02.12.2026); API-Felder koennen sich in der Beta aendern.
        """
        paths = {
            "figures": "/rta/distortion-configuration",
            "input_polynomial": "/audio/input-distortion-compensation-polynomial",
            "output_polynomial": "/audio/output-distortion-compensation-polynomial",
        }
        result: dict[str, Any] = {}
        for key, path in paths.items():
            try:
                data = self._request(path)
            except RewApiError:
                data = None
            result[key] = data if isinstance(data, dict) else None
        return result

    def get_chain_settings(self, *, active_only: bool = False, start: bool = False) -> dict[str, Any]:
        """Messketten-Einstellungen (nur GET) fuer die Provenienz je Messung.

        Mit active_only nur Geräte des erkannten Treibers, bei Java zusätzlich
        der Referenzkanal. Nur zum Sitzungsstart bei Java zusätzlich
        Eingangsoptionen, Kanalzuordnung, Platzlimit und strikter Bestand.
        Schluessel siehe `CHAIN_SETTINGS_PATHS`. Werte sind die Rohantworten
        (Objekt, Text oder Zahl, z. B. `/measure/timing/reference` -> "None",
        `/measure/timing/offset` -> 0.0). Ein nicht abrufbarer Endpunkt ergibt
        `None` - nie einen Default und nie einen Abbruch (ASIO-Pfade liefern
        beim Java-Treiber HTTP 400). Bei Fehlern nennt
        `nicht_abrufbar_gruende` je Schluessel die Ursache ohne Antworttexte.
        Diese Werte stehen NICHT im
        MeasurementSummary und muessen deshalb zum Messzeitpunkt gelesen werden.
        Am echten REW 5.40 Beta 154 (API 0.9.9) belegt, 07.12.2026.
        """
        result: dict[str, Any] = {}
        reasons: dict[str, str] = {}
        # Im Sitzungsablauf nur den aktiven Treiber abfragen. Die vollständige
        # Diagnose bleibt für bestehende Nutzer dieser Methode verfügbar.
        paths = dict(CHAIN_SETTINGS_PATHS)
        if active_only:
            paths["java_ref"] = "/audio/java/ref-output-channel"
            if start:
                paths.update(java_mapping="/audio/java/output-channel-mapping",
                             input_options="/audio/input-options",
                             max_measurements="/measurements/max-measurements")
        driver_name = ""
        for key, path in paths.items():
            if active_only:
                if key.startswith(("java_", "asio_")) and driver_name != key.split("_")[0]:
                    continue
                if key in ("input_options", "max_measurements") and driver_name != "java":
                    continue
            try:
                result[key] = self._request(path)
                if key == "driver":
                    driver = result[key]
                    if isinstance(driver, dict):
                        driver = driver.get("driver")
                    driver_name = str(driver).strip().lower()
            except RewApiError as exc:
                result[key] = None
                # Keine Pfade, lokalen URLs oder fremden Antworttexte ins Manifest.
                message = str(exc)
                status = re.search(r"\bHTTP [1-5][0-9]{2}\b", message)
                if isinstance(exc.__cause__, ToolProfileError) or "ohne Profilfreigabe" in message:
                    reasons[key] = "Profilfreigabe fehlt"
                elif message == "REW-Version nicht belegbar":
                    reasons[key] = message
                elif status:
                    reasons[key] = status.group()
                elif "kein gueltiges JSON" in message:
                    reasons[key] = "Ungueltiges JSON"
                else:
                    reasons[key] = "REW-API-Abruf fehlgeschlagen"
        if active_only and start and driver_name == "java":
            try:
                # list_measurements überspringt Einträge ohne UUID und könnte zu viel Platz melden.
                result["stock_count"] = len(self.measurement_ids())
            except RewApiError:
                reasons["stock_count"] = "Bestand nicht eindeutig lesbar"
        # Befund #29: None allein unterscheidet nicht zwischen "REW liefert nichts"
        # und "Abruf gescheitert" - die gescheiterten Abrufe stehen hier ausdruecklich.
        result["nicht_abrufbar"] = list(reasons)
        if reasons:
            result["nicht_abrufbar_gruende"] = reasons
        return result

    def get_rew_messages(self) -> dict[str, list[dict[str, Any]]]:
        """Warnungen und Fehler, die REW selbst gemeldet hat (nur GET).

        `/application/warnings` und `/application/errors` liefern Listen von
        Objekten mit `time`, `title`, `message` (Fehler zusaetzlich `details`).
        Am echten REW 5.40 Beta 154 geprueft (09.12.2026): Fehlerantworten der
        API selbst (z. B. HTTP 400 auf ASIO-Pfaden) landen NICHT dort. Ob REW
        eine Uebersteuerung beim Sweep dort meldet, ist noch nicht belegt.
        """
        result: dict[str, list[dict[str, Any]]] = {}
        for key, path in (("warnings", "/application/warnings"), ("errors", "/application/errors")):
            data = self._request(path)
            if not isinstance(data, list):
                raise RewApiError(f"{path} lieferte keine Liste")
            result[key] = [item for item in data if isinstance(item, dict)]
        return result

    def get_selected_uuid(self) -> str:
        """UUID der in REW gerade ausgewaehlten Messung (nur GET, belegt 09.12.2026)."""
        data = self._request("/measurements/selected-uuid")
        if not isinstance(data, str) or not data.strip():
            raise RewApiError("/measurements/selected-uuid lieferte keine UUID")
        return data.strip()

    def get_measurement_eq(self, uuid: str) -> dict[str, Any]:
        """REW-Equalizer und aktive Filter einer Messung (nur GET, Provenienz).

        `/equaliser` liefert z. B. {"manufacturer": "Generic", "model": "Generic"},
        `/filters` eine Liste mit `type` "None" fuer leere Plaetze; nur belegte
        Filter werden uebernommen. Belegt am echten REW 5.40 Beta 154, 09.12.2026.
        """
        _check_uuid(uuid)
        equaliser = self._request(f"/measurements/{uuid}/equaliser")
        filters = self._request(f"/measurements/{uuid}/filters")
        if not isinstance(filters, list):
            raise RewApiError("Filterliste ist keine Liste")
        active = [f for f in filters if isinstance(f, dict) and f.get("type") not in (None, "None")]
        return {"equaliser": equaliser if isinstance(equaliser, dict) else None, "filters": active}

    def get_measurement_meta(self, uuid: str) -> dict[str, Any]:
        _check_uuid(uuid)
        return self._request(f"/measurements/{uuid}")

    def get_frequency_response(self, uuid: str) -> dict[str, Any]:
        """Ungeglaetteter Frequenzgang einer Messung per UUID, dekodiert.

        Format am echten REW V5.20.13 belegt (28.11.2026): JSON mit `unit`,
        `smoothing`, `startFreq` und entweder `ppo` (log. Raster) oder
        `freqStep` (lin. Raster); `magnitude`/`phase` sind Base64-kodierte
        Big-Endian-Float32. Ohne Query-Parameter liefert REW die in der GUI
        eingestellte Glaettung (z. B. `Psy`) - daher immer `smoothing=None`.

        Rueckgabe: `freq_hz`, `spl_db`, `phase_deg` (oder None), `smoothing`,
        `unit`.
        """
        _check_uuid(uuid)
        data = self._request(f"/measurements/{uuid}{rk.FR_LINEAR}")
        _require_unsmoothed(data, "Frequenzgang")
        return decode_frequency_response(data)

    def get_group_delay(self, uuid: str) -> dict[str, Any]:
        """Ungeglaettete Gruppenlaufzeit einer Messung per UUID, dekodiert.

        Format live an REW 5.40 b154 belegt (19.12.2026,
        docs/belege/rew_group_delay_20261219.json): wie der Frequenzgang, aber
        nur `magnitude` (Laufzeit in `unit` "s"), kein `phase`. Ohne Parameter
        liefert REW die in der Messung eingestellte Glaettung (nach Smooth 1/6:
        ppo 96) - daher immer `smoothing=None`, und die Antwort wird geprueft.

        Rueckgabe: `freq_hz`, `group_delay_s`, `smoothing`, `unit`.
        """
        _check_uuid(uuid)
        data = self._request(f"/measurements/{uuid}/group-delay?smoothing={rk.UNGEGLAETTET}")
        _require_unsmoothed(data, "Gruppenlaufzeit")
        if not isinstance(data, dict) or data.get("unit") != "s":
            raise RewApiError(f"Gruppenlaufzeit: Einheit {data.get('unit') if isinstance(data, dict) else None!r} statt 's'")
        if data.get("phase") is not None:
            raise RewApiError("Gruppenlaufzeit-Antwort enthaelt unerwartet 'phase'")
        fr = decode_frequency_response(data)
        return {"freq_hz": fr["freq_hz"], "group_delay_s": fr["spl_db"],
                "smoothing": fr["smoothing"], "unit": fr["unit"]}

    def get_ir_windows(self, uuid: str) -> dict[str, Any]:
        """IR-Fenstereinstellungen einer Messung per UUID, dekodiert.

        Format am echten REW 5.40 Beta 135 (API 0.9.8) belegt (29.11.2026):
        `leftWindowType`, `rightWindowType`, `leftWindowWidthms`,
        `rightWindowWidthms`, `refTimems`, `addFDW`, `addMTW`. REW berechnet
        den Frequenzgang aus der so gefensterten IR.

        Rueckgabe: `add_fdw`, `add_mtw` (je bool oder None, wenn nicht als
        bool geliefert) und `raw` (unveraenderte Antwort).
        """
        _check_uuid(uuid)
        return decode_ir_windows(self._request(f"/measurements/{uuid}/ir-windows"))

    def get_impulse_response(self, uuid: str, normalised: bool = True) -> dict[str, Any]:
        """Impulsantwort einer Messung per UUID, dekodiert.

        Format am echten REW V5.20.13 belegt (28.11.2026): JSON mit `unit`,
        `startTime`, `sampleInterval`, `sampleRate`, `timingReference` und
        Base64-kodierten Big-Endian-Float32-Samples in `data` (keine rohen
        Bytes).

        REW normiert ohne Parameter auf Peak 1,0 (am echten REW 5.40 Beta 154
        belegt, 09.12.2026: Peak 1,0 ohne Parameter und mit `normalised=true`,
        0,52 mit `normalised=false`). Der Parameter wird deshalb immer
        ausdruecklich gesendet und als `normalised` zurueckgegeben; fuer
        Pegelvergleiche zwischen Messungen `normalised=False` verwenden.

        Rueckgabe: `samples`, `sample_interval_s`, `start_time_s`,
        `sample_rate_hz`, `timing_reference`, `unit`, `normalised`.
        """
        _check_uuid(uuid)
        suffix = rk.IR_NORMIERT if normalised else rk.IR_ROH
        data = self._request(f"/measurements/{uuid}{suffix}")
        result = decode_impulse_response(data)
        result["normalised"] = bool(normalised)
        return result

    def get_impulse_response_raw(self, uuid: str) -> np.ndarray:
        """Nur die Samples der Impulsantwort (siehe `get_impulse_response`)."""
        return self.get_impulse_response(uuid)["samples"]

    @staticmethod
    def _require_uuid(uuid: str) -> None:
        # Befund 19.12. (externe Pruefung): Nur "nichtleerer String" liess "1" als Index durch.
        # Gleiche Zeichenregel wie RewWorkspace._pruefe_uuid, dazu auch "-1" als Index gesperrt;
        # "/" oder "?" koennten sonst den Pfad /measurements/{uuid}/... veraendern.
        if (not isinstance(uuid, str) or not re.fullmatch(r"[A-Za-z0-9-]+", uuid)
                or re.fullmatch(r"-?\d+", uuid)):
            raise ValueError(
                "Messungen muessen ueber eine nichtleere UUID adressiert werden, "
                "niemals ueber einen numerischen Index."
            )


def decode_base64_float32(text: Any, field_name: str) -> np.ndarray:
    """Dekodiert ein Base64-Feld der REW-API zu Big-Endian-Float32-Werten."""
    if not isinstance(text, str) or not text:
        raise RewApiError(f"REW-Feld {field_name!r} fehlt oder ist leer")
    try:
        raw_bytes = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RewApiError(f"REW-Feld {field_name!r} ist kein gueltiges Base64") from exc
    return decode_big_endian_float32(raw_bytes)


def _require_number(data: dict[str, Any], key: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise RewApiError(f"REW-Feld {key!r} fehlt oder ist keine endliche Zahl")
    return float(value)


def require_spl(fr: dict[str, Any], name: str) -> None:
    """Nur Pegel als SPL auswerten. Die Einheit belegt keine Kalibrierung."""
    if fr.get("unit") != "SPL":
        raise RewApiError(f"{name}: Frequenzgang meldet Einheit {fr.get('unit')!r}, erwartet SPL")


def _require_unsmoothed(data: Any, was: str) -> None:
    """Glaettung immer pruefen: angefordert ist smoothing=None.

    REW muss `smoothing` == "None" melden und ein lineares Raster (`freqStep`)
    liefern. Ein `ppo`-Raster ist an b154 das Zeichen einer Glaettung (belegt
    19.12.2026); geglaettete Daten werden nie still weitergereicht.
    """
    if not isinstance(data, dict):
        raise RewApiError(f"{was}-Antwort ist kein JSON-Objekt")
    if data.get("smoothing") != rk.UNGEGLAETTET:
        raise RewApiError(f"{was}: REW meldet Glaettung {data.get('smoothing')!r} statt 'None'")
    if data.get("ppo") is not None or data.get("freqStep") is None:
        raise RewApiError(f"{was}: kein lineares Raster (ppo={data.get('ppo')!r}) - ungeglaettet erwartet")


def decode_frequency_response(data: Any, *, null_hz_linear: bool = False) -> dict[str, Any]:
    """Dekodiert die `/frequency-response`-Antwort (Format siehe Client).

    `null_hz_linear` nur fuer Fingerabdruecke: REW b156 liefert importierte lineare
    Frequenzgaenge mit startFreq 0 (live 19.12.2026). Analysen bleiben bei start > 0.
    """
    if not isinstance(data, dict):
        raise RewApiError("Frequenzgang-Antwort ist kein JSON-Objekt")
    spl = decode_base64_float32(data.get("magnitude"), "magnitude")
    if not np.all(np.isfinite(spl)):
        raise RewApiError("REW-Feld 'magnitude' enthaelt NaN/Inf")
    phase = None
    if data.get("phase") is not None:
        phase = decode_base64_float32(data.get("phase"), "phase")
        if not np.all(np.isfinite(phase)):
            raise RewApiError("REW-Feld 'phase' enthaelt NaN/Inf")
        if len(phase) != len(spl):
            raise RewApiError(
                f"phase ({len(phase)}) und magnitude ({len(spl)}) sind unterschiedlich lang"
            )
    start = _require_number(data, "startFreq")
    if start < 0 or (start == 0 and not (null_hz_linear and data.get("ppo") is None)):
        raise RewApiError("startFreq muss positiv sein")
    index = np.arange(len(spl), dtype=np.float64)
    if data.get("ppo") is not None:
        ppo = _require_number(data, "ppo")
        if ppo <= 0:
            raise RewApiError("ppo muss positiv sein")
        freq = start * np.power(2.0, index / ppo)
    elif data.get("freqStep") is not None:
        step = _require_number(data, "freqStep")
        if step <= 0:
            raise RewApiError("freqStep muss positiv sein")
        freq = start + index * step
    else:
        raise RewApiError("Frequenzgang-Antwort ohne ppo und ohne freqStep")
    return {
        "freq_hz": freq,
        "spl_db": spl,
        "phase_deg": phase,
        "smoothing": data.get("smoothing"),
        "unit": data.get("unit"),
    }


def decode_impulse_response(data: Any) -> dict[str, Any]:
    """Dekodiert die `/impulse-response`-Antwort (Format siehe Client)."""
    if not isinstance(data, dict):
        raise RewApiError("Impulsantwort-Antwort ist kein JSON-Objekt")
    samples = decode_base64_float32(data.get("data"), "data")
    if not np.all(np.isfinite(samples)):
        raise RewApiError("REW-Feld 'data' (Impulsantwort) enthaelt NaN/Inf")
    interval = _require_number(data, "sampleInterval")
    if interval <= 0:
        raise RewApiError("sampleInterval muss positiv sein")
    sample_rate = _require_number(data, "sampleRate") if data.get("sampleRate") is not None else None
    if sample_rate is not None and sample_rate <= 0:
        raise RewApiError("sampleRate muss positiv sein")
    # Zeitbasis: beide Angaben muessen zueinander passen, sonst ist unklar,
    # welche fuer Fensterung und t=0 gilt (Toleranz 1 ppm fuer Float32-Rundung).
    if sample_rate is not None and abs(sample_rate * interval - 1.0) > 1e-6:
        raise RewApiError(
            f"sampleRate ({sample_rate:g} Hz) und sampleInterval ({interval:g} s) passen nicht zusammen"
        )
    return {
        "samples": samples,
        "sample_interval_s": interval,
        "start_time_s": _require_number(data, "startTime"),
        "sample_rate_hz": sample_rate,
        "timing_reference": data.get("timingReference"),
        "unit": data.get("unit"),
    }


def decode_ir_windows(data: Any) -> dict[str, Any]:
    """Dekodiert die `/ir-windows`-Antwort. Nur echte bools werden als Flag
    uebernommen; alles andere wird None (unbelegt)."""
    if not isinstance(data, dict):
        raise RewApiError("IR-Fenster-Antwort ist kein Objekt")
    add_fdw = data.get("addFDW")
    add_mtw = data.get("addMTW")
    return {
        "add_fdw": add_fdw if isinstance(add_fdw, bool) else None,
        "add_mtw": add_mtw if isinstance(add_mtw, bool) else None,
        "raw": dict(data),
    }


def decode_big_endian_float32(raw_bytes: bytes) -> np.ndarray:
    """Dekodiert einen Big-Endian-Float32-Byte-Stream (REW-API-Binaerformat).

    Wirft RewApiError, wenn die Laenge kein Vielfaches von 4 Bytes ist.
    """
    if len(raw_bytes) % 4 != 0:
        raise RewApiError(
            f"Byte-Stream-Laenge {len(raw_bytes)} ist kein Vielfaches von 4 "
            "(kein gueltiger Float32-Stream)"
        )
    return np.frombuffer(raw_bytes, dtype=">f4").astype(np.float64)
