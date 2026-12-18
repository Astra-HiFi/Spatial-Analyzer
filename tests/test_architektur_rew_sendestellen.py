"""Architekturtest (#233, Gateway-Bauvoraussetzung 3): keine neue REW-Sendestelle ohne Pruefung.

Zugriffsinventur 17.12.2026 (Astra), auf main bestaetigt 18.12.2026 (Opus): genau fuenf Stellen
senden HTTP an REW. Jede neue Stelle muss bewusst hier eingetragen werden, damit eine spaetere
zentrale Entscheidung (Gateway) nicht umgangen werden kann. Netzwerkbibliotheken duerfen nur in
den gelisteten Modulen importiert werden.

Erkannt werden (statische AST-Pruefung):
- Importe von Netzwerkbibliotheken, auch als ``from urllib import request`` oder ``import urllib``.
- Direkte Sender wie ``urlopen``/``create_connection``/``HTTPConnection``, auch ueber Modulpfade.
- HTTP-Methoden auf Session-Objekten, unabhaengig vom Variablennamen: Ergebnisse von
  ``local_http_session()``, ``requests.Session()`` usw. (auch unter Import-Alias) werden je Datei
  verfolgt, ebenso ``with ... as s`` und Attribute wie ``self._session``.

Grenzen (bewusst, Gegenkontrolle Astra PR #237): Nicht erkannt werden dynamische Zugriffe
(``getattr(s, "get")``, ``importlib``/``__import__``, ``eval``), Session-Objekte, die als Parameter
oder Rueckgabewert anderer Funktionen in eine Datei gelangen, und Sendewege ausserhalb von
``spatial_analyzer/`` (Skripte, Tests). Der Test ist ein Stolperdraht fuer versehentliche neue
Sendestellen, kein Sicherheitsnachweis gegen absichtliche Umgehung. Die Freigabe der Sendewege
bleibt beim Gateway (#233).
"""
import ast
from pathlib import Path

PAKET = Path(__file__).resolve().parents[1] / "spatial_analyzer"
HTTP_METHODEN = {"request", "get", "put", "post", "delete", "patch", "head", "options", "send"}
NETZ_MODULE = {"requests", "urllib.request", "http.client", "socket", "httpx", "aiohttp", "urllib3"}
# Ganze Pakete, deren blosser Import schon auf Netzzugriff hindeutet (urllib.parse bleibt erlaubt).
NETZ_PAKETE_MIT_UNTERMODUL = {"urllib": {"request"}, "http": {"client"}}
SESSION_FABRIKEN = {"local_http_session", "Session", "Client", "AsyncClient", "ClientSession", "PoolManager"}
DIREKTE_SENDER = {"urlopen", "create_connection", "HTTPConnection", "HTTPSConnection"}
NETZ_WURZELN = {"requests", "httpx", "urllib3", "aiohttp"}

# (Datei relativ zum Paket, umschliessende Funktion) -> erlaubte Anzahl Sendeaufrufe
ERLAUBTE_SENDESTELLEN = {
    ("rew_client.py", "find_rew_base_url"): 1,
    ("rew_client.py", "_request"): 1,
    ("rew_notes_writer.py", "_put"): 1,
    ("rew_workspace.py", "call"): 1,  # innere Funktion von http_transport
    ("messkampagne.py", "rew_erreichbar"): 1,
}
ERLAUBTE_NETZ_IMPORTE = {"rew_client.py", "rew_notes_writer.py"}


