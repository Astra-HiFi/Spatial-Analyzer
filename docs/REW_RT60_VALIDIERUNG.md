# REW-RT60 mit bekannter Wahrheit (b154), 19.12.2026, Opus

Bezug: #233 G6, #236, Profil `rt60` (gesperrt). Beleg: `docs/belege/rew_rt60_validierung_20261219.json`.
Die Prüfung lief mit direkten HTTP-Anfragen an REW 5.40 Beta 154, außerhalb von Spatial. Testmessungen wurden einzeln importiert und gelöscht, REW war vorher und nachher leer.

## Aufbau

- 9 synthetische IRs (2 s, 48 kHz): Rauschen mit exponentiellem Abklingen, T60 = 0,2 / 0,4 / 0,8 s (in allen Bändern gleich). Dazu ein stationärer Rauschboden bei −70 / −40 / −25 dB. Die Wahrheit ist damit je Band bekannt.
- REW: `Generate RT60` mit `octaveFrac` 1 und 3, `filterOrder` 6, danach `GET /rt60`.
- Gegenprobe 1: eigene ISO-3382-Rechnung (Butterworth 6. Ordnung, Schroeder-Integration mit Rauschabzug), unabhängig von REW und Spatial.
- Gegenprobe 2: Spatial `validated_decay_time` (Terz).

## Ergebnisse

Abweichung vom wahren T60, nur Bänder mit B·T ≥ 16 (Faustregel gegen Filter-Eigenabklingen):

| Größe | Bedingung | Bass ≤ 160 Hz | ab 200 Hz |
|---|---|---|---|
| T30 | Dynamik ≥ 45 dB | p90 17 %, max 18 % | p90 8 %, max 18 % |
| T20 | Dynamik ≥ 35 dB | p90 32 %, max 47 % | p90 14 %, max 27 % |
| EDT | – | bis +7000 %; p90 der als „gültig“ angenommenen Werte 56 % | – |
| Topt | – | z. B. 0,07 s statt 0,20 s schon bei 70 dB Dynamik | – |

1. **REW nutzt für T20/T30 das Standardverfahren.** REW und die unabhängige ISO-Rechnung stimmen im Median auf 0 % überein. Die Streuung im Bass ist daher eine Eigenschaft des Signals (wenige Freiheitsgrade in schmalen, tiefen Bändern) und kein REW-Fehler.
2. **REW meldet die Gültigkeit nicht verlässlich.** REW lässt T20/T30 oft weg, wenn die Dynamik fehlt, aber nicht immer. Bei 25 dB Dynamik lieferte die 63-Hz-Terz T20 = 10,2 s und T30 = 9,5 s, obwohl die Wahrheit 0,2 s war (bei 0,8 s: T20 = 8,6 s). Das ist dasselbe Muster wie der frühere Befund „50 Hz EDT 63 s“. Ein Gültigkeits- oder Dynamikfeld gibt es nicht.
3. **EDT und Topt sind ohne eigene Prüfung unbrauchbar.** REW liefert beide immer, auch wenn sie falsch sind.
4. **Breitband (fc 0) ist in allen Fällen genau,** sofern T20/T30 vorhanden sind.
5. **`validated_decay_time` gilt nur für modales Abklingen.** Bei diffusem Rauschen liegt sie systematisch um den Faktor 1,4–1,7 zu hoch. Ursache: Sie wählt die Fitpunkte nach ihrem dB-Wert aus und integriert nicht nach Schroeder. Das ist kein Fehler im eigentlichen Einsatz (Bassmoden, `pipeline.py`), aber eine Bereichsgrenze, die im Docstring stehen sollte. Als Gegenprobe für RT60 taugt die Funktion nicht.

## Vorschlag zur Freigabe (noch nicht aktiv, Gegenkontrolle Astra)

REW-RT60 wird nur als Rohwert gelesen. Über die Gültigkeit urteilt Spatial selbst:

- Zulässig: nur T20 und T30, je Oktave oder breitbandig. Terzen ≤ 160 Hz nur diagnostisch.
- T30 nur bei einer Banddynamik ≥ 45 dB, T20 nur bei ≥ 35 dB. Die Dynamik ermittelt Spatial selbst aus der IR je Band, nicht aus REW (Befund 2).
- B·T ≥ 16 mit dem gelesenen Wert. Diese Bedingung allein fängt Befund 2 nicht ab, die Dynamikprüfung ist Pflicht.
- EDT, Topt, C50/C80/D50/TS bleiben gesperrt. EDT und Topt sind widerlegt, die Klarheitsmaße hat diese Studie nicht geprüft.

Grenzen dieser Studie: nur exponentielles Rauschen mit einem einzigen Abklingvorgang, keine Moden, keine doppelte Steigung, kein echter Rauschboden. Vor dem Status „belegt“ ist eine Prüfung an einer echten Messung mit unabhängiger Referenz nötig (Regel 22). Das Profil bleibt deshalb `gesperrt`.

## Eigenprüfung (CLAUDE.md, 7 Fragen)

1. **Hypothese belegt?** Teilweise. Belegt ist, dass REW-T20/T30 dem Standardverfahren folgen und dass die Fehlergrenzen an den Daten hängen. Für echte Räume ist das **offen**, nächster Schritt: eine reale IR mit unabhängiger Referenz.
2. **Könnte eine ungeeignete Methode bestehen?** Ja: Mit nur einem Rauschboden-Fall hätte auch eine Methode ohne Dynamikprüfung bestanden. Deshalb gibt es drei Dynamikstufen. Der Fall bei 25 dB widerlegt REWs eigene Gültigkeitsanzeige (Befund 2).
3. **Trennschärfe?** Ausreichend für EDT und Topt (widerlegt) und für die Dynamikgrenzen. Zu gering für Moden und doppelte Steigungen: nicht geprüft, Grenze steht oben.
4. **Konstruktionsbedingt garantierte Ergebnisse?** Breitband-T60 ist bei einem einzigen exponentiellen Abklingen fast garantiert richtig. Deshalb trägt das Breitbandergebnis keine Freigabe, maßgeblich sind die Bänder.
5. **Auf den Hauptlauf übertragbar?** Die Regel ist es (Dynamik aus der IR, B·T, nur T20/T30). Die Prozentgrenzen gelten nur für dieses Signal.
6. **Dokumente konsistent?** Steht in diesem Dokument, im G5-Abgleich und in der todo. Das Profil bleibt `gesperrt`. Die frühere Entscheidung in `REW_DECAY_BESTANDSAUFNAHME.md` („REW-RT60 wird nicht übernommen“) bleibt gültig, bis die Freigabe vorliegt.
7. **Freigabefragen gestellt?** Ja: Freigabe der Regel und Statuswechsel nur nach Astras Gegenkontrolle und einer echten Messung. Keine eingefrorenen Kriterien berührt.
