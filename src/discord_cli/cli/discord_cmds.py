"""Discord subcommands — guilds, channels, history, sync, sync-all, search, members."""

import asyncio
import hashlib
import json
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

import click
import httpx
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from ..client import (
    discover_forum_threads,
    fetch_message_raw,
    fetch_messages,
    get_client,
    get_guild_info,
    list_channels,
    list_guilds,
    list_members,
    resolve_guild_id,
    search_guild_messages,
)
from ..attachments import download_attachment
from ..db import AmbiguousChannelError, ChannelNotFoundError, MessageDB, WriteStats
from ..exceptions import NotAuthenticatedError, RateLimitError
from ._channels import resolve_channel_id_or_raise
from ..message_data import canonicalize_message
from ._output import (
    emit_error,
    emit_structured,
    error_payload,
    structured_output_options,
    success_payload,
)

console = Console(stderr=True)


_HTTP_ERROR_CODES = {401: "invalid_token", 403: "forbidden", 404: "not_found", 400: "bad_request"}


def _fail(ctx: click.Context, code: str, message: str, **details) -> None:
    """End the command with the error envelope, or one line in rich mode."""
    emitted = emit_error(
        code,
        message,
        as_json=bool(ctx.params.get("as_json")),
        as_yaml=bool(ctx.params.get("as_yaml")),
        details=details or None,
    )
    if emitted:
        raise SystemExit(1)
    raise click.ClickException(message)


class _ApiCommand(click.Command):
    """A `dc` command: Discord and network failures become CLI errors, not tracebacks."""

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except NotAuthenticatedError as exc:
            _fail(ctx, "not_authenticated", str(exc))
        except RateLimitError as exc:
            _fail(ctx, "rate_limited", str(exc))
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            path = exc.request.url.path.removeprefix("/api/v10")
            message = f"Discord API returned {status} for {path}."
            if status in (400, 404):
                message += " Check that the ID is numeric and exists."
            elif status == 403:
                message += " This account has no access to it."
            _fail(
                ctx,
                _HTTP_ERROR_CODES.get(status, "discord_api_error"),
                message,
                status_code=status,
            )
        except httpx.RequestError as exc:
            _fail(ctx, "connection_error", f"Could not reach Discord: {type(exc).__name__}.")


def _channel_id_arg(channel: str) -> str:
    """Accept a stored channel name where a channel ID is expected.

    A name that the local database does not know is passed through unchanged,
    so the API error names it; an ambiguous one fails here.
    """
    if channel.isdigit():
        return channel
    with MessageDB() as db:
        try:
            return db.resolve_channel(channel)["channel_id"]
        except ChannelNotFoundError:
            return channel
        except AmbiguousChannelError:
            return resolve_channel_id_or_raise(db, channel)


@click.group("dc")
def discord_group():
    """Discord operations — list servers, fetch history, sync."""
    pass


discord_group.command_class = _ApiCommand


# Announcement, public and private threads: a thread is stored under its own ID.
_THREAD_CHANNEL_TYPES = {10, 11, 12}


async def _fetch_channel_context(client, channel_id: str) -> dict[str, str | None]:
    """Resolve channel and guild names for a channel."""
    channel_name = None
    guild_name = None
    guild_id = None
    thread_id = None

    with suppress(Exception):
        response = await client.get(f"/channels/{channel_id}")
        if response.status_code == 200:
            data = response.json()
            channel_name = data.get("name")
            guild_id = data.get("guild_id")
            if data.get("type") in _THREAD_CHANNEL_TYPES:
                thread_id = str(data.get("id") or channel_id)
            if guild_id:
                guild = await get_guild_info(client, guild_id)
                if guild:
                    guild_name = guild.get("name")

    return {
        "channel_name": channel_name,
        "guild_name": guild_name,
        "guild_id": guild_id,
        "thread_id": thread_id,
    }


def _annotate_messages(messages: list[dict], context: dict[str, str | None]) -> list[dict]:
    """Attach channel and guild metadata to fetched messages."""
    for msg in messages:
        msg["guild_id"] = context.get("guild_id")
        msg["guild_name"] = context.get("guild_name")
        msg["channel_name"] = context.get("channel_name")
        for attachment in msg.get("attachment_records", []):
            # Not every context knows the guild or the thread; keep what the record has.
            for key in ("guild_id", "thread_id"):
                if context.get(key) is not None:
                    attachment[key] = context[key]
    return messages


def _attachment_file_is_valid(attachment: dict) -> bool:
    path_value = attachment.get("local_path")
    expected_sha256 = attachment.get("sha256")
    if not path_value or not expected_sha256:
        return False
    path = Path(path_value)
    if not path.is_file():
        return False

    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
    except OSError:
        return False
    return (
        size == attachment.get("downloaded_bytes")
        and digest.hexdigest() == expected_sha256
    )


