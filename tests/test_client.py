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


@pytest.mark.asyncio
async def test_fetch_messages_preserves_complete_message_objects():
    raw = complete_message()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v10/channels/1354605676093247588/messages"
        assert dict(request.url.params) == {"limit": "1"}
        return httpx.Response(200, json=[raw])

    async with httpx.AsyncClient(
        base_url="https://discord.com/api/v10",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        result = await client.fetch_messages(
            http_client,
            "1354605676093247588",
            limit=1,
        )

    assert result[0]["raw_json"]["embeds"] == raw["embeds"]
    assert result[0]["attachment_records"][0]["filename"] == "image.png"
    assert result[0]["last_fetched_at"].endswith("+00:00")


@pytest.mark.asyncio
async def test_discover_forum_threads_merges_active_archived_and_second_active():
    active_calls = 0
    archived_calls = []

    def thread(thread_id, *, parent="1372373379381854268", archived=False, timestamp=None):
        return {
            "id": thread_id,
            "guild_id": "1237629347674853482",
            "parent_id": parent,
            "name": f"post-{thread_id}",
            "type": 11,
            "owner_id": "42",
            "thread_metadata": {
                "archived": archived,
                "locked": False,
                "archive_timestamp": timestamp,
            },
            "message_count": 3,
            "member_count": 2,
        }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_calls
        if request.url.path == "/api/v10/channels/1372373379381854268":
            return httpx.Response(
                200,
                json={
                    "id": "1372373379381854268",
                    "guild_id": "1237629347674853482",
                    "name": "smb-tools",
                    "type": 15,
                },
            )
        if request.url.path == "/api/v10/guilds/1237629347674853482/threads/active":
            active_calls += 1
            items = [thread("100")] if active_calls == 1 else [thread("103")]
            return httpx.Response(200, json={"threads": items})
        if request.url.path == "/api/v10/channels/1372373379381854268/threads/archived/public":
            params = dict(request.url.params)
            archived_calls.append(params)
            if "before" not in params:
                return httpx.Response(
                    200,
                    json={
                        "threads": [
                            thread("101", archived=True, timestamp="2026-07-28T10:00:00+00:00")
                        ],
                        "has_more": True,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "threads": [
                        thread("102", archived=True, timestamp="2026-07-27T10:00:00+00:00"),
                        thread("999", parent="other", archived=True, timestamp="2026-07-26T10:00:00+00:00"),
                    ],
                    "has_more": False,
                },
            )
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://discord.com/api/v10",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        forum, threads = await client.discover_forum_threads(
            http_client, "1372373379381854268"
        )

    assert forum["name"] == "smb-tools"
    assert [item["thread_id"] for item in threads] == ["100", "101", "102", "103"]
    assert active_calls == 2
    assert archived_calls == [
        {"limit": "100"},
        {"limit": "100", "before": "2026-07-28T10:00:00+00:00"},
    ]


@pytest.mark.asyncio
async def test_discover_forum_threads_uses_web_search_when_user_token_cannot_list_active():
    search_calls = []

    def thread(thread_id):
        return {
            "id": thread_id,
            "guild_id": "1237629347674853482",
            "parent_id": "1372373379381854268",
            "name": f"post-{thread_id}",
            "type": 11,
            "thread_metadata": {"archived": False, "locked": False},
        }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v10/channels/1372373379381854268":
            return httpx.Response(
                200,
                json={
                    "id": "1372373379381854268",
                    "guild_id": "1237629347674853482",
                    "name": "smb-tools",
                    "type": 15,
                },
            )
        if request.url.path == "/api/v10/guilds/1237629347674853482/threads/active":
            return httpx.Response(403, json={"message": "Missing Access", "code": 50001})
        if request.url.path == "/api/v10/channels/1372373379381854268/threads/search":
            params = dict(request.url.params)
            search_calls.append(params)
            offset = int(params["offset"])
            return httpx.Response(
                200,
                json={
                    "threads": [thread("201" if offset == 0 else "202")],
                    "has_more": offset == 0,
                },
            )
        if request.url.path == "/api/v10/channels/1372373379381854268/threads/archived/public":
            return httpx.Response(200, json={"threads": [], "has_more": False})
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://discord.com/api/v10",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        _forum, threads = await client.discover_forum_threads(
            http_client, "1372373379381854268"
        )

    assert [item["thread_id"] for item in threads] == ["201", "202"]
    assert search_calls == [
        {"archived": "false", "limit": "25", "offset": "0"},
        {"archived": "false", "limit": "25", "offset": "1"},
        {"archived": "false", "limit": "25", "offset": "0"},
        {"archived": "false", "limit": "25", "offset": "1"},
    ]
