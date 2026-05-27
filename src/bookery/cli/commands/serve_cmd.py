# ABOUTME: The `bookery serve` command for launching the web UI.
# ABOUTME: Opens the library database and starts a Flask development server.

from pathlib import Path

import click

from bookery.cli._match_helpers import build_active_providers
from bookery.cli.options import db_option, resolve_db_path
from bookery.db.catalog import LibraryCatalog
from bookery.db.connection import open_library
from bookery.web import create_app


@click.command("serve")
@db_option
@click.option(
    "--host",
    default="127.0.0.1",
    help="Host to bind to (default: 127.0.0.1).",
)
@click.option(
    "--port",
    default=5000,
    type=int,
    help="Port to listen on (default: 5000).",
)
@click.option(
    "--reload/--no-reload",
    default=False,
    help="Enable debug mode with auto-reload on code changes.",
)
def serve(db_path: Path | None, host: str, port: int, reload: bool) -> None:
    """Launch the web UI for browsing the library."""
    resolved = resolve_db_path(db_path)

    if not resolved.exists():
        click.echo(f"No library found at {resolved}. Run 'bookery import' first.")
        raise SystemExit(1)

    conn = open_library(resolved, check_same_thread=False)
    catalog = LibraryCatalog(conn)
    providers = build_active_providers()

    app = create_app(catalog, providers=providers)  # type: ignore[arg-type]
    try:
        app.run(host=host, port=port, debug=reload, use_reloader=reload)
    finally:
        conn.close()
