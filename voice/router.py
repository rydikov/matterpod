"""Route text once, then validate model proposals against the scene that was sent."""
import asyncio
import re
import time
from collections import Counter, OrderedDict, deque

from .contracts import VoiceError
from .intent import (
    POWER_VERBS, Command, GigaEdgeCall, GigaEdgeResponse, IntentResult, ProposedAction, intent_from_actions,
    merge_actions, split_power_clause, target_command,
)
from .scope import LOCATION, ROOM_START, named, words

CATEGORIES = {"light": "light", "outlet": "socket", "switch": "socket"}
OUTCOMES = {"confirmed": "выполнено", "diagnostic": "предложено", "skipped": "пропущено",
            "unconfirmed": "нет подтверждения", "failed": "ошибка", "partial_failure": "выполнено частично"}
ORDINAL = re.compile(r"(перв|втор|трет)(?:ый|ой|ий|ую|его|ого|ая|ью)")
PRONOUNS = {"его", "ее", "этот", "эту"}
IMPLICIT_LIGHT = re.compile(r"^пусть\s*(.*?)\s*\b(?:станет|будет)\s+(темно|светло)(?:\s+(.+))?$")


def clean(value):
    # Names and transcripts are data. Only the scene renderer writes special tokens.
    return " ".join(re.sub(r"[<>\[\]|]", " ", value).split())


def scene_for(targets):
    lines, mapping = [], {}
    channels = Counter(t.device for t in targets if t.on_off)
    indices = Counter()
    for target in targets:
        category = CATEGORIES.get(target.domain)
        if category is None or not target.on_off:
            continue
        i = indices[category]
        indices[category] += 1
        mapping[f"{category}_{i}"] = target
        name = clean(target.device_name)
        if channels[target.device] > 1:
            name += " " + clean(target.endpoint_name)
        lines.append(f"<d_{category}>{i} {name} [{clean(target.room)}]<p_rw_on_off>")
    return "".join(line + "\n" for line in sorted(lines)), mapping


def command(target, on):
    return target_command(target, target.domain + (".turn_on" if on else ".turn_off"))


def room_labels(room, vocabulary):
    return (f"в {room}", f"во {room}", f"на {room}", f"в комнате {room}",
            *vocabulary["rooms"].get(room.casefold(), []))


def named_room(room, phrase, vocabulary):
    return any(named(label, phrase) for label in room_labels(room, vocabulary))


def object_targets(phrase, peers, vocabulary):
    return [t for t in peers if any(named(label, phrase) for label in (
        t.device_name, t.endpoint_name, f"{t.device_name} {t.endpoint_name}",
        *vocabulary["domains"].get(t.domain, []),
    ))]


def target_options(text, peers, vocabulary, source_room=None):
    target, *room = LOCATION.split(text, maxsplit=1)
    if room:
        peers = [t for t in peers if named_room(t.room, words(room[0]), vocabulary)]
    elif ROOM_START.match(target):
        # Also allow the room before the object, e.g. «погаси на кухне люстру».
        tokens = words(target)
        matches = []
        for label in dict.fromkeys(label for t in peers for label in room_labels(t.room, vocabulary)):
            length = len(words(label))
            if named(label, tokens[:length]):
                current = [t for t in peers if named_room(t.room, tokens[:length], vocabulary)]
                matches.extend(object_targets(tokens[length:], current, vocabulary))
        return list(dict.fromkeys(matches))
    elif source_room is not None:
        peers = [t for t in peers if t.room == source_room]
    return object_targets(words(target), peers, vocabulary)


def ordinal_index(tokens):
    if len(tokens) == 1 and (match := ORDINAL.fullmatch(tokens[0])):
        return ("перв", "втор", "трет").index(match[1])
    return None


def clarification(text, mapping, history):
    pending = history[-1]["pending"] if history else []
    index = ordinal_index([word for word in words(text) if word != "пожалуйста"])
    if not pending or index is None:
        return None
    if index >= len(pending):
        return ProposedAction(code="target_mismatch")
    selected = pending[index]
    if any(command(t, selected.intent.endswith("_on")) == selected for t in mapping.values()):
        return ProposedAction(command=selected)
    return ProposedAction(code="catalog_changed")


def decode_power_call(call, mapping):
    if not isinstance(call, dict) or call.get("name") != "set_device_parameter":
        return None, None, "unsupported"
    args = call.get("arguments")
    if not isinstance(args, dict) or set(args) != {"device_id", "parameter_name", "value"}:
        return None, None, "unsupported"
    on = args["value"]
    if args["parameter_name"] != "on_off" or type(on) is not bool:
        return None, None, "unsupported"
    target = mapping.get(args["device_id"]) if isinstance(args["device_id"], str) else None
    if target is None:
        return None, None, "unknown_endpoint"
    return target, on, None


