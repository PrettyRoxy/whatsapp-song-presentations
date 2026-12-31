"""Conservative, source-only song expansion; no model or network calls.

A title must name a distinguishable stored title, or an excerpt must contain at
least five contiguous source words (three distinct non-generic words). Failing that, a
short or misspelled title, or slightly different wording, is used when one stored song
fits, and flagged. Punctuation, case,
and canonical Unicode differences are ignored for matching, not for display.
Ambiguous versions and conflicts remain verbatim excerpts with warnings. This
is evidence of fidelity to the imported files, not universal lyric accuracy.
Source stanza boundaries inspire layout; this module never changes theme/font.
"""

import re
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from math import ceil
from statistics import median_low

from app.rules import slide_rules
from app.song_processing.hymn_format import hymn_slides, is_hymn, stands_alone, without_labels

_WORD = re.compile(r"(?:[^\W_]|[\u0300-\u036f])+(?:['’ʼ](?:[^\W_]|[\u0300-\u036f])+)*", re.UNICODE)
_SUFFIX = re.compile(
    r"\s*(\((?:(?:\d+\s*x|x\s*\d+)|repeat\b[^()]*)\)"
    r"|\[(?:(?:\d+\s*x|x\s*\d+)|repeat\b[^\[\]]*)\]"
    r"|(?<!\w)(?:\d+\s*x|x\s*\d+))\s*$", re.IGNORECASE,
)
_INSTRUCTION = re.compile(
    r"^(?:[\[(]?\s*(?:repeat(?:\s+(?:chorus|verse|bridge|refrain|all|song|from|the|last|twice|once|\d|x)\b.*)?"
    r"|(?:chorus|verse|bridge|refrain)\s*(?:\(?\d+\s*x\)?|\(?x\s*\d+\)?|twice)"
    r"|\d+\s*x|x\s*\d+)\s*[\])]?)$", re.IGNORECASE,
)
# Each verse (with its chorus) is one slide.
ROW_CHARS = 44  # Roughly one row of comfortably large text.
_CHORUS_LABEL = re.compile(r"^\s*[\[(]?\s*(?:chorus|refrain|ch)\b", re.IGNORECASE)
# A single stored block this long is split into verses when its chorus repeats.
_SPLIT_MIN_LINES = 10
_COMMON = set("a an and are as at be for from good he i in is it lord me my of oh on or our the this to we you "
              "your".split())
_ENTRY_NUMBER = re.compile(r"^\s*\d+\s*[.)]\s*")
_HYMN_LABEL = {"hymn", "hymns", "no", "number", "num"}


def _tokens(text):
    return [unicodedata.normalize("NFKC", match.group()).casefold()
            .replace("’", "").replace("ʼ", "").replace("'", "")
            for match in _WORD.finditer(text)]


def _repeat_parts(line):
    if _INSTRUCTION.fullmatch(line.strip()):
        return "", line.strip()
    notes = []
    while match := _SUFFIX.search(line):
        notes.insert(0, match.group(1).strip())
        line = line[:match.start()].rstrip()
    return line, " ".join(notes)


def _lyric_tokens(lines):
    return [word for line in lines for word in _tokens(_repeat_parts(line)[0])]


def _distinctive(words):
    return len(words) >= 5 and len(set(words) - _COMMON) >= 3


def _title_keys(words):
    """The posted first line, plus the same line without a "Hymn 256 -" style label."""
    keys = [tuple(words)]
    rest = list(words)
    while rest and rest[0] in _HYMN_LABEL:
        rest = rest[1:]
    if rest != list(words):
        keys.append(tuple(rest))
    if rest and rest[0].isdigit():
        keys.append(tuple(rest[1:]))
    return [key for key in keys if key]


def _title_distinctive(words):
    return len(set(words) - _COMMON) >= 2 and len("".join(words)) >= 10


def _positions(haystack, needle):
    if not needle:
        return [0]
    return [index for index in range(len(haystack) - len(needle) + 1)
            if haystack[index:index + len(needle)] == needle]


def _titles(record):
    return {_key(record.get("title", "")), *(_key(title) for title in record.get("aliases", [])),
            _key(re.sub(r"\.(?:pro|pptx|pptm)$", "", record.get("name", ""), flags=re.IGNORECASE))} - {()}


def _key(text):
    return tuple(_tokens(text))


def is_propresenter(record):
    return record.get("name", "").casefold().endswith(".pro")


def same_song(left, right):
    """Two copies of one song: a shared title (list numbers ignored) or nearly the same words."""
    left_titles, right_titles = ({key for title in _titles(record) for key in _title_keys(title)}
                                 for record in (left, right))
    if left_titles & right_titles:
        return True
    matcher = SequenceMatcher(None, *(_lyric_tokens(line for slide in record["slides"] for line in slide)
                                      for record in (left, right)), autojunk=False)
    return matcher.real_quick_ratio() >= .8 and matcher.quick_ratio() >= .8 and matcher.ratio() >= .8


