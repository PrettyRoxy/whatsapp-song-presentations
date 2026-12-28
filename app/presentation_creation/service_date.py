"""Pick the service date for a song list and name its Drive folder.

The date comes from the list's first line, or the line before the songs that names the
service ("Sunday 20 December Song List", "Dec 20th", "12/20/2026", "Christmas Service",
"31st night service"); otherwise it is the coming Sunday (today
if it is Sunday) in the church's time zone, SONG_TIMEZONE (default New York).
"""

import os
import re
from datetime import UTC, date, datetime, timedelta

_FOLDER = re.compile(r"(\d\d)-(\d\d)-(\d{4}) .*Service")

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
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


# Services named after their day. A "Christmas song list" or carol service can be any day.
_NAMED_DAYS = (
    (re.compile(r"\b(?:christmas|xmas)\s+eve\b", re.IGNORECASE), 12, 24),
    (re.compile(r"\b(?:christmas|xmas)\s+(?:day|service)\b", re.IGNORECASE), 12, 25),
    (re.compile(r"\bnew\s+year(?:['’]?s)?\s+eve\b|\b31st[\s-]*night\b"
                r"|\b(?:cross[\s-]*over|watch[\s-]*night)\s+(?:night|service)\b", re.IGNORECASE), 12, 31),
    (re.compile(r"\bnew\s+year(?:['’]?s)?\s+(?:day|service)\b", re.IGNORECASE), 1, 1),
)
# "the 31st" without a month. "The 2nd service" is a count, so the first days are left out.
_DAY_ONLY = re.compile(r"\bthe\s+(?P<day>[4-9]|[12]\d|3[01])(?:st|nd|rd|th)\b", re.IGNORECASE)
_NAMES_SERVICE = re.compile(r"\bservice\b|\bsong\s+list\b", re.IGNORECASE)


def local_day(timestamp=None):
    """The day of a Unix time (default now) in the church's time zone; the server runs on UTC."""
    moment = datetime.now(UTC) if timestamp is None else datetime.fromtimestamp(timestamp, UTC)
    try:
        from zoneinfo import ZoneInfo
        return moment.astimezone(ZoneInfo(os.environ.get("SONG_TIMEZONE", "America/New_York"))).date()
    except Exception:
        return moment.astimezone().date()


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
    named = next((_infer_year(month, day, today) for pattern, month, day in _NAMED_DAYS
                  if pattern.search(heading)), None)
    if named is None and (match := _DAY_ONLY.search(heading)):
        coming = (today + timedelta(days=ahead) for ahead in range(62))
        return next(day for day in coming if day.day == int(match.group("day")))
    return named


def next_sunday(today):
    return today + timedelta(days=(6 - today.weekday()) % 7)


def service_date(message, today=None):
    today = today or local_day()
    from app.song_processing.song_plan import is_song_heading

    heading, *rest = message.strip().splitlines() or [""]
    found = date_in_heading(heading, today)
    # A greeting may come first: look on to the line that names the service, but not into the songs.
    for line in rest:
        if found or is_song_heading(line):
            break
        if _NAMES_SERVICE.search(line):
            found = date_in_heading(line, today)
    return found or next_sunday(today)


def folder_name(day):
    """e.g. "12-27-2026 Sunday Service" or "12-25-2026 Christmas Service"."""
    kind = {(12, 24): "Christmas Eve", (12, 25): "Christmas"}.get((day.month, day.day)) or _WEEKDAYS[day.weekday()]
    return f"{day:%m-%d-%Y} {kind} Service"


def folder_date(name):
    """The date of a service folder; None for any other folder."""
    match = _FOLDER.fullmatch(name)
    try:
        return date(int(match[3]), int(match[1]), int(match[2])) if match else None
    except ValueError:
        return None


def service_folder_name(message, today=None):
    return folder_name(service_date(message, today))


def is_for_service(day, set_name, presentation):
    """Whether a saved deck is for this service date.

    Decks saved before service dates were recorded (all by December 2026) go by the
    date in their first line; without one they belong to no known service.
    """
    if "service_date" in presentation:
        return presentation["service_date"] == day.isoformat()
    return date_in_heading(set_name, date(2026, 12, 25)) == day
