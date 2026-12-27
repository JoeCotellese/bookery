# ABOUTME: E2E tests for the `bookery authors fix-sort` file-as backfill command.
# ABOUTME: Seeds a real catalog + EPUBs lacking file-as and drives the CLI.

import zipfile
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from ebooklib import epub

from bookery.cli import cli
from bookery.core.verifier import verify_library
from bookery.db.catalog import LibraryCatalog
from bookery.db.connection import open_library
from bookery.db.hashing import compute_file_hash
from bookery.formats.epub import read_creator_file_as, write_epub_metadata
from bookery.metadata import BookMetadata


def _make_epub(path: Path, title: str, authors: list[str]) -> None:
    """Write a minimal EPUB whose creators carry no file-as (reproduces the bug)."""
    book = epub.EpubBook()
    book.set_identifier(f"id-{title}")
    book.set_title(title)
    book.set_language("en")
    for author in authors:
        book.add_author(author)  # no file_as -> the broken state we backfill
    chapter = epub.EpubHtml(title="c", file_name="c.xhtml", lang="en")
    chapter.content = b"<html><body><p>x</p></body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    epub.write_epub(str(path), book)


def _make_unreadable_epub(path: Path) -> None:
    """Write a valid zip that is not a valid EPUB: no META-INF/container.xml.

    ``ZipFile.read`` raises ``KeyError`` for a missing member, which is how a
    truncated-then-repaired file or a mis-extensioned archive shows up.
    """
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")


def _seed(db_path: Path, title: str, authors: list[str], output: Path) -> int:
    conn = open_library(db_path)
    catalog = LibraryCatalog(conn)
    book_id = catalog.add_book(
        BookMetadata(title=title, authors=authors, source_path=output),
        file_hash=f"hash-{title}",
        output_path=output,
    )
    conn.close()
    return book_id


