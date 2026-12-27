"""Read the capture time from file names such as "2016-07-17 17.48.28.jpg"."""
from __future__ import annotations

import re
from datetime import datetime

# Datum mit gleichem Trenner (2016-07-17, 2016_07_17) oder ohne (20160717).
_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d\d)([-_.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
    r"(?=\D|$|\d{6}(?:\d{3})?(?!\d))"
)
# Direkt danach die Uhrzeit, optional mit Millisekunden.
_TIME = re.compile(
    r"(?:\s+(?:at|um)\s+|[-_ T.]{0,3})([01]\d|2[0-3])([-_.:]?)([0-5]\d)\2([0-5]\d)"
    r"(?=\D|$|\d{3}(?!\d))",
    re.IGNORECASE,
)
NOON = "nur Datum im Namen, Uhrzeit 12:00 angenommen"
UTC = "Uhrzeit im Namen ist UTC"


def date_from_filename(name: str) -> tuple[datetime, str] | None:
    """Return (time, note) or None if the name contains no plausible date."""
    stem = name.rsplit(".", 1)[0]
    for match in _DATE.finditer(stem):
        year, _, month, day = match.groups()
        try:
            date = datetime(int(year), int(month), int(day), 12)
        except ValueError:
            continue
        if date.date() > datetime.now().date():
            continue
        time = _TIME.match(stem, match.end())
        if time is None:
            return date, NOON
        hour, _, minute, second = time.groups()
        # Pixel-Handys benennen Dateien in Weltzeit.
        note = UTC if stem.upper().startswith("PXL_") else ""
        return date.replace(hour=int(hour), minute=int(minute), second=int(second)), note
    return None