_ENDS_PHRASE = re.compile(r"[.,!?;:)\]]$")


def join_wrapped_lines(stanza):
    """Put back a line's last word or two that the original slide wrapped onto a
    line of their own ("...prove my Savior" / "lives."). Only a short 1-2 word line
    after a long line (7+ words) that does not end a phrase is joined, so short
    lines that belong alone ("Jesus" after "Your name is a strong tower",
    "AMEN!" after "lives!") stay. The words are unchanged."""
    joined = []
    for line in stanza:
        text = line.strip()
        previous = joined[-1] if joined else ""
        if (joined and 1 <= len(text.split()) <= 2 and len(text) <= 16 and len(previous.split()) >= 7
                and not _ENDS_PHRASE.search(previous.rstrip()) and not stands_alone(text)):
            joined[-1] = previous.rstrip() + " " + text
        else:
            joined.append(line)
    return joined


def _prepare(library, warnings):
    groups = {}
    examples = []
    for record in library.get("songs", []):
        slides = record.get("slides")
        if (not record.get("id") or not isinstance(slides, list) or not slides
                or any(not isinstance(slide, list) or not slide
                       or any(not isinstance(line, str) for line in slide) for slide in slides)):
            warnings.append(f"Unsupported library record {record.get('name', '(unnamed)')}; not used for expansion.")
            continue
        slides = [join_wrapped_lines(slide) for slide in slides]
        if record["slides"] != slides:
            record = {**record, "slides": slides}
        flattened = [line for slide in slides for line in slide]
        words = _lyric_tokens(flattened)
        if not words:
            warnings.append(f"No readable lyrics in {record.get('name', '(unnamed)')}; not used for expansion.")
            continue
        # Include stored repeat instructions in version identity, not just lyrics.
        identity = tuple(_tokens("\n".join(flattened)))
        group = groups.setdefault(identity, {"identity": identity, "words": words, "records": []})
        group["records"].append(record)
        examples.extend(len(slide) for slide in slides if 1 <= len(slide) <= 6)
    # Use the library's ordinary stanza density. No layout changes if no usable examples.
    line_limit = median_low(examples) if examples else None
    return list(groups.values()), line_limit


def _entry_parts(lines, record):
    parts = []
    title = False
    for index, line in enumerate(lines):
        if index == 0:
            line = _ENTRY_NUMBER.sub("", line)
        body, note = _repeat_parts(line)
        words = _tokens(body)
        matched = next((key for key in _title_keys(words) if key in _titles(record)
                        and (record.get("title_verified") or _title_distinctive(list(key)))),
                       None) if index == 0 else None
        if matched:
            title = True
            # A title can itself be the actual first lyric; keep that lyric.
            opening = _lyric_tokens(record["slides"][0])
            if opening[:len(matched)] != list(matched):
                parts.append({"body": "", "words": [], "note": note})
                continue
        parts.append({"body": body, "words": words, "note": note})
    return parts, title


def _fuller_propresenter_copy(group, other):
    return (not any(map(is_propresenter, other["records"]))
            and any(is_propresenter(record) and same_song(record, copy)
                    for record in group["records"] for copy in other["records"]))


def _narrow(candidates):
    # A deck containing another candidate's entire stored song is a medley or
    # service collection, not a separate version: prefer the standalone song.
    # A ProPresenter song that contains a shorter copy of itself is not a medley.
    found = {id(c["group"]): c["group"] for c in candidates if not c.get("conflict")}
    collections = {key for key, group in found.items() if any(
        other is not group and len(group["words"]) > len(other["words"])
        and _positions(group["words"], other["words"]) and not _fuller_propresenter_copy(group, other)
        for other in found.values())}
    candidates = [c for c in candidates if c.get("conflict") or id(c["group"]) not in collections]
    # ProPresenter is the choir's main library: its copy of a song beats any other copy.
    preferred = [c["record"] for c in candidates if not c.get("conflict") and is_propresenter(c["record"])]
    return [c for c in candidates if c.get("conflict") or is_propresenter(c["record"])
                  or not any(same_song(c["record"], record) for record in preferred)]


