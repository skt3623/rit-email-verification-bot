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


@dataclass(frozen=True)
class VerifiedRecord:
    guild_id: int
    user_id: int
    email_hash: str | None
    email_enc: str | None
    verified_at: int
    verified_by: int | None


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
                email_enc   TEXT,
                verified_at INTEGER NOT NULL,
                verified_by INTEGER,
                PRIMARY KEY (guild_id, user_id),
                UNIQUE (guild_id, email_hash)
            )
            """
        )
        # Safe migration for databases created before email_enc existed
        async with self._conn.execute("PRAGMA table_info(verified_users)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if "email_enc" not in columns:
            await self._conn.execute(
                "ALTER TABLE verified_users ADD COLUMN email_enc TEXT"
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
        email_enc: str | None = None,
        verified_by: int | None = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO verified_users (
                guild_id, user_id, email_hash, email_enc, verified_at, verified_by
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, email_hash, email_enc, int(time.time()), verified_by),
        )
        await self.conn.commit()

    async def get_verification(
        self, guild_id: int, user_id: int
    ) -> VerifiedRecord | None:
        async with self.conn.execute(
            """
            SELECT guild_id, user_id, email_hash, email_enc, verified_at, verified_by
            FROM verified_users
            WHERE guild_id = ? AND user_id = ?
            """,
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
            if row is None:
                return None
            return VerifiedRecord(
                guild_id=int(row[0]),
                user_id=int(row[1]),
                email_hash=row[2],
                email_enc=row[3],
                verified_at=int(row[4]),
                verified_by=int(row[5]) if row[5] is not None else None,
            )

    async def list_verifications(self, guild_id: int) -> list[VerifiedRecord]:
        async with self.conn.execute(
            """
            SELECT guild_id, user_id, email_hash, email_enc, verified_at, verified_by
            FROM verified_users
            WHERE guild_id = ?
            ORDER BY verified_at ASC
            """,
            (guild_id,),
        ) as cur:
            rows = await cur.fetchall()
            return [
                VerifiedRecord(
                    guild_id=int(r[0]),
                    user_id=int(r[1]),
                    email_hash=r[2],
                    email_enc=r[3],
                    verified_at=int(r[4]),
                    verified_by=int(r[5]) if r[5] is not None else None,
                )
                for r in rows
            ]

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