"""Discovery by default; device control only with explicit command-line arguments."""

import argparse
import asyncio
import json

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def run(args):
    # Local assistant traffic should not go through an environment HTTP proxy.
    async with httpx2.AsyncClient(trust_env=False, timeout=120) as http:
        transport = streamable_http_client(args.url, http_client=http)
        async with Client(transport, read_timeout_seconds=120) as client:
            tools = await client.list_tools()
            print("Tools:", ", ".join(tool.name for tool in tools.tools))
            if args.device_id is not None:
                name = "set_device_power"
                arguments = {"device_id": args.device_id, "endpoint_id": args.endpoint_id, "on": args.on}
            elif args.room is not None:
                name = "set_room_power"
                arguments = {"room": args.room, "kind": args.kind, "on": args.on}
            else:
                name, arguments = "list_devices", {}
            result = await client.call_tool(name, arguments)
            print(json.dumps(result.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
            return 1 if result.is_error else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080/mcp")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--device-id")
    target.add_argument("--room")
    parser.add_argument("--endpoint-id", type=int)
    parser.add_argument("--kind", choices=["light", "outlet", "switch", "all"])
    power = parser.add_mutually_exclusive_group()
    power.add_argument("--on", dest="on", action="store_const", const=True)
    power.add_argument("--off", dest="on", action="store_const", const=False)
    args = parser.parse_args()
    has_target = args.device_id is not None or args.room is not None
    if has_target != (args.on is not None):
        parser.error("Укажите цель и явное действие --on или --off вместе.")
    if args.device_id is not None and args.endpoint_id is None:
        parser.error("Для устройства обязателен --endpoint-id из list_devices.")
    if args.room is not None and args.kind is None:
        parser.error("Для комнаты обязателен --kind (light/outlet/switch/all).")
    if args.endpoint_id is not None and args.device_id is None:
        parser.error("--endpoint-id используется только с --device-id.")
    if args.kind is not None and args.room is None:
        parser.error("--kind используется только с --room.")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
