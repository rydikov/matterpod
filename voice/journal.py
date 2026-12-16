"""Volatile, completion-ordered attempts shared by the two audio pipelines."""

from collections import deque
from datetime import datetime, timezone
from uuid import uuid4


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def source_fields(source, satellite):
    if satellite is None:
        return {"source": source}
    return {"source": "satellite", "source_name": satellite.name, "source_room": satellite.room}


class VoiceJournal:
    def __init__(self):
        self.entries = deque(maxlen=100)
        self.last_activation = None

    def wake(self, source, *, satellite=None):
        self.last_activation = {"at": timestamp(), **source_fields(source, satellite)}

    def record(self, source, *, result=None, code=None, outcome="skipped", satellite=None):
        intent = result.intent_result if result else None
        execution = result.execution if result else None
        channels = []
        if execution:
            outcome, code = execution.status, execution.code
            data = execution.data or {}
            rows = data.get("results", []) + [row for step in data.get("actions", [])
                                               for row in (step.get("data") or {}).get("results", [])]
            for row in rows:
                if not isinstance(row, dict) or not {"device_id", "endpoint_id", "success"} <= row.keys():
                    continue
                channels.append({
                    "device": row["device_id"], "endpoint_id": row["endpoint_id"],
                    "success": row["success"], "code": row["error"].get("code") if isinstance(row.get("error"), dict) else None,
                    **{key: row[key] for key in ("device_name", "endpoint_name") if isinstance(row.get(key), str)},
                })
        elif result:
            outcome = "diagnostic"
            code = (intent.code or intent.status) if intent and intent.status != "matched" else None
        entry = {
            "id": uuid4().hex, "at": timestamp(), **source_fields(source, satellite), "text": result.text if result else None,
            "intent": intent.model_dump() if intent else None, "outcome": outcome, "code": code,
            "mode": execution.mode if execution else None, "channels": channels,
        }
        if intent and intent.handler == "gigaedge":
            entry["gigaedge_diagnostics"] = [response.model_dump() for response in intent._gigaedge_responses]
        self.entries.append(entry)
