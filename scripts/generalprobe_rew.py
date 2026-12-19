"""Generalprobe Messabend (manueller Ablauf = Plan B) gegen echtes REW, ohne Schall. Opus 19.12.2026.

Echter Code: spatial_analyzer.messkampagne.main mit RewWorkspace, Sicherung, Benennen, Verwerfen, Abschluss.
Ersetzt (Mensch): Enter-Eingaben, Fenster-Anordnung, Bildschirm leeren, "in REW messen" = IR-Import an Spatial
vorbei (wie ein Mensch, ohne [SPATIAL]-Praefix). Gekennzeichnete Attrappe: Szenario-Urteil 'gut' entfernt in
sofortpruefung nur die importbedingten Gruende (kein Rauschabstand/Timing-Text bei IR-Importen) und setzt
signalToNoisedB=30; alle REW-Zugriffe bleiben echt.
Aufruf (REW 5.40 b156 laeuft, Sitzung leer, Windows): python scripts/generalprobe_rew.py <szenario>
  Szenarien: normal | eingriff | abbruch | haengt (haelt REW 90 s an). Kein Schall.
  Ergebnis und Berichte im Temp-Ordner spatial-generalprobe;
  REW wird danach geleert und Geraete zurueckgesetzt.
"""

import base64
import builtins
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import numpy as np
import requests

B = "http://127.0.0.1:4735"
SZ = sys.argv[1]
AUS = "Speakers (Realtek(R) Audio)"
EIN = "Microphone Array (Intel® Smart Sound Technology for Digital Microphones)"
HIER = os.path.join(__import__("tempfile").gettempdir(), "spatial-generalprobe")
os.makedirs(HIER, exist_ok=True)
from spatial_analyzer import messkampagne as mk  # noqa: E402

GERAETE = ("/audio/java/output-device", "/audio/java/input-device")
vorher_geraete = {p: requests.get(B + p, timeout=10).json() for p in GERAETE}
vorher_liste = requests.get(B + "/measurements", timeout=10).json()
assert vorher_liste == {}, "REW nicht leer"
log = {"szenario": SZ, "eingaben": [], "aktionen": []}


# Vorbestand des "Menschen": eine eigene Messung vor Start (muss unberuehrt bleiben)
def ir(seed, n=8192):
    rng = np.random.default_rng(seed)
    h = np.zeros(n)
    h[300] = 0.5
    h[301:2300] = 0.05 * rng.standard_normal(1999) * np.exp(-np.arange(1999) / 300)
    return h


def mensch_misst(titel, seed):
    d = base64.b64encode(ir(seed).astype(">f4").tobytes()).decode()
    r = requests.post(
        B + "/import/impulse-response-data",
        json={
            "identifier": titel,
            "startTime": 0.0,
            "sampleRate": 48000,
            "splOffset": 0,
            "applyCal": False,
            "data": d,
        },
        timeout=30,
    )
    log["aktionen"].append(f"mensch misst {titel}: {r.status_code}")


mensch_misst("Meine alte Messung", 99)
time.sleep(1.5)
anwender_uuid = next(iter(requests.get(B + "/measurements").json().values()))["uuid"]


def mensch_eingabe(prompt=""):
    """Mensch drueckt Enter
    bei TUN-Handgriffen stellt er vorher die Geraete in REW ein (wie per Klick)."""
    log["eingaben"].append(prompt)
    if "Fertig?" in prompt:
        for pfad, dev in (("/audio/java/output-device", AUS), ("/audio/java/input-device", EIN)):
            requests.post(B + pfad, json={"device": dev}, timeout=10)
        log["aktionen"].append("mensch stellt Geraete in REW ein")
        time.sleep(0.5)
    return ""


builtins.input = mensch_eingabe
_vb, _wc = mk.vorbereiten, mk.windows_checkliste
mk.vorbereiten = lambda ws, punkte, **kw: _vb(ws, punkte, eingabe=mensch_eingabe, **kw)
mk.windows_checkliste = lambda ws, **kw: _wc(ws, eingabe=mensch_eingabe, **kw)
mk.fenster_anordnen = lambda *a, **k: True
mk.fenster_nach_vorne = lambda *a, **k: None
os.system = lambda cmd: 0

# Drehbuch je Warte-Aufruf: (aktion, urteil)
DREHBUCH = {
    "normal": [
        ("eine", "gut"),
        ("eine", "echt"),
        ("zwei", "echt"),
        ("eine", "gut"),
        ("keine", "echt"),
        ("eine", "gut"),
    ],
    "eingriff": [
        ("eine", "gut"),
        ("eine+umbenennen_pos1", "gut"),
        ("eine+geraet_wechseln", "gut"),
        ("eine", "gut"),
    ],
    "abbruch": [("eine", "gut"), ("strg_c", None)],
    "haengt": [("eine", "gut"), ("haengt", None)],
}[SZ]
schritt = {"i": 0, "urteil": None}
echt_warte, echt_pruefung = mk.warte_auf_messung, mk.sofortpruefung


