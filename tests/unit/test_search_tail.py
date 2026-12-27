"""The tail of a line search in the text and compact renderings: the examples of the unscanned files, their hint and the list of unreadable
files are left out (the JSON keeps every key), and one sentence says how many searched files are not in the graph yet. In memory: one
fake answer, rendered in each form; no database, no process."""

from __future__ import annotations

import json

import pytest

from drspec.cli.output import SEARCHED_NOT_IN_GRAPH, output_json, render_text, success_response, text_view
from drspec.core.index_notice import UNSCANNED_HINT
from drspec.mcp_server import _render_tool_result

pytestmark = pytest.mark.unit

SENTENCE = SEARCHED_NOT_IN_GRAPH.format(count=3)
TAIL = {
    "unscanned_files": {"count": 3, "examples": ["gen/a.py", "gen/b.py", "gen/c.py"], "hint": UNSCANNED_HINT},
    "unreadable_files": [{"file_path": "bad.py", "error": "'utf-8' codec can't decode byte 0xff"}],
}


def _answer(**extra):
    data = {
        "pattern": "needle",
        "semantic": False,
        "total_hits": 1,
        "truncated": False,
        "hits": [{"file_path": "a.py", "line": 1, "text": "def needle():", "function_id": "a.py::needle#d9e613a7"}],
    }
    data.update(extra)
    return data


class TestTheTextFormLeavesTheTailOut:
    def test_no_examples_hint_or_unreadable_list_are_printed(self):
        text = render_text(success_response(_answer(**TAIL)))
        for left_out in ("gen/a.py", "gen/c.py", UNSCANNED_HINT, "bad.py", "Unscanned", "Unreadable"):
            assert left_out not in text, left_out
        assert "a.py:1:def needle()" in text  # the hits are still there

    def test_one_sentence_says_how_many_searched_files_are_not_in_the_graph(self):
        text = render_text(success_response(_answer(**TAIL)))
        assert text.count(SENTENCE) == 1


class TestTheCompactFormLeavesTheTailOut:
    def test_the_tail_is_not_encoded_and_the_sentence_is_once(self):
        compact = _render_tool_result(_answer(**TAIL), "compact")
        assert "gen/a.py" not in compact and "bad.py" not in compact and UNSCANNED_HINT not in compact
        assert "unscanned_files" not in compact and "unreadable_files" not in compact
        assert compact.count(SENTENCE) == 1


class TestTheJsonFormKeepsEveryKey:
    def test_mcp_json_keeps_the_tail_and_adds_no_sentence(self):
        data = json.loads(_render_tool_result(_answer(**TAIL), "json"))
        assert data["unscanned_files"] == TAIL["unscanned_files"]
        assert data["unreadable_files"] == TAIL["unreadable_files"]
        assert "note" not in data

    def test_cli_json_keeps_the_tail_and_adds_no_sentence(self, capsys):
        output_json(success_response(_answer(**TAIL)))
        data = json.loads(capsys.readouterr().out)["data"]
        assert data["unscanned_files"] == TAIL["unscanned_files"]
        assert data["unreadable_files"] == TAIL["unreadable_files"]
        assert "note" not in data


class TestNothingToSayMeansNoLine:
    def test_an_answer_without_the_tail_is_returned_as_it_is(self):
        answer = _answer()
        assert text_view(answer) is answer
        assert SENTENCE not in render_text(success_response(answer))

    def test_unreadable_files_alone_give_no_line_and_no_list(self):
        text = render_text(success_response(_answer(unreadable_files=TAIL["unreadable_files"])))
        assert "bad.py" not in text and SENTENCE not in text and "searched file(s)" not in text


INDEX_NOTE = "Index incomplete: 3 of 9 files are not scanned yet; results may be missing. Run 'drspec scan <path>' to scan now."


class TestWhenTheIndexNoteIsShownOnlyItSaysIt:
    BOTH = _answer(note=INDEX_NOTE, index={"pending": 3, "total": 9}, **TAIL)

    def test_the_text_has_the_index_note_and_not_the_sentence(self):
        text = render_text(success_response(self.BOTH))
        assert text.count(INDEX_NOTE) == 1
        assert SENTENCE not in text and "searched file(s)" not in text

    def test_the_compact_form_has_the_index_note_and_not_the_sentence(self):
        compact = _render_tool_result(self.BOTH, "compact")
        assert "note: ~I" in compact  # the compact form writes the index note as the marker `~I`, built from `index`
        assert SENTENCE not in compact and "searched file(s)" not in compact

    def test_the_view_keeps_the_index_note_unchanged(self):
        assert text_view(self.BOTH)["note"] == INDEX_NOTE


class TestTheSentenceJoinsANoteThatIsThere:
    def test_the_note_keeps_its_text_and_the_sentence_follows_it(self):
        view = text_view(_answer(note="Index incomplete: 1 of 9 files are not scanned yet; results may be missing.", **TAIL))
        assert view["note"] == f"Index incomplete: 1 of 9 files are not scanned yet; results may be missing. {SENTENCE}"
