# Contributing to Bookery

Thanks for your interest in contributing! Bookery is built with the help of AI coding assistants (specifically [Claude Code](https://docs.anthropic.com/en/docs/claude-code)), and we welcome contributions from both humans and AI-assisted workflows.

## Getting Started

```bash
git clone https://github.com/JoeCotellese/bookery.git
cd bookery
uv sync
git config core.hooksPath hooks   # enable pre-commit checks
uv run pytest                     # should be green before you start
```

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

## Before You Code

1. **Check the [roadmap](docs/roadmap.md)** to see what's planned
2. **Open an issue** to discuss your idea before starting work
3. **Create a feature branch** — never commit directly to main

Branch naming: `feature/<desc>`, `fix/<desc>`, or `hotfix/<desc>`.

## Dependency License Policy

Bookery is MIT-licensed. Runtime dependencies must be under a
permissive license compatible with MIT redistribution:

- ✅ **MIT**, **BSD** (2 / 3-clause), **Apache 2.0**, **ISC**
- ❌ **GPL**, **AGPL**, **LGPL** (without a permissive dual-license),
  **SSPL**, or any copyleft license that would force our downstream
  users to publish source.

Dev-only dependencies (linters, type checkers, test fixtures) may
use a wider license set as long as they don't end up in the runtime
distribution.

When adding a runtime dep, check its license on PyPI and record the
choice in the PR description. For example, the PDF pipeline
intentionally uses `pdfplumber` (MIT) and `pypdf` (BSD-3) instead of
`pymupdf` (AGPL-3.0).

## Code Standards

### Style

- **Ruff** is the linter and formatter. Run `uv run ruff check src/ tests/` and `uv run ruff format src/ tests/` before committing.
- **Pyright** is the type checker. Run `uv run pyright src/` to check types.
- Both run automatically on staged files via the pre-commit hook (see Getting Started).
- Python 3.12+ features are encouraged (type unions with `|`, etc.).
- Line length limit is 99 characters.
- Match the style of surrounding code. Consistency within a file matters more than strict rules.

### File Headers

Every code file starts with two comment lines describing its purpose:

```python
# ABOUTME: Open Library metadata provider implementation.
# ABOUTME: Searches openlibrary.org by ISBN or title/author and returns scored candidates.
```

This makes it easy to `grep -r "ABOUTME"` to understand the codebase at a glance.

### Comments

- Write comments that explain *why*, not *what*.
- Don't refer to temporal context ("recently refactored", "new approach"). Comments should be evergreen.
- Don't remove existing comments unless they are provably false.

### Naming

- Don't name things "new", "improved", "enhanced", etc. Names should be evergreen.
- Be specific: `_ENRICH_DESCRIPTION_LIMIT` over `_LIMIT`.

### Keep It Simple

- Prefer simple, readable code over clever or compact code.
- Don't add abstractions for one-time operations.
- Don't add error handling for scenarios that can't happen.
- Don't add features beyond what was asked for.

## Testing

### Policy

Every change must have tests. No exceptions. We require:

- **Unit tests** — isolated, fast, in `tests/unit/`
- **Integration tests** — component interactions, in `tests/integration/`
- **End-to-end tests** — CLI-level, in `tests/e2e/`

### Practice

We follow TDD:

1. Write a failing test
2. Write the minimum code to make it pass
3. Refactor
4. Repeat

### Running Tests

```bash
uv run pytest                              # full suite
uv run pytest tests/unit/                  # unit only
uv run pytest tests/unit/test_scoring.py -v  # single file, verbose
```

Test output must be clean — no warnings, no captured errors unless explicitly tested.

### Test Isolation

A session-scoped guardrail in `tests/conftest.py` wraps `sqlite3.connect` and
raises `RuntimeError` if any test tries to open the real user catalog at
`~/.bookery/library.db` or anywhere under `~/.bookery/library/`. Combined with
the autouse `_isolate_library_root` fixture (which sets `BOOKERY_DB` and
`BOOKERY_LIBRARY_ROOT` to per-test tmp paths), this prevents the regression in
issue #77 where test runs polluted the user's real catalog with rows pointing
at `/private/var/folders/.../pytest-of-...` paths that no longer exist.

The guardrail is best-effort against subprocesses (a subprocess that re-imports
`bookery.db` will not inherit the in-process monkeypatch) — but the env-var
isolation already covers child processes, and the test suite does not currently
shell out to the bookery CLI.

### Recovering from test pollution

If you have a pre-guardrail catalog that already contains rows pointing at
deleted `pytest` tmp directories, you'll see warnings like this from
`bookery sync kobo`:

```
- book.epub: source missing: /private/var/folders/.../pytest-of-joec/pytest-48/.../library/Unknown/book.epub
```

To prune them, run the following against your catalog (replace the path if
yours is non-default):

```bash
sqlite3 ~/.bookery/library.db <<'SQL'
DELETE FROM books
 WHERE source_path LIKE '/tmp/%'
    OR source_path LIKE '/private/var/folders/%';
SQL
```

Foreign-key cascades will clean up the associated `book_genres`, `book_tags`,
and `book_field_provenance` rows. The forthcoming `bookery prune` command
(#101) will do this in a guided, dry-run-by-default form.

## Architecture

### Core Abstraction: BookMetadata

`BookMetadata` is the interchange format. It flows through the entire pipeline:

```
EPUB file → extract → BookMetadata → normalize → search → score → review → write copy
```

All components consume or produce `BookMetadata`. If you're adding a new feature, think about where it touches this pipeline.

### Non-Destructive Writes

Bookery never modifies original files. The write pipeline copies the file to an output directory, then writes metadata to the copy. This is a hard rule.

### Adding a Metadata Provider

1. Implement the `MetadataProvider` protocol from `metadata/provider.py`:

   - `name` (property)
   - `search_by_isbn(isbn) -> list[MetadataCandidate]`
   - `search_by_title_author(title, author) -> list[MetadataCandidate]`
   - `lookup_by_url(url) -> MetadataCandidate | None`

2. Register a factory in `PROVIDER_FACTORIES` in `metadata/registry.py`. The
   factory receives a `ProviderContext` whose `http_client_for(name)` returns
   an HTTP client with caching and rate limiting already wired — no dispatch
   code elsewhere needs to change.

3. Users activate it by naming it in `[matching].providers` in config.

See `metadata/openlibrary.py` for a complete example.

### Renaming a CLI Command or Flag

When renaming a Click command or option, keep the old name working for one
release as a deprecated alias. Use the shared helpers in
`bookery.cli.deprecation` rather than rolling your own warning callback:

```python
from bookery.cli.deprecation import deprecated_command_alias, deprecated_option

# Command rename: old `import` -> canonical `add`
deprecated_command_alias(cli, alias="import", canonical="add")

# Flag rename: old `--uuid stable|random` -> canonical `--random-ids`
@deprecated_option(
    ["--uuid"],
    canonical="--random-ids",
    type=click.Choice(["stable", "random"]),
    transform=lambda v: {"random_ids": v == "random"} if v is not None else {},
)
@click.option("--random-ids", is_flag=True, default=False)
def cmd(random_ids: bool) -> None: ...
```

Both helpers print a one-line warning to stderr (once per invocation) and
forward args/options to the canonical surface unchanged. See
`src/bookery/cli/deprecation.py` and `tests/unit/test_cli_deprecation.py`.

### Adding a Format

Format handlers live in `formats/`. Each format needs:

- A read function that returns `BookMetadata`
- A write function that accepts `BookMetadata`
- An error class for read/write failures

See `formats/epub.py` for the pattern.

## AI-Assisted Development

This project uses Claude Code for development. If you use Claude Code or another AI assistant:

- The `CLAUDE.md` file in the repo root provides project context that AI tools can read
- The coding standards in this file apply equally to AI-generated and human-written code
- AI-generated commits should include a `Co-Authored-By` trailer

## Submitting Changes

1. Ensure all tests pass: `uv run pytest`
2. Ensure linting passes: `uv run ruff check src/ tests/`
3. Ensure type checking passes: `uv run pyright src/`
4. Push your branch and open a PR against `main`
5. PRs should include a summary of changes and a test plan

CI (`.github/workflows/ci.yml`) runs the same three checks plus a dependency review on every PR, and the `ci-passed` check must be green before merging to `main`. If you are not a repo collaborator, a maintainer has to approve each CI run before it starts.

Maintainers: approving a run executes the PR's code, so read the diff first. Look closely at `pyproject.toml`, `uv.lock`, `conftest.py` and `.github/`. Run untrusted PRs in CI, not on your own machine.

## Dependencies

- `uv.lock` pins exact versions. Change dependencies only through a PR that updates it.
- Wait 7 days before taking a new release, because malicious releases are often caught within days. Security fixes skip the wait. Dependabot (`.github/dependabot.yml`) follows both rules.
- Use minimum versions (`>=`) in `pyproject.toml`, not exact pins. PyPI installs ignore `uv.lock`, so an exact pin would hold users on a vulnerable version.
- When a package that parses untrusted files gets a serious security fix, raise its minimum in `pyproject.toml` too.
- CI fails a PR that introduces a package version with a known high or critical vulnerability.

## Releasing

Bookery publishes to PyPI as `bookery-cli`. Bump `version` in `pyproject.toml`, run `uv lock` so CI's lockfile check passes, merge, then push a CalVer tag (e.g. `git tag 2026.9.1 && git push origin 2026.9.1`). `.github/workflows/publish.yml` builds, smoke-tests the wheel, and uploads it.

Publishing uses PyPI Trusted Publishing, so no API token is stored. The one-time setup is a PyPI publisher for `bookery-cli` with owner `JoeCotellese`, repo `bookery`, workflow `publish.yml`, and a GitHub environment named `pypi`.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
