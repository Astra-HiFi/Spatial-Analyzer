"""Belegte REW-Konventionen für Produktion und Testattrappen.

Siehe docs/SPECIFICATION.md Abschnitt 3.H und docs/REW_KONVENTIONEN.md.
Die Werte ersetzen keine Profilfreigabe.
Quelle für b156 ist docs/belege/rew_rohdaten_b156_20261219.json.
"""
from __future__ import annotations

import numpy as np

# b156, ir_rueckweg und ir_detail.meta. Multiplikation vor dem Big-Endian-Export.
IR_ROH = "/impulse-response?normalised=false"
IR_NORMIERT = "/impulse-response?normalised=true"
IR_EINHEIT = "percent"
IR_FAKTOR = np.float32(100)

# b156, rms_average.ohne_ir, Antwort auf IR_ROH und /ir-windows.
OHNE_IR_STATUS = 400
OHNE_IR_ENDE = "does not have an impulse response"

# b154/b156, docs/belege/rew_smoothing_none_20261219.json und fr_gegen_fft.
# Keine ppo-Angabe. Das lineare Raster ist zusätzlich zu prüfen.
UNGEGLAETTET = "None"
FR_LINEAR = f"/frequency-response?smoothing={UNGEGLAETTET}"

# b156, sicherung_mdat.save und sicherung_mdat.load.
SAVE_ALL_STATUS = 200
LOAD_STATUS = 202
