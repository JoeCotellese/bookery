# ABOUTME: Acceptance test for #314: ISBN detection rejects identifiers that fail the checksum.
# ABOUTME: Drives `bookery info` and read_epub_metadata with valid and invalid ISBN-shaped ids.

import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from ebooklib import epub

from bookery.cli import cli
from bookery.formats.epub import _detect_isbn, read_epub_metadata
from bookery.formats.mobi import parse_opf_metadata

OBSERVED_BAD_ID = "3971178935"  # 10 digits, ISBN-10 weighted sum 285, 285 mod 11 = 10


def _write_epub(dest: Path, identifier: str) -> Path:
    """Write a minimal EPUB whose only dc:identifier is ``identifier`` (no opf:scheme)."""
    book = epub.EpubBook()
    book.set_identifier(identifier)
    book.set_title("The Non-Designer's Design Book")
    book.set_language("en")
    book.add_author("Robin Williams")
    chapter = epub.EpubHtml(title="Ch1", file_name="ch1.xhtml", lang="en")
    chapter.content = b"<html><body><p>Contrast, repetition, alignment.</p></body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    epub.write_epub(str(dest), book)
    return dest


def test_ac1_info_does_not_report_checksum_failing_id_as_isbn(tmp_path: Path) -> None:
    """AC1: `bookery info` on an EPUB whose only identifier is 3971178935 shows ISBN as
    none, and still lists the value under Identifiers."""
    path = _write_epub(tmp_path / "book.epub", OBSERVED_BAD_ID)

    result = CliRunner().invoke(cli, ["info", str(path)])

    assert result.exit_code == 0, result.output
    isbn_line = next(line for line in result.output.splitlines() if re.search(r"\bISBN\b", line))
    assert OBSERVED_BAD_ID not in isbn_line, result.output
    assert "none" in isbn_line, result.output
    assert f"id={OBSERVED_BAD_ID}" in result.output


def test_ac2_invalid_isbn10_shape_is_not_isbn(tmp_path: Path) -> None:
    """AC2: read_epub_metadata returns isbn=None for a 10-character id failing ISBN-10."""
    meta = read_epub_metadata(_write_epub(tmp_path / "b.epub", OBSERVED_BAD_ID))
    assert meta.isbn is None
    assert OBSERVED_BAD_ID in meta.identifiers.values()


def test_ac3_invalid_isbn13_shape_is_not_isbn(tmp_path: Path) -> None:
    """AC3: read_epub_metadata returns isbn=None for a 13-digit id failing ISBN-13."""
    meta = read_epub_metadata(_write_epub(tmp_path / "b.epub", "9780306406158"))
    assert meta.isbn is None


@pytest.mark.parametrize(
    "valid",
    ["0306406152", "080442957X", "9780306406157", "978-0-306-40615-7"],
)
def test_ac4_valid_isbns_still_detected(tmp_path: Path, valid: str) -> None:
    """AC4: a checksum-valid ISBN-10 (including X check digit) or ISBN-13, hyphenated or
    not, is still returned as isbn, verbatim."""
    meta = read_epub_metadata(_write_epub(tmp_path / "b.epub", valid))
    assert meta.isbn == valid


def test_ac5_valid_isbn_found_after_invalid_one() -> None:
    """AC5: a checksum-failing identifier does not stop the scan; a later valid one wins.

    Unit level because ebooklib keeps only the primary dc:identifier on write, so an
    EPUB fixture cannot carry two identifiers.
    """
    identifiers = {"calibre": OBSERVED_BAD_ID, "mobi-asin": "0306406152"}
    assert _detect_isbn(identifiers) == "0306406152"


@pytest.mark.parametrize(
    ("identifiers", "expected"),
    [
        ({"isbn": OBSERVED_BAD_ID}, None),
        ({"isbn": OBSERVED_BAD_ID, "calibre": "0306406152"}, "0306406152"),
        ({"isbn13": "9780306406158", "isbn10": "0306406152"}, "0306406152"),
        ({"isbn-13": "9780306406158", "isbn-10": OBSERVED_BAD_ID}, None),
        ({"isbn": "0306406152"}, "0306406152"),
    ],
)
def test_ac6_explicit_isbn_schemes_are_checksum_validated(
    identifiers: dict[str, str], expected: str | None
) -> None:
    """AC6: an identifier under an explicit isbn* scheme that fails its checksum is not
    returned; the scan continues over the remaining identifiers (explicit and fallback)
    and returns None only when no valid ISBN is found anywhere.

    Unit level for the same reason as AC5: an EPUB fixture carries one identifier.
    """
    assert _detect_isbn(identifiers) == expected


def _opf(identifiers: str) -> str:
    return f"""\
<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"
            xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>The Non-Designer's Design Book</dc:title>
{identifiers}
  </metadata>
</package>
"""


@pytest.mark.parametrize(
    ("identifiers", "expected"),
    [
        (f'    <dc:identifier opf:scheme="ISBN">{OBSERVED_BAD_ID}</dc:identifier>', None),
        (
            f'    <dc:identifier opf:scheme="ISBN">{OBSERVED_BAD_ID}</dc:identifier>\n'
            '    <dc:identifier opf:scheme="ISBN">978-0-306-40615-7</dc:identifier>',
            "978-0-306-40615-7",
        ),
        ('    <dc:identifier opf:scheme="ISBN">080442957X</dc:identifier>', "080442957X"),
    ],
    ids=["lone-invalid", "invalid-then-valid", "valid-x-check-digit"],
)
def test_ac7_mobi_opf_isbn_is_checksum_validated(
    tmp_path: Path, identifiers: str, expected: str | None
) -> None:
    """AC7: parse_opf_metadata (the MOBI/AZW OPF path, formats/mobi.py) applies the same
    check: a checksum-failing opf:scheme="ISBN" value is skipped, a later valid one is
    returned, and None is returned when none is valid."""
    opf_file = tmp_path / "content.opf"
    opf_file.write_text(_opf(identifiers))

    result = parse_opf_metadata(opf_file)

    assert result is not None
    assert result.isbn == expected
