import json
from pathlib import Path

import aiosqlite

from .models import Device, DeviceEdit, Operation, SatelliteEdit


class Storage:
    def __init__(self, path: Path):
        self.path = path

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

    async def sync(self, devices: list[Device]):
        # Only called with an authoritative snapshot, never on connection loss.
        ids = [d.id for d in devices]
        for device in devices:
            await self.db.execute(
                "INSERT INTO devices(id,snapshot) VALUES (?,?) "
                "ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot "
                "WHERE devices.snapshot <> excluded.snapshot",
                (device.id, device.model_dump_json()),
            )
        if ids:
            await self.db.execute(
                f"DELETE FROM devices WHERE id NOT IN ({','.join('?' for _ in ids)})", ids
            )
        else:
            await self.db.execute("DELETE FROM devices")
        await self.db.commit()

    async def devices(self, connected: bool = True) -> list[Device]:
        async with self.db.execute("SELECT * FROM devices ORDER BY rowid") as cursor:
            rows = await cursor.fetchall()
        return [self._device(row, connected) for row in rows]

    async def device(self, device_id: str, connected: bool = True) -> Device | None:
        async with self.db.execute("SELECT * FROM devices WHERE id = ?", (device_id,)) as cursor:
            row = await cursor.fetchone()
        return self._device(row, connected) if row is not None else None

    @staticmethod
    def _device(row, connected: bool) -> Device:
        device = Device.model_validate_json(row["snapshot"])
        device.name = row["name"] or device.name
        device.room = row["room"] or device.room
        if not connected:
            device.available = False
        return device

    async def edit(self, device_id: str, edit: DeviceEdit):
        await self.db.execute("UPDATE devices SET name=?,room=? WHERE id=?", (edit.name, edit.room, device_id))
        await self.db.commit()

    async def save_operation(self, operation: Operation):
        await self.db.execute("INSERT OR REPLACE INTO operations VALUES (?,?)", (operation.id, operation.model_dump_json()))
        await self.db.commit()

    async def operations(self) -> list[Operation]:
        async with self.db.execute("SELECT payload FROM operations ORDER BY rowid DESC LIMIT 30") as cursor:
            return [Operation.model_validate_json(row[0]) for row in await cursor.fetchall()]

    async def setting(self, key: str):
        async with self.db.execute("SELECT value FROM settings WHERE key=?", (key,)) as cursor:
            row = await cursor.fetchone()
            return json.loads(row[0]) if row else None

    async def set_setting(self, key: str, value):
        await self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))
        await self.db.commit()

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
        await self.db.execute("INSERT INTO satellites(id,name,room,key_hash,static_key) VALUES (?,?,?,?,?)",
                              (satellite_id, edit.name, edit.room, key_hash, static_key))
        await self.db.commit()

    async def edit_satellite(self, satellite_id: str, edit: SatelliteEdit):
        await self.db.execute(
            "UPDATE satellites SET name=?, room_revision=room_revision+(room<>?), room=? WHERE id=?",
            (edit.name, edit.room, edit.room, satellite_id),
        )
        await self.db.commit()

    async def delete_satellite(self, satellite_id: str):
        async with self.db.execute("DELETE FROM satellites WHERE id=?", (satellite_id,)) as cursor:
            removed = cursor.rowcount == 1
        await self.db.commit()
        return removed

    async def satellite_heartbeat(self, key_hash, now):
        async with self.db.execute("UPDATE satellites SET last_seen_at=? WHERE key_hash=?", (now, key_hash)) as cursor:
            found = cursor.rowcount == 1
        await self.db.commit()
        return found

    async def satellite_request(self, satellite_id, request_id, now):
        async with self.db.execute(
            "SELECT response FROM satellite_requests WHERE satellite_id=? AND request_id=? AND expires_at>?",
            (satellite_id, request_id, now),
        ) as cursor:
            return await cursor.fetchone()

    async def reserve_satellite_request(self, satellite_id, request_id, now, expires_at, capacity):
        await self.db.execute("DELETE FROM satellite_requests WHERE expires_at<=?", (now,))
        async with self.db.execute(
            "INSERT OR IGNORE INTO satellite_requests(satellite_id, request_id, expires_at) "
            "SELECT id, ?, ? FROM satellites WHERE id=? AND (SELECT COUNT(*) FROM satellite_requests) < ?",
            (request_id, expires_at, satellite_id, capacity),
        ) as cursor:
            reserved = cursor.rowcount == 1
        await self.db.commit()
        return reserved

    async def finish_satellite_request(self, satellite_id, request_id, response, expires_at):
        if response is None:
            await self.db.execute("DELETE FROM satellite_requests WHERE satellite_id=? AND request_id=?",
                                  (satellite_id, request_id))
        else:
            await self.db.execute(
                "UPDATE satellite_requests SET response=?, expires_at=? WHERE satellite_id=? AND request_id=?",
                (json.dumps(response), expires_at, satellite_id, request_id),
            )
        await self.db.commit()
