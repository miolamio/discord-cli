# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Commands, file layout, coding style, testing and commit conventions are in AGENTS.md, imported
here. Keep shared guidance there; this file adds only the architecture and the traps.

@AGENTS.md

Run a single test with `uv run python -m pytest tests/test_db.py::test_name`.

## Architecture

`discord` is a local-first Discord client: it pulls messages from the Discord API with a **user
token** into SQLite, and most commands then read only that database. It is read-only towards
Discord by decision: every API call is a GET. Do not add commands that post, edit or delete.

```
discord auth --save  ->  DISCORD_TOKEN in ./.env
discord dc history|sync|sync-all|tail  ->  client.fetch_messages  ->  MessageDB.insert_batch
discord search|recent|today|top|timeline|stats  ->  MessageDB only (no network)
discord dc forum-sync FORUM  ->  discover threads, then the full scan per thread
discord export|purge|archive  ->  resolve channel in DB, then read, delete or write an archive
```

This fork is upstream `jackwener/discord-cli` plus work merged from community forks (lossless
storage, forum sync and archive from learnerLj; `dc tail --jsonl`; `dc diagnose`). The remotes are
`origin` (this fork) and `upstream`.

### Command registration (`cli/main.py`)

- `auth`, `status` and `whoami` are defined in `main.py` itself; `archive` comes from
  `cli/archive.py`.
- `discord_group` is mounted as the `dc` subgroup. A new API command needs
  `@discord_group.command`.
- `query_group` and `data_group` are containers only: a loop at the bottom of `main.py` copies
  their commands onto the top level, so a new command in `query.py` or `data.py` appears as
  `discord <name>` with no further wiring.
- Two commands are both called `search`: `discord search` queries the local DB, and
  `discord dc search GUILD KEYWORD` calls Discord's own search.

### API client (`client.py`, `config.py`, `auth.py`)

- `get_client()` is an async context manager around `httpx.AsyncClient` (API v10). Click commands
  are sync: each defines a local `async def _run()` and calls `asyncio.run(_run())`.
- The token is read only from `DISCORD_TOKEN`. `config.py` loads the first `.env` it finds at
  import time (the current directory, then the repo root). The token is sent raw, with no `Bot`
  prefix, alongside browser-like headers.
- `auth.py` serves only `discord auth`: it scans the local storage of Discord and browsers for
  token candidates, `main.py` validates each against `/users/@me`, and `--save` writes `.env` in
  the current directory.
- `_get` retries HTTP 429 up to three times and then raises `RateLimitError`; other HTTP errors
  raise `httpx.HTTPStatusError`. Do not catch these in commands: every `dc` command is an
  `_ApiCommand` (`discord_group.command_class`), which turns them into the error envelope and
  exit status 1. The codes are listed in SCHEMA.md.
- `fetch_messages` pages 100 at a time, either `after` an ID (incremental sync) or `before`
  (history), and returns `message_data.canonicalize_message` results: the `content` column keeps
  the `[attachment: name]` and `[embed: title]` placeholders, while `raw_json` holds the full
  Discord message. Signed CDN parameters are stripped from URL fields but message text is kept
  byte for byte.
- `discover_forum_threads` lists a forum's active and archived public threads; a thread is then
  synced like a channel, with its ID as `channel_id`.

### Storage (`db.py`)

- Tables: `messages` (unique on `(platform, channel_id, msg_id)`), `attachments`, `threads` and
  `sync_state` (checkpoints for `dc history --all` and `dc forum-sync`). Every open runs
  `CREATE TABLE IF NOT EXISTS` plus an additive `ALTER TABLE ADD COLUMN` migration, so an
  upstream v0.2.8 database keeps working. There is no FTS: search is `content LIKE '%kw%'`.
- The DB is `$DB_PATH`, or `messages.db` under `$DATA_DIR`, or under the platform data directory
  (`~/Library/Application Support/discord-cli` on macOS).
- `insert_batch` is an upsert: a re-fetched message updates its row, but a `None` guild or
  channel name never overwrites a stored one. It returns the number of new rows.
- `msg_id` is TEXT: compare it with `CAST(msg_id AS INTEGER)`, as `get_last_msg_id` does.
  `timestamp` is an ISO string compared as text against UTC cutoffs, so store timestamps in UTC.
- The full scan resumes forward from `sync_state.newest_message_id`, not from the highest stored
  ID, because `dc tail` and `dc sync` can store rows beyond a gap. `delete_channel` clears the
  checkpoints with the messages.
- Channel names resolve only against the local DB (`MessageDB.find_channels`: exact ID, then exact
  name, then substring) through `cli/_channels.py`, and only in `query.py` and `data.py`. The `dc`
  commands take channel IDs; `dc history`, `dc sync` and `dc tail` also accept the name of a
  stored channel through `_channel_id_arg`.

### Output contract (`cli/_output.py`, `SCHEMA.md`)

- Every module creates `Console(stderr=True)`: human output (tables, progress) goes to stderr and
  only structured output goes to stdout.
- The format is chosen in this order: `--json` or `--yaml`, then the `OUTPUT` environment variable
  (`json`, `yaml`, `rich`, `auto`), then YAML when stdout is not a TTY and rich when it is.
- `emit_structured` wraps data as `{ok: true, schema_version: "1", data}`. `emit_error` prints
  `{ok: false, schema_version, error: {code, message, details?}}` on stdout, and the command then
  exits with status 1. Exit codes are only 0 and 1.
- `export -f json|yaml` streams the success envelope by hand (`data._write_messages`), to stdout
  and to the `-o` file alike; `-f text` has no envelope.
- Exceptions to the contract: `purge` has no structured output; `dc sync-all` has no `--json`/`--yaml` flags; `dc tail --jsonl` is a
  streaming protocol with its own per-line schema.

## Tests

- `tests/conftest.py` sets `OUTPUT=rich` by default, so a test of the non-TTY YAML default must set
  `OUTPUT=auto`.
- Tests patch names on `discord_cli.cli.discord_cmds` (`get_client`, `fetch_messages`,
  `list_guilds`, ...) and never httpx transport. `status` and `whoami` import `httpx` and the
  client inside the function body so that tests can patch them at the source; keep those imports
  lazy.
- Tests are plain sync functions. `pytest-asyncio` is installed but no `asyncio_mode` is configured.

## Releases and docs

- The version lives in `pyproject.toml`; `__init__.py` and `--version` read it from package
  metadata. `SKILL.md` front matter repeats it and must be bumped by hand in the same commit.
- Pushing a `v*` tag runs CI and then publishes to PyPI as `kabi-discord-cli` through trusted
  publishing.
- A change to commands or output must be reflected in `README.md`, `README_CN.md`, `SKILL.md` and
  `SCHEMA.md`.
- Known stale leftovers from the removal of the AI commands: `SKILL.md` still advertises
  "AI analysis", `.env.example` still lists `ANTHROPIC_API_KEY`, and `CONTRIBUTING.md` installs an
  `ai` extra that no longer exists (use `uv sync --extra dev`). `CHANGELOG.md` stops at 0.2.3.
