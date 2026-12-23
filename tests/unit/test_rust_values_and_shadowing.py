"""Rust: a function used as a value (an argument, a struct field, an element, a `let`, a return value, a `static` element, a path such as
`Self::f` or `module::f`, a `use`d name) gets a reference from the function that uses it; a name the function binds itself (a parameter,
a `let`, a closure, `match`, `if let`, `for`, a const generic) hides the function of that name; and the names that look like a function but
are not one (a string, a field or method name, a macro argument, an enum variant, a struct of the same name) get no edge. In-memory: the
source is parsed and the index is built on an in-memory schema (no file, no scan)."""

from __future__ import annotations

import duckdb

from drspec.core.rust_resolver import build_rust_index, resolve_rust_calls
from drspec.db import init_schema, insert_artifact
from drspec.parsers.rust_parser import RustParser

FILE = "src/lib.rs"

REPRO = """
pub fn outer(x: i32) -> i32 {
    fn helper(y: i32) -> i32 { y + 1 }
    fn second(z: i32) -> i32 { helper(z) * 2 }
    second(x)
}

fn step_a(d: i32) -> i32 { d }
fn step_b(d: i32) -> i32 { d }
fn map_cb(d: i32) -> i32 { d }
fn filter_cb(d: &i32) -> bool { *d > 0 }
fn field_fn(d: i32) -> i32 { d }
fn via_var(d: i32) -> i32 { d }
fn spawn_target() {}

const STEPS: [fn(i32) -> i32; 2] = [step_a, step_b];

pub struct Hooks { pub on_x: fn(i32) -> i32 }

pub fn run(d: i32) -> Vec<i32> {
    let mut out: Vec<i32> = STEPS.iter().map(|f| f(d)).collect();
    out.extend(vec![d].into_iter().map(map_cb).filter(filter_cb));
    let h = Hooks { on_x: field_fn };
    out.push((h.on_x)(d));
    let g = via_var;
    out.push(g(d));
    std::thread::spawn(spawn_target);
    out
}

pub fn shadow_param(step_a: fn(i32) -> i32) -> i32 { step_a(1) }
pub fn text_only() -> &'static str { "step_b map_cb" }
pub fn really_dead(d: i32) -> i32 { d }
pub fn entry() -> (i32, Vec<i32>, i32, &'static str) { (outer(1), run(2), shadow_param(|v| v), text_only()) }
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


def _resolve(source: str) -> dict:  # pattern-ok: local-copy-of-product-code a harness that calls the product resolver, not a copy of it
    """`{qualified name: (calls {callee: confidence}, references {callee: site})}`, the way graph_sync resolves each function."""
    parsed, ids, index = _project(source)
    names = {function_id: qualified for qualified, function_id in ids.items()}
    out = {}
    for func in parsed.functions:
        outcome = resolve_rust_calls(
            ids[func.qualified_name], FILE, func.calls, func.declared_param_types, index,
            symbol_reads=func.symbol_reads, module_containers=func.module_containers,
        )
        calls = {names[r.callee_id]: r.confidence for r in outcome.resolved}
        references = {names[r.callee_id]: r.reference_site for r in outcome.references}
        out[func.qualified_name] = (calls, references)
    return out


def _callers(results: dict, callee: str) -> set:
    return {caller for caller, (calls, references) in results.items() if callee in calls or callee in references}


class TestTheRepro:
    def test_each_function_used_as_a_value_or_nested_has_its_caller(self):
        results = _resolve(REPRO)
        for name in ("map_cb", "filter_cb", "field_fn", "via_var", "spawn_target", "step_a", "step_b"):
            assert _callers(results, name) == {"run"}, name
        assert _callers(results, "outer::helper") == {"outer::second"}

    def test_the_shadowed_parameter_call_gives_no_edge_to_the_module_function(self):
        results = _resolve(REPRO)
        assert results["shadow_param"][0] == {}
        assert _callers(results, "step_a") == {"run"}

    def test_really_dead_stays_listed_and_only_entry_has_no_caller(self):
        results = _resolve(REPRO)
        listed = {caller for caller in results if not _callers(results, caller)}
        assert listed == {"really_dead", "entry"}


class TestAFunctionUsedAsAValue:
    def test_an_argument_to_a_method_and_a_call_are_references(self):
        results = _resolve("""
