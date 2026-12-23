"""The part of a function's source that `source_get` answers for a range, a cap, the signature only, or several ids, and the compact form:
the arithmetic and the text, on synthetic functions (no database, no process)."""

from __future__ import annotations

import json

import pytest

from drspec.core import source_view as sv

pytestmark = pytest.mark.unit


def _function(body_lines: int, start: int = 6, name: str = "bigFunction", function_id: str = "src/engine.cpp::Engine::bigFunction#d9e613a7") -> dict:
    """A function of `body_lines` lines, the first at file line `start`."""
    body = "\n".join(f"  step{index}();" if 0 < index < body_lines - 1 else ("int f() {" if index == 0 else "}") for index in range(body_lines))
    return {
        "function_id": function_id, "file_path": "src/engine.cpp", "function_name": name, "language": "cpp",
        "start_line": start, "end_line": start + body_lines - 1, "signature": "int f() {", "body": body, "hints": [],
    }


class TestParseLines:
    def test_a_range_and_one_line(self):
        assert sv.parse_lines("40-80") == (40, 80)
        assert sv.parse_lines(" 40 - 80 ") == (40, 80)
        assert sv.parse_lines("40") == (40, 40)

    @pytest.mark.parametrize("text", ["abc", "40-", "-80", "9-3", "0-2", ""])
    def test_what_is_not_a_range_is_an_error(self, text):
        with pytest.raises(sv.ViewError):
            sv.parse_lines(text)


class TestShape:
    def test_a_range_keeps_the_file_numbers(self):
        view = sv.shape(_function(154), (40, 42), None)
        assert [item[1:] for item in view["items"]] == [(40, "  step34();"), (41, "  step35();"), (42, "  step36();")]
        assert view["partial"] is True and view["shown"] == "40-42" and view["total_lines"] == 154 and view["omitted_lines"] == 0

    def test_a_range_outside_the_function_names_its_valid_range(self):
        with pytest.raises(sv.ViewError) as error:
            sv.shape(_function(154), (200, 210), None)
        assert "lines 200-210" in str(error.value) and "lines 6-159" in str(error.value)

    @pytest.mark.parametrize("cap, head, tail", [(60, 30, 30), (9, 5, 4), (1, 1, 0), (2, 1, 1)])
    def test_a_cap_keeps_the_first_ceiling_and_the_last_floor_with_one_marker(self, cap, head, tail):
        view = sv.shape(_function(154), None, cap)
        kinds = [item[0] for item in view["items"]]
        assert kinds.count("marker") == 1 and kinds.index("marker") == head
        assert len(view["items"]) == head + 1 + tail
        assert view["omitted_lines"] == 154 - head - tail
        assert view["items"][head - 1][1] == 6 + head - 1
        if tail:
            assert view["items"][-1][1] == 159

    def test_the_marker_says_how_many_lines_and_how_to_read_them(self):
        view = sv.shape(_function(154), None, 42)
        assert [item[1] for item in view["items"] if item[0] == "marker"] == ["... 112 lines omitted (use --lines to read them) ..."]

    @pytest.mark.parametrize("cap", [25, 30])
    def test_a_body_of_the_cap_or_fewer_lines_is_whole_with_no_marker(self, cap):
        view = sv.shape(_function(25), None, cap)
        assert view["partial"] is False and view["omitted_lines"] == 0
        assert all(item[0] == "line" for item in view["items"]) and len(view["items"]) == 25

    def test_a_range_of_a_body_within_a_cap_is_not_cut(self):
        view = sv.shape(_function(154), (40, 45), 10)
        assert view["omitted_lines"] == 0 and len(view["items"]) == 6


