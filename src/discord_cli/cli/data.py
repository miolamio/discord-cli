"""Data commands — export, purge."""

import json
from collections.abc import Iterable
from itertools import chain
from typing import TextIO

import click
from rich.console import Console

from ..db import MessageDB
from ._channels import resolve_channel_id_or_raise
from ._output import (
    SCHEMA_VERSION,
    default_structured_format,
    dump_structured,
    error_payload,
)

console = Console(stderr=True)


def _decode_raw_json(messages: Iterable[dict]) -> Iterable[dict]:
    """Yield rows with raw_json as an object, not a JSON string inside JSON."""
    for message in messages:
        raw = message.get("raw_json")
        if isinstance(raw, str):
            try:
                message["raw_json"] = json.loads(raw)
            except ValueError:
                pass
        yield message


def _write_messages(stream: TextIO, messages: Iterable[dict], fmt: str) -> int:
    """Stream rows as text, or as the success envelope with the rows under data."""
    count = 0

    if fmt == "json":
        stream.write(f'{{\n  "ok": true,\n  "schema_version": "{SCHEMA_VERSION}",\n  "data": [')
        for message in _decode_raw_json(messages):
            rendered = json.dumps(message, ensure_ascii=False, indent=2, default=str)
            # Not splitlines(): it also breaks on U+2028 and U+0085 inside strings.
            rendered = "\n".join(f"    {line}" for line in rendered.split("\n"))
            stream.write(("\n" if count == 0 else ",\n") + rendered)
            count += 1
        stream.write("\n  ]\n}\n" if count else "]\n}\n")
        return count

    if fmt == "yaml":
        header = dump_structured({"ok": True, "schema_version": SCHEMA_VERSION}, fmt="yaml")
        rows = _decode_raw_json(messages)
        first = next(rows, None)
        if first is None:
            stream.write(header + "data: []\n")
            return 0
        stream.write(header + "data:\n")
        for message in chain((first,), rows):
            stream.write(dump_structured([message], fmt="yaml"))
            count += 1
        return count

    for message in messages:
        timestamp = (message.get("timestamp") or "")[:19]
        sender = message.get("sender_name") or "Unknown"
        text = message.get("content") or ""
        if count:
            stream.write("\n")
        stream.write(f"[{timestamp}] {sender}: {text}")
        count += 1
    return count


@click.group("data", invoke_without_command=True)
def data_group():
    """Data management commands (registered at top-level)."""
    pass


@data_group.command("export")
@click.argument("channel")
@click.option(
    "-f",
    "--format",
    "fmt",
    type=click.Choice(["text", "json", "yaml"]),
    help="Default: text, or the structured default (YAML) when stdout is piped",
)
@click.option("-o", "--output", "output_file", help="Output file path")
@click.option("--hours", type=int, help="Only export last N hours")
def export(channel: str, fmt: str | None, output_file: str | None, hours: int | None):
    """Export messages from CHANNEL as text, JSON or YAML.

    JSON and YAML use the {ok, schema_version, data} envelope, on stdout and in a file.
    """
    if fmt is None:
        # No explicit format: a file gets text, stdout follows OUTPUT and the TTY.
        structured = (
            None if output_file else default_structured_format(as_json=False, as_yaml=False)
        )
        fmt = structured or "text"

    with MessageDB() as db:
        channel_id = resolve_channel_id_or_raise(db, channel)
        messages = iter(
            db.iter_recent(
                channel_id=channel_id,
                hours=hours,
                limit=None,
            )
        )
        first = next(messages, None)

        if first is None:
            if fmt in {"json", "yaml"} and output_file is None:
                payload = error_payload("no_messages", f"No messages found for '{channel}'.")
                click.echo(dump_structured(payload, fmt=fmt))
                raise SystemExit(1) from None
            console.print(f"[yellow]No messages found for '{channel}'.[/yellow]")
            return

        rows = chain((first,), messages)
        if output_file:
            with open(output_file, "w", encoding="utf-8") as stream:
                count = _write_messages(stream, rows, fmt)
            console.print(f"[green]✓[/green] Exported {count} messages to {output_file}")
        else:
            _write_messages(click.get_text_stream("stdout"), rows, fmt)


@data_group.command("purge")
@click.argument("channel")
@click.option("-y", "--yes", is_flag=True, help="Skip confirmation")
def purge(channel: str, yes: bool):
    """Delete all stored messages for CHANNEL."""
    with MessageDB() as db:
        channel_id = resolve_channel_id_or_raise(db, channel)
        if not yes:
            count = db.count(channel_id)
            if not click.confirm(f"Delete {count} messages from channel {channel_id}?"):
                return

        deleted = db.delete_channel(channel_id)

    console.print(f"[green]✓[/green] Deleted {deleted} messages")
