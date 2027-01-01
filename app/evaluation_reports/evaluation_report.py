"""Turn source-backed song checks into an actionable, nontechnical report."""

import re

_CHECKS = {
    "source_fidelity": ("wording", "Confirm the wording against the chosen source."),
    "completeness": ("full-song completeness", "Compare with the full source and restore any missing lyrics."),
    "order_preserved": ("lyric order", "Confirm the lyric order against the chosen source."),
    "repeats_preserved": ("repeat instructions", "Confirm and restore the intended repeat instructions."),
}


def _text(value, limit=180):
    """Keep labels readable without carrying diagnostic identifiers into the PDF."""
    text = " ".join(str(value or "").split())
    text = re.sub(r"[A-Za-z]:[\\/][^\s]+|(?<!\w)/(?:[^\s/]+/)+[^\s]*", "[location omitted]", text)
    text = re.sub(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b|\b[0-9a-fA-F]{32,}\b",
                  "[identifier omitted]", text)
    if "Traceback (most recent call last)" in text:
        return "Diagnostic details omitted"
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _indices(values):
    return [value for value in values or [] if isinstance(value, int) and not isinstance(value, bool) and value >= 0]


def _slide_list(numbers):
    return ", ".join(str(number) for number in sorted(set(numbers)))


def _where(numbers):
    return "slides " + _slide_list(numbers) if numbers else "slides not identified in the available records"


def _more_verses(check):
    """Name the verses a hymnal has and the slides do not by their first words."""
    missing = check["missing"]
    openings = "; ".join(f"\u201c{opening}\u2026\u201d" for opening in missing[:4])
    extra = f"; and {len(missing) - 4} more" if len(missing) > 4 else ""
    return (f"{check['source']} has {len(missing)} verse{'s' if len(missing) != 1 else ''} "
            f"not on the slides: {openings}{extra}.")


def _entry_map(content):
    """Resolve actual saved slide positions, including merged and repeated songs."""
    slides = content.get("slides", [])
    sources = content.get("sources", [])
    mapped = {}
    source_for = {}
    for source in sources:
        for index in _indices(source.get("entry_indices")):
            source_for[index] = source
    source_cursor = 0
    previous_key = None
    active_entries = []
    for position, slide in enumerate(slides, 1):
        direct = _indices([slide.get("entry_index")])
        provenance = slide.get("source") or {}
        explicit = _indices(provenance.get("entry_indices"))
        if direct or explicit:
            entries = direct or explicit
            if provenance:
                key = (provenance.get("id"), slide.get("section", ""))
                if key != previous_key or entries != active_entries:
                    for offset in range(source_cursor, len(sources)):
                        source_entries = _indices(sources[offset].get("entry_indices"))
                        if (sources[offset].get("id") == provenance.get("id")
                                and set(entries).issubset(source_entries)):
                            source_cursor = offset + 1
                            break
                active_entries = entries
                previous_key = key
            else:
                previous_key = None
        elif provenance:
            key = (provenance.get("id"), slide.get("section", ""))
            if key != previous_key:
                active_entries = []
                for offset in range(source_cursor, len(sources)):
                    if sources[offset].get("id") == provenance.get("id"):
                        active_entries = _indices(sources[offset].get("entry_indices"))
                        source_cursor = offset + 1
                        break
                previous_key = key
            entries = active_entries
        else:
            entries = []
            previous_key = None
        for index in entries:
            mapped.setdefault(index, []).append(position)
            if provenance and index not in source_for:
                source_for[index] = provenance
    return mapped, source_for


