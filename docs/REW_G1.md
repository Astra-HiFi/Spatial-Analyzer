# REW-Zugriffe in G1 (#233)

Der Architekturtest erlaubt eine HTTP-Sendestelle in rew_client.py.
Auch die Portsuche, das Warten auf REW, die Werkzeugerkennung und die
Wiederherstellung gesicherter Einstellungen laufen über diese Stelle.
Der Transport bleibt lokal, ignoriert Umgebungsproxys und folgt keinen
Weiterleitungen.

| Stufe | Zulässiger Weg |
| --- | --- |
| L | `ReadOnlyRewClient` oder lesender Workspace. Der Versionsabruf ermittelt den Werkzeugstand. Alle übrigen GETs verlangen eine passende Profilkennung. |
| S1 | Import und belegte Ableitungen im Workspace. Die Notes-Ausnahme verlangt genau eine neue UUID seit Beginn des Schritts, erlaubt einmalig Titel und Notes und prüft sie durch Rücklesen. |
| S2 | Eigene Messungen und gesicherte Einstellungen des Workspace. Bei der Messkampagne muss vor dem Benennen genau eine neue UUID hinzukommen. Verwerfen ist nur für eine benannte Messung dieses Laufs möglich. |
| S3 | Gesperrt. G1 erteilt keine Freigabe für Schallerzeugung. |

Für jeden Schreibversuch prüfen die Fachmodule den Bestand oder die
Sicherung. Der Transport verbraucht eine einmalige Freigabe und prüft
Methode, Pfad, Befehl, Profil und laufende Version. Ein ungebundener
Transport besitzt keine Schreibrechte. Messungen werden per UUID
adressiert. Bei Prozessen enthält der Auftrag nur `measurementUUIDs`.
Der Ergebnisindex der REW-Antwort dient der zusätzlichen Kontrolle
der über die UUID-Differenz erkannten neuen Messung.

## Profilabgleich (Opus, 19.12.2026)

Das Profil für REW 5.40 Beta 154 enthält jetzt die Lesekennungen, die Spatial nutzt:

- `lesen_einstellungen_und_listen` (belegt): 60 Pfade ohne UUID, also Messkette, Messeinstellungen, EQ-Voreinstellungen, Messungsliste, `selected-uuid`, `process-result`, Befehlslisten, Verzerrungs-, Generatorschutz- und Stufenmessungs-Einstellungen. Belegt durch direkte GET-Anfragen außerhalb von Spatial, alle mit HTTP 200 (`docs/belege/rew_get_live_20261219.json`). Die ASIO-Pfade antworten ohne ASIO-Treiber mit HTTP 400 und sind nicht aufgenommen.
- `lesen_messung` (belegt): Metadaten, IR-Fenster, IR mit `normalised=true` und `false`, Frequenzgang mit `smoothing=None`, Filter und Equalizer. Die Belege stammen aus #38, #118, #124 und #129. `smoothing=None` hat Opus am 19.12. neu belegt (`docs/belege/rew_smoothing_none_20261219.json`): Betrag und Phase bleiben nach einem REW-Smooth 1/6 bitgenau gleich. Ohne Parameter liefert REW dagegen die eingestellte Glättung.
- `lesen_messung_befehlsliste` (unbelegt): `GET /measurements/{id}/commands` bleibt gesperrt.

Ein erfolgreicher Porttest bestätigt nur die Erreichbarkeit. Für GETs mit UUID hat
`path:GET /measurements/{uuid}/…` Vorrang vor der allgemeinen
`{id}`-Kennung. Abfrageparameter gehören zur Kennung.

Die Tests verwenden synthetische Daten und simulierte Antworten.
Der G1-Code setzt keine Profilfunktion auf `belegt`. Das geschieht nur mit einem Beleg außerhalb von Spatial. Die Sperren gelten für die
vorgesehenen Aufrufwege innerhalb von Spatial. Sie verhindern keine
Zugriffe anderer lokaler Programme. Zwischen Bestandsabfrage und
Schreiben kann sich REW ändern. Die weitergehende Bestandssicherung
und Wiederherstellung gehören zu G2.
