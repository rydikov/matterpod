"""Route text once, then validate model proposals against the scene that was sent."""
import asyncio
import re
import time
from collections import Counter, OrderedDict, deque

from .contracts import VoiceError
from .intent import (
    Command, GigaEdgeCall, GigaEdgeResponse, IntentResult, ProposedAction, intent_from_actions,
    merge_actions, target_command,
)
from .scope import named, words

CATEGORIES = {"light": "light", "outlet": "socket", "switch": "socket"}
OUTCOMES = {"confirmed": "выполнено", "diagnostic": "предложено", "skipped": "пропущено",
            "unconfirmed": "нет подтверждения", "failed": "ошибка", "partial_failure": "выполнено частично"}
ORDINAL = re.compile(r"(перв|втор|трет)(?:ый|ой|ий|ую|его|ого|ая|ью)")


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


def mentioned_rooms(text, rooms, vocabulary):
    tokens = words(text)
    starts = [index for index, token in enumerate(tokens) if token in {"в", "во", "на"}]
    mentioned = set()
    for room in rooms:
        for label in room_labels(room, vocabulary):
            length = len(words(label))
            if any(named(label, tokens[index:index + length]) for index in starts):
                mentioned.add(room)
                break
    return mentioned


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


class IntentRouter:
    def __init__(self, hassil, matter, model):
        self.hassil, self.matter, self.model = hassil, matter, model
        self.sessions = OrderedDict()

    def remember(self, key, text, intent, execution=None):
        if key is None:
            return
        summary = []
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
                        rooms.add(known.room)
            elif action.code:
                summary.append(action.code)
        entries = self.sessions.setdefault(key, deque(maxlen=5))
        if pending:
            rooms = {candidate.room for candidate in intent.candidates}
        entries.append(dict(text=clean(text), result=clean("; ".join(summary) or intent.status),
                            pending=pending, rooms=sorted(rooms)))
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
        generation = await self.model.generate(scene, clean(text), history)
        response.text = generation.text
        response.calls = []
        for call in generation.calls:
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
        previous_rooms = history[-1]["rooms"] if history else ()
        for index, part in enumerate(parts):
            if not part.needs_model:
                continue
            selected = clarification(part.text, mapping, history)
            if selected is not None:
                resolved[index] = [ProposedAction(code=error) if error == "catalog_unavailable" else selected]
            else:
                rooms = None
                if source_room is not None and not error:
                    rooms = mentioned_rooms(part.text, snapshot.rooms, self.matter.vocabulary)
                    if not rooms:
                        rooms = {source_room, *previous_rooms}
                unresolved.append((index, part, rooms))
        if not unresolved:
            return resolved, False
        if error:
            for index, _, _ in unresolved:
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
        phrase = "; ".join(part.text for _, part, _ in unresolved)
        calls, error = await generate(phrase, expected_calls=count)
        if count == 1 or error:
            for index, _, rooms in unresolved:
                resolved[index] = self._resolve_proposals(calls, mapping, rooms, error)
            return resolved, True

        # Keep an aligned, validated proposal. Retry only unresolved fragments.
        aligned = calls if len(calls) == count else [None] * count
        for (index, part, rooms), proposal in zip(unresolved, aligned, strict=True):
            if proposal is not None:
                action = self._decide(proposal, mapping, rooms)
                if action.command:
                    resolved[index] = [action]
                    continue
            retry, error = await generate(part.text, clause=part.text)
            resolved[index] = self._resolve_proposals(retry, mapping, rooms, error)
        return resolved, True

    def _resolve_proposals(self, proposals, mapping, rooms, error):
        return [self._decide(proposal, mapping, rooms) for proposal in proposals] or [
            ProposedAction(code=error or "unknown")
        ]

    @staticmethod
    def _decide(proposal, mapping, rooms):
        target, on, error = decode_power_call(proposal.call, mapping)
        if error is None and rooms is not None and target.room not in rooms:
            error = "target_mismatch"
        proposal.decision = error or "accepted"
        if error:
            return ProposedAction(code=error)
        return ProposedAction(command=command(target, on))
