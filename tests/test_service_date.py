import unittest
from datetime import date

from app.presentation_creation.google_slides import FOLDER_MIME, GoogleSlidesPublisher
from app.presentation_creation.service_date import folder_date, folder_name, service_date, service_folder_name

TODAY = date(2026, 12, 14)  # a Monday


class ServiceDateTests(unittest.TestCase):
    def test_date_named_in_the_first_line_is_used(self):
        cases = {
            "Sunday 20 December Song List": date(2026, 12, 20),
            "Dec 20th Song List": date(2026, 12, 20),
            "Song list for December 27, 2026": date(2026, 12, 27),
            "12/20 Praise and Worship": date(2026, 12, 20),
            "12-20-2026 Song List": date(2026, 12, 20),
            "Sunday 3rd of January Song List": date(2027, 1, 3),
        }
        for heading, expected in cases.items():
            with self.subTest(heading=heading):
                self.assertEqual(service_date(heading + "\n1. Song", TODAY), expected)

    def test_christmas_services_are_on_their_day(self):
        for heading, expected in {"Christmas Service Song List": date(2026, 12, 25),
                                  "XMAS DAY songs": date(2026, 12, 25),
                                  "Christmas Eve service": date(2026, 12, 24),
                                  "Christmas service, 27 December": date(2026, 12, 27),
                                  "Christmas carol service": date(2026, 12, 20)}.items():
            with self.subTest(heading=heading):
                self.assertEqual(service_date(heading, TODAY), expected)

    def test_new_year_services_are_on_their_day(self):
        eve, sunday = date(2026, 12, 31), date(2027, 1, 3)
        for heading, expected in {"31st-night service": eve, "31st Night Song List": eve, "New Year's Eve songs": eve,
                                  "Crossover service song list": eve, "Cross over night": eve,
                                  "Watch night service": eve, "Song list for the 31st": eve,
                                  "New Year’s Day service": date(2027, 1, 1), "New Year service": date(2027, 1, 1),
                                  "New year song list": sunday, "Song list for the 2nd service": sunday}.items():
            with self.subTest(heading=heading):
                self.assertEqual(service_date(heading, date(2026, 12, 29)), expected)
        self.assertEqual(service_date("31st night service", date(2027, 1, 1)), eve)

    def test_the_date_may_follow_a_greeting_but_not_come_from_a_song(self):
        self.assertEqual(service_date("Hello everyone!\nSong list for our 31st-night service:\n1. A", TODAY),
                         date(2026, 12, 31))
        self.assertEqual(service_date("Song list\n1. A\nAt your service on Christmas day", TODAY), date(2026, 12, 20))

    def test_year_is_the_one_nearest_today(self):
        self.assertEqual(service_date("Jan 3 Song List", TODAY), date(2027, 1, 3))
        self.assertEqual(service_date("Nov 30th Song List", TODAY), date(2026, 11, 30))

    def test_without_a_date_the_coming_sunday_is_used(self):
        self.assertEqual(service_date("Christmas Carols Song List\n1. Hark", TODAY), date(2026, 12, 20))
        self.assertEqual(service_date("Song List", date(2026, 12, 20)), date(2026, 12, 20))

    def test_numbers_in_lyrics_or_song_numbers_are_not_dates(self):
        message = "Christmas Song List\n12/25 is coming\n1. Hark"
        self.assertEqual(service_date(message, TODAY), date(2026, 12, 20))
        self.assertEqual(service_date("Song List 1. Hark", TODAY), date(2026, 12, 20))

    def test_folder_name_format(self):
        self.assertEqual(service_folder_name("Sunday 20 December Song List", TODAY),
                         "12-20-2026 Sunday Service")


class Request:
    def __init__(self, action):
        self.action = action

    def execute(self):
        return self.action()


