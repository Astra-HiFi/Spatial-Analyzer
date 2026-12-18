# Zusatzmessungen zu Hause (Messkette und Wiederholbarkeit)

Stand: 09.12.2026 (Pegelserie H nach rew-distortion-analyzer PR #16; live_check je Sweep in C ergänzt 04.12.2026; verschlankt 30.11.2026). Diese Messungen kommen zusätzlich zur Messung mit mehreren Positionen.

**Pflicht: nur C (3 Sweeps), H (2 Sweeps) und E (1 Sweep plus Temperatur), etwa 15 Minuten.** D, F und G sind optional bzw. nur bei Bedarf (siehe jeweiliger Abschnitt). Sie dienen als Grundlage für:
- die Gegenprüfung der Klirrdaten im rew-distortion-analyzer (Issue #2),
- die Wiederholbarkeit E0 der Kontrollinstanz.

Code ist dafür nicht nötig.

Vorbereitung:
- Wie in `docs/REW_540_HINWEISE.md` beschrieben.
- Atmos und alle Audio-Enhancements AUS, Ausgang über ein „EXCL:“-Gerät, UMIK-1-Kalibrierdatei geladen.
- **Pegel vorab planen.** Maßgeblich ist der [Pegelplan der Messkampagne](SPECIFICATION.md#pegelplan-der-messkampagne-ab-18122026). Benannte Pegelstufen sind Versuchspunkte. Bei fehlender Reserve auslassen und die Einschränkung dokumentieren. Schutz nicht zur Erreichung einer Stufe anheben.

## C. UMIK-1-Abstandstest (Klirr des Mikrofons oder des Lautsprechers?)

Prinzip: Bleibt die Ansteuerung gleich, bleibt auch der relative Klirr des Lautsprechers im Fernfeld gleich. Ändert sich der Klirr mit dem Schalldruck am Mikrofon, stammt er vom Mikrofon.

1. KEF links auf Achse, **Abstand 1 m**, Sweep mit Distortion-Auswertung, Titel `MK_1m_A`. Vorab auch für 0,5 m ausreichend Reserve belegen und dann die Ansteuerung für die ganze Vergleichsreihe festhalten.
2. Ansteuerung **unverändert lassen**, Mikrofon auf **0,5 m** (etwa +6 dB am Mikrofon). Titel `MK_05m`.
3. Mikrofon zurück auf **1 m**, gleiche Ansteuerung, noch ein Sweep: `MK_1m_B`. Der Vergleich `MK_1m_A` mit `MK_1m_B` liefert die Wiederholbarkeit R genau in diesem Band und Aufbau, dazu die Drift.

   Für den Abstandstest ist kein zweiter Pegeldurchgang nötig: Der Abstand erzeugt den Pegelsprung am Mikrofon bereits, und das Auswertetool (rew-distortion-analyzer `chain_check`) braucht genau ein Paar nah/fern. Die Pegelabhängigkeit des Lautsprechers prüft getrennt davon Teil H.

   Bei diesen Pegeln ist der Eigenklirr des UMIK-1 wahrscheinlich klein. Das erwartete Ergebnis ist deshalb „Lautsprecher“. Genau das soll der Test belegen: Bei unseren Hörpegeln verfälscht die Messkette nichts.
   **Direkt nach jedem der drei Sweeps** (vor dem nächsten Sweep, keine REW-Einstellung dazwischen ändern):
   1. Die gerade gemessene Messung in REW **anklicken (auswählen)**. Sonst kann REW über die API einen veralteten dBFS-THD-Wert liefern (rew-distortion-analyzer PR #8).
   2. `python -m rew_distortion.live_check --uuid <UUID> --settings --out <Messdaten-Ordner>/live_<Titel>` ausführen. Die UUID steht unter `http://127.0.0.1:4735/measurements`.

   Warum sofort: `--settings` hält die **aktuellen** REW-Einstellungen fest (Eingangs-/Ausgangs-Polynom, Full Scale, Kalibrierung). REW speichert sie nicht je Messung; nachträglich lassen sie sich nicht rekonstruieren. Die RTA-Distortion-Compensation ist nicht in der API, ihren Zustand von Hand notieren.

4. Auswertung nur dort, wo **ein** Treiber Grundwelle und Harmonische abstrahlt.
   - Die Grundwelle liegt bei 300–600 Hz, wenn die Trennfrequenz der KEF laut Datenblatt ≥ 2 kHz ist. Dann liegt auch H3 noch darunter.
   - Den Bass nicht verwenden, dort dominiert der Raum.
   - **Nicht unter 0,5 m gehen:** Im Nahfeld des Koax-Lautsprechers ändert sich das Verhältnis der Treiber. Hn ändert sich dann mit dem Abstand, obwohl das Mikrofon sauber misst.
5. Entscheidungsregel. Benötigt werden:
   - ΔL: Zunahme des Schalldrucks am Mikrofon von 1 m auf 0,5 m (gemessen, etwa 6 dB)
   - ΔHn: Änderung der Harmonischen n relativ zur Grundwelle in dB
   - R: Wiederholbarkeit aus `MK_1m_A` gegen `MK_1m_B`: `python -m rew_distortion.compare --reference-uuid <UUID MK_1m_A> --uuid <UUID MK_1m_B> --out <Ordner>`, größter Wert „ΔHn Max (dB)“ in den Bändern zwischen 300 Hz und 2 kHz. Diesen Wert an `chain_check` als `--repeatability-db` übergeben (ohne Angabe gilt der Ersatzwert 1 dB). Ob R und die Schwellen taugen, wird erst an diesen echten Messungen beurteilt (rew-distortion-analyzer Spezifikation §13)

   Bewertung:
   - |ΔHn| ≤ R: Der Klirr stammt vom **Lautsprecher**.
   - ΔHn ≈ (n−1)·ΔL (H2 etwa +ΔL, H3 etwa +2·ΔL): Der Klirr stammt vom **Mikrofon**. Diesen Schalldruck als Grenze der Messkette notieren.
   - Dazwischen: **gemischt / INCONCLUSIVE**. Den Wert nicht als Klirr des Lautsprechers verwenden.

   Hintergrund: Bei schwacher Nichtlinearität wächst die relative n-te Harmonische mit (n−1) dB je dB Pegel. Der Abstand ändert nur den Pegel am Mikrofon, nicht den Arbeitspunkt des Lautsprechers.

## D. Zwei-Lautsprecher-IMD (nur bei Bedarf: wenn C „Mikrofon“ oder „unklar“ ergibt)

Zeigt C „Lautsprecher“, ist die Mikrofonverzerrung bei diesen Pegeln vernachlässigbar. Intermodulation entsteht aus derselben Nichtlinearität, D bringt dann nichts Neues.

Prinzip: Jeder Lautsprecher spielt nur einen Ton. In keinem Lautsprecher können dabei Intermodulationsprodukte entstehen. Was am Mikrofon trotzdem an IMD erscheint, entsteht im Mikrofon. Der Beitrag der Luft ist bei diesen Pegeln vernachlässigbar.

1. REW 5.40, Signal-Generator „Dual tone“ mit der Option **f1 und f2 auf getrennte Ausgänge**: f1 = 1000 Hz auf KEF links, f2 = 1100 Hz auf KEF rechts. Zusätzlich **Frequenzen auf FFT-Bins locken**.
2. RTA mit Rectangular-Fenster und kohärenter Mittelung, Mikrofon mittig zwischen beiden Lautsprechern. Pegel der Produkte ablesen:
   - f2−f1 = 100 Hz,
   - 2f1−f2 = 900 Hz,
   - 2f2−f1 = 1200 Hz.

   Bei zwei Pegeln wiederholen: 75 und 85 dB SPL. RTA-Messungen speichern als `IMD2LS_75`, `IMD2LS_85`.
3. Gegenprobe: beide Töne über **einen** Lautsprecher (`IMD1LS_75`, `IMD1LS_85`).
4. Auswertung:
   - Die IMD aus der Messung mit zwei Lautsprechern ist die Grenze der Messkette (Mikrofon plus Raum).
   - Liegt die IMD mit einem Lautsprecher deutlich darüber, stammt sie vom Lautsprecher.
   - Sind beide etwa gleich, dominiert die Messkette, und die IMD des Lautsprechers ist mit dieser Kette nicht messbar.

## H. Pegelserie (Pflicht; rew-distortion-analyzer PR #16, `docs/DECISIONS.md`)

Direkt nach C, Mikrofon bleibt auf Achse in **1 m** vor KEF links. Die Pegelserie ist ein eigener Durchgang mit eigener Ansteuerung; sie ändert C nicht.

1. **Timing-Referenz aus** (eine Quelle, keine Laufzeitfrage). Sweep-Länge und Bereich wie C.
2. Generator so einstellen, dass am Mikrofon etwa **75 dB SPL** anliegen. Sweep `PS_75`.
3. `PS_85` nur bei belegter Reserve für den geplanten 10-dB-Schritt. Bei fehlender Reserve abbrechen, den Vergleich als unvollständig protokollieren und keinen Ersatzwert unter diesem Namen speichern.
4. Nur wenn REW es ohne Timing-Referenz zulässt: `PS_85_N8`, gleich wie `PS_85` mit 8 Repetitions. Gesperrt oder abgeraten (USB-Mikrofon, getrennte Takte): im Notes-Feld „Repetitions nicht möglich“ notieren; mehr Rauschabstand dann nur über die Sweep-Länge. Ob REW Harmonische aus gemittelten Sweeps unverfälscht bestimmt, ist OFFEN (Vergleich `PS_85` gegen `PS_85_N8`).
5. `PS_95` ist eine separate optionale Stufe aus dem Verzerrungsprojekt. Dafür braucht es einen eigenen geprüften Pegelplan. Aus dem Ergebnis der niedrigeren Stufe folgt keine Freigabe.
   - SPL- und Clipping-Abbruch bleiben aktiv. Durchführung nur bei belegter Eignung des Messwegs und geprüfter Exposition.
   - Wenige kurze Sweeps. Abbruch, wenn der Grundton um mehr als 1 dB weniger als 10 dB steigt (Kompression oder Limiter; Schwelle 1 dB = Arbeitswert, OFFEN) oder Störgeräusche auftreten. Werte oberhalb einer erkannten Kompression sind keine Verzerrungswerte des linearen Betriebs.
6. Nach jedem Sweep wie in C: Messung anklicken, `live_check` ausführen.

Die Ergebnisse beschreiben die gesamte Wiedergabe- und Messkette (aktive KEF: Elektronik und Lautsprecher sind nicht trennbar).

## E. Temperatur und Wiederholbarkeit

1. **Raumtemperatur** zu Beginn und am Ende notieren, z. B. in den Notizen der ersten und letzten Messung. Die Modenfrequenzen verschieben sich wie die Schallgeschwindigkeit um etwa 0,18 %/K (c = 331,3 + 0,606·ϑ m/s; korrigiert 04.12.2026, vorher irrtümlich 0,09 %/K), bei 50 Hz also etwa 0,09 Hz je Kelvin.
2. **Wiederholbarkeit ohne Bewegen** kommt aus vorhandenen Messungen, nicht aus eigenen Sweeps:
   - im Bass aus dem Vorab-Check an `P01` (Phasenkorrektur EIN/AUS, je 3 Wiederholungs-Sweeps; raum_akustik.md 16.3),
   - bei 300–600 Hz aus Teil C (`MK_1m_A` gegen `MK_1m_B`).
3. **Einfluss der Positionierung:** Am Ende der Blöcke Mikrofon abbauen, neu an `P01` aufstellen und einen Sweep im Aufbau von Block 1 messen (`REP_P01_neu`). Vergleich mit dem `P01`-Sweep aus Block 1 (bzw. Block 4 im selben Portzustand).


## F. Limiter-Test (optional, etwa 5 Minuten; sinnvoll erst, wenn Bass-Anhebungen geplant sind)

Den Einsatz eines Limiters für die konkret untersuchte Kette und den tatsächlich geprüften Pegelbereich bestimmen.

Ziel: herausfinden, ob ein DSP-Limiter in der KEF eingreift, und ihn von mechanischer Verzerrung unterscheiden.

1. RTA laufen lassen, Mikrofon auf dem Hörplatz. Generator „Dual tone“: **f1 = 1000 Hz** mit festem, moderatem Pegel. Den Pegel von f1 im RTA notieren (`LIM_ref`).
2. **f2 = 40 Hz** zuschalten. Nur vorher geplante Schritte mit belegter Reserve für die Summe durchführen. Vor Erreichen der Schutzgrenze oder bei Auffälligkeiten abbrechen. Bei jedem Schritt notieren, welche Werte gemessen wurden.
   - Pegel von 1000 Hz,
   - Pegel von 40 Hz,
   - H2 und H3 von 40 Hz (80/120 Hz).
3. Auswertung:
   - **1 kHz sinkt**, sobald 40 Hz laut wird („Pumpen“): ein Limiter oder Kompressor greift ein.
   - **40 Hz wächst nicht mehr mit, H2/H3 bleiben klein:** saubere Pegelreduktion, also ein DSP-Limiter.
   - **40 Hz komprimiert, und H2/H3 steigen stark:** mechanische Grenze des Treibers (Auslenkung).
   - **Keine Änderung erkannt.** Den untersuchten Bereich und die Nachweisgrenze nennen. Eine allgemeine Linearität des Treibers ist damit nicht belegt.
4. Zeitverlauf nur mit eigenem Pegel- und Dauerplan untersuchen. Pegeländerungen dokumentieren. Ihre Ursache benötigt eine unabhängige Gegenprobe.

Speichern als RTA-Messungen `LIM_00`, `LIM_03`, `LIM_06` usw. (Zahl = dB über dem Startpegel von 40 Hz).

## G. Nahfeldmessung (optional, etwa 5 Minuten): Lautsprecher oder Wandauslöschung?

Ziel: Ein Dip, der an allen Hörpositionen bei derselben Frequenz liegt, kann vom Lautsprecher stammen oder von einer Auslöschung durch die Wand hinter dem Lautsprecher (SBIR). Mit dem Mikrofonabstand allein lässt sich das nicht trennen. Im Nahfeld fehlt die Wandreflexion praktisch.

1. **Nahfeld separat einpegeln.** Bei reduzierter Ansteuerung beginnen. Pegel am tatsächlichen Messort kontrollieren und vorab die Reserve prüfen. Keine feste Umrechnung zum Hörplatz annehmen.
2. UMIK-1 etwa **1–2 cm vor die Mitte des Tief-/Mitteltonkonus** (KEF links) halten, nicht vor den Hochtöner in der Mitte. Sweep, Titel `NF_L`.
3. Auswertung nur **100–500 Hz**:
   - Darunter fehlt im Nahfeld des Konus der Anteil des Bassreflexrohrs.
   - Darüber gilt die Nahfeldnäherung nicht mehr.
   - Nur die **Form** vergleichen, den Pegel nicht.
4. Bewertung:
   - Dip an allen Hörpositionen, aber **nicht** in `NF_L`: Wandauslöschung (SBIR). Der Dip hängt vom Wandabstand ab (bei 0,3–0,9 m etwa 95–285 Hz). Abhilfe ist die Aufstellung. Den Dip nicht stark per EQ anheben.
   - Dip auch in `NF_L`: Eigenschaft des Lautsprechers bzw. seiner Weiche.

## Ablage

Alles in einer eigenen `.mdat` speichern, z. B. `Zusatz_YYYYMMDD.mdat`, im Messdaten-Ordner außerhalb des Repos. Dazu ein Textfile mit Pegeln, Abständen und Temperaturen.