class TestTheAnswerForms:
    def test_one_function_with_no_option_is_its_whole_text_unnumbered(self):
        answer = sv.Answer(entries=[_function(3)])
        assert answer.text() == "src/engine.cpp::Engine::bigFunction#d9e613a7\nName: bigFunction  Language: cpp  Lines: 6-8\nint f() {\n  step1();\n}"

    def test_a_range_text_says_the_range_and_the_total_on_one_line(self):
        answer = sv.Answer(entries=[_function(154)], lines=(40, 41))
        lines = answer.text().split("\n")
        assert lines[1] == "Lines 40-41 of 154 (the function is lines 6-159)"
        assert lines[2:] == ["40  " + "  step34();", "41  " + "  step35();"]

    def test_the_signature_only_is_the_header_block_and_no_body(self):
        text = sv.Answer(entries=[_function(154)], signature_only=True).text()
        assert "Signature: int f() {" in text and "Start Line: 6" in text and "End Line: 159" in text
        assert "step" not in text

    def test_the_payload_keeps_the_keys_and_adds_the_view_keys(self):
        payload = sv.Answer(entries=[_function(154)], max_lines=10).payload()
        assert set(payload) >= {"function_id", "body", "signature", "hints", "lines", "total_lines", "omitted_lines"}
        assert payload["total_lines"] == 154 and payload["omitted_lines"] == 144
        assert "... 144 lines omitted (use --lines to read them) ..." in payload["body"]

    def test_the_payload_of_one_id_has_the_view_keys_even_without_options(self):
        payload = sv.Answer(entries=[_function(3)], many=False).payload()
        assert payload["lines"] == "6-8" and payload["total_lines"] == 3 and payload["omitted_lines"] == 0

    def test_several_ids_are_a_list_in_the_given_order_with_an_error_entry(self):
        good = _function(3)
        other = _function(4, start=20, name="other", function_id="src/other.cpp::other#11111111")
        answer = sv.Answer(entries=[good, {"function_id": "src/x.cpp::nope#00000000", "error": "No function exists", "code": "not_found"}, other], many=True)
        functions = answer.payload()["functions"]
        assert [entry["function_id"] for entry in functions] == [good["function_id"], "src/x.cpp::nope#00000000", other["function_id"]]
        assert functions[1]["error"] == "No function exists"

    def test_the_compact_form_has_one_record_per_function_and_a_count_for_its_body(self):
        text = sv.Answer(entries=[_function(154)]).compact()
        lines = text.split("\n")
        assert lines[0] == sv.COMPACT_MARK
        record = lines[1].split("\t")
        assert record[0] == "@src/engine.cpp::Engine::bigFunction#d9e613a7" and "name=bigFunction" in record and "lines=6-159" in record
        assert "body=154" in record and "hints=none" in record
        assert len(lines) == 2 + 154

    def test_the_compact_form_of_a_cap_numbers_the_lines_and_writes_the_marker(self):
        lines = sv.Answer(entries=[_function(154)], max_lines=4).compact().split("\n")
        record = lines[1].split("\t")
        assert "shown=6-7, 158-159" in record and "omitted=150" in record and "body=5" in record
        assert lines[2:] == ["6 int f() {", "7   step1();", "... 150 lines omitted (use --lines to read them) ...", "158   step152();", "159 }"]

    def test_the_compact_record_count_reads_back_the_body_exactly(self):
        """A body whose lines look like records (an `@decorator`, a line that starts with a digit) reads back by its count."""
        tricky = _function(4)
        tricky["body"] = "int f() {\n@property\n~S\n12 apples\n}"
        lines = sv.Answer(entries=[tricky]).compact().split("\n")
        record = lines[1].split("\t")
        count = int(next(field for field in record if field.startswith("body=")).split("=")[1])
        assert lines[2 : 2 + count] == tricky["body"].split("\n")

    def test_the_compact_form_of_several_ids_has_an_error_record_for_the_one_that_failed(self):
        text = sv.Answer(entries=[_function(3), {"function_id": "src/x.cpp::nope#00000000", "error": "No function exists", "code": "not_found"}], many=True).compact()
        assert text.split("\n")[-1] == "@src/x.cpp::nope#00000000\terror=No function exists"
        assert json.dumps(text)  # (a plain string)