async def _persist_messages(
    db: MessageDB,
    messages: list[dict],
    *,
    attachments_dir: Path | None = None,
) -> tuple[WriteStats, int, int]:
    stats = db.upsert_messages_strict(messages)
    downloaded = failed = 0
    if attachments_dir is None:
        return stats, downloaded, failed

    for message in messages:
        records = {
            item["attachment_id"]: item
            for item in message.get("attachment_records", [])
        }
        for download in message.get("attachment_downloads", []):
            record = records[download["attachment_id"]]
            existing = db.get_attachment(
                message["channel_id"], message["msg_id"], download["attachment_id"]
            )
            if (
                existing
                and existing["download_status"] == "downloaded"
                and _attachment_file_is_valid(existing)
            ):
                continue
            result = await download_attachment(
                {**record, **download},
                attachments_dir,
            )
            attempted_at = datetime.now(timezone.utc).isoformat()
            db.update_attachment_download(
                record["channel_id"],
                record["message_id"],
                record["attachment_id"],
                status=result.status,
                local_path=str(result.local_path) if result.local_path else None,
                downloaded_bytes=result.downloaded_bytes,
                sha256=result.sha256,
                attempted_at=attempted_at,
                error=result.error,
            )
            if result.status == "downloaded":
                downloaded += 1
            else:
                failed += 1
    return stats, downloaded, failed


async def _recover_target_attachments(
    client,
    db: MessageDB,
    target_id: str,
    *,
    context: dict[str, str | None],
    attachments_dir: Path,
) -> tuple[int, int]:
    pending = []
    for attachment in db.list_attachments(channel_id=target_id):
        if attachment["download_status"] == "downloaded":
            path_value = attachment.get("local_path")
            if _attachment_file_is_valid(attachment):
                continue
            db.update_attachment_download(
                attachment["channel_id"],
                attachment["message_id"],
                attachment["attachment_id"],
                status="failed",
                local_path=path_value,
                downloaded_bytes=attachment.get("downloaded_bytes"),
                sha256=attachment.get("sha256"),
                attempted_at=datetime.now(timezone.utc).isoformat(),
                error="local_file_verification_failed",
            )
        pending.append(attachment)
    by_message: dict[tuple[str, str], list[dict]] = {}
    for attachment in pending:
        key = (attachment["channel_id"], attachment["message_id"])
        by_message.setdefault(key, []).append(attachment)

    downloaded = failed = 0
    for (channel_id, message_id), stored_attachments in by_message.items():
        try:
            raw = await fetch_message_raw(client, channel_id, message_id)
            message = canonicalize_message(raw, {**context, "channel_id": channel_id})
            _annotate_messages([message], context)
            db.upsert_messages_strict([message])
        except Exception as exc:
            attempted_at = datetime.now(timezone.utc).isoformat()
            for attachment in stored_attachments:
                db.update_attachment_download(
                    channel_id,
                    message_id,
                    attachment["attachment_id"],
                    status="failed",
                    local_path=None,
                    downloaded_bytes=None,
                    sha256=None,
                    attempted_at=attempted_at,
                    error=type(exc).__name__,
                )
                failed += 1
            continue

        downloads = {
            item["attachment_id"]: item
            for item in message.get("attachment_downloads", [])
        }
        records = {
            item["attachment_id"]: item
            for item in message.get("attachment_records", [])
        }
        for stored in stored_attachments:
            attachment_id = stored["attachment_id"]
            attempted_at = datetime.now(timezone.utc).isoformat()
            if attachment_id not in downloads:
                db.update_attachment_download(
                    channel_id,
                    message_id,
                    attachment_id,
                    status="missing",
                    local_path=None,
                    downloaded_bytes=None,
                    sha256=None,
                    attempted_at=attempted_at,
                    error="attachment_missing",
                )
                failed += 1
                continue

            result = await download_attachment(
                {**records[attachment_id], **downloads[attachment_id]},
                attachments_dir,
            )
            db.update_attachment_download(
                channel_id,
                message_id,
                attachment_id,
                status=result.status,
                local_path=str(result.local_path) if result.local_path else None,
                downloaded_bytes=result.downloaded_bytes,
                sha256=result.sha256,
                attempted_at=attempted_at,
                error=result.error,
            )
            if result.status == "downloaded":
                downloaded += 1
            else:
                failed += 1
    return downloaded, failed


