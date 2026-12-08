from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from click.testing import CliRunner

from discord_cli import client as client_module
from discord_cli.cli import discord_cmds
from discord_cli.cli.main import cli
from discord_cli.attachments import DownloadResult
from discord_cli.db import MessageDB
from discord_cli.message_data import canonicalize_message
from tests.fixtures.discord_messages import complete_message


def test_tail_fetch_once_enriches_and_stores_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        assert channel_id == "c-1"
        assert after == "100"
        assert limit == 10
        return [
            {
                "msg_id": "101",
                "channel_id": "c-1",
                "sender_id": "u-1",
                "sender_name": "Alice",
                "content": "hello live",
                "timestamp": datetime(2026, 3, 10, 4, 0, tzinfo=timezone.utc),
            }
        ]

    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    with MessageDB() as db:
        messages, last_id, inserted = asyncio.run(
            discord_cmds._tail_fetch_once(
                object(),
                db,
                "c-1",
                after="100",
                fetch_limit=10,
                context={"channel_name": "general", "guild_name": "Dev", "guild_id": "g-1"},
                store=True,
            )
        )
        stored = db.get_latest(channel_id="c-1", limit=10)

    assert [m["msg_id"] for m in messages] == ["101"]
    assert last_id == "101"
    assert inserted == 1
    assert stored[0]["channel_name"] == "general"
    assert stored[0]["guild_name"] == "Dev"


def test_dc_tail_once_prints_snapshot(seeded_db: MessageDB, monkeypatch):
    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "c-general", "name": "general", "guild_id": "g-1"}

    class FakeClient:
        async def get(self, path):
            if path == "/channels/c-general":
                return FakeResponse()
            raise AssertionError(path)

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    async def fake_get_guild_info(client, guild_id):
        assert guild_id == "g-1"
        return {"id": "g-1", "name": "Dev"}

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        assert channel_id == "c-general"
        assert limit == 2
        return [
            {
                "msg_id": "201",
                "channel_id": "c-general",
                "sender_id": "u-1",
                "sender_name": "Alice",
                "content": "live one",
                "timestamp": datetime(2026, 3, 10, 5, 0, tzinfo=timezone.utc),
            },
            {
                "msg_id": "202",
                "channel_id": "c-general",
                "sender_id": "u-2",
                "sender_name": "Bob",
                "content": "live two",
                "timestamp": datetime(2026, 3, 10, 5, 1, tzinfo=timezone.utc),
            },
        ]

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    runner = CliRunner()
    result = runner.invoke(cli, ["dc", "tail", "c-general", "--once", "-n", "2", "--no-store"])

    assert result.exit_code == 0
    assert "live one" in result.output
    assert "live two" in result.output
    assert "Watching" not in result.output


def test_dc_history_passes_before_boundary(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    received = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "c-1", "name": "general", "guild_id": "g-1"}

    class FakeClient:
        async def get(self, path):
            if path == "/channels/c-1":
                return FakeResponse()
            raise AssertionError(path)

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    async def fake_get_guild_info(client, guild_id):
        return {"id": guild_id, "name": "Dev"}

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        received.update(channel_id=channel_id, limit=limit, after=after, before=before)
        return []

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    result = CliRunner().invoke(
        cli,
        ["dc", "history", "c-1", "--before", "99", "-n", "25", "--json"],
    )

    assert result.exit_code == 0
    assert received == {"channel_id": "c-1", "limit": 25, "after": None, "before": "99"}

    received.clear()
    result = CliRunner().invoke(cli, ["dc", "history", "c-1", "-n", "25", "--json"])

    assert result.exit_code == 0
    assert received == {"channel_id": "c-1", "limit": 25, "after": None, "before": None}


