"""Eng begrenzter REW-Schreibzugriff: nur Name und Notes EINER Messung.

Einzige Ausnahme von der GET-only-Regel (docs/SPECIFICATION.md Abschnitt 2,
AGENTS.md Regel 2), auf Nutzerwunsch vom 05.12.2026: alle Messdaten sollen
direkt an der Messung in REW stehen, damit sie in der gespeicherten `.mdat`
erhalten bleiben und spaeter zuordenbar sind.

Grenzen (hart im Code, nicht nur Konvention):
- genau ein HTTP-Verb `PUT`, genau ein Pfad `/measurements/<uuid>`;
- Nutzdaten ausschliesslich `{"title": ..., "notes": ...}`
  (REW-API: "A measurement's name and/or notes can be changed by a PUT at the
  /measurements/:id endpoint");
- Adressierung nur ueber die UUID, nie ueber einen Index;
- keine Sweeps, keine Prozesskommandos, kein Speichern, kein Loeschen.

Nach dem Schreiben wird die Messung per GET zurueckgelesen und Name/Notes
verglichen. Nur ein bestaetigter Rueckleswert gilt als Erfolg.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from spatial_analyzer.rew_client import (
    DEFAULT_BASE_URL,
    ReadOnlyRewClient,
    RewApiError,
    _Level,
    _Release,
    _send,
    require_local_base_url,
)
from spatial_analyzer.rew_sperre import Schreibsperre

_WRITE_METHOD = "PUT"
_ALLOWED_KEYS = frozenset({"title", "notes"})


@dataclass(frozen=True)
class RewWriteResult:
    ok: bool
    message: str

    def status_text(self) -> str:
        return "ok" if self.ok else f"fehler: {self.message}"


class RewNotesWriter:
    """Setzt Name und Notes einer Messung, prueft per Rueckleseabgleich."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout_s: float = 5.0,
        reader: ReadOnlyRewClient | None = None,
        session: Any = None,
    ) -> None:
        self._base_url = require_local_base_url(base_url)
        self._timeout_s = timeout_s
        self._reader = reader if reader is not None else ReadOnlyRewClient(base_url, timeout_s)
        # Kein zweiter Transport: Bestand, PUT und Ruecklesen muessen dieselbe Instanz sehen.
        if reader is None and session is not None:
            self._reader._session = session
        self._session = self._reader._session
        if session is not None and session is not self._session:
            raise RewApiError("Getrennte Sessions fuer Bestand und Notes sind gesperrt")
        self._sperre = Schreibsperre()
        self._before: set[str] | None = None
        self._active_release: _Release | None = None
        if isinstance(self._reader, ReadOnlyRewClient) and self._reader._base_url != self._base_url:
            raise RewApiError("Notes und Bestandspruefung erfordern dieselbe REW-Instanz")

    def begin_step(self) -> None:
        """Einmalige Notes-Ausnahme nur fuer genau eine neue Messung."""
        self._before = None
        if self._reader._session is not self._session:
            raise RewApiError("Session vor Bestandspruefung gewechselt")
        self._before = self._reader.measurement_ids()

    def _sichere(self, ids: set[str]) -> None:
        """Dieselbe lokale Sitzung und bereits gehaltene Sperre wie beim PUT."""
        from .rew_client import _WorkspaceHttp
        from .rew_workspace import RewStepError, RewWorkspace
        from .tool_profile import ToolProfileError

        transport = _WorkspaceHttp(self._base_url, self._timeout_s)
        transport.session = self._session
        ws = RewWorkspace(transport)
        ws._sperre = self._sperre
        try:
            ws._start()
            self.version = ws.version
            ws._erlaube_kennung("path:PUT /measurements/{id}")
            if set(ws._originale) != ids:
                raise RewApiError("Bestand vor Notes-Sicherung geaendert")
            self.letzte_sicherung = ws.sichern()
            if self._reader.measurement_ids() != ids:
                raise RewApiError("Bestand nach Notes-Sicherung geaendert")
        except (RewStepError, ToolProfileError) as exc:
            raise RewApiError(str(exc)) from exc

    def _put(self, uuid: str, payload: dict[str, str]) -> None:
        ReadOnlyRewClient._require_uuid(uuid)
        if set(payload) - _ALLOWED_KEYS or not payload:
            raise ValueError(f"nur {sorted(_ALLOWED_KEYS)} erlaubt, erhalten: {sorted(payload)}")
        self._sperre.pruefe()
        before, self._before = self._before, None
        if (before is None or self._reader._session is not self._session or uuid in before
                or self._reader.measurement_ids() != before | {uuid}):
            raise RewApiError("Keine eindeutige neue Messung fuer Notes")
        self._sichere(before | {uuid})
        self._active_release = _Release(_Level.S1, uuid, notes=True, issuer=self)
        try:
            response = _send(self._session, self._base_url, self._timeout_s, _WRITE_METHOD,
                             f"/measurements/{uuid}", payload, self._active_release)
        finally:
            self._active_release = None
        if not 200 <= response.status_code < 300:
            raise RewApiError(f"PUT {uuid} -> HTTP {response.status_code}: {response.text[:200]}")

    def write_title_and_notes(self, uuid: str, title: str, notes: str) -> RewWriteResult:
        try:
            with self._sperre:
                self._put(uuid, {"title": title, "notes": notes})
                meta = self._reader.get_measurement_meta(uuid)
        except (RewApiError, ValueError) as exc:
            return RewWriteResult(False, str(exc))
        got_title = str(meta.get("title", ""))
        got_notes = str(meta.get("notes", ""))
        if got_title != title:
            return RewWriteResult(False, f"Name in REW ist {got_title!r}, erwartet {title!r}")
        if _norm(got_notes) != _norm(notes):
            return RewWriteResult(False, "Notes in REW weichen vom gesendeten Text ab")
        return RewWriteResult(True, "Name und Notes in REW gesetzt und zurueckgelesen")


def _norm(text: str) -> str:
    # REW kann Zeilenenden umwandeln; Inhalt muss gleich sein.
    return text.replace("\r\n", "\n").strip()
