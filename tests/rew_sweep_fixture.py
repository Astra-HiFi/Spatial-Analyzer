"""E1: reale Java-Kette, für Offlinefälle nur die gewählte Rolle variieren.

GET ohne Parameter, REW 5.40 Beta 156 API 0.9.9. Pfade aus CHAIN_SETTINGS_PATHS,
dazu /audio/java/ref-output-channel. Die Aufnahme zeigt L+R, Referenz L.
Die zulässigen Namen stammen aus rew_java_kanallisten_b156_20261221.json
(GET /audio/java/output-channels und /audio/java/ref-output-channels ohne
Parameter, SHA-256 im Git-Format mit LF
1b48cb65fb2e6f2b786810e4a0e1397f95563017448effa3efbf5c2833cfded4).
L und R als aktive Ausgänge sind Offlinevariationen der Aufnahme.
"""
import json
from pathlib import Path

from spatial_analyzer.rew_client import CHAIN_SETTINGS_PATHS

_RECORD = Path(__file__).parents[1] / "docs/belege/rew_messkampagne_b156_20261220.json"
# SHA-256 (Git, LF) 34f38fe096ee494e39aed79a5760af1e5b08fefac69686fea29292bc61eccad3


def java_chain(output="L+R"):
    answers = json.loads(_RECORD.read_bytes())["antworten"]
    paths = dict(CHAIN_SETTINGS_PATHS, java_ref="/audio/java/ref-output-channel")
    chain = {key: answers[path] for key, path in paths.items() if path in answers}
    assert chain["java_output_channel"] == {"channel": "L+R"}
    chain["java_output_channel"]["channel"] = output
    return chain


def sweep_fields(channel):
    # Unabhängig vom Produktcode. Vor und nach dem Sweep getrennte Objekte.
    output = {"L": "L", "R": "R", "LR": "L+R"}[channel]
    before = java_chain(output)
    return dict(
        rew_channel_before={k: before[k] for k in
                            ("driver", "java_output_channel", "java_ref", "timing_reference")},
        rew_chain=java_chain(output),
    )
