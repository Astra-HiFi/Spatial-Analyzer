# G5 (#233): REW-Funktionen aus #236 und die REW-API (b154)

Stand 19.12.2026, Opus. Beleg: `docs/belege/rew_g5_funktionen_20261219.json`. Die Prüfung lief mit direkten HTTP-Anfragen an REW 5.40 Beta 154, außerhalb von Spatial. Je Lauf wurde eine synthetische Testmessung importiert und danach gelöscht. REW war vorher und nachher leer. Zusätzlich ausgewertet wurden `GET /doc.json` (384 Pfade) und der Quelltext von room-eq-wizard-mcp.

Kategorien: **API** = REW liefert das Ergebnis über die API. **nur GUI** = nur in der Oberfläche verfügbar. **MCP rechnet selbst** = nur der MCP-Server berechnet es. **Gegenprobe** = eine eigene Rechnung in Spatial ist nur als Gegenprobe nötig.

| Funktion | Weg in der API (b154) | Kategorie | Live geprüft | Profil heute |
|---|---|---|---|---|
| RT60, EDT, T20, T30, Topt, C50, C80 | `POST /measurements/{id}/command` mit `Generate RT60` und den Pflichtparametern `octaveFrac`, `filterOrder`; antwortet 202 asynchron, Ende über `/measurements/process-result`; Daten über `GET /measurements/{id}/rt60?octaveFrac=N`, Einstellungen über `/rt60-settings` | API | ja: synthetische T60 ≈ 0,30 s ergibt T20/T30 0,28–0,33 s je Oktave | `rt60` gesperrt |
| D50, Ts | in der `/rt60`-Antwort nicht enthalten | nur GUI, Gegenprobe aus der IR möglich | ja (Feld fehlt) | – |
| Wasserfall (CSD) | `Generate waterfall` (Parameter wie Modus, Slices, Fenster, ppo, Glättung) antwortet 202; die Slices stehen danach in `/measurements/process-result` unter `results["0"]` als Base64 | API, in zwei Schritten | ja: 20 Slices erhalten; Dekodierung und Werte noch nicht geprüft | unbelegt |
| Spektrogramm | `Generate spectrogram`; der Abruf läuft vermutlich wie beim Wasserfall | API, vermutlich | nein | unbelegt |
| Gruppenlaufzeit | `GET /measurements/{id}/group-delay` (`smoothing`, `ppo`) | API | nur Erreichbarkeit (HTTP 200) | unbelegt |
| Excess-Phase | `Excess phase version` erzeugt eine neue Messung (S1), danach werden Frequenzgang und Phase gelesen | API | nein | `excess_phase_version` unbelegt |
| Minimalphase | `Minimum phase version` | API | früher belegt | belegt |
| Alignment | `/alignment-tool/*`: Zuordnung per `uuid-a`/`uuid-b`, also ohne Index; Befehle, `result`, `aligned-frequency-response` | API, setzt globalen Werkzeugzustand (S2 mit Sicherung) | nein | – |
| ETC / frühe Reflexionen | kein eigener Endpunkt | Gegenprobe: ETC in Spatial aus der IR rechnen (#236 R1) | – | – |
| FDW | `POST /measurements/{id}/ir-windows` mit `addFDW` | API | Fenster setzen ist belegt, FDW-Variante nicht | `ir_fenster_setzen` belegt (ohne FDW) |
| Verzerrung | `GET /measurements/{id}/distortion` | API (rew-distortion-analyzer) | dort belegt | – |

## Folgerungen

1. **Fast alles aus #236 liefert die API.** Nur D50 und Ts fehlen. Für #236 R2/R3 ist kein MCP nötig.
2. **Viele Befehle laufen asynchron.** Bei Wasserfall und RT60 heißt das: Befehl senden (202), auf `process-result` „Completed“ warten, Ergebnis abholen. `prozess()` macht das schon so. Messungsbefehle brauchen denselben Ablauf, und Spatial muss vor dem Abholen prüfen, ob Name und ID im Ergebnis passen.
3. **Die Annahme des MCP-Servers stimmt hier nicht.** room-eq-wizard-mcp liest die Wasserfall-Daten direkt aus der POST-Antwort. An b154 kommt dort nur „in progress“ zurück. Auch das spricht gegen MCP.
4. **RT60 bleibt gesperrt** (Validierung siehe `docs/REW_RT60_VALIDIERUNG.md`), bis eine Validierung mit bekannter Wahrheit vorliegt (Regel 22). Der synthetische Lauf heute ist ein erster Hinweis, aber kein Beleg: ein einziges Rauschsignal ohne Moden. Grundlage für die Validierung sind die vorhandenen Studien `T60_STUDIE` und `FORSCHUNGSFRAGEN_3`.
5. **Was G6 (lesend anbinden) als Nächstes braucht:** zuerst die Gruppenlaufzeit (nur lesend, analog zu `smoothing=None`), dann RT60 nach der Validierung und den Wasserfall, sobald die Dekodierung belegt ist. Alles, was Befehle an Messungen schickt, ist S1/S2 und kommt erst nach #249 (G7).
