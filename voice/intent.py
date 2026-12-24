"""Resolve local Hassil matches against a single immutable catalog snapshot."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Literal

import yaml
from hassil import Intents, recognize_all
from hassil.intents import TextSlotList
from hassil.util import normalize_text
from pydantic import BaseModel, Field, JsonValue, PrivateAttr

from .scope import ROOM_START, unknown_room

INTENTS_DIR = Path(__file__).with_name("intents")
POWER_DOMAINS = {"light", "outlet", "switch"}
POWER_INTENTS = {f"{domain}.turn_{action}" for domain in POWER_DOMAINS for action in ("on", "off")}
ROOM_INTENTS = {"light.room_on", "light.room_off"}
GROUP_DOMAINS = {
    "light.all_on": {"light"},
    "light.all_off": {"light"},
    "power.all_on": POWER_DOMAINS,
    "power.all_off": POWER_DOMAINS,
}
POWER_VERBS = {
    "включи": True, "включить": True, "зажги": True,
    "выключи": False, "выключить": False, "погаси": False,
}
POWER_WORD = re.compile(r"\b(?:" + "|".join(POWER_VERBS) + r")\b", re.I)
COMMAND_VERB = (
    r"(?:не\s+)?(?:"
    + "|".join(POWER_VERBS)
    + r"|открой|закрой|приоткрой|раздвинь|зад[её]рни|поставь|установи|выставь|задай|сделай|переключи)\b"
)
COMMAND_START = re.compile("^" + COMMAND_VERB, re.I)
FOR_NOW = re.compile(rf"\bпока\s+что\s+({COMMAND_VERB})|\b({COMMAND_VERB})\s+пока\s+что\b(?![-‑])", re.I)
SEPARATORS = (
    r"\s*;\s*|\s*\.\s+(?=\w)|(?:\s*,\s*|\s+)(?:(?:и|а)\s+)?(?:затем|потом)\s+"
    r"|(?:\s*,\s*|\s+)и\s+|\s*,\s*"
)
SEPARATOR = re.compile(f"({SEPARATORS})", re.I)
SATELLITE_SEPARATOR = re.compile(rf"(\s+вместе\s+с\s+|{SEPARATORS})", re.I)
LIGHT_ROOM = re.compile(r"^(?:весь свет|свет|освещение)\s+(.+)$", re.I)
CONDITION = re.compile(r"\b(?:если|когда|пока|как только|при условии)\b", re.I)
QUALIFIER = re.compile(r"\b(?:кроме|за исключением|не|только|без|или)\b", re.I)
NEGATED_POWER = re.compile(r"^не\s+(?:включ\w*|выключ\w*|заж\w*|погас\w*|гаси)\b", re.I)
GROUP_EXCLUSION = re.compile(
    r"\b(?:(?:но\s+|только\s+)?не\s+(?:трогай(?:те)?|меняй(?:те)?|включ\w*|выключ\w*|гаси(?:те)?|заж\w*|погас\w*)"
    r"|(?:но\s+|а\s+)?оставь(?:те)?|(?:только|но|а)\s+не|кроме|за\s+исключением)\b", re.I,
)
GROUP_MODIFIERS = re.compile(r"\b(?:вообще|просто|прямо)\b", re.I)
GROUP_START = re.compile(r"^(?:вс[её]|весь)\b", re.I)


def split_power_clause(text: str) -> tuple[str, str]:
    verb, _, target = text.partition(" ")
    if not COMMAND_START.match(text):
        matches = list(POWER_WORD.finditer(text))
        if len(matches) == 1:
            match, = matches
            target = f"{text[:match.start()].strip()} {text[match.end():].strip()}".strip()
            if target:
                return match[0], target
    return verb, target


class Command(BaseModel):
    intent: str
    device: str | None
    room: str
    parameters: dict[str, int | str]
    endpoint_id: int | None = None
    device_name: str | None = None
    endpoint_name: str | None = None


class ProposedAction(BaseModel):
    _group: object | None = PrivateAttr(default=None)
    _room_targets: tuple[Command, ...] = PrivateAttr(default=())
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
    text: str | None = None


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


def intent_from_actions(actions: list[ProposedAction], handler: Literal["hassil", "gigaedge"] = "hassil") -> IntentResult:
    commands = [action.command for action in actions if action.command]
    candidates = [candidate for action in actions for candidate in action.candidates]
    codes = {action.code for action in actions}
    status = ("matched" if commands else "ambiguous" if candidates else
              "unsupported" if codes and codes <= {"unsupported", "group_restricted"} else "unknown")
    return IntentResult(
        status=status, handler=handler, actions=actions, candidates=candidates,
        command=commands[0] if len(actions) == len(commands) == 1 else None,
        code=next((action.code for action in actions if action.code), None) if not commands else None,
    )


@dataclass(frozen=True)
class CommandPart:
    text: str
    result: IntentResult
    group: int = 0

    @property
    def needs_model(self):
        return self.result.status == "unknown" and self.result.code is None

    def actions(self):
        plan = self.result
        return plan.actions or [
            ProposedAction(command=plan.command, candidates=plan.candidates, code=plan.code or plan.status)
        ]


def merge_actions(parts: list[CommandPart], actions: Iterable[list[ProposedAction]]) -> list[ProposedAction]:
    seen = set()
    merged = []
    for part, steps in zip(parts, actions, strict=True):
        for step in steps:
            if step.command:
                cmd = step.command
                key = (part.group, cmd.intent, cmd.device, cmd.endpoint_id, cmd.room, tuple(sorted(cmd.parameters.items())))
                if key in seen:
                    continue
                seen.add(key)
            merged.append(step)
    return merged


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


def target_command(target: Target, name: str, parameters=None) -> Command:
    return Command(
        intent=name, device=target.device, room=target.room, parameters=parameters or {},
        endpoint_id=target.endpoint_id, device_name=target.device_name, endpoint_name=target.endpoint_name,
    )


class IntentRecognizer:
    def __init__(self, directory: Path = INTENTS_DIR, *, targets=None, rooms=None, vocabulary=None):
        self.live = targets is not None
        if not self.live:
            catalog = yaml.safe_load((directory / "catalog.yaml").read_text(encoding="utf-8"))
            rooms = catalog["rooms"]
            targets = [Target(key, item["domain"], item["room"], tuple(item["aliases"]))
                       for key, item in catalog["devices"].items()]
        self.targets = targets
        self.rooms = frozenset(rooms)
        self.room_names = {}
        for room, phrases in rooms.items():
            for phrase in phrases:
                self.room_names.setdefault(normalize_text(phrase).casefold(), set()).add(room)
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

    def recognize(self, text: str, source_room: str | None = None) -> IntentResult:
        return self.analyze(text, source_room)[0]

    def analyze(self, text: str, source_room: str | None = None) -> tuple[IntentResult, list[CommandPart]]:
        result, parts = self._analyze(text, source_room)
        result._snapshot = self
        return result, parts

    def _analyze(self, text: str, source_room: str | None) -> tuple[IntentResult, list[CommandPart]]:
        if not text.strip() or len(text) > 512 or re.search(r"[-−+]\s*\d|\d[.,]\d", text):
            return IntentResult(status="unknown"), []
        text = re.sub(r"(?<=\d)\s*%", " процентов", text)
        result = self._recognize(text, source_room=source_room)
        if result.status != "unknown" or result.code:
            return result, []
        text, substitutions = FOR_NOW.subn(r"\1\2", text)
        if CONDITION.search(text):
            return IntentResult(status="unsupported"), []
        if substitutions:
            result = self._recognize(text, source_room=source_room)
            if result.status != "unknown" or result.code:
                return result, []

        separator = SATELLITE_SEPARATOR if source_room else SEPARATOR
        chunks = separator.split(re.sub(r"\bпожалуйста\b", "", text, flags=re.I))
        groups: list[list[str]] = []
        for index in range(0, len(chunks), 2):
            phrase = normalize_text(chunks[index]).strip(" ,.!?")
            if not phrase:
                continue
            separator = chunks[index - 1].strip().casefold() if index else ""
            verb, target = split_power_clause(phrase)
            boundary = (COMMAND_START.match(phrase) or verb.casefold() in POWER_VERBS
                        or separator in {";", "."} or separator.endswith(("затем", "потом")))
            if separator == "," and verb.casefold() in POWER_VERBS and not target:
                boundary = False
            restricted = GROUP_EXCLUSION.match(phrase) or QUALIFIER.match(phrase)
            if not groups or (boundary and not restricted):
                groups.append([phrase])
            else:
                # A device name can contain "и". Keep the original delimiter for exact matching.
                groups[-1].extend((chunks[index - 1], phrase))
        if not groups or sum(map(len, groups)) < 2:
            phrase = groups[0][0] if groups else normalize_text(text)
            if NEGATED_POWER.match(phrase):
                return result, []
            target = GROUP_MODIFIERS.sub("", split_power_clause(phrase)[1]).strip()
            if GROUP_EXCLUSION.search(phrase) or QUALIFIER.search(phrase) or GROUP_START.match(target):
                part, = self._group_parts([phrase], source_room)
                return intent_from_actions(part.actions()), [part]
            part = self._part(phrase if source_room else text, result, source_room)
            return part.result, [part]

        parts = [
            replace(part, group=index)
            for index, group in enumerate(groups)
            for part in self._group_parts(group, source_room)
        ]
        return intent_from_actions(merge_actions(parts, (part.actions() for part in parts))), parts

    def _part(self, text: str, result: IntentResult, source_room: str | None) -> CommandPart:
        if result.status == "unknown" and result.code is None:
            shortened = GROUP_MODIFIERS.sub("", text)
            if shortened != text:
                scope = self._recognize(normalize_text(shortened).strip(" ,.!?"), groups_only=True, source_room=source_room)
                if scope.status != "unknown" or scope.code:
                    return CommandPart(text, scope)
            if source_room:
                verb, target = split_power_clause(normalize_text(text).strip(" ,.!?"))
                room_text = f"{verb} {target}" if verb.casefold() in POWER_VERBS else text
                if unknown_room(room_text, self.room_names):
                    return CommandPart(text, IntentResult(status="unknown", code="room_not_found"))
        return CommandPart(text, result)

    def _group_parts(self, group: list[str], source_room: str | None) -> list[CommandPart]:
        first, *rest = group[::2]
        joined = normalize_text("".join(group))
        if NEGATED_POWER.match(joined):
            return [CommandPart(joined, IntentResult(status="unsupported"))]
        result = self._recognize(joined, expand_room=True, source_room=source_room)
        if result.status == "unknown" and result.code is None:
            if exclusion := GROUP_EXCLUSION.search(joined):
                prefix = joined[:exclusion.start()].strip(" ,.;—–-")
                prefix = normalize_text(GROUP_MODIFIERS.sub("", prefix)).strip()
                scope = self._recognize(prefix, expand_room=True, groups_only=True, source_room=source_room)
                if source_room and scope.code == "clarification_required":
                    return [CommandPart(joined, scope)]
                name = joined[exclusion.end():].strip(" ,.!?")
                excluded = self._recognize(f"включи {name}").command
                if (scope.actions and all(action._group is not None for action in scope.actions)
                        and excluded is not None and excluded.device is not None):
                    key = (excluded.device, excluded.endpoint_id)
                    actions = [action for action in scope.actions
                               if (action.command.device, action.command.endpoint_id) != key]
                    return [CommandPart(joined, intent_from_actions(actions) if actions else
                                        IntentResult(status="unknown", code="no_matching_endpoints"))]
                return [CommandPart(joined, IntentResult(status="unsupported", code="group_restricted"))]
            if QUALIFIER.search(joined):
                return [CommandPart(joined, IntentResult(status="unsupported", code="group_restricted"))]
        verb, target = split_power_clause(first)
        on = POWER_VERBS.get(verb.casefold())
        if not rest and result.status == "unknown" and result.code is None:
            part = self._part(joined, result, source_room)
            if part.needs_model and GROUP_START.match(GROUP_MODIFIERS.sub("", target).strip()):
                return [CommandPart(joined, IntentResult(status="unsupported", code="group_restricted"))]
            return [part]
        if result.status != "unknown" or result.code or not rest or on is None:
            return [self._part(joined, result, source_room)]

        room = LIGHT_ROOM.fullmatch(target)
        parts = []
        rooms = self._room_list(room[1], rest) if room else []
        if len(rooms) > 1:
            rest = rest[len(rooms) - 1:]
            seen = set()
            for name in rooms:
                phrase = f"{verb} свет {name}"
                candidates = self.room_names.get(name.casefold(), set())
                if not candidates:
                    result = IntentResult(status="unknown", code="room_not_found")
                elif len(candidates) > 1:
                    result = IntentResult(status="ambiguous", code="ambiguous",
                                          candidates=self._power_commands(on, {"light"}, candidates))
                else:
                    room_name, = candidates
                    if room_name in seen:
                        continue
                    seen.add(room_name)
                    result = self._power_group(on, {"light"}, candidates)
                parts.append(CommandPart(phrase, result))
        else:
            first_part = self._part(first, self._recognize(first, expand_room=True, source_room=source_room), source_room)
            if not source_room and any(action._group is not None for action in first_part.result.actions):
                return [CommandPart(joined, IntentResult(status="unsupported", code="group_restricted"))]
            parts.append(first_part)
        for target in rest:
            phrase = f"{verb} {target}"
            if target.casefold().startswith("не "):
                result = IntentResult(status="unsupported")
            else:
                result = self._recognize(phrase, expand_room=True, source_room=source_room)
            parts.append(self._part(phrase, result, source_room))
        return parts

    def _room_list(self, first: str, rest: list[str]) -> list[str]:
        rooms = [first]
        for phrase in rest:
            if light := LIGHT_ROOM.fullmatch(phrase):
                phrase = light[1]
            if phrase.casefold() not in self.room_names and not ROOM_START.match(phrase):
                prefix = ROOM_START.match(rooms[-1])
                if not prefix or (f"{prefix[1]} {phrase}").casefold() not in self.room_names:
                    break
                phrase = f"{prefix[1]} {phrase}"
            rooms.append(phrase)
        return rooms

    def _power_commands(self, on: bool, domains: set[str], rooms: set[str] | None) -> list[Command]:
        action = "turn_on" if on else "turn_off"
        commands = {
            (target.device, target.endpoint_id): target_command(target, f"{target.domain}.{action}")
            for target in self.targets
            if target.domain in domains and (target.on_off or not self.live) and (rooms is None or target.room in rooms)
        }
        return list(commands.values())

    def _power_group(self, on: bool, domains: set[str], rooms: set[str] | None = None,
                     *, room_command: Command | None = None) -> IntentResult:
        commands = self._power_commands(on, domains, rooms)
        if not commands:
            return IntentResult(status="unknown", code="no_matching_endpoints")
        if room_command is not None:
            action = ProposedAction(command=room_command)
            action._room_targets = tuple(commands)
            actions = [action]
        else:
            actions = [ProposedAction(command=command) for command in commands]
        group = object()
        for action in actions:
            action._group = group
        return intent_from_actions(actions)

    def _recognize(self, text: str, *, expand_room: bool = False, groups_only: bool = False,
                   source_room: str | None = None) -> IntentResult:
        commands = {}
        unsupported = False
        with self.lock:
            for match in recognize_all(text, self.grammar):
                name = match.intent.name
                slots = {key: entity.value for key, entity in match.entities.items()}
                if name in GROUP_DOMAINS:
                    if source_room and "whole_home" not in slots:
                        if name.startswith("power."):
                            return IntentResult(status="unknown", code="clarification_required")
                        return self._power_group(name.endswith("_on"), GROUP_DOMAINS[name], {source_room})
                    return self._power_group(name.endswith("_on"), GROUP_DOMAINS[name])
                alias = slots.pop("alias", None)
                room = slots.pop("room", None) or source_room
                if source_room and name in {"light.turn_on", "light.turn_off"} and alias in {"свет", "освещение", "лампы"}:
                    name = "light.room_on" if name.endswith("_on") else "light.room_off"
                if name in ROOM_INTENTS:
                    commands[(name, None, None, room, ())] = Command(intent=name, device=None, room=room, parameters={})
                    continue
                if groups_only:
                    continue
                domain = name.partition(".")[0]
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
                    cmd = target_command(target, name, slots)
                    commands[(name, cmd.device, cmd.endpoint_id, cmd.room, tuple(sorted(slots.items())))] = cmd
        candidates = list(commands.values())
        if len(candidates) == 1:
            cmd = candidates[0]
            if cmd.intent in ROOM_INTENTS:
                return self._power_group(cmd.intent.endswith("_on"), {"light"}, {cmd.room},
                                         room_command=None if expand_room else cmd)
            return intent_from_actions([ProposedAction(command=cmd)])
        if candidates:
            return IntentResult(status="ambiguous", candidates=candidates)
        return IntentResult(status="unsupported" if unsupported else "unknown")