class TestAuthorsFixSort:
    def test_lossy_write_keeps_original_and_names_failed_fields(self, tmp_path: Path) -> None:
        epub_path = tmp_path / "book.epub"
        _make_epub(epub_path, "Original Title", ["Brandon Sanderson"])
        original = epub_path.read_bytes()
        db_path = tmp_path / "lib.db"
        book_id = _seed(db_path, "Original Title", ["Brandon Sanderson"], epub_path)
        with closing(open_library(db_path)) as conn:
            LibraryCatalog(conn).update_book(book_id, publisher="Original Publisher")

        def lossy_write(path: Path, metadata: BookMetadata) -> None:
            # Authors and file-as are correct, but other metadata is corrupted.
            write_epub_metadata(path, replace(metadata, title="Wrong", publisher="Wrong"))

        with patch("bookery.cli.commands.authors_cmd.write_epub_metadata", lossy_write):
            result = CliRunner().invoke(
                cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"]
            )

        assert result.exit_code == 0, result.output
        assert "verify failed: title, publisher" in result.output
        assert "Updated file-as for 0 book(s)." in result.output
        assert epub_path.read_bytes() == original
        assert not list(tmp_path.glob("*.fixtmp"))

    def test_hash_failure_warns_but_counts_success(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        epub_path = tmp_path / "book.epub"
        _make_epub(epub_path, "Original Title", ["Brandon Sanderson"])
        db_path = tmp_path / "lib.db"
        book_id = _seed(db_path, "Original Title", ["Brandon Sanderson"], epub_path)
        original_hash = compute_file_hash(epub_path)
        with closing(open_library(db_path)) as conn:
            LibraryCatalog(conn).update_book(book_id, file_hash=original_hash)

        with patch(
            "bookery.cli.commands.authors_cmd.compute_file_hash",
            side_effect=OSError("hash device fell over"),
        ):
            result = CliRunner().invoke(
                cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"]
            )

        assert result.exit_code == 0, result.output
        assert "Updated file-as for 1 book(s)." in result.output
        assert "failed:" not in result.output
        assert read_creator_file_as(epub_path) == [("Brandon Sanderson", "Sanderson, Brandon")]
        assert "could not rehash" in caplog.text
        assert "file_hash is stale" in caplog.text
        assert "verify --check-hash" in caplog.text
        with closing(open_library(db_path)) as conn:
            catalog = LibraryCatalog(conn)
            record = catalog.get_by_id(book_id)
            assert record is not None and record.file_hash == original_hash
            # The warning explicitly accounts for this later integrity mismatch.
            assert [r.id for r in verify_library(catalog, check_hash=True).hash_mismatch] == [
                book_id
            ]
        assert not list(tmp_path.glob("*.fixtmp"))

    def test_dry_run_lists_candidate_and_writes_nothing(self, tmp_path: Path) -> None:
        epub_path = tmp_path / "way_of_kings.epub"
        _make_epub(epub_path, "The Way of Kings", ["Sanderson, Brandon"])
        db_path = tmp_path / "lib.db"
        _seed(db_path, "The Way of Kings", ["Sanderson, Brandon"], epub_path)

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort"])

        assert result.exit_code == 0, result.output
        assert "The Way of Kings" in result.output
        # Dry run must not touch the file.
        assert read_creator_file_as(epub_path) == [("Sanderson, Brandon", None)]

    def test_apply_writes_file_as_and_updates_hash(self, tmp_path: Path) -> None:
        epub_path = tmp_path / "way_of_kings.epub"
        _make_epub(epub_path, "The Way of Kings", ["Sanderson, Brandon"])
        db_path = tmp_path / "lib.db"
        book_id = _seed(db_path, "The Way of Kings", ["Sanderson, Brandon"], epub_path)

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert result.exit_code == 0, result.output
        assert read_creator_file_as(epub_path) == [("Sanderson, Brandon", "Sanderson, Brandon")]
        conn = open_library(db_path)
        record = LibraryCatalog(conn).get_by_id(book_id)
        conn.close()
        assert record is not None
        assert record.file_hash != "hash-The Way of Kings"

    def test_apply_is_idempotent(self, tmp_path: Path) -> None:
        epub_path = tmp_path / "always.epub"
        _make_epub(epub_path, "Always Be Testing", ["Eisenberg, Bryan"])
        db_path = tmp_path / "lib.db"
        _seed(db_path, "Always Be Testing", ["Eisenberg, Bryan"], epub_path)
        runner = CliRunner()

        runner.invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])
        second = runner.invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert second.exit_code == 0, second.output
        # Nothing left to fix on the second pass.
        assert "Always Be Testing" not in second.output
        assert read_creator_file_as(epub_path) == [("Eisenberg, Bryan", "Eisenberg, Bryan")]

    def test_one_failed_book_does_not_abort_the_batch(self, tmp_path: Path, monkeypatch) -> None:
        """A single book raising during apply is reported; others still process."""
        from bookery.cli.commands import authors_cmd
        from bookery.formats.epub import EpubReadError

        good = tmp_path / "good.epub"
        bad = tmp_path / "bad.epub"
        _make_epub(good, "Good Book", ["Brandon Sanderson"])
        _make_epub(bad, "Bad Book", ["Bryan Burrough"])
        db_path = tmp_path / "lib.db"
        _seed(db_path, "Bad Book", ["Bryan Burrough"], bad)
        _seed(db_path, "Good Book", ["Brandon Sanderson"], good)

        real_apply = authors_cmd._apply_fix

        def flaky(catalog, candidate):
            if candidate.record.metadata.title == "Bad Book":
                raise EpubReadError("boom")
            return real_apply(catalog, candidate)

        monkeypatch.setattr(authors_cmd, "_apply_fix", flaky)

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert result.exit_code == 0, result.output
        assert "failed:" in result.output and "Bad Book" in result.output
        # The healthy book was still fixed despite the other's failure.
        assert read_creator_file_as(good) == [("Brandon Sanderson", "Sanderson, Brandon")]

    def test_unreadable_epub_is_reported_and_batch_continues(self, tmp_path: Path) -> None:
        """A zip missing container.xml raises KeyError; it must not abort the scan."""
        broken = tmp_path / "broken.epub"
        _make_unreadable_epub(broken)
        good = tmp_path / "good.epub"
        _make_epub(good, "Good Book", ["Sanderson, Brandon"])
        db_path = tmp_path / "lib.db"
        _seed(db_path, "Broken Book", ["Burrough, Bryan"], broken)
        _seed(db_path, "Good Book", ["Sanderson, Brandon"], good)

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert result.exit_code == 0, result.output
        assert "Broken Book" in result.output
        assert "unreadable" in result.output
        # The healthy book was still fixed despite the other being skipped.
        assert read_creator_file_as(good) == [("Sanderson, Brandon", "Sanderson, Brandon")]
        assert "Updated file-as for 1 book(s)." in result.output

    def test_parent_relative_resource_is_preserved(
        self, parent_relative_epub: Path, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "lib.db"
        _seed(db_path, "The Name of the Rose", ["Umberto Eco"], parent_relative_epub)

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert result.exit_code == 0, result.output
        assert "Updated file-as for 1 book(s)." in result.output
        assert read_creator_file_as(parent_relative_epub) == [("Umberto Eco", "Eco, Umberto")]
        with zipfile.ZipFile(parent_relative_epub) as archive:
            assert archive.read("js/kobo.js") == b"const synthetic = 1;"

    def test_coauthors_left_intact(self, tmp_path: Path) -> None:
        epub_path = tmp_path / "barbarians.epub"
        _make_epub(epub_path, "Barbarians", ["Bryan Burrough", "John Helyar"])
        db_path = tmp_path / "lib.db"
        _seed(db_path, "Barbarians", ["Bryan Burrough", "John Helyar"], epub_path)

        CliRunner().invoke(cli, ["--db", str(db_path), "authors", "fix-sort", "--apply"])

        assert read_creator_file_as(epub_path) == [
            ("Bryan Burrough", "Burrough, Bryan"),
            ("John Helyar", "Helyar, John"),
        ]


def _seed_db_only(db_path: Path, title: str, authors: list[str]) -> int:
    """Seed a catalog row without an EPUB — author dedupe is DB-only (#261)."""
    conn = open_library(db_path)
    book_id = LibraryCatalog(conn).add_book(
        BookMetadata(title=title, authors=authors, source_path=Path(f"/src/{title}.epub")),
        file_hash=f"hash-{title}",
    )
    conn.close()
    return book_id


def _authors_of(db_path: Path, book_id: int) -> list[str]:
    conn = open_library(db_path)
    rec = LibraryCatalog(conn).get_by_id(book_id)
    conn.close()
    assert rec is not None
    return rec.metadata.authors


class TestAuthorsList:
    def test_duplicates_clusters_dupes_and_omits_distinct(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "Raise the Titanic", ["Cussler, Clive"])
        _seed_db_only(db_path, "Sahara", ["Clive Cussler"])
        _seed_db_only(db_path, "The Navigator", ["Dirk Cussler"])

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "list", "--duplicates"])

        assert result.exit_code == 0, result.output
        assert "Cussler, Clive" in result.output
        assert "Clive Cussler" in result.output
        # A distinct author with one spelling is not a duplicate.
        assert "Dirk Cussler" not in result.output

    def test_needs_review_groups_unfixable_names(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "MMM", ["Brooks, Jr. Frederick P."])  # credential
        _seed_db_only(db_path, "React Q", ["Mikhail Sakhniuk, Adam Boduch"])  # blob
        _seed_db_only(db_path, "Republic", ["Plato"])  # mononym
        _seed_db_only(db_path, "Elantris", ["Brandon Sanderson"])  # ok
        _seed_db_only(db_path, "Sahara", ["Cussler, Clive"])  # reorderable

        result = CliRunner().invoke(
            cli, ["--db", str(db_path), "authors", "list", "--needs-review"]
        )

        assert result.exit_code == 0, result.output
        # The three manual-merge buckets are surfaced...
        assert "Brooks, Jr. Frederick P." in result.output
        assert "Mikhail Sakhniuk, Adam Boduch" in result.output
        assert "Plato" in result.output
        # ...while clean names and auto-normalizable ones are not listed here.
        assert "Brandon Sanderson" not in result.output
        assert "Cussler, Clive" not in result.output

    def test_plain_list_shows_all_authors_with_counts(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "Elantris", ["Brandon Sanderson"])
        _seed_db_only(db_path, "Mistborn", ["Brandon Sanderson"])
        _seed_db_only(db_path, "Sahara", ["Clive Cussler"])

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "list"])

        assert result.exit_code == 0, result.output
        assert "Brandon Sanderson" in result.output
        assert "Clive Cussler" in result.output
        # Two books share one author, so the count column carries a 2.
        assert "2" in result.output

    def test_duplicates_reports_none_on_clean_catalog(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "Elantris", ["Brandon Sanderson"])

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "list", "--duplicates"])

        assert result.exit_code == 0, result.output
        assert "No duplicate author spellings found" in result.output

    def test_needs_review_reports_none_when_all_clean(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "Elantris", ["Brandon Sanderson"])

        result = CliRunner().invoke(
            cli, ["--db", str(db_path), "authors", "list", "--needs-review"]
        )

        assert result.exit_code == 0, result.output
        assert "No author names need manual review" in result.output


