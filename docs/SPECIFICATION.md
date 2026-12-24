# Projekt-Anweisung & Start-Auftrag: Spatial Analyzer (`Klaus-ctrl-prog/Spatial-Analyzer`)

## 1. Projektziel & Systemkontext

**Leitbild (10.12.2026, Nutzer; Ausarbeitung Opus):**
- Der Spatial Analyzer ist ein diagnostisches System zur Erkennung und Behandlung akustischer Beschwerden im Bass, nicht nur ein Diagnosegerät für Raummoden.
- Die Modenerkennung ist ein Teil der Diagnostik, nicht das Behandlungsziel.

- **Behandlungsziel:** ein möglichst gleichmäßiger, kontrollierter Bass mit angemessenem Abklingverhalten an den relevanten Hörpositionen (`P01–P07`), ohne durch eine Korrektur an anderer Stelle neue Probleme zu erzeugen. Messbar wird das über die vorab festgelegten Kriterien der Kontrollinstanz (Doku-Repo, `Kontrollinstanz/SPEZIFIKATION.md`):

  | Teil des Ziels | Kriterium |
  |---|---|
  | gleichmäßig | Streuung über `P01–P07` sinkt oder bleibt gleich |
  | kontrolliert | Abweichung zur Zielkurve je Position, Do-No-Harm-Gate Abschnitt 10.2 |
  | angemessenes Abklingen | Relevanzkategorie 3, Abschnitt 12 |
  | keine neuen Probleme | K3: keine Position verschlechtert sich um mehr als 1,5 dB, gemessen statt vorhergesagt |

- **Ablauf wie in der Medizin:**
  1. Beschwerde aufnehmen: Was stört wo?
  2. Befund erheben (Feldbeschreibung).
  3. Ursache eingrenzen (Systemdiagnose, ggf. mit gezielten Eingriffen, Abschnitt 14).
  4. Behandlung wählen.
  5. Kontrolle nach der Behandlung (Nachmessung, Session 2).

  Diese Stufen bleiben getrennt (Abschnitt 13.5).

- **Behandlung ist nicht nur EQ.** Sie umfasst auch:
  - Integration KEF/Saxx (Trennfrequenz, Pegel, Phase, Laufzeit),
  - Aufstellung,
  - raumakustische Maßnahmen.

  Der Analyzer berechnet nur EQ und Integration. Aufstellung und Akustik empfiehlt er nur, mit Begründung. „Keine Behandlung nötig“ ist ein gültiges Ergebnis. Einbrüche werden nie angehoben.

- **Nutzen statt Messwertoptimierung (10.12.2026, Nutzer):** Ziel ist die gezielte Verbesserung der Wiedergabe, nicht die maximale Erkennung und Reduzierung von Raummoden. Prioritäten:
  1. Beschwerden und relevante Hörpositionen bestimmen.
  2. Ursachen mit angemessener Sicherheit diagnostizieren.
  3. Behandelbare Probleme von harmlosen Befunden unterscheiden (Relevanz, Kontrollinstanz Abschnitt 12).
  4. Die am wenigsten riskante wirksame Maßnahme wählen.
  5. Den Erfolg durch neue Messungen nachweisen.
- **„Am wenigsten riskant“** heißt, in dieser Reihenfolge:
  1. keine Maßnahme, wenn kein behandelbares Problem vorliegt;
  2. umkehrbare Einstellungen an vorhandenen Geräten: Pegel, Phase und Laufzeit, Trennfrequenz;
  3. wenige, flache Absenkfilter;
  4. Aufstellung;
  5. Raumakustik oder Hardwarekauf.

  Jede Maßnahme muss das Do-No-Harm-Gate bestehen. Wirkt eine Stufe nicht, wird die nächste vorgeschlagen.
- **Grenze für jede Automatisierung (Planer, Auto-Loop):** Der Analyzer darf wie ein medizinisches Expertensystem Untersuchungen und mögliche Maßnahmen **vorschlagen**, mit Begründung, Erwartung und Gegenbedingung (Kontrollinstanz Abschnitt 14).
  - Er führt **keine** Eingriffe selbst durch. Er löst keine Messung aus und schreibt keine Einstellung in Geräte oder in eine aktive Equalizer-APO-Konfiguration.
  - Er wählt Maßnahmen **nicht allein** nach einem mathematischen Optimierungsziel aus.
  - Stand des Codes: `ReadOnlyRewClient` ist GET-only (AGENTS.md). Exporte sind Dateien an einem vom Anwender gewählten Pfad, ohne Überschreiben ohne Erlaubnis und mit Freigabesperre. Das Laden seiner `.mdat`-Messdateien macht immer der Anwender. Einstellungen setzt Spatial nur über `RewWorkspace`, nur wenn das Werkzeugprofil sie belegt, mit Sicherung, Rücklesen und Wiederherstellung am Ende; alles andere sagt Spatial als Handgriff an. Diese Eigenschaften dürfen nicht entfernt werden.
- Der Analyzer optimiert nicht den Raum auf Messwerte. Er hilft dem Anwender, akustische Probleme zu verstehen und wirksam zu behandeln.
- **Diagnostisch argumentieren statt klassifizieren (10.12.2026, Nutzer):**
  - Der Analyzer erkennt nicht nur Auffälligkeiten. Er untersucht ihre kausalen Zusammenhänge und richtet die Behandlung darauf aus.
  - Messbefund, physikalische Deutung und praktische Relevanz werden getrennt bewertet und dann als Argumentationskette zusammengeführt.
  - Widersprüche und Unsicherheiten gehören zum Ergebnis und verschwinden nicht in einer scheinbar eindeutigen Gesamtdiagnose.
  - Kausalaussagen stehen nur so stark da, wie die Belege tragen: beobachtet, durch Eingriff gestützt oder mechanistisch erklärt.
  - Verbindlich ausgearbeitet ist das in Kontrollinstanz `SPEZIFIKATION.md` Abschnitt 15 (Doku-Repo).
- **Erfolg statt Perfektion (10.12.2026, Nutzer):**
  - Ein Raum muss nicht jede Mode beseitigen, nicht überall denselben Frequenzgang haben und nicht mathematisch perfekt sein.
  - Erfolg heißt, die relevanten Beschwerden mit vertretbaren Eingriffen dauerhaft zu reduzieren, ohne neue Probleme zu erzeugen.
  - Vier Aufgaben: Diagnostik, Therapieplanung, Therapiekontrolle, Prävention.
  - Jede Maßnahme braucht eine Akte: Ausgangszustand, Begründung, gemessener Erfolg, bei Bedarf eine spätere Stabilitätsbewertung.
  - Jede Diagnose führt ihren Belastbarkeitsnachweis mit.
  - Ausgearbeitet in Kontrollinstanz `SPEZIFIKATION.md` Abschnitt 16 (Doku-Repo).
- **Forschungsziel und Fehlerasymmetrie (10.12.2026, Nutzer):**
  - Ziel ist, die Wechselwirkungen zwischen Raum, Quellen und Hörposition so weit zu verstehen, dass gezielte und überprüfbare Verbesserungen möglich werden. Den Raum anhand seiner Symptome zu korrigieren ist nicht das Ziel.
  - Leitfrage je Problem:
    1. Welche Systembedingungen erzeugen es?
    2. Wodurch wird es messbar?
    3. Welche Auswirkung hat es?
    4. Welcher Eingriff verändert es nachweislich?
  - Der Analyzer soll nicht möglichst viele Probleme finden. Er soll möglichst zuverlässig verhindern, dass das Falsche behandelt wird. Die erste Prüfgröße der Validierung ist deshalb die Fehlbehandlungsrate.
  - Eine Diagnose erklärt den Ist-Zustand. Eine Prognose ist eine eingefrorene, überprüfbare Aussage über einen künftigen Zustand. Erst die Intervention mit Messung entscheidet.
  - Wo die Modelle verlässlich sind, lernt der Analyzer nur aus eingefrorenen Prognosen. Eigene Vorhersagen sind nie Belege.
  - Ausgearbeitet in Kontrollinstanz `SPEZIFIKATION.md` Abschnitt 17 und `MODELLREGISTER.md` (Doku-Repo).
- **Grenzen der Analogie:**
  - Eine „Diagnose“ ist hier eine belegte Hypothese mit Status (nachgewiesen, Hinweis, widerlegt, nicht beurteilbar), keine Gewissheit.
  - Was die Messung nicht beobachten kann, bleibt offen. Kein Werkzeug erzeugt fehlende physikalische Information.
- **Repository:** `Klaus-ctrl-prog/Spatial-Analyzer` (eigenständiges Python-Projekt unter **MIT-Lizenz**, strikt getrennt von `Klaus-ctrl-prog/KEFplayer`).
- **Primärer Einsatzrahmen (Wohnzimmer):**
  - Raummaße: `5,72 × 3,72 × 2,40 m` (theoretische axiale Modenkandidaten als Modellwerte: ~30,0 Hz [1. Länge], ~46,1 Hz [1. Breite], ~60,0 Hz [2. Länge], ~71,5 Hz [1. Höhe]).
  - Wiedergabekette: KEF LS50 Wireless Gen1 + Saxx DS 120 DSP (Einzel-Subwoofer).
  - Messtechnik: UMIK-1 mit 90°-Kalibrierdatei, REW Sinus-Sweeps mit akustischer Timing-Referenz.
  - Messraster: **7 Positionen P01–P07** (raum_akustik.md Rev. 27, 30.11.2026; vorher Sofamitte + 10 Wanderpositionen = 11). Zusätzlich **P08/P09 nur für den Modalfit** (Rev. 28), nicht für Mittelung und EQ. Die Auswertung arbeitet mit jeder Anzahl ab 3. Für Paket D zählt neben der Zahl die **räumliche Verteilung** (verschiedene Amplitudenmuster je Mode, `docs/MODALFIT_IDENTIFIZIERBARKEIT.md`); die Koordinaten aller Positionen werden vor Ort gemessen (raum_akustik.md 16.7), jeweils getrennt für Links (`L`) und Rechts (`R`), plus `L + R`-Summenmessung an der Sofamitte und getrennte Einzelmessungen (`L`, `R`, `Saxx`) für das Subwoofer-Alignment.
