import copy
import unittest

from app.song_processing.song_plan import (
    asks_for_change,
    check_plan_coverage,
    is_hymn_list,
    is_programme,
    is_whole_list,
    labelled_songs,
    merge_split_songs,
    restore_titles,
)


class UpdateMessageTests(unittest.TestCase):
    def test_changes_are_told_apart_from_whole_lists(self):
        for message in ("27 December service, please add\nWay Maker", "Service\nRemove Way Maker",
                        "Song list\n2. Replace with Way Maker\n3. Drop the last one"):
            self.assertTrue(asks_for_change(message), message)
            self.assertFalse(is_whole_list(message), message)
        for message in ("Updated song list\n1. Way Maker\n2) Good Good Father\nYou never change",
                        "Song list\n1. A\n2. B"):
            self.assertTrue(is_whole_list(message), message)
        self.assertFalse(is_whole_list("Song list\nWay Maker"))

    def test_programmes_are_told_apart_from_songs(self):
        for message in ("*Christmas Service Programme*\n\n Praise & Worship – led by A\n\nOffering – led by B",
                        "Sunday Service\n1. Opening prayer\n2. Hymn 256\n3. Sermon - Pastor",
                        "Order of Service\nPraise and Worship\n*Bible reading:* Luke 2",
                        "Hello all\nPraise leaders for our service:\n- **Praise/Worship** – Sis A\n"
                        "- **Hymn** – Deacon B",
                        "Service\n1.*First Praise Lead** – \nSis A (three songs)\n"
                        "2.*Second Praise Lead** – Deaconess B"):
            self.assertTrue(is_programme(message), message)
        for message in ("Christmas programme songs\n1. Way Maker\n2. Joy to the World",
                        "Service\nPraise\nOffering my life to You\nWord of God speak\nThanksgiving belongs to You",
                        "Sunday Service\n1. Prayer is the key\n2. The Grace of God has found me",
                        "Service\nPraise: Way Maker\nWorship - Lead me to the cross\n1. Praise the Lord - Elevation",
                        "Service\nPraise - Sis A\n1. Way Maker\n2. Lead me Lord"):
            self.assertFalse(is_programme(message), message)

    def test_hymn_lists_are_told_apart_from_song_lists(self):
        for message in ("*SERVICE*\n\n*HYMN* {*256*} - BECAUSE HE LIVES\nGod sent His son",
                        "Hymns for Sunday\n1. Holy, Holy",
                        "Song list\n1. Hymn 256\n2) *Hymn 300* - Title",
                        "Service\nHYMNS:\n1. Holy, Holy\n2. Amazing Grace"):
            self.assertTrue(is_hymn_list(message), message)
        for message in ("Song list\n1. Way Maker", "Song list\nHymn 256\nPraise\nYou are good", "Songs and hymns\n1. A",
                        "Song list\n1. Hymn 256\n2. Way Maker", "Song list\nHymn medley", "Song list\nSing a hymn"):
            self.assertFalse(is_hymn_list(message), message)

    def test_a_title_returned_as_an_empty_section_is_kept_as_the_song(self):
        lyrics = {"section": "Praise", "lines": ["You are good"]}
        self.assertEqual(
            restore_titles([{"section": "2. Way Maker", "lines": []}, {"section": "Praise", "lines": []}, lyrics]),
            [{"section": "", "lines": ["2. Way Maker"]}, {"section": "Praise", "lines": []}, lyrics])
        self.assertIsNone(restore_titles(None))


