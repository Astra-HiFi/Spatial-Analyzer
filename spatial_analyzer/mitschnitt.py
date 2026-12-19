"""Paralleler Mitschnitt des Messmikrofons je Sweep (A-Paket, todo 19.12.2026).

Spezifikation: docs/SPECIFICATION.md Abschnitt 3.H (Werkzeuge neben REW, nur lesend).

Zweck: Astra soll waehrend des Sweeps entscheiden, ob er sauber ist (Stoergeraeusche,
Clipping, Aussetzer). REW gibt die Rohaufnahme nicht heraus; daher liest Spatial das
Mikrofon parallel mit (Windows shared mode, belegt 19.12. mit REW-RTA + Laptop-Mikro).

- Stuecke fester Laenge (`stueck_s`) gehen sofort an `bei_stueck` (Live-Urteil).
- Die ganze Aufnahme wird als WAV (PCM 24 Bit) mit SHA-256 und Metadaten gespeichert.
- Aussetzer IM MITSCHNITT (Ueberlauf des Eingangspuffers) werden je Stueck getrennt
  gekennzeichnet: Sie sind kein akustischer Befund und duerfen nie als Stoerung der
  Messung gewertet werden (umgekehrt: ein Stueck mit Ueberlauf ist nicht beurteilbar).
- Der Mitschnitt veraendert REW nicht. Bedingung: REW-Eingang nicht exklusiv ('EXCL:').

`sounddevice` ist optional (nur am Messrechner noetig); Tests nutzen eine Ersatzquelle.
"""

from __future__ import annotations

import hashlib
import json
import math
import queue
import threading
import wave
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import numpy as np

ABTASTRATE_HZ = 48000


@dataclass(frozen=True)
class Stueck:
    """Ein Live-Stueck des Mitschnitts."""

    index: int
    start_s: float
    samples: np.ndarray  # float32, mono, -1..1
    ueberlauf: bool  # Eingangspuffer uebergelaufen -> Stueck nicht beurteilbar
    spitze: float  # Betrag der groessten Probe (Clipping-Hinweis, kein Urteil)


@dataclass
class Ergebnis:
    """Metadaten des gespeicherten Mitschnitts."""

    datei: str
    sha256: str
    abtastrate_hz: int
    dauer_s: float
    geraet: str
    start_utc: str
    stuecke: list[dict[str, Any]] = field(default_factory=list)
    ueberlauf_gesamt: int = 0
    # Fehler des Live-Empfaengers (je Stueck) und ob er alle Stuecke rechtzeitig erhielt.
    # Ein nicht zugestelltes oder fehlerhaft verarbeitetes Stueck hat kein Live-Urteil.
    empfaenger_fehler: list[str] = field(default_factory=list)
    empfaenger_vollstaendig: bool = True
    quelle_fehler: str | None = None


class Quelle(Protocol):
    """Eingabestrom: ruft `rueckruf(block, ueberlauf)` je Block auf (float32, mono)."""

    def start(self, rueckruf: Callable[[np.ndarray, bool], None]) -> None: ...

    def stop(self) -> None: ...

    @property
    def name(self) -> str: ...


class SounddeviceQuelle:
    """Mikrofon ueber sounddevice im Shared-Modus (kein exklusiver Zugriff)."""

    def __init__(self, geraet: int | str | None = None, abtastrate_hz: int = ABTASTRATE_HZ,
                 blockgroesse: int = 1024) -> None:
        import sounddevice as sd  # pyright: ignore[reportMissingImports]  # optional, nur am Messrechner

        self._sd = sd
        self._geraet = geraet
        self._rate = abtastrate_hz
        self._block = blockgroesse
        self._strom: Any = None
        info = sd.query_devices(geraet, "input")
        self._name = f"{info['name']} ({sd.query_hostapis(info['hostapi'])['name']})"

    @property
    def name(self) -> str:
        return self._name

    def start(self, rueckruf: Callable[[np.ndarray, bool], None]) -> None:
        def cb(indata: np.ndarray, frames: int, time: Any, status: Any) -> None:  # noqa: ARG001
            rueckruf(indata[:, 0].copy(), bool(status.input_overflow))

        self._strom = self._sd.InputStream(device=self._geraet, channels=1, samplerate=self._rate,
                                           blocksize=self._block, dtype="float32", callback=cb)
        self._strom.start()

    def stop(self) -> None:
        if self._strom is not None:
            self._strom.stop()
            self._strom.close()
            self._strom = None


