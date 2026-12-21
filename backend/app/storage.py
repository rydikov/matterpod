import asyncio
import json
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from .models import Bridge, Device, DeviceEdit, Operation, SatelliteEdit


class Storage:
    def __init__(self, path: Path):
        self.path = path
        self._db_lock = asyncio.Lock()

    async def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY, snapshot TEXT NOT NULL,
                name TEXT, room TEXT
            );
            CREATE TABLE IF NOT EXISTS bridges (
                id TEXT PRIMARY KEY, snapshot TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS satellites (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, room TEXT NOT NULL,
                key_hash TEXT NOT NULL UNIQUE, last_seen_at REAL,
                room_revision INTEGER NOT NULL DEFAULT 0, static_key TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS satellite_requests (
                satellite_id TEXT NOT NULL REFERENCES satellites(id) ON DELETE CASCADE,
                request_id TEXT NOT NULL, response TEXT, expires_at REAL NOT NULL,
                PRIMARY KEY(satellite_id, request_id)
            );
        """)
        await self.db.execute("BEGIN IMMEDIATE")
        async with self.db.execute("PRAGMA table_info(satellites)") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
        if "static_key" not in columns:
            await self.db.execute("ALTER TABLE satellites ADD COLUMN static_key TEXT NOT NULL DEFAULT ''")
            await self.db.execute("UPDATE satellites SET static_key=key_hash")
        await self.db.commit()

    async def close(self):
        await self.db.close()

    @asynccontextmanager
    async def _transaction(self):
        async with self._db_lock:
            try:
                yield
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def sync(self, devices: list[Device], bridges: Sequence[Bridge] = ()):
        # Publish a bridge and its devices together, including migration from a
        # single device row in older versions.
        async with self._transaction():
            await self.db.execute("BEGIN IMMEDIATE")
            existing = {device.id: device for device in await self._devices(True, include_legacy=True)}
            bridge_ids = {bridge.id for bridge in bridges}
            offline_bridges = {bridge.id for bridge in bridges if not bridge.available}
            current = {device.id: device for device in devices}
            reported_bridges = {device.bridge_id for device in devices}
            for device in existing.values():
                if device.id not in current and device.bridge_id in offline_bridges:
                    current[device.id] = device.model_copy(update={"available": False})
                    reported_bridges.add(device.bridge_id)
                elif device.id in bridge_ids and device.id not in reported_bridges:
                    # Preserve legacy settings until the bridge reports its topology.
                    current[device.id] = device.model_copy(update={"available": False})
            for device in current.values():
                legacy = existing.get(device.bridge_id)
                room = legacy.room if legacy is not None else None
                await self.db.execute(
                    "INSERT INTO devices(id,snapshot,room) VALUES (?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot "
                    "WHERE devices.snapshot <> excluded.snapshot",
                    (device.id, device.model_dump_json(), room),
                )
            for bridge in bridges:
                await self.db.execute(
                    "INSERT INTO bridges(id,snapshot) VALUES (?,?) "
                    "ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot "
                    "WHERE bridges.snapshot <> excluded.snapshot",
                    (bridge.id, bridge.model_dump_json()),
                )
            await self.db.executemany("DELETE FROM devices WHERE id=?", [(id_,) for id_ in existing.keys() - current.keys()])
            async with self.db.execute("SELECT id FROM bridges") as cursor:
                stale = [(row["id"],) for row in await cursor.fetchall() if row["id"] not in bridge_ids]
            await self.db.executemany("DELETE FROM bridges WHERE id=?", stale)

    async def devices(self, connected: bool = True) -> list[Device]:
        async with self._db_lock:
            return await self._devices(connected)

    async def _devices(self, connected: bool, *, include_legacy: bool = False) -> list[Device]:
        query = "SELECT * FROM devices"
        if not include_legacy:
            query += " WHERE id NOT IN (SELECT id FROM bridges)"
        async with self.db.execute(query + " ORDER BY rowid") as cursor:
            rows = await cursor.fetchall()
        return [self._device(row, connected) for row in rows]

    async def device(self, device_id: str, connected: bool = True) -> Device | None:
        async with self._db_lock:
            async with self.db.execute(
                "SELECT * FROM devices WHERE id=? AND id NOT IN (SELECT id FROM bridges)", (device_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return self._device(row, connected) if row is not None else None

    async def catalog(self, connected: bool):
        async with self._db_lock:
            devices = await self._devices(connected)
            async with self.db.execute("SELECT snapshot FROM bridges ORDER BY rowid") as cursor:
                bridges = [self._bridge(row, connected) for row in await cursor.fetchall()]
        return devices, bridges

    async def bridge(self, node_id: str, connected: bool = True) -> Bridge | None:
        async with self._db_lock:
            async with self.db.execute("SELECT snapshot FROM bridges WHERE id=?", (node_id,)) as cursor:
                row = await cursor.fetchone()
        return self._bridge(row, connected) if row is not None else None

    @staticmethod
    def _bridge(row, connected):
        bridge = Bridge.model_validate_json(row["snapshot"])
        if not connected:
            bridge.available = False
        return bridge

    @staticmethod
    def _device(row, connected: bool) -> Device:
        device = Device.model_validate_json(row["snapshot"])
        device.name = row["name"] or device.name
        device.room = row["room"] or device.room
        if not connected:
            device.available = False
        return device

    async def edit(self, device_id: str, edit: DeviceEdit):
        async with self._transaction():
            await self.db.execute("UPDATE devices SET name=?,room=? WHERE id=?", (edit.name, edit.room, device_id))

    async def save_operation(self, operation: Operation):
        async with self._transaction():
            await self.db.execute("INSERT OR REPLACE INTO operations VALUES (?,?)", (operation.id, operation.model_dump_json()))

    async def operations(self) -> list[Operation]:
        async with self.db.execute("SELECT payload FROM operations ORDER BY rowid DESC LIMIT 30") as cursor:
            return [Operation.model_validate_json(row[0]) for row in await cursor.fetchall()]

    async def setting(self, key: str):
        async with self.db.execute("SELECT value FROM settings WHERE key=?", (key,)) as cursor:
            row = await cursor.fetchone()
            return json.loads(row[0]) if row else None

    async def set_setting(self, key: str, value):
        async with self._transaction():
            await self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    async def satellites(self):
        async with self.db.execute("SELECT * FROM satellites ORDER BY name COLLATE NOCASE, id") as cursor:
            return await cursor.fetchall()

    async def satellite(self, satellite_id):
        async with self.db.execute("SELECT * FROM satellites WHERE id=?", (satellite_id,)) as cursor:
            return await cursor.fetchone()

    async def satellite_by_key(self, key_hash):
        async with self.db.execute("SELECT * FROM satellites WHERE key_hash=?", (key_hash,)) as cursor:
            return await cursor.fetchone()

    async def create_satellite(self, satellite_id: str, edit: SatelliteEdit, key_hash: str, static_key: str):
        async with self._transaction():
            await self.db.execute("INSERT INTO satellites(id,name,room,key_hash,static_key) VALUES (?,?,?,?,?)",
                                  (satellite_id, edit.name, edit.room, key_hash, static_key))

    async def edit_satellite(self, satellite_id: str, edit: SatelliteEdit):
        async with self._transaction():
            await self.db.execute(
                "UPDATE satellites SET name=?, room_revision=room_revision+(room<>?), room=? WHERE id=?",
                (edit.name, edit.room, edit.room, satellite_id),
            )

    async def delete_satellite(self, satellite_id: str):
        async with self._transaction():
            async with self.db.execute("DELETE FROM satellites WHERE id=?", (satellite_id,)) as cursor:
                removed = cursor.rowcount == 1
        return removed

    async def satellite_heartbeat(self, key_hash, now):
        async with self._transaction():
            async with self.db.execute("UPDATE satellites SET last_seen_at=? WHERE key_hash=?", (now, key_hash)) as cursor:
                found = cursor.rowcount == 1
        return found

    async def satellite_request(self, satellite_id, request_id, now):
        async with self.db.execute(
            "SELECT response FROM satellite_requests WHERE satellite_id=? AND request_id=? AND expires_at>?",
            (satellite_id, request_id, now),
        ) as cursor:
            return await cursor.fetchone()

    async def reserve_satellite_request(self, satellite_id, request_id, now, expires_at, capacity):
        async with self._transaction():
            await self.db.execute("DELETE FROM satellite_requests WHERE expires_at<=?", (now,))
            async with self.db.execute(
                "INSERT OR IGNORE INTO satellite_requests(satellite_id, request_id, expires_at) "
                "SELECT id, ?, ? FROM satellites WHERE id=? AND (SELECT COUNT(*) FROM satellite_requests) < ?",
                (request_id, expires_at, satellite_id, capacity),
            ) as cursor:
                reserved = cursor.rowcount == 1
        return reserved

    async def finish_satellite_request(self, satellite_id, request_id, response, expires_at):
        async with self._transaction():
            if response is None:
                await self.db.execute("DELETE FROM satellite_requests WHERE satellite_id=? AND request_id=?",
                                      (satellite_id, request_id))
            else:
                await self.db.execute(
                    "UPDATE satellite_requests SET response=?, expires_at=? WHERE satellite_id=? AND request_id=?",
                    (json.dumps(response), expires_at, satellite_id, request_id),
                )
