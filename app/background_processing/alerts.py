"""Email the owner, through Healthchecks.io, when a song list gets no deck.

Off unless SONG_ALERT_URL holds the check's private ping URL. An alert carries only the
job number and one of the fixed reasons below, never a message, lyrics or an error's text.
"""

import os
from urllib.request import Request, urlopen

# The first phrase found in a job's error decides the reason.
_REASONS = (
    ("Worker stopped", "the program stopped while working on it"),
    ("exceeded 30 minutes", "it took longer than 30 minutes"),
    ("Review required", "the change it asks for was unclear"),
    ("history could not be saved", "a deck was made in Drive, but it could not be recorded"),
    ("Gemini", "Gemini was unavailable or gave no usable answer"),
    ("oogle", "there was a problem with Google Drive or Slides"),
)


def alert_text(job, error):
    """What to tell the owner about a job that needs review; None for a message skipped on purpose."""
    error = error or ""
    if "No deck made:" in error:  # Chat, a programme, or a list that is no longer the newest.
        return None
    reason = next((reason for phrase, reason in _REASONS if phrase in error), "there was an unexpected problem")
    return f"Song list job {job} needs you: {reason}. Check Drive before posting the list again."


def send_alert(text):
    """Send one alert; raises OSError or ValueError if it was not accepted."""
    url = os.environ.get("SONG_ALERT_URL", "").strip().rstrip("/")
    if not url:
        return
    if not url.startswith("https://"):
        raise ValueError("SONG_ALERT_URL must start with https://")
    # Healthchecks.io emails only when a check goes from up to down, so reset it first:
    # otherwise a second failed list would be silent.
    for address in (url, url + "/fail"):
        with urlopen(Request(address, data=text.encode("utf-8"), method="POST"), timeout=15) as response:
            if response.read(100).strip() != b"OK":  # e.g. "OK (not found)" for a wrong address
                raise ValueError("Healthchecks.io did not accept the alert; check SONG_ALERT_URL.")
