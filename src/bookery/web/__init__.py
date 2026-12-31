# ABOUTME: Flask app factory for the Bookery web UI.
# ABOUTME: Creates the Flask application with catalog dependency injection.

import os
from collections.abc import Mapping
from pathlib import Path

from flask import Flask, g
from werkzeug.local import LocalProxy

from bookery.db.catalog import LibraryCatalog
from bookery.db.connection import open_library
from bookery.db.status import status_name
from bookery.metadata.provider import MetadataProvider
from bookery.util.text import description_paragraphs
from bookery.web.routes import bp


def _request_catalog(app: Flask, path: Path) -> LocalProxy[LibraryCatalog]:
    """Keep one SQLite connection per request, shared by routes and templates."""
    # Finish any pending migrations before worker threads start accepting requests.
    open_library(path).close()

    def get_catalog() -> LibraryCatalog:
        if "bookery_db" not in g:
            g.bookery_db = open_library(path)
            g.catalog = LibraryCatalog(g.bookery_db)
        return g.catalog

    @app.teardown_appcontext
    def close_library(_error: BaseException | None) -> None:
        conn = g.pop("bookery_db", None)
        if conn is not None:
            conn.close()

    return LocalProxy(get_catalog)


def create_app(
    catalog: LibraryCatalog | Path,
    providers: Mapping[str, MetadataProvider] | None = None,
) -> Flask:
    """Create and configure the Flask application.

    Args:
        catalog: Database path for request-local connections, or a caller-owned
            LibraryCatalog for dependency injection.
        providers: Mapping of provider key → MetadataProvider used for the
            enrich search fan-out. Order is preserved when iterating. Defaults
            to an empty mapping, which renders enrich search with no provider
            groups (route still functions for tests that don't need providers).
    """
    app = Flask(__name__)
    # SECRET_KEY is required for Flask sessions (and therefore flashed
    # messages). We ship a dev default so the local CLI/test workflows
    # work out of the box, but operators should override via the
    # BOOKERY_SECRET_KEY environment variable in any shared deployment.
    app.config["SECRET_KEY"] = os.environ.get("BOOKERY_SECRET_KEY", "bookery-dev-secret")
    app.config["CATALOG"] = (
        _request_catalog(app, catalog) if isinstance(catalog, Path) else catalog
    )
    app.config["PROVIDERS"] = dict(providers) if providers else {}
    # Render plain-text description fields as escaped <p> blocks. Storage is
    # already plain text (HTML is stripped on write), so this filter never
    # needs to sanitize — it just wraps blank-line paragraphs.
    app.jinja_env.filters["description_paragraphs"] = description_paragraphs
    # Expose status_name so the detail Reading partial can render the
    # human-readable label for a `book_status.status` integer without the
    # template having to know the mapping.
    app.jinja_env.globals["status_name"] = status_name
    app.register_blueprint(bp)
    return app
