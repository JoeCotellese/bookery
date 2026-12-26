# ABOUTME: Tests for the apply-candidate enrichment flow — diff helper, GET, POST.
# ABOUTME: Covers metadata_diff unit tests, candidate re-fetch, apply write + catalog updates.

import html
import re
from unittest.mock import patch

import pytest

from bookery.core.pipeline import WriteResult
from bookery.metadata.candidate import MetadataCandidate
from bookery.metadata.types import BookMetadata
from bookery.web.candidate_payload import deserialize_candidate, serialize_candidate
from bookery.web.diff import FieldDiff, metadata_diff
from tests.web.conftest import FakeProvider, make_book, make_candidate


def _extract_payload(html_text: str) -> str | None:
    """Pull the hidden candidate_payload value out of rendered Apply-form HTML."""
    match = re.search(r'name="candidate_payload"\s+value="([^"]*)"', html_text)
    return html.unescape(match.group(1)) if match else None


@pytest.fixture
def open_library():
    return FakeProvider(name="Open Library")


@pytest.fixture
def google_books():
    return FakeProvider(name="Google Books")


@pytest.fixture
def providers(open_library, google_books):
    return {"openlibrary": open_library, "googlebooks": google_books}


@pytest.fixture(autouse=True)
def _secret_key(app):
    """Provide a SECRET_KEY so ``flash()`` can sign the session cookie.

    Sibling PR #113 wires this into ``create_app``; this fixture keeps the
    apply-flow tests independent of that landing first.
    """
    app.config["SECRET_KEY"] = "test-secret"
    return app


# --- metadata_diff unit tests -------------------------------------------------


class TestMetadataDiff:
    def test_unchanged_fields_marked_unchanged(self):
        current = BookMetadata(title="Dune", authors=["Frank Herbert"], isbn="9780441172719")
        proposed = BookMetadata(title="Dune", authors=["Frank Herbert"], isbn="9780441172719")

        diffs = metadata_diff(current, proposed)
        title_diff = next(d for d in diffs if d.field == "title")
        assert title_diff.changed is False
        author_diff = next(d for d in diffs if d.field == "authors")
        assert author_diff.changed is False

    def test_changed_title_marked_changed(self):
        current = BookMetadata(title="Dune")
        proposed = BookMetadata(title="Dune: First Edition")

        diffs = metadata_diff(current, proposed)
        title_diff = next(d for d in diffs if d.field == "title")
        assert title_diff.changed is True
        assert title_diff.current == "Dune"
        assert title_diff.proposed == "Dune: First Edition"

    def test_none_and_empty_string_equivalent(self):
        current = BookMetadata(title="Dune", publisher=None)
        proposed = BookMetadata(title="Dune", publisher="")

        diffs = metadata_diff(current, proposed)
        publisher_diff = next(d for d in diffs if d.field == "publisher")
        assert publisher_diff.changed is False

    def test_authors_compared_as_ordered_list(self):
        current = BookMetadata(title="X", authors=["A", "B"])
        proposed = BookMetadata(title="X", authors=["B", "A"])

        diffs = metadata_diff(current, proposed)
        author_diff = next(d for d in diffs if d.field == "authors")
        assert author_diff.changed is True

    def test_authors_same_order_marked_unchanged(self):
        current = BookMetadata(title="X", authors=["A", "B"])
        proposed = BookMetadata(title="X", authors=["A", "B"])

        diffs = metadata_diff(current, proposed)
        author_diff = next(d for d in diffs if d.field == "authors")
        assert author_diff.changed is False

    def test_all_required_fields_present(self):
        current = BookMetadata(title="X")
        proposed = BookMetadata(title="X")

        diffs = metadata_diff(current, proposed)
        fields = {d.field for d in diffs}
        assert fields == {
            "title",
            "authors",
            "isbn",
            "language",
            "publisher",
            "series",
            "series_index",
            "description",
            "subjects",
        }

    def test_subjects_compared_as_ordered_list(self):
        current = BookMetadata(title="X", subjects=["Fiction", "Fantasy"])
        proposed = BookMetadata(title="X", subjects=["Fantasy", "Fiction"])

        diffs = metadata_diff(current, proposed)
        subj_diff = next(d for d in diffs if d.field == "subjects")
        assert subj_diff.changed is True

    def test_subjects_same_order_marked_unchanged(self):
        current = BookMetadata(title="X", subjects=["Fiction", "Fantasy"])
        proposed = BookMetadata(title="X", subjects=["Fiction", "Fantasy"])

        diffs = metadata_diff(current, proposed)
        subj_diff = next(d for d in diffs if d.field == "subjects")
        assert subj_diff.changed is False

    def test_subjects_changed_shows_joined_values(self):
        current = BookMetadata(title="X", subjects=[])
        proposed = BookMetadata(title="X", subjects=["Fiction", "Fantasy"])

        diffs = metadata_diff(current, proposed)
        subj_diff = next(d for d in diffs if d.field == "subjects")
        assert subj_diff.changed is True
        assert subj_diff.proposed == "Fiction; Fantasy"

    def test_subjects_empty_proposed_flags_skip_clear(self):
        current = BookMetadata(title="X", subjects=["Fiction"])
        proposed = BookMetadata(title="X", subjects=[])

        diffs = metadata_diff(current, proposed)
        subj_diff = next(d for d in diffs if d.field == "subjects")
        assert subj_diff.changed is True
        assert subj_diff.skip_clear is True

    def test_series_index_changed(self):
        current = BookMetadata(title="X", series_index=1.0)
        proposed = BookMetadata(title="X", series_index=2.0)

        diffs = metadata_diff(current, proposed)
        si_diff = next(d for d in diffs if d.field == "series_index")
        assert si_diff.changed is True

    def test_returns_field_diff_dataclass(self):
        current = BookMetadata(title="X")
        proposed = BookMetadata(title="Y")
        diffs = metadata_diff(current, proposed)
        assert all(isinstance(d, FieldDiff) for d in diffs)