fn cb(d: i32) -> i32 { d }
fn cmp(a: &i32) -> bool { *a > 0 }
fn use_it(v: Vec<i32>) -> Vec<i32> { v.into_iter().map(cb).filter(cmp).collect() }
""")
        assert _callers(results, "cb") == {"use_it"}
        assert _callers(results, "cmp") == {"use_it"}

    def test_an_element_of_an_array_or_a_tuple_in_a_function_is_a_reference(self):
        results = _resolve("""
fn a() {}
fn b() {}
fn use_it() { let pair = (a, 1); let list = [b]; let _ = (pair, list); }
""")
        assert _callers(results, "a") == {"use_it"}
        assert _callers(results, "b") == {"use_it"}

    def test_a_struct_field_value_is_a_reference(self):
        results = _resolve("""
pub struct Hooks { pub on_x: fn(i32) -> i32 }
fn field_fn(d: i32) -> i32 { d }
pub fn make() -> Hooks { Hooks { on_x: field_fn } }
""")
        assert _callers(results, "field_fn") == {"make"}

    def test_a_let_return_value_cast_and_shorthand_field_are_references(self):
        results = _resolve("""
pub struct H { f: fn(i32) -> i32 }
fn one(d: i32) -> i32 { d }
fn two(d: i32) -> i32 { d }
fn three(d: i32) -> i32 { d }
fn bound() { let g = one; let _ = g; }
fn ret() -> fn(i32) -> i32 { two }
fn cast() -> usize { three as fn(i32) -> i32 as usize }
fn shorthand(f: fn(i32) -> i32) -> H { H { f } }
""")
        assert _callers(results, "one") == {"bound"}
        assert _callers(results, "two") == {"ret"}
        assert _callers(results, "three") == {"cast"}

    def test_a_constant_holding_functions_gives_its_functions_a_reference_from_the_reader(self):
        results = _resolve("""
fn a(d: i32) -> i32 { d }
fn b(d: i32) -> i32 { d }
static TABLE: [fn(i32) -> i32; 2] = [a, b];
fn read_table() -> usize { TABLE.len() }
""")
        assert _callers(results, "a") == {"read_table"}
        assert _callers(results, "b") == {"read_table"}

    def test_a_path_to_a_method_or_a_function_in_a_module_is_a_reference(self):
        results = _resolve("""
pub struct S;
impl S {
    pub fn m(d: i32) -> i32 { d }
    pub fn g() -> fn(i32) -> i32 { Self::m }
}
mod util { pub fn f(d: i32) -> i32 { d } }
pub fn use_it() -> fn(i32) -> i32 { util::f }
""")
        assert _callers(results, "S::m") == {"S::g"}
        assert _callers(results, "util::f") == {"use_it"}

    def test_a_name_imported_with_use_is_a_reference(self):
        results = _resolve("""
mod util { pub fn f(d: i32) -> i32 { d } }
use util::f;
pub fn use_it() -> fn(i32) -> i32 { f }
""")
        assert _callers(results, "util::f") == {"use_it"}


class TestWhatHidesAName:
    def test_a_parameter_hides_a_function_of_the_same_name_as_a_call(self):
        results = _resolve("fn helper() -> i32 { 1 }\npub fn use_it(helper: fn() -> i32) -> i32 { helper() }")
        assert results["use_it"][0] == {}

    def test_a_parameter_hides_a_function_of_the_same_name_as_a_value(self):
        results = _resolve("fn f(d: i32) -> i32 { d }\npub fn use_it(f: fn(i32) -> i32) -> fn(i32) -> i32 { f }")
        assert results["use_it"][1] == {}

    def test_a_let_hides_a_module_function_of_the_same_name(self):
        results = _resolve("fn helper() -> i32 { 1 }\npub fn use_it() -> i32 { let helper = || 2; helper() }")
        assert results["use_it"][0] == {}

    def test_a_let_binds_after_its_value_so_the_value_still_calls_the_function(self):
        # squeez: `let blocks = blocks(lines);` calls the function; the local `blocks` is in reach after the statement only
        results = _resolve("""