def checked_call(call, mapping, clause, vocabulary, history, source_room=None):
    target, on, error = decode_power_call(call, mapping)
    if error:
        return ProposedAction(code=error)
    clause = " ".join(word for word in words(clause) if word != "пожалуйста")
    verb, target_text = split_power_clause(clause)
    power = POWER_VERBS.get(verb)
    previous = history[-1] if history else {}
    pending = previous.get("pending", [])
    peers = list(mapping.values())
    satellite = source_room is not None

    if power is None:
        implicit = IMPLICIT_LIGHT.fullmatch(clause)
        if implicit and not (implicit[1] and implicit[3]):
            room = words(implicit[1] or implicit[3] or "")
            power = implicit[2] == "светло"
        elif clause in {"сделай там потемнее", "сделай там посветлее"}:
            room = ["там"]
            power = clause.endswith("посветлее")
        else:
            return ProposedAction(code="target_mismatch")
        if room == ["там"]:
            peers = [t for t in peers if t.room in previous.get("rooms", [])]
        elif not room and source_room is not None:
            peers = [t for t in peers if t.room == source_room]
        else:
            peers = [t for t in peers if named_room(t.room, room, vocabulary)]
        options = [t for t in peers if t.domain == "light"]
    else:
        if on != power:
            return ProposedAction(code="target_mismatch")
        if "там" in words(target_text):
            peers = [t for t in peers if t.room in previous.get("rooms", [])]
            target_text = " ".join(token for token in words(target_text) if token != "там")
            source_room = None
        reference, *room = LOCATION.split(target_text, maxsplit=1)
        tokens = words(reference)
        index = ordinal_index(tokens)
        if index is not None or len(tokens) == 1 and tokens[0] in PRONOUNS:
            references = {(c.device, c.endpoint_id) for c in pending} or set(previous.get("targets", []))
            if index is not None:
                references = {(c.device, c.endpoint_id) for c in pending[index:index + 1]}
            options = [t for t in peers if (t.device, t.endpoint_id) in references
                       and (not room or named_room(t.room, words(room[0]), vocabulary))]
        else:
            options = target_options(target_text, peers, vocabulary, source_room)
            if not options and not satellite:
                # A model can propose several independently named channels in one fragment.
                items = re.split(r"\s+(?:вместе с|и)\s+", target_text)
                _, *shared_room = LOCATION.split(items[-1], maxsplit=1)
                for item in items:
                    options = target_options(item, peers, vocabulary, None if shared_room else source_room)
                    if shared_room and not LOCATION.search(item) and not ROOM_START.match(item):
                        options = [t for t in options if named_room(t.room, words(shared_room[0]), vocabulary)]
                    if target in options:
                        break

    if on != power or target not in options:
        return ProposedAction(code="target_mismatch")
    if len(options) > 1:
        return ProposedAction(code="ambiguous", candidates=[command(t, on) for t in options])
    return ProposedAction(command=command(target, on))


