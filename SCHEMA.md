# Structured Output Schema

`discord-cli` uses a shared agent-friendly envelope for machine-readable output.

## Success

```yaml
ok: true
schema_version: "1"
data: ...
```

## Error

```yaml
ok: false
schema_version: "1"
error:
  code: channel_resolution_error
  message: Channel 'gen' matches multiple local channels.
```

## Error codes of `dc` commands

Every `dc` command fails with the error envelope and exit status 1, never with a traceback:

| Code | Meaning |
| --- | --- |
| `not_authenticated` | `DISCORD_TOKEN` is not set |
| `invalid_token` | Discord answered 401 |
| `forbidden` | Discord answered 403: the account has no access |
| `not_found`, `bad_request` | Discord answered 404 or 400, usually a wrong ID |
| `rate_limited` | Still rate limited after the retries |
| `discord_api_error` | Any other HTTP error; see `details.status_code` |
| `connection_error` | Discord could not be reached |

`dc history`, `dc sync` and `dc tail` accept a channel ID or the name of a channel already stored locally.

## Message rows

`search`, `recent` and `today` return message rows with these keys: `id`, `platform`, `guild_id`, `guild_name`, `channel_id`, `channel_name`, `msg_id`, `sender_id`, `sender_name`, `content`, `timestamp`, `reply_to_message_id`. They never include `raw_json`.

`export -f json|yaml` uses the success envelope, on stdout and in the `-o` file alike: `data` is the list of full stored rows in chronological order, with `raw_json` as an object (`null` for rows stored before lossless storage). The document is streamed row by row. `export -f text` is always plain text with no envelope. Without `-f`, a file written with `-o` is text, and stdout follows the usual rule (`OUTPUT`, then YAML when stdout is not a TTY, else text). With no matching messages, structured output on stdout is the error envelope with code `no_messages` and exit status 1.

## Tail JSON Lines

`discord dc tail --jsonl` is a streaming protocol and does not use the success envelope. Each stdout line is one schema version 1 message event:

```json
{"version":1,"type":"message","msg_id":"123","channel_id":"456","sender_id":"789","sender_name":"Alice","content":"Complete message text","timestamp":"2026-03-10T05:00:00+00:00","guild_id":"10","guild_name":"Dev","channel_name":"general"}
```

`guild_id`, `guild_name`, and `channel_name` may be `null`. `content` is the complete Discord message text and may be empty; it excludes attachment and embed placeholders. Diagnostics are written to stderr.

## Notes

- `--yaml` and `--json` both use this envelope
- non-TTY stdout defaults to YAML
- query commands return arrays or dicts under `data`
- `status` returns `data.authenticated` plus `data.user`
- `whoami` returns `data.user`

## Lossless message storage

Every remote message write stores the canonical Discord Message Object in
`messages.raw_json`. Temporary Discord attachment query parameters (`ex`, `is`,
and `hm`) are removed from persisted URLs. Download-time signed URLs stay in
memory only.

The normalized message row also projects source, edit, reply, and observation
fields. Attachment metadata and download evidence are stored in the
`attachments` table. Forum post metadata is stored in `threads`; history and
discovery checkpoints are stored in `sync_state`.

## Archive generations

`discord archive TARGET -o OUTPUT_DIR` creates a new directory under
`OUTPUT_DIR/generations/` and atomically publishes it through
`OUTPUT_DIR/current`.

| File | Row meaning |
|------|-------------|
| `messages.raw.jsonl` | Message context plus the nested canonical Message Object |
| `messages.normalized.jsonl` | SQLite message projection |
| `messages.csv` | One normalized analysis row per message |
| `threads.jsonl` | One Forum thread per row; Forum targets only |
| `message-embeds.jsonl` | One complete embed object per row |
| `message-embed-fields.csv` | One embed field per row |
| `message-links.csv` | Links from content, embeds, components, and attachments |
| `message-reactions.csv` | Reaction aggregates observed with the Message Object |
| `attachments.jsonl` | Attachment metadata, local path, bytes, SHA-256, and status |
| `manifest.json` | Counts, hashes, completeness checks, and failures |

The manifest is `completed` only when message boundaries, raw data, row counts,
and attachment evidence all pass. Missing or external attachment files, failed
threads, incomplete cursors, or legacy `raw_json = NULL` rows produce `partial`.
A channel or thread that was scanned to both boundaries and holds no messages counts
as complete.
