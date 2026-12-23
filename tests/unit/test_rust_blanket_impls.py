"""Rust: a blanket impl, `impl<R: Trait> Other for R`, applies to every type with the bound. A method called through `self` in it is a call
through the bound trait (each implementer's method, and the trait's default method, an AMBIGUOUS edge); a method call on a value of a type
that implements the bound gets the blanket method when the type has no method of that name of its own. A blanket impl without a bound, a
type that implements a different trait, a standard-library name on a type that implements a standard trait, and an unknown receiver get no
edge. In-memory: the source is parsed and the index is built on an in-memory schema (no file, no scan)."""

from __future__ import annotations

import duckdb

from drspec.core.rust_resolver import build_rust_index, resolve_rust_calls
from drspec.db import init_schema, insert_artifact
from drspec.parsers.rust_parser import RustParser

FILE = "src/lib.rs"

REPRO = """
pub trait Rewriter {
    fn parse(&self, cmd: &str) -> i32;
}
pub trait Family {
    fn run(&self, cmd: &str) -> i32;
}
impl<R: Rewriter> Family for R {
    fn run(&self, cmd: &str) -> i32 { self.parse(cmd) }
}
pub struct A;
impl Rewriter for A {
    fn parse(&self, cmd: &str) -> i32 { cmd.len() as i32 }
}
pub struct B;
impl Rewriter for B {
    fn parse(&self, cmd: &str) -> i32 { cmd.len() as i32 + 1 }
}
pub fn entry() -> i32 { A.run("x") + B.run("y") }
"""


def _project(source: str):
    """The parsed functions and their ids, and the Rust index over them (an in-memory schema, no file)."""
    parsed = RustParser().parse(source, FILE)
    connection = duckdb.connect(":memory:")
    init_schema(connection)
    ids = {}
    for func in parsed.functions:
        function_id = f"{FILE}::{func.qualified_name}#00000000"
        ids[func.qualified_name] = function_id
        insert_artifact(
            connection, function_id=function_id, file_path=FILE, function_name=func.name, signature=func.signature,
            body=func.body, code_hash=f"hash-{func.name}", language="rust", start_line=func.start_line, end_line=func.end_line,
            status="PENDING",
        )
    index = build_rust_index(connection, lambda file: parsed.facts, [FILE], None)
    connection.close()
    return parsed, ids, index


def _resolve(source: str) -> dict:
    """`{qualified name: {callee: confidence}}` for the calls of every function, the way graph_sync resolves them."""
    parsed, ids, index = _project(source)
    names = {function_id: qualified for qualified, function_id in ids.items()}
    out = {}
    for func in parsed.functions:
        outcome = resolve_rust_calls(ids[func.qualified_name], FILE, func.calls, func.declared_param_types, index)
        out[func.qualified_name] = {names[r.callee_id]: r.confidence for r in outcome.resolved}
    return out


def _callers(results: dict, callee: str) -> set:
    return {caller for caller, calls in results.items() if callee in calls}


class TestTheRepro:
    def test_a_call_through_self_reaches_each_implementer_and_the_call_on_a_type_reaches_the_blanket_method(self):
        results = _resolve(REPRO)
        assert results["R::<Family>::run"] == {"A::<Rewriter>::parse": "AMBIGUOUS", "B::<Rewriter>::parse": "AMBIGUOUS"}
        assert _callers(results, "A::<Rewriter>::parse") == {"R::<Family>::run"}
        assert _callers(results, "R::<Family>::run") == {"entry"}
        assert results["entry"]["R::<Family>::run"] == "INFERRED"

    def test_only_entry_has_no_caller(self):
        results = _resolve(REPRO)
        listed = {caller for caller in results if not _callers(results, caller)}
        assert listed == {"entry"}


class TestAGenericBoundInAnyForm:
    def test_a_bound_in_a_where_clause_is_a_bound(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R> Family for R where R: Rewriter { fn run(&self) -> i32 { self.parse() } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
""")
        assert results["R::<Family>::run"] == {"A::<Rewriter>::parse": "AMBIGUOUS"}

    def test_several_bounds_use_every_trait_that_has_the_method(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Other { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter + Other> Family for R { fn run(&self) -> i32 { self.parse() } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
impl Other for A { fn parse(&self) -> i32 { 2 } }
""")
        assert results["R::<Family>::run"] == {"A::<Rewriter>::parse": "AMBIGUOUS", "A::<Other>::parse": "AMBIGUOUS"}

    def test_the_default_method_of_the_bound_trait_is_reached(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32 { 0 } }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter> Family for R { fn run(&self) -> i32 { self.parse() } }
pub struct A;
impl Rewriter for A {}
""")
        assert results["R::<Family>::run"] == {"Rewriter::parse": "AMBIGUOUS"}

    def test_no_bound_known_gives_no_edge(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R> Family for R { fn run(&self) -> i32 { self.parse() } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
""")
        assert results["R::<Family>::run"] == {}


class TestAMethodOfABlanketImplOnAType:
    def test_a_known_type_that_implements_the_bound_gets_the_blanket_method(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter> Family for R { fn run(&self) -> i32 { 0 } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
pub fn use_it(a: &A) -> i32 { a.run() }
""")
        assert results["use_it"] == {"R::<Family>::run": "INFERRED"}

    def test_an_inherent_method_of_the_type_wins(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter> Family for R { fn run(&self) -> i32 { 0 } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
impl A { pub fn run(&self) -> i32 { 2 } }
pub fn use_it(a: &A) -> i32 { a.run() }
""")
        assert results["use_it"] == {"A::run": "INFERRED"}


class TestNoNewFalseEdges:
    def test_a_type_that_does_not_implement_the_bound_gets_no_edge(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Other { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter> Family for R { fn run(&self) -> i32 { 0 } }
pub struct C;
impl Other for C { fn parse(&self) -> i32 { 3 } }
pub fn use_it(c: &C) -> i32 { c.run() }
""")
        assert results["use_it"] == {}

    def test_a_standard_library_name_on_a_type_with_a_standard_trait_gets_no_edge(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Other { fn map(&self) -> i32; }
impl<R: Rewriter> Other for R { fn map(&self) -> i32 { 0 } }
pub struct A;
impl Rewriter for A { fn parse(&self) -> i32 { 1 } }
impl Iterator for A {
    type Item = i32;
    fn next(&mut self) -> Option<i32> { None }
}
pub fn use_it(a: &A) -> i32 { a.map() }
""")
        assert results["use_it"] == {}

    def test_an_unknown_receiver_gets_no_edge(self):
        results = _resolve("""
pub trait Rewriter { fn parse(&self) -> i32; }
pub trait Family { fn run(&self) -> i32; }
impl<R: Rewriter> Family for R { fn run(&self) -> i32 { 0 } }
pub fn use_it(x: Unknown) -> i32 { x.run() }
""")
        assert results["use_it"] == {}

    def test_a_blanket_impl_without_a_bound_gives_no_edge_on_a_known_type(self):
        results = _resolve("""
pub trait Family { fn run(&self) -> i32; }
impl<R> Family for R { fn run(&self) -> i32 { 0 } }
pub struct A;
pub fn use_it(a: &A) -> i32 { a.run() }
""")
        assert results["use_it"] == {}
