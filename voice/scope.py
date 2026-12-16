"""Spoken room names shared by local matching and model validation."""

import re

ROOM_START = re.compile(r"^(в|во|на)\s+", re.I)
LOCATION = re.compile(r"\s+(?=(?:в|во|на)\s+)", re.I)


def words(text):
    return re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е"))


def named(label, phrase):
    # Require a complete label. Only allow case endings after a shared stem.
    def stem(word):
        return re.sub(r"^(\w{3,}?)(?:ого|ему|ую|ою|ею|ой|ая|ый|ий|[аяуюеыиь])$", r"\1", word)

    tokens = words(label)
    return bool(tokens) and len(tokens) == len(phrase) and all(
        name == spoken or stem(name) == stem(spoken) for name, spoken in zip(tokens, phrase)
    )


def unknown_room(text, room_names):
    _, _, target = text.casefold().partition(" ")
    target = target.strip(" ,.!?")
    if ROOM_START.match(target):
        tokens = words(target)
        return not any(named(label, tokens[:len(words(label))]) for label in room_names)
    _, *room = LOCATION.split(target, maxsplit=1)
    return bool(room) and not any(named(label, words(room[0])) for label in room_names)
