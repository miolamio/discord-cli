from __future__ import annotations

from datetime import datetime, timedelta, timezone

from discord_cli.db import MessageDB
from discord_cli.message_data import canonicalize_message
from tests.fixtures.discord_messages import complete_message


def test_get_latest_returns_latest_messages_in_chronological_order(seeded_db: MessageDB):
    messages = seeded_db.get_latest(limit=2)

    assert [m["msg_id"] for m in messages] == ["101", "102"]
    assert [m["content"] for m in messages] == ["second message", "third message"]


def test_get_today_uses_provided_timezone(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    with MessageDB() as db:
        db.insert_batch(
            [
                {
                    "msg_id": "1",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_name": "Alice",
                    "content": "before local midnight",
                    "timestamp": datetime(2026, 3, 9, 15, 59, tzinfo=timezone.utc),
                },
                {
                    "msg_id": "2",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_name": "Bob",
                    "content": "after local midnight",
                    "timestamp": datetime(2026, 3, 9, 16, 1, tzinfo=timezone.utc),
                },
            ]
        )

        messages = db.get_today(
            tz=timezone(timedelta(hours=8)),
            now=datetime(2026, 3, 10, 4, 0, tzinfo=timezone.utc),
        )

    assert [m["msg_id"] for m in messages] == ["2"]


def test_get_recent_returns_latest_messages_in_chronological_order(seeded_db: MessageDB):
    messages = seeded_db.get_recent(hours=None, limit=2)

    assert [m["msg_id"] for m in messages] == ["101", "102"]


def test_iter_recent_yields_latest_messages_in_chronological_order(seeded_db: MessageDB):
    messages = list(seeded_db.iter_recent(hours=None, limit=2))

    assert [m["msg_id"] for m in messages] == ["101", "102"]


def test_iter_recent_without_limit_yields_all_messages(seeded_db: MessageDB):
    messages = list(seeded_db.iter_recent(hours=None, limit=None))

    assert [m["msg_id"] for m in messages] == ["100", "101", "102"]


def test_iter_recent_uses_msg_id_to_break_timestamp_ties(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    timestamp = "2026-03-10T01:00:00+00:00"

    with MessageDB() as db:
        db.insert_batch(
            [
                {"msg_id": msg_id, "channel_id": "c-1", "content": msg_id, "timestamp": timestamp}
                for msg_id in ["3", "1", "2"]
            ]
        )

        all_messages = list(db.iter_recent(channel_id="c-1", hours=None, limit=None))
        limited_messages = list(db.iter_recent(channel_id="c-1", hours=None, limit=2))

    assert [message["msg_id"] for message in all_messages] == ["1", "2", "3"]
    assert [message["msg_id"] for message in limited_messages] == ["2", "3"]


def test_iter_recent_consumes_cursor_lazily():
    class Cursor:
        def __init__(self):
            self.rows = iter([{"msg_id": "100"}, {"msg_id": "101"}])
            self.consumed = 0

        def __iter__(self):
            return self

        def __next__(self):
            row = next(self.rows)
            self.consumed += 1
            return row

    class Connection:
        def __init__(self):
            self.cursor = Cursor()

        def execute(self, query, params):
            return self.cursor

    db = object.__new__(MessageDB)
    db.conn = Connection()
    messages = db.iter_recent(hours=None, limit=2)

    assert db.conn.cursor.consumed == 0
    assert next(messages)["msg_id"] == "100"
    assert db.conn.cursor.consumed == 1


def test_top_senders_groups_by_sender_id_not_name(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    with MessageDB() as db:
        db.insert_batch(
            [
                {
                    "msg_id": "1",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_id": "u-1",
                    "sender_name": "Alex",
                    "content": "hello",
                    "timestamp": datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc),
                },
                {
                    "msg_id": "2",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_id": "u-2",
                    "sender_name": "Alex",
                    "content": "world",
                    "timestamp": datetime(2026, 3, 10, 2, 0, tzinfo=timezone.utc),
                },
            ]
        )

        top = db.top_senders(limit=10)

    assert len(top) == 2
    assert {row["sender_id"] for row in top} == {"u-1", "u-2"}


def test_schema_migration_adds_lossless_message_and_archive_tables(tmp_path):
    db_path = tmp_path / "messages.db"

    with MessageDB(db_path) as db:
        message_columns = {
            row["name"] for row in db.conn.execute("PRAGMA table_info(messages)")
        }
        tables = {
            row["name"]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert {
        "message_type",
        "author_bot",
        "webhook_id",
        "application_id",
        "edited_timestamp",
        "reply_to_message_id",
        "last_fetched_at",
    } <= message_columns
    assert {"threads", "attachments", "sync_state"} <= tables


def test_strict_upsert_backfills_raw_and_tracks_semantic_changes(tmp_path):
    db_path = tmp_path / "messages.db"
    raw = complete_message()
    first = canonicalize_message(
        raw, {}, observed_at=datetime(2026, 7, 29, 0, 30, tzinfo=timezone.utc)
    )
    second = canonicalize_message(
        raw, {}, observed_at=datetime(2026, 7, 29, 0, 31, tzinfo=timezone.utc)
    )
    changed_raw = complete_message()
    changed_raw["embeds"][0]["fields"][0]["value"] = "+0.030 SOL | $2.20 USD"
    changed = canonicalize_message(
        changed_raw, {}, observed_at=datetime(2026, 7, 29, 0, 32, tzinfo=timezone.utc)
    )

    with MessageDB(db_path) as db:
        db.conn.execute(
            """INSERT INTO messages (channel_id, msg_id, content, timestamp, raw_json)
               VALUES (?, ?, ?, ?, NULL)""",
            (first["channel_id"], first["msg_id"], "[embed: title]", first["timestamp"].isoformat()),
        )
        db.conn.commit()

        backfill_stats = db.upsert_messages_strict([first])
        unchanged_stats = db.upsert_messages_strict([second])
        update_stats = db.upsert_messages_strict([changed])
        row = dict(
            db.conn.execute(
                "SELECT * FROM messages WHERE channel_id = ? AND msg_id = ?",
                (first["channel_id"], first["msg_id"]),
            ).fetchone()
        )

    assert backfill_stats.inserted == 0
    assert backfill_stats.updated == 1
    assert backfill_stats.unchanged == 0
    assert unchanged_stats.inserted == 0
    assert unchanged_stats.updated == 0
    assert unchanged_stats.unchanged == 1
    assert update_stats.updated == 1
    assert row["last_fetched_at"] == "2026-07-29T00:32:00+00:00"
    assert "+0.030 SOL | $2.20 USD" in row["raw_json"]
    assert db_path.exists()


def test_forum_discovery_persists_threads_and_independent_sync_states(tmp_path):
    threads = [
        {
            "thread_id": "101",
            "guild_id": "g-1",
            "parent_id": "f-1",
            "name": "first",
            "type": 11,
            "owner_id": "u-1",
            "archived": False,
            "locked": False,
            "archive_timestamp": None,
            "message_count": 3,
            "member_count": 2,
        },
        {
            "thread_id": "102",
            "guild_id": "g-1",
            "parent_id": "f-1",
            "name": "second",
            "type": 11,
            "owner_id": "u-2",
            "archived": True,
            "locked": True,
            "archive_timestamp": "2026-07-28T10:00:00+00:00",
            "message_count": 9,
            "member_count": 4,
        },
    ]

    with MessageDB(tmp_path / "messages.db") as db:
        db.complete_forum_discovery("f-1", threads, "2026-07-29T01:00:00+00:00")
        stored = db.list_threads("f-1")
        forum_state = db.get_sync_state("f-1")
        thread_states = [db.get_sync_state(item["thread_id"]) for item in stored]

    assert [item["thread_id"] for item in stored] == ["101", "102"]
    assert forum_state["target_kind"] == "forum"
    assert forum_state["discovery_complete"] == 1
    assert forum_state["discovery_completed_at"] == "2026-07-29T01:00:00+00:00"
    assert [state["target_kind"] for state in thread_states] == ["thread", "thread"]
    assert [state["history_complete"] for state in thread_states] == [0, 0]


def test_attachment_download_result_is_persisted(tmp_path):
    message = canonicalize_message(complete_message(), {})

    with MessageDB(tmp_path / "messages.db") as db:
        db.upsert_messages_strict([message])
        record = db.list_attachments(channel_id=message["channel_id"])[0]
        db.update_attachment_download(
            record["channel_id"],
            record["message_id"],
            record["attachment_id"],
            status="downloaded",
            local_path="attachments/image.png",
            downloaded_bytes=4242,
            sha256="a" * 64,
            attempted_at="2026-07-29T01:00:00+00:00",
            error=None,
        )
        updated = db.list_attachments(channel_id=message["channel_id"])[0]

    assert updated["download_status"] == "downloaded"
    assert updated["local_path"] == "attachments/image.png"
    assert updated["downloaded_bytes"] == 4242
    assert updated["sha256"] == "a" * 64


def test_get_last_msg_id_compares_snowflakes_numerically(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    with MessageDB() as db:
        db.insert_batch(
            [
                {
                    # 18 digits: largest as text, older as a number
                    "msg_id": "999999999999999999",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_name": "Alice",
                    "content": "older message",
                    "timestamp": datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc),
                },
                {
                    # 19 digits: the latest snowflake
                    "msg_id": "1470194445839503420",
                    "channel_id": "c-1",
                    "channel_name": "general",
                    "sender_name": "Bob",
                    "content": "newer message",
                    "timestamp": datetime(2026, 3, 10, 2, 0, tzinfo=timezone.utc),
                },
            ]
        )

        assert db.get_last_msg_id("c-1") == "1470194445839503420"


def test_get_last_msg_id_returns_none_for_unknown_channel(seeded_db: MessageDB):
    assert seeded_db.get_last_msg_id("c-nonexistent") is None


def _context_message(**overrides):
    message = {
        "msg_id": "500",
        "channel_id": "c-1",
        "guild_id": "g-1",
        "guild_name": "Dev",
        "channel_name": "general",
        "sender_name": "Alice",
        "content": "hello",
        "timestamp": datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc),
    }
    message.update(overrides)
    return message


def test_refetch_without_context_keeps_stored_guild_and_channel_names(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    with MessageDB() as db:
        db.insert_batch([_context_message()])
        db.insert_batch(
            [_context_message(guild_id=None, guild_name=None, channel_name=None, content="edited")]
        )

        row = db.conn.execute("SELECT * FROM messages WHERE msg_id = '500'").fetchone()

    assert row["content"] == "edited"
    assert (row["guild_id"], row["guild_name"], row["channel_name"]) == ("g-1", "Dev", "general")


def test_delete_channel_drops_scan_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    with MessageDB() as db:
        db.insert_batch([_context_message()])
        db.update_sync_state("c-1", "channel", history_complete=1, newest_message_id="500")

        assert db.delete_channel("c-1") == 1
        assert db.get_sync_state("c-1") is None
