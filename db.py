from __future__ import annotations

import time
from pathlib import Path

import aiosqlite


class Database:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None

    async def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS verified_users (
                user_id     INTEGER PRIMARY KEY,
                email_hash  TEXT UNIQUE,
                verified_at INTEGER NOT NULL,
                verified_by INTEGER
            )
            """
        )
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not initialized")
        return self._conn

    async def is_user_verified(self, user_id: int) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM verified_users WHERE user_id = ?", (user_id,)
        ) as cur:
            return await cur.fetchone() is not None

    async def is_email_used(self, email_hash: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM verified_users WHERE email_hash = ?", (email_hash,)
        ) as cur:
            return await cur.fetchone() is not None

    async def record_verification(
        self,
        user_id: int,
        email_hash: str | None,
        verified_by: int | None = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO verified_users (user_id, email_hash, verified_at, verified_by)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, email_hash, int(time.time()), verified_by),
        )
        await self.conn.commit()

    async def remove_verification(self, user_id: int) -> bool:
        cur = await self.conn.execute(
            "DELETE FROM verified_users WHERE user_id = ?", (user_id,)
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def count_verified(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM verified_users") as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0