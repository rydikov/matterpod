import json
from pathlib import Path

import aiosqlite

from .models import Device, DeviceEdit, Operation


class Storage:
    def __init__(self, path: Path):
        self.path = path

    async def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = await aiosqlite.connect(self.path)
        self.db.row_factory = aiosqlite.Row
        await self.db.executescript("""
            PRAGMA journal_mode=WAL;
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
        """)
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
