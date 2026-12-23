"""A C++ receiver that is a call takes the declared return type of the callee: `get().data`, `getp()->data`, `ctx.getResult().data`.
A declaration is enough (the definition may be elsewhere); a reference, a pointer, `const` and `std::shared_ptr` / `std::unique_ptr`
returns are peeled as for variables. An `auto` or a template-parameter return, an overloaded callee and an unknown one stay
unresolved, never guessed. In memory: the scan runs in process on a database kept in memory (no worker, no file of data)."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.core.refs import get_refs
from drspec.db import init_schema

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("kept_duckdb", "cached_cli_command")

COMMON = "struct Result { int data; };\nstruct Other { int data; };\n"


def _project(tmp_path: Path, monkeypatch, files: dict) -> Path:
    """The files, and one scan of them in process (the database is kept in memory by `kept_duckdb`)."""
    monkeypatch.chdir(tmp_path)
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "_drspec").mkdir(exist_ok=True)  # the project database, in memory (`kept_duckdb`), made as `init` makes it
    connection = duckdb.connect(str(tmp_path / "_drspec" / "contracts.db"))
    init_schema(connection)
    connection.close()
    assert runner.invoke(app, ["config", "set", "resolve.infer_by_unique_name", "false"]).exit_code == 0
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    return tmp_path


def _refs(project: Path, symbol: str = "data", **options) -> dict:
    conn = duckdb.connect(str(project / "_drspec" / "contracts.db"), read_only=True)
    try:
        return get_refs(conn, symbol, unresolved="full", **options)
    finally:
        conn.close()


def _outcome(project: Path, **options) -> tuple[set, set]:
    """`({(owner class, function)}` of the resolved accesses, `{function}` of the unresolved ones) for the member `data`."""
    result = _refs(project, **options)
    resolved = {(owner["owner_class"], function["function_name"]) for owner in result["owners"] for file in owner["files"] for function in file["functions"]}
    unresolved = {function["function_name"] for function in result["unresolved"].get("functions", [])}
    return resolved, unresolved


# (case, source, the resolved accesses as (owner, function), the unresolved functions)
RESOLVED = [
    ("a declared free function returns a reference", COMMON + "Result& get();\nvoid g() { get().data = 2; }\n", {("Result", "g")}, set()),
    ("a declared free function returns a pointer", COMMON + "Result* getp();\nvoid h() { getp()->data = 3; }\n", {("Result", "h")}, set()),
    ("a const reference return is peeled", COMMON + "const Result& cget();\nvoid k() { cget().data = 4; }\n", {("Result", "k")}, set()),
    ("a std::shared_ptr return is peeled", "#include <memory>\n" + COMMON + "std::shared_ptr<Result> sp();\nvoid m() { sp()->data = 5; }\n", {("Result", "m")}, set()),
    ("a std::unique_ptr return is peeled", "#include <memory>\n" + COMMON + "std::unique_ptr<Result> up();\nvoid n() { up()->data = 6; }\n", {("Result", "n")}, set()),
    ("a method of this class, declared in the class only", COMMON + "struct Ctx { Result& getResult(); void run(); };\nvoid Ctx::run() { getResult().data = 7; }\n", {("Result", "Ctx::run")}, set()),
    ("a method of a resolvable receiver", COMMON + "struct Ctx { Result& getResult(); };\nvoid use(Ctx& ctx) { ctx.getResult().data = 8; }\n", {("Result", "use")}, set()),
    ("a method defined in the class", COMMON + "struct Ctx2 { Result r; Result& getR() { return r; } void run() { getR().data = 9; } };\n", {("Result", "Ctx2::run")}, set()),
    ("the return of another class is its owner's", COMMON + "Other& get3();\nvoid f2() { get3().data = 10; }\n", {("Other", "f2")}, set()),
    ("overloads that return the same type resolve (declared)", COMMON + "Result& same(int);\nResult& same(double);\nvoid s() { same(1).data = 7; }\n", {("Result", "s")}, set()),
    ("overloads that return the same type resolve (defined)", COMMON + "Result& same2(int a) { static Result r; return r; }\nResult& same2(double d) { static Result r; return r; }\nvoid t() { same2(1).data = 8; }\n", {("Result", "t")}, set()),
]

UNRESOLVED = [
    ("an auto return says nothing of the type", COMMON + "auto get2();\nvoid a() { get2().data = 11; }\n", set(), {"a"}),
    ("a template-parameter return is unknown", COMMON + "template <typename T> T pick();\nvoid b() { pick().data = 12; }\n", set(), {"b"}),
    ("overloads with different return types (declared): the owner is not certain", COMMON + "Other& mixed(int);\nResult& mixed(double);\nvoid c() { mixed(1).data = 13; }\n", set(), {"c"}),
    ("overloads with different return types (defined): the owner is not certain", COMMON + "Other& mixed2(int a) { static Other o; return o; }\nResult& mixed2(double d) { static Result r; return r; }\nvoid d() { mixed2(1).data = 14; }\n", set(), {"d"}),
    ("an unknown callee", COMMON + "void e() { nothere().data = 15; }\n", set(), {"e"}),
    ("an auto parameter stays unresolved", COMMON + "void i(auto& x) { x.result.data = 16; }\n", set(), {"i"}),
]


@pytest.mark.parametrize("case, source, expected, _unknown", RESOLVED, ids=[row[0] for row in RESOLVED])
def test_a_call_receiver_takes_the_declared_return_type(tmp_path, monkeypatch, case, source, expected, _unknown):
    project = _project(tmp_path, monkeypatch, {"src/case.cpp": source})
    resolved, unresolved = _outcome(project)
    assert {pair for pair in resolved if pair in expected} == expected, case
    assert not unresolved & {function for _owner, function in expected}, case


@pytest.mark.parametrize("case, source, _expected, expected_unresolved", UNRESOLVED, ids=[row[0] for row in UNRESOLVED])
def test_an_unknown_return_stays_unresolved_and_is_not_guessed(tmp_path, monkeypatch, case, source, _expected, expected_unresolved):
    project = _project(tmp_path, monkeypatch, {"src/case.cpp": source})
    resolved, unresolved = _outcome(project)
    assert unresolved == expected_unresolved, case
    assert not any(owner == "Result" and function in expected_unresolved for owner, function in resolved), case


def test_the_path_prefix_keeps_the_accesses_of_the_files_under_it_resolved_and_unresolved(tmp_path, monkeypatch):
    project = _project(tmp_path, monkeypatch, {
        "common.h": COMMON,
        "src/a.cpp": '#include "common.h"\nvoid f(Result& r) { r.data = 1; }\nResult& get();\nvoid g() { get().data = 2; }\n',
        "lib/b.cpp": '#include "common.h"\nvoid h(Result& r) { r.data = 3; }\nvoid u() { unk().data = 4; }\n',
    })
    everything = _refs(project)
    under_src = _refs(project, path_prefix="src/")
    under_lib = _refs(project, path_prefix="lib/")

    assert everything["unresolved"]["count"] == 1 and "path_prefix" not in everything
    assert under_src["path_prefix"] == "src/" and under_src["unresolved"]["count"] == 0
    assert under_src["total_accesses"] == 2  # f's `r.data` and g's `get().data`: the functions under src/
    assert {file["file_path"] for owner in under_src["owners"] for file in owner["files"]} == {"src/a.cpp"}
    assert under_lib["path_prefix"] == "lib/" and under_lib["unresolved"]["count"] == 1
    assert {file["file_path"] for owner in under_lib["owners"] for file in owner["files"]} == {"lib/b.cpp"}
    assert [function["function_name"] for function in under_lib["unresolved"]["functions"]] == ["u"]
