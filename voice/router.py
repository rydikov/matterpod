"""Route text once, then validate model proposals against the scene that was sent."""
import asyncio
import re
import time
from collections import Counter, OrderedDict, deque

from .contracts import VoiceError
from .intent import Command, GigaEdgeCall, GigaEdgeResponse, IntentResult, ProposedAction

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
    return Command(intent=target.domain + (".turn_on" if on else ".turn_off"),
                   room=target.room, device=target.device, endpoint_id=target.endpoint_id,
                   device_name=target.device_name, endpoint_name=target.endpoint_name, parameters={})


def words(text):
    return re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е"))


def named(label, text):
    # Compare the whole name, allowing Russian noun case endings (люстра / люстру).
    stems = [w.rstrip("аяуюеыиой") if len(w) > 3 else w for w in words(label)]
    tokens = words(text)
    return bool(stems) and any(all(token.startswith(stem) for stem, token in zip(stems, tokens[i:]))
                               for i in range(len(tokens) - len(stems) + 1))


def checked_call(call, mapping, clause, vocabulary, history):
    if not isinstance(call, dict) or call.get("name") != "set_device_parameter":
        return ProposedAction(code="unsupported")
    args = call.get("arguments")
    if not isinstance(args, dict) or set(args) != {"device_id", "parameter_name", "value"}:
        return ProposedAction(code="unsupported")
    on = args["value"]
    if args["parameter_name"] != "on_off" or type(on) is not bool:
        return ProposedAction(code="unsupported")
    target = mapping.get(args["device_id"]) if isinstance(args["device_id"], str) else None
    if target is None:
        return ProposedAction(code="unknown_endpoint")
    peers = list(mapping.values())
    rooms = {t.room for t in peers if any(named(alias, clause) for alias in
             [t.room, *vocabulary["rooms"].get(t.room.casefold(), [])])}
    if rooms:
        peers = [t for t in peers if t.room in rooms]
    named_devices = [t for t in peers if named(t.device_name, clause)]
    if named_devices:
        peers = named_devices
    else:
        peers = [t for t in peers if t.domain == target.domain]
    channels = [t for t in peers if named(t.endpoint_name, clause)]
    peers = channels or peers
    if history and not rooms and not named_devices and not channels:
        last = history[-1]
        pending = last.get("pending", [])
        choice = re.search(r"\b(перв|втор|трет)\w*", clause.casefold())
        if choice and pending:
            index = ["перв", "втор", "трет"].index(choice.group(1))
            if index >= len(pending):
                return ProposedAction(code="target_mismatch")
            peers = [t for t in peers if (t.device, t.endpoint_id) == pending[index]]
        elif re.search(r"\b(его|её|ее|этот|эту|там)\b", clause.casefold()):
            previous = pending or last["targets"]
            peers = [t for t in peers if (t.device, t.endpoint_id) in previous]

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
            elif action.code:
                summary.append(action.code)
        entries = self.sessions.setdefault(key, deque(maxlen=5))
        entries.append(dict(text=clean(text), result=clean("; ".join(summary) or intent.status), targets=targets, pending=pending))
        self.sessions.move_to_end(key)
        if len(self.sessions) > 128:
            self.sessions.popitem(last=False)

    async def parse(self, text, key=None):
        start = time.perf_counter()
        result = await asyncio.to_thread(self.hassil.recognize, text)
        if result.status == "unknown" and text.strip():
            responses = []
            try:
                async with asyncio.timeout(35):
                    result = await self._fallback(text, list(self.sessions.get(key, ())), responses)
            except TimeoutError:
                result = IntentResult(status="unknown", handler="gigaedge", code="gigaedge_timeout")
            except VoiceError as exc:
                result = IntentResult(status="unknown", handler="gigaedge", code=exc.code)
            result._gigaedge_responses = responses
        elif result.command:
            result.actions = [ProposedAction(command=result.command)]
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

    async def _fallback(self, text, history, responses):
        if not self.model.ready:
            raise VoiceError(self.model.error or "gigaedge_unavailable", "GigaEdge unavailable")
        if not self.matter or not await self.matter.refresh(if_stale=True):
            raise VoiceError("catalog_unavailable", "No current device catalog")
        snapshot = self.matter.recognizer
        scene, mapping = scene_for(snapshot.targets)
        clauses = re.split(r"\s+(?:и(?:\s+затем)?|а\s+затем)\s+|\s*;\s*", text, flags=re.I)
        clauses = [c.strip(" ,.") for c in clauses if c.strip(" ,.")]
        calls = await self._generate(text, history, scene, mapping, responses, expected_calls=max(1, len(clauses)))
        actions = []
        if len(clauses) > 1:
            # Match each proposal to its own clause. For a short batch ask about
            # unresolved clauses independently instead of shifting actions to the wrong room.
            for i, clause in enumerate(clauses):
                proposed = [calls[i]] if len(calls) == len(clauses) else []
                part = await asyncio.to_thread(snapshot.recognize, clause)
                if part.status in {"ambiguous", "unsupported"}:
                    action = ProposedAction(code=part.status, candidates=part.candidates)
                else:
                    if not proposed:
                        proposed = await self._generate(clause, history, scene, mapping, responses, clause=clause)
                    action = self._single(proposed, clause, mapping, history)
                    if part.command and action.command and part.command != action.command:
                        action = ProposedAction(code="target_mismatch")
                if len(proposed) == 1:
                    proposed[0].decision = action.code or "accepted"
                actions.append(action)
        else:
            action = self._single(calls, text, mapping, history)
            if len(calls) == 1:
                calls[0].decision = action.code or "accepted"
            actions.append(action)
        valid = [a.command for a in actions if a.command]
        candidates = [c for a in actions for c in a.candidates]
        status = "matched" if valid else "ambiguous" if candidates else "unknown"
        result = IntentResult(status=status, handler="gigaedge", actions=actions, candidates=candidates,
                            command=valid[0] if len(actions) == len(valid) == 1 else None,
                            code=next((a.code for a in actions if a.code), None) if not valid else None)
        result._snapshot = snapshot
        return result

    def _single(self, calls, clause, mapping, history):
        if not calls:
            return ProposedAction(code="unknown")
        if len(calls) != 1:
            return ProposedAction(code="gigaedge_incomplete")
        return checked_call(calls[0].call, mapping, clause, self.matter.vocabulary, history)
