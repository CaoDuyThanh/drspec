"""`deps get`: each caller or callee says which function of the walk it is reached through (`via`), and the chain's end is marked (`top` for a
caller with no caller of its own, `leaf` for a callee with no callee). In memory: one small C++ folder scanned once (KeptDuckDB), the CLI in
process."""

from __future__ import annotations

import json

import duckdb
import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.core import compact_format
from drspec import mcp_server
from drspec.cli.output import render_text, success_response

runner = CliRunner()

CHAIN_CPP = """int leafSet(int v) { return v + 1; }
int midStep(int v) { return leafSet(v); }
int midOther(int v) { return leafSet(v * 2); }
int topEntry(int v) { return midStep(v) + midOther(v); }
int u1(int v) { return leafSet(v + 1); }
int u2(int v) { return leafSet(v + 2); }
int u3(int v) { return leafSet(v + 3); }
int u4(int v) { return leafSet(v + 4); }
int u5(int v) { return leafSet(v + 5); }
int u6(int v) { return leafSet(v + 6); }
int hub(int v) { return u1(v) + u2(v) + u3(v) + u4(v) + u5(v) + u6(v); }
"""


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    from drspec.db import init_schema
    from tests.fakes import KeptDuckDB

    with pytest.MonkeyPatch.context() as patch:
        folder = tmp_path_factory.mktemp("chain")
        KeptDuckDB().install(patch)
        (folder / "_drspec").mkdir()
        (folder / "chain.cpp").write_text(CHAIN_CPP)
        connection = duckdb.connect(str(folder / "_drspec" / "contracts.db"))  # pattern-ok: duckdb-file kept in memory by `KeptDuckDB`
        init_schema(connection)
        connection.close()
        patch.chdir(folder)
        assert runner.invoke(app, ["--json", "scan", ".", "--full", "--code-only"]).exit_code == 0

        def deps(name, direction, depth="3"):
            function_id = next(m["function_id"] for m in json.loads(runner.invoke(app, ["--json", "search", name]).output)["data"]["matches"]
                               if m["function_name"] == name)
            result = runner.invoke(app, ["--json", "deps", "get", function_id, "--direction", direction, "--depth", depth])
            assert result.exit_code == 0, result.output
            return json.loads(result.output)["data"]

        yield deps


def _by_name(entries):
    return {entry["function_name"]: entry for entry in entries}


class TestCallersSayWhichFunctionTheyReachTheTargetThrough:
    def test_the_first_level_is_reached_through_the_target_and_the_top_is_marked(self, chain):
        callers = _by_name(chain("leafSet", "callers")["callers"])
        assert callers["midStep"]["via"] == "leafSet" and callers["midOther"]["via"] == "leafSet"
        assert callers["topEntry"]["via"] == "midOther, midStep"  # both functions of the level below it call it
        assert callers["topEntry"]["top"] is True
        assert callers["midStep"]["top"] is False

    def test_a_caller_through_more_than_five_functions_lists_five_and_the_rest_as_a_count(self, chain):
        hub = _by_name(chain("leafSet", "callers", "3")["callers"])["hub"]  # hub calls u1..u6, each of which calls leafSet
        assert hub["via"] == "u1, u2, u3, u4, u5 +1" and hub["depth"] == 2

    def test_the_flags_are_on_every_entry_so_the_records_keep_one_shape(self, chain):
        for entry in chain("leafSet", "callers")["callers"]:
            assert "top" in entry and isinstance(entry["top"], bool)


class TestCalleesSayWhichFunctionTheyAreReachedFrom:
    def test_a_callee_reached_from_two_functions_lists_both_and_the_leaf_is_marked(self, chain):
        callees = _by_name(chain("topEntry", "callees")["callees"])
        assert callees["midStep"]["via"] == "topEntry" and callees["midOther"]["via"] == "topEntry"
        assert callees["leafSet"]["via"] == "midOther, midStep"
        assert callees["leafSet"]["leaf"] is True and callees["midStep"]["leaf"] is False


class TestTheTextFormShowsTheLines:
    def test_the_text_has_the_via_line_and_the_top_line(self, chain):
        data = chain("leafSet", "callers")
        text = render_text(success_response(data))
        assert "Via: midOther, midStep" in text  # topEntry, reached through both of the depth-1 callers (sorted)
        assert "Top: Yes" in text and "Top: No" not in text  # `Top` only where it is true

    def test_a_depth_one_entry_has_no_via_in_the_text_or_the_compact_form(self, chain):
        data = chain("leafSet", "callers")
        text = render_text(success_response(data))
        depth_one = [entry for entry in data["callers"] if entry["depth"] == 1]
        assert depth_one and all(entry["via"] == "leafSet" for entry in depth_one)  # JSON keeps it on every entry
        assert text.count("Via:") == 2  # only the deeper entries (topEntry and hub, both depth 2) have one
        compact = compact_format.encode(mcp_server._without_first_hop_via(data))
        assert "via=midOther, midStep" in compact and "via=leafSet" not in compact

    def test_json_has_via_top_and_leaf_on_every_entry(self, chain):
        callers = chain("leafSet", "callers")["callers"]
        assert all({"via", "top"} <= set(entry) for entry in callers)
        callees = chain("topEntry", "callees")["callees"]
        assert all({"via", "leaf"} <= set(entry) for entry in callees)
