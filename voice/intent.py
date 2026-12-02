"""Resolve Russian sentence matches against a local catalog of logical targets."""

import re
from pathlib import Path
from threading import Lock
from typing import Literal

import yaml
from hassil import Intents, recognize_all
from pydantic import BaseModel, Field


class Command(BaseModel):
    intent: str
    device: str
    room: str
    parameters: dict[str, int | str]


class IntentResult(BaseModel):
    status: Literal["matched", "unknown", "ambiguous"]
    command: Command | None = None
    candidates: list[Command] = Field(default_factory=list)


class IntentRecognizer:
    def __init__(self, directory: Path = Path(__file__).with_name("intents")):
        catalog = yaml.safe_load((directory / "catalog.yaml").read_text(encoding="utf-8"))
        grammar = yaml.safe_load((directory / "ru.yaml").read_text(encoding="utf-8"))
        self.devices = catalog["devices"]
        room_slots = []
        for room, phrases in catalog["rooms"].items():
            room_slots.extend({"in": phrase, "out": room} for phrase in phrases)
        grammar["lists"]["room"] = {"values": room_slots}
        # Keep slots for supported domains even if this home has no such devices.
        aliases = {name.partition(".")[0]: set() for name in grammar["intents"]}
        for device in self.devices.values():
            if device["room"] not in catalog["rooms"]:
                raise ValueError(f"Unknown room: {device['room']}")
            aliases.setdefault(device["domain"], set()).update(device["aliases"])
        for domain, names in aliases.items():
            grammar["lists"][domain] = {"values": [{"in": name, "out": name} for name in sorted(names)]}
        self.grammar = Intents.from_dict(grammar)
        # Hassil lazily initializes expression and number-word caches.
        self.lock = Lock()

    def recognize(self, text: str) -> IntentResult:
        if not text.strip() or len(text) > 512:
            return IntentResult(status="unknown")
        # Preserve minus/decimal semantics rather than turning an invalid
        # number into a valid command when punctuation is normalized.
        if re.search(r"[-−+]\s*\d|\d[.,]\d", text):
            return IntentResult(status="unknown")
        text = re.sub(r"(?<=\d)\s*%", " процентов", text)
        commands = {}
        with self.lock:
            for match in recognize_all(text, self.grammar):
                name = match.intent.name
                domain = name.partition(".")[0]
                slots = {key: entity.value for key, entity in match.entities.items()}
                alias = slots.pop("alias", None)
                room = slots.pop("room", None)
                for key, device in self.devices.items():
                    if device["domain"] != domain or (room is not None and device["room"] != room):
                        continue
                    if alias is not None and alias not in device["aliases"]:
                        continue
                    command = Command(intent=name, device=key, room=device["room"], parameters=slots)
                    commands[(name, key, tuple(sorted(slots.items())))] = command
        candidates = list(commands.values())
        if len(candidates) == 1:
            return IntentResult(status="matched", command=candidates[0])
        if candidates:
            return IntentResult(status="ambiguous", candidates=candidates)
        return IntentResult(status="unknown")