async def _sync_target_all(
    client,
    db: MessageDB,
    target_id: str,
    *,
    target_kind: str,
    context: dict[str, str | None],
    attachments_dir: Path | None,
    refresh: bool = False,
) -> dict:
    if refresh:
        db.update_sync_state(
            target_id,
            target_kind,
            history_before=None,
            history_complete=0,
            newest_message_id=None,
            last_error=None,
        )
    state = db.get_sync_state(target_id)
    before = state.get("history_before") if state else None
    fetched = inserted = updated = unchanged = 0
    downloaded = failed_attachments = 0
    history_boundary = False

    if attachments_dir is not None:
        recovered, recovery_failures = await _recover_target_attachments(
            client,
            db,
            target_id,
            context=context,
            attachments_dir=attachments_dir,
        )
        downloaded += recovered
        failed_attachments += recovery_failures

    while True:
        messages = await fetch_messages(client, target_id, limit=100, before=before)
        if not messages:
            history_boundary = True
            db.update_sync_state(
                target_id,
                target_kind,
                history_before=before,
                history_complete=1,
                last_error=None,
            )
            break
        _annotate_messages(messages, context)
        stats, page_downloaded, page_failed = await _persist_messages(
            db, messages, attachments_dir=attachments_dir
        )
        fetched += len(messages)
        inserted += stats.inserted
        updated += stats.updated
        unchanged += stats.unchanged
        downloaded += page_downloaded
        failed_attachments += page_failed
        next_before = messages[0]["msg_id"]
        if next_before == before:
            raise RuntimeError(f"history cursor did not advance for {target_id}")
        before = next_before
        db.update_sync_state(
            target_id,
            target_kind,
            history_before=before,
            history_complete=0,
        )

    # Resume from the last confirmed boundary: rows stored by tail or sync may
    # sit beyond a gap, so the highest stored ID is not a safe cursor.
    state = db.get_sync_state(target_id) or {}
    newest = state.get("newest_message_id") or db.get_last_msg_id(target_id)
    current_boundary = False
    while True:
        messages = await fetch_messages(client, target_id, limit=100, after=newest)
        if not messages:
            current_boundary = True
            break
        _annotate_messages(messages, context)
        stats, page_downloaded, page_failed = await _persist_messages(
            db, messages, attachments_dir=attachments_dir
        )
        fetched += len(messages)
        inserted += stats.inserted
        updated += stats.updated
        unchanged += stats.unchanged
        downloaded += page_downloaded
        failed_attachments += page_failed
        next_newest = messages[-1]["msg_id"]
        if next_newest == newest:
            raise RuntimeError(f"current cursor did not advance for {target_id}")
        newest = next_newest

    synced_at = datetime.now(timezone.utc).isoformat()
    db.update_sync_state(
        target_id,
        target_kind,
        history_before=before,
        history_complete=int(history_boundary),
        newest_message_id=newest,
        last_synced_at=synced_at,
        last_error=None if failed_attachments == 0 else "attachment_failed",
    )
    return {
        "fetched_messages": fetched,
        "inserted_messages": inserted,
        "updated_messages": updated,
        "unchanged_messages": unchanged,
        "attachments_downloaded": downloaded,
        "attachments_failed": failed_attachments,
        "history_boundary_reached": history_boundary,
        "current_boundary_reached": current_boundary,
        "oldest_message_id": before,
        "newest_message_id": newest,
    }


def _format_message(msg: dict, *, include_channel: bool = False) -> str:
    """Format a single message for console output."""
    ts = str(msg.get("timestamp", ""))[:19]
    sender = msg.get("sender_name") or "Unknown"
    content = (msg.get("content") or "").replace("\n", " ")[:300]
    channel_name = msg.get("channel_name") or ""
    prefix = f"[cyan]#{channel_name}[/cyan] | " if include_channel and channel_name else ""
    return f"[dim]{ts}[/dim] {prefix}[bold]{sender}[/bold]: {content}"


def _tail_text(msg: dict) -> str:
    """Return the message text without attachment or embed placeholders."""
    raw = msg.get("raw_json")
    if isinstance(raw, str):
        with suppress(ValueError):
            raw = json.loads(raw)
    if isinstance(raw, dict):
        return raw.get("content") or ""
    return msg.get("content") or ""


