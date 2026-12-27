"""The compact form writes no field that is derivable or at its default: a record header names only the fields some record writes, a top-level
field that carries nothing (a false flag, an empty list, a null, a default, a name or file the id spells) is left out, and the echoes of the
caller's own arguments are left out of `deps_get`, `unused` and `refs_get`. The unresolved call text is one line in text and compact. JSON
keeps every key and the raw text. One group per tool, on a kept project (in memory); the answers come through the MCP tool as the server
gives them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from drspec import mcp_server
from drspec.cli.app import app
from drspec.cli.output import render_text, success_response

runner = CliRunner()

UNIQ = "def uniq_alpha(v):\n    return v + 1\n\n\ndef uniq_beta(v):\n    return v + 2\n"
TARGET = "def target(v):\n    return v * 2\n"
CALLERS = "from target import target\n\n" + "".join(f"def caller_{k}(v):\n    return target(v) + {k}\n\n\n" for k in range(3))
EXT = "def ext_target(a, b):\n    return a + b\n"
EXT_USERS = "def run_all(h):\n    total = 0\n" + "".join(f"    total += h.ext_target(\n        {2 * k},\n        {2 * k + 1})\n" for k in range(3)) + "    return total\n"
HOLDER = "class Holder:\n    def __init__(self):\n        self.count = 0\n\n\ndef bump(h):\n    h.count += 1\n    return h.count\n"
DEAD = "def dead_one():\n    return 1\n\n\ndef dead_two():\n    return 2\n"


def _call(db_path: Path, tool: str, arguments: dict) -> str:
    response = mcp_server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {"format": "compact", **arguments}}}, db_path,
    )
    result = response["result"]
    assert result["isError"] is False, result
    return result["content"][0]["text"]


def _json(db_path: Path, tool: str, arguments: dict) -> dict:
    response = mcp_server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {**arguments, "format": "json"}}}, db_path,
    )
    return json.loads(response["result"]["content"][0]["text"])


@pytest.fixture
def project(kept_project):
    for name, text in {"uniq.py": UNIQ, "target.py": TARGET, "callers.py": CALLERS, "ext.py": EXT, "ext_users.py": EXT_USERS,
                        "holder.py": HOLDER, "dead.py": DEAD}.items():
        Path(name).write_text(text)
    assert runner.invoke(app, ["scan", "."]).exit_code == 0
    return kept_project / "_drspec" / "contracts.db"


class TestTheSearchTool:
    def test_the_record_header_names_only_the_fields_the_rows_write(self, project):
        text = _call(project, "search", {"pattern": "uniq_"})
        assert text.startswith("~B")
        assert "# matches function_id file_path signature lines" in text  # not status, possibly_stale, function_name: no row writes them
        assert "  uniq_alpha#" in text and "s=def uniq_alpha(v):" in text

    def test_a_top_level_flag_that_is_off_is_left_out_and_the_pattern_is_kept(self, project):
        text = _call(project, "search", {"pattern": "uniq_"})
        assert "semantic" not in text and "truncated" not in text and "pattern: uniq_" in text

    def test_json_keeps_every_key(self, project):
        data = _json(project, "search", {"pattern": "uniq_"})
        assert data["semantic"] is False and data["truncated"] is False
        assert data["matches"][0]["status"] == "PENDING" and data["matches"][0]["possibly_stale"] is False


class TestTheDepsGetTool:
    def test_the_echoes_of_the_arguments_and_the_empty_list_are_left_out(self, project):
        text = _call(project, "deps_get", {"function_id": "target.py::target", "direction": "callers"})
        assert "depth:" not in text and "direction:" not in text and "callees:" not in text and "callers: []" not in text
        assert "function_id: target.py::target" in text and "lines: 1-2" in text

    def test_the_name_and_the_file_the_id_spells_are_not_written_at_the_top_level(self, project):
        text = _call(project, "deps_get", {"function_id": "target.py::target", "direction": "callers"})
        assert "function_name:" not in text and "file_path:" not in text

    def test_a_nested_record_keeps_its_own_depth(self, project):
        text = _call(project, "deps_get", {"function_id": "target.py::target", "direction": "callers"})
        assert "caller_0#" in text and "d=1" in text  # the callers' depth is their own, not the caller's argument

    def test_the_unresolved_block_keeps_its_counts_and_its_sites_and_drops_its_repeats(self, project):
        text = _call(project, "deps_get", {"function_id": "ext.py::ext_target", "direction": "callers"})
        assert "{ unresolved_callers" in text and "call_sites: 3" in text and "functions: 1" in text
        assert "message" not in text and "name: ext_target" not in text

    def test_the_call_text_is_one_line_in_compact_and_text_and_raw_in_json(self, project):
        compact = _call(project, "deps_get", {"function_id": "ext.py::ext_target", "direction": "callers"})
        assert "call=h.ext_target( 0, 1)" in compact  # one row per site: the call's own lines are one space apart
        text = render_text(success_response({"unresolved_callers": {"call_sites": 1, "functions": 1, "sites": [{"function_id": "a.py::f#1", "file_path": "a.py", "call": "h.ext_target(\n    0,\n    1)", "reason": "x"}]}}))
        assert "h.ext_target( 0, 1)" in text
        data = _json(project, "deps_get", {"function_id": "ext.py::ext_target", "direction": "callers"})
        assert data["unresolved_callers"]["message"].startswith("no resolved callers")
        assert data["unresolved_callers"]["sites"][0]["call"] == "h.ext_target(\n        0,\n        1)"

    def test_json_keeps_every_key_including_the_echoes_and_the_empty_list(self, project):
        data = _json(project, "deps_get", {"function_id": "target.py::target", "direction": "callers"})
        assert data["depth"] == 1 and data["direction"] == "callers" and data["callees"] == [] and data["function_name"] == "target"
        assert data["file_path"] == "target.py" and data["status"] == "PENDING" and data["possibly_stale"] is False


class TestTheRefsGetTool:
    def test_the_default_kind_is_left_out_and_the_counts_are_kept(self, project):
        text = _call(project, "refs_get", {"symbol": "Holder::count"})
        assert "kind:" not in text and "total_accesses: 1" in text

    def test_json_keeps_the_kind(self, project):
        assert _json(project, "refs_get", {"symbol": "Holder::count"})["kind"] == "any"


class TestTheUnusedTool:
    def test_the_limit_and_the_null_path_are_left_out_and_the_header_names_the_id_and_file(self, project):
        text = _call(project, "unused", {"path_prefix": "dead.py"})
        assert "limit:" not in text and "path_filter" not in text
        assert "# functions function_id file_path" in text and "  dead_one#" in text

    def test_json_keeps_the_limit_and_the_path_filter(self, project):
        data = _json(project, "unused", {"path_prefix": "dead.py"})
        assert data["limit"] == 100 and data["path_filter"] == "dead.py"
