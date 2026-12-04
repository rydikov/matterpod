"""Exercise the two seeded lamps of the isolated demo described in voice/README.md."""
import argparse
import json
import subprocess
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

PANEL = "http://127.0.0.1:18082"
VOICE = "http://127.0.0.1:18002"
HTTP = build_opener(ProxyHandler({}))
LAMPS = [("101", "Люстра", "Кухня", True), ("103", "Торшер", "Гостиная", False)]


def request(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, method=method, data=data, headers={"Content-Type": "application/json"})
    with HTTP.open(req, timeout=30) as response:
        return json.load(response)


def power():
    devices = request(PANEL + "/api/devices")
    return {d["id"]: next(e["power"] for e in d["endpoints"] if e["id"] == 1)
            for d in devices if d["id"] in {"101", "103"}}


def run(wav):
    if not wav.is_file():
        raise SystemExit(f"WAV not found: {wav}")
    if request(PANEL + "/api/state")["status"]["mode"] != "demo":
        raise SystemExit("This example requires the isolated demo panel.")
    for node, name, room, initial in LAMPS:
        request(f"{PANEL}/api/devices/{node}", "PATCH", {"name": name, "room": room})
        request(f"{PANEL}/api/devices/{node}/endpoints/1/power", "POST", {"on": initial})
    for _ in range(45):
        intent = request(VOICE + "/api/v1/intent", "POST", {"text": "включи торшер"})
        if (intent.get("command") or {}).get("device") == "103" and request(VOICE + "/status")["gigaedge"]["ready"]:
            break
        time.sleep(1)
    else:
        raise SystemExit("The catalog or the GigaEdge worker is not ready.")
    initial = power()
    if initial != {"101": True, "103": False}:
        raise SystemExit("The initial demo lamp states are incorrect.")
    print("Initial lamp power:", initial)
    for execute in ("false", "true"):
        output = subprocess.check_output([
            "curl", "--noproxy", "*", "--fail-with-body", "-sS", "-F", f"file=@{wav}",
            f"{VOICE}/api/v1/pipeline?execute={execute}",
        ])
        response = json.loads(output)
        print(json.dumps(response, ensure_ascii=False, indent=2))
        results = response["results"]
        if len(results) != 1:
            raise SystemExit("Expected one wake-gated command.")
        result = results[0]
        if result["text"].casefold().strip(" .!?") != "погаси люстру на кухне и включи торшер в гостиной":
            raise SystemExit("Unexpected GigaAM transcript.")
        intent = result["intent_result"]
        commands = [action["command"] or {} for action in intent["actions"]]
        if intent["handler"] != "gigaedge" or [(c.get("device"), c.get("endpoint_id"), c.get("intent")) for c in commands] != [
            ("101", 1, "light.turn_off"), ("103", 1, "light.turn_on")
        ]:
            raise SystemExit("Expected two resolved GigaEdge actions.")
        state = power()
        print("Lamp power:", state)
        if execute == "false":
            if state != initial or result["execution"] is not None:
                raise SystemExit("Diagnostic request changed device state.")
        elif result["execution"]["mode"] != "demo" or result["execution"]["status"] != "confirmed" or state != {"101": False, "103": True}:
            raise SystemExit("The two demo lamps did not confirm the command.")
    journal = request(PANEL + "/api/voice/overview")["entries"][-2:]
    if [row["outcome"] for row in journal] != ["diagnostic", "confirmed"]:
        raise SystemExit("The voice journal did not receive both attempts.")
    for row in journal:
        if row["intent"]["handler"] != "gigaedge" or len(row["intent"]["actions"]) != 2:
            raise SystemExit("The voice journal is missing the handler or proposals.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    run(parser.parse_args().wav)