SHORT_TITLE = "short title"
SIMILAR_TITLE = "similar title"
TITLE_GUESSES = (SHORT_TITLE, SIMILAR_TITLE)
SIMILAR_LYRICS = "similar lyrics"
SLIDE_LYRICS = "one slide of a longer file"
LYRIC_GUESSES = (SIMILAR_LYRICS, SLIDE_LYRICS)
GUESSES = (*TITLE_GUESSES, *LYRIC_GUESSES)
_OH = {"o", "oo", "ooh", "ohh"}
_TIMES = re.compile(r"\d+x|x\d+")
# A file named after a service holds many songs, so it must never be shown for one of them.
_SERVICE_DECK = re.compile(r"\d[\d ./-]*\d|\b(?:praise (?:and |& )?worship|praise and praise|today|list|service|"
                           r"programme?|presentation|sunday|january|february|march|april|june|july|august|"
                           r"september|october|november|december)\d*\b", re.IGNORECASE)


def _misspelled(posted, title):
    """The same words in the same order, with a few spelled differently. An added or
    missing word is a different title ("Lord you are good" / "Lord you are so good")."""
    if len(posted) != len(title) or len("".join(title)) < 8:
        return False
    changed = [pair for pair in zip(posted, title, strict=True) if pair[0] != pair[1] and set(pair) != {"o", "oh"}]
    return len(changed) <= max(1, len(title) // 3) and all(
        min(map(len, pair)) >= 4 and pair[0][0] == pair[1][0]
        and SequenceMatcher(None, *pair, autojunk=False).ratio() >= .75 for pair in changed)


def _match_title(lines, groups):
    """Last resort for a posted title that is too short or misspelled to be sure of:
    accept it only when one stored song fits and holds any other posted lines."""
    body, note = _repeat_parts(_ENTRY_NUMBER.sub("", lines[0])) if lines else ("", "")
    keys = [key for key in _title_keys(_tokens(body)) if sum(map(str.isalpha, "".join(key))) >= 4]
    parts = [{"body": "", "words": [], "note": note}]
    for line in lines[1:]:
        text, line_note = _repeat_parts(line)
        parts.append({"body": text, "words": _tokens(text), "note": line_note})
    words = [word for part in parts for word in part["words"]]
    for basis, same in ((SHORT_TITLE, lambda key, title: key == title), (SIMILAR_TITLE, _misspelled)):
        candidates = []
        for group in groups:
            starts = _positions(group["words"], words)
            candidates.extend(
                {"group": group, "record": record, "parts": parts, "start": starts[0], "basis": basis}
                for record in group["records"] if starts
                and any(same(key, title) for key in keys for title in _titles(record)))
        candidates = _narrow(candidates)
        if len({candidate["group"]["identity"] for candidate in candidates}) > 1:
            return None, "ambiguous stored lyric versions"
        if candidates:
            return candidates[0], None
    return None, None


def _sung_once(lines):
    """The words with repeated lines and "3x" marks left out: a post often writes "3x"
    where the stored song writes the line three times."""
    words, seen = [], set()
    for line in lines:
        line_words = tuple("oh" if word in _OH else word for word in _tokens(_repeat_parts(line)[0])
                           if not _TIMES.fullmatch(word))
        if line_words not in seen:
            seen.add(line_words)
            words.extend(line_words)
    return words


def _overlap(words, song_words):
    """(count, start, span): posted words found in the song, in order and close together."""
    blocks = [block for block in SequenceMatcher(None, words, song_words, autojunk=False).get_matching_blocks()
              if block.size >= 2]
    if not blocks or blocks[-1].b + blocks[-1].size - blocks[0].b > 2 * len(words) + 10:
        return 0, 0, 0
    return sum(block.size for block in blocks), blocks[0].b, blocks[-1].b + blocks[-1].size - blocks[0].b


def _match_similar(lines, groups):
    """Posted lyrics that differ a little from the stored wording. One song must hold at
    least 80% of the words, and be named by them or open with them: a passage in the middle
    of a file named after something else is often one song of several (not in ProPresenter)."""
    words = _sung_once([_ENTRY_NUMBER.sub("", lines[0]), *lines[1:]]) if lines else []
    if not _distinctive(words):
        return None, None
    counts = Counter(words)
    needed = .8 * len(words)
    candidates = []
    for group in groups:
        if sum((counts & Counter(group["words"])).values()) < needed:
            continue
        for record in group["records"]:
            shared, start, _ = _overlap(words, _sung_once(line for slide in record["slides"] for line in slide))
            if shared < needed:
                continue
            title = max(_title_keys(_tokens(record.get("title", ""))) or [()], key=len)
            named = len(title) >= 3 and _overlap(list(title), words)[0] >= .75 * len(title)
            opens = shared >= 8 and (start <= 3 or is_propresenter(record))
            if named or opens and not _SERVICE_DECK.search(record.get("title", "")):
                candidates.append({"group": group, "record": record, "start": 0, "basis": SIMILAR_LYRICS,
                                   "parts": [{"body": "", "words": [], "note": ""}],
                                   "rank": (named, shared / len(words))})
    candidates = _narrow(candidates)
    if not candidates:
        return None, None
    best = max(candidates, key=lambda candidate: candidate["rank"])
    if any(candidate["group"] is not best["group"] and candidate["rank"][0] == best["rank"][0]
           and candidate["rank"][1] > best["rank"][1] - .1 for candidate in candidates):
        return None, "ambiguous stored lyric versions"
    return best, None


