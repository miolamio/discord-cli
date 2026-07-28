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
