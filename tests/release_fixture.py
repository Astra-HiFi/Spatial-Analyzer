"""Nur synthetische Testdaten. Keine reale Timing-Freigabe."""


def valid_provenance(positions):
    return {
        "import_status": "GUELTIG", "phase_imported": True,
        "timing_qc": {"status": "OK", "reason": "synthetisch"},
        "measurements": [
            {"position_id": p["id"], "channel": ch, "import_status": "GUELTIG"}
            for p in positions for ch in ("l", "r", "lr", "sub") if ch in p
        ],
    }
