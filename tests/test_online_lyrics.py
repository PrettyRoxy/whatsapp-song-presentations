import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

from app.song_processing import online_lyrics

CHORUS = "Way maker, miracle worker\nPromise keeper"
HIT = {"id": 7, "trackName": "SINACH | WAY MAKER - OFFICIAL VIDEO", "artistName": "Sinach", "instrumental": False,
       "plainLyrics": f"You are here, moving in our midst\nI worship You\n\n{CHORUS}\n\n{CHORUS}\n\nLight in the dark"}


class FakeWeb:
    def __init__(self, gemini_guesses=None, fail=False):
        self.gemini_guesses = gemini_guesses or []
        self.fail = fail
        self.lrclib_queries = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        if "generativelanguage" in url:
            body = {"candidates": [{"content": {"parts": [{"text": json.dumps(self.gemini_guesses)}]}}]}
            return io.BytesIO(json.dumps(body).encode())
        if self.fail:
            raise URLError("offline")
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        self.lrclib_queries.append(query)
        hits = [HIT] if "way maker" in " ".join(query.values()).casefold() else []
        return io.BytesIO(json.dumps(hits).encode())


class OnlineLyricsTests(unittest.TestCase):
    def test_posted_title_finds_song_with_repeated_chorus_kept_once(self):
        web = FakeWeb()
        with patch.object(online_lyrics, "urlopen", web), patch.dict(os.environ, {}, clear=True):
            records = online_lyrics.find_online_lyrics(["3. Way Maker"])
        self.assertEqual(web.lrclib_queries, [{"q": "Way Maker"}])
        self.assertEqual(records[0]["title"], "Way Maker")
        self.assertTrue(records[0]["title_verified"])
        self.assertEqual(records[0]["slides"], [["You are here, moving in our midst", "I worship You"],
                                                ["Way maker, miracle worker", "Promise keeper"],
                                                ["Light in the dark"]])
        self.assertEqual(records[0]["chorus"], 1)  # "Way maker" was sung again: show it after every verse

    def test_lyric_excerpt_is_searched_by_the_song_name_gemini_suggests(self):
        web = FakeWeb([{"title": "Way Maker", "artist": "Sinach"}])
        with patch.object(online_lyrics, "urlopen", web), patch.dict(os.environ, {"GEMINI_API_KEY": "k"}):
            records = online_lyrics.find_online_lyrics(["You are here moving in our midst"])
        self.assertEqual(web.lrclib_queries[0], {"track_name": "Way Maker", "artist_name": "Sinach"})
        self.assertEqual(records[0]["id"], "online:lrclib:7")
        # The excerpt is not a title, so the track name cannot vouch for the song.
        self.assertFalse(records[0]["title_verified"])

    def test_song_naming_falls_back_to_the_other_model_and_leaves_room_for_thinking(self):
        web, asked = FakeWeb([{"title": "Way Maker", "artist": "Sinach"}]), []

        def busy(request, timeout=None):
            if "generativelanguage" in request.full_url:
                asked.append((request.full_url, json.loads(request.data)["generationConfig"]["maxOutputTokens"]))
                if len(asked) == 1:
                    raise URLError("high demand")
            return web(request, timeout)

        with patch.object(online_lyrics, "urlopen", busy), \
                patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GEMINI_MODEL": "small"}):
            self.assertEqual(len(online_lyrics.find_online_lyrics(["You are here moving in our midst"])), 1)
        self.assertIn(online_lyrics.NAMING_MODEL, asked[0][0])
        self.assertIn("/small:", asked[1][0])
        self.assertTrue(all(limit >= 4096 for _, limit in asked))

    def test_unreachable_database_raises_a_plain_error(self):
        with (patch.object(online_lyrics, "urlopen", FakeWeb(fail=True)), patch.dict(os.environ, {}, clear=True),
              self.assertRaisesRegex(ValueError, "lrclib.net")):
            online_lyrics.find_online_lyrics(["Way Maker"])


if __name__ == "__main__":
    unittest.main()