def _warning_group(warning):
    text = str(warning).casefold()
    if "image-based audience slide" in text or "image-based" in text and "no editable lyrics" in text:
        return "images"
    if "unsupported song-library format" in text or "unsupported library record" in text:
        return "format"
    if "could not completely list" in text or "incomplete search" in text:
        return "listing"
    if "could not read" in text or "missing drive modifiedtime" in text:
        return "access"
    if "cache" in text and ("unreadable" in text or "cannot atomically save" in text):
        return "cache"
    if "outside the selected arrangement/group order" in text:
        return "arrangement"
    if text.startswith("excluded ") or text.startswith("no readable lyrics in "):
        return "import"
    if "original message structure was retained" in text:
        return "grouping"
    if "supplied excerpt saved unchanged" in text or "supplied excerpt retained" in text:
        return "songs"
    if "full lyrics found online" in text:
        return "online"
    if "posted wording differs from the library song used" in text:
        return "similar"
    if "check it is the right song" in text:
        return "title"
    if "online lyrics lookup failed" in text:
        return "online_failed"
    if "deterministic source/repetition checks" in text:
        return "checks"
    if text.startswith("readability review:"):
        return "readability"
    return "other"


_LIBRARY_PROBLEMS = {
    "images": (
        "Library lyrics are stored as images",
        "These library slides have no editable lyric text.",
        "Provide the linked images for conversion to checked text, or provide editable lyric exports; "
        "then import the text.",
    ),
    "format": (
        "Unsupported library formats",
        "These files could not be used for song matching.",
        "Provide ProPresenter (.pro) or PowerPoint (.pptx) files with typed lyrics.",
    ),
    "listing": (
        "Library search incomplete",
        "Some song folders or files may be missing.",
        "Check folder access, complete the library import, and check songs again.",
    ),
    "access": (
        "Library files could not be read",
        "Read access or required file information was unavailable.",
        "Restore read access and file information, then import again.",
    ),
    "cache": (
        "Local library copy needs attention",
        "The reusable library copy could not be read or saved.",
        "Ask the maintainer to repair local storage access and refresh the library.",
    ),
    "arrangement": (
        "Extra verses included",
        "Stored verses outside the selected arrangement were kept to avoid dropping lyrics.",
        "Confirm which verses belong in the intended arrangement.",
    ),
    "import": (
        "Library song structure could not be read",
        "These files could not supply complete, usable lyrics.",
        "Repair the source files or provide complete editable lyric exports.",
    ),
}