class IntentRouter:
    def __init__(self, hassil, matter, model):
        self.hassil, self.matter, self.model = hassil, matter, model
        self.sessions = OrderedDict()

    def remember(self, key, text, intent, execution=None):
        if key is None:
            return
        summary, targets = [], []
        pending: list[Command] = []
        rooms = set()
        for candidate in intent.candidates:
            if candidate in pending:
                continue
            pending.append(candidate)
            summary.append(f"Вариант {len(pending)}: {candidate.device_name or candidate.device}, "
                           f"{candidate.endpoint_name or ''}, {candidate.room}")
        execution_data = (execution.data or {}) if execution else {}
        steps = execution_data.get("actions", [])
        for index, action in enumerate(intent.actions):
            cmd = action.command
            state = action.outcome or (execution.status if execution else "diagnostic")
            if cmd:
                description = cmd.intent
                if cmd.intent.endswith("_on"):
                    description = "включить"
                elif cmd.intent.endswith("_off"):
                    description = "выключить"
                outcome = OUTCOMES.get(state, state)
                summary.append(f"{description} {cmd.device_name or ''} {cmd.endpoint_name or ''} {cmd.room}: {outcome}")
                detail = (steps[index].get("data") or {}) if steps else execution_data
                confirmed = {(row["device_id"], row["endpoint_id"])
                             for row in detail.get("results", []) if row["success"]}
                for known in action._room_targets or (cmd,):
                    if state in {"diagnostic", "confirmed"} or (known.device, known.endpoint_id) in confirmed:
                        targets.append((known.device, known.endpoint_id))
                        rooms.add(known.room)
            elif action.code:
                summary.append(action.code)
        entries = self.sessions.setdefault(key, deque(maxlen=5))
        if pending:
            rooms = {candidate.room for candidate in intent.candidates}
        entries.append(dict(text=clean(text), result=clean("; ".join(summary) or intent.status),
                            targets=targets, pending=pending, rooms=sorted(rooms)))
        self.sessions.move_to_end(key)
        if len(self.sessions) > 128:
            self.sessions.popitem(last=False)

    async def parse(self, text, key=None, source_room=None):
        start = time.perf_counter()
        if source_room is not None and self.matter and not await self.matter.refresh():
            return IntentResult(status="unknown", code="catalog_unavailable")
        snapshot = self.matter.recognizer if self.matter else self.hassil
        if source_room is not None and source_room not in snapshot.rooms:
            return IntentResult(status="unknown", code="room_not_found")
        result, parts = await asyncio.to_thread(snapshot.analyze, text, source_room)
        history = list(self.sessions.get(key, ()))
        if any(part.needs_model for part in parts):
            responses = []
            error = (self.model.error or "gigaedge_unavailable") if not self.model.ready else None
            if self.matter and (self.model.ready or history and history[-1]["pending"]):
                if not await self.matter.refresh(if_stale=True):
                    error = "catalog_unavailable"
                elif snapshot is not self.matter.recognizer:
                    snapshot = self.matter.recognizer
                    result, parts = await asyncio.to_thread(snapshot.analyze, text, source_room)
            elif self.model.ready:
                error = "catalog_unavailable"
            if any(part.needs_model for part in parts):
                proposed, model_used = await self._fallback(parts, snapshot, history, responses, error, source_room)
                result = intent_from_actions(merge_actions(parts, proposed), "gigaedge" if model_used else "hassil")
                result._snapshot = snapshot
                result._gigaedge_responses = responses
        result.parse_duration_ms = (time.perf_counter() - start) * 1000
        return result

    async def _generate(self, text, history, scene, mapping, responses, *, expected_calls=1, clause=None):
        response = GigaEdgeResponse(clause=clause, expected_calls=expected_calls)
        responses.append(response)
        calls = await self.model.generate(scene, clean(text), history)
        response.calls = []
        for call in calls:
            args = call.get("arguments") if isinstance(call, dict) else None
            device_id = args.get("device_id") if isinstance(args, dict) else None
            target = mapping.get(device_id) if isinstance(device_id, str) else None
            proposal = GigaEdgeCall(call=call)
            if target is not None:
                proposal.device_name = target.device_name
                proposal.endpoint_name = target.endpoint_name
                proposal.room = target.room
            response.calls.append(proposal)
        return response.calls

    async def _fallback(self, parts, snapshot, history, responses, error, source_room=None):
        scene, mapping = scene_for(snapshot.targets)
        resolved = [part.actions() for part in parts]
        unresolved = []
        for index, part in enumerate(parts):
            if not part.needs_model:
                continue
            selected = clarification(part.text, mapping, history)
            if selected is not None:
                resolved[index] = [ProposedAction(code=error) if error == "catalog_unavailable" else selected]
            else:
                unresolved.append((index, part))
        if not unresolved:
            return resolved, False
        if error:
            for index, _ in unresolved:
                resolved[index] = [ProposedAction(code=error)]
            return resolved, True

        deadline = asyncio.get_running_loop().time() + 35
        model_history = [{"text": turn["text"], "result": turn["result"]} for turn in history]

        async def generate(phrase, *, expected_calls=1, clause=None):
            try:
                async with asyncio.timeout_at(deadline):
                    calls = await self._generate(phrase, model_history, scene, mapping, responses,
                                                 expected_calls=expected_calls, clause=clause)
                return calls, None
            except TimeoutError:
                return [], "gigaedge_timeout"
            except VoiceError as exc:
                return [], exc.code

        count = len(unresolved)
        phrase = "; ".join(part.text for _, part in unresolved)
        calls, error = await generate(phrase, expected_calls=count)
        if count == 1 or error:
            for index, part in unresolved:
                resolved[index] = self._resolve_proposals(calls, part, mapping, history, error, source_room)
            return resolved, True

        # Keep an aligned, validated proposal. Retry only unresolved fragments.
        aligned = calls if len(calls) == count else [None] * count
        for (index, part), proposal in zip(unresolved, aligned, strict=True):
            if proposal is not None:
                action = self._decide(proposal, part, mapping, history, source_room)
                if action.command or action.candidates:
                    resolved[index] = [action]
                    continue
            retry, error = await generate(part.text, clause=part.text)
            resolved[index] = self._resolve_proposals(retry, part, mapping, history, error, source_room)
        return resolved, True

    def _resolve_proposals(self, proposals, part, mapping, history, error, source_room):
        return [self._decide(proposal, part, mapping, history, source_room) for proposal in proposals] or [
            ProposedAction(code=error or "unknown")
        ]

    def _decide(self, proposal, part, mapping, history, source_room):
        action = checked_call(proposal.call, mapping, part.text, self.matter.vocabulary, history, source_room)
        proposal.decision = action.code or "accepted"
        return action
