## Was und warum

<!-- Befund, Ursache, Änderung. Bei Folge-Abgaben: Basis-Commit des letzten Prüfstands nennen. -->

## Nachweis

- Tests (kompakt): bestanden / fehlgeschlagen / übersprungen
- Gegenprobe (Test schlägt ohne Fix fehl):
- Grundlage und alte Untersuchungen (Stand, übernommener Befund, offene Widersprüche)
- G1–G7, soweit betroffen (siehe docs/REW_KONVENTIONEN.md)
- E2 mit REW-Version, Commit, bekannter Eingabe, erwartetem und beobachtetem Ergebnis

Live-Beleg: docs/belege/<datei>.json
<!-- Pflicht, wenn REW-Code oder ein Werkzeugprofil geändert wird (CI-Job "Live-Beleg").
     Sonst: "Live-Beleg: entfällt – <Begründung>". Beleg nennt REW-Version und Commit. -->

## Review-Fragen (E4)

- Verhält sich jede Attrappe wie das echte REW? Beleg (docs/REW_KONVENTIONEN.md oder docs/belege):
- Welche falsche Antwort würde der Test erkennen? Wo liegt der unabhängige Vergleichswert?
- Betroffene Aufrufer und neue Risiken seit dem letzten Prüfstand
- Eigenprüfung nach AGENTS.md (sieben kurze Antworten oder Verweis), offene Freigaben
