"""Einfaches Kommandozeilen-Interface: `python -m spatial_analyzer analyze ...`.

Siehe docs/SPECIFICATION.md Abschnitt 3.F ("Einfaches Kommandozeilen-
Interface ... zur Auswertung von .mdat-Dateien oder REW-API-Sitzungen").
Da der echte .mdat-Byte-Parser noch nicht verifiziert ist (siehe mdat.py),
arbeitet der `analyze`-Befehl auf der dokumentierten JSON-Zwischenform
(siehe pipeline.py-Docstring), nicht auf echten Binaer-.mdat-Dateien.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from spatial_analyzer.compare import run_compare
from spatial_analyzer.pipeline import run_pipeline
from spatial_analyzer.reporting import channel_scope_note, release_banner
from spatial_analyzer.validator import has_errors, validate_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spatial_analyzer",
        description="REW-Mehrpositions-Analyzer (KEF LS50 Wireless + Saxx DS 120 DSP).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze = subparsers.add_parser(
        "analyze",
        help="Analysiert eine JSON-Messdatei und schreibt Report + Exporte in ein Verzeichnis.",
    )
    analyze.add_argument("input", help="Pfad zur JSON-Eingabedatei (siehe pipeline.py-Docstring)")
    analyze.add_argument("output_dir", help="Zielverzeichnis fuer Report, CSV, JSON, HTML und Exporte")
    analyze.add_argument(
        "--dry-run",
        action="store_true",
        help="Nur die Eingabedatei pruefen (Schema/Plausibilitaet), keine Analyse rechnen.",
    )

    compare = subparsers.add_parser(
        "compare",
        help="Vergleicht zwei abgeschlossene 'analyze'-Durchlaeufe (vorher/nachher).",
    )
    compare.add_argument("before_dir", help="Ausgabeverzeichnis der Vorher-Messung")
    compare.add_argument("after_dir", help="Ausgabeverzeichnis der Nachher-Messung")
    compare.add_argument("output_dir", help="Zielverzeichnis fuer compare_report.json/html")

    saxx = subparsers.add_parser(
        "saxx-preview",
        help="Zeigt die Saxx-DS120-Abbildung eines filter_export.json (nur Vorschau, keine Datei, keine Hardware).",
    )
    saxx.add_argument("export_json", help="Pfad zu filter_export_saxx.json (aus 'analyze')")

    apo = subparsers.add_parser(
        "apo-export",
        help="Schreibt ein freigegebenes filter_export.json (KEF) im Equalizer-APO-Textformat (fuer KEFplayer).",
    )
    apo.add_argument("export_json", help="Pfad zu filter_export_kef.json (aus 'analyze')")
    apo.add_argument("output", help="Zielpfad der APO-Textdatei")
    apo.add_argument("--allow-unreleased", action="store_true",
                     help="Auch nicht freigegebene Exporte schreiben (nur zur Sichtung: Sperrzeile, Filter OFF, "
                          "Dateiname mit _NICHT_FREIGEGEBEN)")
    apo.add_argument("--overwrite", action="store_true", help="Vorhandene Zieldatei ueberschreiben")

    sd4 = subparsers.add_parser(
        "mosconi-sd4",
        help="Schreibt PEQ, Delay, Level, Phase, Hoch-/Tiefpass (Ausgang 1-10) in eine KOPIE einer Mosconi-PICO-.SD4-Vorlage (nur Parameterbytes).",
    )
    sd4.add_argument("template", help="Vorlage (.SD4, mit Mosconi-GUI V3.51 gespeichert); wird nie veraendert")
    sd4.add_argument("output", help="Zieldatei (.SD4); nie die Vorlage, vorhandene nur mit --overwrite")
    sd4.add_argument("peq_json", help='JSON: {"peq": {"1": [{"fc_hz": 100, "q": 1.0, "gain_db": -3.0, "type": "peq"}]}, '
                     '"channels": {"1": {"delay_ms": 1.0, "level_db": -2.0, "phase_deg": 180, '
                     '"highpass": {"type": "linkwitz", "slope_db": 24, "fc_hz": 80}}}}')
    sd4.add_argument("--overwrite", action="store_true", help="Vorhandene Zieldatei ueberschreiben")

    rew_import = subparsers.add_parser(
        "import-rew",
        help="Baut aus einem guided-session-Manifest und der laufenden REW-API (nur GET) die Eingabe-JSON fuer 'analyze'.",
    )
    rew_import.add_argument("manifest", help="Pfad zu session_manifest.json (aus der guided session)")
    rew_import.add_argument("output", help="Zielpfad der Eingabe-JSON fuer 'analyze'")
    rew_import.add_argument(
        "--room",
        nargs=3,
        type=float,
        metavar=("LAENGE", "BREITE", "HOEHE"),
        help="Raummasse in m (optional, z. B. 5.72 3.72 2.40)",
    )
    rew_import.add_argument("--base-url", default=None, help="REW-API-Adresse (Standard: http://localhost:4735)")
    rew_import.add_argument(
        "--mic-seriennummer",
        default=None,
        help="Seriennummer des Messmikrofons (z. B. 702-9991); Kalibrierdatei einer anderen Seriennummer sperrt "
        "den Import, ohne Angabe nur Hinweis 'nicht geprueft' (#153)",
    )
    rew_import.add_argument(
        "--koordinaten",
        default=None,
        help="JSON-Datei {Positions-ID: [x, y, z] in m} fuer die Pruefung der raeumlichen Abdeckung (#155)",
    )
    rew_import.add_argument(
        "--modengeometrie",
        help="JSON-Datei mit source_positions_m und dimension_ranges_m für die axiale Diagnose (#103)",
    )
    rew_import.add_argument(
        "--aba-zustand",
        choices=["B"],
        default=None,
        help="Rev. 49: Block-3-Messungen im Zustand B importieren (B_L/B_R als l/r, B_LR an P01 als lr)",
    )
    rew_import.add_argument(
        "--t-e0",
        type=float,
        default=None,
        help="Wiederholstreuung T_E0 in dB fuer das Urteil der L+R-Summenpruefung (ohne: Status OFFEN)",
    )

    probe = subparsers.add_parser(
        "timing-probe",
        help="Beleg Timing-Referenz: REW-Text 'timingReference' je Messung neben .mdat 'usedTimingRef' (nur lesen). Exitcode 2 bei WIDERSPRUCH.",
    )
    probe.add_argument("--mdat", nargs="*", default=[], help=".mdat-Dateien derselben Messungen (aus REW gespeichert)")
    probe.add_argument("--out", default=None, help="Beleg als JSON speichern")
    probe.add_argument("--base-url", default=None, help="REW-API-Adresse (Standard: http://localhost:4735)")

    return parser


def _run_timing_probe(mdat_paths: list[str], out: str | None, base_url: str | None) -> int:
    from spatial_analyzer.rew_client import DEFAULT_BASE_URL, ReadOnlyRewClient, RewApiError
    from spatial_analyzer.timing_probe import build_report, collect_api, collect_mdat

    client = ReadOnlyRewClient(base_url=base_url or DEFAULT_BASE_URL, timeout_s=60.0)
    try:
        api_rows = collect_api(client)
    except RewApiError as exc:
        print(f"REW-API nicht erreichbar: {exc}")
        return 1
    mdat, errors = collect_mdat(mdat_paths)
    report = build_report(api_rows, mdat)
    report["mdat_errors"] = errors
    for row in report["rows"]:
        flag = row["mdat_used_timing_reference"]
        print(f"{row['title']!s:30} | {row.get('timing_reference')!s:30} | usedTimingRef={flag}")
    for err in errors:
        print(f"Hinweis .mdat: {err}")
    print(f"Ergebnis: {report['verdict']} - {report['reason']}")
    if out:
        try:
            Path(out).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        except OSError as exc:
            print(f"Beleg konnte nicht gespeichert werden: {exc}")
            return 1
        print(f"Beleg gespeichert: {out}")
    return 2 if report["verdict"] == "WIDERSPRUCH" else 0


def _run_import_rew(
    manifest: str,
    output: str,
    room: list[float] | None,
    base_url: str | None,
    aba_state: str | None = None,
    t_e0_db: float | None = None,
    mic_serial: str | None = None,
    coordinates_path: str | None = None,
    geometry_path: str | None = None,
) -> int:
    from spatial_analyzer.rew_client import DEFAULT_BASE_URL, ReadOnlyRewClient, RewApiError
    from spatial_analyzer.rew_import import RewImportError, import_from_manifest, import_warnings

    client = ReadOnlyRewClient(base_url=base_url or DEFAULT_BASE_URL, timeout_s=60.0)
    try:
        room_dims = (float(room[0]), float(room[1]), float(room[2])) if room else None
        coordinates = None
        if coordinates_path:
            try:
                coordinates = json.loads(Path(coordinates_path).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RewImportError(f"Koordinatendatei nicht lesbar: {exc}") from exc
        geometry = None
        if geometry_path:
            try:
                geometry = json.loads(Path(geometry_path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise RewImportError(f"Modengeometrie nicht lesbar: {exc}") from exc
            if not isinstance(geometry, dict):
                raise RewImportError("Modengeometrie muss ein JSON-Objekt sein")
        result = import_from_manifest(
            manifest, output, client, room_dims, aba_state, t_e0_db, mic_serial, coordinates, geometry,
        )
    except (RewImportError, RewApiError) as exc:
        print(f"Import nicht moeglich: {exc}")
        return 1
    n_sub = sum(1 for p in result["positions"] if "sub" in p)
    print(f"Eingabe-JSON geschrieben nach: {output}")
    print(f"Positionen: {len(result['positions'])} (davon mit Sub: {n_sub})")
    try:
        manifest_data = json.loads(Path(manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest_data = {}
    # dict.fromkeys: gleiche Befunde aus Manifest und Live-Pruefung nur einmal ausgeben.
    all_warnings = import_warnings(manifest_data, aba_state) + list(result["provenance"].get("metadata_warnings", []))
    for warning in dict.fromkeys(all_warnings):
        print(f"Hinweis: {warning}")
    # #153: Status je Messung sichtbar machen; ein eingeschraenkter Import ist kein gueltiger.
    rows = result["provenance"].get("measurements", [])
    limited = [r["measurement_name"] for r in rows if r.get("import_status") != "GUELTIG"]
    print(f"Importstatus: {result['provenance'].get('import_status')} ({len(limited)} von {len(rows)} Messungen eingeschraenkt)")
    for name in limited:
        print(f"  eingeschraenkt: {name}")
    return 0


def _run_saxx_preview(path: str) -> int:
    from spatial_analyzer.adapters.saxx_ds120 import SaxxAdapterError, build_preview, render_preview
    from spatial_analyzer.filter_export import FilterExportError, load_filter_export

    try:
        print(render_preview(build_preview(load_filter_export(path))), end="")
    except (FilterExportError, SaxxAdapterError, ValueError) as exc:
        print(f"Saxx-Vorschau nicht moeglich: {exc}")
        return 1
    return 0


def _verified_export(path: Path, allow_unreleased: bool):
    """#232: Nur die tatsaechlich geprueften Bytes zur Anwendung weitergeben."""
    import hashlib
    import re

    from spatial_analyzer.atomic_io import sha256_of
    from spatial_analyzer.filter_export import validate_filter_export
    from spatial_analyzer.pipeline import RUN_FILES_NAME, _FILTER_EXPORT_FILES, _RUN_OUTPUT_FILES

    manifest = path.parent / RUN_FILES_NAME
    content = path.read_bytes()
    if not manifest.exists():
        if not allow_unreleased or any((path.parent / name).exists() for name in _RUN_OUTPUT_FILES):
            raise ValueError("run_files.json fehlt. Einzeldateien nur mit --allow-unreleased (OFF).")
        return validate_filter_export(json.loads(content)), True

    raw = manifest.read_bytes()
    run = json.loads(raw)
    if not isinstance(run, dict) or not re.fullmatch("[0-9a-f]{64}", str(run.get("input_sha256"))):
        raise ValueError("run_files.json: ungueltiger Eingabehash")
    files = run.get("files")
    required = set(_RUN_OUTPUT_FILES) - {"NICHT_FREIGEGEBEN.txt"}
    if (not isinstance(files, dict) or path.name not in _FILTER_EXPORT_FILES
            or not (required | {path.name}) <= files.keys()
            or set(files) - set(_RUN_OUTPUT_FILES + _FILTER_EXPORT_FILES)):
        raise ValueError("run_files.json: unvollstaendige oder unbekannte Dateiliste")
    for name, expected in files.items():
        item = path.parent / name
        if item.is_symlink() or not item.is_file():
            raise ValueError(f"Lauf unvollstaendig: {name}")
        digest = hashlib.sha256(content).hexdigest() if name == path.name else sha256_of(item)
        if digest != expected:
            raise ValueError(f"SHA-256 stimmt nicht: {name}")
    if manifest.read_bytes() != raw:
        raise ValueError("Lauf waehrend der Pruefung geaendert")
    return validate_filter_export(json.loads(content)), False