# --- GET /books/<id>/enrich/candidate ---------------------------------------


class TestEnrichCandidateGet:
    def test_isbn_path_renders_diff(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(
            1, title="Dune Old", authors=["Frank Herbert"], isbn="9780441172719"
        )
        candidate = make_candidate(
            title="Dune",
            authors=["Frank Herbert"],
            isbn="9780441172719",
            confidence=0.92,
            source="Open Library",
            source_id="OL:M/123",
        )
        open_library.by_isbn = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:M/123",
            },
        )

        assert response.status_code == 200
        html = response.data.decode()
        # Diff header includes provider + confidence
        assert "Open Library" in html
        assert "0.92" in html
        # Field rows present
        assert "Dune Old" in html
        assert "Dune" in html

    def test_subjects_row_renders_with_apply_checkbox(self, mock_catalog, client, open_library):
        """The diff panel surfaces a Subjects row with its own apply checkbox
        when the candidate's subjects differ (#290)."""
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune", subjects=[])
        candidate = make_candidate(
            title="Dune",
            source="Open Library",
            source_id="OL:1",
            subjects=["Science Fiction", "Fantasy"],
        )
        open_library.by_isbn = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        assert "Subjects" in html
        assert 'name="apply_fields" value="subjects"' in html
        assert "Science Fiction; Fantasy" in html

    def test_changed_field_has_changed_class(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1, title="Old Title")
        candidate = make_candidate(
            title="New Title",
            authors=["Unknown"],
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_title_author = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "title": "Old Title",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # Changed cell visually distinct via the .changed class.
        assert "changed" in html

    def test_unchanged_field_labeled_same(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune", isbn="9780441172719")
        candidate = make_candidate(
            title="New Title",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # ISBN matches → "same" label rendered.
        assert "same" in html

    def test_diff_embeds_carried_candidate_payload(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune Old")
        candidate = make_candidate(
            title="Dune",
            authors=["Frank Herbert"],
            isbn="9780441172719",
            confidence=0.92,
            source="Open Library",
            source_id="OL:M/123",
            cover_url="https://example.test/cover.jpg",
        )
        open_library.by_isbn = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:M/123",
            },
        )

        html_text = response.data.decode()
        payload = _extract_payload(html_text)
        assert payload is not None, "Apply form must embed the candidate payload"
        restored = deserialize_candidate(payload)
        assert restored is not None
        assert restored.metadata.title == "Dune"
        assert restored.source_id == "OL:M/123"
        assert restored.metadata.cover_url == "https://example.test/cover.jpg"

    def test_missing_book_returns_404(self, mock_catalog, client):
        mock_catalog.get_by_id.return_value = None
        response = client.get(
            "/books/999/enrich/candidate",
            query_string={"provider": "Open Library", "title": "x", "candidate_id": "x"},
        )
        assert response.status_code == 404

    def test_unknown_provider_renders_recovery(self, mock_catalog, client):
        # An unknown/drifted provider must not 404 the selection — show a
        # recoverable inline message instead (issue #234).
        mock_catalog.get_by_id.return_value = make_book(1)
        response = client.get(
            "/books/1/enrich/candidate",
            query_string={"provider": "Unknown", "title": "x", "candidate_id": "x"},
        )
        assert response.status_code == 200
        html_text = response.data.decode()
        assert "Couldn't load this candidate" in html_text
        assert "Back to results" in html_text

    def test_candidate_id_not_found_renders_recovery(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1)
        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:does-not-exist",
            },
        )
        assert response.status_code == 200
        html_text = response.data.decode()
        assert "Couldn't load this candidate" in html_text
        assert "Back to results" in html_text

    def test_apply_button_carries_through_params(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1)
        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # Apply form carries dispatch slots so POST can re-fetch the same
        # candidate (issue #209 — was a single "query" string before).
        assert 'name="provider"' in html
        assert 'name="isbn"' in html
        assert 'name="url"' in html
        assert 'name="title"' in html
        assert 'name="author"' in html
        assert 'name="candidate_id"' in html

    def test_back_to_results_link_present(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1)
        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # Back-to-results re-runs the search panel.
        assert "Back to results" in html

    def test_candidate_with_cover_url_shows_proposed_cover(
        self, mock_catalog, client, open_library
    ):
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune")
        cover = "https://covers.example.com/dune-large.jpg"
        open_library.by_isbn = [
            make_candidate(
                title="Dune",
                source="Open Library",
                source_id="OL:1",
                cover_url=cover,
            ),
        ]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # Cover row exists and previews the candidate's proposed cover, alongside
        # the current cover served by the existing /cover route.
        assert "Cover" in html
        assert cover in html
        assert "/books/1/cover" in html
        assert "Proposed cover" in html

    def test_candidate_without_cover_shows_no_proposed_image(
        self, mock_catalog, client, open_library
    ):
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune")
        open_library.by_isbn = [
            make_candidate(
                title="Dune",
                source="Open Library",
                source_id="OL:1",
                cover_url=None,
            ),
        ]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        # The Cover row still shows the current cover, but there is no proposed
        # cover image when the candidate carries no cover_url.
        assert "Cover" in html
        assert "/books/1/cover" in html
        assert "Proposed cover" not in html


# --- POST /books/<id>/enrich/apply ------------------------------------------


