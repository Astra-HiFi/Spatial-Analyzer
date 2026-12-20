"""Sieben Sweeps am festen Ort, siehe docs/SPECIFICATION.md Abschnitt Sweep-Vorabtest V01 bis V07."""

# raum_akustik.md 15.9, Rev. 52. Der Vorabtest hat seinen eigenen Variantenplan.
WOHNZIMMER_SWEEP_LAENGE = "512k"

# Vorabtest am festen Hauptplatz. V01..V07 sind Schritte am selben Ort.
SWEEP_TEST = {
    f"V{i:02d}": (variant, 2000 if variant == "A" else 20000, "1M" if variant == "C" else "512k")
    for i, variant in enumerate("ABCBCBA", 1)
}
