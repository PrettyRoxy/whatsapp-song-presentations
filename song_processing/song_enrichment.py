"""Conservative, source-only song expansion; no model or network calls.

A title must name a distinguishable stored title, or an excerpt must contain at
least five contiguous source words (three distinct non-generic words). Punctuation, case,
and canonical Unicode differences are ignored for matching, not for display.
Ambiguous versions and conflicts remain verbatim excerpts with warnings. This
is evidence of fidelity to the imported files, not universal lyric accuracy.
Source stanza boundaries inspire layout; this module never changes theme/font.
"""

from collections import Counter
from statistics import median_low
import re
import unicodedata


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
_COMMON = set("a an and are as at be for from good he i in is it lord me my of oh on or our the this to we you your".split())
_ENTRY_NUMBER = re.compile(r"^\s*\d+\s*[.)]\s*")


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


def _title_distinctive(words):
    return len(set(words) - _COMMON) >= 2 and len("".join(words)) >= 10


def _positions(haystack, needle):
    if not needle:
        return [0]
    return [index for index in range(len(haystack) - len(needle) + 1)
            if haystack[index:index + len(needle)] == needle]


def _titles(record):
    return {_key(record.get("title", "")),
            _key(re.sub(r"\.(?:pro|pptx|pptm)$", "", record.get("name", ""), flags=re.IGNORECASE))} - {()}


def _key(text):
    return tuple(_tokens(text))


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
        if (index == 0 and tuple(words) in _titles(record)
                and _title_distinctive(words)):
            title = True
            # A title can itself be the actual first lyric; keep that lyric.
            opening = _lyric_tokens(record["slides"][0])
            if opening[:len(words)] != words:
                parts.append({"body": "", "words": [], "note": note})
                continue
        parts.append({"body": body, "words": words, "note": note})
    return parts, title


def _match(lines, groups, previous):
    title_candidates = []
    opening_candidates = []
    conflict = False
    for group in groups:
        for record in group["records"]:
            parts, title = _entry_parts(lines, record)
            # PowerPoint titles come from filenames, which often name a medley after
            # its first song: they corroborate a match but never override others.
            weak_title = record.get("name", "").casefold().endswith((".pptx", ".pptm"))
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
    # A deck containing another candidate's entire stored song is a medley or
    # service collection, not a separate version: prefer the standalone song.
    found = {id(c["group"]): c["group"] for c in candidates if not c.get("conflict")}
    collections = {key for key, group in found.items() if any(
        other is not group and len(group["words"]) > len(other["words"])
        and _positions(group["words"], other["words"]) for other in found.values())}
    candidates = [c for c in candidates if c.get("conflict") or id(c["group"]) not in collections]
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
    return {"id": record["id"], "name": record.get("name", ""),
            "title": record.get("title", ""),
            "modified_time": record.get("modified_time", ""), "match_basis": basis}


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


def _wrap_line(line, width=44):
    """Wrap only at whitespace; never split a word or strip repeat annotations."""
    if len(line) <= width:
        return [line]
    body, note = _repeat_parts(line)
    # Keep a standalone instruction intact so it remains identifiable in evaluation.
    if not body:
        return [line]
    words = body.split()
    result = []
    current = ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            result.append(current)
            current = word
        else:
            current = (current + " " + word).lstrip()
    if current:
        result.append(current)
    if note:
        if result and len(result[-1]) + 1 + len(note) <= width:
            result[-1] += " " + note
        else:
            result.append(note)
    return result or [line]


