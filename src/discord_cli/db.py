"""SQLite database for storing Discord chat messages."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from .config import get_db_path

log = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    platform      TEXT    NOT NULL DEFAULT 'discord',
    guild_id      TEXT,
    guild_name    TEXT,
    channel_id    TEXT    NOT NULL,
    channel_name  TEXT,
    msg_id        TEXT    NOT NULL,
    sender_id     TEXT,
    sender_name   TEXT,
    content       TEXT,
    timestamp     TEXT    NOT NULL,
    raw_json      TEXT,
    message_type  INTEGER,
    author_bot    INTEGER,
    webhook_id    TEXT,
    application_id TEXT,
    edited_timestamp TEXT,
    reply_to_message_id TEXT,
    last_fetched_at TEXT,
    UNIQUE(platform, channel_id, msg_id)
);
"""

_MESSAGE_MIGRATIONS = {
    "message_type": "INTEGER",
    "author_bot": "INTEGER",
    "webhook_id": "TEXT",
    "application_id": "TEXT",
    "edited_timestamp": "TEXT",
    "reply_to_message_id": "TEXT",
    "last_fetched_at": "TEXT",
}

_CREATE_ARCHIVE_TABLES = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type INTEGER NOT NULL,
    owner_id TEXT,
    last_message_id TEXT,
    message_count INTEGER,
    total_message_sent INTEGER,
    archived INTEGER NOT NULL,
    locked INTEGER NOT NULL,
    archive_timestamp TEXT,
    applied_tags_json TEXT NOT NULL DEFAULT '[]',
    first_discovered_at TEXT NOT NULL,
    last_discovered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attachments (
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    guild_id TEXT,
    thread_id TEXT,
    filename TEXT NOT NULL,
    description TEXT,
    content_type TEXT,
    declared_size INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    canonical_url TEXT NOT NULL,
    canonical_proxy_url TEXT,
    ephemeral INTEGER NOT NULL DEFAULT 0,
    download_status TEXT NOT NULL,
    local_path TEXT,
    downloaded_bytes INTEGER,
    sha256 TEXT,
    last_attempt_at TEXT,
    last_error TEXT,
    PRIMARY KEY (channel_id, message_id, attachment_id)
);
CREATE TABLE IF NOT EXISTS sync_state (
    target_id TEXT PRIMARY KEY,
    target_kind TEXT NOT NULL,
    history_before TEXT,
    history_complete INTEGER NOT NULL DEFAULT 0,
    newest_message_id TEXT,
    discovery_complete INTEGER NOT NULL DEFAULT 0,
    discovery_completed_at TEXT,
    last_synced_at TEXT,
    last_error TEXT
);
"""

_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_messages_channel_ts ON messages(channel_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_content ON messages(content);
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender_name);
CREATE INDEX IF NOT EXISTS idx_messages_guild ON messages(guild_id);
"""


@dataclass(frozen=True)
class WriteStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0


class ChannelResolutionError(ValueError):
    """Base error for channel lookup failures."""


class ChannelNotFoundError(ChannelResolutionError):
    """Raised when a channel cannot be found in local storage."""

    def __init__(self, query: str):
        super().__init__(f"Channel '{query}' not found in database.")


class AmbiguousChannelError(ChannelResolutionError):
    """Raised when a channel query matches multiple stored channels."""

    def __init__(self, query: str, matches: list[dict]):
        preview = ", ".join(_format_channel_match(match) for match in matches[:5])
        if len(matches) > 5:
            preview += ", ..."
        super().__init__(
            f"Channel '{query}' is ambiguous. Matches: {preview}. "
            "Use a more specific name or a channel ID."
        )
        self.matches = matches


def _format_channel_match(channel: dict) -> str:
    """Format a channel record for error messages."""
    name = channel.get("channel_name") or channel.get("channel_id") or "unknown"
    guild = channel.get("guild_name")
    if guild:
        return f"{guild} > #{name} ({channel['channel_id']})"
    return f"#{name} ({channel['channel_id']})"