def _schreibe_wav24(pfad: Path, x: np.ndarray, rate: int) -> None:
    ganz = np.round(np.clip(x, -1.0, 1.0 - 2.0**-23) * 2.0**23).astype("<i4")
    roh = ganz.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    with pfad.open("xb") as datei, wave.open(datei, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(3)
        w.setframerate(rate)
        w.writeframes(roh)


def lies_wav24(pfad: Path) -> tuple[np.ndarray, int]:
    """Gegenstueck zu `_schreibe_wav24` (fuer Tests und Auswertung)."""
    with wave.open(str(pfad), "rb") as w:
        if w.getsampwidth() != 3 or w.getnchannels() != 1:
            raise ValueError("erwartet mono PCM 24 Bit")
        rate = w.getframerate()
        roh = np.frombuffer(w.readframes(w.getnframes()), dtype=np.uint8).reshape(-1, 3)
    ganz = np.zeros((roh.shape[0], 4), dtype=np.uint8)
    ganz[:, :3] = roh
    ganz[:, 3] = np.where(roh[:, 2] & 0x80, 0xFF, 0x00)
    return ganz.view("<i4").ravel().astype(np.float64) / 2.0**23, rate


class Mitschnitt:
    """Mitschnitt eines Sweeps in Stuecken; als Kontextmanager verwenden."""

    def __init__(self, quelle: Quelle, ziel: Path, kennung: str, *, stueck_s: float = 1.0,
                 abtastrate_hz: int = ABTASTRATE_HZ,
                 bei_stueck: Callable[[Stueck], None] | None = None,
                 empfaenger_frist_s: float = 10.0) -> None:
        if not math.isfinite(stueck_s) or stueck_s <= 0:
            raise ValueError("stueck_s muss positiv und endlich sein")
        if int(round(stueck_s * abtastrate_hz)) < 1:
            raise ValueError("stueck_s ergibt weniger als ein Sample je Stueck")
        if not math.isfinite(empfaenger_frist_s) or empfaenger_frist_s < 0:
            raise ValueError("empfaenger_frist_s muss endlich und nicht negativ sein")
        if not kennung or any(c in kennung for c in '\\/:*?"<>|'):
            raise ValueError(f"ungueltige Kennung {kennung!r}")
        self._quelle = quelle
        self._ziel = Path(ziel)
        self._kennung = kennung
        self._reservierung = self._ziel / f"{kennung}.lock"
        self._rate = abtastrate_hz
        self._n = int(round(stueck_s * abtastrate_hz))
        self._bei_stueck = bei_stueck
        self._frist_s = empfaenger_frist_s
        self._sperre = threading.Lock()
        self._puffer: list[np.ndarray] = []
        self._offen = np.zeros(0, dtype=np.float32)
        self._offen_ueberlauf = False
        self._stuecke: list[dict[str, Any]] = []
        self._ueberlauf = 0
        self._start_utc = ""
        self._schlange: queue.Queue[Stueck | None] = queue.Queue()
        self._arbeiter: threading.Thread | None = None
        self.fehler_rueckruf: list[str] = []
        self.ergebnis: Ergebnis | None = None

    def _block(self, block: np.ndarray, ueberlauf: bool) -> None:
        with self._sperre:
            self._puffer.append(block.astype(np.float32, copy=False))
            if ueberlauf:
                self._ueberlauf += 1
                self._offen_ueberlauf = True
            self._offen = np.concatenate([self._offen, block.astype(np.float32, copy=False)])
            fertig = []
            while self._offen.size >= self._n:
                fertig.append((self._offen[: self._n].copy(), self._offen_ueberlauf))
                self._offen = self._offen[self._n:]
                self._offen_ueberlauf = False
        for samples, ue in fertig:
            self._melde(samples, ue)

    def _melde(self, samples: np.ndarray, ueberlauf: bool) -> None:
        i = len(self._stuecke)
        st = Stueck(i, i * self._n / self._rate, samples, ueberlauf, float(np.max(np.abs(samples))) if samples.size else 0.0)
        self._stuecke.append({"index": i, "start_s": st.start_s, "dauer_s": samples.size / self._rate,
                              "ueberlauf": ueberlauf, "spitze": st.spitze})
        # Nie im Audio-Callback weiterreichen: ein langsamer Empfaenger (Netz) liesse
        # sonst den Eingangspuffer ueberlaufen und erzeugte selbst Aussetzer.
        self._schlange.put(st)

    def _arbeite(self) -> None:
        while (st := self._schlange.get()) is not None:
            if self._bei_stueck is None:
                continue
            try:
                self._bei_stueck(st)
            except Exception as x:  # noqa: BLE001 - Empfaengerfehler beendet den Mitschnitt nicht
                self.fehler_rueckruf.append(f"Stueck {st.index}: {type(x).__name__}: {x}")

    def _dateien(self) -> tuple[Path, Path]:
        return self._ziel / f"{self._kennung}.wav", self._ziel / f"{self._kennung}.json"

    def _beende_arbeiter(self) -> bool:
        """Arbeiter beenden; False, wenn der Empfaenger die Frist ueberschreitet."""
        self._schlange.put(None)
        if self._arbeiter is None:
            return True
        self._arbeiter.join(self._frist_s)
        return not self._arbeiter.is_alive()

    def __enter__(self) -> Mitschnitt:
        self._ziel.mkdir(parents=True, exist_ok=True)
        # mkdir reserviert die Kennung auch gegen einen zweiten Prozess.
        # Erst nach erfolgreichem mkdir darf dieser Aufruf sie wieder freigeben.
        try:
            self._reservierung.mkdir()
        except FileExistsError as exc:
            # Laeuft parallel ein Mitschnitt mit dieser Kennung, oder ist ein frueherer Lauf abgestuerzt?
            # Beides wird nie automatisch aufgeloest (sonst koennte eine laufende Aufnahme ueberschrieben werden).
            raise FileExistsError(
                f"Mitschnitt {self._kennung!r} ist reserviert ({self._reservierung}). Entweder laeuft gerade ein "
                "Mitschnitt mit dieser Kennung, oder ein frueherer Lauf wurde hart abgebrochen. Im zweiten Fall den "
                "leeren Ordner von Hand loeschen oder eine neue Kennung waehlen.") from exc
        try:
            return self._start()
        except BaseException:
            self._reservierung.rmdir()
            raise

    def _start(self) -> Mitschnitt:
        # Nie eine fruehere Aufnahme ueberschreiben (Befund Astra 19.12.): Kennung je Sweep eindeutig.
        if any(d.exists() for d in self._dateien()):
            raise FileExistsError(f"Mitschnitt {self._kennung!r} existiert bereits in {self._ziel}")
        self._start_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self._arbeiter = threading.Thread(target=self._arbeite, name=f"mitschnitt-{self._kennung}", daemon=True)
        self._arbeiter.start()
        try:
            self._quelle.start(self._block)
        except BaseException:
            self._beende_arbeiter()  # kein zurueckbleibender Arbeiter
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            self._abschliessen()
        finally:
            self._reservierung.rmdir()

    def _abschliessen(self) -> None:
        quelle_fehler: BaseException | None = None
        try:
            self._quelle.stop()
        except Exception as x:  # noqa: BLE001 - Aufnahme trotzdem sichern, Fehler danach weitergeben
            quelle_fehler = x
        with self._sperre:
            rest, rest_ue = self._offen, self._offen_ueberlauf
            self._offen = np.zeros(0, dtype=np.float32)
            alles = np.concatenate(self._puffer) if self._puffer else np.zeros(0, dtype=np.float32)
        if rest.size:
            self._melde(rest, rest_ue)
        vollstaendig = self._beende_arbeiter()
        if not vollstaendig:
            # Haengender Empfaenger blockiert die Sicherung nicht; offene Stuecke ohne Live-Urteil.
            self.fehler_rueckruf.append(
                f"Empfaenger ueberschritt Frist {self._frist_s} s; nicht alle Stuecke live beurteilt")
        wav, meta = self._dateien()
        _schreibe_wav24(wav, alles, self._rate)
        self.ergebnis = Ergebnis(
            datei=wav.name, sha256=hashlib.sha256(wav.read_bytes()).hexdigest(),
            abtastrate_hz=self._rate, dauer_s=alles.size / self._rate, geraet=self._quelle.name,
            start_utc=self._start_utc, stuecke=self._stuecke, ueberlauf_gesamt=self._ueberlauf,
            empfaenger_fehler=list(self.fehler_rueckruf), empfaenger_vollstaendig=vollstaendig,
            quelle_fehler=None if quelle_fehler is None else f"{type(quelle_fehler).__name__}: {quelle_fehler}")
        with meta.open("x", encoding="utf-8", newline="\n") as datei:
            datei.write(json.dumps(asdict(self.ergebnis), indent=1, ensure_ascii=False) + "\n")
        if quelle_fehler is not None:
            raise quelle_fehler