def test_dc_history_preserves_embeds_and_downloads_attachments(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    attachments_dir = tmp_path / "attachments"
    monkeypatch.setenv("DB_PATH", str(db_path))
    body = b"fixture-image"
    raw = complete_message()
    raw["attachments"][0]["size"] = len(body)

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_context(client, channel_id):
        return {
            "channel_name": "success",
            "guild_name": "SolanaMevBot",
            "guild_id": "1237629347674853482",
        }

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        return [canonicalize_message(raw, {"channel_id": channel_id})]

    async def fake_download(attachment, destination_root):
        path = (
            Path(destination_root)
            / attachment["channel_id"]
            / attachment["message_id"]
            / f'{attachment["attachment_id"]}-image.png'
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return DownloadResult(
            status="downloaded",
            local_path=path,
            downloaded_bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
        )

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "_fetch_channel_context", fake_context)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(discord_cmds, "download_attachment", fake_download, raising=False)

    result = CliRunner().invoke(
        cli,
        [
            "dc", "history", raw["channel_id"], "-n", "1",
            "--attachments-dir", str(attachments_dir), "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["data"]["attachments_downloaded"] == 1
    with MessageDB(db_path) as db:
        stored = next(db.iter_recent(channel_id=raw["channel_id"], hours=None, limit=1))
        attachment = db.list_attachments(channel_id=raw["channel_id"])[0]
    assert json.loads(stored["raw_json"])["embeds"] == raw["embeds"]
    assert attachment["download_status"] == "downloaded"
    assert Path(attachment["local_path"]).read_bytes() == body


def test_persist_messages_skips_verified_downloaded_attachment(tmp_path, monkeypatch):
    body = b"fixture-image"
    raw = complete_message()
    raw["attachments"] = [raw["attachments"][0]]
    message = canonicalize_message(raw, {})
    calls = 0

    async def fake_download(attachment, destination_root):
        nonlocal calls
        calls += 1
        path = (
            Path(destination_root)
            / attachment["channel_id"]
            / attachment["message_id"]
            / f'{attachment["attachment_id"]}-image.png'
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return DownloadResult(
            status="downloaded",
            local_path=path,
            downloaded_bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
        )

    monkeypatch.setattr(discord_cmds, "download_attachment", fake_download)

    with MessageDB(tmp_path / "messages.db") as db:
        first = asyncio.run(
            discord_cmds._persist_messages(db, [message], attachments_dir=tmp_path)
        )
        second = asyncio.run(
            discord_cmds._persist_messages(db, [message], attachments_dir=tmp_path)
        )

    assert first[1:] == (1, 0)
    assert second[1:] == (0, 0)
    assert calls == 1


def test_forum_cli_discovers_and_syncs_threads(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    forum = {
        "id": "f-1", "guild_id": "g-1", "name": "smb-tools", "type": 15
    }
    threads = [
        {
            "thread_id": "101", "guild_id": "g-1", "parent_id": "f-1",
            "name": "post-101", "type": 11, "owner_id": "u-1",
            "archived": False, "locked": False, "archive_timestamp": None,
            "message_count": 1, "member_count": 1,
        },
        {
            "thread_id": "102", "guild_id": "g-1", "parent_id": "f-1",
            "name": "post-102", "type": 11, "owner_id": "u-2",
            "archived": True, "locked": False,
            "archive_timestamp": "2026-07-28T10:00:00+00:00",
            "message_count": 1, "member_count": 1,
        },
    ]
    sync_order = []
    history_seen = set()

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_discover(client, forum_id):
        assert forum_id == "f-1"
        return forum, threads

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        sync_order.append(channel_id)
        if after is not None or before is not None or channel_id in history_seen:
            return []
        history_seen.add(channel_id)
        raw = complete_message()
        raw["id"] = channel_id
        raw["channel_id"] = channel_id
        raw["attachments"] = []
        return [canonicalize_message(raw, {"channel_id": channel_id})]

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    async def fake_get_guild_info(client, guild_id):
        assert guild_id == "g-1"
        return {"id": guild_id, "name": "Dev"}

    monkeypatch.setattr(discord_cmds, "discover_forum_threads", fake_discover, raising=False)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)

    runner = CliRunner()
    discovered = runner.invoke(cli, ["dc", "forum-posts", "f-1", "--json"])
    synced = runner.invoke(cli, ["dc", "forum-sync", "f-1", "--json"])

    assert discovered.exit_code == 0, discovered.output
    assert [item["thread_id"] for item in json.loads(discovered.output)["data"]["threads"]] == ["101", "102"]
    assert synced.exit_code == 0, synced.output
    assert sync_order == ["101", "101", "101", "102", "102", "102"]
    with MessageDB(db_path) as db:
        assert [item["thread_id"] for item in db.list_threads("f-1")] == ["101", "102"]
        assert db.count("101") == 1
        assert db.count("102") == 1
        rows = db.get_latest(channel_id="101", limit=1) + db.get_latest(channel_id="102", limit=1)
    assert [row["guild_name"] for row in rows] == ["Dev", "Dev"]


def test_forum_sync_refresh_restarts_each_discovered_thread(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    forum = {
        "id": "f-1", "guild_id": "g-1", "name": "smb-tools", "type": 15
    }
    threads = [
        {
            "thread_id": "101", "guild_id": "g-1", "parent_id": "f-1",
            "name": "post-101", "type": 11, "owner_id": "u-1",
            "archived": False, "locked": False, "archive_timestamp": None,
            "message_count": 1, "member_count": 1,
        },
    ]
    refresh_values = []

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_discover(client, forum_id):
        assert forum_id == "f-1"
        return forum, threads

    async def fake_sync_target_all(
        client, db, target_id, *, target_kind, context, attachments_dir, refresh=False
    ):
        refresh_values.append((target_id, refresh))
        return {
            "fetched_messages": 0,
            "attachments_failed": 0,
        }

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    async def fake_get_guild_info(client, guild_id):
        return None

    monkeypatch.setattr(discord_cmds, "discover_forum_threads", fake_discover)
    monkeypatch.setattr(discord_cmds, "_sync_target_all", fake_sync_target_all)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)

    result = CliRunner().invoke(
        cli, ["dc", "forum-sync", "f-1", "--refresh", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert refresh_values == [("101", True)]


def test_dc_history_all_pages_until_both_boundaries_and_checkpoints(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    calls = []

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_context(client, channel_id):
        return {"channel_name": "chinese", "guild_name": "SMB", "guild_id": "g-1"}

    def message(message_id):
        raw = complete_message()
        raw["id"] = message_id
        raw["channel_id"] = "c-1"
        raw["attachments"] = []
        return canonicalize_message(raw, {"channel_id": "c-1"})

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        calls.append((limit, after, before))
        if after is not None:
            return []
        if before is None:
            return [message("201"), message("202")]
        if before == "201":
            return [message("101")]
        if before == "101":
            return []
        raise AssertionError((after, before))

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "_fetch_channel_context", fake_context)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    result = CliRunner().invoke(cli, ["dc", "history", "c-1", "--all", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    assert payload["fetched_messages"] == 3
    assert payload["history_boundary_reached"] is True
    assert payload["current_boundary_reached"] is True
    assert calls == [
        (100, None, None),
        (100, None, "201"),
        (100, None, "101"),
        (100, "202", None),
    ]
    with MessageDB(db_path) as db:
        assert db.count("c-1") == 3
        state = db.get_sync_state("c-1")
    assert state["history_complete"] == 1
    assert state["history_before"] == "101"
    assert state["newest_message_id"] == "202"


def test_failed_attachment_recovery_refetches_message_and_updates_evidence(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    attachments_dir = tmp_path / "attachments"
    raw = complete_message()
    raw["attachments"] = [raw["attachments"][0]]
    message = canonicalize_message(raw, {})
    body = b"converted-image"
    refetched = []

    async def fake_fetch_message_raw(client, channel_id, message_id):
        refetched.append((channel_id, message_id))
        return raw

    async def fake_download(attachment, destination_root):
        path = Path(destination_root) / channel_id / message_id / "attachment-image.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return DownloadResult(
            status="downloaded",
            local_path=path,
            downloaded_bytes=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
        )

    channel_id = message["channel_id"]
    message_id = message["msg_id"]
    monkeypatch.setattr(discord_cmds, "fetch_message_raw", fake_fetch_message_raw, raising=False)
    monkeypatch.setattr(discord_cmds, "download_attachment", fake_download)

    with MessageDB(db_path) as db:
        db.upsert_messages_strict([message])
        record = db.list_attachments(channel_id=channel_id)[0]
        db.update_attachment_download(
            channel_id,
            message_id,
            record["attachment_id"],
            status="failed",
            local_path=None,
            downloaded_bytes=None,
            sha256=None,
            attempted_at="2026-07-29T01:00:00+00:00",
            error="http_status:403",
        )
        downloaded, failed = asyncio.run(
            discord_cmds._recover_target_attachments(
                object(),
                db,
                channel_id,
                context={"channel_id": channel_id, "channel_name": "chinese"},
                attachments_dir=attachments_dir,
            )
        )
        updated = db.list_attachments(channel_id=channel_id)[0]

    assert refetched == [(channel_id, message_id)]
    assert (downloaded, failed) == (1, 0)
    assert updated["download_status"] == "downloaded"
    assert updated["downloaded_bytes"] == len(body)
    assert updated["sha256"] == hashlib.sha256(body).hexdigest()


def test_attachment_recovery_redownloads_corrupt_completed_file(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    attachments_dir = tmp_path / "attachments"
    raw = complete_message()
    raw["attachments"] = [raw["attachments"][0]]
    message = canonicalize_message(raw, {})
    channel_id = message["channel_id"]
    message_id = message["msg_id"]
    attachment_id = message["attachment_records"][0]["attachment_id"]
    stored_path = attachments_dir / channel_id / message_id / f"{attachment_id}-image.png"
    stored_path.parent.mkdir(parents=True)
    stored_path.write_bytes(b"corrupt")
    replacement = b"replacement-image"
    refetched = []

    async def fake_fetch_message_raw(client, fetched_channel_id, fetched_message_id):
        refetched.append((fetched_channel_id, fetched_message_id))
        return raw

    async def fake_download(attachment, destination_root):
        stored_path.write_bytes(replacement)
        return DownloadResult(
            status="downloaded",
            local_path=stored_path,
            downloaded_bytes=len(replacement),
            sha256=hashlib.sha256(replacement).hexdigest(),
        )

    monkeypatch.setattr(discord_cmds, "fetch_message_raw", fake_fetch_message_raw)
    monkeypatch.setattr(discord_cmds, "download_attachment", fake_download)

    with MessageDB(db_path) as db:
        db.upsert_messages_strict([message])
        db.update_attachment_download(
            channel_id,
            message_id,
            attachment_id,
            status="downloaded",
            local_path=str(stored_path),
            downloaded_bytes=len(b"original"),
            sha256=hashlib.sha256(b"original").hexdigest(),
            attempted_at="2026-07-29T01:00:00+00:00",
            error=None,
        )
        downloaded, failed = asyncio.run(
            discord_cmds._recover_target_attachments(
                object(),
                db,
                channel_id,
                context={"channel_id": channel_id, "channel_name": "chinese"},
                attachments_dir=attachments_dir,
            )
        )
        updated = db.list_attachments(channel_id=channel_id)[0]

    assert refetched == [(channel_id, message_id)]
    assert (downloaded, failed) == (1, 0)
    assert updated["downloaded_bytes"] == len(replacement)
    assert updated["sha256"] == hashlib.sha256(replacement).hexdigest()


def test_dc_sync_all_discovers_channels_from_api(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    class FakeClient:
        pass

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    async def fake_list_guilds(client):
        assert isinstance(client, FakeClient)
        return [{"id": "g-1", "name": "Dev", "owner": False}]

    async def fake_list_channels(client, guild_id):
        assert guild_id == "g-1"
        return [
            {"id": "c-1", "name": "general", "type": 0, "position": 1},
            {"id": "f-1", "name": "forum", "type": 15, "position": 2},
        ]

    with MessageDB() as db:  # a row an earlier sync-all stored without the guild
        db.insert_batch([{
            "msg_id": "100", "channel_id": "c-1", "content": "old",
            "timestamp": datetime(2026, 3, 10, 4, 0, tzinfo=timezone.utc),
        }])

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        assert channel_id == "c-1"
        assert after == "100"
        return [
            {
                "msg_id": "101",
                "channel_id": "c-1",
                "sender_id": "u-1",
                "sender_name": "Alice",
                "content": "bootstrapped",
                "timestamp": datetime(2026, 3, 10, 5, 0, tzinfo=timezone.utc),
            }
        ]

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "list_guilds", fake_list_guilds)
    monkeypatch.setattr(discord_cmds, "list_channels", fake_list_channels)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    runner = CliRunner()
    result = runner.invoke(cli, ["dc", "sync-all", "-n", "50"])

    assert result.exit_code == 0
    assert "Discovered 1 channels across 1 guilds" in result.output
    assert "+1" in result.output

    with MessageDB() as db:
        stored = db.get_latest(channel_id="c-1", limit=10)

    assert [msg["msg_id"] for msg in stored] == ["100", "101"]
    assert [msg["guild_id"] for msg in stored] == ["g-1", "g-1"]
    assert stored[1]["guild_name"] == "Dev"
    assert stored[1]["channel_name"] == "general"


def test_dc_tail_jsonl_emits_complete_machine_readable_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "c-general", "name": "general", "guild_id": "g-1"}

    class FakeClient:
        async def get(self, path):
            if path == "/channels/c-general":
                return FakeResponse()
            raise AssertionError(path)

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    async def fake_get_guild_info(client, guild_id):
        assert guild_id == "g-1"
        return {"id": "g-1", "name": "Dev"}

    long_url = "https://example.com/article?" + "value=" + "x" * 400

    async def fake_get(client, path, **params):
        assert path == "/channels/c-general/messages"
        assert params == {"limit": 1}
        return [
            {
                "id": "201",
                "author": {"id": "u-1", "global_name": "爱丽丝"},
                "content": f"第一行\n第二行\n{long_url}",
                "attachments": [],
                "embeds": [{"title": "Chart"}],
                "timestamp": "2026-03-10T05:00:00+00:00",
            }
        ]

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)
    monkeypatch.setattr(client_module, "_get", fake_get)

    result = CliRunner().invoke(
        cli,
        ["dc", "tail", "c-general", "--jsonl", "--once", "-n", "1", "--no-store"],
    )

    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "version": 1,
        "type": "message",
        "msg_id": "201",
        "channel_id": "c-general",
        "sender_id": "u-1",
        "sender_name": "爱丽丝",
        "content": f"第一行\n第二行\n{long_url}",
        "timestamp": "2026-03-10T05:00:00+00:00",
        "guild_id": "g-1",
        "guild_name": "Dev",
        "channel_name": "general",
    }
    assert "[embed" not in result.stdout


def test_dc_tail_jsonl_keeps_baseline_and_diagnostics_off_stdout(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "c-general", "name": "general", "guild_id": None}

    class FakeClient:
        async def get(self, path):
            assert path == "/channels/c-general"
            return FakeResponse()

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    calls = 0

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            assert limit == 1
            assert after is None
            msg_id, content = "200", "baseline"
        else:
            assert limit == 5
            assert after == "200"
            msg_id, content = "201", "polled"
        return [
            {
                "msg_id": msg_id,
                "channel_id": channel_id,
                "sender_id": "u-1",
                "sender_name": "Alice",
                "content": content,
                "timestamp": datetime(2026, 3, 10, 5, calls, tzinfo=timezone.utc),
            }
        ]

    async def stop_after_poll(interval):
        assert interval == 0.5
        raise KeyboardInterrupt

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(discord_cmds.asyncio, "sleep", stop_after_poll)

    result = CliRunner().invoke(
        cli,
        ["dc", "tail", "c-general", "--jsonl", "-n", "0", "--poll-limit", "5", "--interval", "0.5"],
    )

    assert result.exit_code == 0
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert [event["msg_id"] for event in events] == ["201"]
    assert "baseline" not in result.stdout
    assert "Watching" not in result.stdout
    assert "+1 stored" not in result.stdout
    assert "Watching" in result.stderr
    assert "+1 stored" in result.stderr


class _DiagnoseResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _diagnose_client(routes):
    class FakeClient:
        async def get(self, path):
            if path not in routes:
                raise AssertionError(path)
            return _DiagnoseResponse(*routes[path])

    @asynccontextmanager
    async def fake_get_client():
        yield FakeClient()

    return fake_get_client


def test_dc_diagnose_reports_channels_permission_failure(monkeypatch):
    routes = {
        "/users/@me": (200, {"id": "u-1", "username": "alice", "global_name": "Alice"}),
        "/users/@me/guilds": (200, [{"id": "g-1", "name": "cross-seed"}]),
        "/guilds/g-1": (200, {"id": "g-1", "name": "cross-seed"}),
        "/guilds/g-1/members/u-1": (200, {"roles": ["r-1"], "nick": None}),
        "/guilds/g-1/channels": (403, {"message": "Missing Access"}),
    }
    monkeypatch.setattr(discord_cmds, "get_client", _diagnose_client(routes))

    result = CliRunner().invoke(cli, ["dc", "diagnose", "cross-seed", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["resolved_guild"] == {"id": "g-1", "name": "cross-seed", "via": "users/@me/guilds"}
    assert data["member_probe"] == {"status_code": 200, "role_count": 1, "nick": None}
    assert data["channels_probe"] == {"status_code": 403}
    assert any("lacks permission to list guild channels" in hint for hint in data["hints"])


def test_dc_diagnose_reports_unknown_guild_name(monkeypatch):
    routes = {
        "/users/@me": (200, {"id": "u-1", "username": "alice"}),
        "/users/@me/guilds": (200, [{"id": "g-1", "name": "Dev"}]),
    }
    monkeypatch.setattr(discord_cmds, "get_client", _diagnose_client(routes))

    result = CliRunner().invoke(cli, ["dc", "diagnose", "nowhere", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)["data"]
    assert data["resolved_guild"]["via"] == "unresolved"
    assert "guild_probe" not in data
    assert data["hints"] == ["Guild name did not match any guild returned by /users/@me/guilds."]


def test_dc_diagnose_fails_with_error_envelope_on_rejected_token(monkeypatch):
    routes = {"/users/@me": (401, {"message": "401: Unauthorized"})}
    monkeypatch.setattr(discord_cmds, "get_client", _diagnose_client(routes))

    result = CliRunner().invoke(cli, ["dc", "diagnose", "Dev", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "auth_probe_failed"
    assert payload["error"]["details"]["users_me"] == {"status_code": 401}


def test_dc_diagnose_does_not_claim_membership_for_unlisted_guild_id(monkeypatch):
    routes = {
        "/users/@me": (200, {"id": "u-1", "username": "alice"}),
        "/users/@me/guilds": (200, [{"id": "1", "name": "Dev"}]),
        "/guilds/999": (403, {}),
        "/guilds/999/members/u-1": (403, {}),
        "/guilds/999/channels": (403, {}),
    }
    monkeypatch.setattr(discord_cmds, "get_client", _diagnose_client(routes))

    result = CliRunner().invoke(cli, ["dc", "diagnose", "999", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)["data"]
    assert data["hints"] == ["Guild ID was not present in /users/@me/guilds for this token."]


def test_full_scan_resumes_forward_from_confirmed_boundary_not_highest_stored_id(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    forward_cursors: list[str | None] = []

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        if after is not None:
            forward_cursors.append(after)
        return []

    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)

    with MessageDB() as db:
        db.update_sync_state(
            "c-1", "channel", history_before="50", history_complete=1, newest_message_id="100"
        )
        # Stored by `dc tail` after a gap: must not become the scan cursor.
        db.insert_batch(
            [
                {
                    "msg_id": "900",
                    "channel_id": "c-1",
                    "content": "late",
                    "timestamp": datetime(2026, 3, 10, 5, 0, tzinfo=timezone.utc),
                }
            ]
        )
        asyncio.run(
            discord_cmds._sync_target_all(
                None,
                db,
                "c-1",
                target_kind="channel",
                context={},
                attachments_dir=None,
            )
        )

    assert forward_cursors == ["100"]


def test_dc_command_reports_api_error_as_envelope_not_traceback(tmp_path, monkeypatch):
    import httpx

    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_fetch_messages(client, channel_id, **kwargs):
        request = httpx.Request("GET", f"https://discord.com/api/v10/channels/{channel_id}/messages")
        raise httpx.HTTPStatusError("400", request=request, response=httpx.Response(400))

    async def fake_context(client, channel_id):
        return {"channel_name": None, "guild_name": None, "guild_id": None}

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(discord_cmds, "_fetch_channel_context", fake_context)

    result = CliRunner().invoke(cli, ["dc", "sync", "no-such-name", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "bad_request"
    assert "/channels/no-such-name/messages" in payload["error"]["message"]
    assert payload["error"]["details"] == {"status_code": 400}

    rich = CliRunner().invoke(cli, ["dc", "sync", "no-such-name"], env={"OUTPUT": "rich"})
    assert rich.exit_code == 1
    assert "Traceback" not in rich.output
    assert "Discord API returned 400" in rich.output


def test_dc_command_reports_missing_token_as_envelope(tmp_path, monkeypatch):
    from discord_cli.exceptions import NotAuthenticatedError

    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))

    @asynccontextmanager
    async def fake_get_client():
        raise NotAuthenticatedError("DISCORD_TOKEN is not set.")
        yield

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)

    result = CliRunner().invoke(cli, ["dc", "guilds", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "not_authenticated"


def test_dc_sync_accepts_stored_channel_name(seeded_db: MessageDB, monkeypatch):
    seen: list[str] = []

    @asynccontextmanager
    async def fake_get_client():
        yield object()

    async def fake_fetch_messages(client, channel_id, **kwargs):
        seen.append(channel_id)
        return []

    async def fake_context(client, channel_id):
        return {"channel_name": "general", "guild_name": None, "guild_id": None}

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(discord_cmds, "_fetch_channel_context", fake_context)

    result = CliRunner().invoke(cli, ["dc", "sync", "general", "--json"])

    assert result.exit_code == 0, result.output
    assert seen == ["c-general"]


class _ChannelLookupClient:
    """Answers GET /channels/ID the way _fetch_channel_context reads it."""

    def __init__(self, status_code: int, channel: dict | None = None):
        self.status_code = status_code
        self.channel = channel or {}

    async def get(self, path):
        lookup = self

        class Response:
            status_code = lookup.status_code

            def json(self):
                return lookup.channel

        return Response()


def _patch_thread_with_attachment(monkeypatch, lookup_client):
    forum = {"id": "f-1", "guild_id": "g-1", "name": "showcase", "type": 15}
    thread = {
        "thread_id": "101", "guild_id": "g-1", "parent_id": "f-1",
        "name": "post-101", "type": 11, "owner_id": "u-1",
        "archived": False, "locked": False, "archive_timestamp": None,
        "message_count": 1, "member_count": 1,
    }

    @asynccontextmanager
    async def fake_get_client():
        yield lookup_client

    async def fake_discover(client, forum_id):
        return forum, [thread]

    async def fake_get_guild_info(client, guild_id):
        return {"id": guild_id, "name": "Dev"}

    async def fake_fetch_messages(client, channel_id, *, limit, after=None, before=None):
        if after is not None or before is not None:
            return []
        raw = complete_message()
        raw["channel_id"] = channel_id
        return [canonicalize_message(raw, {"channel_id": channel_id})]

    monkeypatch.setattr(discord_cmds, "get_client", fake_get_client)
    monkeypatch.setattr(discord_cmds, "discover_forum_threads", fake_discover)
    monkeypatch.setattr(discord_cmds, "get_guild_info", fake_get_guild_info)
    monkeypatch.setattr(discord_cmds, "fetch_messages", fake_fetch_messages)


def test_dc_history_on_synced_thread_keeps_attachment_thread_id(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    # The channel lookup fails, so the re-fetch knows neither the thread nor the guild.
    _patch_thread_with_attachment(monkeypatch, _ChannelLookupClient(403))
    runner = CliRunner()
    with MessageDB(db_path) as db:  # a row stored before forum-sync knew the guild name
        db.insert_batch([{
            "msg_id": "1", "channel_id": "101", "guild_id": "g-1", "content": "old",
            "timestamp": datetime(2026, 3, 10, 5, 0, tzinfo=timezone.utc),
        }])

    synced = runner.invoke(cli, ["dc", "forum-sync", "f-1", "--json"])
    refetched = runner.invoke(cli, ["dc", "history", "101", "-n", "10", "--json"])

    assert synced.exit_code == 0, synced.output
    assert refetched.exit_code == 0, refetched.output
    with MessageDB(db_path) as db:
        attachments = db.list_attachments(thread_ids=["101"])
        rows = db.get_latest(channel_id="101", limit=10)
    assert len(attachments) == 1
    assert attachments[0]["guild_id"] == "1237629347674853482"
    assert [row["guild_name"] for row in rows] == ["Dev", "Dev"]


def test_forum_sync_repairs_rows_stored_without_thread_or_guild(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    _patch_thread_with_attachment(monkeypatch, _ChannelLookupClient(403))

    async def rate_limited(client, guild_id):
        raise client_module.RateLimitError("still limited")

    runner = CliRunner()
    assert runner.invoke(cli, ["dc", "forum-sync", "f-1", "--json"]).exit_code == 0
    with MessageDB(db_path) as db:  # what an earlier version left behind
        db.conn.execute("UPDATE attachments SET thread_id = NULL")
        db.conn.execute("UPDATE messages SET guild_name = NULL")
        db.conn.commit()

    monkeypatch.setattr(discord_cmds, "get_guild_info", rate_limited)
    limited = runner.invoke(cli, ["dc", "forum-sync", "f-1", "--json"])
    with MessageDB(db_path) as db:
        after_limited = [item["thread_id"] for item in db.list_attachments(channel_id="101")]
    _patch_thread_with_attachment(monkeypatch, _ChannelLookupClient(403))
    named = runner.invoke(cli, ["dc", "forum-sync", "f-1", "--json"])

    assert limited.exit_code == 0, limited.output
    assert after_limited == ["101"]
    assert named.exit_code == 0, named.output
    with MessageDB(db_path) as db:
        assert db.get_latest(channel_id="101", limit=1)[0]["guild_name"] == "Dev"


def test_dc_history_on_unsynced_thread_sets_attachment_thread_id(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    channel = {"id": "101", "name": "post-101", "type": 11, "guild_id": "g-1", "parent_id": "f-1"}
    _patch_thread_with_attachment(monkeypatch, _ChannelLookupClient(200, channel))

    result = CliRunner().invoke(cli, ["dc", "history", "101", "-n", "10", "--json"])

    assert result.exit_code == 0, result.output
    with MessageDB(db_path) as db:
        assert [item["thread_id"] for item in db.list_attachments(channel_id="101")] == ["101"]


def test_dc_history_on_plain_channel_leaves_attachment_thread_id_empty(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    monkeypatch.setenv("DB_PATH", str(db_path))
    channel = {"id": "55", "name": "general", "type": 0, "guild_id": "g-1"}
    _patch_thread_with_attachment(monkeypatch, _ChannelLookupClient(200, channel))

    result = CliRunner().invoke(cli, ["dc", "history", "55", "-n", "10", "--json"])

    assert result.exit_code == 0, result.output
    with MessageDB(db_path) as db:
        assert [item["thread_id"] for item in db.list_attachments(channel_id="55")] == [None]
