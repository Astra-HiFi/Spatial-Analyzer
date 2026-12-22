"""Texte zur Selbstprüfung (docs/SPECIFICATION.md, #284). Bestätigung im Sitzungsablauf."""
from __future__ import annotations

from dataclasses import dataclass

from . import session_start
from .session_checklist import TEST_SNR_DB, measured, valid_input
from .session_preparation import Value


@dataclass(frozen=True)
class Row:
    key: str
    name: str
    target: str
    help: str
    kind: str = "manual"


@dataclass(frozen=True)
class Check:
    row: Row
    value: Value
    action: str
    required: bool


def review(groups, checklist, block, setup, t):
    """Gelesene Werte, Bestätigungen und echte Testwerte getrennt halten.

    'pending' beantwortet erst der bestehende Startdialog. Windows-Hinweise
    bleiben sichtbar. Fehlende Windows-Pegel erfordern die manuelle Prüfung.
    """
    answers = checklist.current(block)
    tests = measured(checklist.result)

    def check(row):
        key, kind = row.key, row.kind
        value = setup.values.get(key, Value()) if setup else Value()
        if kind == "test":
            return Check(row, tests[key], "test", tests[key].status != "ok")
        if kind == "auto" or (kind == "fallback" and value.actual):
            return Check(row, value, "auto", value.status not in ("ok", "pending", "warning"))
        if kind == "geometry" and not checklist.room and not checklist.load_error:
            kind = "manual"
        if kind == "fallback":
            kind = "manual"
        if key not in answers:
            return Check(row, Value(), kind, True)
        actual = t("Stimmt", "Checked")
        if kind == "number":
            actual = f"{answers[key]:g}" + {"temperature": " °C", "spl": " dB"}.get(key, "")
            if key == "spl":
                # Die Schutzgrenze kann früher lesbar sein als die vollständige Kette.
                try:
                    valid_input(key, str(answers[key]), setup.limit if setup else None)
                except ValueError:
                    return Check(row, Value(actual, "error"), kind, True)
        elif kind == "geometry":
            actual = t("Erfasst", "Saved")
        return Check(row, Value(actual, "ok"), kind, False)

    return [(title, [check(row) for row in rows]) for title, rows in groups]


