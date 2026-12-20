# REW-`Notes`-Vorlage: Wohnzimmer & Auto

REW kann die Regler- und DSP-Einstellungen **externer** Geräte (Saxx deepSOUND
DS 120 DSP im Wohnzimmer, Mosconi-DSP im Auto) nicht automatisch auslesen.
Die geführte Sitzung schreibt nach dem Messnamen „Gemessen wird“ mit
dem geplanten Zustand des jeweiligen Schritts. Die Grundeinstellung aus
der Saxx-Datei ist separat gekennzeichnet. Ein dort gespeichertes „Mute
Off“ beschreibt nicht die tatsächliche Stummschaltung während A1/A2.

Die KEF-Werte jedes Wohnzimmerblocks am Gerät prüfen und bestätigen.
Die Lautstärke ist Pflicht. Enter übernimmt angezeigte Vorwerte, ein
Minuszeichen löscht optionale Vorwerte. Die Vorbelegung steht lokal in
`Documents/Spatial-Kampagnen/KEF-Vorbelegung.json`. Bei Fortsetzung erneut
bestätigen. Die manuellen Angaben ersetzen keinen maschinellen Nachweis.
Den LPF-Vorschlag aus der aktuellen Datei am Gerät gegenprüfen. Eine
Abweichung muss ausdrücklich bestätigt werden.

Vor dem Schließen von REW immer **Save all** verwenden. Fehlende Werte
sind als nicht angegeben oder nicht abrufbar gekennzeichnet. Wenn die
automatische Übertragung nicht gelingt, die lokale Notiz prüfen.

**Geführte Session (seit 05.12.2026):** fragt die Geräte-Einstellungen beim Start einmal ab (Profil `bassdiagnose`) und trägt Name und Notes jeder Messung automatisch in REW ein (`--no-rew-write` schaltet das ab). Saxx- und Mosconi-Einstellungen liest die Session aus einer Datei, die sie zu Beginn (und nach Einstellungsänderungen) in der Hersteller-Software speichern lässt (`.datdsp` bzw. `.SD4`, Ordner `Geraete` neben dem Manifest); Abschalten mit `--no-device-files`. Von Hand nur noch, wenn die Session eine Warnung zeigt.

Beide Blöcke unten sind zum direkten Kopieren gedacht: Platzhalter ausfüllen,
nicht benötigte Zeilen weglassen, **Pflichtfelder (⚠) nie leer lassen**.

Hinweis zu `Spatial-Analyzer`: Dieser Text landet, sofern er beim Erzeugen
der Eingabe-JSON ins optionale `notes`-Feld der jeweiligen Position bzw.
des Kanals (`l`/`r`/`sub`) übernommen wird, unverändert im Berichtsabschnitt
"Mess- & DSP-Notizen (aus REW)" – siehe `pipeline.py`/`reporting.py`.

## Wohnzimmer (KEF LS50 Wireless Gen1 + Saxx DS 120 DSP)

**Portzustand (Pflichtfeld):** Der Zustand der KEF-Bassreflexöffnungen (Stopfen
ein oder offen) verändert Pegel, Phase und Gruppenlaufzeit der KEF bei
ca. 60–120 Hz und damit die Sub-Übergabe. Er gilt wie die KEF-Lautstärke als
feste Messbedingung: innerhalb einer Messkampagne (z. B. Phasenserie,
L/R-Serie) wird er nie gewechselt, und er steht in jedem Notes-Feld. Ein
Wechsel mitten in einer Kampagne macht die Kampagne vergleichsunfähig. Nur die
eigene Vergleichskampagne zum Portzustand ändert ihn bewusst als einzige
Variable (siehe `raum_akustik.md`, Abschnitt 12).

```
Position: sofa_mitte (bzw. wander_<n>)
KEF-Lautstärke: ___ ⚠ Pflicht - wurde im Archiv wiederholt vergessen
KEF Highpass: ___ Hz, Flankensteilheit ___ dB/Oct
KEF Bassreflex-Port: Stopfen ein (5 cm Basotect) / offen ⚠ Pflicht - innerhalb einer Messkampagne nie wechseln
KEF Bass Extension: Standard / Mehr / Weniger
KEF Phasenkorrektur: ein / aus
KEF Desk-EQ: ___ dB
KEF Wall-EQ: ___ dB
KEF Höhen-Anhebung: ___ dB

Saxx Lowpass: ___ Hz, Filtertyp (z. B. Bessel 24 dB/Oct): ___
Saxx Phase: ___ Grad
Saxx Subpegel: ___ dB
Saxx EQ 1: Fc ___ Hz, Gain ___ dB, Q ___ (oder "Bypass")
Saxx EQ 2: Fc ___ Hz, Gain ___ dB, Q ___ (oder "Bypass")
Saxx EQ 3: Fc ___ Hz, Gain ___ dB, Q ___ (oder "Bypass")
(weitere EQ-Bänder nach Bedarf ergänzen)

Mess-Kontext:
Mikrofonposition/-ID: ___ ⚠ Pflicht (z. B. sofa_mitte, wander_3)
UMIK-1-Ausrichtung: 90° (Standard laut Messregeln)
Kalibrierdatei: ___
Sweep-Typ/-Länge: ___ (z. B. 256k Log Sweep)
Ausgabepegel: ___ dBFS
```

## Auto (Mosconi-DSP) – Anhang für spätere Car-Audio-Messungen

```
Preset-Name: ___ ⚠ Pflicht
Kanal Front L: Trennfrequenz(en) ___ Hz, Flankensteilheit ___ dB/Oct,
               Laufzeit ___ ms (___ cm), Phase 0°/180°
Kanal Front R: Trennfrequenz(en) ___ Hz, Flankensteilheit ___ dB/Oct,
               Laufzeit ___ ms (___ cm), Phase 0°/180°
Kanal Sub:     Trennfrequenz(en) ___ Hz, Flankensteilheit ___ dB/Oct,
               Laufzeit ___ ms (___ cm), Phase 0°/180°
EQ je Kanal: Fc ___ Hz, Gain ___ dB, Q ___ (oder "Bypass")
Subpegel: ___ dB
Messposition: ___ (z. B. Fahrersitz Ohrhöhe)
```

**Hinweis:** Ein möglicher Car-Audio-Export aus `Spatial-Analyzer` (Mosconi-
kompatibles Format) ist ausdrücklich **nicht** Teil des Projekt-Kerns (siehe
`SPECIFICATION.md` Abschnitt 1, "Abgrenzung", und GitHub-Issue zur Klärung
dieses Punkts). Dieser Block dient vorerst nur der sauberen Dokumentation
von Auto-Messungen in REW selbst.
