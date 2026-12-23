"""The form the CLI prints a result in: compact by default (the shorter of the compact form and the labelled text, as the MCP gives it), `--format`,
`--json`, DRSPEC_FORMAT, the `output.format` setting, the precedence between them, the legend command, the help line and the init instructions.
In memory: the stored setting is replaced by a value, no database, no worker, no process (the CLI runner is in process)."""

from __future__ import annotations

from pathlib import Path

import click
import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli import output as cli_output
from drspec.cli.app import HINT, app
from drspec.core import contract_guidance
from drspec.core.compact_format import legend
from drspec.core.settings import SETTINGS, SettingError, parse_value

pytestmark = pytest.mark.unit

runner = CliRunner()
HELPERS = Path(mcp_server.__file__).resolve().parent / "agents" / "helpers"


def _context(path: list, params: dict = None, root_obj: dict = None) -> click.Context:
    """A Click context for the command `path` (`["deps", "get"]`), its parameters, and the root's object (the global options)."""
    ctx = click.Context(click.Command("drspec"), obj=root_obj or {})
    for name in path:
        ctx = click.Context(click.Command(name), info_name=name, parent=ctx)
    ctx.params.update(params or {})
    return ctx


def _payload() -> dict:
    return {"pattern": "p", "semantic": False, "files_searched": 1, "total_matches": 1, "truncated": False,
            "matches": [{"function_id": "src/a.py::f#abcd1234", "file_path": "src/a.py", "function_name": "f", "status": "PENDING",
                         "possibly_stale": False, "signature": "def f(x):", "start_line": 1, "end_line": 2}]}


@pytest.fixture
def no_setting(monkeypatch):
    """No output.format stored: the default."""
    monkeypatch.setattr(cli_output, "stored_format", lambda: None)
    monkeypatch.delenv("DRSPEC_FORMAT", raising=False)


class TestTheDefault:
    def test_nothing_set_means_compact(self, no_setting):
        with _context(["search"]):
            assert cli_output.chosen_format() == "compact"

    def test_the_stored_setting_is_the_default_when_no_flag_or_environment_is_given(self, monkeypatch):
        monkeypatch.setattr(cli_output, "stored_format", lambda: "text")
        monkeypatch.delenv("DRSPEC_FORMAT", raising=False)
        with _context(["search"]):
            assert cli_output.chosen_format() == "text"

    def test_the_default_setting_is_compact_with_the_three_choices(self):
        setting = SETTINGS["output.format"]
        assert setting.default == "compact" and setting.choices == ("text", "compact", "json")
        with pytest.raises(SettingError, match="must be one of text, compact, json"):
            parse_value(setting, "xml")
        assert parse_value(setting, "TEXT") == "text"


class TestTheFlagsAndTheEnvironment:
    def test_json_is_the_json_document(self, no_setting):
        with _context(["search"]):
            assert cli_output.chosen_format(json_output=True) == "json"

    def test_the_command_flag_is_its_form(self, no_setting):
        with _context(["refs", "get"], {"format": "text"}):
            assert cli_output.chosen_format() == "text"
        with _context(["status"], {"output_format": "json"}):  # (status names its option output_format)
            assert cli_output.chosen_format() == "json"

    def test_the_global_flag_is_its_form(self, no_setting):
        with _context(["search"], root_obj={"format": "text"}):
            assert cli_output.chosen_format() == "text"

    def test_the_environment_variable_is_its_form(self, monkeypatch):
        monkeypatch.setattr(cli_output, "stored_format", lambda: None)
        monkeypatch.setenv("DRSPEC_FORMAT", "json")
        with _context(["search"]):
            assert cli_output.chosen_format() == "json"

    def test_a_flag_beats_the_environment_and_the_setting(self, monkeypatch):
        monkeypatch.setattr(cli_output, "stored_format", lambda: "json")
        monkeypatch.setenv("DRSPEC_FORMAT", "text")
        with _context(["search"], {"format": "compact"}):
            assert cli_output.chosen_format() == "compact"
        with _context(["search"], root_obj={"format": "compact"}):
            assert cli_output.chosen_format() == "compact"

    def test_the_environment_beats_the_setting(self, monkeypatch):
        monkeypatch.setattr(cli_output, "stored_format", lambda: "json")
        monkeypatch.setenv("DRSPEC_FORMAT", "text")
        with _context(["search"]):
            assert cli_output.chosen_format() == "text"

    def test_an_invalid_environment_value_is_an_error_that_lists_the_three(self, monkeypatch):
        monkeypatch.setenv("DRSPEC_FORMAT", "yaml")
        result = runner.invoke(app, ["legend"])
        assert result.exit_code != 0 and "DRSPEC_FORMAT must be text, compact or json" in result.output

    def test_an_invalid_flag_value_is_an_error_that_lists_the_three(self):
        result = runner.invoke(app, ["--format", "xml", "legend"])
        assert result.exit_code != 0 and "must be text, compact or json" in result.output


class TestTheRuleForTheCompactDefault:
    def test_the_compact_answer_is_the_mcp_answer_when_it_is_not_longer_than_the_text(self):
        response = cli_output.success_response(_payload())
        own = "x" * 100000  # a text far longer than the compact form
        with _context(["search"]):
            assert cli_output.compact_or_text(response, own) == mcp_server._render_tool_result(_payload(), "compact", "search")

    def test_the_text_is_kept_when_the_compact_form_is_longer(self):
        response = cli_output.success_response(_payload())
        assert cli_output.compact_or_text(response, "short") == "short"

    def test_a_tool_has_a_compact_form_and_a_cli_only_command_keeps_its_text(self):
        with _context(["deps", "get"]):
            assert cli_output._tool_name() == "deps_get"
        with _context(["deps", "unused"]):
            assert cli_output._tool_name() == "unused"  # (the CLI name of the tool `unused`)
        with _context(["legend"]):
            assert cli_output._tool_name() is None  # (no MCP tool: the command's text)
        with _context(["source", "get"]):
            assert mcp_server._format_of("source_get", "compact") is None  # (the whole text of source_get is never compacted)


class TestTheLegendCommand:
    def test_legend_prints_the_legend_the_mcp_server_sends(self):
        assert runner.invoke(app, ["legend"]).output == legend() + "\n"

    def test_legend_with_json_is_the_document_with_the_text_under_legend(self):
        assert '"legend":' in runner.invoke(app, ["--json", "legend"]).output


class TestTheHelpLine:
    @pytest.mark.parametrize("args", [["--help"], ["search", "--help"], ["legend", "--help"], ["deps", "--help"]])
    def test_the_help_ends_with_the_line(self, args):
        output = runner.invoke(app, args, env={"COLUMNS": "200"}).output
        assert HINT in output


class TestTheInitInstructions:
    def test_the_claude_code_skill_carries_the_pointer_inside_its_markers(self):
        text = contract_guidance.skill_file()
        assert contract_guidance.OUTPUT_POINTER in text
        assert text.index(contract_guidance.OUTPUT_POINTER) > text.index(contract_guidance.BEGIN_MARK)

    def test_the_cli_reference_for_agents_says_how_to_read_the_default_output(self):
        text = (HELPERS / "cli.md").read_text()
        assert "drspec legend" in text and "--format text" in text and "Output Format" in text

    def test_the_mcp_instructions_are_unchanged_by_the_pointer(self):
        assert contract_guidance.OUTPUT_POINTER not in contract_guidance.mcp_instructions()
