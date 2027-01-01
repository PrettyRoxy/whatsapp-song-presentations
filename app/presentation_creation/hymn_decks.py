"""Split a hymn list into one presentation per hymn, named by hymn number."""

import re

from app.song_processing.learned_songs import song_groups

_FILE_NUMBER = re.compile(r"^\W*(?:hymn\W*)?(\d{1,3})(?![\d,])", re.IGNORECASE)
_POSTED_NUMBER = re.compile(r"\bhymn\W*(?:(?:no|num|number)\b\W*)?(\d{1,3})(?!\d)", re.IGNORECASE)
_ONE_HYMN = re.compile(r"\bhymn\b", re.IGNORECASE)
_ENTRY_WARNING = re.compile(r"Song entry (\d+)\b")


def _words(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _deck_name(slide, message):
    """ "Hymn 95", or "Hymn - <title>" when neither the library nor the message gives a number."""
    source = slide.get("source") or {}
    title = source.get("title") or slide["lines"][0]
    title = re.sub(r"^\s*\d+\s*[.)]\s*", "", title).strip(" ,.;:!*_-–—")
    number = _FILE_NUMBER.match(source.get("name", "")) or _POSTED_NUMBER.search(
        " ".join([slide.get("section", ""), slide["lines"][0]]))
    if not number:
        named = (line for line in message.splitlines() if _words(title) and _words(title) in _words(line))
        number = next((found for line in named if (found := _POSTED_NUMBER.search(line))), None)
    return f"Hymn {int(number[1])}" if number else f"Hymn - {title}"


def _part(content, first, last, entries, name):
    """The content of one hymn, with only its own checks and warnings."""
    evaluation = content["evaluation"]
    part = {key: [index for index in value if index in entries] if key.endswith("_entries") else value
            for key, value in evaluation.items()}
    part["entries"] = [entry for entry in evaluation.get("entries", []) if entry["entry_index"] in entries]
    part["checks"] = [check for check in evaluation.get("checks", []) if entries.intersection(check["entry_indices"])]
    part["readability_risks"] = [{**risk, "slide_index": risk["slide_index"] - first}
                                 for risk in evaluation.get("readability_risks", [])
                                 if first <= risk["slide_index"] < last]
    warnings = [warning for warning in content.get("warnings", [])
                if not (match := _ENTRY_WARNING.match(warning)) or int(match[1]) - 1 in entries]
    sources = [source for source in content.get("sources", []) if entries.intersection(source["entry_indices"])]
    return {**content, "title": name, "slides": content["slides"][first:last], "evaluation": part,
            "sources": sources, "warnings": warnings}


def hymn_parts(content, message):
    """[(deck name, content)] for each hymn in order; [] when the songs cannot be told apart."""
    slides, parts = content["slides"], []
    groups = song_groups(slides)
    if not content.get("evaluation") or sum(len(group["indices"]) for group in groups) != len(slides):
        return []
    heading = message.strip().partition("\n")[0]
    if _ONE_HYMN.search(heading) and not any(slide.get("source") for slide in slides):
        # "Sunday Service Hymn", then "1.", "2.", ...: the verses of one hymn not in the library.
        name = _deck_name(slides[0], message)
        entries = {slide["entry_index"] for slide in slides}
        return [(name, _part(content, 0, len(slides), entries, name))]
    sources = iter(content.get("sources", []))
    for group in groups:
        first, last = group["indices"][0], group["indices"][-1] + 1
        slide = slides[first]
        if slide.get("source"):
            source = next((source for source in sources if source["id"] == slide["source"]["id"]), None)
            entries = set(source["entry_indices"]) if source else set()
        else:
            entries = {slide["entry_index"]}
        name = _deck_name(slide, message)
        parts.append((name, _part(content, first, last, entries, name)))
    return parts