def build_report(content, presentation, published_text_verified=True):
    """Build a JSON-compatible report; verification is scoped to available evidence.

    ``published_text_verified`` means the saved slides match prepared text, not
    that the lyrics are independently correct or that every song is complete.
    """
    evaluation = content.get("evaluation") or {}
    slides = content.get("slides", [])
    mapped, sources = _entry_map(content)
    entries = {entry["entry_index"]: entry for entry in evaluation.get("entries", [])
               if _indices([entry.get("entry_index")])}
    unresolved = set(_indices(evaluation.get("unresolved_entries")))
    ambiguous = set(_indices(evaluation.get("ambiguous_entries")))
    conflicts = set(_indices(evaluation.get("conflicting_entries")))
    indices = set(entries) | set(mapped) | set(sources) | unresolved | ambiguous | conflicts
    checks = {}
    for check in evaluation.get("checks", []):
        for index in _indices(check.get("entry_indices")):
            checks.setdefault(index, []).append(check)
    risks = {index + 1 for risk in evaluation.get("readability_risks", [])
             for index in _indices([risk.get("slide_index")]) if index < len(slides)}
    verse_checks = {check["slide_index"] + 1: check for check in evaluation.get("verse_checks", [])}
    songs = []
    for index in sorted(indices):
        entry = entries.get(index, {})
        reason = str(entry.get("reason", "")).casefold()
        numbers = sorted(set(mapped.get(index, [])))
        source = sources.get(index, {})
        first_slide = slides[numbers[0] - 1] if numbers else {}
        lines = first_slide.get("lines", [])
        supplied_label = re.sub(r"^\s*\d+\s*[.)]\s*", "", str(lines[0])) if lines else "Supplied song excerpt"
        label = _text(source.get("title") or supplied_label)
        section = _text(first_slide.get("section", ""))
        is_ambiguous = index in ambiguous or "ambiguous" in reason
        is_conflict = index in conflicts or "conflict" in reason
        is_matched = (entry.get("status") == "matched" or bool(source)) and not (
            index in unresolved or entry.get("status") == "unresolved" or is_ambiguous or is_conflict)
        if is_ambiguous:
            status = "Version choice needed"
            detail = "Several stored versions fit; supplied words kept."
            action = "Choose the intended version, then check the full song."
        elif is_conflict:
            status = "Wording conflict"
            detail = "Supplied words differ from the stored song; supplied words kept."
            action = "Confirm the wording with the song leader and chosen source."
        elif not is_matched:
            status = "Unmatched excerpt"
            detail = "Supplied words copied; no full-song match in the library or online."
            action = ("Type the full lyrics into this slide; the corrected song is learned and "
                      "filled in automatically next time.")
        elif entry.get("origin") == "online" or source.get("origin") == "online":
            status = "Found online"
            detail = ("Full lyrics taken from the online lyrics database (lrclib.net: "
                      + _text(source.get("name") or label) + "); the posted lines were found in them.")
            action = ("Check every line against how your choir sings it; any corrections you make "
                      "on this slide are learned for next time.")
        else:
            song_checks = checks.get(index, [])
            failed = [key for key in _CHECKS if any(check.get(key) is False for check in song_checks)]
            unavailable = [key for key in _CHECKS
                           if not song_checks
                           or any(check.get(key) is not True and check.get(key) is not False for check in song_checks)]
            if failed:
                status = "Source checks need review"
                detail = "Concerns with " + ", ".join(_CHECKS[key][0] for key in failed) + "."
                action = " ".join(_CHECKS[key][1] for key in failed)
                if unavailable:
                    detail += " Other source checks were unavailable."
            elif unavailable:
                status = "Source checks unavailable"
                detail = "Checks unavailable for " + ", ".join(_CHECKS[key][0] for key in unavailable) + "."
                action = "Compare the full song, order and repeats with the chosen source."
            elif entry.get("match_basis") == "one slide of a longer file":
                status = "Wording differs from post"
                detail = (f"The song was found as one slide inside {_text(source.get('name') or label)}; "
                          "only that slide is shown.")
                action = ("Check that this is the right song and that no verse is missing; any corrections you "
                          "make on these slides are learned for next time.")
            elif entry.get("match_basis") == "similar lyrics":
                status = "Wording differs from post"
                detail = (f"The posted words are close to {_text(source.get('name') or label)}, not identical; "
                          "the slides show the library wording.")
                action = ("Check that this is the right song and that your choir sings the library wording; any "
                          "corrections you make on these slides are learned for next time.")
            elif entry.get("match_basis") in ("short title", "similar title"):
                status = "Matched by title only"
                kind = "short" if entry["match_basis"] == "short title" else "spelled differently"
                detail = (f"The posted title is {kind}; the only library song that fits is "
                          f"{_text(source.get('name') or label)}.")
                action = ("Check that this is the right song. If not, post the title with its first line of lyrics, "
                          "or type the right lyrics into this slide.")
            else:
                status = "Full source checked"
                detail = ("Imported lyrics, completeness, order and repeats passed. "
                          "Case and punctuation differences are ignored.")
                if source.get("origin") == "learned":
                    detail += " Lyrics come from a slide corrected in an earlier presentation."
                action = "Confirm the intended version and arrangement."
        verse_check = next((verse_checks[number] for number in numbers if number in verse_checks), None)
        if verse_check and verse_check["missing"]:
            detail += " " + _more_verses(verse_check)
            action += " Check which version your church sings; the slides were not changed."
        affected_risks = risks.intersection(numbers)
        if affected_risks:
            detail += " Check fit on " + _where(affected_risks) + "."
            action += " Inspect " + _where(affected_risks) + " in the presentation."
        if not numbers:
            detail += " Slide numbers unavailable."
            action += " Locate this excerpt in the saved slides."
        songs.append({"number": index + 1, "label": label, "section": section,
                      "slides": numbers, "status": status, "detail": detail, "action": action})

    matched = sum(song["status"] in {"Full source checked", "Source checks need review", "Source checks unavailable",
                                     "Found online", "Matched by title only",
                                     "Wording differs from post"} for song in songs)
    verified = sum(song["status"] == "Full source checked" for song in songs)
    online = sum(song["status"] == "Found online" for song in songs)
    unresolved_count = len(songs) - matched
    successes = []
    problems = []
    if published_text_verified:
        successes.append(f"Saved successfully: {len(slides)} slides match the prepared text.")
    else:
        problems.append({"heading": "Saved text not verified",
                         "detail": "Saved slides have not been compared with prepared text.",
                         "action": "Compare saved slides with prepared text."})
    if verified:
        successes.append(f"{verified} songs passed library checks for lyrics, completeness, order and repeats.")
    for number, check in verse_checks.items():
        if check["missing"]:
            problems.append({"heading": "A hymnal has more verses",
                             "detail": f"The hymn starting on slide {number}: " + _more_verses(check),
                             "action": "Check which version your church sings; the slides were not changed."})
    complete = sum(bool(check["source"]) and check["source"] != "unreachable" and not check["missing"]
                   for check in verse_checks.values())
    if complete:
        successes.append(f"{complete} hymn{'s have' if complete != 1 else ' has'} every verse of an outside "
                         "hymnal's version.")
    for status, heading in (("Unmatched excerpt", "Supplied excerpts need complete sources"),
                            ("Found online", "Lyrics found online need checking"),
                            ("Wording differs from post", "Check songs posted with different wording"),
                            ("Matched by title only", "Check songs matched by title only"),
                            ("Version choice needed", "Choose the intended song versions"),
                            ("Wording conflict", "Confirm conflicting wording"),
                            ("Source checks need review", "Review failed source checks"),
                            ("Source checks unavailable", "Some source checks were unavailable")):
        affected = [song for song in songs if song["status"] == status]
        if affected:
            locations = sorted({number for song in affected for number in song["slides"]})
            problems.append({"heading": heading,
                             "detail": f"{len(affected)} song{'s' if len(affected) != 1 else ''} affected; "
                                       + _where(locations) + ".",
                             "action": ("Type the full lyrics into each affected slide; corrected songs are "
                                        "learned for next time." if status == "Unmatched excerpt"
                                        else affected[0]["action"])})
    if risks:
        problems.append({"heading": "Inspect slide fit",
                         "detail": "Long lines or dense text may be hard to read on " + _where(risks) + ".",
                         "action": "Open those slides at presentation size and adjust layout if needed."})

    groups = {}
    for warning in content.get("warnings", []):
        if str(warning).strip():
            group = _warning_group(warning)
            groups[group] = groups.get(group, 0) + 1
    grouping = (evaluation.get("segmentation_complete", content.get("segmentation_complete")) is False
                or bool(groups.get("grouping")))
    if grouping:
        problems.append({"heading": "Review song grouping",
                         "detail": "The original message structure was kept to preserve supplied lyrics; "
                                   "automatic grouping was not confirmed.",
                         "action": "Check song boundaries and sections against the original message."})
    if groups.get("online_failed"):
        problems.append({"heading": "Online lyrics search unavailable",
                         "detail": "The online lyrics database could not be reached, so unmatched songs were "
                                   "not searched online.",
                         "action": "Type the full lyrics into the affected slides; corrected songs are learned "
                                   "for next time."})
    library_issues = sum(groups.get(group, 0) for group in _LIBRARY_PROBLEMS)
    for group, (heading, detail, action) in _LIBRARY_PROBLEMS.items():
        count = groups.get(group, 0)
        if count:
            problems.append({"heading": heading, "detail": f"{count} warning{'s' if count != 1 else ''}. " + detail,
                             "action": action})
    other_count = groups.get("other", 0)
    if groups.get("songs") and not unresolved_count:
        other_count += groups["songs"]
    if groups.get("checks") and not any(
            song["status"] in {"Source checks need review", "Source checks unavailable", "Unmatched excerpt",
                               "Version choice needed", "Wording conflict", "Found online",
                               "Matched by title only", "Wording differs from post"}
            for song in songs):
        other_count += groups["checks"]
    if groups.get("readability") and not risks:
        other_count += groups["readability"]
    if other_count:
        problems.append({"heading": "Other warnings need review",
                         "detail": f"{other_count} other warnings were grouped here; technical details are omitted.",
                         "action": "Ask the maintainer to review the processing log and resolve remaining issues."})
    if not songs:
        problems.append({"heading": "Song checks unavailable", "detail": "No song-level records were available.",
                         "action": "Review every slide and rerun with complete song records."})
    limitations = [
        "Human final review is required: confirm lyrics, full songs, versions and arrangement.",
        "Library checks are not independent proof of correct or complete lyrics. "
        "Saved-text checks only compare prepared and saved text.",
        "Visual fit and legibility are not verified.",
    ]
    if unresolved_count or not songs:
        limitations.append("For unresolved songs, full lyrics, lyric order and repeats are unverified.")
    for source, reason in ((None, "no outside hymnal has"),
                           ("unreachable", "the outside hymnals were unavailable for")):
        count = sum(check["source"] == source for check in verse_checks.values())
        if count:
            limitations.append(f"Missing verses were not checked: {reason} {count} hymn{'s' if count != 1 else ''}.")
    if online:
        limitations.append("Lyrics found online come from a public database, not your library; "
                           "they can differ from how your church sings the song.")
    overview = f"{len(slides)} slides saved. "
    if verified == 0:
        overview += (f"None of the {len(songs)} full songs were verified; supplied words were copied. "
                     if matched == 0 and songs else "No full songs were verified. ")
    else:
        overview += f"{verified} of {len(songs)} songs passed full library checks; {unresolved_count} unresolved. "
    if online:
        overview += f"{online} song{'s were' if online != 1 else ' was'} completed from lyrics found online. "
    if library_issues:
        overview += (f"{library_issues} library warnings are grouped below; "
                     f"they do not mean {library_issues} wrong songs.")
    verdict = ("Saved successfully; review required" if published_text_verified
               else "Saved-text verification unavailable; review required")
    if published_text_verified and not problems:
        verdict = "Saved successfully; library checks passed; human final review required"
    return {"title": _text(content.get("title") or "Song presentation review"),
            "needs_review": True, "verdict": verdict, "overview": overview,
            "counts": {"slides": len(slides), "songs": len(songs), "matched": matched, "online": online,
                       "unresolved": unresolved_count, "library_issues": library_issues},
            "successes": successes, "problems": problems, "songs": songs,
            "limitations": limitations,
            "presentation_url": str(presentation.get("url", "")) if isinstance(presentation, dict) else ""}