def _match_slide(lines, groups, later_only=False):
    """A song kept as one slide of a medley or service file: use that slide alone, when it
    opens with the posted lyrics. ``later_only`` ignores files that open with them, which
    are versions of the song itself rather than collections."""
    words = _sung_once([_ENTRY_NUMBER.sub("", lines[0]), *lines[1:]]) if lines else []
    if not _distinctive(words):
        return None, None
    counts = Counter(words)
    needed = max(6, .8 * len(words))
    candidates = []
    for group in groups:
        if sum((counts & Counter("oh" if word in _OH else word for word in group["words"])).values()) < needed:
            continue
        for record in group["records"]:
            for index, slide in enumerate(record["slides"]):
                shared, start, span = _overlap(words, _sung_once(slide))
                if shared < needed or start > 3:
                    continue
                if later_only and index == 0:
                    return None, None
                song = {key: value for key, value in record.items() if key != "chorus"} | {"slides": [slide]}
                candidates.append({"group": {"identity": tuple(_tokens("\n".join(slide))),
                                             "words": _lyric_tokens(slide), "records": [song]},
                                   "record": song, "start": 0, "basis": SLIDE_LYRICS,
                                   "parts": [{"body": "", "words": [], "note": ""}],
                                   "rank": (shared / max(len(words), span), is_propresenter(record),
                                            len(_sung_once(slide)))})
    if not candidates:
        return None, None
    best = max(candidates, key=lambda candidate: candidate["rank"])
    mine = _sung_once(best["record"]["slides"][0])
    for candidate in candidates:
        other = _sung_once(candidate["record"]["slides"][0])
        if (candidate["rank"][0] > best["rank"][0] - .1
                and SequenceMatcher(None, mine, other, autojunk=False).ratio() < .8):
            return None, "ambiguous stored lyric versions"
    return best, None


def _guess(find, lines, groups, memory):
    """(match, reason, origin) from a less certain matcher, library first."""
    match, unclear = find(lines, groups)
    if match:
        # Lyrics a person corrected come before the library file here too.
        corrected, _ = find(lines, [group for group in memory if any(
            song.get("origin") == "learned" and same_song(song, match["record"]) for song in group["records"])])
        return (corrected, None, "memory") if corrected else (match, None, "library")
    if not unclear:
        match, unclear = find(lines, memory)
    return match, unclear, "memory"


def _match(lines, groups, previous):
    title_candidates = []
    opening_candidates = []
    conflict = False
    for group in groups:
        for record in group["records"]:
            parts, title = _entry_parts(lines, record)
            # PowerPoint titles come from filenames, which often name a medley after
            # its first song: they corroborate a match but never override others.
            weak_title = (not record.get("title_verified") and
                          record.get("name", "").casefold().endswith((".pptx", ".pptm")))
            words = [word for part in parts for word in part["words"]]
            starts = _positions(group["words"], words)
            evidence = title or _distinctive(words)
            allowed = starts
            if evidence and allowed:
                item = {"group": group, "record": record, "parts": parts,
                        "start": allowed[0], "basis": "exact title and supplied lyrics" if title and words
                        else "exact distinctive title" if title else "distinctive contiguous source phrase"}
                (title_candidates if title and not weak_title else opening_candidates).append(item)
            if title and not allowed and not weak_title:
                # An explicit recognized title must not be overridden by another song.
                conflict = True
                title_candidates.append({"group": group, "conflict": True})
            if parts and any(_distinctive(part["words"])
                             and group["words"][:len(part["words"])] == part["words"]
                             for part in parts) and not starts:
                conflict = True
    candidates = title_candidates or opening_candidates
    candidates = _narrow(candidates)
    valid = [candidate for candidate in candidates if not candidate.get("conflict")]
    identities = {candidate["group"]["identity"] for candidate in valid}
    # Title conflict markers count as versions too: never silently disregard them.
    all_identities = {candidate["group"]["identity"] for candidate in candidates}
    if len(identities) == 1 and len(all_identities) == 1:
        return valid[0], None
    if len(all_identities) > 1:
        return None, "ambiguous stored lyric versions"
    if title_candidates or conflict:
        return None, "supplied lyrics conflict with the stored song"
    # A contiguous continuation is evidence only for the immediately previous song.
    if previous is not None:
        record = previous["record"]
        parts, _ = _entry_parts(lines, record)
        words = [word for part in parts for word in part["words"]]
        starts = _positions(previous["group"]["words"], words)
        if starts and words and _distinctive(words):
            return {"group": previous["group"], "record": record, "parts": parts,
                    "start": starts[0], "basis": "adjacent contiguous continuation"}, None
    words = [word for line in lines for word in _tokens(_repeat_parts(line)[0])]
    return None, ("short or generic excerpt needs review" if not _distinctive(words)
                  else "no reliable stored opening or title match")


