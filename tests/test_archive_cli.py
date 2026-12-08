from __future__ import annotations

import csv
import json
from datetime import datetime, timezone

from click.testing import CliRunner

from discord_cli.cli.main import cli
from discord_cli.db import MessageDB
from discord_cli.message_data import canonicalize_message
from tests.fixtures.discord_messages import SIGNATURE, complete_message


def test_archive_publishes_complete_lossless_generation(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    output = tmp_path / "archive"
    attachment_path = (
        output
        / "attachments"
        / "1354605676093247588"
        / "1531623756370284545"
        / "1531494595219947690-image.png"
    )
    attachment_path.parent.mkdir(parents=True)
    attachment_path.write_bytes(b"image")
    monkeypatch.setenv("DB_PATH", str(db_path))

    message = canonicalize_message(
        complete_message(),
        {},
        observed_at=datetime(2026, 7, 29, 1, 0, tzinfo=timezone.utc),
    )
    with MessageDB(db_path) as db:
        db.upsert_messages_strict([message])
        db.update_attachment_download(
            message["channel_id"],
            message["msg_id"],
            message["attachment_records"][0]["attachment_id"],
            status="downloaded",
            local_path=str(attachment_path),
            downloaded_bytes=5,
            sha256="6105d6cc76af400325e94d588ce511be5bfdbb73b437dc51eca43917d7a43e3d",
            attempted_at="2026-07-29T01:01:00+00:00",
            error=None,
        )
        db.update_sync_state(
            message["channel_id"],
            "channel",
            history_before=message["msg_id"],
            history_complete=1,
            newest_message_id=message["msg_id"],
            last_synced_at="2026-07-29T01:02:00+00:00",
            last_error=None,
        )

    result = CliRunner().invoke(
        cli, ["archive", message["channel_id"], "-o", str(output), "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)["data"]
    current = output / "current"
    generation = current.resolve()
    assert current.is_symlink()
    expected = {
        "messages.raw.jsonl",
        "messages.normalized.jsonl",
        "messages.csv",
        "message-embeds.jsonl",
        "message-embed-fields.csv",
        "message-links.csv",
        "message-reactions.csv",
        "attachments.jsonl",
        "manifest.json",
    }
    assert expected <= {path.name for path in generation.iterdir()}
    raw_row = json.loads((generation / "messages.raw.jsonl").read_text().splitlines()[0])
    assert raw_row["raw_message"]["embeds"][0]["fields"][0]["value"] == "+0.026 SOL | $1.88 USD"
    with (generation / "message-links.csv").open(newline="") as stream:
        links = list(csv.DictReader(stream))
    assert any(SIGNATURE in row["url"] for row in links)
    attachment_row = json.loads(
        (generation / "attachments.jsonl").read_text().splitlines()[0]
    )
    archived_attachment = generation / attachment_row["local_path"]
    assert archived_attachment.is_file()
    assert archived_attachment.resolve() == attachment_path.resolve()
    manifest = json.loads((generation / "manifest.json").read_text())
    assert manifest["status"] == "completed"
    assert manifest["counts"]["messages"] == 1
    assert manifest["counts"]["attachments"] == 1
    assert payload["generation"] == generation.name


def _thread(thread_id: str, message_count: int) -> dict:
    return {
        "thread_id": thread_id, "guild_id": "g-1", "parent_id": "f-1",
        "name": f"post-{thread_id}", "type": 11, "owner_id": "u-1",
        "archived": False, "locked": False, "archive_timestamp": None,
        "message_count": message_count, "member_count": 1,
    }


def _archive_status(output) -> dict:
    return json.loads((output / "current" / "manifest.json").read_text(encoding="utf-8"))


def test_archive_forum_with_empty_thread_is_completed(tmp_path, monkeypatch):
    db_path = tmp_path / "messages.db"
    output = tmp_path / "archive"
    monkeypatch.setenv("DB_PATH", str(db_path))
    raw = complete_message()
    raw["channel_id"] = "101"
    raw["attachments"] = []
    message = canonicalize_message(raw, {})
    synced = {"history_complete": 1, "last_synced_at": "2026-07-29T01:02:00+00:00"}
    with MessageDB(db_path) as db:
        db.complete_forum_discovery(
            "f-1", [_thread("101", 1), _thread("102", 0)], "2026-07-29T01:00:00+00:00"
        )
        db.upsert_messages_strict([message])
        db.update_sync_state(
            "101", "thread", history_before=message["msg_id"],
            newest_message_id=message["msg_id"], **synced,
        )
        # What the full scan stores for a thread with no messages.
        db.update_sync_state("102", "thread", newest_message_id=None, **synced)

    result = CliRunner().invoke(cli, ["archive", "f-1", "-o", str(output), "--json"])

    assert result.exit_code == 0, result.output
    manifest = _archive_status(output)
    assert manifest["checks"]["sync_complete"] is True
    assert manifest["status"] == "completed"


def test_archive_empty_channel_is_completed(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    output = tmp_path / "archive"
    with MessageDB() as db:
        db.update_sync_state(
            "c-empty", "channel", history_complete=1, newest_message_id=None,
            last_synced_at="2026-07-29T01:02:00+00:00", last_error=None,
        )

    result = CliRunner().invoke(cli, ["archive", "c-empty", "-o", str(output), "--json"])

    assert result.exit_code == 0, result.output
    assert _archive_status(output)["status"] == "completed"


def test_archive_scan_without_forward_boundary_stays_partial(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "messages.db"))
    output = tmp_path / "archive"
    raw = complete_message()
    raw["attachments"] = []
    message = canonicalize_message(raw, {})
    with MessageDB() as db:
        db.upsert_messages_strict([message])
        # History reached its start, but the scan stopped before recording the newest ID.
        db.update_sync_state(
            message["channel_id"], "channel", history_complete=1, newest_message_id=None,
            last_synced_at="2026-07-29T01:02:00+00:00", last_error=None,
        )

    result = CliRunner().invoke(
        cli, ["archive", message["channel_id"], "-o", str(output), "--json"]
    )

    assert result.exit_code == 0, result.output
    manifest = _archive_status(output)
    assert manifest["checks"]["sync_complete"] is False
    assert manifest["status"] == "partial"
