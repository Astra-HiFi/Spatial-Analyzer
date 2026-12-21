# REW-API: belegte Konventionen

Stand: 21.12.2026, REW 5.40 Beta 156 (API 0.9.9). Bezug: docs/SPECIFICATION.md Abschnitt 3.H.

Diese Datei ist die eine Stelle, an der festgehalten wird, wie sich REW über die API tatsächlich verhält.
Neuer REW-Code, Test-Attrappen und Reviews prüfen dagegen (Regeln E1–E4, todo 19.12.2026).

**Anlass.** Am 19.12. hätte ein G1-Weg am echten REW bei jedem Import versagt, obwohl alle Tests grün waren.
Die Attrappe gab die IR unverändert zurück, REW liefert sie dagegen mal 100. Das Wissen stand seit 28.11.
in einem Code-Kommentar. Am selben Tag fielen zwei weitere solche Fälle auf.

## Regeln

- **E1:** Attrappen bilden nur belegtes Verhalten nach und nennen ihren Beleg.
- **E2:** Jeder neue REW-Weg läuft vor dem Merge einmal live mit bekannter Wahrheit (synthetische IR, danach löschen). Der Beleg steht im PR als `Live-Beleg: docs/belege/…`.
- **E3:** Diese Datei pflegen. Ein neuer Befund kommt hierher, nicht nur in einen Kommentar.
- **E4:** Jedes Review fragt: „Verhält sich die Attrappe wie das echte REW? Woher wissen wir das?“

Ein Eintrag gilt nur für die genannte Version. Nach einem REW-Update ist jeder Punkt erneut zu prüfen (Profilprinzip, `tool_profile.py`).

## Abnahme für G1 bis G7

Bei jedem betroffenen Schritt den alten Prüfstand, frühere Gegenbeispiele und Änderungen
an den Aufrufern nennen. Für E2 wird der geänderte Weg mit bekannter Eingabe am echten
REW geprüft. Version, Port, Commit, Soll, Ist und verbleibende Unsicherheit gehören
zum Beleg. Bei unverändertem Verhalten den passenden früheren Lauf samt Grenzen nennen.
Ein Verweis in der PR-Beschreibung prüft nur, dass die Datei existiert.

| Schritt | E2 und E4 im betroffenen Weg prüfen |
|---|---|
| G1 Zugriff | Profil, Version und Eingang müssen passen. Einen gesperrten Fall vor dem Senden erkennen. |
| G2 Sicherung | Inhalt vor und nach dem Laden vergleichen. Eine falsche Sicherung erkennen. |
| G3 Herkunft | Daten aus der Quelle nachweisen. Abweichende oder fehlende Herkunft darf keine Freigabe liefern. |
| G4 Schnittstelle | Auch geänderte Voreinstellungen erkennen. Portbezug der Beschreibung dokumentieren. |
| G5 API-Abgleich | Einheit und Antwortform belegen. Fehlende Felder offen ausweisen. |
| G6 Lesen | Raster, Bezug und Verarbeitung gegen bekannte Werte prüfen. Eine falsche Skalierung muss auffallen. |
| G7 Schreiben | Nur freigegebene Wege prüfen. Besitz, Rücklesen und Wiederherstellung belegen. Schall erfordert gesonderte Zustimmung. |

E4 fragt, welche Aufnahme die Attrappe stützt und welchen konkreten Fehler der Test
entdecken würde. `rew_konventionen.py` bündelt Abrufpfade, IR-Skalierung, Fehlermeldung
und Statuscodes. Die Gegenprobe in `tests/test_rew_konventionen.py` liest die Aufnahme
von b156 unabhängig davon. Gemeinsame Konstanten allein würden einen gemeinsamen Fehler
verdecken. Neue Erkenntnisse hier ergänzen (E3). Die Profilfreigabe bleibt separat.

## Impulsantwort

| Verhalten | Version | Beleg |
|---|---|---|
| `GET …/impulse-response?normalised=false` liefert `unit: "percent"`, Werte bitgenau `float32(h) * float32(100)` der importierten Samples (48 und 44,1 kHz) | b156 | `rew_rohdaten_b156_20261219.json` → `ir_rueckweg` |
| Ohne Parameter und mit `normalised=true`: Peak auf 1,0 normiert. Für Pegel und Identität deshalb immer `normalised=false` ausdrücklich senden | b154, b156 | Docstring `get_impulse_response`, `ir_rueckweg` |
| Import über `/import/impulse-response-data` mit `startTime 0`: Länge und t=0 beim Rücklesen unverändert | b156 | `ir_detail` |
| Messungen ohne IR: RMS-Mittelwerte und importierte Frequenzgänge. `impulse-response` und `ir-windows` antworten mit HTTP 400 „… does not have an impulse response“ | b156 | `rms_average.ohne_ir` |

