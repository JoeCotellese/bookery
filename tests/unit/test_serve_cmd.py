# ABOUTME: Unit tests for the `bookery serve` CLI command.
# ABOUTME: Validates command registration and error handling for missing database.

from unittest.mock import patch

from click.testing import CliRunner

from bookery.cli import cli


class TestServeCommand:
    def test_serve_registered_in_cli(self):
        runner = CliRunner()
        result = runner.invoke(cli, ["--help"])
        assert "serve" in result.output

    def test_serve_missing_db_shows_error(self, tmp_path):
        runner = CliRunner()
        missing_db = tmp_path / "nonexistent.db"
        result = runner.invoke(cli, ["serve", "--db", str(missing_db)])
        assert result.exit_code != 0
        assert "No library found" in result.output

    def test_serve_passes_the_db_path_instead_of_a_shared_catalog(self, tmp_path):
        db_path = tmp_path / "library.db"
        db_path.touch()
        with (
            patch("bookery.cli.commands.serve_cmd.build_active_providers", return_value={}),
            patch("bookery.cli.commands.serve_cmd.create_app") as create_app,
        ):
            result = CliRunner().invoke(cli, ["serve", "--db", str(db_path)])
        assert result.exit_code == 0, result.output
        create_app.assert_called_once_with(db_path, providers={})
