"""Lay out hymns by the written rules in config/hymn_rules.toml.

Finds each hymn's verses and chorus, whichever way the library file marks them, and
returns slides. Only headings, repeated choruses and the closing line are added, and
each slide says which lines those are, so the lyric checks can look past them.
"""

import re
import tomllib
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "hymn_rules.toml"
_RULE_TYPES = {"verse_label": str, "chorus_label": str, "max_lines_together": int, "closing_line": str}
_HYMN_NAME = re.compile(r"^\s*(?:#\s*\d{1,3}(?!\d)|\d{3}\s+[A-Za-z]|hymn\b(?!\s+medley))", re.IGNORECASE)
_POSTED_HYMN = re.compile(r"^[\W_]*hymns?(?![a-z])(?!\s+medley)", re.IGNORECASE)
_LABEL = re.compile(r"^[\W_]*(chorus|refrain|verse)[\W_]*\d*[\W_]*$", re.IGNORECASE)
_INLINE_CHORUS = re.compile(r"^\W*(?:chorus|refrain)\s*[:\-–—]\s*(?=\w)", re.IGNORECASE)
_SAME_CHORUS = 0.8  # Copies of a chorus often differ by a word or two between slides.


def load_rules(path=RULES_PATH):
    """Read and check the rules; a mistake in the file names the rule at fault."""
    try:
        rules = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"Cannot read the hymn rules in {Path(path).name}: {error}") from None
    if set(rules) != set(_RULE_TYPES):
        wrong = sorted(set(rules) ^ set(_RULE_TYPES))
        raise ValueError(f"{Path(path).name}: missing or unknown rule(s): {', '.join(wrong)}")
    for name, kind in _RULE_TYPES.items():
        if type(rules[name]) is not kind:
            raise ValueError(f"{Path(path).name}: {name} must be {'text' if kind is str else 'a whole number'}")
    if rules["max_lines_together"] < 1:
        raise ValueError(f"{Path(path).name}: max_lines_together must be at least 1")
    return rules


@lru_cache(maxsize=1)
def hymn_rules():
    return load_rules()


def is_hymn(record, section="", lines=()):
    """A numbered/named hymn file, or a song the message itself calls a hymn."""
    return bool(_HYMN_NAME.match(record.get("name", "")) or _POSTED_HYMN.match(section)
                or (lines and _POSTED_HYMN.match(lines[0])))


def _words(lines):
    return re.findall(r"[^\W_]+", " ".join(lines).casefold().replace("’", "").replace("'", ""))


def _is_amen(line):
    return bool(_words([line])) and set(_words([line])) == {"amen"}


def stands_alone(line):
    """An Amen or a typed label: always its own line, never part of the line above."""
    return _is_amen(line) or bool(_LABEL.match(line))


def without_labels(lines):
    """The lines without typed Chorus/Refrain/Verse labels."""
    return [_INLINE_CHORUS.sub("", line) for line in lines if not _LABEL.match(line)]


def _labelled_parts(stanza):
    """[(is_chorus or None when unlabelled, lines)] split at typed labels."""
    parts = [(None, [])]
    for line in stanza:
        label = _LABEL.match(line)
        if label:
            parts.append((label.group(1).casefold() != "verse", []))
        elif _INLINE_CHORUS.match(line):
            parts.append((True, [_INLINE_CHORUS.sub("", line)]))
        else:
            parts[-1][1].append(line)
    return [part for part in parts if part[1] or part[0]]


def _alike(first, second):
    return SequenceMatcher(None, _words(first), _words(second), autojunk=False).ratio() >= _SAME_CHORUS


def _tail_start(lines, chorus):
    """Where a copy of the chorus starts at the end of lines; None if it does not."""
    size = len(_words(chorus))
    best = None
    for start in range(len(lines)):
        words = len(_words(lines[start:]))
        if abs(words - size) <= max(2, size * 0.2) and _alike(lines[start:], chorus):
            score = SequenceMatcher(None, _words(lines[start:]), _words(chorus), autojunk=False).ratio()
            if best is None or score > best[0]:
                best = (score, start)
    return best[1] if best else None


def _shared_ending(stanzas):
    """The longest ending of 2+ lines shared by all of the stanzas, or all but one of
    three or more. Fewer is usually chance, as in Silent Night."""
    needed = max(2, len(stanzas) - 1)
    best = []
    for stanza in stanzas:
        for start in range(1, len(stanza) - 1):
            ending = _words(stanza[start:])
            if len(ending) <= len(_words(best)):
                break
            if sum(_words(other)[-len(ending):] == ending and len(_words(other)) > len(ending)
                   for other in stanzas) >= needed:
                best = stanza[start:]
                break
    # An answering line sung within the verse too ("Nothing but the blood of Jesus")
    # closes the verse; the chorus starts after it.
    while best and all(_words([best[0]]) in [_words([line]) for line in stanza[:-len(best)]]
                       for stanza in stanzas if _words(stanza)[-len(_words(best)):] == _words(best)):
        best = best[1:]
    return best if len(best) > 1 else []


