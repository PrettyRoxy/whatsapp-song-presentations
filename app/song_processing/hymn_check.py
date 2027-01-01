"""Compare a hymn's slides with an outside hymnal and report verses they do not have.

Hymnals leave out verses and change words on purpose, so this only informs the report:
it never changes a slide. Two free hymnals are tried, and only a hymn's title or first
line is sent: Open Hymnal (one page with every hymn) and the Timeless Truths library.
"""

import html
import re
from functools import lru_cache
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.song_processing.hymn_format import is_hymn
from app.song_processing.learned_songs import song_groups

OPEN_HYMNAL = "https://openhymnal.org/alllyrics.html"
TIMELESS_TRUTHS = "https://library.timelesstruths.org/music/"
_LABEL = re.compile(r"^[\W\d\u0394]*(?:(?:refrain|chorus)\b[^:]{0,20}:\s*)?", re.IGNORECASE)
_SMALL_WORDS = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "the", "to", "with"}


def _fetch(url):
    request = Request(url, headers={"User-Agent": "whatsapp-song-presentations"})
    with urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8", "replace")


def _text(markup):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _words(text):
    return re.findall(r"[^\W_]+", re.sub(r"['’‘]", "", text.casefold()))


def _pairs(text):
    words = _words(text)
    return set(zip(words, words[1:], strict=False))


@lru_cache(maxsize=1)
def _open_hymnal():
    """The verses of every hymn on the page."""
    hymns = []
    for entry in _fetch(OPEN_HYMNAL).split("<h3>")[1:]:
        paragraphs = [_text(part) for part in re.findall(r"<p>(.*?)</p>", entry, re.DOTALL) if "<i>Words" not in part]
        hymns.append([_LABEL.sub("", text) for text in paragraphs if text])
    return hymns


def _timeless_truths(titles):
    """The verses on the page named after each title, where there is one."""
    hymns = []
    for title in titles:
        words = re.sub(r"[^\w\s-]", "", title).split()
        name = "_".join(word.lower() if position and word.lower() in _SMALL_WORDS else word[:1].upper() + word[1:]
                        for position, word in enumerate(words))
        try:
            page = _fetch(TIMELESS_TRUTHS + quote(name) + "/")
        except HTTPError as error:
            if error.code == 404:
                continue
            raise
        verses = re.search(r"<div class='verses'.*?</div>", page, re.DOTALL)
        if verses:
            parts = re.findall(r"<(?:li|p)\b[^>]*>(.*?)</(?:li|p)>", verses[0], re.DOTALL)
            hymns.append([_LABEL.sub("", text) for part in parts if (text := _text(part))])
    return hymns


def _missing(lyrics, hymns):
    """Verses of the hymn that are not in the lyrics; None when none of these is the same hymn."""
    mine = _pairs(lyrics)
    best = max(hymns, key=lambda verses: len(mine & _pairs(" ".join(verses))), default=[])
    if len(mine) < 4 or len(mine & _pairs(" ".join(best))) < len(mine) / 2:
        return None
    return [verse for verse in best if len(_words(verse)) >= 10
            and len(mine & _pairs(verse)) < .3 * len(_pairs(verse))]


def check_hymn(title, lines):
    """{"source", "missing"}: source is None when neither hymnal has the hymn, or "unreachable"."""
    titles = dict.fromkeys(re.sub(r"^\W*\d+\W*|\(.*?\)|\[.*?\]", "", text).strip() for text in (title, lines[0]))
    unreachable = False
    for source, find in (("Open Hymnal", _open_hymnal),
                         ("Timeless Truths", lambda: _timeless_truths(filter(None, titles)))):
        try:
            missing = _missing(" ".join(lines), find())
        except (OSError, ValueError):
            unreachable = True
            continue
        if missing is not None:
            return {"source": source, "missing": [" ".join(verse.split()[:7]).rstrip(" ,.;:!") for verse in missing]}
    return {"source": "unreachable" if unreachable else None, "missing": []}


def with_verse_checks(content, one_hymn=False):
    """The content with a check of each hymn added for the report. one_hymn: all slides are one hymn."""
    slides, checks = content["slides"], []
    groups = [range(len(slides))] if one_hymn else [group["indices"] for group in song_groups(slides)]
    for indices in groups:
        first = slides[indices[0]]
        source = first.get("source") or {}
        if one_hymn or is_hymn(source, first.get("section", ""), first["lines"]):
            lines = [line for index in indices for line in slides[index]["lines"]]
            checks.append({"slide_index": indices[0], **check_hymn(source.get("title") or lines[0], lines)})
    return {**content, "evaluation": {**content.get("evaluation", {}), "verse_checks": checks}}