fn blocks(lines: &[String]) -> usize { lines.len() }
pub fn ultra(lines: &[String]) -> usize { let blocks = blocks(lines); blocks + 1 }
""")
        assert _callers(results, "blocks") == {"ultra"}

    def test_a_read_before_a_let_of_the_same_name_is_the_function(self):
        results = _resolve("""
fn helper() -> i32 { 1 }
pub fn use_it() -> fn() -> i32 { let before = helper; let helper = 2; before }
""")
        assert _callers(results, "helper") == {"use_it"}

    def test_a_closure_parameter_hides_a_function_of_the_same_name(self):
        results = _resolve("fn f(d: i32) -> i32 { d }\npub fn run(v: Vec<i32>) -> Vec<i32> { v.into_iter().map(|f| f + 1).collect() }")
        assert _callers(results, "f") == set()

    def test_a_match_if_let_and_for_binding_hide_a_function(self):
        results = _resolve("""
fn h() -> i32 { 1 }
pub fn by_match(o: Option<fn() -> i32>) -> i32 { match o { Some(h) => h(), None => 0 } }
pub fn by_if_let(o: Option<fn() -> i32>) -> i32 { if let Some(h) = o { h() } else { 0 } }
pub fn by_for(fs: Vec<fn() -> i32>) -> i32 { let mut t = 0; for h in fs { t += h(); } t }
""")
        assert results["by_match"][0] == {}
        assert results["by_if_let"][0] == {}
        assert results["by_for"][0] == {}

    def test_a_const_generic_of_the_same_name_hides_a_function(self):
        results = _resolve("fn n() -> usize { 1 }\npub fn sized<const n: usize>() -> usize { n }")
        assert _callers(results, "n") == set()


class TestAMethodAndAPatternInScope:
    def test_a_method_is_not_in_scope_by_its_bare_name(self):
        results = _resolve("""
pub struct S;
impl S {
    pub fn normal(&self) -> i32 { 1 }
    pub fn other(&self) -> i32 { let v = normal; 2 }
}
""")
        assert _callers(results, "S::normal") == set()

    def test_a_shorthand_field_pattern_binds_its_name(self):
        results = _resolve("""
pub enum Output { Df { normal: i32 } }
fn normal(o: &Output) -> i32 { 0 }
pub fn read(o: &Output) -> i32 { match o { Output::Df { normal, .. } => normal + 1 } }
""")
        assert _callers(results, "normal") == set()


class TestNamesThatAreNotAFunctionValue:
    def test_a_name_in_a_string_or_a_comment_gives_no_edge(self):
        results = _resolve('fn helper() -> i32 { 1 }\npub fn text() -> &\'static str { "helper and helper()" } // helper')
        assert _callers(results, "helper") == set()

    def test_a_field_or_a_method_name_is_not_the_function(self):
        results = _resolve("""
pub struct H { pub field_fn: i32 }
fn field_fn(d: i32) -> i32 { d }
pub fn read(h: H) -> i32 { h.field_fn }
pub fn call(h: H) -> i32 { h.field_fn() }
""")
        assert _callers(results, "field_fn") == set()

    def test_a_macro_argument_is_not_guessed_as_a_value(self):
        results = _resolve("fn map_cb(d: i32) -> i32 { d }\npub fn run() -> Vec<fn(i32) -> i32> { vec![map_cb] }")
        assert _callers(results, "map_cb") == set()

    def test_an_enum_variant_of_the_same_name_is_not_the_function(self):
        results = _resolve("""
pub enum Kind { step_a }
fn step_a(d: i32) -> i32 { d }
pub fn read() -> Kind { Kind::step_a }
""")
        assert _callers(results, "step_a") == set()

    def test_a_struct_of_the_same_name_is_not_the_function(self):
        results = _resolve("""
pub struct helper;
fn helper(d: i32) -> i32 { d }
pub fn read() -> helper { helper }
""")
        assert _callers(results, "helper") == set()
