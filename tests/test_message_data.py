from __future__ import annotations

from datetime import datetime, timezone

from discord_cli import message_data
from discord_cli.message_data import canonicalize_message
from tests.fixtures.discord_messages import (
    CANONICAL_ATTACHMENT_URL,
    MINT,
    SIGNATURE,
    SIGNED_ATTACHMENT_URL,
    WALLET,
    complete_message,
)


def test_canonicalize_message_preserves_nested_message_semantics():
    raw = complete_message()
    observed_at = datetime(2026, 7, 29, 0, 30, tzinfo=timezone.utc)

    message = canonicalize_message(
        raw,
        {
            "guild_id": "1237629347674853482",
            "guild_name": "SolanaMevBot",
            "channel_name": "success",
        },
        observed_at=observed_at,
    )

    assert message["raw_json"]["embeds"] == raw["embeds"]
    assert message["raw_json"]["components"] == raw["components"]
    assert message["raw_json"]["reactions"] == raw["reactions"]
    assert message["raw_json"]["message_reference"] == raw["message_reference"]
    assert message["raw_json"]["referenced_message"] == raw["referenced_message"]
    assert message["raw_json"]["mentions"] == raw["mentions"]
    assert message["raw_json"]["flags"] == 0
    assert message["last_fetched_at"] == "2026-07-29T00:30:00+00:00"


def test_canonicalize_message_removes_only_attachment_signature_parameters():
    raw = complete_message()
    raw["content"] = "external https://example.com/file?ex=keep&is=keep&hm=keep"

    message = canonicalize_message(raw, {})

    attachment = message["raw_json"]["attachments"][0]
    assert attachment["url"] == CANONICAL_ATTACHMENT_URL
    assert attachment["proxy_url"] == CANONICAL_ATTACHMENT_URL.replace(
        "cdn.discordapp.com", "media.discordapp.net"
    )
    assert message["raw_json"]["content"].endswith("?ex=keep&is=keep&hm=keep")
    assert message["attachment_downloads"][0]["url"] == SIGNED_ATTACHMENT_URL


def test_canonicalize_message_projects_complete_source_and_reply_fields():
    message = canonicalize_message(complete_message(), {})

    assert message["msg_id"] == "1531623756370284545"
    assert message["message_type"] == 19
    assert message["author_bot"] is True
    assert message["webhook_id"] == "888"
    assert message["application_id"] == "777"
    assert message["edited_timestamp"] == "2026-07-28T11:26:00+00:00"
    assert message["reply_to_message_id"] == "1531623000000000000"


def test_canonicalize_message_keeps_complete_wallet_mint_and_signature():
    message = canonicalize_message(complete_message(), {})
    serialized = str(message["raw_json"])

    assert WALLET in serialized
    assert MINT in serialized
    assert SIGNATURE in serialized
    assert f"{WALLET[:5]}...{WALLET[-4:]}" in serialized


def test_canonicalize_message_derives_attachment_metadata_without_signed_url():
    message = canonicalize_message(complete_message(), {})

    assert message["attachment_records"] == [
        {
            "channel_id": "1354605676093247588",
            "message_id": "1531623756370284545",
            "attachment_id": "1531494595219947690",
            "guild_id": "1237629347674853482",
            "thread_id": None,
            "filename": "image.png",
            "description": "strategy screenshot",
            "content_type": "image/png",
            "declared_size": 4242,
            "width": 2075,
            "height": 885,
            "canonical_url": CANONICAL_ATTACHMENT_URL,
            "canonical_proxy_url": CANONICAL_ATTACHMENT_URL.replace(
                "cdn.discordapp.com", "media.discordapp.net"
            ),
            "ephemeral": False,
            "download_status": "not_requested",
        }
    ]


def test_derive_embed_rows_preserves_complete_embed_and_fields():
    message = canonicalize_message(complete_message(), {})

    rows = list(message_data.derive_embed_rows(message))
    field_rows = list(message_data.derive_embed_field_rows(message))

    assert rows == [
        {
            "message_id": "1531623756370284545",
            "embed_index": 0,
            "embed": message["raw_json"]["embeds"][0],
        }
    ]
    assert field_rows[0]["field_name"] == "Net Gains"
    assert field_rows[0]["field_value"] == "+0.026 SOL | $1.88 USD"
    assert field_rows[1]["field_value"].endswith(f"https://circular.fi/address/{WALLET})")
    assert field_rows[2]["field_value"].find(MINT) > 0


def test_derive_link_rows_keeps_labels_separate_from_complete_urls():
    message = canonicalize_message(complete_message(), {})

    rows = list(message_data.derive_link_rows(message))
    wallet_row = next(row for row in rows if row["url"].endswith(WALLET))
    signature_rows = [row for row in rows if SIGNATURE in row["url"]]

    assert wallet_row == {
        "message_id": "1531623756370284545",
        "source_type": "embed_field",
        "source_index": 0,
        "label": f"{WALLET[:5]}...{WALLET[-4:]}",
        "url": f"https://circular.fi/address/{WALLET}",
        "position": 0,
    }
    assert [row["source_type"] for row in signature_rows] == ["embed_url", "component"]
    assert all(row["url"].endswith(SIGNATURE) for row in signature_rows)
    assert rows[-2]["source_type"] == "attachment"
    assert rows[-2]["url"] == CANONICAL_ATTACHMENT_URL


def test_derive_reaction_rows_uses_message_observation_time():
    observed_at = datetime(2026, 7, 29, 0, 30, tzinfo=timezone.utc)
    message = canonicalize_message(complete_message(), {}, observed_at=observed_at)

    rows = list(message_data.derive_reaction_rows(message))

    assert rows == [
        {
            "message_id": "1531623756370284545",
            "reaction_index": 0,
            "emoji_id": None,
            "emoji_name": "thumbsup",
            "emoji_animated": False,
            "count": 3,
            "count_details_normal": 3,
            "count_details_burst": 0,
            "me": False,
            "me_burst": False,
            "burst_colors_json": "[]",
            "observed_at": "2026-07-29T00:30:00+00:00",
        }
    ]


def test_canonicalize_message_keeps_message_text_byte_for_byte():
    signed = "https://cdn.discordapp.com/attachments/1/2/a.png?ex=66aa&is=66bb&hm=deadbeef"
    raw = {
        "id": "1",
        "channel_id": "c-1",
        "author": {"id": "u-1", "username": "alice"},
        "content": f"{signed} check this out",
        "timestamp": "2026-03-10T05:00:00+00:00",
        "embeds": [{"description": f"{signed} Tom & Jerry", "url": signed}],
    }

    message = canonicalize_message(raw, {"channel_id": "c-1"})

    assert message["raw_json"]["content"] == f"{signed} check this out"
    assert message["raw_json"]["embeds"][0]["description"] == f"{signed} Tom & Jerry"
    assert message["raw_json"]["embeds"][0]["url"] == (
        "https://cdn.discordapp.com/attachments/1/2/a.png"
    )
