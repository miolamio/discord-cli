# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Commands, file layout, coding style, testing and commit conventions are in AGENTS.md, imported
here. Keep shared guidance there; this file adds only the architecture and the traps.

@AGENTS.md

Run a single test with `uv run python -m pytest tests/test_db.py::test_name`.

## Architecture

`discord` is a local-first Discord client: it pulls messages from the Discord API with a **user
token** into one SQLite table, and most commands then read only that table.

```
discord auth --save  ->  DISCORD_TOKEN in ./.env
discord dc history|sync|sync-all|tail  ->  client.fetch_messages  ->  MessageDB.insert_batch
discord search|recent|today|top|timeline|stats  ->  MessageDB only (no network)
discord export|purge  ->  resolve channel in DB, then read or delete
```

### Command registration (`cli/main.py`)

- `auth`, `status` and `whoami` are defined in `main.py` itself.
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
- `_get` retries HTTP 429 up to three times and then raises `RateLimitError`. Other HTTP errors
  escape as `httpx.HTTPStatusError`. There is no global error handler, so most `dc` commands show a
  traceback on a missing token or an HTTP failure; only some paths call `emit_error`.
- `fetch_messages` pages 100 at a time, either `after` an ID (incremental sync) or `before`
  (history). Attachments and embeds are flattened into `content` as `[attachment: name]` and
  `[embed: title]`.

### Storage (`db.py`)

- One table, `messages`, unique on `(platform, channel_id, msg_id)`, created with
  `CREATE TABLE IF NOT EXISTS` on every open. There are no migrations and no FTS: search is
  `content LIKE '%kw%'`.
- The DB is `$DB_PATH`, or `messages.db` under `$DATA_DIR`, or under the platform data directory
  (`~/Library/Application Support/discord-cli` on macOS).
- `insert_batch` uses `INSERT OR IGNORE` and returns the number of new rows. It logs and returns 0
  on `sqlite3.Error` instead of raising.
- `msg_id` is TEXT and `timestamp` is an ISO string; both are compared as strings
  (`MAX(msg_id)` gives the sync cursor, and time filters compare against UTC cutoffs). Store
  timestamps in UTC.
- Channel names resolve only against the local DB (`MessageDB.find_channels`: exact ID, then exact
  name, then substring) through `cli/_channels.py`, and only in `query.py` and `data.py`. The `dc`
  commands take channel **IDs**: a name given to `dc sync` finds no cursor and triggers a full fetch.

### Output contract (`cli/_output.py`, `SCHEMA.md`)

- Every module creates `Console(stderr=True)`: human output (tables, progress) goes to stderr and
  only structured output goes to stdout.
- The format is chosen in this order: `--json` or `--yaml`, then the `OUTPUT` environment variable
  (`json`, `yaml`, `rich`, `auto`), then YAML when stdout is not a TTY and rich when it is.
- `emit_structured` wraps data as `{ok: true, schema_version: "1", data}`. `emit_error` prints
  `{ok: false, schema_version, error: {code, message, details?}}` on stdout, and the command then
  exits with status 1. Exit codes are only 0 and 1.
- Exceptions to the contract: `export` builds its own JSON and YAML with no envelope and, without
  `-o`, prints through the stderr console; `purge` has no structured output; `dc tail` and
  `dc sync-all` have no `--json`/`--yaml` flags.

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
