"""Route text once, then validate model proposals against the scene that was sent."""
import asyncio
import re
import time
from collections import Counter, OrderedDict, deque

from .contracts import VoiceError
from .intent import (
    POWER_VERBS, GigaEdgeCall, GigaEdgeResponse, ProposedAction, intent_from_actions, merge_actions, target_command,
)

CATEGORIES = {"light": "light", "outlet": "socket", "switch": "socket"}
OUTCOMES = {"confirmed": "выполнено", "diagnostic": "предложено", "skipped": "пропущено",
            "unconfirmed": "нет подтверждения", "failed": "ошибка", "partial_failure": "выполнено частично"}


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


def words(text):
    return re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е"))


def named(label, text):
    # Compare the whole name, allowing Russian noun case endings (люстра / люстру).
    stems = [w.rstrip("аяуюеыиой") if len(w) > 3 else w for w in words(label)]
    tokens = words(text)
    return bool(stems) and any(all(token.startswith(stem) for stem, token in zip(stems, tokens[i:]))
                               for i in range(len(tokens) - len(stems) + 1))


def named_room(room, text, vocabulary):
    return any(named(label, text) for label in (room, *vocabulary["rooms"].get(room.casefold(), [])))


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


def checked_call(call, mapping, clause, vocabulary, history, *, structured):
    target, on, error = decode_power_call(call, mapping)
    if error:
        return ProposedAction(code=error)
    verb, _, target_text = clause.partition(" ")
    power = POWER_VERBS.get(verb.casefold())
    if power is not None and on != power:
        return ProposedAction(code="target_mismatch")
    target_name, *location = re.split(r"\s+(?=(?:в|во|на)\s+)", target_text if power is not None else clause,
                                      maxsplit=1, flags=re.I)
    tokens = words(target_name)
    there = "там" in tokens
    object_words = [w for w in tokens if w not in {"там", "пожалуйста"}]
    pronouns = {"его", "ее", "этот", "эту"}
    previous = history[-1] if history else {}
    pending = previous.get("pending", [])
    ordinal = re.search(r"\b(перв|втор|трет)\w*", " ".join(object_words)) if pending else None
    bare_reference = len(object_words) == 1 and (object_words[0] in pronouns or ordinal is not None)

    peers = list(mapping.values())
    if there:
        peers = [t for t in peers if t.room in previous.get("rooms", [])]
    room_matches = [t for t in peers if named_room(t.room, clause, vocabulary)]
    peers = room_matches or peers
    named_devices = [t for t in peers if named(t.device_name, clause)]
    if named_devices:
        peers = named_devices
    channels = [t for t in peers if named(t.endpoint_name, clause)]
    peers = channels or peers
    has_reference = ordinal is not None or not pronouns.isdisjoint(object_words)
    object_reference = bare_reference or (bool(previous) and not (named_devices or channels) and has_reference)
    if object_reference:
        references = pending or previous.get("targets", [])
        if ordinal:
            index = ["перв", "втор", "трет"].index(ordinal[1])
            references = pending[index:index + 1]
        peers = [t for t in peers if (t.device, t.endpoint_id) in references]
    elif not (named_devices or there):
        peers = [t for t in peers if t.domain == target.domain]
    if power is not None and (structured or object_reference or there):
        if not bare_reference:
            peers = [t for t in peers if any(named(label, target_name) for label in t.aliases)]
        if location:
            peers = [t for t in peers if named_room(t.room, location[0], vocabulary)]
    if target not in peers:
        return ProposedAction(code="target_mismatch")
    if len(peers) > 1:
        return ProposedAction(code="ambiguous", candidates=[command(t, on) for t in peers])
    return ProposedAction(command=command(target, on))