def _emit_tail_message(msg: dict, *, as_jsonl: bool) -> None:
    """Emit one tail message in human or JSON Lines format."""
    if not as_jsonl:
        console.print(_format_message(msg))
        return

    timestamp = msg.get("timestamp")
    payload = {
        "version": 1,
        "type": "message",
        "msg_id": msg.get("msg_id"),
        "channel_id": msg.get("channel_id"),
        "sender_id": msg.get("sender_id"),
        "sender_name": msg.get("sender_name"),
        "content": _tail_text(msg),
        "timestamp": timestamp.isoformat() if isinstance(timestamp, datetime) else timestamp,
        "guild_id": msg.get("guild_id"),
        "guild_name": msg.get("guild_name"),
        "channel_name": msg.get("channel_name"),
    }
    click.echo(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


async def _tail_fetch_once(
    client,
    db: MessageDB,
    channel_id: str,
    *,
    after: str | None,
    fetch_limit: int,
    context: dict[str, str | None],
    store: bool,
) -> tuple[list[dict], str | None, int]:
    """Fetch a single incremental batch for tail mode."""
    messages = await fetch_messages(client, channel_id, limit=fetch_limit, after=after)
    if not messages:
        return [], after, 0

    _annotate_messages(messages, context)
    inserted = db.insert_batch(messages) if store else 0
    return messages, messages[-1]["msg_id"], inserted


@discord_group.command("guilds")
@structured_output_options
def dc_guilds(as_json: bool, as_yaml: bool):
    """List joined Discord servers."""

    async def _run():
        async with get_client() as client:
            return await list_guilds(client)

    guilds = asyncio.run(_run())

    if emit_structured(guilds, as_json=as_json, as_yaml=as_yaml):
        return

    table = Table(title="Discord Servers")
    table.add_column("ID", style="dim")
    table.add_column("Name", style="bold")
    table.add_column("Owner", justify="center")

    for g in guilds:
        table.add_row(g["id"], g["name"], "✓" if g["owner"] else "")

    console.print(table)
    console.print(f"\nTotal: {len(guilds)} servers")


@discord_group.command("channels")
@click.argument("guild")
@structured_output_options
def dc_channels(guild: str, as_json: bool, as_yaml: bool):
    """List text channels in a GUILD (server ID or name)."""

    async def _run():
        async with get_client() as client:
            guild_id = await resolve_guild_id(client, guild)
            if not guild_id:
                if emit_error("guild_not_found", f"Guild '{guild}' not found.", as_json=as_json, as_yaml=as_yaml):
                    raise SystemExit(1) from None
                console.print(f"[red]Guild '{guild}' not found.[/red]")
                return []
            return await list_channels(client, guild_id)

    channels = asyncio.run(_run())
    if not channels:
        return

    if emit_structured(channels, as_json=as_json, as_yaml=as_yaml):
        return

    table = Table(title="Text Channels")
    table.add_column("ID", style="dim")
    table.add_column("Name", style="bold")
    table.add_column("Topic", max_width=50)

    for ch in channels:
        table.add_row(ch["id"], f"#{ch['name']}", (ch.get("topic") or "")[:50])

    console.print(table)
    console.print(f"\nTotal: {len(channels)} text channels")


_DIAGNOSE_PROBES = (
    ("users_me", "/users/@me"),
    ("users_me_guilds", "/users/@me/guilds"),
    ("guild_probe", "/guilds/{guild}"),
    ("member_probe", "/guilds/{guild}/members/{me}"),
    ("channels_probe", "/guilds/{guild}/channels"),
    ("sample_channel_probe", "/channels/{sample}"),
)


def _diagnose_hints(report: dict, guild: str, *, matched: bool) -> list[str]:
    """Turn probe status codes into plain-language hints."""
    hints: list[str] = []
    status = {key: (report.get(key) or {}).get("status_code") for key, _ in _DIAGNOSE_PROBES}

    if status["users_me_guilds"] == 200 and not matched:
        if guild.isdigit():
            hints.append("Guild ID was not present in /users/@me/guilds for this token.")
        else:
            hints.append("Guild name did not match any guild returned by /users/@me/guilds.")
    if not matched:
        return hints
    if status["guild_probe"] == 403:
        hints.append("The account sees the guild in /users/@me/guilds but cannot fetch /guilds/{id}.")
    if status["member_probe"] == 404:
        hints.append("The account is not a member of the resolved guild.")
    elif status["member_probe"] == 403:
        hints.append("The account could not read its own guild member record.")
    if status["channels_probe"] == 403:
        hints.append("The account is in the guild but lacks permission to list guild channels.")
        hints.append("Check the account's roles and the View Channels overrides.")
    elif status["channels_probe"] == 200 and not report["channels_probe"].get("text_count"):
        hints.append("Guild channels were visible, but no text-style channels were returned.")
    return hints


@discord_group.command("diagnose")
@click.argument("guild")
@structured_output_options
def dc_diagnose(guild: str, as_json: bool, as_yaml: bool):
    """Diagnose this token's access to GUILD, probe by probe."""
    from ..exceptions import NotAuthenticatedError

    async def _probe():
        report: dict = {"input_guild": guild}
        async with get_client() as client:
            me_resp = await client.get("/users/@me")
            report["users_me"] = {"status_code": me_resp.status_code}
            if me_resp.status_code != 200:
                return error_payload(
                    "auth_probe_failed", "Could not fetch /users/@me.", details=report
                )
            me = me_resp.json()
            me_id = me.get("id", "")
            report["me"] = {
                "id": me_id,
                "username": me.get("username"),
                "global_name": me.get("global_name"),
                "bot": me.get("bot", False),
            }

            guilds_resp = await client.get("/users/@me/guilds")
            report["users_me_guilds"] = {"status_code": guilds_resp.status_code}
            guilds: list[dict] = guilds_resp.json() if guilds_resp.status_code == 200 else []
            if guilds_resp.status_code == 200:
                report["guild_count"] = len(guilds)

            if guild.isdigit():
                match = next((g for g in guilds if g["id"] == guild), None)
            else:
                match = next((g for g in guilds if guild.lower() in g["name"].lower()), None)

            if match:
                guild_id = match["id"]
                via = "users/@me/guilds"
            else:
                guild_id = guild if guild.isdigit() else None
                via = "input" if guild_id else "unresolved"
            report["resolved_guild"] = {
                "id": guild_id or "",
                "name": match.get("name") if match else "",
                "via": via,
            }

            if guild_id:
                guild_resp = await client.get(f"/guilds/{guild_id}")
                report["guild_probe"] = {"status_code": guild_resp.status_code}

                member_resp = await client.get(f"/guilds/{guild_id}/members/{me_id}")
                report["member_probe"] = {"status_code": member_resp.status_code}
                if member_resp.status_code == 200:
                    member = member_resp.json()
                    report["member_probe"]["role_count"] = len(member.get("roles", []))
                    report["member_probe"]["nick"] = member.get("nick")

                channels_resp = await client.get(f"/guilds/{guild_id}/channels")
                report["channels_probe"] = {"status_code": channels_resp.status_code}
                if channels_resp.status_code == 200:
                    channels = channels_resp.json()
                    text_channels = [ch for ch in channels if ch.get("type") in {0, 5, 15}]
                    report["channels_probe"]["count"] = len(channels)
                    report["channels_probe"]["text_count"] = len(text_channels)
                    if text_channels:
                        sample = text_channels[0]
                        sample_resp = await client.get(f"/channels/{sample['id']}")
                        report["sample_channel_probe"] = {
                            "status_code": sample_resp.status_code,
                            "channel_id": sample["id"],
                            "channel_name": sample.get("name"),
                        }

            report["hints"] = _diagnose_hints(report, guild, matched=match is not None)
            return success_payload(report)

    async def _run():
        try:
            return await _probe()
        except NotAuthenticatedError as exc:
            return error_payload("not_authenticated", str(exc))

    result = asyncio.run(_run())

    if emit_structured(result, as_json=as_json, as_yaml=as_yaml):
        if not result["ok"]:
            raise SystemExit(1)
        return

    if not result["ok"]:
        console.print(f"[red]{result['error']['message']}[/red]")
        raise SystemExit(1)

    data = result["data"]
    resolved = data["resolved_guild"]
    me = data["me"]
    table = Table(title="Guild Access Diagnosis", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")
    name = me.get("global_name") or me.get("username") or "?"
    table.add_row("Me", f"{name} (@{me.get('username', '?')}, {me.get('id')})")
    table.add_row(
        "Guild",
        f"{resolved['name'] or guild} ({resolved['id'] or 'unresolved'}, via {resolved['via']})",
    )
    for key, label in _DIAGNOSE_PROBES:
        probe = data.get(key)
        if not probe:
            continue
        extra = ""
        if key == "channels_probe" and probe["status_code"] == 200:
            extra = f" ({probe['text_count']} text of {probe['count']} total)"
        if key == "sample_channel_probe":
            extra = f" (#{probe.get('channel_name')} / {probe['channel_id']})"
        table.add_row(label, f"{probe['status_code']}{extra}")
    console.print(table)

    for hint in data["hints"]:
        console.print(f"- {hint}")


@discord_group.command("history")
@click.argument("channel")
@click.option("-n", "--limit", default=1000, help="Max messages to fetch")
@click.option("--before", help="Fetch messages older than this message ID")
@click.option("--all", "fetch_all", is_flag=True, help="Fetch all history without a message cap")
@click.option("--refresh", is_flag=True, help="Restart a complete history scan")
@click.option("--guild-name", help="Guild name to store with messages")
@click.option("--channel-name", help="Channel name to store with messages")
@click.option(
    "--attachments-dir",
    type=click.Path(path_type=Path, file_okay=False),
    help="Download attachments under this directory",
)
@structured_output_options
def dc_history(
    channel: str,
    limit: int,
    before: str | None,
    fetch_all: bool,
    refresh: bool,
    guild_name: str | None,
    channel_name: str | None,
    attachments_dir: Path | None,
    as_json: bool,
    as_yaml: bool,
):
    """Fetch historical messages from CHANNEL (an ID, or the name of a stored channel)."""
    channel = _channel_id_arg(channel)
    if fetch_all and before is not None:
        raise click.UsageError("--all cannot be combined with --before")
    if refresh and not fetch_all:
        raise click.UsageError("--refresh requires --all")

    async def _run():
        with MessageDB() as db:
            async with get_client() as client:
                context = await _fetch_channel_context(client, channel)
                if channel_name:
                    context["channel_name"] = channel_name
                elif context.get("channel_name") is None:
                    context["channel_name"] = channel

                if guild_name:
                    context["guild_name"] = guild_name

                if fetch_all:
                    return await _sync_target_all(
                        client,
                        db,
                        channel,
                        target_kind="channel",
                        context=context,
                        attachments_dir=attachments_dir,
                        refresh=refresh,
                    )

                if as_json or as_yaml:
                    messages = await fetch_messages(
                        client,
                        channel,
                        limit=limit,
                        before=before,
                    )
                else:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[progress.description]{task.description}"),
                        console=console,
                    ) as progress:
                        task = progress.add_task(
                            f"Fetching messages from {context.get('channel_name') or channel}...",
                            total=None,
                        )
                        messages = await fetch_messages(
                            client,
                            channel,
                            limit=limit,
                            before=before,
                        )
                        progress.update(
                            task, description=f"Fetched {len(messages)} messages"
                        )

                _annotate_messages(messages, context)

                stats, downloaded, failed = await _persist_messages(
                    db, messages, attachments_dir=attachments_dir
                )
                return len(messages), stats, downloaded, failed

    result = asyncio.run(_run())
    if fetch_all:
        if emit_structured(result, as_json=as_json, as_yaml=as_yaml):
            if result["attachments_failed"]:
                raise SystemExit(1)
            return
        console.print(
            f"Fetched {result['fetched_messages']} messages; "
            f"history/current boundaries confirmed"
        )
        if result["attachments_failed"]:
            raise SystemExit(1)
        return

    total, stats, downloaded, failed = result
    payload = {
        "fetched": total,
        "stored": stats.inserted,
        "inserted_messages": stats.inserted,
        "updated_messages": stats.updated,
        "unchanged_messages": stats.unchanged,
        "attachments_downloaded": downloaded,
        "attachments_failed": failed,
    }
    if emit_structured(payload, as_json=as_json, as_yaml=as_yaml):
        return
    console.print(f"\n[green]✓[/green] Fetched {total} messages, stored {stats.inserted} new")


@discord_group.command("forum-posts")
@click.argument("forum")
@structured_output_options
def dc_forum_posts(forum: str, as_json: bool, as_yaml: bool):
    """Discover active and archived public posts in a Forum."""

    async def _run():
        async with get_client() as client:
            return await discover_forum_threads(client, forum)

    forum_data, threads = asyncio.run(_run())
    payload = {"forum": forum_data, "threads": threads, "count": len(threads)}
    if emit_structured(payload, as_json=as_json, as_yaml=as_yaml):
        return
    console.print(f"{forum_data.get('name') or forum}: {len(threads)} posts")
    for thread in threads:
        console.print(f"  {thread['thread_id']}  {thread['name']}")


@discord_group.command("forum-sync")
@click.argument("forum")
@click.option("--refresh", is_flag=True, help="Restart every discovered thread scan")
@click.option(
    "--attachments-dir",
    type=click.Path(path_type=Path, file_okay=False),
    help="Download attachments under this directory",
)
@structured_output_options
def dc_forum_sync(
    forum: str,
    refresh: bool,
    attachments_dir: Path | None,
    as_json: bool,
    as_yaml: bool,
):
    """Discover a Forum and serially sync each public thread."""

    async def _run():
        failures = []
        completed = 0
        fetched_total = 0
        async with get_client() as client:
            forum_data, threads = await discover_forum_threads(client, forum)
            discovered_at = datetime.now(timezone.utc).isoformat()
            forum_guild_id = forum_data.get("guild_id")
            guild = None
            if forum_guild_id:
                # The name is cosmetic: a rate limit here must not stop the sync.
                with suppress(RateLimitError):
                    guild = await get_guild_info(client, forum_guild_id)
            guild_name = guild.get("name") if guild else None
            with MessageDB() as db:
                db.complete_forum_discovery(forum, threads, discovered_at)
                # Rows stored by earlier versions are not re-fetched; repair them in place.
                db.fill_missing_attachment_thread_ids(forum)
                if guild_name:
                    db.fill_missing_guild_name(forum_guild_id, guild_name)
                for thread in threads:
                    thread_id = thread["thread_id"]
                    try:
                        result = await _sync_target_all(
                            client,
                            db,
                            thread_id,
                            target_kind="thread",
                            context={
                                "guild_id": thread["guild_id"],
                                "guild_name": guild_name,
                                "channel_name": thread["name"],
                                "thread_id": thread_id,
                            },
                            attachments_dir=attachments_dir,
                            refresh=refresh,
                        )
                        fetched_total += result["fetched_messages"]
                        if result["attachments_failed"]:
                            failures.append(
                                {"thread_id": thread_id, "error": "attachment_failed"}
                            )
                        else:
                            completed += 1
                    except Exception as exc:
                        error = type(exc).__name__
                        db.update_sync_state(thread_id, "thread", last_error=error)
                        failures.append({"thread_id": thread_id, "error": error})
        return forum_data, threads, fetched_total, completed, failures

    forum_data, threads, fetched_total, completed, failures = asyncio.run(_run())
    payload = {
        "forum": forum_data,
        "discovered_threads": len(threads),
        "completed_threads": completed,
        "failed_threads": len(failures),
        "fetched_messages": fetched_total,
        "failures": failures,
    }
    if emit_structured(payload, as_json=as_json, as_yaml=as_yaml):
        if failures:
            raise SystemExit(1)
        return
    console.print(
        f"Synced {completed}/{len(threads)} Forum threads, {fetched_total} messages"
    )
    if failures:
        raise SystemExit(1)


@discord_group.command("sync")
@click.argument("channel")
@click.option("-n", "--limit", default=5000, help="Max messages per sync")
@structured_output_options
def dc_sync(channel: str, limit: int, as_json: bool, as_yaml: bool):
    """Incremental sync — fetch only new messages from CHANNEL."""
    channel = _channel_id_arg(channel)

    async def _run():
        with MessageDB() as db:
            last_id = db.get_last_msg_id(channel)
            if last_id:
                console.print(f"Syncing from msg_id > {last_id}...")

            async with get_client() as client:
                context = await _fetch_channel_context(client, channel)

                with Progress(
                    SpinnerColumn(),
                    TextColumn("[progress.description]{task.description}"),
                    console=console,
                ) as progress:
                    task_id = progress.add_task(
                        f"Syncing {context.get('channel_name') or channel}...",
                        total=None,
                    )
                    messages = await fetch_messages(client, channel, limit=limit, after=last_id)
                    progress.update(task_id, description=f"Fetched {len(messages)} new messages")

                _annotate_messages(messages, context)

                inserted = db.insert_batch(messages)
                return len(messages), inserted

    total, inserted = asyncio.run(_run())
    payload = {"fetched": total, "stored": inserted}
    if emit_structured(payload, as_json=as_json, as_yaml=as_yaml):
        return
    console.print(f"\n[green]✓[/green] Synced {total} messages, stored {inserted} new")


@discord_group.command("tail")
@click.argument("channel")
@click.option("-n", "--limit", default=20, help="Show last N messages before following")
@click.option("--interval", default=5.0, type=click.FloatRange(min=0.5), help="Polling interval in seconds")
@click.option("--poll-limit", default=100, type=click.IntRange(1, 100), help="Max new messages fetched per poll")
@click.option("--store/--no-store", default=True, help="Store tailed messages in local SQLite")
@click.option("--once", is_flag=True, help="Show initial snapshot and exit")
@click.option("--jsonl", is_flag=True, help="Emit one JSON object per message on stdout")
def dc_tail(
    channel: str,
    limit: int,
    interval: float,
    poll_limit: int,
    store: bool,
    once: bool,
    jsonl: bool,
):
    """Tail a channel and follow new messages."""
    channel = _channel_id_arg(channel)

    async def _run():
        with MessageDB() as db:
            async with get_client() as client:
                context = await _fetch_channel_context(client, channel)
                channel_label = context.get("channel_name") or channel
                guild_label = context.get("guild_name")
                scope = f"{guild_label} > #{channel_label}" if guild_label else f"#{channel_label}"
                last_id = db.get_last_msg_id(channel)

                if limit > 0:
                    initial = await fetch_messages(client, channel, limit=limit)
                    _annotate_messages(initial, context)
                    if store and initial:
                        db.insert_batch(initial)
                    for msg in initial:
                        _emit_tail_message(msg, as_jsonl=jsonl)
                    if initial:
                        last_id = initial[-1]["msg_id"]
                elif last_id is None:
                    latest = await fetch_messages(client, channel, limit=1)
                    if latest:
                        _annotate_messages(latest, context)
                        if store:
                            db.insert_batch(latest)
                        last_id = latest[-1]["msg_id"]

                if once:
                    return

                console.print(
                    f"\n[green]Watching[/green] {scope} "
                    f"[dim](poll every {interval:g}s, Ctrl-C to stop)[/dim]"
                )

                while True:
                    messages, last_id, inserted = await _tail_fetch_once(
                        client,
                        db,
                        channel,
                        after=last_id,
                        fetch_limit=poll_limit,
                        context=context,
                        store=store,
                    )
                    for msg in messages:
                        _emit_tail_message(msg, as_jsonl=jsonl)
                    if messages and store:
                        console.print(f"[dim]+{inserted} stored[/dim]")
                    await asyncio.sleep(interval)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped tailing.[/yellow]")


@discord_group.command("sync-all")
@click.option("-n", "--limit", default=5000, help="Max messages per channel")
def dc_sync_all(limit: int):
    """Sync every text channel of every guild the account can see.

    Channels are discovered from the Discord API, not from the local database.
    """

    async def _run():
        with MessageDB() as db:
            async with get_client() as client:
                guilds = await list_guilds(client)
                channels: list[dict[str, str | None]] = []
                for guild in guilds:
                    guild_channels = await list_channels(client, guild["id"])
                    for channel in guild_channels:
                        if channel.get("type") == 15:
                            continue
                        channels.append(
                            {
                                "guild_id": guild["id"],
                                "guild_name": guild["name"],
                                "channel_id": channel["id"],
                                "channel_name": channel["name"],
                            }
                        )

                if not channels:
                    if emit_error("no_channels", "No text channels found for this account."):
                        return {}
                    console.print("[yellow]No text channels found for this account.[/yellow]")
                    return {}

                console.print(
                    f"Discovered {len(channels)} channels across {len(guilds)} guilds. Syncing..."
                )

                results: dict[str, int] = {}
                for ch in channels:
                    ch_id = ch["channel_id"]
                    ch_name = ch.get("channel_name") or ch_id
                    last_id = db.get_last_msg_id(ch_id)
                    try:
                        messages = await fetch_messages(client, ch_id, limit=limit, after=last_id)
                        _annotate_messages(messages, ch)
                        db.fill_missing_guild_id(ch_id, ch["guild_id"])
                        inserted = db.insert_batch(messages)
                        results[ch_name] = inserted
                        if inserted > 0:
                            console.print(f"  [green]✓[/green] {ch_name}: +{inserted}")
                        else:
                            console.print(f"  [dim]✓ {ch_name}: no new messages[/dim]")
                    except Exception as e:
                        console.print(f"  [red]✗ {ch_name}: {e}[/red]")
                        results[ch_name] = 0
                return results

    results = asyncio.run(_run())
    total_new = sum(results.values())
    console.print(f"\n[green]✓[/green] Synced {total_new} new messages across {len(results)} channels")


@discord_group.command("search")
@click.argument("guild")
@click.argument("keyword")
@click.option("-c", "--channel", help="Filter by channel ID")
@click.option("-n", "--limit", default=25, help="Max results")
@structured_output_options
def dc_search(guild: str, keyword: str, channel: str | None, limit: int, as_json: bool, as_yaml: bool):
    """Search messages in a GUILD by KEYWORD (Discord native search)."""

    async def _run():
        async with get_client() as client:
            guild_id = await resolve_guild_id(client, guild)
            if not guild_id:
                if emit_error("guild_not_found", f"Guild '{guild}' not found.", as_json=as_json, as_yaml=as_yaml):
                    raise SystemExit(1) from None
                console.print(f"[red]Guild '{guild}' not found.[/red]")
                return []
            return await search_guild_messages(client, guild_id, keyword, channel_id=channel, limit=limit)

    results = asyncio.run(_run())

    if not results:
        if emit_structured([], as_json=as_json, as_yaml=as_yaml):
            return
        console.print("[yellow]No messages found.[/yellow]")
        return

    if emit_structured(results, as_json=as_json, as_yaml=as_yaml):
        return

    for msg in results:
        ts = str(msg.get("timestamp", ""))[:19]
        sender = msg.get("sender_name") or "Unknown"
        content = (msg.get("content") or "")[:200]
        console.print(f"[dim]{ts}[/dim] [bold]{sender}[/bold]: {content}")

    console.print(f"\n[dim]Found {len(results)} messages[/dim]")


@discord_group.command("members")
@click.argument("guild")
@click.option("-n", "--max", "limit", default=50, help="Max members to list")
@structured_output_options
def dc_members(guild: str, limit: int, as_json: bool, as_yaml: bool):
    """List members of a GUILD (server)."""

    async def _run():
        async with get_client() as client:
            guild_id = await resolve_guild_id(client, guild)
            if not guild_id:
                if emit_error("guild_not_found", f"Guild '{guild}' not found.", as_json=as_json, as_yaml=as_yaml):
                    raise SystemExit(1) from None
                console.print(f"[red]Guild '{guild}' not found.[/red]")
                return []
            return await list_members(client, guild_id, limit=limit)

    members = asyncio.run(_run())

    if not members:
        if emit_structured([], as_json=as_json, as_yaml=as_yaml):
            return
        console.print("[yellow]No members found (may require Privileged Intents).[/yellow]")
        return

    if emit_structured(members, as_json=as_json, as_yaml=as_yaml):
        return

    table = Table(title=f"Members ({len(members)})")
    table.add_column("ID", style="dim")
    table.add_column("Username", style="bold")
    table.add_column("Display", style="cyan")
    table.add_column("Nick", style="green")
    table.add_column("Bot", justify="center")

    for m in members:
        display = m.get("global_name") or ""
        table.add_row(
            m["id"],
            f"@{m['username']}" if m.get("username") else "—",
            display,
            m.get("nick") or "",
            "🤖" if m.get("bot") else "",
        )

    console.print(table)


@discord_group.command("info")
@click.argument("guild")
@structured_output_options
def dc_info(guild: str, as_json: bool, as_yaml: bool):
    """Show detailed info about a GUILD (server)."""

    async def _run():
        async with get_client() as client:
            guild_id = await resolve_guild_id(client, guild)
            if not guild_id:
                if emit_error("guild_not_found", f"Could not find guild: {guild}", as_json=as_json, as_yaml=as_yaml):
                    raise SystemExit(1) from None
                return None
            return await get_guild_info(client, guild_id)

    info = asyncio.run(_run())
    if not info:
        console.print(f"[red]Could not find guild: {guild}[/red]")
        return

    if emit_structured(info, as_json=as_json, as_yaml=as_yaml):
        return

    table = Table(title="Guild Info", show_header=False)
    table.add_column("Field", style="bold")
    table.add_column("Value")

    for k, v in info.items():
        table.add_row(k, str(v) if v is not None else "—")

    console.print(table)