def _balanced_chunks(lines, size):
    """Split into the fewest slides of at most `size` lines, as evenly as possible
    (7 lines at 6 per slide become 4 + 3, never 6 + 1)."""
    if not lines:
        return []
    count = -(-len(lines) // size)
    base, extra = divmod(len(lines), count)
    chunks, start = [], 0
    for index in range(count):
        end = start + base + (index < extra)
        chunks.append(lines[start:end])
        start = end
    return chunks


def _render_expansion(expansion, line_limit):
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
        wrapped = []
        for value in [line] + extra_lines:
            wrapped.extend(_wrap_line(value))
        stanzas.setdefault(row["slide_index"], []).extend(wrapped)
    rendered = []
    for source_index, lines in stanzas.items():
        # Source examples set ordinary stanza density; the existing template caps it.
        size = min(6, line_limit or 6) if len(lines) > max(4, (line_limit or 3) * 2) else min(6, len(lines))
        for chunk in _balanced_chunks(lines, size):
            source = _source(expansion["record"], expansion["basis"])
            source["slide_indices"] = [source_index]
            rendered.append({"section": expansion["section"], "lines": chunk,
                             "source": source})
    return rendered


def enrich_song_entries(plan, library):
    """Expand reliable matches, otherwise save the exact supplied excerpt and warn.

    Inputs are never mutated. Returned provenance and evaluation contain only
    JSON-compatible deterministic data. Readability is a heuristic review aid;
    no font size, theme, arrangement, or lyrics are invented here.
    """
    warnings = list(library.get("warnings", []))
    groups, line_limit = _prepare(library, warnings)
    blocks = []
    unresolved = []
    ambiguous = []
    conflicts = []
    entries = []
    previous = None
    for index, entry in enumerate(plan.get("songs", [])):
        lines = list(entry.get("lines", []))
        section = entry.get("section", "")
        adjacent = previous if previous and previous["section"] == section else None
        match, reason = _match(lines, groups, adjacent)
        if match is None:
            blocks.append({"section": section, "lines": lines, "entry_index": index})
            warnings.append(f"Song entry {index + 1} ({section or 'unlabelled'}): {reason}; supplied excerpt saved unchanged.")
            unresolved.append(index)
            if "ambiguous" in reason:
                ambiguous.append(index)
            if "conflict" in reason:
                conflicts.append(index)
            entries.append({"entry_index": index, "status": "unresolved", "reason": reason})
            previous = None
            continue
        if adjacent and adjacent["group"]["identity"] == match["group"]["identity"]:
            expansion = adjacent
        else:
            expansion = _new_expansion(match, section)
            blocks.append(expansion)
        _apply_excerpt(expansion, match, index)
        previous = expansion
        entries.append({"entry_index": index, "status": "matched", "source_id": match["record"]["id"],
                        "match_basis": match["basis"]})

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
            lines = [
                wrapped for line in supplied for physical in line.splitlines()
                if physical.strip() for wrapped in _wrap_line(physical)
            ]
            for chunk in _balanced_chunks(lines, 6):
                slides.append({
                    "section": block["section"], "lines": chunk,
                    "entry_index": block["entry_index"],
                })
            continue
        rendered = _render_expansion(block, line_limit)
        slides.extend(rendered)
        source = _source(block["record"], block["basis"])
        source["entry_indices"] = block["entries"]
        sources.append(source)
        actual_lines = [line for slide in rendered for line in slide["lines"]]
        actual = _lyric_tokens(actual_lines)
        expected = block["group"]["words"]
        original_lines = [line for stanza in block["record"]["slides"] for line in stanza]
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
    for index, slide in enumerate(slides):
        long_lines = [i for i, line in enumerate(slide["lines"]) if len(line) > 44]
        if len(slide["lines"]) > 6 or long_lines:
            risks.append({"slide_index": index, "line_count": len(slide["lines"]),
                          "long_line_indices": long_lines,
                          "unbreakable_tokens": [word for line in slide["lines"] for word in line.split() if len(word) > 44],
                          "max_line_length": max((len(line) for line in slide["lines"]), default=0)})
    evaluation = {
        "scope": "Fidelity to imported library files, not independent lyric accuracy",
        "matched_count": len(entries) - len(unresolved), "unmatched_count": len(unresolved) - len(ambiguous),
        "ambiguous_count": len(ambiguous), "conflict_count": len(conflicts),
        "unresolved_entries": unresolved, "ambiguous_entries": ambiguous, "conflicting_entries": conflicts,
        "entries": entries, "checks": checks, "readability_risks": risks,
        "source_fidelity": all(check["source_fidelity"] for check in checks),
        "completeness": not unresolved and all(check["completeness"] for check in checks),
        "order_preserved": all(check["order_preserved"] for check in checks),
        "repeats_preserved": all(check["repeats_preserved"] for check in checks),
    }
    evaluation["complete"] = not unresolved and all(
        evaluation[key] for key in ("source_fidelity", "completeness", "order_preserved", "repeats_preserved"))
    evaluation["needs_review"] = not evaluation["complete"] or bool(risks)
    if any(not evaluation[key] for key in
           ("source_fidelity", "completeness", "order_preserved", "repeats_preserved")):
        warnings.append("Deterministic source/repetition checks need review; consult the per-entry evaluation.")
    if risks:
        warnings.append(f"Readability review: {len(risks)} slide(s) exceed six lines or approximately 44 characters per line; this heuristic is not render/OCR proof and the template theme is unchanged.")
    return {"title": plan.get("title", "Song List"), "slides": slides, "warnings": warnings,
            "evaluation": evaluation, "sources": sources}