class TestAuthorsNormalize:
    def test_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        book = _seed_db_only(db_path, "Raise the Titanic", ["Cussler, Clive"])
        _seed_db_only(db_path, "Sahara", ["Clive Cussler"])  # the collision twin

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "normalize"])

        assert result.exit_code == 0, result.output
        assert "Clive Cussler" in result.output
        assert _authors_of(db_path, book) == ["Cussler, Clive"]

    def test_apply_rewrites_collision_confirmed_and_backs_up(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        book = _seed_db_only(db_path, "Raise the Titanic", ["Cussler, Clive"])
        _seed_db_only(db_path, "Sahara", ["Clive Cussler"])

        result = CliRunner().invoke(cli, ["--db", str(db_path), "authors", "normalize", "--apply"])

        assert result.exit_code == 0, result.output
        assert _authors_of(db_path, book) == ["Clive Cussler"]
        # A timestamped backup exists and a restore command is printed.
        assert list(tmp_path.glob("lib.db.bak-*"))
        assert "Restore" in result.output or "restore" in result.output

    def test_apply_is_idempotent(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        _seed_db_only(db_path, "Raise the Titanic", ["Cussler, Clive"])
        _seed_db_only(db_path, "Sahara", ["Clive Cussler"])
        runner = CliRunner()

        runner.invoke(cli, ["--db", str(db_path), "authors", "normalize", "--apply"])
        second = runner.invoke(cli, ["--db", str(db_path), "authors", "normalize", "--apply"])

        assert second.exit_code == 0, second.output
        assert "Cussler, Clive" not in second.output

    def test_reversed_without_twin_needs_include_flag(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        # No "Brandon Sanderson" twin exists -> not collision-confirmed.
        book = _seed_db_only(db_path, "Elantris", ["Sanderson, Brandon"])

        default = CliRunner().invoke(
            cli, ["--db", str(db_path), "authors", "normalize", "--apply"]
        )
        assert _authors_of(db_path, book) == ["Sanderson, Brandon"]
        assert "Sanderson, Brandon" not in default.output

        CliRunner().invoke(
            cli,
            ["--db", str(db_path), "authors", "normalize", "--include-reversed", "--apply"],
        )
        assert _authors_of(db_path, book) == ["Brandon Sanderson"]

    def test_blob_and_credential_never_rewritten(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        blob = _seed_db_only(db_path, "React Q", ["Mikhail Sakhniuk, Adam Boduch"])
        cred = _seed_db_only(db_path, "Dog Sense", ["Patricia McConnell, Ph.D.,"])

        CliRunner().invoke(
            cli,
            ["--db", str(db_path), "authors", "normalize", "--include-reversed", "--apply"],
        )

        assert _authors_of(db_path, blob) == ["Mikhail Sakhniuk, Adam Boduch"]
        assert _authors_of(db_path, cred) == ["Patricia McConnell, Ph.D.,"]


class TestAuthorsMerge:
    def test_merge_into_canonical_with_apply(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        a = _seed_db_only(db_path, "Book A", ["Stephen King"])
        b = _seed_db_only(db_path, "Book B", ["Steven King"])

        result = CliRunner().invoke(
            cli,
            [
                "--db",
                str(db_path),
                "authors",
                "merge",
                "Steven King",
                "--into",
                "Stephen King",
                "--apply",
            ],
        )

        assert result.exit_code == 0, result.output
        assert _authors_of(db_path, a) == ["Stephen King"]
        assert _authors_of(db_path, b) == ["Stephen King"]
        assert list(tmp_path.glob("lib.db.bak-*"))

    def test_merge_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        b = _seed_db_only(db_path, "Book B", ["Steven King"])

        result = CliRunner().invoke(
            cli,
            ["--db", str(db_path), "authors", "merge", "Steven King", "--into", "Stephen King"],
        )

        assert result.exit_code == 0, result.output
        assert _authors_of(db_path, b) == ["Steven King"]

    def test_merge_prompts_for_canonical_when_into_omitted(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        a = _seed_db_only(db_path, "Book A", ["Stephen King"])
        b = _seed_db_only(db_path, "Book B", ["Steven King"])

        # Pick option 1 ("Stephen King") at the prompt, then apply.
        result = CliRunner().invoke(
            cli,
            ["--db", str(db_path), "authors", "merge", "Stephen King", "Steven King", "--apply"],
            input="1\n",
        )

        assert result.exit_code == 0, result.output
        assert _authors_of(db_path, a) == ["Stephen King"]
        assert _authors_of(db_path, b) == ["Stephen King"]

    def test_merge_noop_when_only_canonical_given(self, tmp_path: Path) -> None:
        db_path = tmp_path / "lib.db"
        book = _seed_db_only(db_path, "It", ["Stephen King"])

        result = CliRunner().invoke(
            cli,
            [
                "--db",
                str(db_path),
                "authors",
                "merge",
                "Stephen King",
                "--into",
                "Stephen King",
                "--apply",
            ],
        )

        assert result.exit_code == 0, result.output
        assert "Nothing to merge" in result.output
        assert _authors_of(db_path, book) == ["Stephen King"]
        assert not list(tmp_path.glob("lib.db.bak-*"))  # no backup on a no-op