class FolderDrive:
    def __init__(self, existing=()):
        self.folders = list(existing)
        self.queries = []

    def files(self):
        return self

    def list(self, **kwargs):
        self.queries.append(kwargs["q"])
        return Request(lambda: {"files": [
            {"id": f["id"], "name": f["name"]} for f in self.folders
            if (f"name = '{f['name']}'" in kwargs["q"] or "name = " not in kwargs["q"])
            and f"'{f['parent']}' in parents" in kwargs["q"]
            and FOLDER_MIME in kwargs["q"] and "trashed = false" in kwargs["q"]
        ][:kwargs["pageSize"]]})

    def update(self, fileId, addParents, removeParents, **_):
        def apply():
            folder = next(f for f in self.folders if f["id"] == fileId)
            assert folder["parent"] == removeParents
            folder["parent"] = addParents
        return Request(apply)

    def path(self, folder_id):
        folder = next((f for f in self.folders if f["id"] == folder_id), None)
        return self.path(folder["parent"]) + "/" + folder["name"] if folder else folder_id

    def create(self, **kwargs):
        def apply():
            body = kwargs["body"]
            folder = {"id": "new_" + str(len(self.folders) + 1), "name": body["name"],
                      "parent": body["parents"][0], "mime": body["mimeType"]}
            self.folders.append(folder)
            return {"id": folder["id"]}
        return Request(apply)


class ServiceFolderTests(unittest.TestCase):
    def test_folder_names_say_which_service_it_is(self):
        for day, name in {date(2026, 12, 27): "12-27-2026 Sunday Service",
                          date(2026, 12, 25): "12-25-2026 Christmas Service",
                          date(2026, 12, 31): "12-31-2026 Thursday Service"}.items():
            self.assertEqual(folder_name(day), name)
            self.assertEqual(folder_date(name), day)
        for name in ("Templates", "Nov 30th Service", "13-40-2026 Sunday Service", "12-27-2026 photos"):
            self.assertIsNone(folder_date(name))

    def test_past_services_are_filed_by_year_and_nothing_else_moves(self):
        names = ("12-20-2026 Sunday Service", "01-05-2025 Sunday Service", "12-27-2026 Sunday Service", "Templates")
        drive = FolderDrive([{"id": name, "name": name, "parent": "root"} for name in names])
        publisher = GoogleSlidesPublisher(drive, None)
        self.assertEqual(publisher.move_past_services("root", date(2026, 12, 27)), list(names[:2]))
        self.assertEqual(publisher.move_past_services("root", date(2026, 12, 27)), [])
        self.assertEqual([drive.path(name) for name in names], [
            "root/Past Services/2026/12-20-2026 Sunday Service", "root/Past Services/2025/01-05-2025 Sunday Service",
            "root/12-27-2026 Sunday Service", "root/Templates"])
        # A late change goes to the filed folder; a coming service starts at the top.
        self.assertEqual(publisher.service_folder("root", date(2026, 12, 20), date(2026, 12, 27)), names[0])
        self.assertEqual(drive.path(publisher.service_folder("root", date(2027, 1, 3), date(2026, 12, 27))),
                         "root/01-03-2027 Sunday Service")

    def test_two_folders_for_one_service_are_left_alone(self):
        name = "12-20-2026 Sunday Service"
        drive = FolderDrive([{"id": "past", "name": "Past Services", "parent": "root"},
                             {"id": "year", "name": "2026", "parent": "past"},
                             {"id": "filed", "name": name, "parent": "year"},
                             {"id": "top", "name": name, "parent": "root"}])
        self.assertEqual(GoogleSlidesPublisher(drive, None).move_past_services("root", date(2026, 12, 27)), [])


class SubfolderTests(unittest.TestCase):
    def test_creates_the_folder_once_then_reuses_it(self):
        drive = FolderDrive()
        publisher = GoogleSlidesPublisher(drive, None)
        first = publisher.subfolder("output", "12-20-2026 Sunday Service")
        second = publisher.subfolder("output", "12-20-2026 Sunday Service")
        self.assertEqual(first, second)
        self.assertEqual(len(drive.folders), 1)
        self.assertEqual(drive.folders[0]["mime"], FOLDER_MIME)
        self.assertEqual(drive.folders[0]["parent"], "output")

    def test_reuses_a_folder_someone_made_by_hand(self):
        drive = FolderDrive([{"id": "manual", "name": "12-20-2026 Sunday Service", "parent": "output"}])
        self.assertEqual(GoogleSlidesPublisher(drive, None).subfolder("output", "12-20-2026 Sunday Service"),
                         "manual")

    def test_quotes_in_names_are_escaped_in_the_search(self):
        drive = FolderDrive()
        GoogleSlidesPublisher(drive, None).subfolder("output", "St. Mary's Service")
        self.assertIn("name = 'St. Mary\\'s Service'", drive.queries[0])


if __name__ == "__main__":
    unittest.main()