def _source(record, basis):
    source = {"id": record["id"], "name": record.get("name", ""),
              "title": record.get("title", ""),
              "modified_time": record.get("modified_time", ""), "match_basis": basis}
    for key in ("origin", "url"):
        if record.get(key):
            source[key] = record[key]
    return source


def _online_match(lines, candidates):
    """First online candidate the posted lines verify; same rules as the library."""
    for record in candidates:
        groups, _ = _prepare({"songs": [record]}, [])
        match, _ = _match(lines, groups, None)
        if match is not None:
            return match
    # The site's wording can differ a little ("set me free" / "sets me free"). Each record is
    # one song found by name, so the words may be anywhere in it.
    words = _sung_once([_ENTRY_NUMBER.sub("", lines[0]), *lines[1:]]) if lines else []
    if not _distinctive(words):
        return None
    for record in candidates:
        groups, _ = _prepare({"songs": [record]}, [])
        shared = _overlap(words, _sung_once(line for slide in record["slides"] for line in slide))[0]
        if groups and shared >= max(7, .8 * len(words)):
            return {"group": groups[0], "record": groups[0]["records"][0], "start": 0, "basis": SIMILAR_LYRICS,
                    "parts": [{"body": "", "words": [], "note": ""}]}
    return None


def _new_expansion(match, section):
    record = match["record"]
    rows = []
    token_map = []
    for slide_index, lines in enumerate(record["slides"]):
        for line_index, line in enumerate(lines):
            body, note = _repeat_parts(line)
            row_index = len(rows)
            rows.append({"body": body, "note": note, "insertions": [], "edits": [],
                         "slide_index": slide_index, "line_index": line_index})
            spans = list(_WORD.finditer(body))
            token_map.extend((row_index, span.start(), span.end()) for span in spans)
    return {"record": record, "group": match["group"], "section": section,
            "basis": match["basis"], "rows": rows, "token_map": token_map,
            "entries": [], "repeat_notes": []}


def _apply_excerpt(expansion, match, entry_index):
    cursor = match["start"]
    last_row = 0
    for part in match["parts"]:
        words = part["words"]
        if words:
            spans = list(_WORD.finditer(part["body"]))
            mapped = expansion["token_map"][cursor:cursor + len(words)]
            offset = 0
            while offset < len(mapped):
                row_index = mapped[offset][0]
                end = offset + 1
                while end < len(mapped) and mapped[end][0] == row_index:
                    end += 1
                row = expansion["rows"][row_index]
                first = mapped[offset][1]
                last = mapped[end - 1][2]
                # Include punctuation at a full line boundary, but preserve source suffixes.
                source_spans = list(_WORD.finditer(row["body"]))
                if first == source_spans[0].start():
                    first = 0
                if last == source_spans[-1].end():
                    last = len(row["body"])
                user_first = 0 if offset == 0 else spans[offset].start()
                user_last = len(part["body"]) if end == len(words) else spans[end].start()
                replacement = part["body"][user_first:user_last].strip()
                # Later adjacent excerpts may restate this phrase: keep one rendering.
                row["edits"] = [edit for edit in row["edits"]
                                if edit[1] <= first or edit[0] >= last]
                row["edits"].append((first, last, replacement))
                last_row = row_index
                offset = end
            cursor += len(words)
        if part["note"]:
            row = expansion["rows"][last_row]
            note = part["note"]
            if words:
                if note != row["note"] and ("suffix", note) not in row["insertions"]:
                    row["insertions"].append(("suffix", note))
            elif note != row["note"] and ("line", note) not in row["insertions"]:
                row["insertions"].append(("line", note))
            expansion["repeat_notes"].append(note)
    expansion["entries"].append(entry_index)


def chorus_index(stanzas, marked=None):
    """The stanza to repeat after every verse: a stored marker, else a single
    stanza labelled Chorus/Refrain. None when the song has no separate chorus."""
    if isinstance(marked, int) and 0 <= marked < len(stanzas) and len(stanzas) > 1:
        return marked
    labelled = [i for i, stanza in enumerate(stanzas) if stanza and _CHORUS_LABEL.match(stanza[0])]
    return labelled[0] if len(labelled) == 1 and len(stanzas) > 1 else None


