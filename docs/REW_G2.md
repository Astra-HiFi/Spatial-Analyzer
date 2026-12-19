# REW-Sicherungen und Wiederherstellung

Stand 19.12.2026, #233 G2, zur Gegenkontrolle durch Opus.

## Vor dem ersten Schreiben

Der HTTP-Workspace liest Version, Schnittstellenbeschreibung, drei Befehlslisten und Messbestand. Der belegte Stand ist REW 5.40 Beta 156, API 0.9.9. Das b154-Profil bleibt als Referenz erhalten. Für G2 fehlt dort die Freigabe für den Sicherungsweg.

Die beiden Messabläufe prüfen die lokalen Ports 4735 bis 4745 sowie einen ausdrücklich angegebenen Port. Bei mehreren erkannten REW-APIs oder fehlendem Ziel bricht der Start ab. Die Prüfung erkennt antwortende APIs. Eine Instanz mit abgeschalteter API kann sie nicht erkennen. Ein Workspace bleibt an Adresse, HTTP-Sitzung und Version gebunden. Zusätzlich prüft er den Stand der vorhandenen Messungen. Ein Neustart am gleichen Port mit gleicher Version und identischem Bestand ist damit nicht sicher erkennbar. Die Schreibsperre gilt für alle Spatial-Ports desselben Benutzers. Andere Programme und Bedienung in der REW-Oberfläche können weiterhin eingreifen.

## Sicherung

Die Dateien liegen standardmäßig unter `Desktop/HiFi-Projekt/Spatial-Sicherungen/<zufällige Kennung>/`. Die Umgebungsvariable `SPATIAL_SICHERUNGEN` (absoluter Pfad) ersetzt diesen Ordner. Die Sperrdatei `.spatial-rew.lock` liegt unter Windows immer im Standardordner, damit zwei Prozesse mit verschiedener Einstellung dieselbe Sperre sehen. Jede neue Sicherung erhält einen neuen Ordner. Zu einer belegten Sitzung gehören `sicherung.mdat` und `sicherung.json`. Bei leerer Sitzung enthält der JSON-Beleg eine leere Messungsliste und keine Dateiprüfsumme. Dann wird kein `Save all` gesendet. Die Sicherung selbst löst keine weitere Sicherung aus.

Vor einer Änderung prüft Spatial die Identität der Eingangsdaten. Bei nicht leerem Bestand fordert es über `POST /measurements/command` ein synchrones `Save all` an. Es prüft die Antwort, liest die Datei mit dem MDAT-Parser, prüft UUID-Zuordnung, Impulsantwort und Zeitbasis gegen die API und ermittelt SHA-256. Ein erneuter Abruf prüft außerdem Fenster, Titel und Notizen gegen den Stand vor dem Speichern. Eine UUID allein genügt nie als Eigentumsnachweis. Messungen ohne IR (RMS-Mittel, importierte Frequenzgänge; REW antwortet mit HTTP 400) werden über den ungeglätteten Frequenzgang (Betrag, Phase, Raster), Einheit, Glättung, Titel und Notizen erfasst. Die Datei belegt Betrag und Raster, die Phase prüft Spatial über die API vor und nach dem Speichern und nach dem Laden. Einen linear importierten Frequenzgang ab 0 Hz verschiebt REW beim Laden um einen Frequenzschritt (Beleg F3). Spatial erkennt das und stoppt das Laden. Solche Messungen lassen sich sichern, aber nicht bitgenau zurückladen. Bei Fehlern bleiben angelegte Dateien zur Prüfung liegen.

Vor dem Notes-PUT läuft die Sicherung in derselben Sitzung unter derselben Sperre. Die Profilfreigabe für das Benennen bleibt eigenständig. Auf b156 ist dieser Schritt noch gesperrt.

