"""Read the written rules in config/. A mistake in a file names the rule at fault."""

import tomllib
from functools import lru_cache
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "config"
SLIDE_RULES = {
    "largest_text": int, "smallest_text": int, "crowded_slide_rows": int,
    "skip_messages_without_songs": bool, "trash_unedited_old_decks": bool,
}
_KINDS = {str: "text", int: "a whole number", bool: "true or false"}


def read_rules(path, kinds):
    """The file's rules; every name in kinds must be there, with the right type."""
    path = Path(path)
    try:
        rules = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"Cannot read the rules in {path.name}: {error}") from None
    if set(rules) != set(kinds):
        raise ValueError(f"{path.name}: missing or unknown rule(s): {', '.join(sorted(set(rules) ^ set(kinds)))}")
    for name, kind in kinds.items():
        if type(rules[name]) is not kind:
            raise ValueError(f"{path.name}: {name} must be {_KINDS[kind]}")
        if kind is int and rules[name] < 1:
            raise ValueError(f"{path.name}: {name} must be at least 1")
    return rules


def load_slide_rules(path=CONFIG / "slide_rules.toml"):
    rules = read_rules(path, SLIDE_RULES)
    if rules["smallest_text"] > rules["largest_text"]:
        raise ValueError(f"{Path(path).name}: smallest_text must not be larger than largest_text")
    return rules


@lru_cache(maxsize=1)
def slide_rules():
    return load_slide_rules()
