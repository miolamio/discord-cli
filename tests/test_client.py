from __future__ import annotations

import httpx
import pytest

from discord_cli import client
from tests.fixtures.discord_messages import complete_message


@pytest.mark.asyncio
async def test_fetch_message_raw_returns_complete_message_object():
    raw = complete_message()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v10/channels/1354605676093247588/messages"
        assert dict(request.url.params) == {
            "around": "1531623756370284545",
            "limit": "1",
        }
        return httpx.Response(200, json=[raw])

    async with httpx.AsyncClient(
        base_url="https://discord.com/api/v10",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        result = await client.fetch_message_raw(
            http_client,
            "1354605676093247588",
            "1531623756370284545",
        )

    assert result == raw
    assert result["embeds"][0]["fields"][0]["value"] == "+0.026 SOL | $1.88 USD"


@pytest.mark.asyncio
async def test_fetch_message_raw_rejects_mismatched_around_result():
    async with httpx.AsyncClient(
        base_url="https://discord.com/api/v10",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=[{"id": "different"}])
        ),
    ) as http_client:
        with pytest.raises(LookupError, match="message 1531623756370284545 not returned"):
            await client.fetch_message_raw(
                http_client,
                "1354605676093247588",
                "1531623756370284545",
            )
