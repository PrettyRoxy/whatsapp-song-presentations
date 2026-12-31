import copy
import unittest

from app.song_processing.song_enrichment import (
    enrich_song_entries,
    join_wrapped_lines,
    split_repeated_chorus,
    verse_slides,
)


def song(identifier, title, slides):
    return {"id": identifier, "name": title + ".pro", "title": title,
            "modified_time": "2026-11-01T00:00:00Z", "slides": slides}


def plan(*entries):
    return {"title": "Sunday songs", "songs": [
        {"section": section, "lines": lines} for section, lines in entries
    ]}


def lyrics(content):
    return [line for slide in content["slides"] for line in slide["lines"]]


class SongEnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.original = song("river", "Lantern River", [
            ["Silver lanterns guide our footsteps", "Through the quiet cedar valley"],
            ["Morning paints the distant hillside", "We will carry hope together"],
        ])
        self.library = {"songs": [self.original], "warnings": [], "fingerprint": "fixture"}

    def test_numbered_verses_of_an_unknown_song_get_their_own_slides(self):
        def slides(lines):
            plan = {"title": "", "songs": [{"section": "Second Hymn", "lines": lines}]}
            return [slide["lines"] for slide in enrich_song_entries(plan, self.library)["slides"]]

        self.assertEqual(slides(["1.Zebra quilt", "violet", "2.Xylophone", "3) Umbrella"]),
                         [["Zebra quilt", "violet"], ["Xylophone"], ["Umbrella"]])
        self.assertEqual(slides(["Zebra quilt", "10. Xylophone"]), [["Zebra quilt", "10. Xylophone"]])

    def test_hymn_number_label_before_a_title_still_matches(self):
        library = {"fingerprint": "t", "songs": [{
            "id": "h256", "name": "#256- Because he lives.pptx", "title": "Because he lives",
            "slides": [["God sent His Son, they called Him Jesus"], ["Because He lives, I can face tomorrow"]]}]}
        for posted in ("*HYMN* {*256*} - BECAUSE HE LIVES", "Hymn No. 256: Because He Lives", "256 Because he lives"):
            with self.subTest(posted=posted):
                result = enrich_song_entries({"title": "", "songs": [{"section": "", "lines": [posted]}]}, library)
                self.assertEqual(result["evaluation"]["entries"][0]["status"], "matched")
                self.assertEqual(result["slides"][0]["lines"][0], "God sent His Son, they called Him Jesus")

    def test_distinctive_opening_expands_entire_song_without_mutating_inputs(self):
        request = plan(("Praise", ["Silver lanterns guide our footsteps"]))
        before = copy.deepcopy((request, self.library))
        result = enrich_song_entries(request, self.library)
        self.assertEqual(lyrics(result), [
            "Silver lanterns guide our footsteps", "Through the quiet cedar valley",
            "Morning paints the distant hillside", "We will carry hope together",
        ])
        self.assertEqual([s["lines"] for s in result["slides"]], self.original["slides"])
        self.assertEqual(result["sources"][0]["id"], "river")
        self.assertEqual(result["slides"][0]["source"]["slide_indices"], [0, 1])
        self.assertEqual((request, self.library), before)
        self.assertTrue(result["evaluation"]["completeness"])
        self.assertTrue(result["evaluation"]["source_fidelity"])
        self.assertEqual(result["evaluation"]["unresolved_entries"], [])

    def test_numbered_chorus_excerpt_retrieves_all_stored_verses(self):
        result = enrich_song_entries(
            plan(("Praise", ["2)Morning paints the distant hillside"])), self.library,
        )
        self.assertEqual(lyrics(result), [
            "Silver lanterns guide our footsteps", "Through the quiet cedar valley",
            "Morning paints the distant hillside", "We will carry hope together",
        ])
        self.assertEqual(result["sources"][0]["id"], "river")
        self.assertEqual(result["evaluation"]["unresolved_entries"], [])

    def test_versions_with_same_opening_remain_unresolved(self):
        alternate = song("other", "Another River", [
            ["Silver lanterns guide our footsteps"], ["A different ending waits beyond us"],
        ])
        result = enrich_song_entries(
            plan(("Praise", ["Silver lanterns guide our footsteps"])),
            {"songs": [self.original, alternate]},
        )
        self.assertEqual(lyrics(result), ["Silver lanterns guide our footsteps"])
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["evaluation"]["unresolved_entries"], [0])
        self.assertIn("ambiguous", " ".join(result["warnings"]).lower())

    def test_duplicate_files_with_identical_full_lyrics_are_one_version(self):
        duplicate = song("copy", "River Copy", copy.deepcopy(self.original["slides"]))
        result = enrich_song_entries(
            plan(("Praise", ["Silver lanterns guide our footsteps"])),
            {"songs": [self.original, duplicate]},
        )
        self.assertEqual(lyrics(result)[-1], "We will carry hope together")
        self.assertEqual(result["evaluation"]["unresolved_entries"], [])

    def test_propresenter_copy_beats_powerpoint_copies(self):
        first, second = self.original["slides"]
        powerpoints = {
            "identical": [first, second],
            "one word differs": [first, ["Morning paints the distant hillside", "We shall carry hope together"]],
            "verse missing": [first],
            "extra verse": [first, second, ["Evening gathers every traveller home"]],
        }
        for case, slides in powerpoints.items():
            copy_ = dict(song("ppt", "Lantern River", slides), name="#134- Lantern River.pptx")
            for posted in (first[0], "Lantern River"):
                for songs in ([copy_, self.original], [self.original, copy_]):
                    with self.subTest(case=case, posted=posted, first=songs[0]["id"]):
                        result = enrich_song_entries(plan(("Praise", [posted])), {"songs": songs})
                        self.assertEqual([source["id"] for source in result["sources"]], ["river"])
                        self.assertEqual([slide["lines"] for slide in result["slides"]], [first, second])

    def test_propresenter_copy_wins_under_another_title_only_for_the_same_song(self):
        first, second = self.original["slides"]
        for slides, expected in (([first, ["Morning paints the distant hillside", "We shall carry hope together"]],
                                  ["river"]),
                                 ([first, ["A different ending waits beyond us tonight"]], [])):
            other = dict(song("ppt", "Silver Lanterns", slides), name="Silver Lanterns.pptx")
            with self.subTest(expected=expected):
                result = enrich_song_entries(plan(("Praise", [first[0]])), {"songs": [other, self.original]})
                self.assertEqual([source["id"] for source in result["sources"]], expected)

    def test_propresenter_copy_wins_when_a_medley_also_holds_the_powerpoint_wording(self):
        first, second = self.original["slides"]
        wording = [first, ["Morning paints the distant hillside", "We shall carry hope together"]]
        solo = dict(song("ppt", "Lantern River", wording), name="Lantern River.pptx")
        medley = dict(song("medley", "Sunday service", [
            *wording, ["An unrelated second song", "With its own chorus line"],
            ["Another unrelated third song", "That fills the rest of this deck"],
        ]), name="Sunday service.pptx")
        result = enrich_song_entries(plan(("Praise", [first[0]])), {"songs": [medley, solo, self.original]})
        self.assertEqual([source["id"] for source in result["sources"]], ["river"])

    def guess(self, lines, *songs, **library):
        result = enrich_song_entries(plan(("Praise", lines)), {"songs": list(songs), **library})
        return result, [source["id"] for source in result["sources"]], result["evaluation"]["title_guess_entries"]

    def test_short_title_is_used_and_flagged_when_one_song_fits(self):
        grace = song("grace", "Grace", self.original["slides"])
        majesty = song("other", "Majesty", [["Another song's words"]])
        for lines in (["Grace"], ["3. GRACE (2x)"], ["Hymn 12 - Grace"],
                      ["Grace", "Morning paints the distant hillside"],
                      ["Grace", "Silver lanterns"]):
            with self.subTest(lines=lines):
                result, sources, guesses = self.guess(lines, grace, majesty)
                self.assertEqual((sources, guesses), (["grace"], [0]))
                self.assertIn("We will carry hope together", lyrics(result))
                self.assertTrue(result["evaluation"]["needs_review"])
                self.assertIn("check it is the right song", " ".join(result["warnings"]))

    def test_short_title_is_not_used_when_lyrics_differ_or_several_songs_fit(self):
        grace = song("grace", "Grace", self.original["slides"])
        lines = ["Grace", "Words of some entirely different song"]
        result, sources, guesses = self.guess(lines, grace)
        self.assertEqual((lyrics(result), sources, guesses), (lines, [], []))
        result, sources, _ = self.guess(["Grace"], grace, song("two", "Grace", [["Another song's words"]]))
        self.assertEqual((sources, result["evaluation"]["ambiguous_entries"]), ([], [0]))
        self.assertEqual(self.guess(["25.16"], song("date", "25.16", self.original["slides"]))[1], [])

    def test_misspelled_title_is_used_and_flagged(self):
        for posted, title in (("Lantren River", "Lantern River"), ("The Lord regineth", "The Lord reigneth"),
                              ("O how I love Jesus", "Oh how I love Jesus"), ("Ressurection", "Resurrection")):
            with self.subTest(posted=posted):
                result, sources, guesses = self.guess([posted], song("right", title, self.original["slides"]))
                self.assertEqual((sources, guesses), (["right"], [0]))

    def test_a_different_title_is_not_a_misspelling(self):
        for posted, title in (("Lord you are good", "Lord you are so good"), ("You are holy", "You are worthy"),
                              ("Because she lives", "Because He lives"), ("Tuesday 1", "Tuesday 2"),
                              ("Create in me a clean heart", "Create in me a clean heart oh God")):
            with self.subTest(posted=posted):
                self.assertEqual(self.guess([posted], song("wrong", title, self.original["slides"]))[1:], ([], []))

    def test_corrected_lyrics_beat_the_library_for_a_guessed_title(self):
        corrected = song("memory:1", "Lantern River", [self.original["slides"][0], ["We will carry hope forever"]])
        corrected.update(origin="learned", title_verified=True)
        _, sources, _ = self.guess(["Lantren River"], self.original, memory=[corrected])
        self.assertEqual(sources, ["memory:1"])

    def similar(self, lines, *songs, **library):
        result = enrich_song_entries(plan(("Praise", lines)), {"songs": list(songs), **library})
        return result, [source["id"] for source in result["sources"]], result["evaluation"]["similar_entries"]

    def powerpoint(self, identifier, title, slides):
        return dict(song(identifier, title, slides), name=title + ".pptx")

    def test_slightly_different_wording_uses_and_flags_the_library_song(self):
        adore = self.powerpoint("adore", "O come let us adore Him", [
            ["O come, let us adore Him,"] * 3 + ["Christ the Lord."], ["For Him alone is worthy"] * 3])
        for lines, stored in (
                (["1)Silver lanterns guide our footsteps", "Through a quiet cedar valley"], self.original),
                (["Silver lanterns guide my footsteps", "Through the quiet cedar valley",
                  "Morning paints the hillside"], self.powerpoint("river", "Lantern River", self.original["slides"])),
                (["1)O come let us adore Him 3x Christ the Lord", "For He alone is worthy 3x"], adore)):
            with self.subTest(lines=lines):
                result, sources, similar = self.similar(lines, stored)
                self.assertEqual((sources, similar), ([stored["id"]], [0]))
                self.assertEqual(result["evaluation"]["title_guess_entries"], [])
                shown = " ".join(lyrics(result))
                self.assertTrue(all(line in shown for slide in stored["slides"] for line in slide))
                self.assertTrue(result["evaluation"]["needs_review"])
                self.assertTrue(result["evaluation"]["source_fidelity"])

    def test_different_wording_never_pulls_in_a_service_deck_or_the_middle_of_a_medley(self):
        posted = ["Silver lanterns guide my footsteps", "Through the quiet cedar valley",
                  "Morning paints the distant hillside"]
        other = [["An unrelated opening song", "With its own chorus line"]]
        for title, slides in (("3.3.19 Praise Worship", self.original["slides"] + other),
                              ("Presentation1", self.original["slides"] + other),
                              ("Unrelated opening song", other + self.original["slides"])):
            with self.subTest(title=title):
                result, sources, _ = self.similar(posted, self.powerpoint("deck", title, slides))
                self.assertEqual((lyrics(result), sources), (posted, []))  # no single slide holds all three lines
                result, sources, similar = self.similar(posted[:2], self.powerpoint("deck", title, slides))
                self.assertEqual((sources, similar), (["deck"], [0]))
                self.assertEqual(lyrics(result), self.original["slides"][0])  # that song's slide, not the deck
                self.assertIn("only one slide", " ".join(result["warnings"]))
                self.assertTrue(result["evaluation"]["needs_review"])

    def test_a_chorus_inside_medleys_is_filled_in_from_its_own_slide(self):
        opening = ["An unrelated opening song", "With its own chorus line"]
        slide = ["What will I offer? x2", "What will I offer to you oh lord?", "I will sing and shout tomorrow"]
        looser = ["What will I offer", "Every river sings aloud", "And mountains answer",
                  "What will I offer to you oh lord"]
        decks = [self.powerpoint("a", "First medley", [opening, slide]),
                 self.powerpoint("b", "Second medley", [["Another opening song entirely"], looser])]
        result, sources, _ = self.similar(["What will I offer? X3. What will I offer to you ooh God?"], *decks)
        self.assertEqual((lyrics(result), sources), (slide, ["a"]))
        # The same slide in two medleys is one song, also when the posted wording is exact.
        decks[1]["slides"][1] = slide
        result, sources, _ = self.similar(["What will I offer? What will I offer to you oh Lord?"], *decks)
        self.assertEqual((lyrics(result), len(sources)), (slide, 1))

    def test_a_slide_is_not_used_when_unclear_or_not_opened_by_the_post(self):
        opening = ["An unrelated opening song", "With its own chorus line"]
        first = ["Silver lanterns guide our footsteps", "Morning paints the hillside golden", "Sing it again"]
        second = ["Silver lanterns guide our footsteps", "Winter covers every garden wall", "Nobody walks alone"]
        posted = ["Silver lanterns guide my footsteps tonight"]
        decks = [self.powerpoint(name, name + " medley", [opening, slide])
                 for name, slide in (("one", first), ("two", second))]
        self.assertEqual(self.similar(posted, *decks)[1], [])
        late = self.powerpoint("late", "Late medley", [opening, ["Something else is sung before it"] + first])
        self.assertEqual(self.similar(posted, late)[1], [])

    def test_different_wording_is_not_used_when_unclear(self):
        first, second = self.original["slides"]
        posted = ["Silver lanterns guide my footsteps", "Through the quiet cedar valley"]
        rival = song("rival", "Cedar Valley", [first, ["A different ending waits beyond us tonight"]])
        result, sources, _ = self.similar(posted + ["We will carry"], self.original,
                                          song("rival", "Lantern River", [first, ["We will carry another ending"]]))
        self.assertEqual((sources, result["evaluation"]["ambiguous_entries"]), ([], [0]))
        half = ["Silver lanterns guide our footsteps", "Along some wholly different road tonight"]
        self.assertEqual(self.similar(half, self.original)[1], [])
        self.assertEqual(self.similar(["Praise and worship led by the silver choir"], rival)[1], [])

    def test_corrected_lyrics_beat_the_library_for_different_wording(self):
        corrected = song("memory:1", "Lantern River", [self.original["slides"][0], ["We will carry hope forever"]])
        corrected.update(origin="learned", title_verified=True)
        posted = ["Silver lanterns guide my footsteps", "Through the quiet cedar valley"]
        self.assertEqual(self.similar(posted, self.original, memory=[corrected])[1], ["memory:1"])

    def test_two_different_propresenter_copies_still_need_review(self):
        other = song("second", "Lantern River", [self.original["slides"][0], ["A different ending waits"]])
        result = enrich_song_entries(plan(("Praise", ["Lantern River"])), {"songs": [self.original, other]})
        self.assertEqual(result["evaluation"]["ambiguous_entries"], [0])

    def test_exact_title_selects_version_and_duplicate_record(self):
        alternative = song("other", "Forest Road", [
            ["Silver lanterns guide our footsteps"], ["Another ending crosses the meadow"],
        ])
        duplicate = song("preferred", "Lantern River", copy.deepcopy(self.original["slides"]))
        result = enrich_song_entries(
            plan(("Praise", ["Lantern River", "Silver lanterns guide our footsteps"])),
            {"songs": [alternative, song("copy", "River Copy", self.original["slides"]), duplicate]},
        )
        self.assertEqual(result["sources"][0]["id"], "preferred")
        self.assertIn("title", result["sources"][0]["match_basis"])
        self.assertEqual(lyrics(result)[-1], "We will carry hope together")

    def test_generic_short_snippet_is_saved_not_arbitrarily_expanded(self):
        result = enrich_song_entries(
            plan(("Worship", ["You are good"])),
            {"songs": [song("generic", "Good", [["You are good"], ["Additional stored words"]])]},
        )
        self.assertEqual(lyrics(result), ["You are good"])
        self.assertEqual(result["evaluation"]["unresolved_entries"], [0])
        self.assertTrue(result["warnings"])

    def test_conflicting_supplied_line_preserves_every_supplied_word(self):
        supplied = ["Silver lanterns guide our footsteps", "We take the unexpected highway"]
        result = enrich_song_entries(plan(("Praise", supplied)), self.library)
        self.assertEqual(lyrics(result), supplied)
        self.assertEqual(result["sources"], [])
        self.assertIn("conflict", " ".join(result["warnings"]).lower())

    def test_unicode_punctuation_and_case_match_without_rewriting_user_words(self):
        stored = song("unicode", "Cedar Evening", [[
            "Café lanterns brighten our neighbour’s doorway",
            "Beyond the moonlit garden, we gather",
        ], ["The final stanza remains in place"]])
        supplied = "CAFE\u0301 lanterns brighten our neighbour's doorway!"
        result = enrich_song_entries(plan(("Worship", [supplied])), {"songs": [stored]})
        self.assertEqual(lyrics(result)[0], supplied)
        self.assertEqual(lyrics(result)[-1], "The final stanza remains in place")
        self.assertTrue(result["evaluation"]["source_fidelity"])

    def test_repeat_annotations_survive_without_multiplying_slides(self):
        result = enrich_song_entries(plan(("Praise", [
            "Silver lanterns guide our footsteps (3x)", "Repeat chorus twice",
        ])), self.library)
        self.assertEqual(len(result["slides"]), len(self.original["slides"]))
        self.assertEqual(lyrics(result)[:2], [
            "Silver lanterns guide our footsteps (3x)", "Repeat chorus twice",
        ])
        self.assertTrue(result["evaluation"]["repeats_preserved"])
        self.assertTrue(result["evaluation"]["source_fidelity"])

    def test_adjacent_continuation_reuses_song_but_other_section_is_separate(self):
        result = enrich_song_entries(plan(
            ("Praise", ["Silver lanterns guide our footsteps"]),
            ("Praise", ["Morning paints the distant hillside (2x)"]),
            ("Worship", ["Silver lanterns guide our footsteps"]),
        ), self.library)
        self.assertEqual([slide["section"] for slide in result["slides"]],
                         ["Praise", "Praise", "Worship", "Worship"])
        self.assertEqual(lyrics(result).count("We will carry hope together"), 2)
        self.assertIn("Morning paints the distant hillside (2x)", lyrics(result))
        self.assertTrue(result["evaluation"]["order_preserved"])
        self.assertTrue(result["evaluation"]["repeats_preserved"])


    def test_existing_library_repeat_instructions_are_not_lost(self):
        stored = song("repeat", "Lantern Chorus", [[
            "Silver lanterns guide our footsteps (2x)", "Repeat chorus twice",
        ], ["We will carry hope together"]])
        result = enrich_song_entries(
            plan(("Praise", ["Silver lanterns guide our footsteps"])), {"songs": [stored]},
        )
        self.assertIn("Silver lanterns guide our footsteps (2x)", lyrics(result))
        self.assertIn("Repeat chorus twice", lyrics(result))
        self.assertTrue(result["evaluation"]["repeats_preserved"])


    def test_dense_song_keeps_all_lyrics_on_one_slide(self):
        lines = [
            "Silver lanterns guide our footsteps", "Through the quiet cedar valley",
            "Morning paints the distant hillside", "We will carry hope together",
            "Stars illuminate the narrow pathway", "Gentle rivers cross the meadow",
            "Golden branches shelter our gathering", "Patient mountains frame the sunrise",
        ]
        result = enrich_song_entries(
            plan(("Praise", [lines[0]])),
            {"songs": [song("dense", "Valley Paths", [lines])]},
        )
        self.assertEqual(lyrics(result), lines)
        self.assertEqual(len(result["slides"]), 1)
        self.assertEqual(result["evaluation"]["readability_risks"], [])
        self.assertTrue(result["evaluation"]["completeness"])

    def test_wrapping_keeps_words_and_warns_on_an_unbreakable_token(self):
        token = "L" * 60
        stored = song("wide", "Lantern Horizon", [[
            "Silver lanterns guide our footsteps across the quiet cedar valley",
            token,
        ]])
        result = enrich_song_entries(
            plan(("Praise", ["Silver lanterns guide our footsteps"])), {"songs": [stored]},
        )
        self.assertEqual(" ".join(lyrics(result)[:-1]),
                         "Silver lanterns guide our footsteps across the quiet cedar valley")
        self.assertEqual(lyrics(result)[-1], token)
        self.assertTrue(result["evaluation"]["completeness"])
        self.assertEqual(result["evaluation"]["readability_risks"][0]["unbreakable_tokens"], [token])
        self.assertTrue(result["evaluation"]["needs_review"])

    def test_unknown_song_between_matches_is_not_reordered_or_discarded(self):
        result = enrich_song_entries(plan(
            ("Praise", ["Silver lanterns guide our footsteps"]),
            ("Praise", ["Uncatalogued melody stays exactly here"]),
            ("Praise", ["Silver lanterns guide our footsteps"]),
        ), self.library)
        self.assertEqual(lyrics(result)[4], "Uncatalogued melody stays exactly here")
        self.assertEqual(lyrics(result)[5], "Silver lanterns guide our footsteps")
        self.assertEqual(result["evaluation"]["matched_count"], 2)
        self.assertEqual(result["evaluation"]["unmatched_count"], 1)
        self.assertEqual(result["evaluation"]["unresolved_entries"], [1])

    def test_missing_source_and_long_lines_are_visible_in_evaluation(self):
        supplied = "L" * 60
        result = enrich_song_entries(plan(("Worship", [supplied])),
                                     {"songs": [], "warnings": ["One file could not be read"]})
        self.assertEqual(lyrics(result), [supplied])
        self.assertIn("One file could not be read", result["warnings"])
        self.assertEqual(result["evaluation"]["unresolved_entries"], [0])
        self.assertFalse(result["evaluation"]["complete"])
        self.assertEqual(result["evaluation"]["readability_risks"][0]["slide_index"], 0)

    def test_unmatched_excerpt_keeps_long_lines_whole_with_words_and_repeats(self):
        supplied = "Uncatalogued morning " + "carry the lantern (3x) " * 15
        result = enrich_song_entries(plan(("Worship", [supplied])), {"songs": []})
        self.assertEqual(" ".join(" ".join(lyrics(result)).split()),
                         " ".join(supplied.split()))
        self.assertEqual(len(result["slides"]), 1)
        self.assertEqual(lyrics(result), [supplied.strip()])  # Slides wraps it; the font is fitted
        self.assertFalse(result["evaluation"]["complete"])

    def test_unmatched_excerpt_drops_list_number_but_keeps_numbers_in_lyrics(self):
        result = enrich_song_entries(plan(
            ("Praise", ["1.Hallelujah for our Lord", "We sing 2. verses (2x)"]),
            ("Worship", ["2) Grace found me"]),
        ), {"songs": []})
        self.assertEqual(lyrics(result), [
            "Hallelujah for our Lord", "We sing 2. verses (2x)", "Grace found me",
        ])

    def test_standalone_song_is_preferred_over_medley_named_after_it(self):
        standalone = song("solo", "Lantern River", self.original["slides"][:1])
        standalone["name"] = "Lantern River 2x.pptx"
        medley = song("medley", "Lantern River", [
            *self.original["slides"][:1], ["An unrelated second song", "With its own chorus line"],
        ])
        medley["name"] = "Lantern River.pptx"
        result = enrich_song_entries(plan(("Praise", [
            "Lantern River", "Silver lanterns guide our footsteps", "Through the quiet cedar valley",
        ])), {"songs": [medley, standalone]})
        self.assertEqual(result["sources"][0]["id"], "solo")
        self.assertNotIn("An unrelated second song", lyrics(result))

    def test_filename_title_does_not_override_a_different_version(self):
        # A medley named after its opening line and another version of that song.
        version = song("version", "Other", [["Silver lanterns guide our footsteps", "Through the quiet cedar valley",
                                             "A different ending (2x)"]])
        version["name"] = "Lanterns (choir version).pptx"
        medley = song("medley", "Silver lanterns guide our footsteps", [
            ["Silver lanterns guide our footsteps", "Through the quiet cedar valley"], ["An unrelated second song"],
        ])
        medley["name"] = "Silver lanterns guide our footsteps.pptx"
        result = enrich_song_entries(plan(("Praise", [
            "Silver lanterns guide our footsteps", "Through the quiet cedar valley",
        ])), {"songs": [medley, version]})
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["evaluation"]["ambiguous_entries"], [0])

    def test_each_verse_is_one_slide_and_very_long_slides_are_flagged(self):
        verse = [f"Pilgrim line {word} in barren land" for word in
                 ("one", "two", "three", "four", "five", "six", "seven")]
        closing = [f"Closing stanza line {word}" for word in ("one", "two", "three", "four", "five", "six")]
        hymn = song("hymn", "Pilgrim Hymn", [verse, closing])
        result = enrich_song_entries(plan(("Worship", verse[:2])), {"songs": [hymn]})
        self.assertEqual([len(slide["lines"]) for slide in result["slides"]], [7, 6])
        self.assertEqual(lyrics(result), [*verse, *closing])
        unmatched = enrich_song_entries(plan(
            ("Praise", [f"Unknown line {n} of seven" for n in range(7)]),
            ("Praise", ["A different unknown song"]),
        ), {"songs": []})
        self.assertEqual([len(slide["lines"]) for slide in unmatched["slides"]], [7, 1])
        long_song = enrich_song_entries(plan(("Praise", [f"Long song line {n}" for n in range(30)])), {"songs": []})
        self.assertEqual(len(long_song["slides"]), 1)
        self.assertEqual(long_song["evaluation"]["readability_risks"][0]["line_count"], 30)