class TestEnrichApplyPost:
    def test_calls_write_helper_with_source_and_metadata(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        proposed = BookMetadata(title="Proposed Title", authors=["Author"], isbn="9780441172719")
        candidate = make_candidate(
            title="Proposed Title",
            authors=["Author"],
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        # Replace metadata so write helper sees the full BookMetadata we built.
        candidate.metadata = proposed
        open_library.by_isbn = [candidate]

        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        mock_apply.assert_called_once()
        args, _ = mock_apply.call_args
        assert args[0] == source
        # Metadata argument carries proposed values.
        assert args[1].title == "Proposed Title"
        assert response.status_code == 200

    def test_updates_catalog_with_proposed_fields(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        candidate = make_candidate(
            title="New Title",
            authors=["New Author"],
            isbn="9780441172719",
            publisher="Acme",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        mock_catalog.update_book.assert_called()
        _, kwargs = mock_catalog.update_book.call_args
        # Updated fields include title and authors from the candidate.
        assert kwargs["title"] == "New Title"
        assert kwargs["authors"] == ["New Author"]
        assert kwargs["publisher"] == "Acme"
        # Source attribution credited to the provider name.
        assert kwargs.get("source") == "Open Library"

    def test_updates_catalog_with_subjects(self, mock_catalog, client, open_library, tmp_path):
        """Applying a candidate mirrors its subjects into the catalog so the
        auto-genre hook (catalog.update_book) fires (#290)."""
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        candidate = make_candidate(
            title="New Title",
            source="Open Library",
            source_id="OL:1",
            subjects=["Fiction", "Fantasy"],
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        assert kwargs["subjects"] == ["Fiction", "Fantasy"]
        assert kwargs.get("source") == "Open Library"

    def test_unchecked_subjects_not_written(self, mock_catalog, client, open_library, tmp_path):
        """With a per-field selection that omits subjects, the candidate's
        subjects are not written — unchecked means keep current (#284/#290)."""
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        candidate = make_candidate(
            title="New Title",
            source="Open Library",
            source_id="OL:1",
            subjects=["Fiction", "Fantasy"],
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                    "apply_fields_present": "1",
                    "apply_fields": ["title"],
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        assert "subjects" not in kwargs

    def test_empty_proposed_subjects_does_not_clear(
        self, mock_catalog, client, open_library, tmp_path
    ):
        """A candidate with no subjects never clears the book's curated
        subjects, even when the subjects field is selected (#125 guard)."""
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, source_path=source, subjects=["Existing"]
        )

        candidate = make_candidate(
            title="New Title",
            source="Open Library",
            source_id="OL:1",
            subjects=[],
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                    "apply_fields_present": "1",
                    "apply_fields": ["title", "subjects"],
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        assert "subjects" not in kwargs

    def test_records_output_path(self, mock_catalog, client, open_library, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        mock_catalog.set_output_path.assert_called_once_with(1, dest)

    def test_sets_hx_redirect_to_detail(self, mock_catalog, client, open_library, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        assert response.headers.get("HX-Redirect") == "/books/1"

    def test_success_flash_on_apply(self, mock_catalog, client, app, open_library, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune", source_path=source)

        open_library.by_isbn = [
            make_candidate(title="Dune", source="Open Library", source_id="OL:1"),
        ]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # Flash queued under the success category, surfaced by the test
        # client's session cookie.
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        categories = [c for c, _ in flashes]
        messages = [m for _, m in flashes]
        assert "success" in categories
        assert any('Applied "Dune"' in m and "Open Library" in m for m in messages)

    def test_missing_source_flashes_error_no_db_write(
        self, mock_catalog, client, open_library, tmp_path
    ):
        missing = tmp_path / "does-not-exist.epub"
        mock_catalog.get_by_id.return_value = make_book(1, source_path=missing)

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # Write helper never invoked, catalog never written.
        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()
        mock_catalog.set_output_path.assert_not_called()
        # Response still 200 for htmx but with HX-Redirect to detail.
        assert response.headers.get("HX-Redirect") == "/books/1"

        # Error flash queued under the error category.
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        assert any(category == "error" for category, _ in flashes)
        assert any("source" in msg.lower() for _, msg in flashes)

    def test_uses_library_copy_when_source_path_missing(
        self, mock_catalog, client, open_library, tmp_path
    ):
        """Imported books keep their original source_path even when the user
        deletes the original file (e.g. empties Calibre's trash). The library
        copy at output_path is the canonical file and must be used as the
        read source for enrichment in that case.
        """
        missing_source = tmp_path / "gone-from-calibre-trash.epub"  # never created
        library_copy = tmp_path / "library" / "Author - Title.epub"
        library_copy.parent.mkdir()
        library_copy.write_bytes(b"epub")

        mock_catalog.get_by_id.return_value = make_book(
            1, source_path=missing_source, output_path=library_copy
        )

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]
        dest = tmp_path / "library" / "Author - Title (enriched).epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # apply_metadata_safely must be called with the library copy as source,
        # writing into the library directory.
        mock_apply.assert_called_once()
        called_source, _called_metadata, called_output_dir = mock_apply.call_args.args
        assert called_source == library_copy
        assert called_output_dir == library_copy.parent

        # Catalog write proceeds normally.
        mock_catalog.update_book.assert_called_once()
        mock_catalog.set_output_path.assert_called_once_with(1, dest)
        assert response.headers.get("HX-Redirect") == "/books/1"

    def test_no_readable_file_flashes_error(self, mock_catalog, client, open_library, tmp_path):
        """Both source_path and output_path missing → flash error, no writes."""
        missing_source = tmp_path / "missing-source.epub"
        missing_output = tmp_path / "missing-library.epub"
        mock_catalog.get_by_id.return_value = make_book(
            1, source_path=missing_source, output_path=missing_output
        )

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()
        mock_catalog.set_output_path.assert_not_called()
        assert response.headers.get("HX-Redirect") == "/books/1"

        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        assert any(category == "error" for category, _ in flashes)

    def test_write_failure_flashes_error(self, mock_catalog, client, open_library, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)

        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(
                path=None, success=False, error="verification failed"
            )
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # Write failed → catalog untouched.
        mock_catalog.update_book.assert_not_called()
        mock_catalog.set_output_path.assert_not_called()

    def test_missing_book_returns_404(self, mock_catalog, client):
        mock_catalog.get_by_id.return_value = None
        response = client.post(
            "/books/999/enrich/apply",
            data={"provider": "Open Library", "title": "x", "candidate_id": "x"},
        )
        assert response.status_code == 404

    def test_unknown_provider_recovers(self, mock_catalog, client, tmp_path):
        # No carried payload + unknown provider → can't reconstruct the
        # candidate. Recover gracefully (flash + redirect) instead of 404 (#234).
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = client.post(
                "/books/1/enrich/apply",
                data={"provider": "Unknown", "title": "x", "candidate_id": "x"},
            )
        assert response.status_code == 200
        assert response.headers.get("HX-Redirect") == "/books/1"
        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()

    def test_candidate_not_found_recovers(self, mock_catalog, client, open_library, tmp_path):
        # No carried payload + provider result drifted → fallback finds nothing.
        # Recover gracefully instead of 404 (#234).
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        open_library.by_isbn = [
            make_candidate(source="Open Library", source_id="OL:1"),
        ]
        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:missing",
                },
            )
        assert response.status_code == 200
        assert response.headers.get("HX-Redirect") == "/books/1"
        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()


class TestEnrichApplyCarriedPayload:
    """Apply writes the carried candidate without re-querying the provider (#234)."""

    def test_carried_payload_skips_apply_time_provider_call(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        candidate = make_candidate(
            title="Previewed Title",
            authors=["Author"],
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        # Provider returns nothing at apply time — the carried payload must not
        # depend on it (this is the issue's observable success criterion).
        open_library.by_isbn = []
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                    "candidate_payload": serialize_candidate(candidate),
                },
            )

        assert response.status_code == 200
        mock_apply.assert_called_once()
        args, _ = mock_apply.call_args
        assert args[1].title == "Previewed Title"
        # No provider round-trip of any kind happened.
        assert open_library.isbn_calls == []
        assert open_library.title_author_calls == []
        assert open_library.url_calls == []

    def test_carried_payload_credits_source_provenance(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        candidate = make_candidate(
            title="New Title",
            authors=["New Author"],
            publisher="Acme",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = []
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "candidate_payload": serialize_candidate(candidate),
                },
            )

        mock_catalog.update_book.assert_called()
        _, kwargs = mock_catalog.update_book.call_args
        assert kwargs["title"] == "New Title"
        assert kwargs["authors"] == ["New Author"]
        assert kwargs["publisher"] == "Acme"
        assert kwargs.get("source") == "Open Library"

    def test_carried_payload_cover_fetched_without_provider(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        candidate = make_candidate(
            title="Dune",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
            cover_url="https://example.test/cover.jpg",
        )
        open_library.by_isbn = []  # provider fully unreachable at apply
        dest = tmp_path / "out.epub"

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image", return_value=_COVER_JPEG) as mock_fetch,
            patch("bookery.web.routes.invalidate_cover"),
        ):
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "candidate_payload": serialize_candidate(candidate),
                },
            )

        assert response.status_code == 200
        mock_fetch.assert_called_once_with("https://example.test/cover.jpg")
        _, kwargs = mock_apply.call_args
        assert kwargs.get("cover_image") == _COVER_JPEG
        assert open_library.isbn_calls == []

    def test_malformed_payload_with_empty_provider_recovers(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        open_library.by_isbn = []  # fallback re-fetch yields nothing too

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                    "candidate_payload": "not-valid-json{",
                },
            )

        # Malformed payload must not 500; it falls back, finds nothing, recovers.
        assert response.status_code == 200
        assert response.headers.get("HX-Redirect") == "/books/1"
        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()

    def test_malformed_payload_falls_back_to_provider(
        self, mock_catalog, client, open_library, tmp_path
    ):
        # A malformed payload with a still-reachable provider must recover the
        # candidate via the fallback re-fetch path rather than failing.
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        open_library.by_isbn = [
            make_candidate(title="Recovered", source="Open Library", source_id="OL:1"),
        ]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                    "candidate_payload": "garbage",
                },
            )

        assert response.status_code == 200
        mock_apply.assert_called_once()
        args, _ = mock_apply.call_args
        assert args[1].title == "Recovered"
        # Fallback path did query the provider.
        assert open_library.isbn_calls == ["9780441172719"]


# --- description HTML stripping on apply (issue #123) -----------------------


class TestEnrichApplyStripsDescriptionHtml:
    """Apply-candidate path must strip HTML from provider descriptions."""

    def _apply_with_description(
        self,
        mock_catalog,
        client,
        open_library,
        tmp_path,
        proposed_description: str | None,
        *,
        current_description: str | None = None,
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, source_path=source, description=current_description
        )
        candidate = MetadataCandidate(
            metadata=BookMetadata(
                title="T",
                authors=["A"],
                description=proposed_description,
            ),
            confidence=0.9,
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"
        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )
        return mock_catalog.update_book.call_args

    def test_html_in_proposed_description_is_stripped(
        self, mock_catalog, client, open_library, tmp_path
    ):
        call = self._apply_with_description(
            mock_catalog,
            client,
            open_library,
            tmp_path,
            '<p class="description">A story.</p>',
        )
        assert call.kwargs["description"] == "A story."

    def test_entities_in_proposed_description_are_decoded(
        self, mock_catalog, client, open_library, tmp_path
    ):
        call = self._apply_with_description(
            mock_catalog, client, open_library, tmp_path, "foo &amp; bar"
        )
        assert call.kwargs["description"] == "foo & bar"

    def test_html_that_strips_to_same_as_current_does_not_write(
        self, mock_catalog, client, open_library, tmp_path
    ):
        # Current plain text matches what the HTML proposed value strips to.
        # The skip-clear / no-clobber guard from #125 also covers "no real
        # change" — make sure description isn't gratuitously re-written.
        call = self._apply_with_description(
            mock_catalog,
            client,
            open_library,
            tmp_path,
            "<p>Existing prose.</p>",
            current_description="Existing prose.",
        )
        assert "description" not in call.kwargs


# --- _enrich_candidate_row View button wiring -------------------------------


class TestCandidateRowViewWiring:
    def test_view_button_wires_diff_endpoint(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1)
        open_library.by_isbn = [
            make_candidate(title="X", source="Open Library", source_id="OL:42"),
        ]

        response = client.post(
            "/books/1/enrich/search",
            data={"isbn": "9780441172719", "title": ""},
        )

        html = response.data.decode()
        # View button now active — fires hx-get to candidate diff route.
        assert "/books/1/enrich/candidate" in html
        assert "provider=Open+Library" in html or "provider=Open%20Library" in html
        assert "candidate_id=OL" in html
        assert "disabled" not in html.lower() or "View" in html


# --- Skip-clear guard (issue #125) ------------------------------------------


class TestMetadataDiffSkipClear:
    """Diff helper flags rows where proposed is empty but current is set.

    These rows must surface as ``skip_clear`` so the apply handler can drop
    them and the diff UI can render the muted "current kept" treatment.
    """

    def test_empty_proposed_with_current_marked_skip_clear(self):
        current = BookMetadata(title="Dune", authors=["Stephen King"])
        proposed = BookMetadata(title="Dune", authors=[])

        diffs = metadata_diff(current, proposed)
        authors_diff = next(d for d in diffs if d.field == "authors")
        assert authors_diff.skip_clear is True
        assert authors_diff.changed is True

    def test_empty_scalar_proposed_with_current_marked_skip_clear(self):
        current = BookMetadata(title="Dune", publisher="Ace Books")
        proposed = BookMetadata(title="Dune", publisher="")

        diffs = metadata_diff(current, proposed)
        publisher_diff = next(d for d in diffs if d.field == "publisher")
        assert publisher_diff.skip_clear is True

    def test_none_scalar_proposed_with_current_marked_skip_clear(self):
        current = BookMetadata(title="Dune", isbn="9780441172719")
        proposed = BookMetadata(title="Dune", isbn=None)

        diffs = metadata_diff(current, proposed)
        isbn_diff = next(d for d in diffs if d.field == "isbn")
        assert isbn_diff.skip_clear is True

    def test_both_empty_not_skip_clear(self):
        current = BookMetadata(title="Dune", publisher=None)
        proposed = BookMetadata(title="Dune", publisher="")

        diffs = metadata_diff(current, proposed)
        publisher_diff = next(d for d in diffs if d.field == "publisher")
        # Both effectively empty → no change, not a skipped clear either.
        assert publisher_diff.skip_clear is False
        assert publisher_diff.changed is False

    def test_non_empty_proposed_not_skip_clear(self):
        current = BookMetadata(title="Dune", publisher="Ace Books")
        proposed = BookMetadata(title="Dune", publisher="Penguin")

        diffs = metadata_diff(current, proposed)
        publisher_diff = next(d for d in diffs if d.field == "publisher")
        assert publisher_diff.skip_clear is False
        assert publisher_diff.changed is True


class TestEnrichApplySkipClear:
    """Server-side guard: never overwrite a non-empty field with an empty one."""

    def test_empty_authors_does_not_overwrite_existing_authors(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, title="It", authors=["Stephen King"], source_path=source
        )

        # Candidate has empty authors — must NOT clobber existing "Stephen King".
        # Build the candidate directly so we can pin authors to an empty list
        # (make_candidate substitutes a default when given a falsy authors list).
        candidate = MetadataCandidate(
            metadata=BookMetadata(title="It", authors=[]),
            confidence=0.5,
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        # authors should NOT be passed (or, if passed, must equal current).
        assert "authors" not in kwargs or kwargs["authors"] == ["Stephen King"]

    def test_empty_scalar_does_not_overwrite_existing_scalar(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, title="Dune", publisher="Ace Books", source_path=source
        )

        candidate = make_candidate(
            title="Dune",
            authors=["Frank Herbert"],
            publisher="",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        # publisher should not be sent through as an empty clearing value.
        assert "publisher" not in kwargs or kwargs["publisher"] == "Ace Books"

    def test_non_empty_proposed_still_overwrites(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, title="Old", authors=["Old Author"], source_path=source
        )

        candidate = make_candidate(
            title="New",
            authors=["New Author"],
            publisher="Acme",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        assert kwargs["title"] == "New"
        assert kwargs["authors"] == ["New Author"]
        assert kwargs["publisher"] == "Acme"

    def test_empty_proposed_when_current_also_empty_is_noop(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        # Current publisher is None; proposed publisher is "" — should be safe no-op.
        mock_catalog.get_by_id.return_value = make_book(
            1, title="Dune", publisher=None, source_path=source
        )

        candidate = make_candidate(
            title="Dune",
            authors=["Frank Herbert"],
            publisher="",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # Apply still succeeds; publisher simply not written.
        assert response.headers.get("HX-Redirect") == "/books/1"
        _, kwargs = mock_catalog.update_book.call_args
        assert "publisher" not in kwargs

    def test_empty_title_does_not_overwrite_existing_title(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(
            1, title="It", authors=["Stephen King"], source_path=source
        )

        # Even though title is "required" elsewhere, defend against a
        # candidate that somehow surfaces an empty title.
        candidate = make_candidate(
            title="",
            authors=["Stephen King"],
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]
        dest = tmp_path / "out.epub"

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        _, kwargs = mock_catalog.update_book.call_args
        assert "title" not in kwargs or kwargs["title"] == "It"


class TestEnrichDiffSkipClearRendering:
    """The diff panel surfaces skip-clear rows with a muted indicator."""

    def test_skip_clear_row_has_diff_clear_class(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1, title="It", authors=["Stephen King"])
        # Empty authors on the candidate → skip_clear row in the diff table.
        # Construct directly so the empty author list isn't replaced by a default.
        candidate = MetadataCandidate(
            metadata=BookMetadata(title="It", authors=[]),
            confidence=0.5,
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]

        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )

        html = response.data.decode()
        assert "diff-clear" in html
        # User-visible note explaining the skipped clear.
        assert "current kept" in html.lower()


# --- cover fetch + embed on apply (issue #200) ------------------------------


_COVER_JPEG = b"\xff\xd8\xff\xe0" + b"candidate-cover" * 8


class TestEnrichApplyCover:
    """Apply fetches the candidate cover and embeds it; failures are non-fatal."""

    def _candidate_with_cover(self, cover_url: str | None) -> MetadataCandidate:
        return MetadataCandidate(
            metadata=BookMetadata(
                title="Dune",
                authors=["Frank Herbert"],
                isbn="9780441172719",
                cover_url=cover_url,
            ),
            confidence=0.9,
            source="Open Library",
            source_id="OL:1",
        )

    def test_fetched_cover_passed_to_write_helper(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        open_library.by_isbn = [self._candidate_with_cover("https://example/cover.jpg")]
        dest = tmp_path / "out.epub"

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image", return_value=_COVER_JPEG) as mock_fetch,
            patch("bookery.web.routes.invalidate_cover") as mock_invalidate,
        ):
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        mock_fetch.assert_called_once_with("https://example/cover.jpg")
        # Cover bytes flow into apply_metadata_safely as the cover_image kwarg.
        _, kwargs = mock_apply.call_args
        assert kwargs.get("cover_image") == _COVER_JPEG
        # Cache invalidated so the next /cover request re-extracts the new file.
        mock_invalidate.assert_called_once()

    def test_no_cover_url_skips_fetch(self, mock_catalog, client, open_library, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, source_path=source)
        open_library.by_isbn = [self._candidate_with_cover(None)]
        dest = tmp_path / "out.epub"

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image") as mock_fetch,
            patch("bookery.web.routes.invalidate_cover"),
        ):
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # No cover_url → no network fetch, no cover_image passed through.
        mock_fetch.assert_not_called()
        _, kwargs = mock_apply.call_args
        assert kwargs.get("cover_image") is None

    def test_cover_fetch_failure_is_non_fatal_and_flashed(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune", source_path=source)
        open_library.by_isbn = [self._candidate_with_cover("https://example/cover.jpg")]
        dest = tmp_path / "out.epub"

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image", return_value=None),
            patch("bookery.web.routes.invalidate_cover"),
        ):
            mock_apply.return_value = WriteResult(path=dest, success=True)
            response = client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        # Text apply still proceeds: write called with no cover, catalog updated.
        mock_apply.assert_called_once()
        _, kwargs = mock_apply.call_args
        assert kwargs.get("cover_image") is None
        mock_catalog.update_book.assert_called_once()
        assert response.headers.get("HX-Redirect") == "/books/1"

        # A flash surfaces the skipped cover non-fatally (success category).
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        categories = [c for c, _ in flashes]
        messages = [m for _, m in flashes]
        assert "success" in categories
        assert any("cover" in m.lower() for m in messages)
        # The apply itself is not reported as a failure.
        assert "error" not in categories

    def test_successful_cover_flash_does_not_warn(
        self, mock_catalog, client, open_library, tmp_path
    ):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune", source_path=source)
        open_library.by_isbn = [self._candidate_with_cover("https://example/cover.jpg")]
        dest = tmp_path / "out.epub"

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image", return_value=_COVER_JPEG),
            patch("bookery.web.routes.invalidate_cover"),
        ):
            mock_apply.return_value = WriteResult(path=dest, success=True)
            client.post(
                "/books/1/enrich/apply",
                data={
                    "provider": "Open Library",
                    "isbn": "9780441172719",
                    "candidate_id": "OL:1",
                },
            )

        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        messages = [m for _, m in flashes]
        # Happy path flash should not mention a skipped cover.
        assert not any("skip" in m.lower() for m in messages)


class TestParseApplySelection:
    """Unit tests for the apply_fields selection parser (issue #284)."""

    def _parse(self, data: dict | list) -> list[str] | None:
        from werkzeug.datastructures import MultiDict

        from bookery.web.routes import _parse_apply_selection

        return _parse_apply_selection(MultiDict(data))

    def test_no_sentinel_returns_none_for_legacy_posts(self):
        assert self._parse({"title": "x"}) is None

    def test_sentinel_with_values_returns_filtered_list(self):
        data = [
            ("apply_fields_present", "1"),
            ("apply_fields", "title"),
            ("apply_fields", "description"),
        ]
        assert self._parse(data) == ["title", "description"]

    def test_unknown_names_dropped(self):
        data = [
            ("apply_fields_present", "1"),
            ("apply_fields", "title"),
            ("apply_fields", "evil_field"),
        ]
        assert self._parse(data) == ["title"]

    def test_cover_is_a_valid_selection(self):
        data = [("apply_fields_present", "1"), ("apply_fields", "cover")]
        assert self._parse(data) == ["cover"]

    def test_sentinel_with_nothing_selected_returns_empty(self):
        assert self._parse({"apply_fields_present": "1"}) == []


class TestFilterSkipClears:
    """Unit tests for the EPUB-side skip-clear filter (issue #284)."""

    def _filter(self, current: BookMetadata, proposed: BookMetadata, fields: list[str]):
        from bookery.web.routes import _filter_skip_clears

        return _filter_skip_clears(current, proposed, fields)

    def test_empty_proposed_over_curated_value_dropped(self):
        current = BookMetadata(title="Kept", publisher="Curated House")
        proposed = BookMetadata(title="New", publisher=None)
        assert self._filter(current, proposed, ["title", "publisher"]) == ["title"]

    def test_empty_authors_over_curated_authors_dropped(self):
        current = BookMetadata(title="T", authors=["Kept Author"])
        proposed = BookMetadata(title="T", authors=[])
        assert self._filter(current, proposed, ["authors"]) == []

    def test_real_change_kept(self):
        current = BookMetadata(title="Old")
        proposed = BookMetadata(title="New")
        assert self._filter(current, proposed, ["title"]) == ["title"]

    def test_filling_an_empty_current_kept(self):
        current = BookMetadata(title="T", publisher=None)
        proposed = BookMetadata(title="T", publisher="New House")
        assert self._filter(current, proposed, ["publisher"]) == ["publisher"]


class TestEnrichApplyFieldSelection:
    """POST /enrich/apply with an explicit apply_fields selection (issue #284)."""

    def _post(self, client, data_extra: dict | None = None, apply_fields: list[str] | None = None):
        data: dict = {
            "provider": "Open Library",
            "isbn": "9780441172719",
            "candidate_id": "OL:1",
            "apply_fields_present": "1",
        }
        if apply_fields is not None:
            data["apply_fields"] = apply_fields
        if data_extra:
            data.update(data_extra)
        return client.post("/books/1/enrich/apply", data=data)

    def _book(self, tmp_path):
        source = tmp_path / "src.epub"
        source.write_bytes(b"epub")
        return make_book(
            1,
            title="Old Title",
            authors=["Old Author"],
            publisher="Old House",
            source_path=source,
        )

    def _candidate(self, cover_url: str | None = None):
        return make_candidate(
            title="New Title",
            authors=["New Author"],
            publisher="New House",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
            cover_url=cover_url,
        )

    def test_subset_apply_keeps_unselected_fields(
        self, mock_catalog, client, open_library, tmp_path
    ):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate()]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=tmp_path / "out.epub", success=True)
            self._post(client, apply_fields=["title"])

        proposed = mock_apply.call_args.args[1]
        assert proposed.title == "New Title"
        assert proposed.publisher == "Old House"
        assert proposed.authors == ["Old Author"]

        _, kwargs = mock_catalog.update_book.call_args
        assert kwargs.get("title") == "New Title"
        assert "publisher" not in kwargs
        assert "authors" not in kwargs

    def test_cover_only_apply_leaves_text_untouched(
        self, mock_catalog, client, open_library, tmp_path
    ):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate(cover_url="https://example/c.jpg")]

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image") as mock_fetch,
        ):
            mock_apply.return_value = WriteResult(path=tmp_path / "out.epub", success=True)
            mock_fetch.return_value = b"jpeg-bytes"
            self._post(client, apply_fields=["cover"])

        mock_fetch.assert_called_once_with("https://example/c.jpg")
        proposed = mock_apply.call_args.args[1]
        assert proposed.title == "Old Title"
        assert proposed.publisher == "Old House"
        assert mock_apply.call_args.kwargs.get("cover_image") == b"jpeg-bytes"

        _, kwargs = mock_catalog.update_book.call_args
        assert "title" not in kwargs
        assert "publisher" not in kwargs

    def test_cover_only_apply_with_failed_fetch_writes_nothing(
        self, mock_catalog, client, open_library, tmp_path
    ):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate(cover_url="https://example/c.jpg")]

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image", return_value=None),
        ):
            response = self._post(client, apply_fields=["cover"])

        # The cover was the only thing to apply and it couldn't be fetched:
        # no EPUB copy, no provenance, no output-path repoint.
        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()
        mock_catalog.set_output_path.assert_not_called()
        assert response.headers.get("HX-Redirect") == "/books/1"

        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        categories = [c for c, _ in flashes]
        assert "warning" in categories
        assert "success" not in categories

    def test_unselected_cover_not_fetched(self, mock_catalog, client, open_library, tmp_path):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate(cover_url="https://example/c.jpg")]

        with (
            patch("bookery.web.routes.apply_metadata_safely") as mock_apply,
            patch("bookery.web.routes.fetch_cover_image") as mock_fetch,
        ):
            mock_apply.return_value = WriteResult(path=tmp_path / "out.epub", success=True)
            self._post(client, apply_fields=["title"])

        mock_fetch.assert_not_called()
        assert mock_apply.call_args.kwargs.get("cover_image") is None

    def test_zero_selection_rejected_without_write(
        self, mock_catalog, client, open_library, tmp_path
    ):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate()]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            response = self._post(client, apply_fields=None)

        mock_apply.assert_not_called()
        mock_catalog.update_book.assert_not_called()
        assert response.status_code == 200
        assert "/enrich/candidate" in response.headers.get("HX-Redirect", "")
        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        assert any("Select at least one field" in message for _, message in flashes)

    def test_skip_clear_protects_curated_value(self, mock_catalog, client, open_library, tmp_path):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        candidate = make_candidate(
            title="New Title",
            publisher=None,
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        open_library.by_isbn = [candidate]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=tmp_path / "out.epub", success=True)
            self._post(client, apply_fields=["title", "publisher"])

        proposed = mock_apply.call_args.args[1]
        assert proposed.title == "New Title"
        assert proposed.publisher == "Old House"

        _, kwargs = mock_catalog.update_book.call_args
        assert "publisher" not in kwargs

    def test_success_flash_lists_applied_fields(
        self, mock_catalog, client, open_library, tmp_path
    ):
        mock_catalog.get_by_id.return_value = self._book(tmp_path)
        open_library.by_isbn = [self._candidate()]

        with patch("bookery.web.routes.apply_metadata_safely") as mock_apply:
            mock_apply.return_value = WriteResult(path=tmp_path / "out.epub", success=True)
            self._post(client, apply_fields=["title", "publisher"])

        with client.session_transaction() as session:
            flashes = session.get("_flashes", [])
        assert any("title" in m and "publisher" in m for _, m in flashes)

    def test_end_to_end_partial_apply_on_real_epub(
        self, mock_catalog, client, open_library, tmp_path
    ):
        """No write mocks: the output EPUB keeps unselected fields' current values."""
        from ebooklib import epub as eb

        from bookery.formats.epub import read_epub_metadata

        book = eb.EpubBook()
        book.set_identifier("e2e-284")
        book.set_title("Old Title")
        book.set_language("en")
        book.add_author("Old Author")
        chapter = eb.EpubHtml(title="Ch1", file_name="ch01.xhtml", lang="en")
        chapter.content = b"<html><body><p>x</p></body></html>"
        book.add_item(chapter)
        book.toc = [eb.Link("ch01.xhtml", "Ch1", "ch01")]
        book.add_item(eb.EpubNcx())
        book.add_item(eb.EpubNav())
        book.spine = ["nav", chapter]
        source = tmp_path / "real.epub"
        eb.write_epub(str(source), book)

        mock_catalog.get_by_id.return_value = make_book(
            1,
            title="Old Title",
            authors=["Old Author"],
            publisher="Old House",
            source_path=source,
        )
        open_library.by_isbn = [self._candidate()]

        response = self._post(client, apply_fields=["title"])
        assert response.status_code == 200

        outputs = [p for p in tmp_path.rglob("*.epub") if p != source]
        assert len(outputs) == 1
        meta = read_epub_metadata(outputs[0])
        assert meta.title == "New Title"
        assert meta.publisher == "Old House"
        assert meta.authors == ["Old Author"]


