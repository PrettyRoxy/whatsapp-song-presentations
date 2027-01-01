"""Persistent presentation revisions and conservative duplicate detection."""

import json
import sqlite3


def _identity(value):
    return " ".join(value.split()).casefold()


def _source(value):
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _content_key(value):
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return [_content_key(item) for item in value]
    if isinstance(value, dict):
        return {key: _content_key(item) for key, item in value.items()}
    return value


def _validate_content(content):
    if not isinstance(content, dict) or not isinstance(content.get("title"), str):
        raise ValueError("Presentation content must contain a string title")
    slides = content.get("slides")
    if not isinstance(slides, list) or not slides:
        raise ValueError("Presentation content must contain slides")
    for slide in slides:
        if not isinstance(slide, dict) or not isinstance(slide.get("section"), str):
            raise ValueError("Each slide must contain a string section")
        lines = slide.get("lines")
        if not isinstance(lines, list) or not lines or any(
            not isinstance(line, str) or not line.strip() for line in lines
        ):
            raise ValueError("Each slide must contain nonempty lyric lines")


def _validate_presentation(presentation):
    if not isinstance(presentation, dict) or any(
        not isinstance(presentation.get(key), str) or not presentation[key].strip()
        for key in ("id", "url")
    ):
        raise ValueError("Presentation reference must contain a nonempty id and url")


def deck_records(record):
    """One record per deck: a hymn list has a deck for each hymn, anything else has one."""
    records, first = [], 0
    for deck in record["presentation"].get("decks", []):
        last = first + deck["slides"]
        records.append({**record, "presentation": deck,
                        "content": {**record["content"], "slides": record["content"]["slides"][first:last]}})
        first = last
    return records or [record]


class PresentationHistory:
    def __init__(self, path):
        self._connection = sqlite3.connect(path)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS presentation_history (
                    set_key TEXT NOT NULL,
                    set_name TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    content TEXT NOT NULL,
                    presentation TEXT NOT NULL,
                    PRIMARY KEY (set_key, version)
                )"""
            )

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self._connection.close()

    @staticmethod
    def _record(row):
        try:
            content = json.loads(row["content"])
            presentation = json.loads(row["presentation"])
            _validate_content(content)
            _validate_presentation(presentation)
        except (ValueError, TypeError):
            raise ValueError(
                f"Corrupt presentation history JSON at revision {row['version']}"
            ) from None
        return {
            "set_name": row["set_name"],
            "version": row["version"],
            "message": row["message"],
            "content": content,
            "presentation": presentation,
        }

    def _records(self, set_name):
        rows = self._connection.execute(
            "SELECT * FROM presentation_history WHERE set_key = ? ORDER BY version DESC",
            (_identity(set_name),),
        )
        for row in rows:
            yield self._record(row)

    def lookup(self, set_name):
        return next(self._records(set_name), None)

    def find_set(self, belongs):
        """Name of the most recently saved set for which belongs(set_name, presentation, message)."""
        for row in self._connection.execute(
                "SELECT set_name, presentation, message FROM presentation_history ORDER BY rowid DESC"):
            try:
                if belongs(row["set_name"], json.loads(row["presentation"]), row["message"]):
                    return row["set_name"]
            except (ValueError, TypeError):
                continue  # A damaged record of another set must not stop this one.
        return None

    def older_records(self, set_name, version):
        """Every revision of the set before this version."""
        return [record for record in self._records(set_name) if record["version"] < version]

    def latest_records(self, limit=50):
        """Latest revision of each of the most recently saved song sets."""
        rows = self._connection.execute(
            """SELECT * FROM presentation_history AS p
               WHERE version = (SELECT MAX(version) FROM presentation_history WHERE set_key = p.set_key)
               ORDER BY rowid DESC LIMIT ?""",
            (limit,),
        )
        return [self._record(row) for row in rows]

    def find_source(self, set_name, message):
        source = _source(message)
        for record in self._records(set_name):
            if _source(record["message"]) == source:
                return record
        return None

    def find_content(self, set_name, content):
        _validate_content(content)
        key = _content_key(content)
        for record in self._records(set_name):
            if _content_key(record["content"]) == key:
                return record
        return None

    def record(self, set_name, message, content, presentation):
        _validate_content(content)
        _validate_presentation(presentation)
        content_json = json.dumps(content, ensure_ascii=False, allow_nan=False)
        presentation_json = json.dumps(presentation, ensure_ascii=False, allow_nan=False)
        key = _identity(set_name)
        # Reserve the writer before selecting the version, including across processes.
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            latest = self.lookup(set_name)
            version = latest["version"] + 1 if latest else 1
            self._connection.execute(
                "INSERT INTO presentation_history VALUES (?, ?, ?, ?, ?, ?)",
                (key, set_name, version, message, content_json, presentation_json),
            )
        return {
            "set_name": set_name,
            "version": version,
            "message": message,
            "content": json.loads(content_json),
            "presentation": json.loads(presentation_json),
        }