class IntentRouter:
    def __init__(self, hassil, matter, model):
        self.hassil, self.matter, self.model = hassil, matter, model
        self.sessions = OrderedDict()

    def remember(self, key, text, intent, execution=None):
        if key is None:
            return
        summary, targets, pending = [], [], []
        rooms = set()
        for candidate in intent.candidates:
            pending.append((candidate.device, candidate.endpoint_id))
            summary.append(f"Вариант {len(pending)}: {candidate.device_name or candidate.device}, "
                           f"{candidate.endpoint_name or ''}, {candidate.room}")
        for action in intent.actions:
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
                if state in {"diagnostic", "confirmed"}:
                    targets.append((cmd.device, cmd.endpoint_id))
                    rooms.add(cmd.room)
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

    async def parse(self, text, key=None):
        start = time.perf_counter()
        snapshot = self.matter.recognizer if self.matter else self.hassil
        result, parts = await asyncio.to_thread(snapshot.analyze, text)
        if any(part.needs_model for part in parts):
            responses = []
            if not self.model.ready:
                error = self.model.error or "gigaedge_unavailable"
            elif not self.matter or not await self.matter.refresh(if_stale=True):
                error = "catalog_unavailable"
            else:
                error = None
                if snapshot is not self.matter.recognizer:
                    snapshot = self.matter.recognizer
                    result, parts = await asyncio.to_thread(snapshot.analyze, text)
            if any(part.needs_model and (not error or part.group_plan is None) for part in parts):
                proposed = await self._fallback(text, parts, snapshot, list(self.sessions.get(key, ())),
                                                responses, error)
                actions = merge_actions(parts, proposed)
                result = intent_from_actions(actions, "gigaedge")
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

    async def _fallback(self, text, parts, snapshot, history, responses, error):
        if error:
            return [
                [ProposedAction(code=error)] if part.needs_model and part.group_plan is None else part.actions()
                for part in parts
            ]
        scene, mapping = scene_for(snapshot.targets)
        deadline = asyncio.get_running_loop().time() + 35

        async def generate(phrase, *, expected_calls=1, clause=None):
            try:
                async with asyncio.timeout_at(deadline):
                    calls = await self._generate(phrase, history, scene, mapping, responses,
                                                 expected_calls=expected_calls, clause=clause)
                return calls, None
            except TimeoutError:
                return [], "gigaedge_timeout"
            except VoiceError as exc:
                return [], exc.code

        local = [part.actions() for part in parts]
        counts = [max(1, sum(step.command is not None for step in steps)) for steps in local]
        expected_calls = sum(counts)
        calls, error = await generate(text, expected_calls=expected_calls)
        if len(parts) == 1:
            return [self._resolve_proposals(calls, parts[0], mapping, history, error=error)]

        # A short or invalid batch cannot be aligned with the clauses. Ask about
        # unresolved clauses on their own and keep the commands Hassil resolved.
        resolved = []
        offset = 0
        for part, steps, count in zip(parts, local, counts, strict=True):
            proposals = calls[offset:offset + count] if len(calls) == expected_calls else []
            offset += count
            if not part.needs_model or part.group_plan is not None:
                if proposals:
                    self._mark_local_proposals(proposals, part, steps, mapping, history)
                resolved.append(steps)
                continue
            if proposals:
                action = self._decide(proposals[0], part, mapping, history, structured=True)
                if action.command or action.candidates:
                    resolved.append([action])
                    continue
            proposals, error = await generate(part.text, clause=part.text)
            resolved.append(self._resolve_proposals(proposals, part, mapping, history, error=error, structured=True))
        return resolved

    def _resolve_proposals(self, proposals, part, mapping, history, *, error=None, structured=False):
        if part.group_plan is not None:
            steps = part.actions()
            self._mark_local_proposals(proposals, part, steps, mapping, history)
            return steps
        if not proposals:
            return [ProposedAction(code=error or "unknown")]
        multiple = len(proposals) > 1
        if multiple and part.text.partition(" ")[0].casefold() not in POWER_VERBS:
            return [ProposedAction(code="gigaedge_incomplete")]
        return [
            self._decide(proposal, part, mapping, history, structured=structured or multiple)
            for proposal in proposals
        ]

    def _mark_local_proposals(self, proposals, part, steps, mapping, history):
        expected = {
            (step.command.device, step.command.endpoint_id, step.command.intent)
            for step in steps if step.command
        }
        if not expected:
            for proposal in proposals:
                self._decide(proposal, part, mapping, history, structured=True)
            return
        for proposal in proposals:
            target, on, error = decode_power_call(proposal.call, mapping)
            if error:
                proposal.decision = error
                continue
            cmd = command(target, on)
            key = (cmd.device, cmd.endpoint_id, cmd.intent)
            if key in expected:
                expected.remove(key)
                proposal.decision = "accepted"
            else:
                proposal.decision = "target_mismatch"

    def _decide(self, proposal, part, mapping, history, *, structured=False):
        action = checked_call(proposal.call, mapping, part.text, self.matter.vocabulary, history, structured=structured)
        if action.command and not part.needs_model:
            action = ProposedAction(code=part.result.code or "target_mismatch")
        proposal.decision = action.code or "accepted"
        return action
