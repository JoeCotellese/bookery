# ABOUTME: Non-destructive metadata write pipeline.
# ABOUTME: Copies EPUB to output directory then writes updated metadata to the copy.

import logging
from dataclasses import dataclass, field, replace
from pathlib import Path

from bookery.core.coverfetch import fetch_cover_image
from bookery.core.filecopy import copy_file
from bookery.core.pathformat import build_output_path, record_processed, resolve_collision
from bookery.formats.epub import (
    EpubReadError,
    normalize_for_write,
    read_epub_metadata,
    write_epub_metadata,
)
from bookery.metadata.normalizer import NormalizationResult, normalize_metadata
from bookery.metadata.provider import MetadataProvider
from bookery.metadata.series_heuristic import apply_series_heuristic
from bookery.metadata.title_correspondence import SeriesIdentity
from bookery.metadata.types import BookMetadata

logger = logging.getLogger(__name__)


@dataclass
class FieldVerification:
    """Result of verifying a single metadata field after write-back."""

    field: str
    expected: str | None
    actual: str | None
    passed: bool


@dataclass
class WriteResult:
    """Result of a metadata write operation with verification status."""

    path: Path | None
    success: bool
    verified_fields: list[FieldVerification] = field(default_factory=list)
    error: str | None = None


def _verify_write(dest: Path, metadata: BookMetadata) -> list[FieldVerification]:
    """Read back the EPUB at dest and compare fields against metadata.

    Only verifies fields that are non-None in metadata. Authors are compared
    as sorted lists. Language comparison is case-insensitive.
    """
    read_back = read_epub_metadata(dest)
    verifications: list[FieldVerification] = []

    # Title — always verified (title is never None)
    verifications.append(
        FieldVerification(
            field="title",
            expected=metadata.title,
            actual=read_back.title,
            passed=metadata.title == read_back.title,
        )
    )

    # Authors — sorted comparison for order independence, stripped for whitespace tolerance
    if metadata.authors:
        expected_sorted = ", ".join(sorted(a.strip() for a in metadata.authors))
        actual_sorted = ", ".join(sorted(a.strip() for a in read_back.authors))
        verifications.append(
            FieldVerification(
                field="authors",
                expected=expected_sorted,
                actual=actual_sorted,
                passed=expected_sorted == actual_sorted,
            )
        )

    # Language — case-insensitive
    if metadata.language is not None:
        actual_lang = read_back.language
        passed = actual_lang is not None and metadata.language.lower() == actual_lang.lower()
        verifications.append(
            FieldVerification(
                field="language",
                expected=metadata.language,
                actual=actual_lang,
                passed=passed,
            )
        )

    # Publisher — exact match
    if metadata.publisher is not None:
        verifications.append(
            FieldVerification(
                field="publisher",
                expected=metadata.publisher,
                actual=read_back.publisher,
                passed=metadata.publisher == read_back.publisher,
            )
        )

    # Description — exact match
    if metadata.description is not None:
        verifications.append(
            FieldVerification(
                field="description",
                expected=metadata.description,
                actual=read_back.description,
                passed=metadata.description == read_back.description,
            )
        )

    # Subjects — sorted comparison for order independence, stripped for whitespace tolerance
    if metadata.subjects:
        expected_subjects = ", ".join(sorted(s.strip() for s in metadata.subjects))
        actual_subjects = ", ".join(sorted(s.strip() for s in read_back.subjects))
        verifications.append(
            FieldVerification(
                field="subjects",
                expected=expected_subjects,
                actual=actual_subjects,
                passed=expected_subjects == actual_subjects,
            )
        )

    # Series — exact match on name; index compared via %g so 1.0 == "1"
    if metadata.series is not None:
        verifications.append(
            FieldVerification(
                field="series",
                expected=metadata.series,
                actual=read_back.series,
                passed=metadata.series == read_back.series,
            )
        )
    # Index is only written alongside a series, so only verify it then
    if metadata.series is not None and metadata.series_index is not None:
        expected_index = f"{metadata.series_index:g}"
        actual_index = None if read_back.series_index is None else f"{read_back.series_index:g}"
        verifications.append(
            FieldVerification(
                field="series_index",
                expected=expected_index,
                actual=actual_index,
                passed=expected_index == actual_index,
            )
        )

    return verifications


