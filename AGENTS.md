# Repository Guidelines

## Project structure

The `discord` command starts in `src/discord_cli/cli/main.py`. In that directory, put Discord API commands in `discord_cmds.py`, local queries in `query.py`, and export or purge commands in `data.py`. Keep HTTP calls in `src/discord_cli/client.py` and SQLite queries in `src/discord_cli/db.py`. Tests live in `tests/`, with shared fixtures in `conftest.py`.

## Development commands

Run these commands from the repository root with Python 3.10 or newer.

| Command | Purpose |
| --- | --- |
| `uv sync --extra dev` | Install the package and development dependencies. |
| `uv run discord --help` | Inspect the local CLI and its commands. |
| `uv run ruff check .` | Run the same lint checks as CI. |
| `uv run python -m pytest -q` | Run the full test suite. |
| `uv build` | Build the wheel and source distribution in `dist/`. |
| `uv run twine check dist/*` | Validate the built distributions. |

## Coding style and CLI output

Use four-space indentation, `snake_case` for functions and variables, and `PascalCase` for classes such as `MessageDB`. Ruff targets Python 3.10 with a configured line length of 100. Use the helpers in `cli/_output.py` for JSON and YAML responses. Preserve the success and error fields in `SCHEMA.md` and the default YAML output when stdout is piped.

## Testing guidelines

Name pytest modules `test_*.py` and test functions after the behavior they verify. For local queries, use the `seeded_db` fixture to exercise a temporary SQLite database. For Discord commands, use Click’s `CliRunner` and stub HTTP calls with `monkeypatch`. Check exit codes and parse structured output to verify its fields. Run a focused suite with `uv run python -m pytest tests/test_query_cli.py`. CI runs tests on Python 3.10, 3.12, and 3.14 without a numeric coverage threshold.

## Commits and pull requests

Follow the short, imperative subjects common in Git history, such as `fix: handle ambiguous channel names` or `docs: clarify export options`. In a pull request, describe the user-visible change, link any related issue, and list the checks you ran. For CLI output changes, include a short invocation and its expected output using sample data.
