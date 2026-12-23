"""The hint every output ends with names a form that works: `drspec --format text <command>` (the option before the command). The form
is run through the CLI with `legend`, which reads no database."""

from __future__ import annotations

from typer.testing import CliRunner

from drspec.cli.app import HINT, app

runner = CliRunner()


def test_the_hint_names_the_option_before_the_command():
    assert "plain text: drspec --format text <command>" in HINT


def test_the_form_the_hint_shows_runs():
    result = runner.invoke(app, ["--format", "text", "legend"])
    assert result.exit_code == 0, result.output
    assert "No such option" not in result.output


def test_the_option_after_the_command_is_refused_as_before():
    # the form the old hint named: it fails, which is why the hint changed
    result = runner.invoke(app, ["legend", "--format", "text"])
    assert result.exit_code != 0