def _find_chorus(parts, plain, marked):
    """(chorus lines, certain). An ending the verses merely share is not certain."""
    if marked:
        return marked, True
    labelled = next((lines for chorus, lines in parts if chorus and lines), None)
    if labelled:
        return labelled, True
    for index, lines in enumerate(plain):
        if len(lines) > 1 and any(_words(lines) == _words(other) or (
                len(other) > len(lines) and _words(other)[-len(_words(lines)):] == _words(lines))
                for position, other in enumerate(plain) if position != index):
            return lines, True
    return _shared_ending(plain), False


def _verses(stanzas, marked):
    """[(verse lines, chorus lines, chorus was added)] in singing order."""
    chorus_stanza = stanzas[marked] if marked is not None else None
    parts = [(True if index == marked else kind, lines)
             for index, stanza in enumerate(stanzas) for kind, lines in _labelled_parts(stanza)]
    plain = [lines for kind, lines in parts if kind is None]
    chorus, certain = _find_chorus(parts, plain, without_labels(chorus_stanza) if chorus_stanza else None)
    verses = []

    def add_chorus(lines):
        if verses and verses[-1][0] and not verses[-1][1]:
            verses[-1][1] = lines
        else:
            verses.append([[], lines, False])

    for index, (kind, lines) in enumerate(parts):
        chorus_follows = index + 1 < len(parts) and parts[index + 1][0]
        if kind:
            if lines:
                add_chorus(lines)
            continue  # "(REFRAIN)" alone means "sing it here": filled in below.
        start = _tail_start(lines, chorus) if chorus and kind is None and not chorus_follows else None
        if start == 0:
            add_chorus(lines)
        elif start:
            verses.append([lines[:start], lines[start:], False])
        else:
            verses.append([lines, [], False])
    if chorus and certain:
        for verse in verses:
            if verse[0] and not verse[1]:
                verse[1], verse[2] = list(chorus), True
    return verses


def hymn_slides(stanzas, marked=None, rules=None):
    """Slides for a hymn as dicts with:

    lines         everything shown, headings included
    format_lines  positions of headings and an added closing line
    repeat_lines  positions of a chorus copied from elsewhere in the hymn
    continues     True when the slide holds the chorus of the verse before it
    """
    rules = rules or hymn_rules()
    stanzas = [list(stanza) for stanza in stanzas]
    closing = []
    while stanzas and (not stanzas[-1] or _is_amen(stanzas[-1][-1])):
        if stanzas[-1]:
            closing.insert(0, stanzas[-1].pop())
        else:
            stanzas.pop()
            if marked is not None and marked >= len(stanzas):
                marked = None
    slides = []

    def slide(continues=False):
        slides.append({"lines": [], "format_lines": [], "repeat_lines": [], "continues": continues})

    def put(lines, kind=None):
        for line in lines:
            if kind:
                slides[-1][kind].append(len(slides[-1]["lines"]))
            slides[-1]["lines"].append(line)

    number = 0
    for verse, chorus, added in _verses(stanzas, marked):
        slide()
        if verse:
            number += 1
            put([rules["verse_label"].replace("{number}", str(number))] if rules["verse_label"] else [],
                "format_lines")
            put(verse)
        if chorus:
            if verse and len(verse) + len(chorus) > rules["max_lines_together"]:
                slide(continues=True)
            put([rules["chorus_label"]] if rules["chorus_label"] else [], "format_lines")
            put(chorus, "repeat_lines" if added else None)
    if not slides:
        slide()
    if closing:
        put(closing)
    elif rules["closing_line"] and _words(slides[-1]["lines"])[-1:] != ["amen"]:
        put([rules["closing_line"]], "format_lines")
    return slides


def without_format_lines(edited, slide):
    """An edited slide's lines minus the headings and closing line the rules added."""
    kept = list(edited)
    for position in slide.get("format_lines", []):
        text = _words([slide["lines"][position]])
        order = range(len(kept)) if position < len(slide["lines"]) - 1 else range(len(kept) - 1, -1, -1)
        found = next((index for index in order if _words([kept[index]]) == text), None)
        if found is not None:
            kept.pop(found)
    return kept


def lyric_slides(slides):
    """The slides with only their lyrics, for an update to build on: no headings,
    added closing line or copied choruses."""
    keys = ("format_lines", "repeat_lines", "continues")
    kept = [{**{key: value for key, value in slide.items() if key not in keys},
             "lines": [line for position, line in enumerate(slide["lines"])
                       if position not in slide.get("format_lines", []) + slide.get("repeat_lines", [])]}
            for slide in slides]
    return [slide for slide in kept if slide["lines"]]
