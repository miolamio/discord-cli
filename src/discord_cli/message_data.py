"""Canonical Discord message transformations."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_DISCORD_CDN_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})
_SIGNATURE_QUERY_KEYS = frozenset({"ex", "is", "hm"})
_TEXT_LINK_RE = re.compile(
    r"\[(?P<label>[^\]]*)\]\((?P<markdown>https://[^\s)]+)\)|(?P<bare>https://[^\s<]+)"
)
_BARE_URL_TRAILING = ".,;:!?)]}"


def is_discord_attachment_url(value: str) -> bool:
    """Return whether value is an allowed Discord attachment CDN URL."""
    if any(char.isspace() for char in value):
        # Prose that merely starts with a CDN link is not a URL.
        return False
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        return bool(
            parsed.scheme == "https"
            and hostname
            and hostname.lower() in _DISCORD_CDN_HOSTS
            and parsed.username is None
            and parsed.password is None
            and parsed.netloc.lower() == hostname.lower()
            and parsed.path.startswith("/attachments/")
        )
    except ValueError:
        return False


def canonicalize_attachment_url(value: str) -> str:
    """Remove ephemeral Discord CDN signature parameters from an attachment URL."""
    if not is_discord_attachment_url(value):
        return value
    parsed = urlsplit(value)
    query = urlencode(
        [(key, item) for key, item in parse_qsl(parsed.query, keep_blank_values=True) if key not in _SIGNATURE_QUERY_KEYS]
    )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment))


def _canonicalize_nested(value: Any) -> Any:
    if isinstance(value, dict):
        # Message text is evidence: keep it byte for byte, signed links included.
        return {
            key: item if key == "content" and isinstance(item, str) else _canonicalize_nested(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_canonicalize_nested(item) for item in value]
    if isinstance(value, str):
        return canonicalize_attachment_url(value)
    return value


def _parse_timestamp(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _content_with_placeholders(raw_message: dict[str, Any]) -> str:
    parts = [raw_message["content"]] if raw_message.get("content") else []
    parts.extend(
        f"[attachment: {attachment.get('filename', 'file')}]"
        for attachment in raw_message.get("attachments", [])
    )
    parts.extend(
        f"[embed: {embed['title']}]"
        for embed in raw_message.get("embeds", [])
        if embed.get("title")
    )
    return "\n".join(parts)


def _text_links(value: str) -> Iterator[tuple[str, str]]:
    for match in _TEXT_LINK_RE.finditer(value):
        if markdown_url := match.group("markdown"):
            yield match.group("label") or "", markdown_url
        elif bare_url := match.group("bare"):
            yield "", bare_url.rstrip(_BARE_URL_TRAILING)


def canonicalize_message(
    raw_message: dict[str, Any],
    context: dict[str, Any],
    *,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    raw_json = _canonicalize_nested(deepcopy(raw_message))
    author = raw_message.get("author") or {}
    channel_id = str(raw_message.get("channel_id") or context.get("channel_id") or "")
    guild_id = raw_message.get("guild_id") or context.get("guild_id")
    fetched_at = observed_at or datetime.now(timezone.utc)

    attachment_records = []
    attachment_downloads = []
    canonical_attachments = raw_json.get("attachments", [])
    for source, canonical in zip(raw_message.get("attachments", []), canonical_attachments):
        attachment_id = str(source["id"])
        attachment_records.append(
            {
                "channel_id": channel_id,
                "message_id": str(raw_message["id"]),
                "attachment_id": attachment_id,
                "guild_id": str(guild_id) if guild_id is not None else None,
                "thread_id": context.get("thread_id"),
                "filename": source["filename"],
                "description": source.get("description"),
                "content_type": source.get("content_type"),
                "declared_size": source["size"],
                "width": source.get("width"),
                "height": source.get("height"),
                "canonical_url": canonical["url"],
                "canonical_proxy_url": canonical.get("proxy_url"),
                "ephemeral": bool(source.get("ephemeral", False)),
                "download_status": "not_requested",
            }
        )
        attachment_downloads.append(
            {
                "channel_id": channel_id,
                "message_id": str(raw_message["id"]),
                "attachment_id": attachment_id,
                "url": source["url"],
                "proxy_url": source.get("proxy_url"),
            }
        )

    reference = raw_message.get("message_reference") or {}
    return {
        "msg_id": str(raw_message["id"]),
        "guild_id": str(guild_id) if guild_id is not None else None,
        "guild_name": context.get("guild_name"),
        "channel_id": channel_id,
        "channel_name": context.get("channel_name"),
        "sender_id": author.get("id"),
        "sender_name": author.get("global_name") or author.get("username") or "Unknown",
        "content": _content_with_placeholders(raw_message),
        "timestamp": _parse_timestamp(raw_message.get("timestamp")),
        "message_type": raw_message.get("type"),
        "author_bot": bool(author.get("bot", False)),
        "webhook_id": raw_message.get("webhook_id"),
        "application_id": raw_message.get("application_id"),
        "edited_timestamp": raw_message.get("edited_timestamp"),
        "reply_to_message_id": reference.get("message_id"),
        "last_fetched_at": fetched_at.astimezone(timezone.utc).isoformat(),
        "raw_json": raw_json,
        "attachment_records": attachment_records,
        "attachment_downloads": attachment_downloads,
    }


def derive_embed_rows(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for embed_index, embed in enumerate(message["raw_json"].get("embeds", [])):
        yield {
            "message_id": message["msg_id"],
            "embed_index": embed_index,
            "embed": embed,
        }


def derive_embed_field_rows(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for embed_index, embed in enumerate(message["raw_json"].get("embeds", [])):
        author = embed.get("author") or {}
        footer = embed.get("footer") or {}
        for field_index, field in enumerate(embed.get("fields", [])):
            yield {
                "message_id": message["msg_id"],
                "embed_index": embed_index,
                "field_index": field_index,
                "embed_title": embed.get("title"),
                "embed_description": embed.get("description"),
                "embed_url": embed.get("url"),
                "embed_author_name": author.get("name"),
                "embed_author_url": author.get("url"),
                "embed_timestamp": embed.get("timestamp"),
                "embed_footer_text": footer.get("text"),
                "field_name": field.get("name"),
                "field_value": field.get("value"),
                "field_inline": bool(field.get("inline", False)),
            }


def _link_row(
    message_id: str,
    source_type: str,
    source_index: int,
    label: str,
    url: str,
    position: int,
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "source_type": source_type,
        "source_index": source_index,
        "label": label,
        "url": url,
        "position": position,
    }


def _text_link_rows(
    message_id: str,
    source_type: str,
    source_index: int,
    value: str | None,
    start: int,
) -> Iterator[dict[str, Any]]:
    if not value:
        return
    for offset, (label, url) in enumerate(_text_links(value)):
        yield _link_row(message_id, source_type, source_index, label, url, start + offset)


def _component_links(component: dict[str, Any]) -> Iterator[tuple[str, str]]:
    if url := component.get("url"):
        yield component.get("label") or "", url
    for child in component.get("components", []):
        yield from _component_links(child)


def derive_link_rows(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    message_id = message["msg_id"]
    raw = message["raw_json"]
    yield from _text_link_rows(message_id, "content", 0, raw.get("content"), 0)

    for embed_index, embed in enumerate(raw.get("embeds", [])):
        if url := embed.get("url"):
            yield _link_row(message_id, "embed_url", embed_index, "", url, 0)
        yield from _text_link_rows(
            message_id, "embed_description", embed_index, embed.get("description"), 0
        )
        if author_url := (embed.get("author") or {}).get("url"):
            author_name = (embed.get("author") or {}).get("name") or ""
            yield _link_row(
                message_id, "embed_author", embed_index, author_name, author_url, 0
            )
        yield from _text_link_rows(
            message_id, "embed_footer", embed_index, (embed.get("footer") or {}).get("text"), 0
        )
        position = 0
        for field in embed.get("fields", []):
            for value in (field.get("name"), field.get("value")):
                rows = list(
                    _text_link_rows(message_id, "embed_field", embed_index, value, position)
                )
                yield from rows
                position += len(rows)
        for key in ("image", "thumbnail", "video"):
            if media_url := (embed.get(key) or {}).get("url"):
                yield _link_row(
                    message_id, f"embed_{key}", embed_index, "", media_url, 0
                )

    for component_index, component in enumerate(raw.get("components", [])):
        for position, (label, url) in enumerate(_component_links(component)):
            yield _link_row(
                message_id, "component", component_index, label, url, position
            )

    for attachment_index, attachment in enumerate(raw.get("attachments", [])):
        position = 0
        for key in ("url", "proxy_url"):
            if url := attachment.get(key):
                yield _link_row(
                    message_id,
                    "attachment",
                    attachment_index,
                    attachment.get("filename") or "",
                    url,
                    position,
                )
                position += 1


def derive_reaction_rows(message: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for reaction_index, reaction in enumerate(message["raw_json"].get("reactions", [])):
        emoji = reaction.get("emoji") or {}
        count_details = reaction.get("count_details") or {}
        yield {
            "message_id": message["msg_id"],
            "reaction_index": reaction_index,
            "emoji_id": emoji.get("id"),
            "emoji_name": emoji.get("name"),
            "emoji_animated": bool(emoji.get("animated", False)),
            "count": reaction.get("count", 0),
            "count_details_normal": count_details.get("normal", 0),
            "count_details_burst": count_details.get("burst", 0),
            "me": bool(reaction.get("me", False)),
            "me_burst": bool(reaction.get("me_burst", False)),
            "burst_colors_json": json.dumps(reaction.get("burst_colors", [])),
            "observed_at": message["last_fetched_at"],
        }
