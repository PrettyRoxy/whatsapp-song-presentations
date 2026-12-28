"""Find full lyrics online for songs that are not in the library.

Lyrics come only from LRCLIB (https://lrclib.net), a free public lyrics
database. Gemini is asked only to *name* the song (title and artist) from the
posted lines; its answer is never used as lyrics. Each candidate is returned as
a library-style record, and song_enrichment only uses one when the posted lines
appear in it with nearly the same words (or the posted title names it), so a wrong guess is
discarded rather than projected.
"""

import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

LRCLIB = "https://lrclib.net/api/search?"
USER_AGENT = "whatsapp-song-presentations (https://github.com/PrettyRoxy/whatsapp-song-presentations)"
# Names songs far better than the small model that splits up the message, which is the fallback.
NAMING_MODEL = "gemini-3.5-flash"
PER_QUERY = 4  # Results kept from each search; enough for a few versions of one song.
_ENTRY_NUMBER = re.compile(r"^\s*\d+\s*[.)]\s*")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_IDENTIFY_PROMPT = """
Identify the song that contains the lyric lines below (often a Christian worship
or gospel song, possibly Nigerian or Yoruba). Reply with only a JSON array of up
to 3 objects {"title": "...", "artist": "..."}, most likely first, or [] if you
do not know. Never quote or write any lyrics.
"""


def _words(text):
    return [word.casefold() for word in _WORD.findall(text)]


def _get_json(url, timeout):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def _stanzas(plain):
    """Blank-line stanzas; a stanza whose every line was already sung (a repeated
    chorus, however the site grouped it) is kept once, like library imports.

    Returns (stanzas, chorus): chorus is the index of the first stanza sung again
    later as a whole, so it can be shown after every verse; None if there is none.
    """
    stanzas, keysets, seen, chorus = [], [], set(), None
    for block in re.split(r"\n\s*\n", plain.replace("\r\n", "\n")):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        keys = {tuple(_words(line)) for line in lines} - {()}
        if not keys:
            continue
        if keys <= seen:
            if chorus is None and keys in keysets:
                chorus = keysets.index(keys)
            continue
        seen |= keys
        keysets.append(keys)
        stanzas.append(lines)
    return stanzas, chorus


def _record(hit, posted_title):
    track = str(hit.get("trackName") or "").strip()
    artist = str(hit.get("artistName") or "").strip()
    title_words = _words(posted_title)
    track_words = _words(track)
    # The posted first line names this song when its words appear in the track name.
    names_song = bool(title_words) and any(
        track_words[i:i + len(title_words)] == title_words for i in range(len(track_words)))
    stanzas, chorus = _stanzas(hit["plainLyrics"])
    return {
        "id": f"online:lrclib:{hit['id']}",
        "name": f"{track} – {artist}" if artist else track,
        "title": posted_title if names_song else track,
        "title_verified": names_song,
        "slides": stanzas,
        "origin": "online",
        "url": f"https://lrclib.net/api/get/{hit['id']}",
        **({"chorus": chorus} if chorus is not None else {}),
    }


def _identify(lines, timeout):
    """Song names Gemini suggests for the excerpt; [] without a key or on any failure."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return []
    for model in (NAMING_MODEL, os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")):
        if names := _ask_names(lines, model, api_key, timeout):
            return names
    return []


def _ask_names(lines, model, api_key, timeout):
    payload = {
        "systemInstruction": {"parts": [{"text": _IDENTIFY_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": "\n".join(lines)}]}],
        # The model's thinking counts towards the limit: a small one cuts off the answer.
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 4096},
    }
    request = Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
        text = "".join(part.get("text", "") for part in result["candidates"][0]["content"]["parts"]
                       if not part.get("thought"))
        guesses = json.loads(text)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError):
        return []
    if not isinstance(guesses, list):
        return []
    return [(str(guess["title"]).strip(), str(guess.get("artist") or "").strip())
            for guess in guesses[:3]
            if isinstance(guess, dict) and str(guess.get("title") or "").strip()]


def find_online_lyrics(lines, timeout=20):
    """Candidate library-style records for one posted song excerpt.

    Searches LRCLIB by the song names Gemini suggests, then by the posted first
    line (often the song title). Raises ValueError only when LRCLIB is unreachable.
    """
    if not lines:
        return []
    posted_title = _ENTRY_NUMBER.sub("", lines[0]).strip()
    # Gemini's guess carries the artist, so it finds the original over covers; the
    # posted first line (often the title) still covers songs Gemini does not know.
    queries = [{"track_name": title, **({"artist_name": artist} if artist else {})}
               for title, artist in _identify(lines, max(timeout, 40))]
    if len(_words(posted_title)) >= 2:
        queries.append({"q": posted_title})
    records, seen = [], set()
    for query in queries:
        try:
            hits = _get_json(LRCLIB + urlencode(query), timeout)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
            raise ValueError("Could not reach the online lyrics database (lrclib.net).") from error
        added = 0
        for hit in hits if isinstance(hits, list) else []:
            if added >= PER_QUERY:
                break
            if (not isinstance(hit, dict) or hit.get("instrumental") or hit.get("id") in seen
                    or not str(hit.get("plainLyrics") or "").strip()):
                continue
            seen.add(hit.get("id"))
            record = _record(hit, posted_title)
            if record["slides"]:
                records.append(record)
                added += 1
    return records
