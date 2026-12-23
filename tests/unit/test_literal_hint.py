"""A literal `search` that finds nothing, for a pattern that looks like a regex (`A|B|C`, `.*`, `\\s`, an anchor with a bracket), says so in one
line: the note names the regex form and asks whether to run it as one (it does not run it). A literal that matches, a `regex: true`
search and an inverted search get no note. The table, the rule, each mode (CLI and MCP) and the descriptions are checked here. In memory:
one small C++ folder in a kept DuckDB project, scanned once per test."""

from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.core import literal_hint as hint_module
from drspec.core.literal_hint import REGEX_HINTS, add_literal_hint, literal_hint

pytestmark = pytest.mark.unit

runner = CliRunner()
PREFIX = "No literal match for '"
RESCAN = "next_rescan_batch|record_rescan_failure|absent_name"


class TestTheTable:
    def test_it_is_one_small_table_of_three_to_six_entries(self):
        assert 3 <= len(REGEX_HINTS) <= 6

    @pytest.mark.parametrize(
        "pattern, token",
        [("A|B|C", "|"), (".*x", ".*"), ("a\\sb", "\\s"), ("a\\wb", "\\w"), ("a\\db", "\\d"), ("^foo(", "^"), ("bar$[", "$")],
    )
    def test_each_entry_gives_its_hint_with_the_question(self, pattern, token):
        text = literal_hint(pattern, regex=False)
        assert text is not None and text.startswith(f"No literal match for '{pattern}'. '{token}' is ")
        assert text.endswith("(--regex); run again as a regex?")

    def test_the_alternation_hint_is_the_one_of_the_acceptance(self):
        assert literal_hint("A|B|C", regex=False) == (
            "No literal match for 'A|B|C'. '|' is alternation only with regex: true (--regex); run again as a regex?"
        )

    def test_an_anchor_without_a_bracket_is_not_hinted(self):
        assert literal_hint("^foo", regex=False) is None and literal_hint("bar$", regex=False) is None

    def test_a_regex_is_never_hinted(self):
        assert literal_hint("A|B|C", regex=True) is None


class TestTheRule:
    def test_a_pattern_with_no_regex_look_gets_no_hint(self):
        assert literal_hint("next_rescan_batch", regex=False) is None

    def test_a_zero_total_gets_the_hint_and_keeps_an_existing_note(self):
        data = {"pattern": "A|B", "total_matches": 0, "matches": [], "note": "Showing nothing."}
        out = add_literal_hint(data, "A|B", False, False)
        assert out["note"] == "Showing nothing. " + literal_hint("A|B", False)

    def test_each_total_key_of_the_modes_is_read(self):
        for key, value in (("total_matches", 0), ("total_hits", 0), ("count", 0), ("file_count", 0)):
            assert add_literal_hint({"pattern": "A|B", key: value}, "A|B", False, False).get("note", "").startswith(PREFIX)

    def test_a_total_above_zero_is_the_same_object(self):
        data = {"pattern": "a|b", "total_matches": 2, "matches": []}
        assert add_literal_hint(data, "a|b", False, False) is data

    def test_an_inverted_search_is_the_same_object(self):
        data = {"pattern": "A|B", "total_matches": 0}
        assert add_literal_hint(data, "A|B", False, True) is data

    def test_a_regex_with_no_match_is_the_same_object(self):
        data = {"pattern": "A|B", "total_matches": 0}
        assert add_literal_hint(data, "A|B", True, False) is data


@pytest.fixture
def project(kept_project):
    """Two functions with the names the first search looks for, and one whose literal body text holds `a|b`, scanned once."""
    (kept_project / "src").mkdir()
    (kept_project / "src" / "rescan.cpp").write_text(
        "int next_rescan_batch(int v) { return v; }\n"
        "int record_rescan_failure(int v) { return v; }\n"
        'const char* pipe_text() { return "a|b"; }\n'
    )
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    return kept_project


def _cli(*args: str) -> dict:
    result = runner.invoke(app, ["--json", "search", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["data"]


class TestEveryModeOfTheCli:
    def test_the_function_list_says_so_on_one_line(self, project):
        assert _cli(RESCAN)["note"] == hint_module.literal_hint(RESCAN, False)

    def test_lines_says_so(self, project):
        assert _cli("--lines", RESCAN)["note"].startswith(PREFIX)

    def test_count_says_so(self, project):
        data = _cli("--count", RESCAN)
        assert data["count"] == 0 and data["note"].startswith(PREFIX)

    def test_files_with_matches_says_so(self, project):
        data = _cli("--files-with-matches", RESCAN)
        assert data["file_count"] == 0 and data["note"].startswith(PREFIX)

    def test_a_regex_search_with_the_same_bars_gives_no_note(self, project):
        assert "note" not in _cli("-E", RESCAN)

    def test_a_literal_with_a_bar_that_matches_gives_no_note(self, project):
        data = _cli("a|b")
        assert data["total_matches"] == 1 and "note" not in data

    def test_the_text_form_prints_the_note_on_one_line(self, project):
        text = runner.invoke(app, ["search", RESCAN]).output
        assert f"Note: {hint_module.literal_hint(RESCAN, False)}" in text


class TestTheMcpTool:
    def test_each_mode_gives_the_note_in_the_json_and_the_same_answer_as_the_cli(self, project):
        db = project / "_drspec" / "contracts.db"
        for arguments in ({"pattern": RESCAN}, {"pattern": RESCAN, "lines": True}, {"pattern": RESCAN, "count": True}, {"pattern": RESCAN, "files_with_matches": True}):
            data, failed = mcp_server._tool_search(db, arguments)
            assert not failed, data
            assert data["note"].startswith(PREFIX), arguments

    def test_a_literal_match_and_a_regex_get_no_note(self, project):
        db = project / "_drspec" / "contracts.db"
        assert "note" not in mcp_server._tool_search(db, {"pattern": "a|b"})[0]
        assert "note" not in mcp_server._tool_search(db, {"pattern": RESCAN, "regex": True})[0]


class TestTheDescriptions:
    def test_the_source_get_tool_starts_with_the_batch_form(self):
        description = next(tool for tool in mcp_server._TOOLS if tool["name"] == "source_get")["description"]
        assert description.startswith("Read several functions in one call: function_ids [id, ...] (max 10).")

    def test_the_cli_help_says_the_same(self):
        text = " ".join(re.sub(r"[│╭╮╰╯─]+", " ", runner.invoke(app, ["source", "get", "--help"]).output).split())  # (the help's box is taken out)
        assert "Read several functions in one call: function_ids [id, ...] (max 10)." in text