def split_repeated_chorus(lines):
    """Split one long block into verse+chorus parts after each repeat of its chorus.

    The chorus is the longest run of 2+ lines that occurs at least twice without
    overlapping. Returns [lines] unchanged when no such repeat is found.
    """
    keys = [tuple(_tokens(line)) for line in lines]
    if len(lines) < _SPLIT_MIN_LINES:
        return [list(lines)]
    for size in range(len(lines) // 2, 1, -1):
        for start in range(len(lines) - size + 1):
            block = keys[start:start + size]
            if not all(block):
                continue
            ends, index = [], 0
            while index <= len(keys) - size:
                if keys[index:index + size] == block:
                    ends.append(index + size)
                    index += size
                else:
                    index += 1
            if len(ends) >= 2:
                parts, begin = [], 0
                for end in ends:
                    parts.append(list(lines[begin:end]))
                    begin = end
                if begin < len(lines):
                    parts[-1].extend(lines[begin:])
                return [part for part in parts if part]
    return [list(lines)]


def verse_slides(stanzas, marked=None):
    """Slides as (lines, repeated_line_count): each verse followed by the chorus."""
    if len(stanzas) == 1:
        return [(part, 0) for part in split_repeated_chorus(stanzas[0])]
    chorus = chorus_index(stanzas, marked)
    if chorus is None:
        return [(list(stanza), 0) for stanza in stanzas]
    refrain = list(stanzas[chorus])
    verses = [stanza for i, stanza in enumerate(stanzas) if i != chorus]
    slides = []
    for position, stanza in enumerate(verses):
        # The chorus's own words count once (with the first verse); later copies are repeats.
        slides.append((list(stanza) + refrain, 0 if position == 0 else len(refrain)))
    return slides


def _render_expansion(expansion, line_limit):
    """One slide per stored verse, each followed by the chorus when it is stored separately."""
    stanzas = {}
    for row in expansion["rows"]:
        body = row["body"]
        for first, last, replacement in sorted(row["edits"], reverse=True):
            body = body[:first] + replacement + body[last:]
        line = body
        if row["note"]:
            line = (line + " " + row["note"]).strip()
        extra_lines = []
        for kind, note in row["insertions"]:
            if kind == "suffix":
                line = (line + " " + note).strip()
            else:
                extra_lines.append(note)
        # Slides wraps long lines itself; the font is sized for the wrapped rows.
        stanzas.setdefault(row["slide_index"], []).extend([line] + extra_lines)
    if not stanzas:
        return []
    source = _source(expansion["record"], expansion["basis"])
    source["slide_indices"] = list(stanzas)
    # Kept on each slide so song memory can store the verses without the chorus copies.
    source["stanzas"] = [list(stanza) for stanza in stanzas.values()]
    marked = expansion["record"].get("chorus")
    if isinstance(marked, int):
        # Re-index the marker onto the stanzas actually rendered.
        order = list(stanzas)
        marked = order.index(marked) if marked in order else None
    if marked is not None or chorus_index(source["stanzas"]) is not None:
        source["chorus"] = chorus_index(source["stanzas"], marked)
    if expansion.get("hymn"):
        stanzas = source["stanzas"]
        if len(stanzas) == 1:
            stanzas = split_repeated_chorus(stanzas[0])
        return [{"section": expansion["section"], "source": source,
                 **{key: value for key, value in slide.items() if value}}
                for slide in hymn_slides(stanzas, source.get("chorus"))]
    return [{"section": expansion["section"], "lines": lines, "source": source,
             **({"repeated_lines": repeated} if repeated else {})}
            for lines, repeated in verse_slides(source["stanzas"], marked)]


def _with_library_verses(library):
    """Memory songs saved as one block take the verse breaks of their library file
    when the words are identical (songs remembered before verses were kept)."""
    by_id = {record.get("id"): record for record in library.get("songs", [])}
    upgraded = []
    for song in library.get("memory", []):
        stanzas = song.get("slides") or []
        if len(stanzas) == 1:
            words = _lyric_tokens(stanzas[0])
            for source_id in song.get("sources", []):
                record = by_id.get(source_id)
                slides = (record or {}).get("slides") or []
                if len(slides) > 1 and _lyric_tokens(line for stanza in slides for line in stanza) == words:
                    song = {**song, "slides": [list(stanza) for stanza in slides]}
                    break
        upgraded.append(song)
    return upgraded


def _numbered_verses(lines):
    """Posted lines split at verse numbers ("2.", "3)"), without the numbers. The first
    line's number is already gone, so a verse 2 must follow; otherwise nothing is split."""
    starts = [position for position, line in enumerate(lines) if position and _ENTRY_NUMBER.match(line)]
    if [int(re.match(r"\d+", lines[position])[0]) for position in starts] != list(range(2, len(starts) + 2)):
        starts = []
    bounds = [0, *starts, len(lines)]
    return [[_ENTRY_NUMBER.sub("", lines[start]) if start else lines[start], *lines[start + 1:end]]
            for start, end in zip(bounds, bounds[1:], strict=False) if start < end]


def enrich_song_entries(plan, library, online=None):
    """Expand reliable matches, otherwise save the exact supplied excerpt and warn.

    ``online`` optionally maps an entry index to online candidate records
    (app.song_processing.online_lyrics). They are tried only for entries with no
    library match, ambiguity or conflict, under the same verification rules.
    Inputs are never mutated. Returned provenance and evaluation contain only
    JSON-compatible deterministic data. Readability is a heuristic review aid;
    no font size, theme, arrangement, or lyrics are invented here.
    """
    online = online or {}
    warnings = list(library.get("warnings", []))
    memory, _ = _prepare({"songs": _with_library_verses(library)}, warnings)
    groups, line_limit = _prepare(library, warnings)
    blocks = []
    unresolved = []
    ambiguous = []
    conflicts = []
    online_entries = []
    title_guesses = []
    similar_entries = []
    entries = []
    previous = None
    for index, entry in enumerate(plan.get("songs", [])):
        lines = list(entry.get("lines", []))
        section = entry.get("section", "")
        adjacent = previous if previous and previous["section"] == section else None
        stored, stored_reason = _match(lines, groups, adjacent)
        usable = memory
        if (stored and is_propresenter(stored["record"])
                and not stored["record"]["id"].startswith("memory:")):
            # The ProPresenter file also beats a remembered copy, unless a person corrected that copy.
            usable = [group for group in memory if not any(
                song.get("origin") != "learned" and same_song(song, stored["record"])
                for song in group["records"])]
        match, reason = _match(lines, usable, None)
        origin = "memory"
        if match is None and "ambiguous" not in reason and "conflict" not in reason:
            match, reason = stored, stored_reason
            origin = "library"
        if match is None and "ambiguous" not in reason and "conflict" not in reason:
            guess, unclear, guess_origin = _guess(_match_title, lines, groups, memory)
            if guess or unclear:
                match, reason, origin = guess, unclear, guess_origin
                title_guesses.append(index)
        if match is None and "ambiguous" not in reason:
            guess, unclear, guess_origin = _guess(_match_similar, lines, groups, memory)
            if guess or unclear:
                match, reason, origin = guess, unclear, guess_origin
        if match is None and "conflict" not in reason:
            guess, _, guess_origin = _guess(
                lambda posted, songs, later="ambiguous" in reason: _match_slide(posted, songs, later),
                lines, groups, memory)
            if guess:
                match, reason, origin = guess, None, guess_origin
        if match and match["basis"] in LYRIC_GUESSES:
            similar_entries.append(index)
        if match and match["record"].get("origin") == "online":
            origin = "online"
        if match is None and "ambiguous" not in reason and "conflict" not in reason and online.get(index):
            match = _online_match(lines, online[index])
            origin = "online"
        if match is None:
            blocks.append({"section": section, "lines": lines, "entry_index": index})
            warnings.append(
                f"Song entry {index + 1} ({section or 'unlabelled'}): {reason}; supplied excerpt saved unchanged.")
            unresolved.append(index)
            if "ambiguous" in reason:
                ambiguous.append(index)
            if "conflict" in reason:
                conflicts.append(index)
            entries.append({"entry_index": index, "status": "unresolved", "reason": reason,
                            "supplied_lines": lines})
            previous = None
            continue
        if origin == "online":
            online_entries.append(index)
            warnings.append(f"Song entry {index + 1} ({section or 'unlabelled'}): full lyrics found online "
                            f"({match['record']['name']}, lrclib.net); check before projecting.")
        elif match["basis"] in TITLE_GUESSES:
            warnings.append(f"Song entry {index + 1} ({section or 'unlabelled'}): matched by {match['basis']} only "
                            f"({match['record'].get('title', '')}); check it is the right song.")
        elif match["basis"] == SLIDE_LYRICS:
            warnings.append(f"Song entry {index + 1} ({section or 'unlabelled'}): only one slide of "
                            f"{match['record'].get('title', '')} was used; check the whole song is there.")
        elif match["basis"] == SIMILAR_LYRICS:
            warnings.append(f"Song entry {index + 1} ({section or 'unlabelled'}): posted wording differs from the "
                            f"library song used ({match['record'].get('title', '')}).")
        if adjacent and adjacent["group"]["identity"] == match["group"]["identity"]:
            expansion = adjacent
        else:
            expansion = _new_expansion(match, section)
            blocks.append(expansion)
        _apply_excerpt(expansion, match, index)
        expansion["hymn"] = expansion.get("hymn") or is_hymn(match["record"], section, lines)
        previous = expansion
        entry = {"entry_index": index, "status": "matched", "source_id": match["record"]["id"],
                 "match_basis": match["basis"], "origin": origin}
        if origin == "online" or match["basis"] in LYRIC_GUESSES:
            entry["supplied_lines"] = lines
        entries.append(entry)

    slides = []
    sources = []
    checks = []
    for block in blocks:
        if "record" not in block:
            # Reflow whitespace only: unknown verses must never be inferred. The
            # message's list number ("1.", "2)") labels the entry; it is not lyric.
            supplied = list(block["lines"])
            if supplied:
                supplied[0] = _ENTRY_NUMBER.sub("", supplied[0])
            lines = [physical.strip() for line in supplied for physical in line.splitlines() if physical.strip()]
            for part in (part for verse in _numbered_verses(lines) for part in split_repeated_chorus(verse)):
                slides.append({
                    "section": block["section"], "lines": part,
                    "entry_index": block["entry_index"],
                })
            continue
        rendered = _render_expansion(block, line_limit)
        slides.extend(rendered)
        source = _source(block["record"], block["basis"])
        source["entry_indices"] = block["entries"]
        sources.append(source)
        actual_lines = [line for slide in rendered
                        for position, line in enumerate(
                            slide["lines"][:len(slide["lines"]) - slide.get("repeated_lines", 0)])
                        if position not in slide.get("format_lines", []) + slide.get("repeat_lines", [])]
        actual = _lyric_tokens(actual_lines)
        expected = block["group"]["words"]
        original_lines = [line for stanza in block["record"]["slides"] for line in stanza]
        if block.get("hymn"):
            expected = _lyric_tokens(without_labels(original_lines))
        stored_notes = [note for line in original_lines if (note := _repeat_parts(line)[1])]
        text = "\n".join(actual_lines)
        checks.append({
            "entry_indices": block["entries"], "source_id": block["record"]["id"],
            "source_fidelity": not (Counter(actual) - Counter(expected)),
            "completeness": not (Counter(expected) - Counter(actual)),
            "order_preserved": actual == expected,
            "repeats_preserved": all(note in text for note in block["repeat_notes"] + stored_notes),
        })

    risks = []
    crowded = slide_rules()["crowded_slide_rows"]
    for index, slide in enumerate(slides):
        # The publisher sizes text to fit and Slides wraps long lines, so a long line
        # alone is fine: flag only slides with so many wrapped rows that the text gets
        # small, or a word too long to wrap.
        rows = sum(max(1, ceil(len(line) / ROW_CHARS)) for line in slide["lines"])
        unbreakable = [word for line in slide["lines"] for word in line.split() if len(word) > ROW_CHARS]
        if rows > crowded or unbreakable:
            risks.append({"slide_index": index, "line_count": len(slide["lines"]), "row_count": rows,
                          "unbreakable_tokens": unbreakable,
                          "max_line_length": max((len(line) for line in slide["lines"]), default=0)})
    evaluation = {
        "scope": "Fidelity to imported library files, not independent lyric accuracy",
        "matched_count": len(entries) - len(unresolved), "unmatched_count": len(unresolved) - len(ambiguous),
        "ambiguous_count": len(ambiguous), "conflict_count": len(conflicts), "online_count": len(online_entries),
        "unresolved_entries": unresolved, "ambiguous_entries": ambiguous, "conflicting_entries": conflicts,
        "online_entries": online_entries, "title_guess_entries": title_guesses,
        "similar_entries": similar_entries,
        "entries": entries, "checks": checks, "readability_risks": risks,
        "source_fidelity": all(check["source_fidelity"] for check in checks),
        "completeness": not unresolved and all(check["completeness"] for check in checks),
        "order_preserved": all(check["order_preserved"] for check in checks),
        "repeats_preserved": all(check["repeats_preserved"] for check in checks),
    }
    evaluation["complete"] = not unresolved and all(
        evaluation[key] for key in ("source_fidelity", "completeness", "order_preserved", "repeats_preserved"))
    evaluation["needs_review"] = (not evaluation["complete"] or bool(risks)
                                  or bool(online_entries or title_guesses or similar_entries))
    if any(not evaluation[key] for key in
           ("source_fidelity", "completeness", "order_preserved", "repeats_preserved")):
        warnings.append("Deterministic source/repetition checks need review; consult the per-entry evaluation.")
    if risks:
        warnings.append(f"Readability review: {len(risks)} slide(s) exceed {crowded} wrapped rows or "
                        "contain a word too long to wrap; "
                        "this heuristic is not render/OCR proof and the template theme is unchanged.")
    return {"title": plan.get("title", "Song List"), "slides": slides, "warnings": warnings,
            "evaluation": evaluation, "sources": sources}