def _letztes(node: ast.AST) -> str:
    """Letzter Namensteil eines Ausdrucks: ``a.b.c`` -> ``c``, ``f()`` -> ``f``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _letztes(node.func)
    return ""


def _wurzel(node: ast.AST) -> str:
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.value if isinstance(node, ast.Attribute) else node.func
    return node.id if isinstance(node, ast.Name) else ""


class _Kontext:
    """Je Datei: Aliase der Session-Fabriken und Direktsender, verfolgte Session-Namen."""

    def __init__(self, baum: ast.AST) -> None:
        self.fabriken = set(SESSION_FABRIKEN)
        self.sender = set(DIREKTE_SENDER)
        self.netz_aliase = set(NETZ_WURZELN)
        for k in ast.walk(baum):
            if isinstance(k, ast.ImportFrom):
                for a in k.names:
                    if a.name in SESSION_FABRIKEN:
                        self.fabriken.add(a.asname or a.name)
                    if a.name in DIREKTE_SENDER:
                        self.sender.add(a.asname or a.name)
                    if f"{k.module}.{a.name}" in NETZ_MODULE or a.name in NETZ_WURZELN:
                        self.netz_aliase.add(a.asname or a.name)
            elif isinstance(k, ast.Import):
                for a in k.names:
                    if a.name.split(".")[0] in NETZ_WURZELN | {"urllib", "http", "socket"}:
                        self.netz_aliase.add(a.asname or a.name.split(".")[0])
        self.sessions: set[str] = set()
        for k in ast.walk(baum):
            if isinstance(k, (ast.Assign, ast.AnnAssign)) and k.value is not None and self._ist_fabrik(k.value):
                ziele = k.targets if isinstance(k, ast.Assign) else [k.target]
                self.sessions.update(_letztes(z) for z in ziele)
            elif isinstance(k, ast.withitem) and k.optional_vars is not None and self._ist_fabrik(k.context_expr):
                self.sessions.add(_letztes(k.optional_vars))
        self.sessions.discard("")

    def _ist_fabrik(self, ausdruck: ast.AST) -> bool:
        return isinstance(ausdruck, ast.Call) and _letztes(ausdruck.func) in self.fabriken

    def ist_sendeaufruf(self, call: ast.Call) -> bool:
        if _letztes(call.func) in self.sender:
            return True
        if not isinstance(call.func, ast.Attribute) or call.func.attr not in HTTP_METHODEN:
            return False
        ziel = call.func.value
        return (
            self._ist_fabrik(ziel)
            or _letztes(ziel) in self.sessions
            or "session" in _letztes(ziel).lower()
            or _wurzel(ziel) in self.netz_aliase and isinstance(ziel, ast.Name)
        )


def _sendestellen_in(baum: ast.AST, rel: str, funde: dict[tuple[str, str], int]) -> None:
    kontext = _Kontext(baum)

    def besuche(knoten: ast.AST, funktion: str | None) -> None:
        for kind in ast.iter_child_nodes(knoten):
            if isinstance(kind, (ast.FunctionDef, ast.AsyncFunctionDef)):
                besuche(kind, kind.name)
                continue
            if isinstance(kind, ast.Call) and kontext.ist_sendeaufruf(kind):
                schluessel = (rel, funktion or "<modul>")
                funde[schluessel] = funde.get(schluessel, 0) + 1
            besuche(kind, funktion)

    besuche(baum, None)


def _sendestellen():
    """Sendeaufrufe je innerster umschliessender Funktion zaehlen."""
    funde: dict[tuple[str, str], int] = {}
    for datei in sorted(PAKET.rglob("*.py")):
        rel = datei.relative_to(PAKET).as_posix()
        _sendestellen_in(ast.parse(datei.read_text(encoding="utf-8"), filename=str(datei)), rel, funde)
    return funde


def _netz_importe(baum: ast.AST) -> list[tuple[str, int]]:
    treffer = []
    for knoten in ast.walk(baum):
        namen = []
        if isinstance(knoten, ast.Import):
            namen = [a.name for a in knoten.names]
        elif isinstance(knoten, ast.ImportFrom) and knoten.module and not knoten.level:
            namen = [knoten.module] + [f"{knoten.module}.{a.name}" for a in knoten.names]
        for n in namen:
            paket, _, rest = n.partition(".")
            netz = any(n == m or n.startswith(m + ".") for m in NETZ_MODULE)
            # "import urllib" / "import http" ohne Untermodul: Zugriff auf .request/.client moeglich.
            netz = netz or (paket in NETZ_PAKETE_MIT_UNTERMODUL and not rest and isinstance(knoten, ast.Import))
            if netz:
                treffer.append((n, knoten.lineno))
    return treffer


def test_nur_bekannte_rew_sendestellen():
    gefunden = _sendestellen()
    unbekannt = {k: n for k, n in gefunden.items() if k not in ERLAUBTE_SENDESTELLEN}
    assert not unbekannt, (
        f"Neue HTTP-Sendestelle(n) {unbekannt}. Nur ueber die bestehenden Transporte senden "
        "oder bewusst in ERLAUBTE_SENDESTELLEN eintragen (Pruefung durch Projektleiter, #233)."
    )
    zu_viele = {k: n for k, n in gefunden.items() if n > ERLAUBTE_SENDESTELLEN.get(k, 0)}
    assert not zu_viele, f"Mehr Sendeaufrufe als erlaubt: {zu_viele}"


def test_erlaubte_stellen_existieren_noch():
    """Veraltete Eintraege fallen auf, damit die Liste nicht still waechst."""
    gefunden = _sendestellen()
    fehlend = [k for k in ERLAUBTE_SENDESTELLEN if k not in gefunden]
    assert not fehlend, f"Eintrag ohne Sendestelle, Liste bereinigen: {fehlend}"


def test_netzwerkbibliotheken_nur_in_transportmodulen():
    verstoesse = []
    for datei in sorted(PAKET.rglob("*.py")):
        rel = datei.relative_to(PAKET).as_posix()
        if rel in ERLAUBTE_NETZ_IMPORTE:
            continue
        verstoesse += [(rel, n, z) for n, z in _netz_importe(ast.parse(datei.read_text(encoding="utf-8")))]
    assert not verstoesse, f"Netzwerkbibliothek ausserhalb der Transportmodule: {verstoesse}"


def _stellen(code: str) -> dict[tuple[str, str], int]:
    funde: dict[tuple[str, str], int] = {}
    _sendestellen_in(ast.parse(code), "attrappe.py", funde)
    return funde


def test_erkennung_ist_trennscharf():
    """Attrappen: neue Sendewege muessen erkannt werden, normale dict.get()-Aufrufe nicht."""
    assert _stellen("import requests\ndef f():\n    requests.post('http://127.0.0.1:4735/x')")
    assert _stellen("def f(url):\n    local_http_session().put(url, json={})")
    assert _stellen("class C:\n    def f(self, url):\n        self._session.delete(url)")
    assert not _stellen("def f(data, chain):\n    data.get('x')\n    chain.get('sweep')\n    {}.get(1)")


def test_gegenproben_astra_pr237():
    """Beide Attrappen aus Astras Gegenkontrolle (PR #237) muessen anschlagen."""
    # 1. urllib ueber "from urllib import request": Import und Aufruf.
    code1 = "from urllib import request\ndef hole(url):\n    return request.urlopen(url)"
    assert _netz_importe(ast.parse(code1)) == [("urllib.request", 1)]
    assert _stellen(code1) == {("attrappe.py", "hole"): 1}
    # 2. Session unter beliebigem Namen, auch unter Import-Alias.
    code2 = "def f(url):\n    client = local_http_session()\n    return client.get(url)"
    assert _stellen(code2) == {("attrappe.py", "f"): 1}
    code3 = (
        "from .rew_client import local_http_session as lhs\n"
        "def f(url):\n    with lhs() as c:\n        c.post(url)"
    )
    assert _stellen(code3) == {("attrappe.py", "f"): 1}


def test_weitere_netzwege_werden_erkannt():
    assert _netz_importe(ast.parse("import urllib\n"))
    assert _netz_importe(ast.parse("import urllib.request as u\n"))
    assert _netz_importe(ast.parse("from http import client\n"))
    assert not _netz_importe(ast.parse("from urllib.parse import urlparse\nimport urllib.parse\n"))
    assert _stellen("from urllib.request import urlopen as u\ndef f(x):\n    u(x)")
    assert _stellen("import urllib.request\ndef f(x):\n    urllib.request.urlopen(x)")
    assert _stellen("import socket\ndef f():\n    socket.create_connection(('127.0.0.1', 4735))")
    assert _stellen("import httpx\ndef f(u):\n    httpx.get(u)")
    assert _stellen("import requests\ndef f(u):\n    s = requests.Session()\n    s.get(u)")
