# Leitbild Spatial-Analyzer

Stand 19.12.2026. Beschlossen von Klaus auf Grundlage des Vorschlags von Astra mit den Korrekturen von Opus (Projektleitung). Kurzfristige Arbeitspakete stehen in `todo.txt` bzw. in den Issues, die Härtungsphase in `ROADMAP_2027.md`.

## Ziel: fünf Fragen nach jedem Messabend

Spatial soll am Ende eines Messabends diese fünf Fragen beantworten:

1. Was ist akustisch problematisch?
2. Warum ist es problematisch?
3. Wie sicher ist diese Diagnose?
4. Was solltest du konkret verändern?
5. Hat die Veränderung tatsächlich geholfen?

Frage 5 ist die einzige mit hartem Beweis: Messung vorher und nachher, bewertet gegen die gemessene Wiederholgenauigkeit. Sie gehört deshalb von Anfang an zu jedem Vorschlag und nicht erst an das Ende. Die Filterberechnung ist nur ein Teil des Werkzeugs.

## Reihenfolge

1. **Messabend absichern** (bis März 2027): halbautomatischer Ablauf, Wiederholmessung als Pflicht, A0-Blindtest.
2. **Erster Abend:** Daten sammeln und das Abbruchkriterium prüfen. Bringt Spatial gegenüber dem einfachen REW-Weg tatsächlich etwas? Erst danach wird weiter ausgebaut.
3. **Diagnose:** Ursachen mit Begründung, Unsicherheit und vorgeschlagener Kontrollmessung.
4. **Optimierung** erst nach Hardware-Validierung, in dieser Reihenfolge: Aufstellung, Übergangsfrequenz, Laufzeit und Phase, Pegel, akustische Maßnahmen, parametrischer EQ, Kontrollmessung. Die Sperren für Bass-EQ und Saxx-Phasenvorschläge bleiben bis zur belastbaren Validierung bestehen.

## Grundsätze

- **Kein Modell als Schranke.** Über Übernehmen oder Wiederholen entscheidet fester, reproduzierbarer Code: REW-Werte, Sofortprüfung, O1-Numerik. Ein KI-Urteil gibt nie eine Messung frei.
- **Astras Audioprüfung macht strenger, nie lockerer.** Astra prüft den Mitschnitt jedes Sweeps mit eigenem Code und ordnet Störungen ein (Tür, Stimme, Brummen, Klopfen). Damit ist sie eine zweite, methodisch unabhängige Meinung.

  | Code | Astra | Ergebnis |
  |---|---|---|
  | gut | gut | übernehmen |
  | gut | Störung | Wiederholung vorschlagen, Klaus entscheidet |
  | schlecht | gut | Code gilt, wiederholen |
  | gut | keine Antwort | übernehmen, Astra prüft nachträglich |

  Am Abend entscheiden nur Störklassen, die Astra im A0-Blindtest bestanden hat. Die übrigen laufen als Beobachtung mit. Nach dem Abend prüft Astra alle Mitschnitte vollständig.
- **Wiederholung ist die Hauptkontrolle.** Spatial, O1 und Astra werten dieselbe Aufnahme aus. Fehler, die in der Aufnahme selbst stecken (z. B. ein verrutschtes Mikrofon), deckt nur eine zweite Messung auf.
- **Nächste Messung zuerst als feste Tabelle.** Zu jedem Befundtyp gibt es eine passende Kontrollmessung, z. B. bei Verdacht auf Auslöschung Sub allein, Hauptlautsprecher allein und die Summe. Einen Optimierer für den größten Erkenntnisgewinn gibt es erst mit genug eigenen Daten.
- **Gemeinsamer Kern, getrennte Modelle.** Messqualität, Datenverwaltung, Kontrollverfahren und Nachvollziehbarkeit sind für Wohnzimmer (KEF + Saxx) und Smart 453 (Mosconi) gemeinsam. Die akustischen Modelle bleiben getrennt.

## Prioritäten

| Wann | Was |
|---|---|
| bis März | A0-Blindtest (Astra und O1 parallel, verblindet), halbautomatischer Messabend mit Astras Mitschnittprüfung, Wiederholmessung als Pflicht |
| erster Abend | Daten sammeln, Abbruchkriterium Spatial gegen einfachen REW-Weg |
| danach | Ursachenanalyse Bass mit Kontrollmess-Tabelle, Vorher/Nachher als Standard, gemeinsame Abklinganalyse über mehrere Positionen |
| später | hardwarevalidierte Optimierung, grafische Oberfläche nach dem Feature-Freeze, intelligente Messauswahl |