## Fenster

| Verhalten | Version | Beleg |
|---|---|---|
| Der Import setzt automatisch Tukey-0,25-Fenster um den Peak | b154, b156 | `fenster`, Memory rew-api-provenance |
| `POST …/ir-windows` wirkt auf die FR. Rechteck über die ganze IR ergibt die FFT der IR, rechts 10 ms ergibt die FFT der bei 10 ms abgeschnittenen IR (p95 4·10⁻⁶ dB) | b156 | `ir_fenster` |
| REW kürzt die rechte Breite auf höchstens `(n − 1 − pk) / fs` und rundet `refTimems` auf das Sample. Rücklesen deshalb mit diesem Maximum bzw. einer Toleranz von 1 Sample vergleichen | b156 | `ir_fenster`, `spatial_live_E2` |

## Frequenzgang und Glättung

Vor der Pegelauswertung muss der Frequenzgang `unit: "SPL"` melden. Das gilt
beim Import vor dem Umrastern sowie für Vorabcheck und Kampagnenauswertung.
Die Sofortprüfung warnt bei falscher oder fehlender Einheit und verwendet
die Kurve nicht für die Driftprüfung. Die IR-Prüfung bleibt möglich.
Auch beim erneuten Laden von A1 wird die Einheit geprüft, da die Prüfsumme
nur Frequenzen und Pegelwerte umfasst.

SPL allein ist kein Kalibriernachweis.
Dies ist auch für eine synthetische, unkalibrierte IR in
[`fr.meta_none`](belege/rew_rohdaten_b156_20261219.json) auf b156 belegt.
Die Kalibrierprüfung bleibt daher unabhängig erforderlich. Die Gruppenlaufzeit
verwendet denselben Decoder mit der Einheit `s`.

`GET /measurements/{uuid}` liefert in diesem Beleg unter `get_doppelte_uuid`
eine UUID im Antwortobjekt. Widerspricht sie der Anfrage, bricht der Import ab.
Fehlt die Kennung, bleibt die Zuordnung auch bei passendem Titel eingeschränkt.
Die zusätzlichen Prüfungen von Titel, IR und Datum gelten weiter.

| Verhalten | Version | Beleg |
|---|---|---|
| `frequency-response?smoothing=None` = FFT der gefensterten IR auf N = 131072, lineares Raster `fs/N`, Phase auf t=0. Konstanter Pegelversatz −3,0103 dB gegenüber `|FFT|` | b156 | `fr_gegen_fft` (p95 3·10⁻⁶ dB, Phase 10⁻⁵°) |
| Ohne `smoothing`-Parameter liefert REW die Glättung, die an der Messung eingestellt ist. Geglättete Antworten haben ein `ppo`-Raster statt `freqStep` | b154, b156 | `rew_smoothing_none_20261219.json` |
| `ppo=48` liefert still 1/24-Glättung, `ppo ≥ 96` 1/48. Für ungeglättete Daten nie `ppo` senden | b154 | Memory rew-api-provenance, Kontrollinstanz E_NEU |
| `rew_client` verlangt bei FR und Gruppenlaufzeit `smoothing == "None"`, `freqStep` vorhanden und kein `ppo` (`_require_unsmoothed`) | Code | `rew_client.py` |

## Messungsbefehle und Prozesse

| Verhalten | Version | Beleg |
|---|---|---|
| Messungsbefehle (`/measurements/{id}/command`) und `process-measurements` laufen meist asynchron (202). Das Ergebnis steht in `/measurements/process-result`, neue Messungen in `results` | b154, b156 | `rew_g5_funktionen_20261219.json`, `rms_average` |
| `process:Smooth` antwortet synchron mit 200 | b156 | `process_smooth` |
| `RMS average` ist das energetische Mittel `10·log10(mean(10^(L/10)))` der ungeglätteten FR der Eingänge (p95 10⁻⁴ dB). Eingänge bleiben unverändert. Das Ergebnis hat keine IR, sein Raster beginnt 16 Bins später | b156 | `rms_average` |
| RT60: T20/T30 rechnen normgerecht, aber ohne Gültigkeitsfeld (T20 bei 25 dB Dynamik 10,2 s statt 0,2 s). EDT/Topt unbrauchbar | b154 | `REW_RT60_VALIDIERUNG.md` |

