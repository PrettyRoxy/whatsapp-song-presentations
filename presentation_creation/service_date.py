"""Pick the service date for a song list and name its Drive folder.

The date comes from the list's first line when it names one ("Sunday 20 December
Song List", "Dec 20th", "12/20/2026"); otherwise it is the coming Sunday (today
if it is Sunday) in the church's time zone, SONG_TIMEZONE (default New York).
"""

from datetime import date, datetime, timedelta
import os
import re

FOLDER_FORMAT = "{:%m-%d-%Y} Sunday Service"

_MONTHS = {name: number for number, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
    ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
    ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
    ("dec", "december"),
), start=1) for name in names}
_MONTH = r"(?P<month>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s*(?P<year>\d{4}))?"
_PATTERNS = (
    re.compile(r"\b" + _MONTH + r"\s+" + _DAY + r"\b" + _YEAR, re.IGNORECASE),
    re.compile(r"\b" + _DAY + r"(?:\s+of)?\s+" + _MONTH + r"\b" + _YEAR, re.IGNORECASE),
    re.compile(r"\b(?P<month>\d{1,2})[/-](?P<day>\d{1,2})(?:[/-](?P<year>\d{2}|\d{4}))?\b"),
)


def local_today():
    """Today in the church's time zone; the server itself runs on UTC."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.environ.get("SONG_TIMEZONE", "America/New_York"))).date()
    except Exception:
        return date.today()


def _infer_year(month, day, today):
    """Year that puts month/day nearest today (a list may be posted before or after)."""
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((candidate - today).days) < abs((best - today).days):
            best = candidate
    return best


def date_in_heading(heading, today):
    """The date named in the list's first line, or None."""
    for pattern in _PATTERNS:
        for match in pattern.finditer(heading):
            month = match.group("month")
            month = _MONTHS[month.casefold()] if not month.isdigit() else int(month)
            day = int(match.group("day"))
            year = match.group("year")
            try:
                if year:
                    year = int(year) + (2000 if len(year) == 2 else 0)
                    return date(year, month, day)
                found = _infer_year(month, day, today)
            except ValueError:
                continue
            if found:
                return found
    return None


def next_sunday(today):
    return today + timedelta(days=(6 - today.weekday()) % 7)


def service_date(message, today=None):
    today = today or local_today()
    lines = message.strip().splitlines()
    heading = lines[0] if lines else ""
    return date_in_heading(heading, today) or next_sunday(today)


def service_folder_name(message, today=None):
    return FOLDER_FORMAT.format(service_date(message, today))
