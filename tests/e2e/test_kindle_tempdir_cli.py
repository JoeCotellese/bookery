# ABOUTME: Acceptance test for #313: failed Kindle unpacks must not leak temp directories.
# ABOUTME: Points tempfile's root at an empty dir and asserts it is empty after each command.

import shutil
import struct
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from bookery.cli import cli

FIXTURE = Path(__file__).parent.parent / "fixtures" / "kindle" / "alice.azw3"


def _drm_copy(dest: Path) -> Path:
    """Copy the fixture and set the MOBI header crypto_type (record 0, +0x0C) non-zero."""
    data = bytearray(FIXTURE.read_bytes())
    record0 = struct.unpack_from(">I", data, 78)[0]
    struct.pack_into(">H", data, record0 + 0x0C, 2)
    dest.write_bytes(data)
    return dest


def _corrupt_copy(dest: Path) -> Path:
    """A file with a Kindle suffix whose bytes are not a MOBI container."""
    dest.write_bytes(b"not a mobi file" * 64)
    return dest


@pytest.fixture
def temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect every tempfile.mkdtemp/TemporaryDirectory in-process to an empty dir."""
    root = tmp_path / "tmproot"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _leftovers(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir())


def test_ac1_convert_drm_file_leaves_no_tempdir(tmp_path: Path, temp_root: Path) -> None:
    """AC1: convert on a DRM-flagged AZW3 fails and leaves the temp root empty."""
    source = _drm_copy(tmp_path / "locked.azw3")

    result = CliRunner().invoke(cli, ["convert", str(source), "-o", str(tmp_path / "out")])

    assert result.exit_code != 0
    assert _leftovers(temp_root) == []


def test_ac2_convert_corrupt_file_leaves_no_tempdir(tmp_path: Path, temp_root: Path) -> None:
    """AC2: convert on a corrupt Kindle file fails and leaves the temp root empty."""
    source = _corrupt_copy(tmp_path / "broken.azw3")

    result = CliRunner().invoke(cli, ["convert", str(source), "-o", str(tmp_path / "out")])

    assert result.exit_code != 0
    assert _leftovers(temp_root) == []


def test_ac3_info_drm_file_leaves_no_tempdir(tmp_path: Path, temp_root: Path) -> None:
    """AC3: info on a DRM-flagged AZW3 fails and leaves the temp root empty."""
    source = _drm_copy(tmp_path / "locked.azw3")

    result = CliRunner().invoke(cli, ["info", str(source)])

    assert result.exit_code != 0
    assert _leftovers(temp_root) == []


def test_ac4_add_drm_file_leaves_no_tempdir(tmp_path: Path, temp_root: Path) -> None:
    """AC4: add on a DRM-flagged AZW3 fails and leaves the temp root empty."""
    source = _drm_copy(tmp_path / "locked.azw3")

    result = CliRunner().invoke(cli, ["add", str(source)])

    assert "DRM-protected" in " ".join(result.output.split())
    assert _leftovers(temp_root) == []


def test_ac5_convert_success_leaves_no_tempdir(tmp_path: Path, temp_root: Path) -> None:
    """AC5: a successful convert still produces the EPUB and leaves the temp root empty."""
    source = tmp_path / "alice.azw3"
    shutil.copy(FIXTURE, source)
    out = tmp_path / "out"

    result = CliRunner().invoke(cli, ["convert", str(source), "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert len(list(out.rglob("*.epub"))) == 1
    assert _leftovers(temp_root) == []
