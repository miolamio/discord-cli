from __future__ import annotations

import hashlib
import os

import httpx
import pytest

from discord_cli import attachments
from tests.fixtures.discord_messages import SIGNED_ATTACHMENT_URL


@pytest.mark.asyncio
async def test_download_attachment_streams_without_discord_credentials(tmp_path):
    body = b"\x89PNG\r\n\x1a\nfixture-image"
    observed_headers = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed_headers.update(request.headers)
        return httpx.Response(200, content=body)

    result = await attachments.download_attachment(
        {
            "channel_id": "1237650500921462864",
            "message_id": "1531494595634925670",
            "attachment_id": "1531494595219947690",
            "filename": "image.png",
            "declared_size": len(body),
            "url": SIGNED_ATTACHMENT_URL,
        },
        tmp_path,
        transport=httpx.MockTransport(handler),
    )

    expected_path = (
        tmp_path
        / "1237650500921462864"
        / "1531494595634925670"
        / "1531494595219947690-image.png"
    )
    assert result.status == "downloaded"
    assert result.local_path == expected_path
    assert result.downloaded_bytes == len(body)
    assert result.sha256 == hashlib.sha256(body).hexdigest()
    assert expected_path.read_bytes() == body
    assert not expected_path.with_name(f".{expected_path.name}.part").exists()
    assert "authorization" not in observed_headers
    assert "cookie" not in observed_headers


@pytest.mark.asyncio
async def test_download_attachment_rejects_redirect_and_redacts_signed_url(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.com/private"})

    result = await attachments.download_attachment(
        {
            "channel_id": "1",
            "message_id": "2",
            "attachment_id": "3",
            "filename": "image.png",
            "declared_size": 10,
            "url": SIGNED_ATTACHMENT_URL,
        },
        tmp_path,
        transport=httpx.MockTransport(handler),
    )

    assert result.status == "failed"
    assert result.error == "http_status:302 attachment_id:3"
    assert "ex=" not in result.error
    assert "hm=" not in result.error
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.asyncio
async def test_download_attachment_rejects_unsafe_host_before_network(tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"unused")

    result = await attachments.download_attachment(
        {
            "channel_id": "1",
            "message_id": "2",
            "attachment_id": "3",
            "filename": "image.png",
            "declared_size": 6,
            "url": "https://cdn.discordapp.com.evil.example/attachments/1/2/image.png",
        },
        tmp_path,
        transport=httpx.MockTransport(handler),
    )

    assert result.status == "failed"
    assert result.error == "unsafe_attachment_url attachment_id:3"
    assert calls == 0


@pytest.mark.asyncio
async def test_download_attachment_records_actual_size_when_declared_size_differs(tmp_path):
    body = b"converted-image"
    result = await attachments.download_attachment(
        {
            "channel_id": "1",
            "message_id": "2",
            "attachment_id": "3",
            "filename": "../unsafe.png",
            "declared_size": 999,
            "url": SIGNED_ATTACHMENT_URL,
        },
        tmp_path,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body)),
    )

    expected_path = tmp_path / "1" / "2" / "3-unsafe.png"
    assert result.status == "downloaded"
    assert result.downloaded_bytes == len(body)
    assert result.sha256 == hashlib.sha256(body).hexdigest()
    assert expected_path.read_bytes() == body
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.asyncio
async def test_download_attachment_fsyncs_file_and_parent_before_success(tmp_path, monkeypatch):
    calls = []
    real_fsync = os.fsync

    def recording_fsync(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(attachments.os, "fsync", recording_fsync)
    body = b"durable"

    result = await attachments.download_attachment(
        {
            "channel_id": "1",
            "message_id": "2",
            "attachment_id": "3",
            "filename": "image.png",
            "declared_size": len(body),
            "url": SIGNED_ATTACHMENT_URL,
        },
        tmp_path,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body)),
    )

    assert result.status == "downloaded"
    assert len(calls) == 2
