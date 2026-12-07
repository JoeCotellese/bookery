# ABOUTME: End-to-end tests for the Bookery CLI.
# ABOUTME: Tests CLI commands via Click's CliRunner with real EPUB fixtures.

import os
import shutil
import subprocess
import sys
from pathlib import Path

import luqum
from click.testing import CliRunner

from bookery.cli import cli


class TestCliInspect:
    """E2e tests for `bookery inspect`."""

    def test_inspect_shows_metadata(self, sample_epub: Path) -> None:
        """Inspect command displays metadata for a valid EPUB."""
        runner = CliRunner()
        result = runner.invoke(cli, ["inspect", str(sample_epub)])
        assert result.exit_code == 0
        assert "The Name of the Rose" in result.output
        assert "Umberto Eco" in result.output

    def test_inspect_shows_language(self, sample_epub: Path) -> None:
        """Inspect command displays language field."""
        runner = CliRunner()
        result = runner.invoke(cli, ["inspect", str(sample_epub)])
        assert result.exit_code == 0
        assert "en" in result.output

    def test_inspect_shows_publisher(self, sample_epub: Path) -> None:
        """Inspect command displays publisher field."""
        runner = CliRunner()
        result = runner.invoke(cli, ["inspect", str(sample_epub)])
        assert result.exit_code == 0
        assert "Harcourt" in result.output

    def test_inspect_nonexistent_file_fails(self) -> None:
        """Inspect command fails gracefully for nonexistent file."""
        runner = CliRunner()
        result = runner.invoke(cli, ["inspect", "/nonexistent/path.epub"])
        assert result.exit_code != 0

    def test_inspect_corrupt_epub_reports_error(self, corrupt_epub: Path) -> None:
        """Inspect command reports a clear error for corrupt files."""
        runner = CliRunner()
        result = runner.invoke(cli, ["inspect", str(corrupt_epub)])
        assert result.exit_code == 1
        assert "Error" in result.output


class TestCliImport:
    """E2e tests for `bookery import`."""

    def test_import_scans_directory(
        self,
        sample_epub: Path,
        tmp_path: Path,
    ) -> None:
        """Import command finds and catalogs EPUBs in a directory."""
        db_path = tmp_path / "test.db"
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["import", str(sample_epub.parent), "--db", str(db_path)],
        )
        assert result.exit_code == 0
        assert "1 added" in result.output

    def test_import_shows_multiple_files(
        self,
        sample_epub: Path,
        minimal_epub: Path,
        tmp_path: Path,
    ) -> None:
        """Import command catalogs all EPUBs found in directory."""
        scan_dir = tmp_path / "scan"
        scan_dir.mkdir()
        shutil.copy(sample_epub, scan_dir / "rose.epub")
        shutil.copy(minimal_epub, scan_dir / "minimal.epub")

        db_path = tmp_path / "test.db"
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["import", str(scan_dir), "--db", str(db_path)],
        )
        assert result.exit_code == 0
        assert "2 added" in result.output

    def test_import_empty_directory(self, tmp_path: Path) -> None:
        """Import command reports when no EPUBs are found."""
        runner = CliRunner()
        result = runner.invoke(cli, ["import", str(tmp_path)])
        assert result.exit_code == 0
        assert "No EPUB files found" in result.output

    def test_import_handles_corrupt_files(
        self,
        sample_epub: Path,
        corrupt_epub: Path,
        tmp_path: Path,
    ) -> None:
        """Import command handles corrupt files without crashing."""
        scan_dir = tmp_path / "scan"
        scan_dir.mkdir()
        shutil.copy(sample_epub, scan_dir / "rose.epub")
        shutil.copy(corrupt_epub, scan_dir / "bad.epub")

        db_path = tmp_path / "test.db"
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["import", str(scan_dir), "--db", str(db_path)],
        )
        assert result.exit_code == 0
        assert "could not be read" in result.output


class TestCliVersion:
    """E2e tests for version flag."""

    def test_version(self) -> None:
        """--version flag shows version."""
        runner = CliRunner()
        result = runner.invoke(cli, ["--version"])
        assert result.exit_code == 0
        from bookery import __version__

        assert __version__ in result.output


class TestCliStartupNoise:
    """E2e tests ensuring CLI startup does not emit PLY/luqum parser warnings."""

    def test_version_produces_empty_stderr_with_stale_luqum_parsetab(self, tmp_path: Path) -> None:
        stale_site = tmp_path / "stale_site"
        stale_luqum = stale_site / "luqum"
        shutil.copytree(Path(luqum.__file__).parent, stale_luqum)
        for pycache in stale_luqum.rglob("__pycache__"):
            shutil.rmtree(pycache)
        parsetab = stale_luqum / "parsetab.py"
        text = parsetab.read_text(encoding="utf-8")
        parsetab.write_text(
            text.replace("_lr_signature = ", "_lr_signature = 'stale-signature-for-test'\n# ", 1),
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["BOOKERY_DB"] = str(tmp_path / "library.db")
        env["BOOKERY_LIBRARY_ROOT"] = str(tmp_path / "library")
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = f"{stale_site}{os.pathsep}{existing}" if existing else str(stale_site)

        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from bookery.cli import cli; cli(['--version'], prog_name='bookery')",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "bookery, version" in proc.stdout
        assert proc.stderr == ""
