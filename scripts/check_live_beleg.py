"""CI-Prüfung M4: Live-Beleg für PRs, die REW-Wege ändern (Regel E2, docs/REW_KONVENTIONEN.md).

Bezug: docs/SPECIFICATION.md Abschnitt 3.H.

Ändert ein PR REW-Code oder ein Werkzeugprofil, muss die PR-Beschreibung eine Zeile
`Live-Beleg: docs/belege/<datei>.json` mit einer im PR-Stand vorhandenen Datei enthalten,
oder `Live-Beleg: entfällt – <Begründung>` (mindestens 15 Zeichen), z. B. bei reinen
Umbenennungen ohne geändertes REW-Verhalten.

Aufruf in der CI: geänderte Dateien zeilenweise auf stdin, PR-Text in der Umgebungsvariablen
PR_BODY. Exit 0 = in Ordnung, 1 = Beleg fehlt.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

REW_MUSTER = (
    "spatial_analyzer/rew_*.py",
    "spatial_analyzer/tool_profile.py",
    "spatial_analyzer/tool_profiles/rew_*.json",
    "spatial_analyzer/messkampagne.py",
    "spatial_analyzer/guided_session.py",
)

_BELEG = re.compile(r"^\s*Live-Beleg:\s*`?(docs/belege/[^\s`]+\.json)", re.MULTILINE)
_ENTFAELLT = re.compile(r"^\s*Live-Beleg:\s*entf(?:ä|ae)llt\s*[–—:-]\s*(.+)$", re.MULTILINE | re.IGNORECASE)


def rew_dateien(geaendert: Iterable[str]) -> list[str]:
    """Geänderte Dateien, die einen REW-Weg betreffen."""
    return sorted(
        d for d in (x.strip().replace("\\", "/") for x in geaendert)
        if d and any(fnmatch.fnmatchcase(d, m) for m in REW_MUSTER)
    )


def pruefe(
    geaendert: Iterable[str], pr_text: str, existiert: Callable[[str], bool]
) -> tuple[bool, str]:
    """(ok, Meldung) für die geänderten Dateien und den PR-Text."""
    betroffen = rew_dateien(geaendert)
    if not betroffen:
        return True, "Kein REW-Weg geändert, kein Live-Beleg nötig."
    text = pr_text or ""
    belege = _BELEG.findall(text)
    fehlend = [b for b in belege if not existiert(b)]
    if belege and not fehlend:
        return True, "Live-Beleg vorhanden: " + ", ".join(belege)
    if fehlend:
        return False, "Live-Beleg nicht im PR-Stand gefunden: " + ", ".join(fehlend)
    m = _ENTFAELLT.search(text)
    if m and len(m.group(1).strip()) >= 15:
        return True, "Live-Beleg entfällt, Begründung: " + m.group(1).strip()
    return False, (
        "REW-Weg geändert (" + ", ".join(betroffen) + "), aber keine Zeile "
        "'Live-Beleg: docs/belege/<datei>.json' bzw. 'Live-Beleg: entfällt – <Begründung>' "
        "in der PR-Beschreibung (Regel E2, docs/REW_KONVENTIONEN.md)."
    )


def main() -> int:
    ok, meldung = pruefe(sys.stdin.read().splitlines(), os.environ.get("PR_BODY", ""),
                         lambda p: Path(p).is_file())
    print(meldung)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