def groups(t, block, spec, length, needed, limit, low, spread):
    on, off = t("Ein", "On"), t("Aus", "Off")
    sub = spec.use_aba
    open_ports = spec.port_state == "offen"
    lo, hi = session_start.sweep_limits(block)
    room = [
        Row("quiet", t("Geräusche", "Noise"), t("Ruhe", "Quiet"),
            t("Fenster schließen. Lüfter und andere Geräuschquellen ausschalten. Am Mikrofonplatz auf Verkehr achten.",
              "Close windows, stop fans and other noise sources. Listen for traffic at the microphone.")),
        Row("door", t("Zimmertür", "Door"), t("Spalt mit Keil", "Wedged gap"),
            t("An der Griffseite den vereinbarten Spalt mit dem Maßband prüfen. Tür mit Keil sichern. Spalt beim Start angeben.",
              "Measure the agreed gap at the handle side. Secure the door with a wedge. Enter the gap at startup.")),
        Row("marks", t("Messplätze", "Positions"), "P01–P09",
            t("P01 in der Sofamitte, P04 auf der Recamiere. Alle Mittelpunkte am Boden mit Klebeband markieren. Stativ über der jeweiligen Markierung zentrieren. P08 und P09 separat messen.",
              "P01 at the sofa centre, P04 on the chaise. Mark all centres with tape on the floor and centre the stand on each mark. Measure P08 and P09 separately.")),
        Row("distances", t("Abstände", "Distances"), "cm",
            t("x ab der Wand hinter den Lautsprechern, y ab Fensterwand, h ab Boden. Bis zur Kapsel bzw. Mitte des linken (HL) und rechten (HR) Hochtöners messen. P04 auf Höhe von P01. Nur abweichende Versätze unten eintragen.",
              "Measure x from the wall behind the speakers, y from the window wall and h from the floor to the capsule or centre of each tweeter (HL left, HR right). Use P01 height for P04. Enter overrides only for offsets that differ."), "geometry"),
        Row("temperature", t("Temperatur", "Temperature"), "15–30 °C",
            t("Thermometer am Hörplatz ablesen. Temperatur in °C eingeben.",
              "Read the thermometer at the listening position and enter °C."), "number"),
        Row("angle", t("Mikrofon", "Microphone"), t("90° oben", "90° up"),
            t("Kapsel senkrecht nach oben. In REW unter Kalibrierdateien die 90°-Datei der Seriennummer wählen.",
              "Point the capsule straight up. In REW Cal files select the 90° file for this serial number.")),
        Row("height", t("Höhe", "Height"), t("Ohrhöhe", "Ear height"),
            t("Stativ auf Ohrhöhe im Sitzen fixieren. Kapselhöhe vom Boden aus messen.",
              "Lock the stand at seated ear height. Measure the capsule from the floor.")
            + (f" {'P08' if block == 2 else 'P08/P09'} · {low:g} cm." if low and block in (2, 3) else "")),
        Row("usb", "USB", t("Direkt", "Direct"),
            t("Messmikrofon direkt am Rechner anschließen. Hub und Verlängerung entfernen.",
              "Plug the measurement microphone straight into the computer. Remove hubs and extensions.")),
    ]
    devices = [
        Row("ports", t("Stopfen", "Plugs"), t("Draußen", "Out") if open_ports else t("Drin", "In"),
            t("Beide Bassreflexöffnungen prüfen. Beide Stopfen entfernen.", "Check both reflex ports. Remove both plugs.")
            if open_ports else t("An beiden Boxen die Bassreflexöffnungen mit den Stopfen verschließen.",
                                 "Fit plugs in the reflex ports on both speakers.")),
        Row("volume", t("KEF-Pegel", "KEF volume"), "1–100",
            t("In der KEF-App die angezeigte Lautstärke als ganze Zahl eingeben. Während der Reihe unverändert lassen.",
              "Enter the whole volume number shown in the KEF app. Keep it fixed throughout the series."), "number"),
        Row("mode", "Sub-Out", "2.1 · " + on if sub else "2.0 · " + off,
            t("In der KEF-App unter EQ den Subwoofer-Ausgang prüfen. Der angezeigte Zustand muss dem Soll entsprechen.",
              "Check the subwoofer output in the EQ settings of the KEF app. Match the displayed target.")),
        Row("highpass", t("Hochpass", "High-pass"), on if sub else off,
            t("Im Experten-EQ der KEF-App den Hochpass prüfen. Bei aktivem Filter die Frequenz für die Startabfrage ablesen.",
              "Check High-Pass in KEF Expert EQ. If enabled, read the frequency for the startup prompt.")),
        Row("tone", t("Klangregler", "Tone"), t("KEF-App", "KEF app"),
            t("In der KEF-App Bass Extension, Phase, Wall und Desk EQ kontrollieren. Werte im nächsten Schritt genau übertragen.",
              "Check Bass Extension, phase, Wall and Desk EQ in the KEF app. Copy these values at startup.")),
        Row("saxx", "Saxx", on if sub else off,
            t("Saxx einschalten. Betriebsanzeige am Gerät prüfen.", "Switch on the Saxx and check its power indicator.")
            if sub else t("Saxx am Gerät ausschalten und Betriebsanzeige prüfen.", "Switch off the Saxx and check the power indicator.")),
    ]
    if sub:
        devices.append(Row("preset", t("Saxx-Datei", "Saxx file"), ".datdsp",
                           t("Aktuellen Stand in der Saxx-Software speichern. Datei für das Einlesen beim Start bereithalten.",
                             "Save the current preset in the Saxx software. Have the file ready for import at startup.")))
    windows = [
        Row("input", t("Mikrofon", "Mic level"), t("Pegel", "Level"),
            t("System › Sound › Eingabe. Messmikrofon wählen, Pegel und Stummschaltung prüfen.",
              "System › Sound › Input. Select the measurement mic and check level and mute."), "fallback"),
        Row("output", t("Ausgang", "Output"), t("Pegel", "Level"),
            t("System › Sound › Ausgabe. Gerät, Lautstärke und Stummschaltung kontrollieren.",
              "System › Sound › Output. Check device, volume and mute."), "fallback"),
        Row("power", t("Netzteil", "AC power"), t("Am Netz", "Connected"),
            t("Netzteil anschließen. Am Akkusymbol Netzbetrieb prüfen.", "Connect mains power and check the battery icon.")),
        Row("energy", t("USB-Sparen", "USB saving"), off,
            t("Energieoptionen › Erweiterte Einstellungen. Selektives USB-Energiesparen deaktivieren.",
              "Power Options › Advanced Settings. Disable USB selective suspend.")),
        Row("mono", "Mono", off, t("Barrierefreiheit › Audio. Mono-Audio ausschalten.",
                                  "Accessibility › Audio. Turn off mono audio.")),
        Row("sounds", t("Systemtöne", "Sounds"), off,
            t("Weitere Soundeinstellungen › Sounds. Soundschema Keine Sounds wählen.",
              "More sound settings › Sounds. Select the No Sounds scheme.")),
        Row("standby", "Standby", off,
            t("System › Energie. Im Netzbetrieb während der Messung keinen Ruhezustand zulassen.",
              "System › Power. Prevent sleep on mains power for this session.")),
        Row("effects", "Dolby / FX", off,
            t("System › Sound. Audioverbesserungen an Ein- und Ausgang sowie Raumklang und Dolby ausschalten.",
              "System › Sound. Disable enhancements on both devices, spatial audio and Dolby.")),
        Row("programs", t("Tonquellen", "Other audio"), t("Nur REW", "REW only"),
            t("Lautstärkemixer öffnen. Browser, Player und Anrufprogramme schließen, auch wenn sie gerade stumm sind.",
              "Open Volume mixer. Close browsers, players and call apps, even if currently silent.")),
    ]
    def auto(key, name, target, action):
        return Row(key, name, target, action, "auto")

    sound = t("Soundkarte", "Soundcard")
    measure = t("Messen", "Measure")
    rew = [
        auto("version", "REW", "API", t("API prüfen", "Check API")),
        auto("driver", t("Treiber", "Driver"), "Java", sound),
        auto("mic_device", t("Mikrofon", "Mic"), t("Messmikro", "Test mic"), sound),
        auto("file", t("Kalibrierung", "Calibration"), "90°", t("Kal.-Dateien", "Cal files")),
        auto("out_device", t("Ausgang", "Output"), t("Gerät", "Device"), sound),
        auto("sweep", t("Bereich", "Range"), f"{lo}–{hi} Hz", measure),
        auto("sweep_length", t("Sweep-Länge", "Sweep length"), length, measure + t(" › Länge", " › Length")),
        auto("sample_rate", t("Abtastrate", "Sample rate"), "48000 Hz", sound),
        auto("timing_reference", t("Zeitbezug", "Timing"), "Acoustic", measure),
        auto("java_ref", t("Referenz", "Reference"), "L", measure),
        Row("clock", "Adjust clock", on, t("REW › Messen. Adjust clock with acoustic ref einschalten.",
                                           "REW › Measure. Enable Adjust clock with acoustic ref.")),
        auto("protection", t("Schutz", "Protection"), t("Grenze", "Limit"), t("Abbruch", "Abort")),
        Row("ir", t("IR-Fenster", "IR windows"), "FDW/MTW " + off,
            t("Im IR-Fenster FDW und MTW ausschalten. In Analyse die IR-Länge so wählen, dass keine Kürzungswarnung erscheint.",
              "Turn off FDW and MTW in IR windows. Set IR length in Analysis to avoid truncation warnings.")),
        Row("options", t("Optionen", "Options"), t("Rohdaten", "Raw data"),
            t("Logarithmischer Sweep, keine Glättung. Zeitversatz nicht entfernen. Eingangshochpass und Invertierung prüfen.",
              "Use a logarithmic sweep, no smoothing. Keep timing offsets. Check input high-pass and polarity.")),
        auto("chain", t("Messkette", "Chain"), t("Bestätigen", "Confirm"), t("Startdialog", "At startup")),
    ]
    tests = []
    if block > 1:
        tests.append(Row("previous", "Save all", ".mdat",
                         t("Im Messordner die letzte Sicherung öffnen und Datum, Namen und Vollständigkeit prüfen. Vor dem Leeren von REW alle Messungen mit Save all sichern.",
                           "Check date, names and completeness in the latest backup in your measurement folder. Save all measurements before clearing REW.")))
    if block == 2:
        tests.append(Row("timebase", t("Zeitbasis", "Time base"), "10 × ZB",
                         t("In Zeitbasis-Test.mdat zehn Titel prüfen. ", "Check ten titles in Zeitbasis-Test.mdat. ")
                         + "P01, P08 → ZB_P01_L1, R1, L2, R2 / ZB_P08_L1, R1, L2, R2 + ZB_P01x_L, ZB_P01x_R."))
    tests.extend([
        Row("folder", t("Messordner", "Folder"), t("Bereit", "Ready"),
            t("Im Explorer einen Ordner für den Messtag anlegen. Dort Manifest und Save all ablegen.",
              "Create a dated measurement folder. Use it for the manifest and Save all.")),
        auto("capacity", t("Freie Plätze", "Free slots"), f"≥ {needed}", t("Bestand", "Inventory")),
        Row("spl", t("Testpegel", "Test level"), f"< {limit:g} dB" if limit else "dB SPL",
            t("Kalibrierten SPL-Wert am Messplatz ablesen. Schutzabschaltung und Reserve der Reihe prüfen. Bei unklarem Schutz anhalten.",
              "Read calibrated SPL at the measurement position. Check the abort limit and headroom for this series. Stop if protection is uncertain."), "number"),
        Row("stability", t("Stabilität", "Stability"), f"< {spread*1000:g} ms", t("Test starten", "Run test"), "test"),
        Row("snr", t("Störabstand", "SNR"), f"≥ {TEST_SNR_DB} dB", t("Ruhe prüfen", "Check noise"), "test"),
    ])
    if block in (1, 3):
        tests.append(Row("control", t("Vorab-Check", "Pre-check") if block == 1 else t("Kontrolle", "Control"),
                         t("Ausgewertet", "Reviewed"),
                         t("P01 und P04 mit Starter 10 auswerten. Vollständige Paare und Ergebnis vor dem Start prüfen.",
                           "Evaluate P01 and P04 with starter 10. Check complete pairs and result before starting.") if block == 1
                         else t("Kontrollmessung bei unveränderter Ansteuerung mit der gesicherten Referenz am gleichen Platz und Kanal vergleichen.",
                                "Compare the control with the saved reference at identical position, channel and drive level.")))
    return [(t("Raum", "Room"), room), (t("Geräte", "Devices"), devices),
            ("Windows", windows), ("REW", rew), ("Tests", tests)]