- **Abgrenzung:** Ein möglicher späterer Auto-/Car-Audio-Export (z. B. Mosconi-DSP mit Laufzeit in `ms`/`cm` und Phasentabelle) ist ausdrücklich **nicht** Teil des Projekt-Kerns, sondern nur als offener späterer Erweiterungspunkt (GitHub-Issue) vorgemerkt.

## 2. Verbindliche Arbeits- & Sicherheitsregeln
- **Strikte Lizenz-Sauberkeit (MIT):** Keinen Code aus AGPL-/GPL-Projekten (`SECS 2R`, `pierreaubert/autoeq` / `sotf`) kopieren. Alle Kernmodule werden sauber in Python (`numpy`, `scipy`) nach Spezifikation selbst implementiert.
- **Zulässige Bibliotheken & Referenzen:**
  - `pyfar` (MIT) & `python-acoustics` (BSD-3-Clause) als optionale Signalverarbeitungs-Bausteine (die FDW-Fensterlogik selbst bleibt eigene Implementierung).
  - Unsere eigenen, gegen `np.longdouble` auf `-215 dBFS` verifizierten RBJ-Biquad-Filterformeln und das Export-Schema aus `Klaus-ctrl-prog/KEFplayer` (`kefplayer/dsp.py`).
- **REW-API-Sicherheit:** Der `ReadOnlyRewClient` verwendet ausschließlich `GET`. Auch `RewWorkspace` liest über den kontrollierten Transport, etwa für Identitätsprüfung, Sicherung und Rücklesen (#221/#222). `POST`-, `PUT`- und `DELETE`-Aufrufe sowie Prozesskommandos nur über `RewWorkspace`: Freigabe je Funktion im Werkzeugprofil, Meldungsprüfung vor und nach jedem Schritt, nur an eigenen Messungen (Eigentumsnachweis), Anwendermessungen werden nie geändert oder gelöscht. Einzige Ausnahme außerhalb des Workspace: Name und Notes der gerade erkannten Messung per `PUT /measurements/<uuid>` (`rew_notes_writer.py`, geführte Session, AGENTS.md Regel 2). Die UUID ist nur der Zugriffsschlüssel der laufenden Sitzung. Dauerhafte Zuordnung erfordert den Fingerabdruck der Quelldaten und die zugehörigen Merkmale. Titel und numerischer Index sind kein Ersatz. Sweeps löst Spatial derzeit nicht aus (Profilfunktion `messung_starten_api` gesperrt).
- **Gemeinsame Schreibsperre (#233 G2 h)**. Alle lokalen Spatial-Klone eines Benutzers verwenden dieselbe Betriebssystemsperre, auch bei unterschiedlichen REW-Ports. Der Workspace hält sie vom Start bis nach der Abschlusskontrolle. Der Notes-Writer hält sie von der erneuten Bestandsprüfung bis zum Rücklesen. Bei Konkurrenz oder fehlendem Dateizugriff fällt der Schreibvorgang aus. REW selbst, manuelle Änderungen und andere Benutzer sind davon unabhängig.
- **Schutz vor fremden Änderungen (#233 G2)**. Sobald Einstellungen gesichert sind, prüft der Workspace vor jedem weiteren Schreiben die REW-Version, die gesicherten Werte und die übrigen überwachten Voreinstellungen. Ein Widerspruch oder ein nicht mehr lesbarer gesicherter Wert stoppt auch die automatische Wiederherstellung. Das Protokoll nennt den betroffenen Pfad. Nach Abbruch zwischen Senden und Rücklesen muss der aktuelle Wert exakt dem gesendeten Wert entsprechen. Änderungen nach der letzten Abfrage und vor dem Schreiben bleiben technisch möglich. Bei gekoppelten EQ-Feldern lässt sich während des Setzens ein fremder Eingriff nicht sicher von einer REW-Nebenwirkung unterscheiden. Gleiche Werte belegen keine identische Instanz.
- **Standprüfung und Sicherung (#233 G2)**. Vor dem Schreiben vergleicht der HTTP-Workspace beim Start die verwendeten Operationen aus `GET /doc.json` und drei Befehlslisten mit dem Referenzstand. Für die Messkampagne und die geführte Sitzung muss am gewählten Port genau eine REW-API im Suchbereich erreichbar sein. Vor jeder Änderung sichert der Workspace einen nicht leeren Bestand mit `Save all` und prüft die Datei gegen die Messdaten. Für Notes gilt dieselbe Sicherungspflicht. Die Wiederherstellung ist ein ausdrücklicher Vorgang in einer leeren Sitzung. [Verfahren, Grenzen und Live-Beleg](REW_G2.md).
- **Physikalische Ehrlichkeit:** Rechenmodelle (theoretische Raummoden, 70/30-Gewichtung, Zielkurven) immer ausdrücklich als Modell kennzeichnen, niemals als Messwert darstellen.

## 3. Fachliche Spezifikation (vollständig zu berücksichtigen)

### A. Datenimport & Validierung (Phase 1)
1. **Eigener `.mdat`-Archiv-Parser (nach `secs-mdat`-Spezifikation):**
   - Einlesen von REW-`.mdat`-Dateien (Java-Serialisierung) inklusive `FrequencySpacing`, `FrequencyResponse` (`spl_db`, `phase_deg`, `unwrapped_phase_deg`, `group_delay_s`), `ImpulseResponse` (`samples`, `sample_interval_s`, `measurement_delay_s`, `spl_offset_db`, `peak_index`), `RoomDimensions`, `notes`, `rew_version`.
   - Pflichtfeldprüfung, REW-Versions-Fallback auf Header-Version, Erhalt unbekannter Felder in `unknown_fields` und Speicherbudget-Schutz (`AllocationBudget`) gegen korrupte Dateien.
   - Automatische Unterscheidung zwischen echten Sinus-Sweeps (mit Impulsantwort) und reinen RTA-/Betragsmessungen.
2. **Schreibgeschützter REW-API-Client (`GET` only):**
   - Unterstützung für Big-Endian-Float32-Streams, Metadaten-, Frequenzgang-, Phasen- und Impulsantwort-Abruf per `UUID`.
   - **96-PPO-Regel:** 96 PPO enthält bei REW aus Anti-Aliasing-Gründen zwingend eine 1/48-Oktav-Glättung und darf nie als ungeglättete Rohauflösung fehlinterpretiert werden. Wo echte ungeglättete Rohdaten/Phase benötigt werden, ist der **Impulsantwort-Pfad (IR)** zu bevorzugen.

### B. Frequenzraster & Glättung
- Unterschiedliche Frequenzraster niemals über Array-Indizes mitteln.
- Gemeinsamen gültigen Überlappungsbereich (`valid_start_hz` bis `valid_end_hz`) bestimmen und ohne Extrapolation auf ein einheitliches logarithmisches **R160-Raster (ISO 3)** interpolieren; fehlende/ungültige Werte (`NaN`) nicht künstlich ersetzen.
- Strikte Trennung von Originalauflösung, Analyseauflösung (1/48 Oktave im Bass 20–200 Hz) und Darstellungsauflösung (1/12 bzw. 1/6 Oktave).

### C. Räumliche Mittelung & Statistik (getrennt für `L` und `R`)
- **Variante A (Absoluter energetischer Mittelwert):** `L_avg = 10 * log10((1/N) * sum(10^(L_i / 10)))` ohne Pegelnormalisierung.
- **Variante B (Normalisierter energetischer Mittelwert):** Vorherige Pegelangleichung im Bereich `400 Hz – 2 kHz` (analog REW *Align SPL*), danach energetische Mittelung.
- **Streuungs- & Unsicherheitsmaße:** Standardabweichung, Minimum, Maximum, Spannweite, gültige Punktanzahl je Frequenz sowie **Case-Bootstrap (Efron)** für Konfidenzbänder bei `N = 11` Positionen (unter Dokumentation der räumlichen Korrelation benachbarter Messpunkte; keine SVD).
- **Räumliche Abdeckung (#155, Ergänzung 11.12.2026):** Ausdehnung `D` = größter Abstand zweier gemittelter Positionen (optional `position_m: [x, y, z]`), Grenzfrequenz `f_D = c / (2·D)`. Bassbefunde unter `f_D` tragen `abdeckung = UNTER_GRENZE` (raumweite Aussage nicht belegt), darüber `UEBER_GRENZE` (nicht ausgeschlossen, nicht belegt), ohne Koordinaten `NICHT_PRUEFBAR`. Nur Kennzeichnung: Befunde werden nicht ergänzt, gelöscht oder korrigiert. Verteilt, aber in Druckminima liegende Positionen sind ohne Raumkenntnis nicht erkennbar.

### D. Gesamtspektrum-Analyse (`20 Hz – 20 kHz`) & 4 Profi-Erweiterungen
1. **Bassresonanz- & Abklinganalyse (`20–200 Hz`):**
   - **Abklingen ab Hüllkurvenmaximum (#92).** Der Bericht zeigt je Bassbefund und Kanal an der Referenzposition drei auf 60 dB extrapolierte Terz-Schätzungen. Die Fits umfassen −5 bis −25, −10 bis −30 und −15 bis −35 dB. Die Fit-Start-Sensitivität `S = |T(−5) − T(−15)| / T(−10)` ist unter 10 % unauffällig, ab 10 % erhöht und ab 25 % ein Warnsignal. Ein kleiner Wert belegt keine verlässliche T60. Kein Fit wird anhand von S ausgewählt.
   - JSON unter `diagnose_bass.befunde_l/r[].fit_start` enthält `t5_s`, `t10_s`, `t15_s` in Sekunden, `sensitivity` als Anteil und `status`. Ohne Referenz-IR ist `fit_start` null. Ungültige Einzelwerte und damit S sind null, der Status lautet dann `NICHT_BEURTEILBAR`. Die separate Abklingprüfung verwendet weiterhin den bisherigen Standardfit und die bestehende Validierung.
   - Kombination aus Peak-Prominenz, Q-Faktor, räumlicher Häufigkeit über alle gemessenen Positionen (Messplan P01–P07, Auswertung ab 3), echtem Ausschwingverhalten (`Waterfall` / `CSD` aus der Impulsantwort, Bewertung angelehnt an perzeptive Hörschwellen nach *Fazenda, Stephenson & Goldberg 2015, JASA*) und Abgleich mit den Raummaßen (`5,72 × 3,72 × 2,40 m`).
2. **Dritte Prüfebene (`L + R` Summenmessung an Sofamitte):**
   - Primär reale akustische `L + R`-Summenmessung plus komplexe `L + R`-Addition aus den Einzelmessungen als Konsistenz-Check für Interferenzen im Bereich `20–80 Hz`.
3. **Frequenzabhängige Fensterung (`FDW`):**
   - Eigene, transparent parametrisierte FDW-Fensterung auf der ungeglätteten Roh-Impulsantwort (trennt oberhalb ~500 Hz den Direktschall der KEF LS50 Wireless von späten Wandreflexionen, während 20–200 Hz das volle Zeitfenster behält).
4. **Räumliche Konsistenz und frühe Reflexionen (#136)**
   - Bei ausreichender Positionszahl und vorliegenden Frequenzbefunden bezeichnet `spatially_inconsistent` einen Anteil unter der Konsistenzschwelle (Standard 70 %). Die bisherige Bezeichnung `comb_filter_candidate` entfällt in neuen Berichten. Die Ausschlüsse für Moden-Cuts und Breitbandanhebungen bleiben erhalten.
   - Im synthetischen Quaderraumversuch vom 10.12.2026 (5,72 × 3,72 × 2,40 m, zehn Positionen) fielen 18 von 18 räumlich eingeschränkt sichtbaren Moden unter diese Schwelle. Der Anteil allein belegt keine Interferenz. Die separate ETC-Auswertung liefert hier kein automatisches Ursachenurteil.
   - **Breitbandvorschlag oberhalb 200 Hz (Issue #157):** Grundlage ist nicht das Positionsmittel, sondern die Abweichung, die **alle** pegelangeglichenen Positionen teilen. Das heißt: 1/3 Oktave geglättet, gleiches Vorzeichen an jeder Position, betragskleinster Wert. Davon wird nur die Hälfte korrigiert. Grenzen: ±6 dB, Q 2, höchstens 6 Filter. Das ungeglättete Mittel führte zu Filtern auf Zufallsspitzen, die an den meisten Raumpunkten schadeten. Die Freigabe entscheidet unverändert die Do-No-Harm-Prüfung.
5. **Mehrpunkt-Vorher/Nachher-Simulation (RBJ-Biquad-Vorschau):**
   - Simulation vorgeschlagener PEQ-Filter mit den exakten RBJ-Biquad-Formeln aus `kefplayer/dsp.py` auf allen 11 `L`- und `R`-Positionen sowie auf `L + R` (im allgemeinen Fall kanalgetrennt `H_L * L + H_R * R`, `H * (L + R)` nur bei identischen Filtern).

#### Sichtbarkeit axialer Modellkandidaten je Quelle und Position (#103)

`import-rew --room L B H --modengeometrie DATEI` übernimmt das folgende Objekt als
`axial_geometry` in die Analyse-JSON. Bei direkter JSON-Eingabe steht es neben
`room_dimensions_m`. Beispiel mit frei gewählten Testwerten für einen Raum von 6 × 4 × 3 m

```json
{
  "source_positions_m": {"l": [1, 1.5, 1], "r": [3, 1.5, 1], "sub": [0.5, 1, 0.3]},
  "dimension_ranges_m": {"length": [5.8, 6.2], "width": [4, 4], "height": [3, 3]}
}
```

Die Quellkoordinaten sind feste Abstände in Metern von derselben Raumecke.
Wie in der Raumdoku läuft x entlang der Breite, y entlang der Länge und z vom Boden
nach oben. `--koordinaten` beschreibt separat die Mikrofonpositionen. Quellen müssen
in die kleinste angegebene Raumgeometrie passen. Das Nennmaß jeder Achse liegt in ihrer
Spanne. Gleiche Grenzen bedeuten ein ausdrücklich festes Maß. Fehlende Quellen oder
Spannen bleiben unbekannt. Für kombinierte Schallquellen ohne eindeutigen Ort die
betreffende Quellkoordinate weglassen.

`diagnose_bass.axiale_sichtbarkeit` zählt pro gemessenem Kanal (l, r, sub) und Position
jede axiale Mode der Ordnungen 1 und 2 im Band 20–200 Hz, auch ohne Peak im Mittel.
Ohne Raumnennmaße fehlt die Modellliste. L+R, tangentiale und oblique Moden bleiben
ausgenommen. Die Peaksuche nutzt `freq_hz` und `spl_db` der Einzelmessung vor der
Positionsmittelung. Ein Peak innerhalb ±2 Hz der nominalen Modellfrequenz belegt
lediglich einen Peak. Die Abklingzeit stammt je Fall aus `validated_decay_time` an
dieser Modellfrequenz mit der eigenen Impulsantwort.

Ohne Peak gelten die Entscheidungen vom 08. und 18.12.2026

- Das Minimum von `|cos(π n x / D)|` für den Quellabstand x auf der jeweiligen Achse
  berücksichtigt beide Grenzen und innere Druckknoten der Maßspanne D. Bis einschließlich
  0,12 erscheint der Hinweis „Quellkopplung gering“. Die Empfängerkopplung geht nicht ein.
- Fehlende Quellposition oder Achsenspanne, fehlender auswertbarer Frequenzpunkt,
  fehlende IR und ungültige Abklingzeit werden getrennt ausgewiesen. Bei solchen Lücken
  bleibt der Fall „nicht beurteilbar“, ein zusätzlicher Kopplungshinweis bleibt sichtbar.
- Andernfalls bleibt bei unauffälliger Kopplung „nicht beobachtet, Ursache offen“.
  Die Bilanz zählt jeden Fall einmal. Kriterien 3 und 4 warten auf #56.

Die bisherige Klassifikation mit Referenz-IR, die EQ-Vorschläge, Do-No-Harm und
die Exportregeln bleiben unverändert. Die Eingabeprüfsumme umfasst auch die Geometrie.

### E. Subwoofer-Übergangs- & Delay-Optimierer (`KEF + Saxx DS 120 DSP`)
- Aus zeitlich konsistenten Einzelmessungen (`L`, `R`, `Saxx` mit Timing-Referenz) berechnet eine vektorisierte `numpy`-Suche im Übergangsbereich (`50–120 Hz`) die komplexe Addition:
  `H_Gesamt(f, g, τ, p) = H_LR(f) + p * 10^(g/20) * H_Sub(f) * exp(-j * 2 * pi * f * τ)`
- **3D-Suchraum:** Pegel `g ∈ [-6, +6] dB`, Delay `τ ∈ [0, 20] ms`, Polarität `p ∈ {0°, 180°}`.
- **Zielfunktion (als bewusst gewählte Modell-Gewichtung gekennzeichnet):** `70 %` RMSE zur Zielkurve + `30 %` räumliche Streuung über alle gemessenen Positionen; bekannte Modenbänder (`60–62 Hz`) werden getrennt markiert, damit Interferenzen nicht als behobene Raummoden fehlinterpretiert werden.

### F. Zielkurve, Export-Module & Berichte
- **Zielkurve & Sicherheitsregeln:** Konfigurierbare psychoakustische Raum-Zielkurve (sanfter Bassanstieg unter 150 Hz, leichter Höhenabfall ab 2 kHz; als Modell gekennzeichnet), *Cut-only*-Regel im Modenbereich (`20–200 Hz`, keine schmalen Boosts in Auslöschungen) und begrenzte Filtergüte `Q` im Mittel-/Hochton.
- **Verbindlicher Export:** `KEFplayer`-kompatibles JSON-Profil (`L` und `R` getrennt, inkl. Preamp-Headroom) sowie REW-Generic-EQ-Textformat (`.txt`). Nicht freigegebene Läufe (UNSAFE/INCONCLUSIVE, Issue #158) sind nicht wirksam ladbar, nicht nur beschriftet: Das Profil trägt das Sperrfeld `NICHT_FREIGEGEBEN` (KEFplayer lehnt unbekannte Profilfelder ab), alle REW-Filterzeilen stehen auf `OFF`. Freigegebene Dateien bleiben unverändert. Eine Gerätefreigabe setzt zusätzlich einen gültigen Importnachweis voraus (`provenance.import_status == "GUELTIG"`, Issue #160). Bei eingeschränktem oder fehlendem Nachweis wird ein Do-No-Harm-SAFE zu INCONCLUSIVE mit Begründung, die Exporte sind gesperrt, Diagnose und Bericht bleiben nutzbar. Der Status ist eine Angabe der Eingabedatei, kein kryptographischer Nachweis. Vor dem ersten Schreibvorgang eines Laufs werden die freigabetragenden Exporte des Vorlaufs entfernt (`filter_export_*.json`, `kefplayer_profile.json`, `rew_eq_*.txt`, `run_files.json`; Issue #162). Ein abgebrochener Lauf hinterlässt so nie einen neuen Bericht neben einer alten, wirksam ladbaren Freigabe. `filter_export.json` wird atomar geschrieben. Die Verbraucherdateien entstehen zweiphasig: zuerst unter `<name>.pending`, dann `run_files.json` mit den Hashes der Endfassungen, dann die Veröffentlichung, das KEFplayer-Profil zuletzt. Ein Abbruch vor der Veröffentlichung lässt den KEFplayer geschlossen. `analyze` gibt eine eindeutige Statuszeile `Freigabe: …` aus (gleicher Text wie das Bericht-Banner). Eine Freigabe heißt dort ausdrücklich „Vorhersage aus Messdaten, nicht am Gerät bestätigt“. Ein Gate-SAFE, das nicht freigibt, erscheint nur zusammen mit „NICHT FREIGEGEBEN“ (Issue #164). Nicht freigegebene Sichtungsdateien (APO mit `--allow-unreleased`, gesperrte `rew_eq_*.txt`) enthalten neben OFF-Filtern nur `Preamp: 0.00 dB` als aktive Zeile, der berechnete Preamp steht als Kommentar darin. `apo-export` benennt eine am Ziel liegende Datei aus einem früheren Export ausdrücklich als nicht zu diesem Export gehörig, wenn sie in diesem Aufruf nicht ersetzt wurde. Das gilt auch bei Fehlern. Die Datei wird nicht gelöscht (Issue #166).
- **Mosconi-PICO-`.SD4` (Issue #6, `adapters/mosconi_pico/sd4.py`, CLI `mosconi-sd4`):** schreibt PEQ-Parameterbytes (Marker, Frequenz, Q, Gain) sowie Delay (0–5 ms), Level (−12…0 dB), Phase (0/180°) und Hoch-/Tiefpass (aus/6/12/18/24 dB; Linkwitz, Bessel, Butterworth, Tschebyscheff; nicht einzeln belegte Kombinationen werden gemeldet) in eine Kopie einer GUI-V3.51-Vorlage; Koeffizienten berechnet die GUI selbst (Tests T10, T40, T41). Nur Ausgang 1-10 (per GUI belegt), Filtertypen Peaking und beide Shelves, Bereiche fc 20–20000 Hz, Q 0,5–10, Gain ±12 dB. Nicht belegt und deshalb abgelehnt: Input-Delay, Mixer, Presets. Kein Überschreiben von Vorlage oder vorhandener Datei, `hardware_validated: false`.
- **Equalizer-APO-Textformat (Issue #60, `apo_export.py`, CLI `apo-export`):** liest nur ein validiertes `filter_export.json` (Kopplung zu KEFplayer nur über die Datei). Nur KEF-Satellitenziel und nur Peaking-Filter (Shelves werden abgelehnt: Abbildung auf APO `LS`/`LSC` nicht verifiziert); Standard fail-closed (nur `approval.status == RELEASED`); mit `--allow-unreleased` entsteht eine reine Sichtungsdatei: `# NICHT FREIGEGEBEN`-Kopf, Sperrzeile ohne `#` (KEFplayer lehnt sie ab), alle Filter `OFF` (auch Equalizer APO wendet sie nicht an) und `_NICHT_FREIGEGEBEN` im Dateinamen; `export_apo_txt` gibt den tatsächlich geschriebenen Pfad zurück, die CLI nennt ihn (Review 03.12.2026). Ein gemeinsamer `Preamp` aus den bereits gerundeten Filtern (kein Clipping durch Rundung); Fc/Gain 2, Q 3 Nachkommastellen; kein Delay.
- **Berichte:** Nachvollziehbare CSV-, JSON- und HTML-Berichte mit klarer Trennung von Messwerten, Modellannahmen und Filterempfehlungen.
- **Vorher/Nachher (#274)** vergleicht linke und rechte Moden separat. Innerhalb von 3 Hz wird jeweils das engste noch verfügbare Paar gebildet, bei Gleichstand zuerst die tiefere Vorher-, dann die tiefere Nachher-Frequenz. Beide Frequenzen stehen im Bericht. Das bisherige Feld `mode_comparisons` bleibt ein Alias für L. Fehlen R-Moden in einem alten Bericht, entfällt der rechte Modenvergleich mit Hinweis.
- Pro Kanal müssen die Positions-IDs der Mittelung übereinstimmen. Bei abweichenden oder ungültigen Listen entfallen Delta-CSV, Streuung und Modenvergleich für diesen Kanal. Bei fehlenden Listen bleibt der Vergleich als ungeprüft gekennzeichnet. Gleiche Namen belegen keine identische Aufstellung. Der Bericht warnt bei verschiedenen oder unbelegten Mikrofonkalibrierungen und IR-Fenstertypen bzw. -breiten. Die tatsächliche Glättung ist in der Messprovenienz nicht separat dokumentiert und wird nicht als gleich vorausgesetzt.

### H. Werkzeugkompetenz und Werkzeugprofil (13.12.2026)

- Spatial nutzt externe Werkzeuge wie ein Fachanwender: **erschließen, einrichten, ausführen, kontrollieren**. REW ist der erste Fall. Dieselbe Struktur gilt später für weitere Messprogramme, Analysepakete, Optimierer und DSP-Systeme.
- Je Werkzeug und Version gibt es ein maschinenlesbares Profil (`spatial_analyzer/tool_profiles/*.json`). Je Funktion enthält es:
  - Status (`belegt` / `unbelegt` / `gesperrt`);
  - Zugriffsweg;
  - Datengrundlage;
  - Pflichtzustand;
  - bekannte Fallen;
  - Beleg.
- **Regel:** Eine Funktion wird nur genutzt, wenn `tool_profile.require()` sie freigibt. Das verlangt Status `belegt` und dieselbe Werkzeugversion. Bei einem Versionswechsel gilt jede Funktion als `unbelegt`.
- `belegt` entsteht nur durch eine unabhängige Validierung außerhalb von Spatial. Spatial setzt diesen Status nie selbst.
- **Bedienung ohne Vorkenntnisse** (Nutzer 13.12.2026): Wer REW nicht kennt, kann über Spatial trotzdem korrekt messen und auswerten.
  - Spatial trifft **alle Fachentscheidungen** selbst: Einstellungen, Fenster, Glättung, Abrufwege, Pegel. Grundlage sind nur belegte Profileinträge.
  - Der Mensch übernimmt nur, was Spatial physisch nicht kann: Mikrofon aufstellen, Lautsprecher bzw. Gerät bedienen, Raumzustand herstellen (Tür, Fenster), bestätigen.
  - Jede Anweisung ist ein einzelner, prüfbarer Handgriff in Alltagssprache, ohne Fachbegriffe oder mit kurzer Erklärung.
  - Spatial prüft jeden Schritt sofort: Pegel, Plausibilität, REW-Meldungen, Rücklesen. Bei einem Problem sagt es verständlich, was nicht stimmt und was zu tun ist. Es gibt keine stillen Fehler und keine Fachrückfragen an den Nutzer.
  - Grenzen gelten unabhängig vom Wissen des Nutzers: dokumentierte Schutzgrenze der Messreihe unterhalb der Messgrenze, Gerätegrenzen, keine Änderung fremder Daten ohne Sicherung.
- **Erschließen aus dem Werkzeug selbst** (Nutzer 13.12.2026): Wissen über ein Werkzeug stammt aus seiner Schnittstelle (API-Spezifikation, Befehls- und Auswahllisten, Versionsangabe) und aus Sonden mit bekannter Wahrheit. Anleitungen, Foren und Videos werden nicht mehr gebraucht. Sie sind höchstens ein Hinweis auf eine Prüffrage, nie ein Beleg.

### I. Sweep-Prüfung am Messabend: O1 und Astra (22.12.2026)

Ziel ist, eine Störung zu bemerken, solange das Mikrofon noch an derselben Position steht.
O1 und Astra prüfen den parallelen Mitschnitt unabhängig voneinander.

**Erster Einsatz mit REW.** In allen vier Wohnzimmerblöcken (B1–B4) und beim manuellen
SAXX-Vorab-Check dient O1 ausschließlich der Beobachtung. Schutzgrenzen, Abbruchregeln und
REW-Warnungen haben Vorrang. Eine Audioauswertung kann keine dieser Prüfungen aufheben.

- **O1** (`o1_pruefung.py`, `o1_live.py`) liefert bei aktivem Mitschnitt live Hinweise je Sweep.
  Die Liste `sweep_dateien.json` bleibt leer (`[]`) oder fehlt. Vorhandene Einträge unverändert
  lassen und die Abweichung vor dem Start klären. O1 enthält sich auch in B1 und B4.
  Erwartet wird `nicht_beurteilbar` mit „Sweepbereich nicht validiert“. Ein möglicher
  Clipping-Hinweis bleibt sichtbar. Weder die Enthaltung noch ein Widerspruch zu Astra bewirken
  eine automatische Freigabe, Verwerfung oder Wiederholung.
- **Astra** prüft vor jedem Mikrofonwechsel und nach der letzten Position die gespeicherten WAVs.
  Brummen und Rascheln sind bei REW-Sweeps nur Hinweise. Für diese Anregung ist die Trennschärfe
  des Verfahrens noch offen. Klopfen und Scheppern werden protokolliert. Bei Clipping oder
  Aussetzern die Stelle im Mitschnitt prüfen und mit Klaus die Ursache und eine mögliche
  Wiederholung der betroffenen Vergleichsgruppe klären. Fehlende oder unvollständige Aufnahmen
  bleiben offen. Bei einer Pause Auftrag und Position sichern.

**Was der Blindtest belegt.** A0-a mit dem Laptop-Mikrofon (20.12.2026) verwendete eine andere
Anregung. O1 erkannte Brummen, Rascheln und Clipping, Astra zusätzlich Aussetzer. Beide verfehlten
das Kriterium für Klopfen. Diese Ergebnisse gelten für das geprüfte Material. Vor Block 1 bleiben
die Wiederholung von A0-a mit dem UMIK und die Prüfung des parallelen Mitschnitts mit REW erforderlich.
Sie geben O1 für REW-Sweeps noch nicht frei.

**Warum auch B1 und B4 offen sind.** O1 trennt den erwarteten Sweep, seine Harmonischen und den
Nachhall von Störgeräuschen. Die Frequenzmaske setzt einen Verlauf von 20 bis 20 000 Hz voraus.
Die Planwerte in REW belegen weder den tatsächlichen Verlauf noch die Dauer der Anregung in der WAV.
Auch eine passende Prüfsumme belegt nur die Identität der Datei. Nach dem ersten Einsatz folgen
der REW-Export (K-D) und die unabhängige Prüfung von Verlauf, Vorlauf, Nennlänge, WAV-Länge und
Maskenabdeckung mit echter REW-Anregung. Vor einer Entscheidungsrolle sind die betroffenen
Störungsklassen erneut zu validieren und freizugeben. O1 bleibt eingefroren. Jede Änderung seines
Verhaltens erfordert einen neuen Blindtest A0-a mit neuem Material.

**Prüfweg bei aktivem Mitschnitt** (#258, F1–F4). Die Detektoren für Clipping, Aussetzer,
Transienten und Brummen bei 50/100/150 Hz verwenden vorab festgelegte Schwellen.
Für die Referenz 10 s Ruhe und drei Sweeps P01_L aufnehmen.
Je Sweep gibt es einen eigenen Empfänger (`O1Live.empfaenger()`).
`O1Live.urteil` prüft das vollständige Mitschnitt-`Ergebnis`. Die Stückfolge muss lückenlos
von 0 bis n−1 reichen (n ≥ 1). Kein Überlauf je Stück oder insgesamt, keine Empfänger- oder
Quellfehler, vollständiger Empfang, mindestens 1 s Vorlauf und 1,2 s Nachlauf. Bei Fehlern gilt
`nicht_beurteilbar`. O1 selbst verlangt mindestens 9 s Ruhe und drei Referenz-Sweeps.
Die geführte Sitzung verlangt mindestens 10 s Ruhe.

#### Audiobeobachtung in der geführten Sitzung (#147)

Die Sitzung läuft im Modus `beobachten`. Die Prüfungen für Aufnahme, Übernahme und Fortsetzung
bleiben wirksam. Die folgenden Schritte gelten für geführte Blöcke mit Audiobeobachtung.

1. Für `wohnzimmer` die bisherigen CLI-Argumente von `python -m spatial_analyzer.guided_session` um
   `--audio-sweep <Prüfsweep.wav> --audio-geraet <Eingangsindex>` ergänzen. Der Messrechner braucht
   `sounddevice` im Shared-Modus. Ohne diese Argumente bleibt das Mikrofon für die Begleitaufnahme aus.
   Der Modus ist im Trockenlauf und beim Stabilitätstest gesperrt.
2. Für den Mitschnitt ist weiterhin eine passende Sweep-WAV des jeweiligen Blocks erforderlich
   (logarithmisch, mono, 48 kHz). Beim Fortsetzen gilt der Block des Manifests. In `referenzen.json`
   steht der Plan als `sollbereich_hz`. **Beim ersten Einsatz** in
   `~/Documents/Spatial-Kampagnen/Messwege/sweep_dateien.json` keinen Export eintragen.
   Ohne Eintrag bleiben `sweep_datei_belegt: false` und `sweepbereich_hz: null`. Die WAV-Prüfung
   durch Astra bleibt aktiv. Dateiformat, Signal und Referenzen werden weiterhin geprüft.

   **Späterer Nachweis nach K-D.** Die UTF-8-Datei enthält eine JSON-Liste unabhängig geprüfter
   REW-Exporte. Pro Eintrag verlangt der aktuelle Code `bereich_hz` (z. B. `[20, 20000]`),
   `samples` (bei 512k derzeit genau 524288 Mono-Samples) und `sha256` (64 kleine Hexzeichen über
   die vollständige WAV). Die tatsächliche Länge des REW-Exports ist noch zu prüfen. Jede Kombination
   aus Bereich und Länge sowie jeder Hash darf nur einmal vorkommen. Vor dem Eintragen Herkunft,
   Frequenzverlauf und Länge unabhängig bestätigen. Die Auswahl einer WAV allein genügt dafür nicht.

   Nur wenn Plan, Länge und Datei übereinstimmen, steht der Bereich als `sweepbereich_hz` bei den Referenzen.
   Vor der Anzeige von O1 und der Übernahme ins Manifest müssen zusätzlich die REW-Werte vor und nach
   dem Versuch zu Bereich und Länge des Blocks passen, auch bei manueller Startprüfung. Fehlt einer
   der Nachweise, bleibt `sweepbereich_hz` am Versuch leer (`null`). Auch bei belegten 15–2000 Hz
   enthält sich O1.

   **Vor der Aufnahme** offene WAV-Aufträge abschließen. Auch beim Fortsetzen den REW-Bestand,
   freie Plätze für den restlichen Plan plus drei Referenzen, Mikrofon und Kalibrierdatei prüfen.
   Die Audiobeobachtung braucht eine bestätigte Java-Messkette. Eingangsnamen, Pegelplan, SPL- und
   Clipping-Abbruch prüfen. Erst dann mit `ja` bestätigen und mindestens 10 s Ruhe aufnehmen.

   Am P01 drei Referenzen links messen. Jeweils auf die einzelne Aufforderung warten, genau eine
   Messung manuell in REW starten und erst nach Sweep-Ende Enter drücken. Vor und nach jeder
   Referenz gelten die Prüfungen für P01 links im jeweiligen Block mit akustischer Timing-Referenz
   links, 512k, Blockband und bestätigtem Pegel und Schutz. Zwischen den beiden Bestandsabfragen
   muss genau eine neue UUID hinzukommen und der bisherige Bestand erhalten bleiben.

   `referenzen.json` hält die Rolle `Referenz` und die ermittelte UUID je Versuch fest. Die UUID
   gilt nur in dieser REW-Sitzung. Die Referenzen gehören zum Ausgangsbestand des Messplans.
   Sie erhalten keine Planeinträge und gehen nicht in den Import ein. Die Startkontrolle vor dem
   ersten regulären Sweep erfolgt erneut. Bei Abbruch oder Fehler in der Referenzreihe bleiben die
   Aufnahmen erhalten, die Gruppe bleibt ungültig (`gueltig: false`) und O1 bleibt aus. Ursache
   klären und bei Fortsetzung alle drei Referenzen in einer neuen Gruppe aufnehmen.

   **Vor dem ersten Plansweep jedes Blocks und nach jeder neuen Referenzreihe** prüft Astra
   die drei WAVs der aktuellen Gruppe einzeln und unabhängig von O1 auf den erwarteten Sweep.
   `gueltig: true` dokumentiert den Abschluss der technischen Prüfungen. Es belegt keinen
   Sweep im Mitschnitt. Reines Rauschen kann die Startkorrelation erfüllen (#147, Seed 304,
   K-D2). Klaus wartet vor dem manuellen Start in REW auf das Ergebnis, auch wenn Spatial
   bereits „Mitschnitt läuft“ anzeigt. Fehlt ein Sweep oder bleibt der Inhalt unklar, pausieren,
   die Gruppe erhalten und mit Klaus nach Klärung alle drei Referenzen wiederholen.
   Dafür die Originale `P01_L_1.wav` bis `P01_L_3.wav` neben `referenzen.json` prüfen.
   Der WAV-Auftrag für die Messposition enthält diese Dateien nicht.
3. Beim Messplan erst nach „Mitschnitt läuft“ messen. Jeder Versuch hat einen eigenen Empfänger und eine
   eigene WAV mit JSON-Protokoll unter `<Manifeststamm>_audio/<Gruppe>/`. O1 prüft die Live-Stücke.
   Nur übernommene Versuche erhalten einen optionalen Eintrag `entries[].audio` im V2-Manifest.
4. Vor dem Positionswechsel und nach der letzten Position das Mikrofon stehen lassen. Astra den angezeigten
   lokalen Ordner `Astra/<Auftrag>/` mit den WAV-Kopien geben. Die Übergabe erfolgt von Hand.
   Für jede WAV genau eine Zeile in `A0_URTEILE_ASTRA.csv` (UTF-8, A0-a-Format) ablegen.

   ```text
   datei;urteil;art;start_s;ende_s;sicherheit;bemerkung
   ```

   Enter prüft die CSV und die WAV-Prüfsummen. Eine unvollständige, doppelte oder fremde Antwort wird
   abgelehnt. `s` speichert eine ausstehende Antwort und pausiert. Auch `q` pausiert. Das Manifest enthält die Wartezeit
   je Auftrag in Sekunden (derselbe Wert je zugehörigem Sweep, nur einmal je Auftrag zählen), beide Urteile,
   den CSV-Hash und den Widerspruch zwischen sauber und gestört. Nicht beurteilbare Aufnahmen bleiben so markiert.
5. Bei `--resume` beide Audioargumente erneut angeben. Offene Positionen zuerst abschließen, danach für
   verbleibende Messungen eine neue Referenzreihe aufnehmen. Ein offener Auftrag sperrt den Positionswechsel
   und die Fortsetzung ohne Audioargumente. Manifest und gleichnamigen Audioordner zusammen aufbewahren.
   Beim Laden müssen Messname, Position, Kanal, Zuordnung zum Auftrag und Prüfsummen der Originale und
   WAV-Kopien übereinstimmen. Eine WAV darf auch unter anderem Namen nur einmal verwendet werden.
   Für abgeschlossene Aufträge prüft Spatial die gespeicherten Antworten einschließlich Widerspruch und
   CSV-Prüfsumme gegen die Antwortdatei. Eine neu eingetroffene CSV wird erst mit Enter übernommen.
   Ältere Sitzungen ohne Audioeinträge benötigen keinen Audioordner.

### G. Offene Punkte (als GitHub-Issues im neuen Repo anlegen)
1. Lesende Prüfung der REW-API-Metadaten auf aktive FDW-/Window-Kennzeichnung.
2. Kalibrierung des Reflexions-Schwellenwerts (`ETC`) anhand realer Wohnzimmer-Messdaten.
3. Klärung eines optionalen späteren Car-Audio-Exports (`Mosconi-DSP` mit Laufzeit in `ms`/`cm` und Phasentabelle).
4. Validierung des `.mdat`-Parsers mit einer echten, unveränderten REW-`.mdat`-Datei aus unserem Bestand sowie Abgleich gegen REW-Text-Exporte (spätestens ab März 2027).
5. Export-Review PR #81 (03.12.2026), ungeprüft: Die Sperrzeile ist nur für den KEFplayer belegt (er lehnt sie ab), keine universelle Schutzmaßnahme. Wie Equalizer APO die Sperrzeile `NICHT_FREIGEGEBEN:` einer Sichtungsdatei behandelt (Annahme: unbekannte Zeile wird ignoriert); die `Preamp`-Zeile bleibt dort aktiv, kann aber nur absenken (Filter `OFF`) und bleibt deshalb vorerst stehen.
6. ~~REW-Filterübernahme: Umgang mit exakten Doppelten.~~ Entschieden 04.12.2026: `rew_filters.py` übernimmt exakte Doppelte standardmäßig beide (REW-Semantik, Wirkung addiert sich) und meldet sie; entfernt wird nur mit ausdrücklicher Bestätigung (`drop_exact_duplicates=True`). Die Anbindung an Produktivcode muss diese Bestätigung als bewusste Nutzerentscheidung führen.

**Geführte Messkampagne, Stufe 1 Vorbereitung (`messkampagne.py`, 13.12.2026):** Spatial prüft den Sollzustand einer Kampagne: Abtastrate, Geräte, Kalibrierdatei, Generatorpegel −12 dBFS, reihenspezifischen SPL- und Clipping-Schutz, Sweep und Timing-Referenz.
- **Was Spatial selbst setzt:** alles, was laut Werkzeugprofil belegt per API setzbar ist. Das läuft über `RewWorkspace.setze`: sichern, zurücklesen (bei verzögerter Übernahme bis 5 s), am Ende wiederherstellen.
- **Was der Mensch tut:** Die Einstellungen unter `/measure/*` sind ohne REW Pro gesperrt. Sie sagt Spatial als einzelnen Handgriff an und prüft sie danach per Lesezugriff. Nicht belegte Funktionen fallen automatisch auf den Handgriff zurück.
- **Start:** Die Kampagne startet erst, wenn kein Punkt mehr offen ist.

**Stufe 2 Messen (13.12.2026):** Je Position wird ein Handgriff angesagt. Danach wartet Spatial auf genau eine neue Messung und prüft sie sofort, nur lesend: Rauschabstand ≥ 20 dB (Arbeitshypothese), 48 kHz, Timing-Referenz wie vorgegeben, kein FDW/MTW, Kette weiter im Sollzustand. Das Urteil lautet „gut“ oder „wiederholen“ mit dem Grund in einfachen Worten, nach höchstens 3 Versuchen Abbruch der Position. Die Messung gehört dem Nutzer und wird nicht verändert. Aufruf: `python -m spatial_analyzer.messkampagne`.

**Stufe 3 Auswertung (`kampagne_auswertung.py`, 13.12.2026):** Die Auswertung ist beschreibend, ohne Korrekturvorschlag. Bei mehreren Positionen steht zuerst die Streuung je Frequenzbereich. Liegen alle Messungen an derselben Stelle, wird die Wiederholbarkeit bewertet.
- **Bezug:** Jede Kurve wird auf ihren Pegel zwischen 500 Hz und 2 kHz bezogen. Der Gesamtpegel-Unterschied steht getrennt.
- **Grenzen:** 3 und 6 dB, beides Arbeitshypothesen.
- **Mittelung:** Ein Mittel mit Phase über Positionen ist ausgeschlossen. REW-Mittelwerte werden erst genutzt, wenn ihre Definition belegt ist.
- **Daten:** Frequenzgang ohne Abrufparameter. Raster, Glättung und IR-Fenster jeder Messung stehen im Bericht.
- **Bericht** · Neue Kampagnenberichte und Teilberichte liegen unter `~/Desktop/HiFi-Projekt/Spatial-Kampagnen`. Mit `--berichtordner` lässt sich ein anderes Ziel wählen. Bereits gespeicherte Berichte, Messwege und Gerätevorgaben bleiben an ihrem bisherigen Ort.
- **Fehlversuche:** Sie werden sofort aus REW entfernt; ihre Kennwerte bleiben im Protokoll.

**Stufe 4 Vorher/Nachher-Vergleich (`kampagne_vergleich.py`, 14.12.2026):** Wirkungskontrolle zwischen zwei gespeicherten Kampagnenberichten, nur lesend und ohne REW. Die Ausgabe ist beschreibend (lauter/leiser/keine belegte Änderung), ohne Wertung und ohne Korrekturvorschlag.
- **Erst die Datengrundlage:** Beide Auswertungen müssen beurteilbar sein und dieselbe Art, Kalibrierdatei, dasselbe Raster, dieselbe Glättung und dieselben IR-Fenster haben, bei Positionen auch gleich viele. Frequenzbereiche mit Grenzen und Bezugsband müssen übereinstimmen (Bezugsband steht seit 14.12. als `bezug_hz` in der Auswertung; ältere Berichte gelten als 500 Hz–2 kHz). Seit 14.12. stehen Ausgang, Eingang, Timing, Positionen und REW-Version als `geraete` im Bericht; Abweichung sperrt, Fehlen ist ein Hinweis. Sonst gibt es keinen Vergleich.
- **Änderung je Bereich:** Mittel der Relativpegel nachher minus vorher, Bezug 500 Hz–2 kHz wie Stufe 3. Gesamtpegel und Änderungen im Bezugsband sind nicht Teil des Vergleichs.
- **Belegt nur über der Schwelle:** Größtes von Streuung vorher, Streuung nachher, 1 dB (Arbeitshypothese) und, falls angegeben, Betrag des Nullvergleichs.
- **Nullvergleich:** Zwei Kampagnen ohne Änderung, neu aufgebaut (`--null A B`). Grund: Die Streuung innerhalb einer Kampagne erfasst die Aufbau-Streuung nicht. Beleg 14.12.2026: zwei JBL-Funktionstests ohne bewusste Änderung zeigten Bass −2,2 dB bei 1 dB Schwelle. Ohne Nullvergleich ist jedes Urteil „VORLÄUFIG“. Fehlt dem Nullvergleich in einem Bereich ein Wert, lautet das Urteil dort „keine Daten“ (fail-closed).
- **Identitätsprobe:** Ein Bericht gegen sich selbst ergibt in jedem Bereich 0,0 dB und „keine belegte Änderung“ (real geprüft 14.12.2026).
- Aufruf: `python -m spatial_analyzer.kampagne_vergleich [vorher.json nachher.json] [--null A B]`; ohne Dateien die zwei neuesten Berichte im gleichen Projektordner. Mit `--ordner` lässt sich ein anderer Ordner wählen, etwa `~/Documents/Spatial-Kampagnen` für ältere Berichte. Der Vergleich ergänzt eine einzelne Datei im neuen Ordner nicht automatisch durch einen älteren Bericht.
- **Erstbeleg 14.12.2026 (JBL Clip 5, Laptop-Mikrofon, Läufe 082143/082437/082930):** Der Nullvergleich (Lautsprecher an der Wand hochgehoben und zurückgestellt) ergab zwischen 60 Hz und 10 kHz höchstens 0,6 dB, im Tiefbass 3,2 dB. Der Wand-Effekt (20 cm näher an die Wand) ist damit belegt: Bass +3,2 dB, Grundton +4,1 dB, Mitten −2,7 dB, Höhen −3,1 dB, Brillanz −2,7 dB; Tiefbass nicht belegt. Die Mindestschwelle von 1 dB bleibt.

**Ablauf-Korrekturen nach Nutzertest (14.12.2026):**
- **Feste Lautstärke:** Die erste Position dient als Pegelprobe. Ab der ersten guten Messung rät Spatial nie mehr „lauter stellen“, sondern Ruhe herstellen und wiederholen oder neu starten. Vorher stand der Rat mitten in der Kampagne im Widerspruch zur Checkliste und hätte die Vergleichbarkeit zerstört.
- **Messung vor Enter:** Misst der Nutzer in REW, während Spatial noch auf das Enter der Checkliste wartet, kommt eine Warnung: Diese Messungen zählen nicht und bleiben unverändert in REW.
- **Fenster:** REW und Spatial werden gleich nach dem Verbindungsaufbau nebeneinander angeordnet, nicht erst nach der Checkliste.
- **Strg+C:** Abbruch mit kurzer Meldung und Exit 130 statt Traceback. Der Workspace setzt seine Einstellungen beim Verlassen zurück. Die Meldung sagt nur, was das Protokoll belegt: zurückgesetzt, unvollständig (mit Fehlern) oder Abbruch vor dem Aufräumen (in REW prüfen).
- **Knappe Pegelprobe:** Ist die erste gute Messung knapp, nennt Spatial die letzte Gelegenheit zum Lauterstellen (Strg+C, lauter, neu starten).

### Vorab-Check 16.3 und Vollständigkeit

Das Modul `spatial_analyzer.vorab_check` liefert Zwischenergebnisse für die Durchführung.
Ein Vorschlag für Block 2 und 3 braucht die folgenden Nachweise im geladenen Satz.

1. Je drei getrennte Phasenkorrektur-Messungen EIN und AUS mit Nummern 1 bis 3.
2. Alle sechs HP/LP-Kombinationen bei 135° und die 90°- und 180°-Varianten am bestplatzierten Paar.
3. In Stufe 2 jeweils neu gemessene, identische Kandidaten an P01 und P04.
   Regulär sind das die besten drei oder die besten vier bei zusätzlicher Erhebung von Platz vier.
   Im vorab gewählten Modus `--pilot` sind alle acht erforderlich. Bei fehlenden oder abweichenden
   Kandidaten gibt es keinen Vorschlag. Bei begonnener unvollständiger Stufe 2 endet die CLI mit Code 2.

Die Rechenfunktionen für Taltiefe, Gleichstand und Einzelvergleiche bleiben unverändert.
Die Prüfung erkennt Lücken anhand der Namen. Sie belegt weder den tatsächlichen Zustand noch die
Identität oder zeitliche Zusammengehörigkeit der Messungen. Diese separat anhand der Originaldaten
prüfen. Der Kontrollcheck am offenen Port dokumentiert den Vergleich und ändert die Auswahl nicht.

## 4. Dein konkreter Start-Auftrag für Phase 1
Bitte richte jetzt das Repository `Klaus-ctrl-prog/Spatial-Analyzer` sauber ein und setze **Phase 1** um:
1. Lege die Projektstruktur (`spatial_analyzer/`, `tests/`, `docs/`, `pyproject.toml`, GitHub-Actions-CI für Ubuntu & Windows unter Python 3.12) an und speichere diese Spezifikation als `docs/SPECIFICATION.md`.
2. Implementiere das Kern-Datenmodell (`Measurement`, `FrequencyGrid`, `RoomModel`) und den **schreibgeschützten REW-API-Client (`GET` only)** inkl. `UUID`-Adressierung, Big-Endian-Float32-Dekodierung und `96-PPO`-Glättungs-Kennzeichnung.
3. Implementiere den **eigenen Python-`.mdat`-Parser** (nach `secs-mdat`-Spezifikation mit Pflichtfeldprüfung, Versions-Fallback, `AllocationBudget` und Sweep- vs. RTA-Erkennung).
4. Implementiere die **R160-Raster-Interpolation** (ohne Extrapolation, `NaN`-sicher) und **beide energetischen Mittelungsverfahren (Variante A & B)** getrennt für `L` und `R` inklusive Streuungsmetriken.
5. Schreibe vollständige Unit- und Regressionstests für alle Module von Phase 1, prüfe die CI und melde den Abschluss von Phase 1 zur Freigabe.


### Unterbrechen und Fortsetzen (#273, #280)

Bei `--resume` und `--resume-latest` gilt der gespeicherte Modus. Eine echte
Messreihe lässt sich nur ohne `--dry-run` fortsetzen, ein Trockenlauf nur mit
diesem Schalter. Eine ältere Datei ohne Modus bleibt lesbar. Die Fortsetzung
stoppt bei fehlendem oder abweichendem Modus vor der Suche nach REW und
vor Änderungen an Manifest, Integritätsdatei oder Notizen. Für einen neuen
Trockenlauf eine eigene Datei wählen.

Das Manifest speichert den Ablauf. Vor dem Schließen von REW die Messungen
mit **Save all** in die vorgeschlagene .mdat sichern. Beim Fortsetzen die
Mikrofonposition, Lautstärke, Stopfen und Tür prüfen. Fehlende UUIDs nach
dem Laden erneut prüfen oder ausdrücklich mit `w` ohne sie weiterarbeiten.
Ein Wiederfinden per UUID allein belegt keine Identität. Bei einer längeren
Pause die angefangene Position neu messen. Eine Unterbrechung im B-Tripel
an P01 sperrt weiterhin die Summenprüfung.

Für A1 steht zusätzlich `rew_provenance.a1_fr_sha256` im Eintrag. Der Hash
umfasst Frequenzraster und SPL (jeweils Form und float64 Little Endian).
Nach der Pause wird A1 nur bei eindeutiger UUID, identischer IR samt
Zeitbezug, gleichem Datumsfeld und unverändertem Frequenzgang verwendet.
Fehlt der Nachweis, auch in alten Manifesten, oder passt das Raster nicht
zu A2, steht „Drift nicht geprüft“ bei A2 in QC und Notiz.

Beim atomaren Ersetzen einer Datei wird nur PermissionError bis zu sechs
Mal erneut versucht (insgesamt zwei Sekunden Wartezeit). Die Ablage von
Manifest und Integritätsdatei ist weiterhin kein gemeinsamer atomarer
Vorgang. Bei dauerhafter Sperre den letzten gespeicherten Schritt prüfen.

### Mikrofonkalibrierung und Ausrichtung (#279)

Die geführte CLI prüft vor jedem Sweep die vorhandene REW-Messkette. Beim
ersten Einsatz den Dateinamen und ggf. die Seriennummer mit dem Mikrofon
abgleichen. Die Ausrichtung angeben (0° zum Lautsprecher, 90° nach oben)
und mit `JA` bestätigen. Der Dateiname allein beweist die Ausrichtung nicht.
Eindeutige Kennungen wie `_90deg` müssen zur Bestätigung passen. Eine
Datei ohne Kennung erfordert die manuelle Zuordnung. Die physische Lage
und die Seriennummer des angeschlossenen Mikrofons bleiben Nutzerangaben.

Die Bestätigung liegt je Treiber, Eingang, Kanal und Abtastrate lokal unter
`~/Documents/Spatial-Kampagnen/Mikrofon/`. Eine neue Reihe kann mit
`--mic-ausrichtung 0` bzw. `--mic-ausrichtung 90` die Richtung vorgeben.
Bei Änderung erneut bestätigen. Bei Wechsel der Seriennummer oder zwischen
mit und ohne Datei anhalten und nach Prüfung mit `--mic-neu` eine neue
Reihe starten. Bei Fortsetzung gilt immer die ursprüngliche Bestätigung.
Alte Manifeste mit abgeschlossenen Messungen behalten ihre bisherigen
Prüfungen. Eine nachträgliche Bestätigung für diese Messungen ist ausgeschlossen.

Ist keine Datei geladen, pausiert die CLI bei leerer Antwort. Nur ausdrücklich
`OHNE` erlaubt eine unkalibrierte Diagnose. Der Import verlangt dann für jede
Messung dieselbe bestätigte Kette, Ausrichtung und `micCalPath` gleich
`No cal file`. Fehlende Metadaten genügen nicht. Das optionale V2-Feld
`mic_calibration` enthält Eingangs- und Pfadfingerabdruck, Dateiname,
Datei-SHA-256, Modus, Bestätigung, ggf. Seriennummer und Ausrichtung.
Je Eintrag steht die Ausrichtung in `rew_provenance.mic_orientation_deg`.
Der Datei-Hash erfasst den lokalen Stand, nicht den internen REW-Speicher.

Ohne Kalibrierung bleiben Modenfrequenzen und Abklingzeiten nutzbar.
Absoluter Klangverlauf, Zielkurve, Höhen und Tiefbasspegel sind nicht
belastbar. Status je Messung und insgesamt `EINGESCHRAENKT`, keine
Filterfreigabe. Der Vergleich warnt bei verschiedener oder unbelegter
Ausrichtung oder Datei. Für Vorher/Nachher dasselbe Mikrofon am selben
Ort verwenden. Die Prüfung der übrigen Startbedingungen folgt in #278.

### Pegelplan der Messkampagne ab 18.12.2026

Eine persönliche feste dB-Obergrenze entfällt. Die Schutzgrenze ist kein Zielpegel.
Vorab den niedrigsten für den Messzweck brauchbaren Pegel ermitteln. Dauer, Reserve für Summation,
Position und Unsicherheit sowie Grenzen der Geräte und der anwesenden Personen separat prüfen.
Die [REW-Hilfe zum Messschutz](https://www.roomeqwizard.com/help/help_en-GB/html/makingmeasurements.html)
beschreibt die getrennten Abbrüche für SPL und Clipping. Eine Grenze oberhalb des messbaren Bereichs
kann die Kette nicht schützen.

Die CLI von messkampagne erwartet zwei positive ganze Zahlen in dB SPL. Bei fehlenden Argumenten fragt sie vor dem REW-Kontakt nach.

- `--messgrenze-db` ist die belegte obere Messgrenze der konkreten Eingangskette vor Clipping. Bei Bedarf konservativ abrunden.
- `--schutz-db` ist die vorab geplante niedrigere Abbruchgrenze der Reihe. Im REW-Messdialog müssen exakt dieser Wert, SPL-Abbruch, Clipping-Abbruch und die drei Warnungen aktiv sein.
- Ohne belegte Werte leer lassen und abbrechen. Die Software prüft die Relation und die REW-Antworten, kann die eingegebenen physikalischen Grenzen und die Exposition der Personen nicht verifizieren.
- Vor der Startanweisung und nach jedem erkannten Sweep erneut prüfen. Bei Wechsel stoppen. Die Messung wird manuell ausgelöst. Zwischen den Abrufen bleibt der Zustand unbeobachtet.
- Ohne Mikrofonkalibrierung nur Funktionstest mit extern geprüftem Pegel. Keine akustische Freigabe. Der Bericht enthält beide Planwerte. Die separate guided_session gibt Hinweise, sie erzwingt diesen Abgleich nicht.
- Das Werkzeugprofil bleibt unverändert. Keine neue Steuerung, keine automatische Schutzanhebung, keine Freigabe für eine zuvor gesperrte REW-Funktion.

Die Eingabeprüfung erkennt auch grobe Einheitenfehler, etwa 990 und 999 dB trotz richtiger Reihenfolge.
Für diesen Raumakustik-Einsatz werden Schalldrücke ab einer Standardatmosphäre als unplausibel verworfen.
Grundlage sind der [Schalldruckbezug von 20 µPa](https://www.osha.gov/otm/section-3-health-hazards/chapter-5)
und [101 325 Pa je Standardatmosphäre](https://www.nist.gov/pml/special-publication-811/nist-guide-si-chapter-5-units-outside-si).
Dieser Test erkennt nur grobe Eingabefehler. Auch kleinere Werte können falsch oder gefährlich sein.
Die fachliche Prüfung der konkreten Messkette und der Exposition bleibt erforderlich.

### Startprüfung der geführten Sitzung (#278)

Der CLI-Start für die Wohnzimmerblöcke 1–4 und Sitzung 2b vergleicht bei Java
vor dem ersten Sweep und beim Fortsetzen die mit GET gelesene Kette. Geprüft
werden 48 kHz, akustische Referenz links, 512k sowie 20–20000 Hz in Block 1/4
und 15–2000 Hz in Block 2/3 und 2b. Die Schutzprüfung verwendet die beiden
eingegebenen Grenzen des Pegelplans und dieselben Flags wie die Messkampagne.
Der aktive Ausgangskanal darf planmäßig wechseln. Pro Messweg werden
Eingang und Kanal, Ausgang, Kalibrierung, Ausrichtung und Pegel bestätigt.
Bei Abweichung anhalten und prüfen. Eine neue Kette darf keinen begonnenen
Durchgang umdeuten. Keine REW-Einstellung wird gesetzt.

Bei direkten Java-Sweeps der Wohnzimmerblöcke 1–4 gilt für jeden Versuch
der Ausgang des aktuellen Schritts (L, R bzw. L+R für LR). Die akustische
Timing-Referenz bleibt links. Vor dem Sweep bei Abweichung die Einstellung
in REW korrigieren und erneut prüfen. Nach dem Sweep verhindern fehlende,
widersprüchliche oder geänderte Angaben die Übernahme. In Manifest V2 hält
`rew_channel_before` Treiber, Ausgang, Referenzkanal und Timing-Modus vor
dem Sweep fest. `rew_chain` enthält die Werte danach.

Import und Summenprüfung gleichen jeden Eintrag mit seiner Rolle ab.
Nur zwischen belegten Schritten darf der Ausgang planmäßig wechseln.
Ohne Nachweis bleibt der Import eingeschränkt und die Summe unbewertbar.
Das gilt auch für ältere Einträge ohne Vorabwerte. Die Abfragen belegen
zwei Zeitpunkte. Änderungen dazwischen mit anschließender Rückstellung
und die physische Kanalzuordnung lassen sich so nicht erkennen.

Die optionale Liste `start_checks` in Manifest V2 protokolliert die
Startprüfung. Bei älteren Manifesten ohne bestätigtes Mikrofon bleibt die
bisherige Prüfung bestehen. Windows-Pegel werden nur bei eindeutigem,
aktivem Endpunkt der richtigen Richtung verglichen. Der Vergleich ist
ein Hinweis. Bei Java gehören Eingangshochpass, Invertierung und die eindeutige
L/R-Zuordnung (Index und Hardwarekanal) zur bestätigten Kette. Ein aktiver
Hochpass wird beim Bestätigen ausdrücklich angezeigt. Die Zuordnung belegt
keine physische Verkabelung. ASIO wird weiterhin von Hand geprüft.

Das Fenster zeigt den erkannten REW-Port in der Vorbereitung. Start und
Fortsetzung prüfen genau diesen Port nochmals auf eine eindeutige Instanz.
Ändert sich der Port während eines noch laufenden Abrufs, gilt ein bereits
erfolgter Klick nicht für den neuen Port. Die automatische Suche bleibt für
die nächste Vorbereitung aktiv. Ein vorgegebener API-Port bleibt verbindlich.

Vor Start und Fortsetzung muss das mit GET ermittelte Platzlimit abzüglich
der Anzahl eindeutiger REW-Messungen mindestens die noch offenen Planschritte
abdecken. Ein unlesbarer oder mehrdeutiger Bestand sperrt. Limit, Bestand und
Bedarf gehören zum jeweiligen Manifest-Eintrag und sind keine Eigenschaft des
Messwegs. Bei zusätzlichen Wiederholungen und manuellen Messungen ist der
Platz erneut von Hand zu prüfen.

### Wohnzimmer im Fenster (#284, Stufe 1)

Den Ablauf mit `python -m spatial_analyzer.guided_session --gui --dry-run`
ohne Verbindung, Messung oder Ton testen. Ohne `--dry-run` liest die
Vorbereitung REW über die bestehende Startprüfung. Alle vier Blöcke verwenden
den Plan und die Ein- und Ausgabe der geführten Sitzung. Die Konsole kann
ein begonnenes Manifest mit `--resume` fortsetzen und umgekehrt. Beim
Fortsetzen werden übernommene Schritte mit ihren gespeicherten Befunden
angezeigt. Übersprungene Schritte stehen erneut zur Messung an.

Die Übersicht trennt gelesene Werte, manuelle Bestätigungen und Messwerte.
Ein Kreis markiert offene Werte oder eine noch ausstehende Bestätigung
im Startdialog. Bei einem Windows-Pegelhinweis bleibt der Einstieg in
diesen Dialog möglich. Ohne gültige Vorbereitung bleibt er gesperrt.
Die bestehende Startprüfung liest die Kette vor dem ersten Sweep erneut.
Geänderte Geräte, Kalibrierung, Pegel oder Schutzgrenze erfordern eine
erneute Prüfung. Der manuell abgelesene Testpegel muss unter der
Schutzgrenze liegen. Die KEF-Lautstärke stammt aus der Eingabe.
Die Angaben stehen in `start_checks` unter `selbstpruefung` und
`testmessung`. Ein Geräte- oder Kalibriernachweis ist damit nicht erbracht.

Der Stabilitätstest nutzt `evaluate_stability` mit akustischer Referenz und
einer Streuung unter 0,1 ms. Für den Störabstand gilt der kleinste Wert
von `signalToNoisedB` aus den zugeordneten Testmessungen (`GET /measurements`,
ohne Parameter). Ab 40 dB ist dieser Punkt erfüllt. Fehlt ein Wert, bleibt
er offen. Diese Anforderung an das Fenster ändert keine Analyseschwelle.
Beim Abendwechsel werden die Bestätigungen und Testergebnisse verworfen.

Das optionale lokale Raumprofil `Raum.json` liegt neben `Fenster.json`
unter `Documents/Spatial-Kampagnen` oder im mit `--raumordner` gewählten
Ordner. Alle Längen sind in cm. `dimensions_cm` enthält die Abmessungen
in Richtung x, y und Höhe, `low_height_cm` die niedrige Mikrofonhöhe.
`offsets_cm` enthält je ein Paar aus x- und y-Versatz relativ zu P01 für
P02, P03, P05, P06 und P07. In `Abstaende.json` bleiben die Eingaben zur
erneuten Prüfung erhalten. Ohne Profil werden die Plätze von Hand geprüft.
Raumdaten und Messprotokolle bleiben lokal.

Unter Windows muss genau ein Prozess am gewählten lokalen API-Port
lauschen und genau ein passendes Hauptfenster besitzen. Bei fehlender
Zuordnung manuell mit Alt+Tab wechseln. Während der Aufforderung zum
Sweep ist das Anordnen oder Minimieren gesperrt. Die Auswahl von REW Pro
aktiviert keinen automatischen Sweep. Jeder Sweep wird in REW von Hand
gestartet. Die unabhängige Abnahme am echten Gerät steht aus.

### Sweep-Vorabtest V01 bis V07

Für den normalen Wohnzimmerablauf gilt die Soll-Länge 512k aus `sweep_plan.py`
(Raumdoku 15.9). Die Messkampagne verlangt diese Länge bei der Vorbereitung.
Mit bestätigtem Java-Start prüft die Sitzung vor und nach **jedem** Versuch
Schutzgrenze und Schutzoptionen, den bestätigten Sweep-Pegel in dBFS sowie
Länge und Frequenzbereich des Blocks. Das gilt auch für Sitzung 2b, bei
Wiederholung und nach einer Kanalkorrektur. Maßstab ist der bestätigte
Start der Reihe. Fehlende oder abweichende Werte führen vor dem Sweep
zur Pause und danach zum Verwerfen. Die Abfragen belegen zwei Zeitpunkte.
Bei ASIO oder ohne Startprüfung bleibt die Längenwarnung bestehen.
Der Variantenversuch behält seinen eigenen Plan.

In Block 3 folgt an P01 auf `ABA_A1_L_P01` die Kontrolle `ABA_A1_R_P01`
bei weiterhin stummem Saxx. Nur A1_L dient als Referenz für A2_L.

**Block 3 umfasst ohne Drift 29 Sweeps (Rev. 52, Abschnitte 16.5 und 16.7).**

1. Der geführte Vollplan bietet an P01 bis P07 je A1_L, B_L, B_R und A2_L an.
   An P01 kommen A1_R und B_LR hinzu. Das ergibt 7 × 4 + 2 = 30 Schritte.
2. Ohne Drift A2_L nur an P01 und P04 messen. An P02, P03 und P05 bis P07
   A2_L jeweils überspringen. Damit bleiben 30 − 5 = 25 geführte Sweeps.
3. Anschließend an P08 und P09 jeweils A1_L und B_L von Hand messen.
   Diese vier Sweeps für den Modalfit ergeben zusammen mit den 25 geführten
   Sweeps die geplanten 29. Bei Drift kommen bis zu fünf A2_L hinzu.

Bei einer Pause nach A1_L bietet die Fortsetzung A1_R weiter an. Sobald an
P01 ein B- oder A2-Schritt abgeschlossen ist, lässt die Fortsetzung ein
fehlendes oder übersprungenes A1_R aus. Die Sitzung meldet die fehlende
rechte Kontrolle ohne Saxx und speichert den Hinweis einmalig in
`resume_warnings` (optionale Textliste in Manifest V2). Das gilt auch für
ältere Pläne. Alle bisherigen Einträge bleiben erhalten.

`sweep_plan.py` hält die Reihenfolge A–B–C–B–C–B–A für einen einzigen Ort fest.
Alle Sweeps beginnen bei 15 Hz. A endet bei 2 kHz mit 512k, B bei 20 kHz mit 512k,
C bei 20 kHz mit 1M. Varianten getrennt auswerten. Der JBL-Funktionstest verwendet
L+R am festen Ort. Er belegt keine akustische Eignung am Hörplatz. Ohne Kalibrierung
ist die SPL-Anzeige kein belastbarer Schutz. Pegel vorher extern prüfen.
Vor Beginn und nach jedem Messschritt gelten die Schutzprüfungen der Messkampagne.
Bei fehlendem Nachweis die Reihe abbrechen. Vorherige Sweep-Einstellungen nach der
Reihe von Hand wiederherstellen und prüfen. Der Bericht enthält die Ausgangswerte.
