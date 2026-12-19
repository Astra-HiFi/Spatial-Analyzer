"""Schreibgeschuetzter REW-API-Client (GET only).

Spricht die lokale REW-API (Standard: http://localhost:4735) an. Verwendet
ausschliesslich HTTP GET. Es gibt in diesem Modul bewusst KEINE Methode fuer
POST/PUT/DELETE oder fuer REW-Prozesskommandos (z. B. Sweep-Start, Cross-Corr-
Align-Trigger) - siehe docs/SPECIFICATION.md Abschnitt 2 ("REW-API-Sicherheit")
und die Zwischenstand-Doku Abschnitt 6a/10.6 zur bewussten Abgrenzung von
Automatisierungsskripten, die REW-Prozesskommandos auslösen.

Messungen werden ausschliesslich ueber ihre stabile UUID angesprochen, nie
ueber einen veraenderlichen numerischen Index.
"""

from __future__ import annotations

import base64
import re
import binascii
import math
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import requests

DEFAULT_BASE_URL = "http://localhost:4735"
_ALLOWED_METHOD = "GET"


class RewApiError(RuntimeError):
    """Fehler bei der Kommunikation mit der REW-API."""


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


def find_rew_base_url(host: str = "localhost", ports: tuple[int, ...] = CANDIDATE_PORTS,
                      timeout_s: float = 1.0) -> str | None:
    """Sucht die laufende REW-API (nur GET /version). None, wenn keine antwortet.

    Nur lokale Adressen, keine Proxys, keine Weiterleitungen.
    """
    session = local_http_session()
    try:
        for port in ports:
            base = require_local_base_url(f"http://{host}:{port}")
            try:
                response = session.get(f"{base}/version", timeout=timeout_s, allow_redirects=False)
            except requests.RequestException:
                continue
            if response.status_code == 200 and "API" in response.text:
                return base
        return None
    finally:
        session.close()


@dataclass(frozen=True)
class RewMeasurementMeta:
    uuid: str
    title: str
    is_sweep: bool
    raw: dict[str, Any]


class ReadOnlyRewClient:
    """GET-only-Client fuer die REW-API.

    Absichtlich keine Methoden fuer schreibende/prozessauslösende Aufrufe.
    `_request` ist die einzige Stelle, die tatsaechlich Netzwerk-IO macht,
    und ist hart auf HTTP GET beschraenkt.
    """

    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout_s: float = 5.0) -> None:
        self._base_url = require_local_base_url(base_url)
        self._timeout_s = timeout_s
        self._session = local_http_session()

    def _request(self, path: str, *, raw: bool = False) -> Any:
        url = f"{self._base_url}{path}"
        try:
            response = self._session.request(
                method=_ALLOWED_METHOD, url=url, timeout=self._timeout_s, allow_redirects=False
            )
        except requests.RequestException as exc:  # pragma: no cover - Netzwerkfehler
            raise RewApiError(f"GET {url} fehlgeschlagen: {exc}") from exc
        if response.status_code != 200:
            raise RewApiError(f"GET {url} -> HTTP {response.status_code}")
        if raw:
            return response.content
        try:
            return response.json()
        except ValueError as exc:
            raise RewApiError(f"GET {url} lieferte kein gueltiges JSON") from exc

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

    def get_chain_settings(self) -> dict[str, Any]:
        """Messketten-Einstellungen (nur GET) fuer die Provenienz je Messung.

        Schluessel siehe `CHAIN_SETTINGS_PATHS`. Werte sind die Rohantworten
        (Objekt, Text oder Zahl, z. B. `/measure/timing/reference` -> "None",
        `/measure/timing/offset` -> 0.0). Ein nicht abrufbarer Endpunkt ergibt
        `None` - nie einen Default und nie einen Abbruch (ASIO-Pfade liefern
        beim Java-Treiber HTTP 400). Diese Werte stehen NICHT im
        MeasurementSummary und muessen deshalb zum Messzeitpunkt gelesen werden.
        Am echten REW 5.40 Beta 154 (API 0.9.9) belegt, 07.12.2026.
        """
        result: dict[str, Any] = {}
        failed: list[str] = []
        for key, path in CHAIN_SETTINGS_PATHS.items():
            try:
                result[key] = self._request(path)
            except RewApiError:
                result[key] = None
                failed.append(key)
        # Befund #29: None allein unterscheidet nicht zwischen "REW liefert nichts"
        # und "Abruf gescheitert" - die gescheiterten Abrufe stehen hier ausdruecklich.
        result["nicht_abrufbar"] = failed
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
        self._require_uuid(uuid)
        equaliser = self._request(f"/measurements/{uuid}/equaliser")
        filters = self._request(f"/measurements/{uuid}/filters")
        if not isinstance(filters, list):
            raise RewApiError("Filterliste ist keine Liste")
        active = [f for f in filters if isinstance(f, dict) and f.get("type") not in (None, "None")]
        return {"equaliser": equaliser if isinstance(equaliser, dict) else None, "filters": active}

    def get_measurement_meta(self, uuid: str) -> dict[str, Any]:
        self._require_uuid(uuid)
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
        self._require_uuid(uuid)
        data = self._request(f"/measurements/{uuid}/frequency-response?smoothing=None")
        return decode_frequency_response(data)

    def get_ir_windows(self, uuid: str) -> dict[str, Any]:
        """IR-Fenstereinstellungen einer Messung per UUID, dekodiert.

        Format am echten REW 5.40 Beta 135 (API 0.9.8) belegt (29.11.2026):
        `leftWindowType`, `rightWindowType`, `leftWindowWidthms`,
        `rightWindowWidthms`, `refTimems`, `addFDW`, `addMTW`. REW berechnet
        den Frequenzgang aus der so gefensterten IR.

        Rueckgabe: `add_fdw`, `add_mtw` (je bool oder None, wenn nicht als
        bool geliefert) und `raw` (unveraenderte Antwort).
        """
        self._require_uuid(uuid)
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
        self._require_uuid(uuid)
        flag = "true" if normalised else "false"
        data = self._request(f"/measurements/{uuid}/impulse-response?normalised={flag}")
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


def decode_frequency_response(data: Any) -> dict[str, Any]:
    """Dekodiert die `/frequency-response`-Antwort (Format siehe Client)."""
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
    if start <= 0:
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
