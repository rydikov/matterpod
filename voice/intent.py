"""Resolve local Hassil matches against a single immutable catalog snapshot."""

import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

import yaml
from hassil import Intents, recognize_all
from hassil.intents import TextSlotList
from pydantic import BaseModel, Field, JsonValue, PrivateAttr

INTENTS_DIR = Path(__file__).with_name("intents")
POWER_INTENTS = {f"{domain}.turn_{action}" for domain in ("light", "outlet", "switch") for action in ("on", "off")}
ROOM_INTENTS = {"light.room_on", "light.room_off"}


class Command(BaseModel):
    intent: str
    device: str | None
    room: str
    parameters: dict[str, int | str]
    endpoint_id: int | None = None
    device_name: str | None = None
    endpoint_name: str | None = None


class ProposedAction(BaseModel):
    command: Command | None = None
    candidates: list[Command] = Field(default_factory=list)
    code: str | None = None
    outcome: str | None = None


class GigaEdgeCall(BaseModel):
    call: JsonValue
    device_name: str | None = None
    endpoint_name: str | None = None
    room: str | None = None
    decision: str | None = None


class GigaEdgeResponse(BaseModel):
    clause: str | None = None
    expected_calls: int
    calls: list[GigaEdgeCall] | None = None


class IntentResult(BaseModel):
    _snapshot: object = PrivateAttr(default=None)
    _gigaedge_responses: list[GigaEdgeResponse] = PrivateAttr(default_factory=list)
    handler: Literal["hassil", "gigaedge"] = "hassil"
    parse_duration_ms: float = 0
    actions: list[ProposedAction] = Field(default_factory=list)
    code: str | None = None
    status: Literal["matched", "unknown", "ambiguous", "unsupported"]
    command: Command | None = None
    candidates: list[Command] = Field(default_factory=list)


@dataclass(frozen=True)
class Target:
    device: str
    domain: str
    room: str
    aliases: tuple[str, ...]
    endpoint_id: int | None = None
    device_name: str | None = None
    endpoint_name: str | None = None
    on_off: bool = False


class IntentRecognizer:
    def __init__(self, directory: Path = INTENTS_DIR, *, targets=None, rooms=None, vocabulary=None):
        self.live = targets is not None
        if not self.live:
            catalog = yaml.safe_load((directory / "catalog.yaml").read_text(encoding="utf-8"))
            rooms = catalog["rooms"]
            targets = [Target(key, item["domain"], item["room"], tuple(item["aliases"]))
                       for key, item in catalog["devices"].items()]
        self.targets = targets
        grammar = yaml.safe_load((directory / "ru.yaml").read_text(encoding="utf-8"))
        self.grammar = Intents.from_dict(grammar)
        slots = self.grammar.slot_lists
        slots["room"] = TextSlotList.from_tuples(
            ((phrase, room) for room, phrases in rooms.items() for phrase in phrases), allow_template=False)
        aliases = {name.partition(".")[0]: set() for name in grammar["intents"]}
        for domain, names in (vocabulary or {}).items():
            aliases.setdefault(domain, set()).update(names)
        for target in targets:
            if target.room not in rooms:
                raise ValueError(f"Unknown room: {target.room}")
            aliases.setdefault(target.domain, set()).update(target.aliases)
        for domain, names in aliases.items():
            slots[domain] = TextSlotList.from_strings(sorted(names), allow_template=False)
        self.lock = Lock()

    def recognize(self, text: str) -> IntentResult:
        if not text.strip() or len(text) > 512 or re.search(r"[-−+]\s*\d|\d[.,]\d", text):
            return IntentResult(status="unknown")
        text = re.sub(r"(?<=\d)\s*%", " процентов", text)
        commands = {}
        unsupported = False
        with self.lock:
            for match in recognize_all(text, self.grammar):
                name = match.intent.name
                domain = name.partition(".")[0]
                slots = {key: entity.value for key, entity in match.entities.items()}
                alias = slots.pop("alias", None)
                room = slots.pop("room", None)
                if self.live and name not in POWER_INTENTS | ROOM_INTENTS:
                    unsupported = True
                    continue
                for target in self.targets:
                    if target.domain != domain or (room is not None and target.room != room):
                        continue
                    if alias is not None and alias not in target.aliases:
                        continue
                    if self.live and not target.on_off:
                        unsupported = True
                        continue
                    if name in ROOM_INTENTS:
                        cmd = Command(intent=name, device=None, room=room, parameters={})
                    else:
                        cmd = Command(intent=name, device=target.device, room=target.room, parameters=slots,
                                      endpoint_id=target.endpoint_id, device_name=target.device_name,
                                      endpoint_name=target.endpoint_name)
                    commands[(name, cmd.device, cmd.endpoint_id, cmd.room, tuple(sorted(slots.items())))] = cmd
        candidates = list(commands.values())
        if len(candidates) == 1:
            return IntentResult(status="matched", command=candidates[0])
        if candidates:
            return IntentResult(status="ambiguous", candidates=candidates)
        return IntentResult(status="unsupported" if unsupported else "unknown")