class MergeSplitSongsTests(unittest.TestCase):
    def test_song_split_under_its_own_title_is_merged(self):
        plan = {"title": "Christmas", "songs": [
            {"section": "1.Hark! the herald angels sing", "lines": ["Verse one"]},
            {"section": "1.Hark!  the herald angels sing", "lines": ["Chorus"]},
            {"section": "1.Hark! the herald angels sing", "lines": ["Verse two"]},
            {"section": "5.Feliz Navidad", "lines": ["Feliz Navidad"]},
            {"section": "5.Feliz Navidad", "lines": ["I wanna wish you"]},
        ]}
        self.assertEqual(merge_split_songs(plan), {"title": "Christmas", "songs": [
            {"section": "1.Hark! the herald angels sing", "lines": ["Verse one", "Chorus", "Verse two"]},
            {"section": "5.Feliz Navidad", "lines": ["Feliz Navidad", "I wanna wish you"]},
        ]})

    def test_generic_and_empty_sections_are_not_merged(self):
        for section in ("Praise", " call  to WORSHIP ", ""):
            with self.subTest(section=section):
                plan = {"title": "T", "songs": [
                    {"section": section, "lines": ["Song A"]},
                    {"section": section, "lines": ["Song B"]},
                ]}
                self.assertEqual(merge_split_songs(plan), plan)

    def test_non_adjacent_same_section_is_not_merged(self):
        plan = {"title": "T", "songs": [
            {"section": "Joy to the world", "lines": ["A"]},
            {"section": "Silent night", "lines": ["B"]},
            {"section": "Joy to the world", "lines": ["C"]},
        ]}
        self.assertEqual(merge_split_songs(plan), plan)

    def test_input_plan_is_not_mutated(self):
        plan = {"title": "T", "songs": [
            {"section": "Joy to the world", "lines": ["A"]},
            {"section": "Joy to the world", "lines": ["B"]},
        ]}
        before = copy.deepcopy(plan)
        merge_split_songs(plan)
        self.assertEqual(plan, before)


class SongPlanTests(unittest.TestCase):
    def test_omitted_lyrics_are_retained_with_a_warning(self):
        plan = {"title": "Sunday Song List", "songs": [
            {"section": "Praise", "lines": ["First supplied lyric"]},
        ]}
        actual, warnings = check_plan_coverage(
            plan, "Sunday Song List\nPraise\n1)First supplied lyric\nSecond supplied lyric",
        )
        self.assertEqual(actual["songs"], [{"section": "Praise", "lines": [
            "1)First supplied lyric", "Second supplied lyric",
        ]}])
        self.assertIn("omitted", warnings[0])

    def test_complete_plan_preserves_call_response_and_repeats(self):
        lines = ["One supplied lyric (3x)", "Call: Say hello Response: Hello"]
        plan = {"title": "Song List", "songs": [{"section": "CTW", "lines": lines}]}
        self.assertEqual(check_plan_coverage(plan, "Song List\nCTW\n1)" + "\n".join(lines)), (plan, []))

    def test_first_and_second_hymn_label_songs_whose_numbers_are_verses(self):
        message = ("*HYMNS FOR CROSSOVER SERVICE*\n\n First Hymn- Harbour light.\n\nSecond Hymn\n1.Verse one\n"
                   "more\n\n2.Verse two\n\nThird Hymn\n3.Hymn 96- Morning")
        songs = [{"section": "First Hymn", "lines": ["Harbour light."]},
                 {"section": "Second Hymn", "lines": ["1.Verse one", "more", "2.Verse two"]},
                 {"section": "Third Hymn", "lines": ["3.Hymn 96- Morning"]}]
        self.assertEqual(check_plan_coverage({"title": "", "songs": []}, message),
                         ({"title": "", "songs": songs}, []))
        self.assertTrue(is_whole_list("Hymns\n1st hymn: Harbour\n2nd hymn: Morning"))
        for other in ("Service\nFirst Hymn - Led by Ben\nSecond Hymn - Led by Ada",
                      "Hymns\n1. Harbour\nFirst hymn - Morning\nSecond hymn - Evening",
                      "Hymns\nFirst Hymn\nSecond Hymn", "Hymns\nFirst hymn: Harbour"):
            self.assertEqual(labelled_songs(other), [], other)

    def test_reordered_songs_revert_to_message_order(self):
        plan = {"title": "Song List", "songs": [
            {"section": "Praise", "lines": ["Second song"]},
            {"section": "Praise", "lines": ["First song"]},
        ]}
        actual, warnings = check_plan_coverage(plan, "Song List\nPraise\n1)First song\n2)Second song")
        self.assertEqual([song["lines"] for song in actual["songs"]], [["1)First song"], ["2)Second song"]])
        self.assertTrue(warnings)

    def test_combined_numbered_songs_are_split_before_library_matching(self):
        plan = {"title": "Song List", "songs": [
            {"section": "Praise", "lines": ["First song", "Second song"]},
        ]}
        actual, warnings = check_plan_coverage(
            plan, "Song List\nPraise\n1)First song\n2)Second song",
        )
        self.assertEqual([song["lines"] for song in actual["songs"]],
                         [["1)First song"], ["2)Second song"]])
        self.assertTrue(warnings)


if __name__ == "__main__":
    unittest.main()