class VerseSlideTests(unittest.TestCase):
    def test_separate_chorus_follows_every_verse(self):
        verses = [["First verse a", "First verse b"], ["Chorus:", "Glory line one", "Glory line two"],
                  ["Second verse a", "Second verse b"], ["Third verse a"]]
        hymn = song("h", "Glory Hymn", verses)
        result = enrich_song_entries(plan(("Praise", ["First verse a", "First verse b"])), {"songs": [hymn]})
        refrain = verses[1]
        self.assertEqual([s["lines"] for s in result["slides"]],
                         [verses[0] + refrain, verses[2] + refrain, verses[3] + refrain])
        evaluation = result["evaluation"]
        for key in ("source_fidelity", "completeness", "order_preserved"):
            self.assertTrue(evaluation[key], key)

    def test_verses_that_already_include_the_chorus_stay_as_stored(self):
        stanzas = [["God sent His Son they called Him Jesus", "Because He lives I face tomorrow"],
                   ["How sweet to hold a newborn baby", "Because He lives I face tomorrow"]]
        result = enrich_song_entries(plan(("Praise", ["God sent His Son they called Him Jesus"])),
                                     {"songs": [song("bhl", "Because He Lives", stanzas)]})
        self.assertEqual([s["lines"] for s in result["slides"]], stanzas)

    def test_one_long_block_splits_after_each_chorus(self):
        refrain = ["Holy holy holy chorus", "Lord God almighty chorus"]
        block = (["Verse one a", "Verse one b", "Verse one c"] + refrain
                 + ["Verse two a", "Verse two b", "Verse two c"] + refrain + ["Verse three a"] + refrain)
        self.assertEqual(split_repeated_chorus(block), [block[:5], block[5:10], block[10:]])
        self.assertEqual(split_repeated_chorus(block[:8]), [block[:8]])  # too short to split

    def test_words_wrapped_onto_their_own_line_are_joined_back(self):
        self.assertEqual(join_wrapped_lines([
            "An empty grave is there to prove my Savior", "lives.",
            "I'll see the lights of glory and I'll know", "He lives.",
            "And life is worth the living just because He lives!", "AMEN!",
            "Your name is a strong tower", "Jesus",
            "He is the fairest of ten thousand to my soul", "AMEN",
            "When the trumpet of the Lord shall sound", "(REFRAIN)",
        ]), [
            "An empty grave is there to prove my Savior lives.",
            "I'll see the lights of glory and I'll know He lives.",
            "And life is worth the living just because He lives!", "AMEN!",
            "Your name is a strong tower", "Jesus",
            "He is the fairest of ten thousand to my soul", "AMEN",
            "When the trumpet of the Lord shall sound", "(REFRAIN)",
        ])
        stanza = ["God sent His Son they called Him Jesus", "He came to love heal and forgive",
                  "An empty grave is there to prove my Savior", "lives."]
        result = enrich_song_entries(plan(("Praise", ["God sent His Son they called Him Jesus"])),
                                     {"songs": [song("bhl", "Because He Lives", [stanza])]})
        self.assertEqual(result["slides"][0]["lines"],
                         stanza[:2] + ["An empty grave is there to prove my Savior lives."])
        for key in ("source_fidelity", "completeness", "order_preserved"):
            self.assertTrue(result["evaluation"][key], key)

    def test_long_lines_that_fit_are_not_flagged_but_dense_slides_are(self):
        def risks(lines):
            return enrich_song_entries(plan(("Praise", lines)), {"songs": []})["evaluation"]["readability_risks"]
        line = "And life is worth the living just because He lives"
        self.assertGreater(len(line), 44)
        self.assertEqual(risks([f"{n} {line}" for n in "abcdefgh"]), [])
        dense = risks([f"{n} {line} {line}" for n in "abcdefghi"])
        self.assertEqual((dense[0]["line_count"], dense[0]["row_count"]), (9, 27))

    def test_online_chorus_marker_is_honoured(self):
        self.assertEqual(verse_slides([["v1"], ["c1"], ["v2"]], marked=1),
                         [(["v1", "c1"], 0), (["v2", "c1"], 1)])