# Row shape of search, recent and today: no raw_json, which is several times larger
# than the rest of the row. export and archive read the full row.
_QUERY_COLUMNS = (
    "id, platform, guild_id, guild_name, channel_id, channel_name, msg_id, "
    "sender_id, sender_name, content, timestamp, reply_to_message_id"
)


class MessageDB:
    """SQLite message store with context manager support."""

    def __init__(self, db_path: Path | str | None = None):
        if db_path is None:
            self.db_path = get_db_path()
        else:
            self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_CREATE_TABLE + _CREATE_INDEX + _CREATE_ARCHIVE_TABLES)
        self._migrate_messages()

    def _migrate_messages(self) -> None:
        columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(messages)")
        }
        for name, sql_type in _MESSAGE_MIGRATIONS.items():
            if name not in columns:
                self.conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {sql_type}")
        self.conn.commit()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def insert_batch(self, messages: list[dict], platform: str = "discord") -> int:
        """Batch insert messages. Returns rows actually inserted (excluding dupes)."""
        try:
            return self.upsert_messages_strict(messages, platform=platform).inserted
        except sqlite3.Error as e:
            log.warning("insert_batch failed: %s", e)
            return 0

    def upsert_messages_strict(
        self, messages: list[dict], platform: str = "discord"
    ) -> WriteStats:
        inserted = updated = unchanged = 0
        try:
            with self.conn:
                for message in messages:
                    result = self._upsert_message(message, platform)
                    if result == "inserted":
                        inserted += 1
                    elif result == "updated":
                        updated += 1
                    else:
                        unchanged += 1
                    self._upsert_attachments(message.get("attachment_records", []))
        except sqlite3.Error:
            raise
        return WriteStats(inserted=inserted, updated=updated, unchanged=unchanged)

    def _upsert_message(self, message: dict, platform: str) -> str:
        timestamp = message["timestamp"]
        if isinstance(timestamp, datetime):
            timestamp = timestamp.isoformat()
        raw_json = (
            json.dumps(message["raw_json"], ensure_ascii=False, sort_keys=True)
            if message.get("raw_json") is not None
            else None
        )
        values = {
            "platform": platform,
            "guild_id": message.get("guild_id"),
            "guild_name": message.get("guild_name"),
            "channel_id": message["channel_id"],
            "channel_name": message.get("channel_name"),
            "msg_id": message["msg_id"],
            "sender_id": message.get("sender_id"),
            "sender_name": message.get("sender_name"),
            "content": message.get("content"),
            "timestamp": timestamp,
            "raw_json": raw_json,
            "message_type": message.get("message_type"),
            "author_bot": message.get("author_bot"),
            "webhook_id": message.get("webhook_id"),
            "application_id": message.get("application_id"),
            "edited_timestamp": message.get("edited_timestamp"),
            "reply_to_message_id": message.get("reply_to_message_id"),
            "last_fetched_at": message.get("last_fetched_at"),
        }
        existing = self.conn.execute(
            "SELECT * FROM messages WHERE platform = ? AND channel_id = ? AND msg_id = ?",
            (platform, message["channel_id"], message["msg_id"]),
        ).fetchone()
        columns = list(values)
        if existing is None:
            placeholders = ", ".join("?" for _ in columns)
            self.conn.execute(
                f"INSERT INTO messages ({', '.join(columns)}) VALUES ({placeholders})",
                [values[column] for column in columns],
            )
            return "inserted"

        # A failed context lookup yields None; never let it erase stored names.
        for column in ("guild_id", "guild_name", "channel_name"):
            if values[column] is None:
                values[column] = existing[column]

        semantic_columns = [column for column in columns if column != "last_fetched_at"]
        changed = any(existing[column] != values[column] for column in semantic_columns)
        update_columns = columns if changed else ["last_fetched_at"]
        assignments = ", ".join(f"{column} = ?" for column in update_columns)
        self.conn.execute(
            f"UPDATE messages SET {assignments} WHERE platform = ? AND channel_id = ? AND msg_id = ?",
            [values[column] for column in update_columns]
            + [platform, message["channel_id"], message["msg_id"]],
        )
        return "updated" if changed else "unchanged"

    def _upsert_attachments(self, records: list[dict]) -> None:
        for record in records:
            columns = list(record)
            placeholders = ", ".join("?" for _ in columns)
            update_columns = [
                column
                for column in columns
                if column not in {"channel_id", "message_id", "attachment_id", "download_status"}
            ]
            # Like message names: a re-fetch that lacks the guild or the thread
            # must not erase a stored one.
            keep_stored = {"guild_id", "thread_id"}
            assignments = ", ".join(
                f"{column} = COALESCE(excluded.{column}, attachments.{column})"
                if column in keep_stored
                else f"{column} = excluded.{column}"
                for column in update_columns
            )
            assignments += ", download_status = CASE "
            assignments += (
                "WHEN attachments.download_status = 'downloaded' "
                "AND attachments.sha256 IS NOT NULL THEN attachments.download_status "
                "ELSE excluded.download_status END"
            )
            self.conn.execute(
                f"""INSERT INTO attachments ({', '.join(columns)}) VALUES ({placeholders})
                    ON CONFLICT(channel_id, message_id, attachment_id)
                    DO UPDATE SET {assignments}""",
                [record[column] for column in columns],
            )

    def complete_forum_discovery(
        self,
        forum_id: str,
        threads: list[dict],
        discovered_at: str,
    ) -> None:
        """Persist one complete Forum discovery transaction."""
        with self.conn:
            for thread in threads:
                values = {
                    **thread,
                    "last_message_id": thread.get("last_message_id"),
                    "total_message_sent": thread.get("total_message_sent"),
                    "applied_tags_json": json.dumps(
                        thread.get("applied_tags", []), ensure_ascii=False
                    ),
                }
                self.conn.execute(
                    """INSERT INTO threads (
                           thread_id, guild_id, parent_id, name, type, owner_id,
                           last_message_id, message_count, total_message_sent,
                           archived, locked, archive_timestamp, applied_tags_json,
                           first_discovered_at, last_discovered_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(thread_id) DO UPDATE SET
                           guild_id = excluded.guild_id,
                           parent_id = excluded.parent_id,
                           name = excluded.name,
                           type = excluded.type,
                           owner_id = excluded.owner_id,
                           last_message_id = excluded.last_message_id,
                           message_count = excluded.message_count,
                           total_message_sent = excluded.total_message_sent,
                           archived = excluded.archived,
                           locked = excluded.locked,
                           archive_timestamp = excluded.archive_timestamp,
                           applied_tags_json = excluded.applied_tags_json,
                           last_discovered_at = excluded.last_discovered_at""",
                    (
                        values["thread_id"], values["guild_id"], values["parent_id"],
                        values["name"], values["type"], values.get("owner_id"),
                        values.get("last_message_id"), values.get("message_count"),
                        values.get("total_message_sent"), int(values["archived"]),
                        int(values["locked"]), values.get("archive_timestamp"),
                        values["applied_tags_json"], discovered_at, discovered_at,
                    ),
                )
                self.conn.execute(
                    """INSERT INTO sync_state (target_id, target_kind)
                       VALUES (?, 'thread')
                       ON CONFLICT(target_id) DO NOTHING""",
                    (thread["thread_id"],),
                )
            self.conn.execute(
                """INSERT INTO sync_state (
                       target_id, target_kind, discovery_complete,
                       discovery_completed_at, last_error
                   ) VALUES (?, 'forum', 1, ?, NULL)
                   ON CONFLICT(target_id) DO UPDATE SET
                       target_kind = 'forum',
                       discovery_complete = 1,
                       discovery_completed_at = excluded.discovery_completed_at,
                       last_error = NULL""",
                (forum_id, discovered_at),
            )

    def fill_missing_guild_name(self, guild_id: str, guild_name: str) -> int:
        """Name the stored rows of a guild that were written without its name."""
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE messages SET guild_name = ? WHERE guild_id = ? AND guild_name IS NULL",
                (guild_name, guild_id),
            )
        return cursor.rowcount

    def fill_missing_guild_id(self, channel_id: str, guild_id: str) -> int:
        """Set the guild on the stored rows of a channel that were written without it."""
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE messages SET guild_id = ? WHERE channel_id = ? AND guild_id IS NULL",
                (guild_id, channel_id),
            )
        return cursor.rowcount

    def fill_missing_attachment_thread_ids(self, parent_id: str) -> int:
        """Restore thread_id on attachments of a forum's threads; a thread is its own channel."""
        with self.conn:
            cursor = self.conn.execute(
                """UPDATE attachments SET thread_id = channel_id
                   WHERE thread_id IS NULL
                     AND channel_id IN (SELECT thread_id FROM threads WHERE parent_id = ?)""",
                (parent_id,),
            )
        return cursor.rowcount

    def list_threads(self, parent_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM threads WHERE parent_id = ? ORDER BY thread_id",
            (parent_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_sync_state(self, target_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM sync_state WHERE target_id = ?", (target_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_sync_state(self, target_id: str, target_kind: str, **changes: Any) -> None:
        allowed = {
            "history_before", "history_complete", "newest_message_id",
            "discovery_complete", "discovery_completed_at", "last_synced_at",
            "last_error",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"unsupported sync state fields: {sorted(unknown)}")
        with self.conn:
            self.conn.execute(
                """INSERT INTO sync_state (target_id, target_kind)
                   VALUES (?, ?)
                   ON CONFLICT(target_id) DO UPDATE SET target_kind = excluded.target_kind""",
                (target_id, target_kind),
            )
            if changes:
                assignments = ", ".join(f"{field} = ?" for field in changes)
                self.conn.execute(
                    f"UPDATE sync_state SET {assignments} WHERE target_id = ?",
                    [changes[field] for field in changes] + [target_id],
                )

    def list_attachments(
        self,
        *,
        channel_id: str | None = None,
        thread_ids: list[str] | None = None,
    ) -> list[dict]:
        query = "SELECT * FROM attachments WHERE 1=1"
        params: list[Any] = []
        if channel_id is not None:
            query += " AND channel_id = ?"
            params.append(channel_id)
        if thread_ids is not None:
            if not thread_ids:
                return []
            query += f" AND thread_id IN ({', '.join('?' for _ in thread_ids)})"
            params.extend(thread_ids)
        query += " ORDER BY channel_id, message_id, attachment_id"
        return [dict(row) for row in self.conn.execute(query, params)]

    def get_attachment(
        self, channel_id: str, message_id: str, attachment_id: str
    ) -> dict | None:
        row = self.conn.execute(
            """SELECT * FROM attachments
               WHERE channel_id = ? AND message_id = ? AND attachment_id = ?""",
            (channel_id, message_id, attachment_id),
        ).fetchone()
        return dict(row) if row else None

    def update_attachment_download(
        self,
        channel_id: str,
        message_id: str,
        attachment_id: str,
        *,
        status: str,
        local_path: str | None,
        downloaded_bytes: int | None,
        sha256: str | None,
        attempted_at: str,
        error: str | None,
    ) -> None:
        with self.conn:
            cursor = self.conn.execute(
                """UPDATE attachments SET
                       download_status = ?, local_path = ?, downloaded_bytes = ?,
                       sha256 = ?, last_attempt_at = ?, last_error = ?
                   WHERE channel_id = ? AND message_id = ? AND attachment_id = ?""",
                (
                    status, local_path, downloaded_bytes, sha256, attempted_at, error,
                    channel_id, message_id, attachment_id,
                ),
            )
            if cursor.rowcount != 1:
                raise LookupError(
                    f"attachment {channel_id}/{message_id}/{attachment_id} not found"
                )

    def resolve_channel_id(self, channel_str: str) -> str | None:
        """Resolve a channel string (name or ID) to a database channel_id.

        Returns None if not found in the database.
        """
        try:
            return self.resolve_channel(channel_str)["channel_id"]
        except ChannelResolutionError:
            return None

    def find_channels(self, channel_str: str) -> list[dict]:
        """Find candidate stored channels by ID, exact name, or partial name."""
        channels = self.get_channels()
        query = channel_str.lower()

        exact_id_matches = [c for c in channels if c["channel_id"] == channel_str]
        if exact_id_matches:
            return exact_id_matches

        exact_name_matches = [
            c
            for c in channels
            if c.get("channel_name") and c["channel_name"].lower() == query
        ]
        if exact_name_matches:
            return exact_name_matches

        return [
            c
            for c in channels
            if c.get("channel_name") and query in c["channel_name"].lower()
        ]

    def resolve_channel(self, channel_str: str) -> dict:
        """Resolve a stored channel, rejecting missing or ambiguous matches."""
        matches = self.find_channels(channel_str)
        if not matches:
            raise ChannelNotFoundError(channel_str)
        if len(matches) > 1:
            raise AmbiguousChannelError(channel_str, matches)
        return matches[0]

    def search(
        self,
        keyword: str,
        channel_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Search messages by keyword."""
        query = f"SELECT {_QUERY_COLUMNS} FROM messages WHERE content LIKE ?"
        params: list[Any] = [f"%{keyword}%"]
        if channel_id:
            query += " AND channel_id = ?"
            params.append(channel_id)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def get_recent(
        self,
        channel_id: str | None = None,
        hours: int | None = 24,
        limit: int = 500,
    ) -> list[dict]:
        """Get recent messages in chronological order."""
        return list(self.iter_recent(channel_id=channel_id, hours=hours, limit=limit))

    def iter_recent(
        self,
        channel_id: str | None = None,
        hours: int | None = 24,
        limit: int | None = 500,
    ) -> Iterator[dict]:
        """Yield the latest messages in chronological order without materializing them."""
        if limit is not None and limit <= 0:
            return

        if hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            query = "SELECT * FROM messages WHERE timestamp >= ?"
            params: list[Any] = [cutoff]
        else:
            query = "SELECT * FROM messages WHERE 1=1"
            params = []
        if channel_id:
            query += " AND channel_id = ?"
            params.append(channel_id)
        if limit is None:
            query += " ORDER BY timestamp ASC, msg_id ASC"
        else:
            query += " ORDER BY timestamp DESC, msg_id DESC LIMIT ?"
            params.append(limit)
            query = f"SELECT * FROM ({query}) ORDER BY timestamp ASC, msg_id ASC"
        for row in self.conn.execute(query, params):
            yield dict(row)

    def get_latest(
        self,
        channel_id: str | None = None,
        hours: int | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Get the most recent messages, returned in chronological order."""
        query = f"SELECT {_QUERY_COLUMNS} FROM messages WHERE 1=1"
        params: list[Any] = []
        if channel_id:
            query += " AND channel_id = ?"
            params.append(channel_id)
        if hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            query += " AND timestamp >= ?"
            params.append(cutoff)
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(query, params).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_today(
        self,
        channel_id: str | None = None,
        tz: tzinfo | None = None,
        limit: int = 5000,
        now: datetime | None = None,
    ) -> list[dict]:
        """Get today's messages (in local timezone)."""
        now_utc = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
        local_tz = tz or datetime.now().astimezone().tzinfo or timezone.utc
        today_local = now_utc.astimezone(local_tz).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff_utc = today_local.astimezone(timezone.utc).isoformat()

        query = f"SELECT {_QUERY_COLUMNS} FROM messages WHERE timestamp >= ?"
        params: list[Any] = [cutoff_utc]
        if channel_id:
            query += " AND channel_id = ?"
            params.append(channel_id)
        query += " ORDER BY channel_name, timestamp ASC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def get_channels(self) -> list[dict]:
        """Get all known channels with message counts."""
        rows = self.conn.execute(
            """SELECT channel_id, channel_name, guild_id, guild_name,
                      COUNT(*) as msg_count,
                      MIN(timestamp) as first_msg, MAX(timestamp) as last_msg
               FROM messages
               GROUP BY channel_id
               ORDER BY msg_count DESC"""
        ).fetchall()
        return [dict(r) for r in rows]

    def get_last_msg_id(self, channel_id: str) -> str | None:
        """Get the latest msg_id for a channel, used for incremental sync.

        msg_id is TEXT, so MAX() would compare lexicographically and return
        the wrong id when snowflakes differ in digit length; compare
        numerically instead. Snowflakes fit SQLite's signed 64-bit INTEGER
        until ~2084 (CAST saturates at 2**63-1 beyond that).
        """
        row = self.conn.execute(
            "SELECT msg_id FROM messages WHERE channel_id = ?"
            " ORDER BY CAST(msg_id AS INTEGER) DESC LIMIT 1",
            (channel_id,),
        ).fetchone()
        return row[0] if row else None

    def count(self, channel_id: str | None = None) -> int:
        if channel_id:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM messages WHERE channel_id = ?", (channel_id,)
            ).fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()
        return row[0]

    def delete_channel(self, channel_id: str) -> int:
        """Delete all messages for a channel. Returns number of deleted rows."""
        cursor = self.conn.execute(
            "DELETE FROM messages WHERE channel_id = ?", (channel_id,)
        )
        # Drop the scan checkpoints too, or the next full scan would trust them.
        self.conn.execute("DELETE FROM attachments WHERE channel_id = ?", (channel_id,))
        self.conn.execute("DELETE FROM sync_state WHERE target_id = ?", (channel_id,))
        self.conn.commit()
        return cursor.rowcount

    def top_senders(
        self,
        channel_id: str | None = None,
        hours: int | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Get most active senders."""
        conditions = ["sender_name IS NOT NULL"]
        params: list[Any] = []
        if channel_id:
            conditions.append("channel_id = ?")
            params.append(channel_id)
        if hours:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            conditions.append("timestamp >= ?")
            params.append(cutoff)

        where = " AND ".join(conditions)
        rows = self.conn.execute(
            f"""SELECT COALESCE(MAX(sender_name), 'Unknown') as sender_name,
                       sender_id,
                       COUNT(*) as msg_count,
                       MIN(timestamp) as first_msg, MAX(timestamp) as last_msg
                FROM messages WHERE {where}
                GROUP BY COALESCE(sender_id, sender_name)
                ORDER BY msg_count DESC
                LIMIT ?""",
            params + [limit],
        ).fetchall()
        return [dict(r) for r in rows]

    def timeline(
        self,
        channel_id: str | None = None,
        hours: int | None = None,
        granularity: str = "day",
    ) -> list[dict]:
        """Get message count grouped by time period."""
        if granularity == "hour":
            time_expr = "substr(timestamp, 1, 13)"  # YYYY-MM-DDTHH
        else:
            time_expr = "substr(timestamp, 1, 10)"  # YYYY-MM-DD

        conditions = ["1=1"]
        params: list[Any] = []
        if channel_id:
            conditions.append("channel_id = ?")
            params.append(channel_id)
        if hours:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
            conditions.append("timestamp >= ?")
            params.append(cutoff)

        where = " AND ".join(conditions)
        rows = self.conn.execute(
            f"""SELECT {time_expr} as period, COUNT(*) as msg_count
                FROM messages WHERE {where}
                GROUP BY period
                ORDER BY period ASC""",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self):
        self.conn.close()
