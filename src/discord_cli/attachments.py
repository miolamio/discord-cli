"""Discord attachment downloads."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .message_data import is_discord_attachment_url


@dataclass(frozen=True)
class DownloadResult:
    status: str
    local_path: Path | None = None
    downloaded_bytes: int | None = None
    sha256: str | None = None
    error: str | None = None


def _safe_filename(value: str) -> str:
    basename = re.split(r"[/\\]", value)[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "_", basename)
    return cleaned or "file"


def _failed(attachment_id: str, reason: str) -> DownloadResult:
    return DownloadResult(status="failed", error=f"{reason} attachment_id:{attachment_id}")


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


async def download_attachment(
    attachment: dict[str, Any],
    destination_root: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> DownloadResult:
    attachment_id = str(attachment["attachment_id"])
    url = attachment["url"]
    if not is_discord_attachment_url(url):
        return _failed(attachment_id, "unsafe_attachment_url")

    directory = (
        Path(destination_root)
        / str(attachment["channel_id"])
        / str(attachment["message_id"])
    )
    directory.mkdir(parents=True, exist_ok=True)
    final_path = directory / f"{attachment_id}-{_safe_filename(attachment['filename'])}"
    part_path = final_path.with_name(f".{final_path.name}.part")
    part_path.unlink(missing_ok=True)

    digest = hashlib.sha256()
    downloaded_bytes = 0
    try:
        async with httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=30.0,
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code < 200 or response.status_code >= 300:
                    return _failed(attachment_id, f"http_status:{response.status_code}")
                with part_path.open("wb") as output:
                    async for chunk in response.aiter_bytes():
                        output.write(chunk)
                        digest.update(chunk)
                        downloaded_bytes += len(chunk)
                    output.flush()
                    os.fsync(output.fileno())

        declared_size = int(attachment["declared_size"])
        if downloaded_bytes != declared_size:
            part_path.unlink(missing_ok=True)
            return DownloadResult(
                status="failed",
                error=(
                    f"size_mismatch attachment_id:{attachment_id} "
                    f"expected:{declared_size} actual:{downloaded_bytes}"
                ),
            )

        os.replace(part_path, final_path)
        _fsync_directory(directory)
        return DownloadResult(
            status="downloaded",
            local_path=final_path,
            downloaded_bytes=downloaded_bytes,
            sha256=digest.hexdigest(),
        )
    except (httpx.HTTPError, OSError, ValueError) as exc:
        part_path.unlink(missing_ok=True)
        return _failed(attachment_id, f"{type(exc).__name__}")
