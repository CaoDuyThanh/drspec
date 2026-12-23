"""Rust: a method call on a receiver whose type comes from a call's return type, a tuple, `Some`/`Ok`, a `for` loop or a closure
parameter; a type that cannot be read stays unresolved; and the unique-name fallback. In-memory: the source is parsed and the index
is built on an in-memory schema (no file, no scan)."""

from __future__ import annotations

import duckdb
import pytest

from drspec.core.rust_resolver import build_rust_index, resolve_rust_calls
from drspec.db import init_schema, insert_artifact
from drspec.parsers.rust_parser import RustParser

FILE = "src/lib.rs"

REPRO = """
pub struct Ctx { n: u32 }
impl Ctx {
    pub fn new() -> Ctx { Ctx { n: 0 } }
    pub fn m_ctor(&mut self) { self.n += 1; }
    pub fn m_fn_return(&mut self) { self.n += 1; }
    pub fn m_tuple(&mut self) { self.n += 1; }
    pub fn m_closure(&mut self) { self.n += 1; }
    pub fn m_option(&mut self) { self.n += 1; }
    pub fn m_param(&mut self) { self.n += 1; }
    pub fn m_for(&mut self) { self.n += 1; }
    pub fn update(f: impl FnOnce(&mut Ctx)) { f(&mut Ctx::new()) }
}
pub fn make() -> (Ctx, u32) { (Ctx::new(), 1) }
pub fn make_one() -> Ctx { Ctx::new() }
pub fn maybe() -> Option<Ctx> { Some(Ctx::new()) }
pub fn many() -> Vec<Ctx> { vec![Ctx::new()] }
pub fn ctor() { let mut c = Ctx::new(); c.m_ctor(); }
pub fn fn_return() { let mut c = make_one(); c.m_fn_return(); }
pub fn tuple() { let (mut c, _x) = make(); c.m_tuple(); }
pub fn closure() { Ctx::update(|c| c.m_closure()); }
pub fn option() { if let Some(mut c) = maybe() { c.m_option(); } }
pub fn param(c: &mut Ctx) { c.m_param(); }
pub fn for_loop() { for mut c in many() { c.m_for(); } }
"""


def _project(source: str, infer: bool = False):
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
    index.infer_by_name = infer
    connection.close()
    return parsed, ids, index


def _edges(source: str, infer: bool = False):
    """`{caller: {callee: confidence}}` and `{caller: {call text: reason}}` for every function of the source."""
    parsed, ids, index = _project(source, infer)
    names = {function_id: qualified for qualified, function_id in ids.items()}
    edges, unresolved = {}, {}
    for func in parsed.functions:
        outcome = resolve_rust_calls(ids[func.qualified_name], FILE, func.calls, func.declared_param_types, index)
        edges[func.qualified_name] = {names[r.callee_id]: r.confidence for r in outcome.resolved}
        unresolved[func.qualified_name] = outcome.unresolved
    return edges, unresolved


class TestTheRepro:
    def test_each_method_has_exactly_one_caller(self):
        edges, _ = _edges(REPRO)
        callers = {}
        for caller, callees in edges.items():
            for callee in callees:
                callers.setdefault(callee, set()).add(caller)
        for method, caller in [
            ("Ctx::m_ctor", "ctor"), ("Ctx::m_fn_return", "fn_return"), ("Ctx::m_tuple", "tuple"), ("Ctx::m_closure", "closure"),
            ("Ctx::m_option", "option"), ("Ctx::m_param", "param"), ("Ctx::m_for", "for_loop"),
        ]:
            assert callers.get(method) == {caller}, method


