"""`source_get`: `--around` (the lines within N of a matching line, merged, with the omitted count between them), the lean text of one function
(the signature when the body starts with it, the default hints and staleness, and the file, name and language the ID spells, left out; the
span is one `lines` line), and the index-incomplete note of the MCP text
(printed on the first answer, then only when the pending count changes). In memory: plain records, no database, no process."""

from __future__ import annotations

import pytest

from drspec import mcp_server
from drspec.core import source_view

pytestmark = pytest.mark.unit


def _record(body_lines, start=10, **extra):
    body = "\n".join(body_lines)
    data = {
        "function_id": "src/a.cpp::f#1", "function_name": "f", "file_path": "src/a.cpp", "language": "cpp",
        "start_line": start, "end_line": start + len(body_lines) - 1, "signature": body_lines[0], "body": body,
        "hints": [], "possibly_stale": False,
    }
    data.update(extra)
    return data


class TestAroundShowsTheWindowsOfMatches:
    BODY = [f"plain {i}" for i in range(1, 11)]  # lines 10-19 of the record

    def test_one_match_shows_its_window_numbered_as_in_the_file(self):
        body = list(self.BODY)
        body[4] = "needle"  # line 14
        view = source_view.shape(_record(body), None, None, ("needle", False, 1))
        assert [item[1] for item in view["items"] if item[0] == "line"] == [13, 14, 15]
        assert view["partial"] is True and view["shown"] == "13-15"

    def test_the_gap_between_two_windows_is_a_marker_with_the_count(self):
        body = ["needle", "a", "b", "c", "d", "e", "f", "g", "needle", "h"]
        view = source_view.shape(_record(body, start=1), None, None, ("needle", False, 1))
        markers = [item[1] for item in view["items"] if item[0] == "marker"]
        assert markers == [source_view.OMITTED.format(count=5)]  # lines 3-7 are left out
        assert [item[1] for item in view["items"] if item[0] == "line"] == [1, 2, 8, 9, 10]

    def test_windows_that_touch_are_merged_with_no_marker(self):
        body = ["needle", "a", "needle", "b", "c", "d"]
        view = source_view.shape(_record(body, start=1), None, None, ("needle", False, 1))
        assert [item[0] for item in view["items"]] == ["line"] * 4  # lines 1-4: the two windows overlap
        assert [item[1] for item in view["items"]] == [1, 2, 3, 4]

    def test_a_regex_is_a_regex_and_a_literal_is_not(self):
        body = ["a.b = 1", "axb = 2"]
        literal = source_view.shape(_record(body, start=1), None, None, ("a.b", False, 0))
        regex = source_view.shape(_record(body, start=1), None, None, ("a.b", True, 0))
        assert [item[1] for item in literal["items"] if item[0] == "line"] == [1]
        assert [item[1] for item in regex["items"] if item[0] == "line"] == [1, 2]

    def test_max_lines_applies_to_the_window_and_keeps_its_marker(self):
        body = [f"hit {i}" if i % 3 == 0 else f"other {i}" for i in range(1, 31)]
        view = source_view.shape(_record(body, start=1), None, 4, ("hit", False, 5))
        assert view["omitted_lines"] > 0
        assert any(item[0] == "marker" for item in view["items"])
        assert sum(1 for item in view["items"] if item[0] == "line") == 4

    def test_no_match_is_an_error_that_gives_the_function_range(self):
        with pytest.raises(source_view.ViewError, match=r"'nothere' is not in f: it is lines 10-19 of src/a.cpp"):
            source_view.shape(_record(self.BODY), None, None, ("nothere", False, 5))


class TestTheLeanText:
    def test_a_one_line_function_drops_the_repeated_signature_and_the_defaults(self):
        lean = source_view.lean_record(_record(["int leafSet(int v) { return v + 1; }"], start=1))
        assert "signature" not in lean and "hints" not in lean and "possibly_stale" not in lean
        assert lean["body"] == "int leafSet(int v) { return v + 1; }"
        # the ID spells the file, the name and the language of a `.cpp`; the span is one line
        assert lean["lines"] == "1-1" and "file_path" not in lean and "function_name" not in lean and "language" not in lean
        assert "language" in source_view.lean_record(_record(["int f();"], start=1, file_path="src/a.h"))  # `.h` is C or C++

    def test_hints_and_staleness_that_are_there_are_kept(self):
        lean = source_view.lean_record(_record(["int f() {", "  return 1;", "}"], start=1, hints=[{"kind": "x"}], possibly_stale=True))
        assert lean["hints"] == [{"kind": "x"}] and lean["possibly_stale"] is True
        assert "signature" not in lean  # the body starts with it: the body shows it

    def test_a_signature_the_body_does_not_start_with_is_kept(self):
        lean = source_view.lean_record(_record(["return 1;"], start=1, signature="int f()"))
        assert lean["signature"] == "int f()"


class TestTheIndexNoteInTheMcpText:
    @pytest.fixture(autouse=True)
    def _fresh_process(self, monkeypatch):
        monkeypatch.setattr(mcp_server, "_source_index_note", mcp_server._IndexNoteShown())

    @staticmethod
    def _answer(pending):
        return _record(["int f() { return 1; }"], start=1,
                       index={"pending": pending, "total": 9}, note=f"Index incomplete: {pending} of 9 files are not scanned yet; results may be missing.")

    def test_first_call_note_then_none_then_note_after_the_count_changed(self):
        first = mcp_server._render_tool_result(self._answer(5), None)
        second = mcp_server._render_tool_result(self._answer(5), None)
        third = mcp_server._render_tool_result(self._answer(4), None)
        assert "Index incomplete: 5 of 9" in first
        assert "Index incomplete" not in second
        assert "Index incomplete: 4 of 9" in third

    def test_the_json_keeps_the_note_and_the_index_on_every_call(self):
        mcp_server._render_tool_result(self._answer(5), None)
        as_json = mcp_server._render_tool_result(self._answer(5), "json")
        assert '"index"' in as_json and "Index incomplete" in as_json
