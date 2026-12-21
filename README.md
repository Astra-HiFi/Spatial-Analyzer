# Spatial Analyzer

[![CI](https://github.com/Klaus-ctrl-prog/Spatial-Analyzer/actions/workflows/ci.yml/badge.svg)](https://github.com/Klaus-ctrl-prog/Spatial-Analyzer/actions/workflows/ci.yml)

**Spatial room acoustics analysis — understand how bass behaves across a room.**

## In short (English)

A single REW measurement shows the bass at one point. Room modes make the bass
look very different a few decimetres away, so EQ tuned to one position can make
other seats worse. Spatial Analyzer combines REW measurements from several
microphone positions and reports what holds across all of them.

What is on `main`:

- Multi-position analysis of REW impulse responses: energetic averaging, spread
  between positions, bass resonance and subwoofer alignment analysis.
- Fail-closed quality checks: values that cannot be trusted are reported as
  missing, not estimated. One example is `validated_decay_time`, which gives a
  narrow-band decay time only when a 2/3-octave cross-check agrees.
- A "do no harm" gate. An EQ/filter proposal is marked `SAFE`, `UNSAFE` or
  `INCONCLUSIVE` across all positions, and exports that have not been released
  are labelled as such.
- Export of filter proposals for the Saxx DS 120 and Mosconi DSPs. The exports are
  not yet verified on the hardware.
- Measurement-chain checks: `import-rew` blocks measurements without a mic
  calibration or with an invalid/mixed sample rate; the guided session prints a
  pre-measurement checklist, checks the acoustic timing reference per sweep and
  offers a timing stability test (`--stabilitaetstest`). Individual REW
  functions were tested live (REW 5.40 Beta 154: port search, reading, writing
  name/notes, timing-reference text); a complete measurement session with real
  room sweeps has not been run yet.
- Guided session profile `bassdiagnose` (`--profile bassdiagnose`, 15 steps
  BD-01..BD-08 incl. single-source and repeat sweeps) for the first bass
  diagnosis at home; not yet run with real room sweeps.
- The REW connection is local-only: only `http://localhost:<port>` (or
  127.0.0.1 / [::1]) is accepted, environment proxies are ignored and HTTP
  redirects are not followed.
- Synthetic ground-truth tests (`tests/synthetic_rooms.py`) and CI on every PR.

Experimental (branch `prototype/paket-d-modalfit`, not merged): a joint modal fit
over all positions (multi-channel ESPRIT with a shift-artifact gate), see
`docs/MODALFIT_IDENTIFIZIERBARKEIT.md`.

Limits: this tool does not replace REW. It needs REW for measuring and reads REW's
data through the REW API (read-only) or `.mdat` files, and it does not create an
automatic EQ. Validation against real multi-position measurements is still
pending (planned spring 2027). Until then, treat all results as provisional.

```mermaid
flowchart LR
    REW[REW measurements<br/>several positions] -->|API GET / .mdat| IMP[import-rew]
    IMP --> AN[analyze<br/>averaging, modes, decay]
    AN --> QC{quality gates<br/>fail-closed}
    QC --> REP[report<br/>HTML / CSV / JSON]
    QC --> GATE{do-no-harm gate}
    GATE -->|SAFE| EXP[DSP export<br/>Saxx / Mosconi]
```

Quickstart (Python 3.12+):

```bash
pip install -e ".[dev]"
python -m spatial_analyzer.guided_session --help   # guided REW measurement session
python -m spatial_analyzer import-rew session_manifest.json input.json
python -m spatial_analyzer analyze input.json out/
pytest                                             # full test suite
```

License: MIT. Detailed documentation is in German (below and in `docs/`).

---

Mehrpositions-Analyzer fuer REW-Messungen (Room EQ Wizard) der Wohnzimmer-Anlage
KEF LS50 Wireless Gen1 + Saxx deepSOUND DS 120 DSP. Getrennte L/R-Auswertung
ueber mehrere Messpositionen (Messplan seit Rev. 27: Sofamitte + 6 Positionen,
P01-P07; vorher 11), energetische
Mittelung, Bassresonanz- und Subwooferanalyse.

Lizenz: MIT. Eigenstaendiges Projekt, getrennt von `Klaus-ctrl-prog/KEFplayer`.

Vollstaendige fachliche Spezifikation: [`docs/SPECIFICATION.md`](docs/SPECIFICATION.md).

## Status

Phasen 1–3 abgeschlossen (siehe `docs/SPECIFICATION.md` Abschnitt 4):
Datenimport & Validierung, Frequenzraster & energetische Mittelung,
Gesamtspektrum-/Bassresonanzanalyse, Subwoofer-Optimierer,
Zielkurve/PEQ-Vorschlagslogik, Exporte/Berichte/CLI. Dazu ergaenzt:
Windows-Starterdatei (`start_analyzer.bat`), REW-Notes-Durchreichung mit
Copy-Paste-Vorlage, Schema-Validierung (`--dry-run`) und
A/B-Vergleichsmodus (`compare`).

Seit 2026-11-22 laeuft eine reine Haertungsphase ohne neue Funktionen bis
reale Messdaten ab Fruehjahr 2027 vorliegen (siehe
`docs/ROADMAP_2027.md` fuer den vollstaendigen Verlauf). Abgeschlossen:
Prioritaet 1 (Zeit-/Pegel-/Phasentreue), Prioritaet 2 (komplexe
Mehrwege-Summierung), Prioritaet 3 (Fazenda-Schwellenwert-Kalibrierung,
schliesst GitHub-Issue #2), Prioritaet 4 (`mdat.py`-Parser-Haertung,
bezieht sich auf Issue #7, schliesst es aber nicht), Prioritaet 5
(Import-/Validierungspfad-Fuzzing), Prioritaet 6 Teil 1
(Sensitivitaetsanalyse der Optimierer-Gewichtung) und Prioritaet 7
(Dokumentations-/Test-Konsistenz). Prioritaet 6 Teil 2 ist teilweise
abgeschlossen: der `validate_no_harm()`-Grenzfall ist mit dem
Drei-Stufen-Status `SAFE`/`UNSAFE`/`INCONCLUSIVE` geschlossen; offen
(nicht blockierend) bleibt nur die Sensitivitaetsanalyse fuer
`eq_solver.py`. Dazu kamen die Haertungsrunden A (PR #22: eindeutige
Positions-IDs, gemeinsames L/R-Raster, Phasen-Unwrapping) und B (PR #23:
Do-No-Harm-Statusmodell mit Kennzeichnung nicht freigegebener Exporte,
optionale reale L+R-Summenmessung `lr`); die Testsuite umfasste damals 377 Tests
(4 uebersprungen; historisch Stand 2026-12-09: 1699 bestanden, 6 uebersprungen,
12 xfail; Stand 2026-12-14: 1970 gesammelt, 1948 bestanden, 10 uebersprungen, 12 xfail).

Bewusst zurueckgestellt bis Fruehjahr 2027 (reale Messdaten
erforderlich). Offene GitHub-Issues (historisch, Stand 2026-12-06): #5, #6, #92, #93,
#103, #104; #4 und #7 sind geschlossen (28.11.2026). Stand 2026-12-14 offen:
#5, #6, #92, #93, #103, #104 (zurueckgestellt), dazu #122, #136, #144, #147,
#171, #173, #174, #179, #181, #182, #183 sowie #111 (Wochenstatus); Draft-PR #56
(Paket D) bleibt bis zu Echtdaten ungemergt. Zum geschlossenen
Issue #7 ist
`parse_bytes()`/`parse_bytes_all()` seit 2026-11-29 implementiert und gegen
38 echte REW-`.mdat`-Dateien sowie die REW-API validiert (IR exakt,
linearer Frequenzgang exakt; offen bleibt die Validierung mit den
Wohnzimmer-Messungen 2027), ETC-Reflexions-Schwellenwert-
Kalibrierung anhand realer Wohnzimmer-Messungen (Issue #5),
FDW-/Window-Kennzeichnung in REW-API-Metadaten (Issue #4, geschlossen:
`import-rew` prueft sie seit PR #38 ueber `/ir-windows`), optionaler
Car-Audio-Export (Issue #6). `mdat.py` ist dabei bewusst noch nicht mit
`pipeline.py` verdrahtet (die CLI/Pipeline liest weiterhin ihre eigene
JSON-Zwischenform, siehe Docstring von `pipeline.py`).

Das separate, bereits abgeschlossene Smart-453-Bass-Dokumentationspaket
(`docs/SMART453_BASS_SPEC.md`) ruht ebenfalls bis zu realen
Fahrzeugmessungen ab Fruehjahr 2027 und wird von dieser Haertungsphase
nicht beruehrt.

## Lizenz-Hinweis

Keine Code-Uebernahme aus AGPL-/GPL-Projekten (SECS 2R, pierreaubert/autoeq
bzw. sotf). Alle Kernmodule sind eigene Implementierungen nach Spezifikation.
Der `.mdat`-Parser folgt der `secs-mdat`-Datenmodell-Spezifikation
(Feldnamen/-bedeutungen), enthaelt aber keinen aus SECS 2R uebernommenen Code.

## Messkette vor dem Start (#278, Stufe 1)

Die CLI prüft vor dem ersten Sweep und beim Fortsetzen der Wohnzimmerblöcke
1–4 und der Sitzung 2b die REW-Messkette. Bei Java zuerst die Mikrofondatei
und Ausrichtung bestätigen. Dann Schutzgrenze und höhere kalibrierte Messgrenze
als zwei ganze Zahlen in dB SPL aus dem Pegelplan eingeben und die Kette prüfen.
Bei einer Abweichung die Einstellung von Hand korrigieren und mit dem Manifest
fortsetzen. Eine neue Reihe mit geändertem Pegelplan oder neuen Windows-Werten
mit `--kette-neu` bestätigen. Für einen Mikrofonwechsel gilt zusätzlich `--mic-neu`.
Die Bestätigung liegt pro Messweg unter `Documents/Spatial-Kampagnen/Messwege`.
Manifest und lokale Bestätigung können personenbezogene Gerätenamen enthalten.
Vor dem Teilen prüfen.

Die Sitzung ändert weder REW- noch Windows-Einstellungen. Windows-Pegel sind
Hinweise und nur bei eindeutiger Gerätezuordnung lesbar. Bei Java auch
Eingangshochpass, Invertierung und die Zuordnung von L/R zu den Hardwarekanälen
prüfen und bestätigen. Bei unklarem Bestand oder zu wenig Platz für die
offenen Sweeps pausiert die Sitzung. Vor dem Fortsetzen die Messungen sichern.
Bei ASIO und alten Manifesten ohne Mikrofonbestätigung bleibt die Handprüfung
erforderlich. Vor jeder Reihe Pegelplan, Mikrofonposition, Klangprogramme
und Schutzgrenzen kontrollieren.

## Session 2 Teil b · Nachmessung mit EQ (#147)

Das Profil `session2b` führt durch 15 Messungen mit KEF und Saxx bei offenen Ports.
Der folgende Trockenlauf braucht kein Gerät. Für jeden Lauf einen neuen Manifestpfad wählen.

```powershell
python -m spatial_analyzer.guided_session --profile session2b --signal-path KEFplayer --dry-run --manifest S2b_Test_manifest.json --notes-dir notes_S2b_Test
```

Vor der realen Reihe G4, Nulltest, Kalibrierung, Pegelplan und Abbruchschutz prüfen.
Den tatsächlichen Weg für die gesamte Reihe beibehalten. Bei `--signal-path KEFplayer`
die REW-Sweep-Datei über den Player mit Prüfprofil abspielen. Der Ersatzweg
`--signal-path APO` setzt einen eigenen G4-Nachweis und einen USB-Ausgang ohne
Exklusivmodus voraus. Profil und Messweg werden protokolliert. Die Software prüft
die tatsächliche Filterwirkung nicht automatisch. Die Sweeps startet der Anwender.

- Wie in Block 3 von 15 Hz bis 2 kHz messen. K3 bis 10 kHz bleibt offen.
- Je Position P01–P07 zuerst L, dann R. An P01 unmittelbar danach beide Kanäle
  gleichzeitig für `S2_EQ_LR_P01`. Mikrofon und Pegel innerhalb der Gruppe unverändert lassen.
- P08 und P09 anschließend von Hand jeweils über L messen. Holdouts separat halten.
- Mit `--resume S2b_manifest.json` die reale Reihe fortsetzen. Bei einer Pause innerhalb
  der P01-Gruppe bleibt die Summenprüfung offen. Trockenläufe nur mit `--dry-run` fortsetzen.

Das eigene Manifest ist für die Nachmessung bestimmt. Der reguläre `import-rew`
lehnt dieses Profil ab. Starter-Option 9 ruft weiterhin nur Teil a auf.

## Entwicklung

```bash
pip install -e ".[dev]"
pytest
```

### Subwoofer und Phasenraster (#231)

Der Sub-Kandidat bleibt rein diagnostisch, wenn bei L, R oder Sub der Energieanteil
grober Phasenschritte (> 45 Grad) unbekannt ist oder 1 % uebersteigt.
Dann steht im Bericht `phase_reliable: false` und der Saxx-Export entfaellt.
Ganze Umdrehungen (360 Grad) zwischen zwei Stuetzstellen sind aus der gewickelten
Phase allein nicht erkennbar. Ein unabhaengiger Zeitbezug bleibt erforderlich.

### APO-Export (#232)

Fuer einen aktiven APO-Export muss der vollstaendige Ausgabeordner mit
`run_files.json` vorliegen. Alle dort gelisteten Dateien werden per SHA-256
geprueft. Die Pruefsummen belegen Konsistenz, keine Authentizitaet.
Einzeln weitergegebene Dokumente ohne Manifest sind mit `--allow-unreleased`
nur zur Sichtung nutzbar (OFF, Preamp 0 dB, gesperrter Dateiname).
