"""`strings get`: a code site shows its whole statement (up to the `;` or the closing bracket that balances the call it is an argument of), at
most `MAX_STATEMENT_LINES` lines, read from the file as it is now. A file that changed since the scan keeps its one line. The scanner is
checked on plain lists of lines (no database); the drift and the text form go through `strings get` on a kept in-memory project."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.cli.output import render_text, success_response
from drspec.core import strings

pytestmark = pytest.mark.unit

runner = CliRunner()


def _site(lines: list[str], index: int, literal: str = '"', language: str = "cpp") -> str:
    """The statement of the site at `index`, the literal's quote being the first `"` of the line."""
    return strings.statement_source(lines, index, lines[index].index(literal), language)


class TestAMultiLineStatement:
    def test_the_continuation_lines_follow_the_first_line_with_their_common_indent_removed(self):
        lines = ["void f() {", '  setParam("engine/limits/speed",', '      [](Engine& p) -> double& { return p.limits.speed; });', "}"]
        assert _site(lines, 1) == 'setParam("engine/limits/speed",\n[](Engine& p) -> double& { return p.limits.speed; });'

    def test_the_statement_ends_at_the_semicolon_after_its_balancing_bracket(self):
        lines = ['  setParam("k/v",', "      [](int x) { return x; });", "  other();"]
        assert _site(lines, 0) == 'setParam("k/v",\n[](int x) { return x; });'  # the `;` after `)` is part of it; the next statement is not


class TestTheFourLineCut:
    def test_a_statement_longer_than_four_lines_is_cut_and_its_last_line_ends_with_dots(self):
        lines = ['f("k",', "a1,", "a2,", "a3,", "a4,", "a5);"]
        assert _site(lines, 0) == 'f("k",\na1,\na2,\na3, ...'

    def test_a_statement_of_exactly_four_lines_is_not_cut(self):
        lines = ['f("k",', "a1,", "a2,", "a3);", "after();"]
        assert _site(lines, 0) == 'f("k",\na1,\na2,\na3);'


class TestBracketsInsideLiterals:
    def test_a_bracket_inside_a_string_does_not_end_the_statement(self):
        lines = ['setParam("k/v",', '  ") ) ) ",', "  3);"]
        assert _site(lines, 0) == 'setParam("k/v",\n") ) ) ",\n3);'

    def test_an_escaped_quote_inside_a_string_does_not_end_the_string(self):
        lines = ['setParam("k/v",', '  "a \\") ) ",', "  3);"]
        assert _site(lines, 0) == 'setParam("k/v",\n"a \\") ) ",\n3);'

    def test_a_semicolon_inside_brackets_is_not_the_end(self):
        lines = ['setParam("k/v", [](int x) {', "  int y = x; return y;", "  });"]
        assert _site(lines, 0) == 'setParam("k/v", [](int x) {\nint y = x; return y;\n});'


class TestAOneLineStatement:
    def test_a_statement_on_one_line_is_the_site_line_unchanged(self):
        lines = ['  setParam("k/v", 1);', "next();"]
        assert _site(lines, 0) == 'setParam("k/v", 1);'

    def test_a_comment_after_the_call_does_not_extend_it(self):
        lines = ['  setParam("k/v", 1); // a note (with brackets', "next();"]
        assert _site(lines, 0) == 'setParam("k/v", 1); // a note (with brackets'


class TestTheStatementAtTheEndOfTheFile:
    def test_a_statement_that_runs_to_the_end_of_the_file_has_no_dots(self):
        lines = ['setParam("k/v",', "  1,"]
        assert _site(lines, 0) == 'setParam("k/v",\n1,'


CHAIN_YAML = "engine/limits:\n  speed: 4\n"
LOADER = (
    "void loadAll(Engine& e) {\n"
    "  int unused = 0;\n"
    "  (void)unused;\n"
    "  // the speed limit\n"
    '  setParam("engine/limits/speed",\n'
    "      [](Engine& p) -> double& { return p.limits.speed; });\n"
    "}\n"
)


@pytest.fixture
def project(kept_project):
    """A scanned project: the loader (the repro's lines 5 and 6) and the yaml key it sets (kept in memory)."""
    (kept_project / "src").mkdir()
    (kept_project / "config").mkdir()
    (kept_project / "src" / "loader.cpp").write_text(LOADER)
    (kept_project / "config" / "app.yaml").write_text(CHAIN_YAML)
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    return kept_project


def _strings(project, key: str = "engine/limits/speed") -> dict:
    result = runner.invoke(app, ["--json", "strings", "get", key])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["data"]


class TestTheCodeSiteOfTheRepro:
    def test_the_json_source_holds_both_lines_joined_with_a_newline(self, project):
        site = _strings(project)["code_sites"][0]
        assert site["line"] == 5
        assert site["source"] == 'setParam("engine/limits/speed",\n[](Engine& p) -> double& { return p.limits.speed; });'

    def test_the_text_prints_the_continuation_under_source(self, project):
        text = render_text(success_response(_strings(project)))
        lines = text.split("\n")
        index = next(i for i, line in enumerate(lines) if line.strip().startswith('Source: setParam("engine/limits/speed",'))
        assert lines[index + 1].startswith("        ") and "[](Engine& p)" in lines[index + 1]

    def test_the_compact_form_keeps_the_source_in_one_cell(self, project):
        from drspec.mcp_server import _render_tool_result

        compact = _render_tool_result(_strings(project), "compact")
        assert "\\n" in compact and "[](Engine& p)" in compact


class TestAChangedFileKeepsItsOneLine:
    def test_a_file_changed_since_the_scan_shows_its_first_line_only(self, project):
        (project / "src" / "loader.cpp").write_text("// an edit after the scan\n" + LOADER)
        site = _strings(project)["code_sites"][0]
        assert site["source"] == 'setParam("engine/limits/speed",'
        assert site["line"] == 6  # the live line of the literal: the file has a new first line
