from __future__ import annotations

import os
import struct

import pytest

from discord_cli.attachments import download_attachment
from discord_cli.client import fetch_message_raw, get_client
from discord_cli.message_data import canonicalize_message, derive_link_rows
from tests.fixtures.discord_messages import MINT, SIGNATURE, WALLET


pytestmark = pytest.mark.skipif(
    os.environ.get("DISCORD_LIVE_TEST") != "1",
    reason="set DISCORD_LIVE_TEST=1 to use the local Discord session",
)


@pytest.mark.asyncio
async def test_live_success_embed_retains_complete_arbitrage_evidence():
    async with get_client() as http_client:
        raw = await fetch_message_raw(
            http_client,
            "1354605676093247588",
            "1531623756370284545",
        )

    message = canonicalize_message(raw, {"channel_name": "success"})
    serialized = str(message["raw_json"]["embeds"])
    links = list(derive_link_rows(message))

    assert raw["embeds"]
    assert "+0.026 SOL" in serialized
    assert "$1.88 USD" in serialized
    assert "SWQOS" in serialized
    assert "0.000005 SOL" in serialized
    assert WALLET in serialized
    assert MINT in serialized
    assert SIGNATURE in serialized
    assert any(row["url"].endswith(SIGNATURE) for row in links)


@pytest.mark.asyncio
async def test_live_chinese_attachment_downloads_original_png(tmp_path):
    async with get_client() as http_client:
        raw = await fetch_message_raw(
            http_client,
            "1237650500921462864",
            "1531494595634925670",
        )

    message = canonicalize_message(raw, {"channel_name": "chinese"})
    target = next(
        item
        for item in message["attachment_downloads"]
        if item["attachment_id"] == "1531494595219947690"
    )
    metadata = next(
        item
        for item in message["attachment_records"]
        if item["attachment_id"] == "1531494595219947690"
    )
    result = await download_attachment(
        {
            **target,
            "filename": metadata["filename"],
            "declared_size": metadata["declared_size"],
        },
        tmp_path,
    )

    assert result.status == "downloaded"
    assert result.local_path is not None
    image = result.local_path.read_bytes()
    assert image[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", image[16:24]) == (2075, 885)
    assert result.downloaded_bytes == metadata["declared_size"] == len(image)
    assert result.sha256 is not None and len(result.sha256) == 64