class TestEachFormTypesTheReceiver:
    def test_a_let_from_a_callee_return_type(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn make() -> Ctx { Ctx { n: 1 } }
        pub fn caller() { let mut c = make(); c.go(); }
        """
        edges, _ = _edges(source)
        assert edges["caller"]["Ctx::go"] == "INFERRED"

    def test_a_let_from_an_associated_function_returning_self(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx {
            pub fn build() -> Self { Ctx { n: 1 } }
            pub fn go(&mut self) {}
        }
        pub fn caller() { let mut c = Ctx::build(); c.go(); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" in edges["caller"]

    def test_a_tuple_pattern_against_a_declared_tuple_return(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} pub fn stop(&self) {} }
        pub fn pair() -> (Ctx, u32) { (Ctx { n: 1 }, 2) }
        pub fn caller() { let (mut c, _x) = pair(); c.go(); }
        pub fn second() { let (_a, mut d) = pair(); d.stop(); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" in edges["caller"]
        assert "Ctx::stop" not in edges["second"]  # the second item is a u32: not a Ctx

    def test_some_in_if_let_while_let_match_and_let_else(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn a(&mut self) {} pub fn b(&mut self) {} pub fn c(&mut self) {} pub fn d(&mut self) {} }
        pub fn maybe() -> Option<Ctx> { None }
        pub fn if_let() { if let Some(mut x) = maybe() { x.a(); } }
        pub fn while_let() { while let Some(mut x) = maybe() { x.b(); } }
        pub fn matched() { match maybe() { Some(mut x) => x.c(), None => {} } }
        pub fn let_else() { let Some(mut x) = maybe() else { return; }; x.d(); }
        """
        edges, _ = _edges(source)
        assert "Ctx::a" in edges["if_let"]
        assert "Ctx::b" in edges["while_let"]
        assert "Ctx::c" in edges["matched"]
        assert "Ctx::d" in edges["let_else"]

    def test_ok_in_if_let_against_a_result(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn load() -> Result<Ctx, String> { Err(String::new()) }
        pub fn caller() { if let Ok(mut c) = load() { c.go(); } }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" in edges["caller"]

    def test_a_for_loop_over_a_declared_vec_parameter_and_a_returned_vec(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn many() -> Vec<Ctx> { Vec::new() }
        pub fn maybe() -> Option<Ctx> { None }
        pub fn over_param(items: &[Ctx]) { for mut c in items { c.go(); } }
        pub fn over_array(items: [Ctx; 2]) { for mut c in items { c.go(); } }
        pub fn over_return() { for mut c in many() { c.go(); } }
        pub fn over_option() { for mut c in maybe() { c.go(); } }
        """
        edges, _ = _edges(source)
        for caller in ("over_param", "over_array", "over_return", "over_option"):
            assert "Ctx::go" in edges[caller], caller

    def test_a_closure_parameter_typed_by_the_callees_fn_bound(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn run<F: Fn(Ctx)>(f: F) {}
        pub fn with_bound() { run(|c| c.go()); }
        pub fn with_impl(f: impl FnOnce(&mut Ctx)) {}
        pub fn with_impl_call() { with_impl(|c| c.go()); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" in edges["with_bound"]
        assert "Ctx::go" in edges["with_impl_call"]


class TestWhatCannotBeReadStaysUnresolved:
    def test_a_generic_return_type_is_not_guessed(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn id<T: Clone>(x: T) -> T { x }
        pub fn caller(c: Ctx) { let mut d = id(c); d.go(); }
        """
        edges, unresolved = _edges(source)
        assert "Ctx::go" not in edges["caller"]
        assert "d.go()" in unresolved["caller"]

    def test_a_tuple_item_of_a_generic_type_is_not_guessed(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn pair<T>() -> (T, u32) { unimplemented!() }
        pub fn caller() { let (mut c, _x) = pair::<Ctx>(); c.go(); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" not in edges["caller"]

    def test_an_unknown_callee_gives_no_type(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn caller() { let mut c = missing(); c.go(); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" not in edges["caller"]

    def test_a_some_of_an_unknown_inner_type_is_not_guessed(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn maybe<T>() -> Option<T> { None }
        pub fn caller() { if let Some(mut c) = maybe::<Ctx>() { c.go(); } }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" not in edges["caller"]

    def test_a_for_loop_over_a_map_is_not_guessed(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn table() -> HashMap<String, Ctx> { HashMap::new() }
        pub fn caller() { for mut c in table() { c.go(); } }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" not in edges["caller"]

    def test_a_closure_parameter_without_a_fn_bound_is_not_guessed(self):
        source = """
        pub struct Ctx { n: u32 }
        impl Ctx { pub fn go(&mut self) {} }
        pub fn run<F>(f: F) {}
        pub fn caller() { run(|c| c.go()); }
        """
        edges, _ = _edges(source)
        assert "Ctx::go" not in edges["caller"]


class TestTheUniqueNameFallback:
    SOURCE = """
    pub struct Only { n: u32 }
    impl Only {
        pub fn solo(&mut self) {}
        pub fn len(&self) -> usize { 0 }
    }
    pub fn caller() { let c = external_thing(); c.solo(); }
    pub fn counted() { let c = external_thing(); c.len(); }
    """

    def test_one_method_of_that_name_gets_an_inferred_edge_when_the_setting_is_on(self):
        edges, _ = _edges(self.SOURCE, infer=True)
        assert edges["caller"]["Only::solo"] == "INFERRED"

    def test_nothing_is_inferred_when_the_setting_is_off(self):
        edges, unresolved = _edges(self.SOURCE, infer=False)
        assert "Only::solo" not in edges["caller"]
        assert unresolved["caller"]["c.solo()"] == "unknown receiver"

    def test_a_standard_library_name_gets_no_inferred_edge(self):
        edges, _ = _edges(self.SOURCE, infer=True)
        assert "Only::len" not in edges["counted"]

    def test_two_methods_of_that_name_get_no_edge(self):
        source = """
        pub struct A { n: u32 }
        impl A { pub fn shared(&mut self) {} }
        pub struct B { n: u32 }
        impl B { pub fn shared(&mut self) {} }
        pub fn caller() { let c = external_thing(); c.shared(); }
        """
        edges, _ = _edges(source, infer=True)
        assert "A::shared" not in edges["caller"] and "B::shared" not in edges["caller"]

    @pytest.mark.parametrize("name", ["new", "push", "get"])
    def test_the_standard_names_are_never_guessed(self, name):
        source = f"""
        pub struct Only {{ n: u32 }}
        impl Only {{ pub fn {name}(&mut self) {{}} }}
        pub fn caller() {{ let c = external_thing(); c.{name}(); }}
        """
        edges, _ = _edges(source, infer=True)
        assert f"Only::{name}" not in edges["caller"]


SHADOWING = """
pub struct A { n: u32 }
pub struct B { n: u32 }
impl A { pub fn go(&mut self) {} pub fn only_a(&mut self) {} }
impl B { pub fn go(&mut self) {} pub fn only_b(&mut self) {} }
pub struct C { n: u32 }
impl C { pub fn solo(&mut self) {} }
pub fn mk_a() -> A { A { n: 1 } }
pub fn mk_b() -> B { B { n: 2 } }
pub fn shadow() { let mut c = mk_a(); c.go(); let mut c = mk_b(); c.go(); }
pub fn branches(flag: bool) {
    if flag { let mut x = mk_a(); x.only_a(); } else { let mut x = mk_b(); x.only_b(); }
}
pub fn same_type_twice() { let mut c = mk_a(); c.go(); let mut c = mk_a(); c.go(); }
pub fn param_then_let(c: &mut A) { c.go(); let mut c = mk_b(); c.go(); }
pub fn no_candidate_defines_it() { let c = mk_a(); let c = mk_b(); c.solo(); }
"""


class TestANameBoundToSeveralTypes:
    def test_a_shadowed_name_gives_an_ambiguous_edge_to_each_type_that_defines_the_method(self):
        edges, _ = _edges(SHADOWING)
        assert edges["shadow"]["A::go"] == "AMBIGUOUS"
        assert edges["shadow"]["B::go"] == "AMBIGUOUS"

    def test_each_branch_reaches_the_method_of_its_own_type(self):
        edges, _ = _edges(SHADOWING)
        assert edges["branches"]["A::only_a"] == "AMBIGUOUS"
        assert edges["branches"]["B::only_b"] == "AMBIGUOUS"
        assert "B::only_a" not in edges["branches"] and "A::only_b" not in edges["branches"]

    def test_a_name_bound_twice_to_the_same_type_is_one_type_as_before(self):
        edges, _ = _edges(SHADOWING)
        assert edges["same_type_twice"]["A::go"] == "INFERRED"

    def test_a_parameter_then_a_let_of_another_type_gives_ambiguous_edges(self):
        edges, _ = _edges(SHADOWING)
        assert edges["param_then_let"]["A::go"] == "AMBIGUOUS"
        assert edges["param_then_let"]["B::go"] == "AMBIGUOUS"

    def test_when_no_candidate_defines_the_method_the_unique_name_fallback_applies(self):
        edges, _ = _edges(SHADOWING, infer=True)
        assert edges["no_candidate_defines_it"]["C::solo"] == "INFERRED"
        edges, unresolved = _edges(SHADOWING, infer=False)
        assert "C::solo" not in edges["no_candidate_defines_it"]
        assert unresolved["no_candidate_defines_it"]["c.solo()"] == "unknown receiver"
