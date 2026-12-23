"""Each unresolved access of `refs get` carries a reason from a fixed set (`cpp_resolver.UNRESOLVED_REASONS`), and the counts by reason are in
the unresolved block: one function per reason, scanned in memory (a KeptDuckDB database and a folder of one C++ file, the CLI in process)."""

from __future__ import annotations

import json

import duckdb
import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.core.refs import UNKNOWN_REASON, _by_reason_text
from drspec.mcp_server import _render_tool_result

runner = CliRunner()

REASON_CPP = """struct Result { int data; int inner; };
struct Other { int data; };
Other& mixed(int);
Result& mixed(double);
void a(auto& x) { x.data = 1; }
void b() { mixed(1).data = 2; }
template <class T> void c(T& t) { t.data = 3; }
void d() { ghost.data = 4; }
Result g_result;
void k() { g_result.data = 7; }
void e(Result& r) { r.nothere = 5; }
void f(Result& r) { r.inner.data = 6; }
"""

BY_REASON = (
    "receiver_auto 1, receiver_from_call_unknown 1, receiver_template_dependent 1, receiver_not_local 2, other 1"
)


@pytest.fixture(scope="module")
def reasons(tmp_path_factory):
    from drspec.db import init_schema
    from tests.fakes import KeptDuckDB

    with pytest.MonkeyPatch.context() as patch:
        folder = tmp_path_factory.mktemp("reasons")
        KeptDuckDB().install(patch)
        (folder / "_drspec").mkdir()
        (folder / "repro.cpp").write_text(REASON_CPP)
        connection = duckdb.connect(str(folder / "_drspec" / "contracts.db"))  # pattern-ok: duckdb-file kept in memory by `KeptDuckDB`
        init_schema(connection)
        connection.close()
        patch.chdir(folder)
        assert runner.invoke(app, ["--json", "scan", ".", "--full", "--code-only"]).exit_code == 0
        yield folder


def _data(*args):
    result = runner.invoke(app, ["--json", "refs", "get", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["data"]


def _reason_by_site(unresolved_block):
    return {line["site"]: line["reason"] for function in unresolved_block["functions"] for line in function["lines"]}


class TestEachReasonLandsOnItsAccess:
    def test_each_site_gets_the_reason_of_its_pattern(self, reasons):
        block = _data("data", "--unresolved", "full")["unresolved"]
        assert _reason_by_site(block) == {
            "x.data": "receiver_auto",
            "mixed(1).data": "receiver_from_call_unknown",
            "t.data": "receiver_template_dependent",
            "ghost.data": "receiver_not_local",
            "g_result.data": "receiver_not_local",
            "r.inner.data": "other",
        }

    def test_an_unknown_member_of_a_known_owner_is_member_not_in_owner(self, reasons):
        block = _data("nothere", "--unresolved", "full")["unresolved"]
        assert _reason_by_site(block) == {"r.nothere": "member_not_in_owner"}


class TestTheCountsByReasonAreInEveryForm:
    def test_the_json_block_counts_each_reason_once(self, reasons):
        assert _data("data")["unresolved"]["by_reason"] == BY_REASON

    def test_the_text_form_has_one_by_reason_line(self, reasons):
        text = runner.invoke(app, ["refs", "get", "data"]).output
        assert text.count("By Reason: ") == 1 and f"By Reason: {BY_REASON}" in text

    def test_the_compact_form_has_the_counts(self, reasons):
        compact = _render_tool_result({"unresolved": {"by_reason": BY_REASON, "count": 5}}, "compact")
        assert BY_REASON in compact


class TestAnOlderRowHasNoReason:
    def test_a_row_without_a_reason_is_counted_as_unknown_rescan(self):
        assert _by_reason_text([None, "other", None]) == f"other 1, {UNKNOWN_REASON} 2"

    def test_the_counts_follow_the_order_of_the_reasons(self):
        assert _by_reason_text(["other", "receiver_auto", "receiver_auto"]) == "receiver_auto 2, other 1"
