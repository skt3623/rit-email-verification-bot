from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import aiosqlite


@dataclass(frozen=True)
class GuildConfig:
    guild_id: int
    verified_role_id: int
    unverified_role_id: int | None
    log_channel_id: int | None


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
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id           INTEGER PRIMARY KEY,
                verified_role_id   INTEGER NOT NULL,
                unverified_role_id INTEGER,
                log_channel_id     INTEGER
            )
            """
        )
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS verified_users (
                guild_id    INTEGER NOT NULL,
                user_id     INTEGER NOT NULL,
                email_hash  TEXT,
                verified_at INTEGER NOT NULL,
                verified_by INTEGER,
                PRIMARY KEY (guild_id, user_id),
                UNIQUE (guild_id, email_hash)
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

    async def set_guild_config(
        self,
        guild_id: int,
        verified_role_id: int,
        unverified_role_id: int | None,
        log_channel_id: int | None,
    ) -> GuildConfig:
        await self.conn.execute(
            """
            INSERT INTO guild_config (
                guild_id, verified_role_id, unverified_role_id, log_channel_id
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                verified_role_id   = excluded.verified_role_id,
                unverified_role_id = excluded.unverified_role_id,
                log_channel_id     = excluded.log_channel_id
            """,
            (guild_id, verified_role_id, unverified_role_id, log_channel_id),
        )
        await self.conn.commit()
        return GuildConfig(
            guild_id=guild_id,
            verified_role_id=verified_role_id,
            unverified_role_id=unverified_role_id,
            log_channel_id=log_channel_id,
        )

    async def get_guild_config(self, guild_id: int) -> GuildConfig | None:
        async with self.conn.execute(
            """
            SELECT guild_id, verified_role_id, unverified_role_id, log_channel_id
            FROM guild_config
            WHERE guild_id = ?
            """,
            (guild_id,),
        ) as cur:
            row = await cur.fetchone()
            if row is None:
                return None
            return GuildConfig(
                guild_id=int(row[0]),
                verified_role_id=int(row[1]),
                unverified_role_id=int(row[2]) if row[2] is not None else None,
                log_channel_id=int(row[3]) if row[3] is not None else None,
            )

    async def is_user_verified(self, guild_id: int, user_id: int) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM verified_users WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            return await cur.fetchone() is not None

    async def is_email_used(self, guild_id: int, email_hash: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM verified_users WHERE guild_id = ? AND email_hash = ?",
            (guild_id, email_hash),
        ) as cur:
            return await cur.fetchone() is not None

    async def record_verification(
        self,
        guild_id: int,
        user_id: int,
        email_hash: str | None,
        verified_by: int | None = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO verified_users (guild_id, user_id, email_hash, verified_at, verified_by)
            VALUES (?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, email_hash, int(time.time()), verified_by),
        )
        await self.conn.commit()

    async def remove_verification(self, guild_id: int, user_id: int) -> bool:
        cur = await self.conn.execute(
            "DELETE FROM verified_users WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def count_verified(self, guild_id: int) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM verified_users WHERE guild_id = ?",
            (guild_id,),
        ) as cur:
            row = await cur.fetchone()
            return int(row[0]) if row else 0