def _warn_previous_run(output_dir: str) -> None:
    from spatial_analyzer.pipeline import RUN_FILES_NAME

    try:
        run = json.loads((Path(output_dir) / RUN_FILES_NAME).read_bytes())
        digest = run["input_sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    print(f"WARNUNG: Der Ordner enthaelt den vorherigen Lauf (Eingabe SHA-256: {digest}).")


def _run_apo_export(path: str, output: str, allow_unreleased: bool, overwrite: bool) -> int:
    from spatial_analyzer.apo_export import ApoExportError, export_apo_txt
    from spatial_analyzer.filter_export import FilterExportError, is_device_released

    from pathlib import Path

    target = Path(output)
    existed_before = target.exists()

    def _warn_stale(written: Path | None) -> None:
        # Issue #166: eine am Ziel liegende Datei aus einem frueheren Export nie stillschweigend stehen lassen.
        if existed_before and (written is None or written.resolve() != target.resolve()):
            print(f"WARNUNG: {target} stammt aus einem frueheren Export und gehoert NICHT zu diesem Export; "
                  "sie wurde nicht ersetzt und ist nicht das Ergebnis dieses Aufrufs.")

    try:
        doc, standalone = _verified_export(Path(path), allow_unreleased)
        written = export_apo_txt(output, doc, allow_unreleased=allow_unreleased, overwrite=overwrite,
                                 force_off=standalone)
        released = not standalone and is_device_released(doc)
    except (ApoExportError, FilterExportError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f"APO-Export nicht moeglich: {exc}")
        _warn_stale(None)
        return 1
    print(f"APO-Datei geschrieben: {written}")
    _warn_stale(written)
    if not released:
        print("Hinweis: NICHT FREIGEGEBEN - nur zur Sichtung; Filter stehen auf OFF, Preamp 0 dB, KEFplayer laedt die Datei nicht.")
    return 0


def _run_mosconi_sd4(template: str, output: str, peq_json: str, overwrite: bool) -> int:
    import json

    from spatial_analyzer.adapters.mosconi_pico.sd4 import Sd4Error, export_sd4

    try:
        with open(peq_json, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict) or set(doc) - {"peq", "channels"} or not (doc.get("peq") or doc.get("channels")):
            raise Sd4Error('JSON braucht "peq" und/oder "channels" (Objekt Kanal -> Bandliste bzw. Parameter).')
        parts = {}
        for name in ("peq", "channels"):
            if name not in doc:
                continue
            if not isinstance(doc[name], dict):
                raise Sd4Error(f'"{name}" muss ein Objekt Kanal -> Wert sein.')
            keys = list(doc[name])
            if any(not (isinstance(k, str) and k.isascii() and k.isdigit() and k == str(int(k))) for k in keys):
                raise Sd4Error('Kanalschluessel muessen Dezimalzahlen ohne fuehrende Null sein ("1", "5", ...).')
            parts[name] = {int(k): v for k, v in doc[name].items()}
        report = export_sd4(template, output, peq=parts.get("peq"), channels=parts.get("channels"), overwrite=overwrite)
    except (Sd4Error, OSError, ValueError) as exc:
        print(f"Mosconi-SD4-Export nicht moeglich: {exc}")
        return 1
    print(f"SD4 geschrieben: {output} ({report.bands_written} PEQ-Baender, PEQ-Kanaele {sorted(report.channels)}).")
    for adj in report.adjustments:
        print(f"Anpassung: {adj}")
    print(f"Hinweis: {report.note}")
    return 0


def _run_dry_run(input_path: str) -> int:
    issues = validate_file(input_path)
    if not issues:
        print(f"Keine Beanstandungen: {input_path} sieht gueltig aus.")
        return 0

    for issue in issues:
        print(str(issue))

    n_errors = sum(1 for i in issues if i.severity == "error")
    n_warnings = len(issues) - n_errors
    print(f"\n{n_errors} Fehler, {n_warnings} Hinweis(e).")
    if has_errors(issues):
        print("Eingabedatei ist NICHT lauffaehig - bitte Fehler oben beheben.")
        return 1
    print("Keine Fehler gefunden, nur Hinweise - 'analyze' sollte laufen.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "analyze":
        if args.dry_run:
            return _run_dry_run(args.input)

        issues = validate_file(args.input)
        if has_errors(issues):
            _warn_previous_run(args.output_dir)
            print("Eingabedatei enthaelt Fehler - Analyse wird nicht gestartet:\n")
            for issue in issues:
                if issue.severity == "error":
                    print(str(issue))
            print("\nTipp: 'analyze ... --dry-run' zeigt auch die Hinweise (Warnungen) an.")
            return 1

        previous = Path(args.output_dir) / "run_files.json"
        old_manifest = previous.read_bytes() if previous.is_file() else None
        try:
            report = run_pipeline(args.input, args.output_dir)
        except (OSError, ValueError) as exc:
            print(f"Analyse abgebrochen: {exc}")
            if old_manifest is not None and previous.is_file() and previous.read_bytes() == old_manifest:
                _warn_previous_run(args.output_dir)
            return 1
        print(f"Report geschrieben nach: {args.output_dir}")
        # Issue #164: eindeutige Statuszeile (Bericht und CLI zeigen denselben Freigabestatus).
        print(f"Freigabe: {release_banner(report.do_no_harm)[1]}")
        print(f"Modenkandidaten gefunden (nicht bestaetigt): {len(report.mode_confirmations)}")
        print(f"EQ-Vorschlaege L: {len(report.eq_proposals_l)}, R: {len(report.eq_proposals_r)}")
        n_bass = len(report.bass_findings_l or []) + len(report.bass_findings_r or [])
        if report.bass_eq_suspended:
            print(f"Bassbefunde (Diagnose, Bass-EQ ausgesetzt): {n_bass}")
        print(f"Hinweis: {channel_scope_note(report.lr_sum_check)}")
        for note in report.notes:
            print(f"Hinweis: {note}")
        return 0

    if args.command == "compare":
        compare_report = run_compare(args.before_dir, args.after_dir, args.output_dir)
        print(f"Vergleichsbericht geschrieben nach: {args.output_dir}")
        for note in compare_report.notes:
            print(f"Hinweis: {note}")
        return 0

    if args.command == "import-rew":
        return _run_import_rew(
            args.manifest, args.output, args.room, args.base_url, args.aba_zustand, args.t_e0, args.mic_seriennummer,
            args.koordinaten, args.modengeometrie,
        )

    if args.command == "timing-probe":
        return _run_timing_probe(args.mdat, args.out, args.base_url)

    if args.command == "saxx-preview":
        return _run_saxx_preview(args.export_json)

    if args.command == "mosconi-sd4":
        return _run_mosconi_sd4(args.template, args.output, args.peq_json, args.overwrite)

    if args.command == "apo-export":
        return _run_apo_export(args.export_json, args.output, args.allow_unreleased, args.overwrite)

    parser.error(f"Unbekannter Befehl: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
