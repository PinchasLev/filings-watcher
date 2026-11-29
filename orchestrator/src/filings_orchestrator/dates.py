"""One canonical form for calendar dates: ISO "YYYY-MM-DD".

SQLite has no date type, so dates are stored as text and compared as text. That is only
correct when every value has the same shape: ISO dates sort the same as text and as dates,
but EDGAR's daily index files dates compact ("20261124"), and "2026-11-26" > "20261124" is
False as text (a dash sorts below a digit). Mixing the two silently broke every "8-K filed
after this 10-K" comparison for filings ingested from the daily index.

So every date is normalized here, where it enters the system, and the database rejects
anything else (migration 029, ADR 0044). Code never compares dates in another shape.
"""

from __future__ import annotations

import re
from datetime import date

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def parse_filing_date(value: str) -> date:
    """A filing-date string in any shape EDGAR uses, as a `date`.

    Accepts:
      - "20260515"                  daily-index compact YYYYMMDD
      - "2026-05-15"                ISO date
      - "2026-06-05T09:05:09-04:00" Atom-feed ISO 8601 with offset (the date part)
    """
    s = value.strip()
    if len(s) == 8 and s.isdigit():
        return date(int(s[0:4]), int(s[4:6]), int(s[6:8]))
    if _ISO_DATE_RE.match(s):
        return date.fromisoformat(s[:10])
    raise ValueError(f"unrecognised date format: {value!r}")


def iso_date(value: str) -> str:
    """`value` as the canonical ISO date "YYYY-MM-DD"."""
    return parse_filing_date(value).isoformat()
