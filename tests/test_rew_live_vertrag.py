"""M3: Live-Vertragstest gegen ein laufendes REW (Regel E2, docs/REW_KONVENTIONEN.md).

Prüft die Annahmen, die Attrappen und Code über REW treffen, am echten Programm.
Läuft nur mit `SPATIAL_REW_LIVE=<basis-url>` (z. B. http://127.0.0.1:4735), sonst übersprungen
(CI). Aufruf: `SPATIAL_REW_LIVE=http://127.0.0.1:4735 pytest -m live -q`.

Schreibt nur über `RewWorkspace`: synthetische IRs und ihr RMS-Mittel mit Präfix `[SPATIAL …]`, danach gelöscht.
Kein Ton, keine Anwendermessung wird geändert. Pflicht bei jedem REW-Update und vor dem Merge
eines PRs, der einen REW-Weg ändert; Ergebnis als Live-Beleg mit REW-Version und Commit festhalten.
"""

from __future__ import annotations

import json
import os
from importlib import resources

import numpy as np
import pytest
import requests

pytestmark = pytest.mark.live

BASIS = os.environ.get("SPATIAL_REW_LIVE", "")
if not BASIS:
    pytest.skip("SPATIAL_REW_LIVE nicht gesetzt (Live-Vertragstest nur am laufenden REW)",
                allow_module_level=True)

from spatial_analyzer.rew_client import ReadOnlyRewClient, RewOhneIR  # noqa: E402
from spatial_analyzer.rew_schnittstelle import BEFEHLSLISTEN, pruefe_stand  # noqa: E402
from spatial_analyzer.rew_workspace import RewWorkspace, http_transport  # noqa: E402
from spatial_analyzer.tool_profile import profil_fuer_version  # noqa: E402



FS = 48000
N = 8192
PK = 300
NFFT = 131072  # REW-FFT-Länge (belegt b156, fr_gegen_fft)
VERSATZ_DB = -3.0103  # konstanter Pegelversatz FR gegen FFT (belegt b156)


def _ir() -> np.ndarray:
    rng = np.random.default_rng(20261219)
    h = np.zeros(N)
    h[PK] = 0.5
    h[PK + 1:PK + 2000] = 0.05 * rng.standard_normal(1999) * np.exp(-np.arange(1999) / 300)
    return h


@pytest.fixture(scope="module")
def client(request) -> ReadOnlyRewClient:
    # Vor jedem Netzzugriff: ohne `-m live` bleibt die Netzsperre aktiv (conftest.live_modus).
    if request.config.getoption("markexpr") != "live":
        pytest.skip("Live-Vertragstest nur mit `-m live`")
    return ReadOnlyRewClient(BASIS, timeout_s=30.0)


@pytest.fixture(scope="module")
def version(client: ReadOnlyRewClient) -> str:
    return client.get_version()


@pytest.fixture(scope="module")
def import_ergebnis(client: ReadOnlyRewClient):
    """Eine Import-Runde: IR, Fenster und FR der eigenen Messung, dann Aufräumen prüfen."""
    h = _ir()
    vorher = {m.uuid for m in client.list_measurements()}
    with RewWorkspace(http_transport(BASIS), lauf="live-vertrag") as ws:
        uuid = ws.import_ir("vertrag", h, FS)
        ir_roh = client._request(f"/measurements/{uuid}/impulse-response?normalised=false")
        ir = client.get_impulse_response(uuid, normalised=False)
        fenster = client.get_ir_windows(uuid)["raw"]
        fr = client.get_frequency_response(uuid)
    nachher = {m.uuid for m in client.list_measurements()}
    return {"h": h, "ir_roh": ir_roh, "ir": ir, "fenster": fenster, "fr": fr,
            "vorher": vorher, "nachher": nachher}


def test_profil_fuer_laufende_version(version: str) -> None:
    assert profil_fuer_version(version).version == version


def test_schnittstellenstand_unveraendert(client: ReadOnlyRewClient, version: str) -> None:
    staende = [json.loads(e.read_text(encoding="utf-8"))
               for e in resources.files("spatial_analyzer.tool_profiles").iterdir()
               if e.name.endswith("_schnittstelle.json")]
    stand = next((s for s in staende if s["version"] == version), None)
    assert stand is not None, f"kein Schnittstellenstand für {version}"
    # doc.json ist bewusst nicht für den Client freigegeben: hier nur lesend direkt holen.
    spec = requests.get(f"{BASIS}/doc.json", timeout=30, allow_redirects=False).json()
    listen = {p: client._request(p) for p in BEFEHLSLISTEN}
    ergebnis = pruefe_stand(spec, version, stand, listen)
    assert ergebnis["ok"], ergebnis


def test_ir_einheit_percent_bitgenau(import_ergebnis) -> None:
    assert import_ergebnis["ir_roh"]["unit"] == "percent"
    erwartet = (import_ergebnis["h"].astype(np.float32) * np.float32(100)).astype(np.float32)
    zurueck = np.asarray(import_ergebnis["ir"]["samples"], dtype=np.float32)
    assert zurueck.size == N
    assert np.array_equal(zurueck, erwartet)


def test_fenster_rechte_breite_gekappt(import_ergebnis) -> None:
    f = import_ergebnis["fenster"]
    assert f["leftWindowType"] == "Rectangular" and f["rightWindowType"] == "Rectangular"
    grenze_ms = (N - 1 - PK) / FS * 1000
    assert abs(f["rightWindowWidthms"] - grenze_ms) <= 1000 / FS
    assert f["addFDW"] is False and f["addMTW"] is False


def test_fr_ungeglaettet_gleich_fft(import_ergebnis) -> None:
    fr = import_ergebnis["fr"]
    assert fr["smoothing"] == "None"
    f = np.asarray(fr["freq_hz"])
    assert np.allclose(np.diff(f), FS / NFFT, rtol=1e-5)  # REW liefert float32
    spek = np.fft.rfft(import_ergebnis["h"], NFFT)
    k = np.rint(f / (FS / NFFT)).astype(int)
    soll = 20 * np.log10(np.abs(spek[k])) + VERSATZ_DB
    band = (f >= 20) & (f <= 20000)
    abw = np.abs(np.asarray(fr["spl_db"])[band] - soll[band])
    assert np.percentile(abw, 95) < 1e-3, float(np.percentile(abw, 95))


def test_aufraeumen_vollstaendig(import_ergebnis) -> None:
    assert import_ergebnis["nachher"] == import_ergebnis["vorher"]


def test_rms_mittel_ohne_ir(client: ReadOnlyRewClient) -> None:
    """b156, rew_rohdaten_b156_20261219.json → rms_average.ohne_ir."""
    vorher = {m.uuid for m in client.list_measurements()}
    transport = http_transport(BASIS)
    with RewWorkspace(transport, lauf="live-rms") as ws:
        h = _ir()
        a = ws.import_ir("A", h, FS)
        b = ws.import_ir("B", h * 0.5, FS)
        mittel = ws.prozess([a, b], "RMS average")
        for endpoint in ("impulse-response?normalised=false", "ir-windows"):
            assert transport("GET", f"/measurements/{a}/{endpoint}")
            with pytest.raises(RewOhneIR):
                transport("GET", f"/measurements/{mittel}/{endpoint}")
        assert len(client.get_frequency_response(mittel)["spl_db"]) > 0
    assert {m.uuid for m in client.list_measurements()} == vorher