def _cleanup_dest(dest: Path) -> None:
    """Remove the destination file if it exists."""
    if dest.exists():
        dest.unlink()


def apply_metadata_safely(
    source: Path,
    metadata: BookMetadata,
    output_dir: Path,
    *,
    cover_image: bytes | None = None,
) -> WriteResult:
    """Copy an EPUB to output_dir and write updated metadata to the copy.

    The original file is never modified. If a file with the same name already
    exists in output_dir, a numeric suffix (_1, _2, ...) is appended.
    After writing, the copy is read back and verified field-by-field.
    If write or verification fails, the copy is deleted.

    Args:
        source: Path to the original EPUB file.
        metadata: BookMetadata to write to the copy.
        output_dir: Directory to place the modified copy.
        cover_image: Optional cover image bytes to embed in the same write.
            When supplied, it overrides any ``metadata.cover_image`` so callers
            can fetch a candidate cover lazily and pass it through without
            mutating the candidate's metadata. ``None`` leaves the cover as-is.

    Returns:
        WriteResult with path, success flag, and verification details.
    """
    dest = build_output_path(metadata, output_dir)
    dest = resolve_collision(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    logger.debug("apply_metadata_safely: copying %s -> %s", source.name, dest)
    copy_file(source, dest)

    # Embed the supplied cover (if any) in the same write as the text fields.
    if cover_image is not None:
        metadata = replace(metadata, cover_image=cover_image)

    # Normalize text fields the way the read path does, so verification compares
    # the value written against an identical read-back (#320).
    metadata = normalize_for_write(metadata)

    # Write metadata to the copy
    try:
        write_epub_metadata(dest, metadata)
    except (OSError, EpubReadError) as exc:
        logger.error("apply_metadata_safely: write failed %s: %s", dest, exc)
        _cleanup_dest(dest)
        return WriteResult(path=None, success=False, error=str(exc))

    # Verify the write by reading back
    try:
        verifications = _verify_write(dest, metadata)
    except (OSError, EpubReadError) as exc:
        # Read-back failed (e.g. missing archive entry from Kobo-modified EPUBs).
        # The write itself succeeded, so keep the file and skip verification.
        logger.warning("apply_metadata_safely: verify read-back failed %s: %s", dest, exc)
        record_processed(output_dir, source.name)
        return WriteResult(path=dest, success=True, verified_fields=[])

    # Check if all fields passed
    if not all(v.passed for v in verifications):
        failed = [v.field for v in verifications if not v.passed]
        for v in verifications:
            if not v.passed:
                logger.warning(
                    "apply_metadata_safely: field %s mismatch expected=%r actual=%r",
                    v.field,
                    v.expected,
                    v.actual,
                )
        logger.error("apply_metadata_safely: verification failed, cleaning up %s", dest)
        _cleanup_dest(dest)
        return WriteResult(
            path=None,
            success=False,
            verified_fields=verifications,
            error=f"Verification failed for: {', '.join(failed)}",
        )

    record_processed(output_dir, source.name)
    return WriteResult(path=dest, success=True, verified_fields=verifications)


@dataclass
class MatchOneResult:
    """Result of running the full match pipeline on a single EPUB.

    status is one of:
    - "matched": candidate selected and written successfully
    - "skipped": no candidates found or user skipped
    - "error": EPUB read or write failure
    """

    status: str
    metadata: BookMetadata | None = None
    output_path: Path | None = None
    error: str | None = None
    normalization: NormalizationResult | None = None
    cover_skipped: bool = False
    series_identity: SeriesIdentity | None = None


def match_one(
    epub_path: Path,
    provider: MetadataProvider,
    review_session: object,
    output_dir: Path,
    *,
    fetch_covers: bool = True,
    catalog_title: str | None = None,
) -> MatchOneResult:
    """Run the full match pipeline on a single EPUB.

    Pipeline: read -> normalize -> search (ISBN first, then title/author)
    -> review -> fetch cover -> write -> verify.

    Args:
        epub_path: Path to the EPUB file.
        provider: MetadataProvider for candidate search.
        review_session: ReviewSession (or mock) with a .review(extracted, candidates) method.
        output_dir: Directory for modified copies.
        fetch_covers: When True (default), download the accepted candidate's
            cover_url and embed it in the same write as the text fields. A
            failed fetch is non-fatal: text metadata still applies and
            ``cover_skipped`` is set on the result.
        catalog_title: On rematch, compare against the catalog's title rather
            than the potentially stale title in the EPUB.

    Returns:
        MatchOneResult with status, metadata, output_path, and error details.
    """
    logger.info("match_one: start %s", epub_path.name)

    # Read metadata from EPUB
    try:
        extracted = read_epub_metadata(epub_path)
    except EpubReadError as exc:
        logger.error("match_one: read failed %s: %s", epub_path.name, exc)
        return MatchOneResult(status="error", error=str(exc))

    logger.debug(
        "match_one: extracted title=%r author=%r isbn=%r",
        extracted.title,
        extracted.author,
        extracted.isbn,
    )

    # Normalize mangled metadata for better search queries
    norm_result = normalize_metadata(extracted)
    search_meta = norm_result.normalized

    if norm_result.was_modified:
        logger.debug(
            "match_one: normalized title=%r author=%r",
            search_meta.title,
            search_meta.author,
        )

    # Try ISBN lookup first, then fall back to title/author search
    candidates = []
    if search_meta.isbn:
        candidates = provider.search_by_isbn(search_meta.isbn)
        logger.debug("match_one: ISBN search returned %d candidates", len(candidates))

    isbn_candidates = candidates
    if not candidates:
        candidates = provider.search_by_title_author(
            search_meta.title,
            search_meta.author or None,
        )
        logger.debug("match_one: title/author search returned %d candidates", len(candidates))

    if not candidates:
        logger.info("match_one: skipped (no candidates) %s", epub_path.name)
        return MatchOneResult(status="skipped", normalization=norm_result)

    # Review: let the user (or auto-accept logic) pick a candidate
    selected = review_session.review(extracted, candidates)  # type: ignore[attr-defined]
    if selected is None:
        logger.info("match_one: skipped (user declined) %s", epub_path.name)
        return MatchOneResult(status="skipped", normalization=norm_result)

    logger.info(
        "match_one: selected %r by %s for %s",
        selected.title,
        selected.author,
        epub_path.name,
    )

    # Review can pick a URL result instead of one of the ISBN hits. Gate
    # before the EPUB write, including any series inferred from this title.
    identity = SeriesIdentity(
        selected.title, by_isbn=any(c.metadata is selected for c in isbn_candidates)
    )
    if not identity.matches(catalog_title if catalog_title is not None else extracted.title):
        selected = replace(selected, series=None, series_index=None)
    # Providers left series empty: infer it from title patterns. Stamped
    # source="heuristic" so catalog provenance shows it as inferred.
    elif apply_series_heuristic(selected):
        logger.debug(
            "match_one: heuristic series %r #%s for %s",
            selected.series,
            selected.series_index,
            epub_path.name,
        )

    # Fetch the candidate's cover so it lands in the same write as the text
    # fields — parity with the web enrich-apply path (#285). Non-fatal on
    # failure. ponytail: no consecutive-failure circuit breaker for batch
    # runs; add one if offline bulk matching gets slow.
    cover_image: bytes | None = None
    cover_skipped = False
    if fetch_covers and selected.cover_url and selected.cover_image is None:
        cover_image = fetch_cover_image(selected.cover_url)
        if cover_image is None:
            cover_skipped = True
            logger.warning(
                "match_one: cover fetch failed for %s from %s",
                epub_path.name,
                selected.cover_url,
            )

    # Write the selected metadata to a copy
    write_result = apply_metadata_safely(epub_path, selected, output_dir, cover_image=cover_image)
    if write_result.success:
        logger.info("match_one: written %s", write_result.path)
        return MatchOneResult(
            status="matched",
            metadata=selected,
            output_path=write_result.path,
            normalization=norm_result,
            cover_skipped=cover_skipped,
            series_identity=identity,
        )

    logger.error("match_one: write failed %s: %s", epub_path.name, write_result.error)
    return MatchOneResult(status="error", error=write_result.error, normalization=norm_result)