def suspend(pid, an):
    k = ctypes.windll.kernel32
    nt = ctypes.windll.ntdll
    h = k.OpenProcess(0x0800, False, pid)
    (nt.NtSuspendProcess if an else nt.NtResumeProcess)(h)
    k.CloseHandle(h)


def rew_pid():
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq roomeqwizard.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
    ).stdout
    return int(out.split('","')[1])


def warte(ws, bekannt, **kw):
    aktion, urteil = DREHBUCH[schritt["i"]] if schritt["i"] < len(DREHBUCH) else ("keine", "echt")
    schritt["i"] += 1
    schritt["urteil"] = urteil
    log["aktionen"].append(f"schritt {schritt['i']}: {aktion}")
    if aktion.startswith("eine"):
        mensch_misst(f"Messung {schritt['i']}", schritt["i"])
    if aktion == "zwei":
        mensch_misst(f"Messung {schritt['i']}a", 50 + schritt["i"])
        mensch_misst(f"Messung {schritt['i']}b", 60 + schritt["i"])
    if aktion.endswith("umbenennen_pos1"):
        pos1 = next(
            m for m in requests.get(B + "/measurements").json().values() if "Pos1" in m["title"]
        )
        requests.put(
            B + f"/measurements/{pos1['uuid']}",
            json={"title": "Pos1 von Hand umbenannt"},
            timeout=10,
        )
        log["aktionen"].append("mensch benennt Pos1 um")
    if aktion.endswith("geraet_wechseln"):
        r = requests.post(
            B + "/audio/java/output-device",
            json={"device": "Speakers (JBL Clip 5 von Klaus)"},
            timeout=10,
        )
        log["aktionen"].append(f"mensch wechselt Ausgang: {r.status_code}")
    if aktion == "strg_c":
        raise KeyboardInterrupt
    if aktion == "haengt":
        pid = rew_pid()
        suspend(pid, True)
        log["aktionen"].append(f"REW {pid} angehalten")
        threading.Timer(
            90, lambda: (suspend(pid, False), log["aktionen"].append("REW fortgesetzt"))
        ).start()
    return echt_warte(ws, bekannt, timeout_s=4 if aktion == "keine" else 20, takt_s=0.5)


def pruefung(ws, uuid, punkte, timing_soll="Acoustic", **kw):
    b = echt_pruefung(ws, uuid, punkte, timing_soll, **kw)
    log["aktionen"].append(f"sofortpruefung echt: {b.urteil} {b.gruende}")
    if schritt["urteil"] == "gut":
        rest = [g for g in b.gruende if "Rauschabstand" not in g and "Timing-Referenz" not in g]
        b.gruende, b.urteil = rest, "gut" if not rest else "wiederholen"
        b.werte["signalToNoisedB"] = 30.0
    return b


mk.warte_auf_messung = warte
mk.sofortpruefung = pruefung
t0 = time.time()
try:
    code = mk.main(
        [
            "--ausgang",
            AUS,
            "--eingang",
            EIN,
            "--positionen",
            "3",
            "--schutz-db",
            "85",
            "--messgrenze-db",
            "110",
            "--rew-warten",
            "5",
            "--berichtordner",
            HIER,
        ]
    )
except SystemExit as x:
    code = x.code
log["exitcode"] = code
log["dauer_s"] = round(time.time() - t0, 1)
time.sleep(1)
nach: dict = {}
for _ in range(120):  # bei 'haengt' auf Fortsetzung warten
    try:
        nach = requests.get(B + "/measurements", timeout=3).json()
        break
    except requests.RequestException:
        time.sleep(1)
log["rew_danach"] = {m["uuid"]: m["title"] for m in nach.values()}
log["anwender_unveraendert"] = nach and any(
    m["uuid"] == anwender_uuid and m["title"] == "Meine alte Messung" for m in nach.values()
)
log["geraete_danach"] = {p: requests.get(B + p, timeout=10).json() for p in GERAETE}
log["geraete_zurueck"] = log["geraete_danach"] == vorher_geraete
print("\n=== GENERALPROBE", SZ, "===")
print(json.dumps(log, indent=1, ensure_ascii=False))
json.dump(
    log,
    open(os.path.join(HIER, f"gp_{SZ}.json"), "w", encoding="utf8"),
    indent=1,
    ensure_ascii=False,
)
# Testinstanz in Ausgangszustand bringen
for p, v in vorher_geraete.items():
    if log["geraete_danach"][p] != v:
        requests.post(B + p, json=v, timeout=10)
for m in nach.values():
    requests.delete(B + f"/measurements/{m['uuid']}", timeout=10)