def report_notes(report, report_url):
    """Give the presenter a short right/wrong/action summary, never raw warnings."""
    counts = report["counts"]
    right = (f"Saved and text-checked: {counts['slides']} slides."
             if any(item.startswith("Saved successfully:") for item in report["successes"])
             else "Saved slide text has not been verified.")
    verified = sum(song["status"] == "Full source checked" for song in report["songs"])
    source_summary = (f"{verified} songs passed full library checks." if verified
                      else "No full songs were verified.")
    problems = report["problems"]
    wrong = "; ".join(problem["heading"] for problem in problems[:3])
    if len(problems) > 3:
        extra = len(problems) - 3
        wrong += f"; {extra} more issue{'s' if extra != 1 else ''} in the PDF"
    if not wrong:
        wrong = "Human lyric and visual review still required"
    if verified:
        right += " " + source_summary
    else:
        wrong = source_summary + " " + wrong
    actions = [problem["action"] for problem in problems[:2]]
    actions.append("Review lyrics, versions, arrangement and slide readability before presenting.")
    return "\n".join([
        "SONG PRESENTATION REVIEW",
        "What went right: " + right,
        "What needs attention: " + wrong + ".",
        "Next actions: " + " ".join(actions),
        "Full PDF report: " + str(report_url),
    ])