## Messungen verwalten

| Verhalten | Version | Beleg |
|---|---|---|
| `PUT /measurements/{uuid}` mit `title`: Titel kommt exakt zurück (60 Zeichen, Umlaute). Keine Kürzung über die API | b156 | `umbenennen` |
| GET `/measurements/{uuid}` ohne Parameter: `micCalPath` kann bei fehlender Mikrofonkalibrierung den Text `No cal file` enthalten. Weitere Sprachvarianten sind offen. | b156 | [#279, 14 künstliche Messungen](https://github.com/Klaus-ctrl-prog/Spatial-Analyzer/issues/279) |
| Nie eine vollständige Summary zurück-PUTten: neue Kalibrierpfade laden die Datei. Feldname `micCalPath` (nicht `micCalFilePath`) | b154 | Memory rew-api-provenance |
| `Save all` [Pfad] über `/measurements/command` antwortet synchron (200), `Load` [Pfad] asynchron (202). Rundweg bitgenau inklusive UUID, IR, Fenster, FR und Notizen | b156 | `sicherung_mdat` |
| Bei der Generalprobe den Antworttext von `POST /measurements/command` für die eigene Sicherung mit HTTP 202 und `Load ID N in progress` im selben gesperrten Lauf belegen. Nur die Änderung von `GET /measurements/process-result` auf genau `{"processName":"Load ID N","message":"Completed"}` mit dieser ID ist beim Abschluss zulässig. Die Rohwerte und Prüfsummen bleiben im Protokoll. Bei fehlendem Nachweis, weiteren Änderungen oder fremder ID abbrechen, melden und nichts zurücksetzen. | Prüfvorgabe für b156 | Siehe `sicherung_mdat` für die Dateibefehle. Die ID ist je Lauf neu nachzuweisen. |
| `Load` fügt hinzu und ersetzt nicht. Dieselbe Datei zweimal geladen ergibt Messungen mit gleicher UUID. Laden deshalb nur in eine leere Sitzung | b156 | `sicherung_mdat.doppelladen` |
| Linear importierter Frequenzgang ab 0 Hz: API liefert `startFreq` 0.0 mit `freqStep`. `Save all` schreibt ihn korrekt, nach `Load` meldet REW `startFreq` = 1 Schritt bei gleichen Werten (Achse verschoben). Spatial erkennt das beim Load-Vergleich und stoppt | b156 | `rew_g2_b1b5_b156_20261219.json` F1/F3 |
| `GET /audio/input-cal` enthält `currentInputSelection` = aktuell gewähltes Eingabegerät; wechselt mit jeder Gerätewahl. Für den Voreinstellungsvergleich zählen nur die Kalibrierangaben | b156 | `generalprobe_b156_20261219.json` GP1 |
| `Save all` mit 29 IR à 264 000 Samples: 93 MB in 1,6 s, MDAT-Parser 0,09 s | b156 | `rew_g2_b1b5_b156_20261219.json` |
| `.mdat` aus REW 5.20 ohne UUID bekommt bei jedem Laden neue UUIDs | b154 | Profil b154 `uuid` |

## Messkampagne vor der ersten Messung

`docs/belege/rew_messkampagne_b156_20261220.json` enthält 47 GET-Antworten aus einer leeren
Java-Sitzung am Laptop. Jeder Schlüssel unter `antworten` ist der vollständige Pfad ohne
Abfrageparameter. Zwei Durchläufe lieferten dieselben JSON-Werte. SHA-256 der Datei mit LF
`34f38fe096ee494e39aed79a5760af1e5b08fefac69686fea29292bc61eccad3`.

Auch bei leerem `calFilePath` enthält `/audio/input-cal` die Eingangswahl und
`calDataAllInputs` mit `dBFSAt94dBSPL` und `fullScaleSineVrms`. `/audio/output-cal` enthält
`currentOutputSelection` und `calData.sampleRate`. Die Aufnahme belegt diesen Zustand.
Das Verhalten beim Umschalten des Ausgangs und die Mikrofonkalibrierung bleiben ungeprüft.

Für Abtastrate und Ausgang gilt das jeweilige Werkzeugprofil. `audio_ausgang_samplerate`
ist in b154 belegt und in b156 unbelegt. Die Kampagne fordert bei Abweichungen unter b156
eine manuelle Korrektur an. Der GET-Mitschnitt belegt keine Schreibzugriffe.

## Startprüfung bei Java

REW 5.40 Beta 156, API 0.9.9, GET ohne Parameter, je zweimal identisch
auf 4735 mit leerem Bestand. [Aufnahme vom 21.12.](belege/rew_get_278_b156_20261221.json)
aus Commit f4836d3, übernommen mit #286.

- `/audio/input-options` liefert die booleschen Felder `highPass` und `invert`.
- `/audio/java/output-channel-mapping` enthält die Liste `mapping` mit
  `index`, `hardwareChannel` und `channelLabel`. Beobachtet wurden L (1 → 1)
  und R (2 → 2). Andere Zuordnungen sind damit nicht live belegt.
- `/measurements/max-measurements` liefert direkt eine Zahl (hier 100).
  Das Limit kann nicht aus der Zahl der Einträge in `/measurements` abgeleitet werden.

### Java-Ausgang und Timing je Sweep

Die [Aufnahme vom 20.12.](belege/rew_messkampagne_b156_20261220.json)
enthält für REW 5.40 Beta 156 auf 4735 folgende GETs ohne Parameter.

- `/audio/java/output-channel` liefert `{"channel":"L+R"}`.
- `/audio/java/ref-output-channel` liefert `{"channel":"L"}`.
- `/measure/timing/reference` liefert `"Acoustic"`.

Die [Kanallisten vom 21.12.](belege/rew_java_kanallisten_b156_20261221.json)
bestätigen diese Einstellungen und die zulässigen Kanalnamen. Bei REW
5.40 Beta 156 API 0.9.9 auf Port 4735 ergaben die GETs ohne Parameter
auf Stand `0de3f63` bei leerem Bestand vor und nach dem Abruf folgende Werte.

- `/audio/java/output-channels` liefert `["L","R","L+R"]`. Der Planschritt
  `LR` verlangt in REW den Ausgang `L+R`.
- `/audio/java/ref-output-channels` liefert `["L","R"]`. Im Wohnzimmer
  bleibt der Referenzkanal bei allen drei Ausgängen auf `L`.

Aktiv waren L+R, Referenz L und Acoustic. Die Wechsel auf einzelne Kanäle
wurden offline geprüft. Die Einstellung allein bestätigt weder die physische
Kanalzuordnung noch die erfolgreiche Zeitreferenz einer Messung.

## Instanzen und Schnittstelle

| Verhalten | Version | Beleg |
|---|---|---|
| Eine zweite Instanz bekommt Port 4736, die erste behält 4735. Die Messungslisten sind getrennt, Version und `doc.json` gleich | b156 | `instanzen` |
| Ein zweiter Start über `roomeqwizard.exe -api` bei laufender Instanz erzeugte am 19.12. abends keinen zweiten Prozess. Wie die zweite Instanz entsteht: **offen** | b156 | Opus 19.12. |
| Ob Instanzen ihre Einstellungen teilen: **offen** | – | – |
| `doc.json` (Swagger 2, `definitions`) ist an b156 bitgenau gleich b154. Gleiche Schnittstelle ist aber kein Verhaltensbeleg | b156 | `schnittstelle` |
| Defaults stehen oft nur in der Beschreibung (z. B. „default is the measurement's current smoothing“). Der G4-Fingerabdruck schließt Beschreibungen deshalb ein | b154 | `rew_schnittstelle.py` |
| Messbefehle unter `/measure/command`: `SPL`, `Filtered SPL`, `Impedance…`, `Check levels`, `Cancel`. `/measure/notes` und `/measure/naming` gelten für die nächste Messung. **Alles S3 bzw. unbelegt bis zum Livetest mit Klaus** | b156 (nur gelesen) | `GET /measure/commands` |

## Offen

- Einstellungen zwischen Instanzen geteilt?
- Import-Padding: An b154 war „padded auf 65536“ notiert, an b156 lieferte das Rücklesen genau die gesendete Länge (8192). Maßgeblich ist b156. Ob nur die FFT-Länge gemeint war, ist ungeklärt.
- Der englische API-Text von `timingReference` (siehe REW_540_HINWEISE.md).