class TestTheDefaultCap:
    """The MCP default cap (`DEFAULT_MAX_LINES`, `full` lifts it): its marker names the ways to read the lines left out, an explicit cap keeps
    its own marker, and a body within the cap is whole. Synthetic functions, no database."""

    def test_the_two_markers_are_one_function_with_two_texts(self):
        assert sv.omitted_marker(92, "default") == '... 92 lines omitted (use around="<text>" context=N, lines="a-b", or full=true) ...'
        assert sv.omitted_marker(3) == "... 3 lines omitted (use --lines to read them) ..."

    def test_a_body_of_sixty_lines_is_whole_and_sixty_one_is_capped_with_the_default_marker(self):
        assert sv.shape(_function(60), None, sv.DEFAULT_MAX_LINES, cap="default")["partial"] is False
        view = sv.shape(_function(61), None, sv.DEFAULT_MAX_LINES, cap="default")
        assert [item[1] for item in view["items"] if item[0] == "marker"] == [sv.omitted_marker(1, "default")]
        assert view["shown"] == "6-35, 37-66" and view["omitted_lines"] == 1

    def test_a_long_body_keeps_its_first_and_last_thirty_lines_numbered_as_in_the_file(self):
        view = sv.shape(_function(152), None, sv.DEFAULT_MAX_LINES, cap="default")
        assert view["shown"] == "6-35, 128-157" and view["omitted_lines"] == 92
        assert view["items"][30] == ("marker", sv.omitted_marker(92, "default"))
        assert view["items"][31][1] == 128 and view["items"][-1][1] == 157

    def test_an_answer_is_whole_only_when_no_part_is_asked_and_the_body_is_within_the_default_cap(self):
        assert sv.Answer(entries=[_function(20)], max_lines=sv.DEFAULT_MAX_LINES, cap="default").is_whole() is True
        assert sv.Answer(entries=[_function(152)], max_lines=sv.DEFAULT_MAX_LINES, cap="default").is_whole() is False
        assert sv.Answer(entries=[_function(20)], max_lines=60).is_whole() is False  # an explicit cap keeps its own answer shape
        assert sv.Answer(entries=[_function(20)]).is_whole() is True
        assert sv.Answer(entries=[_function(20)], lines=(7, 8)).is_whole() is False
        assert sv.Answer(entries=[_function(20), _function(20, name="other")], many=True).is_whole() is False

    def test_the_capped_text_says_the_header_and_the_marker(self):
        text = sv.Answer(entries=[_function(152)], max_lines=sv.DEFAULT_MAX_LINES, cap="default").text()
        lines = text.split("\n")
        assert lines[1] == "Lines 6-35, 128-157 of 152 (the function is lines 6-157)"
        assert lines[32] == sv.omitted_marker(92, "default") and len(lines) == 2 + 30 + 1 + 30

    def test_the_capped_compact_form_has_the_shown_and_omitted_fields_and_the_marker(self):
        text = sv.Answer(entries=[_function(152)], max_lines=sv.DEFAULT_MAX_LINES, cap="default").compact()
        record = text.split("\n")[1].split("\t")
        assert "shown=6-35, 128-157" in record and "omitted=92" in record and "body=61" in record
        assert sv.omitted_marker(92, "default") in text.split("\n")

    def test_the_payload_keeps_the_head_and_tail_as_the_body(self):
        data = sv.Answer(entries=[_function(152)], max_lines=sv.DEFAULT_MAX_LINES, cap="default").payload()
        assert data["lines"] == "6-35, 128-157" and data["total_lines"] == 152 and data["omitted_lines"] == 92
        assert sv.omitted_marker(92, "default") in data["body"].split("\n")

    def test_an_explicit_cap_keeps_the_old_marker(self):
        text = sv.Answer(entries=[_function(152)], max_lines=60).text()
        assert sv.omitted_marker(92) in text.split("\n") and "around=" not in text


class TestTheFullAndAroundCaps:
    """`full` (MCP): the head of FULL_MAX_LINES lines, then one marker that names the next range for `lines`. `around` (MCP) without
    max_lines: its windows cut at AROUND_MAX_LINES lines in all, the marker naming max_lines. Each marker is `omitted_marker` of its kind.
    Body line i is file line start + i (the function here starts at line 6)."""

    def test_full_keeps_the_head_and_names_the_next_hundred_lines(self):
        view = sv.shape(_function(450), None, sv.FULL_MAX_LINES, cap="full")
        assert [item[1] for item in view["items"] if item[0] == "line"] == list(range(6, 206))
        assert view["items"][-1] == ("marker", '... 250 more lines (full stops at 200; use lines="206-305" or around="<text>" context=N) ...')
        assert view["shown"] == "6-205" and view["omitted_lines"] == 250 and view["partial"] is True

    def test_full_names_the_rest_when_it_is_shorter_than_a_hundred_lines(self):
        view = sv.shape(_function(230), None, sv.FULL_MAX_LINES, cap="full")
        assert view["items"][-1] == ("marker", '... 30 more lines (full stops at 200; use lines="206-235" or around="<text>" context=N) ...')

    def test_a_body_of_200_lines_is_whole_and_201_is_cut(self):
        assert sv.shape(_function(200), None, sv.FULL_MAX_LINES, cap="full")["partial"] is False
        view = sv.shape(_function(201), None, sv.FULL_MAX_LINES, cap="full")
        assert view["items"][-1][0] == "marker" and view["omitted_lines"] == 1

    def test_the_full_text_says_the_shown_range_and_ends_with_the_marker(self):
        text = sv.Answer(entries=[_function(450)], max_lines=sv.FULL_MAX_LINES, cap="full").text()
        lines = text.split("\n")
        assert lines[1] == "Lines 6-205 of 450 (the function is lines 6-455)"
        assert lines[-1] == '... 250 more lines (full stops at 200; use lines="206-305" or around="<text>" context=N) ...'

    def test_around_without_max_lines_is_cut_at_80_lines_in_all_and_names_max_lines(self):
        view = sv.shape(_function(300), None, sv.AROUND_MAX_LINES, ("step", False, 5), cap="around")
        assert [item[1] for item in view["items"] if item[0] == "line"] == list(range(6, 46)) + list(range(266, 306))
        assert view["items"][40] == ("marker", "... 220 lines omitted (raise max_lines, or narrow the pattern) ...")

    def test_an_explicit_range_is_never_capped(self):
        view = sv.shape(_function(450), (10, 400), None)  # no cap: the caller chose the range
        assert view["omitted_lines"] == 0 and sum(1 for item in view["items"] if item[0] == "line") == 391
