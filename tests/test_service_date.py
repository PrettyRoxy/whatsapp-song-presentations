import unittest
from datetime import date

from app.presentation_creation.google_slides import FOLDER_MIME, GoogleSlidesPublisher
from app.presentation_creation.service_date import service_date, service_folder_name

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
            {"id": f["id"]} for f in self.folders
            if f"name = '{f['name']}'" in kwargs["q"] and f"'{f['parent']}' in parents" in kwargs["q"]
            and FOLDER_MIME in kwargs["q"] and "trashed = false" in kwargs["q"]
        ][:1]})

    def create(self, **kwargs):
        def apply():
            body = kwargs["body"]
            folder = {"id": "new_" + str(len(self.folders) + 1), "name": body["name"],
                      "parent": body["parents"][0], "mime": body["mimeType"]}
            self.folders.append(folder)
            return {"id": folder["id"]}
        return Request(apply)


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