class OnlineCandidateTests(unittest.TestCase):
    def online(self, identifier, title, slides, title_verified=False):
        return {"id": f"online:lrclib:{identifier}", "name": f"{title} – Artist", "title": title,
                "title_verified": title_verified, "slides": slides, "origin": "online",
                "url": f"https://lrclib.net/api/get/{identifier}"}

    def test_online_lyrics_used_only_when_they_contain_the_posted_lines(self):
        wrong = self.online(1, "Harbor Song", [["Silver lanterns guide our steps tonight", "Other words"]])
        right = self.online(2, "Lantern Hymn", [["Silver lanterns guide our footsteps", "Through the cedar valley"],
                                                ["Morning paints the hillside"]])
        result = enrich_song_entries(plan(("Praise", ["1. Silver lanterns guide our footsteps"])),
                                     {"songs": []}, online={0: [wrong, right]})
        self.assertEqual(lyrics(result), ["Silver lanterns guide our footsteps", "Through the cedar valley",
                                          "Morning paints the hillside"])
        self.assertEqual(result["evaluation"]["online_entries"], [0])
        self.assertEqual(result["sources"][0]["origin"], "online")
        self.assertTrue(result["evaluation"]["needs_review"])
        self.assertIn("found online", " ".join(result["warnings"]))

    def test_online_lyrics_may_differ_slightly_from_the_post(self):
        found = self.online(6, "Harbor Hope", [["A first verse nobody posted", "With another line"],
                                               ["Hallelujah, thank the one who set me free"]])
        result = enrich_song_entries(plan(("Praise", ["Hallelujah, thank the one who sets me free"])),
                                     {"songs": []}, online={0: [found]})
        self.assertEqual(lyrics(result), [line for slide in found["slides"] for line in slide])
        self.assertEqual(result["evaluation"]["online_entries"], [0])

    def test_mismatched_online_lyrics_keep_the_posted_words(self):
        other = self.online(3, "Harbor Song", [["Waves are rolling over harbor stones", "Bells across the bay"]])
        supplied = ["Silver lanterns guide our footsteps"]
        result = enrich_song_entries(plan(("Praise", supplied)), {"songs": []}, online={0: [other]})
        self.assertEqual(lyrics(result), supplied)
        self.assertEqual(result["evaluation"]["unresolved_entries"], [0])
        self.assertEqual(result["evaluation"]["online_entries"], [])

    def test_posted_short_title_expands_a_title_verified_online_song(self):
        found = self.online(4, "Way Maker", [["You are here moving in our midst", "I worship you"]],
                            title_verified=True)
        result = enrich_song_entries(plan(("Praise", ["3. Way Maker"])), {"songs": []}, online={0: [found]})
        self.assertEqual(lyrics(result), ["You are here moving in our midst", "I worship you"])

    def test_library_match_is_never_replaced_by_online_lyrics(self):
        stored = song("river", "Lantern River", [["Silver lanterns guide our footsteps", "Stored second line"]])
        found = self.online(5, "Lantern", [["Silver lanterns guide our footsteps", "Online second line"]])
        result = enrich_song_entries(plan(("Praise", ["Silver lanterns guide our footsteps"])),
                                     {"songs": [stored]}, online={0: [found]})
        self.assertEqual(lyrics(result)[-1], "Stored second line")
        self.assertEqual(result["evaluation"]["online_entries"], [])


if __name__ == "__main__":
    unittest.main()