Die Sicherungen enthalten lokale Messdaten und können Platz belegen (29 lange IR: 93 MB). Vor einem Schreibvorgang sichert Spatial nur, wenn sich der Bestand seit der letzten Sicherung dieses Workspace geändert hat. Je Lauf bleiben die erste und die letzte automatische Sicherung, dazwischen liegende eigene Sicherungen entfernt Spatial. Ausdrücklich angeforderte Sicherungen (`ws.sichern()`) und Sicherungen fehlgeschlagener Vorgänge bleiben immer liegen. Wiederverwendet oder entfernt wird ein Beleg nur, wenn sein Ordner genau die selbst geschriebenen Dateien enthält und die SHA-256 von JSON und `.mdat` unverändert sind. Sonst sichert Spatial neu bzw. lässt den Ordner liegen und vermerkt es im Protokoll (`sicherung_beleg_veraendert`, `sicherung_nicht_entfernt`). Ältere Läufe werden nie automatisch gelöscht. Der Beleg enthält den SHA-256-Wert. Das Workspace-Protokoll führt Pfad und Prüfsumme zusätzlich im Schritt `gesichert`. Die Prüfsumme dient dem Integritätsvergleich. Sie beweist allein keine Herkunft, wenn Datei und Beleg gemeinsam ersetzt wurden.

## Wiederherstellung

1. Bei ungeklärten Änderungen die laufende Sitzung unberührt lassen. Keine Messungen zum Freimachen einer Sitzung entfernen. Vor jeder Wiederherstellung klären, welche Sicherung zum gewünschten Zustand gehört.
2. In einer leeren REW-Sitzung den Pfad des JSON-Belegs und die zuvor festgehaltene SHA-256 der MDAT-Datei übergeben. Der Fachaufruf für einen geöffneten Workspace lautet `ws.wiederherstellen(beleg, sha256)`. Dabei ist `beleg` ein absoluter `pathlib.Path`. Es gibt keinen automatischen Start dieses Vorgangs.
3. Spatial prüft den Ordner, die Datei, die Impulsantworten und die Prüfsumme vor dem Laden. REW fügt Daten beim Laden hinzu. Ein belegter Zielbestand sperrt deshalb den Befehl. Nach der asynchronen Antwort auf `Load` wartet Spatial auf den vollständigen UUID-Bestand und vergleicht die Daten mit dem Beleg. Bei unklarem Ausgang nicht erneut laden. Die Sitzung prüfen, da das erste Laden noch laufen kann.
4. Geladene Messungen stehen standardmäßig unter Anwenderschutz. Ausschließlich innerhalb desselben Workspace kann `eigene_fortsetzen=True` zuvor von ihm importierte, vollständig eigene Testdaten wieder als eigene behandeln. Dafür müssen zusätzlich der im Speicher gehaltene Beleg, alle Quellen, Titel und Prüfsummen übereinstimmen. Der Live-Test nutzt diese Option, um seine eigenen Testdaten am Ende aufzuräumen. Die Wiederherstellung selbst löscht keine Messung.

Eine MDAT-Datei sichert Messungen. Geräteeinstellungen und globale Voreinstellungen werden gesondert kontrolliert. Eine unerklärte Änderung sperrt das Zurücksetzen. Änderungen zwischen zwei Abfragen bleiben möglich. Ein Prozessabsturz kann eine manuelle Prüfung von Einstellungen und Sicherungen erforderlich machen.

## Prüfung

Abnahme B1/B2 und B3-B5 live an b156: [rew_g2_b1b5_b156_20261219.json](belege/rew_g2_b1b5_b156_20261219.json) (8/8 Fälle, Befunde F1-F3).

[Unabhängiger Beleg von Opus](belege/rew_rohdaten_b156_20261219.json) und [Spatial-Rundlauf mit synthetischer IR](belege/rew_g2_b156_20261219.json). Der Live-Rundlauf prüfte Import, Sicherung, Ablehnung bei belegter Sitzung und falscher Prüfsumme, Laden in den leeren Bestand und vollständiges Aufräumen. Er erzeugte keinen Schall. Eine echte Messkampagne, ein Rechnerausfall und die Wiederherstellung von Anwenderdaten waren nicht Teil des Versuchs.