class TestDiffPanelCheckboxes:
    """Rendered diff panel carries per-field apply checkboxes (issue #284)."""

    def _get_diff(self, mock_catalog, client, open_library, candidate):
        mock_catalog.get_by_id.return_value = make_book(
            1, title="Old Title", authors=["Old Author"], publisher="Old House"
        )
        open_library.by_isbn = [candidate]
        response = client.get(
            "/books/1/enrich/candidate",
            query_string={
                "provider": "Open Library",
                "isbn": "9780441172719",
                "candidate_id": "OL:1",
            },
        )
        assert response.status_code == 200
        return response.data.decode()

    def test_noncorresponding_series_not_offered(self, mock_catalog, client, open_library):
        mock_catalog.get_by_id.return_value = make_book(1, title="Dune")
        candidate = make_candidate(title="The Hobbit", source="Open Library", source_id="OL:1")
        candidate.metadata.series = "Middle Earth"
        candidate.metadata.series_index = 1.0
        open_library.by_title_author = [candidate]
        response = client.get(
            "/books/1/enrich/candidate",
            query_string={"provider": "Open Library", "title": "Dune", "candidate_id": "OL:1"},
        )
        assert response.status_code == 200
        assert b'value="title"' in response.data
        assert b'value="series"' not in response.data
        assert b'value="series_index"' not in response.data

    def test_changed_rows_have_checked_checkboxes(self, mock_catalog, client, open_library):
        candidate = make_candidate(
            title="New Title",
            authors=["Old Author"],
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        page = self._get_diff(mock_catalog, client, open_library, candidate)
        assert re.search(r'<input[^>]*name="apply_fields"[^>]*value="title"[^>]*checked', page)
        # Unchanged authors row gets no checkbox.
        assert not re.search(r'value="authors"[^>]*checked', page)

    def test_skip_clear_row_has_no_checkbox(self, mock_catalog, client, open_library):
        candidate = make_candidate(
            title="New Title",
            publisher=None,  # skip-clear vs curated "Old House"
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        page = self._get_diff(mock_catalog, client, open_library, candidate)
        assert not re.search(r'<input[^>]*name="apply_fields"[^>]*value="publisher"', page)

    def test_cover_checkbox_present_iff_cover_url(self, mock_catalog, client, open_library):
        with_cover = make_candidate(
            title="New Title",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
            cover_url="https://example/c.jpg",
        )
        page = self._get_diff(mock_catalog, client, open_library, with_cover)
        assert re.search(r'<input[^>]*name="apply_fields"[^>]*value="cover"[^>]*checked', page)

        without_cover = make_candidate(
            title="New Title",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        page = self._get_diff(mock_catalog, client, open_library, without_cover)
        assert not re.search(r'<input[^>]*name="apply_fields"[^>]*value="cover"', page)

    def test_form_wiring(self, mock_catalog, client, open_library):
        candidate = make_candidate(
            title="New Title",
            isbn="9780441172719",
            source="Open Library",
            source_id="OL:1",
        )
        page = self._get_diff(mock_catalog, client, open_library, candidate)
        assert 'id="enrich-apply-form"' in page
        assert re.search(r'name="apply_fields_present"\s+value="1"', page)
        # Checkboxes live in the table, outside the form element.
        assert re.search(r'name="apply_fields"[^>]*form="enrich-apply-form"', page)
        # Accessible label on the checkbox.
        assert re.search(r'aria-label="Apply title"', page)
