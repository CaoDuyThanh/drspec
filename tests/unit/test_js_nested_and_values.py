"""JavaScript and TypeScript: a nested function called by name, a function used as a value, and the names that hide them. In-memory:
each snippet is parsed and resolved the way graph_sync resolves it (the file's lexical scope, its top-level functions, its arrays and
objects, its imports), with no scan, no worker and no database."""

from __future__ import annotations

from types import SimpleNamespace

from drspec.core.js_resolver import JsFileFacts, JsIndex, resolve_js_calls, resolve_js_values
from drspec.core.python_scope import FileScopes
from drspec.parsers.javascript_parser import JavaScriptParser

REPRO = """
function outer(x) {
  function helper(y) { return y + 1; }
  function second(z) { return helper(z) * 2; }
  const arrow = (q) => q;
  return second(x) + arrow(1);
}

function stepA(d) { return d; }
function stepB(d) { return d; }
function stepC(d) { return d; }
function mapCb(d) { return d; }
function sortCb(a, b) { return a - b; }
function prop(d) { return d; }
function viaVar(d) { return d; }

const STEPS = [stepA, stepB];
const TABLE = { c: stepC, p: prop };

function run(d) {
  const out = STEPS.map((f) => f(d));
  out.push(TABLE.c(d));
  out.push([d].map(mapCb));
  out.push([d, 1].sort(sortCb));
  const g = viaVar;
  out.push(g(d));
  return out;
}

function shadowParam(stepA) { return stepA(1); }
function textOnly() { return "stepB mapCb"; }
function reallyDead(d) { return d; }
function entry() { return [outer(1), run(2), shadowParam((v) => v), textOnly()]; }
module.exports = { entry };
"""


def _resolve(sources: dict) -> dict:  # pattern-ok: local-copy-of-product-code a harness that calls the product resolver, not a copy of it
    """`{"file::qualified name": (calls {callee: confidence}, references {callee: site})}` for every function of every source, where
    a callee is `"file::qualified name"` too."""
    index = JsIndex(known_files=set(sources))
    per_file: dict = {}
    for file, source in sources.items():
        dialect = "typescript" if file.endswith((".ts", ".tsx")) else "javascript"
        parsed = JavaScriptParser(dialect=dialect).parse(source, file)
        index.facts[file] = JsFileFacts.from_dict(parsed.facts)
        funcs = []
        for func in parsed.functions:
            function_id = f"{file}::{func.qualified_name}#0"
            index.by_qualified.setdefault((file, func.qualified_name), []).append(function_id)
            funcs.append(SimpleNamespace(
                function_id=function_id, qualified_name=func.qualified_name, name=func.name, parent=func.parent,
                is_method=func.is_method, local_names=func.local_names, symbol_reads=func.symbol_reads, calls=func.calls,
                module_containers=func.module_containers, declared_param_types=func.declared_param_types,
            ))
        per_file[file] = funcs
    out = {}
    for file, funcs in per_file.items():
        scopes = FileScopes(funcs)
        for func in funcs:
            lexical, shadowed = scopes.lexical(func)
            resolved = resolve_js_calls(
                func.function_id, file, func.calls, func.declared_param_types, index,
                caller_class=func.parent if func.is_method else None, lexical=lexical, shadowed=shadowed,
            )
            values = resolve_js_values(file, func.symbol_reads, func.module_containers, lexical, shadowed, index)
            calls = {_name(call.callee_id): call.confidence for call in resolved.resolved}
            refs = {_name(ref.callee_id): ref.reference_site for ref in values}
            out[f"{file}::{func.qualified_name}"] = (calls, refs)
    return out


def _name(function_id: str) -> str:
    return function_id.rsplit("#", 1)[0]


def _callers(results: dict, callee: str) -> set:
    return {caller for caller, (calls, refs) in results.items() if callee in calls or callee in refs}


class TestTheRepro:
    def test_each_nested_or_value_use_has_its_caller(self):
        results = _resolve({"m.js": REPRO})
        assert _callers(results, "m.js::outer.helper") == {"m.js::outer.second"}
        assert _callers(results, "m.js::outer.second") == {"m.js::outer"}
        assert _callers(results, "m.js::outer.arrow") == {"m.js::outer"}
        for name in ("stepA", "stepB", "stepC", "prop", "mapCb", "sortCb", "viaVar"):
            assert _callers(results, f"m.js::{name}") == {"m.js::run"}, name

    def test_really_dead_stays_listed_and_only_entry_has_no_caller(self):
        results = _resolve({"m.js": REPRO})
        listed = {caller for caller in results if not _callers(results, caller)}
        assert listed == {"m.js::reallyDead", "m.js::entry"}


class TestNestedFunctions:
    def test_a_function_calls_its_own_nested_function(self):
        results = _resolve({"app.js": "function outer() { function inner() { return 1; } return inner(); }"})
        assert results["app.js::outer"][0] == {"app.js::outer.inner": "EXTRACTED"}

    def test_a_function_two_levels_down_sees_the_nested_function_of_the_outer_one(self):
        results = _resolve({"app.js": """
function a() {
  function helper() { return 1; }
  function b() {
    function c() { return helper(); }
    return c();
  }
  return b();
}
"""})
        assert _callers(results, "app.js::a.helper") == {"app.js::a.b.c"}

    def test_a_function_declared_in_another_function_is_not_visible(self):
        results = _resolve({"app.js": """
function o() { function h() { return 1; } }
function other() { return h(); }
"""})
        assert results["app.js::other"][0] == {}

    def test_a_call_inside_a_callback_is_the_enclosing_functions_call(self):
        results = _resolve({"app.jsx": """
function clickHeader() {}
function helper() {}
function run(xs) { xs.forEach(() => helper()); }
function App() { return <button onClick={() => clickHeader()} />; }
"""})
        assert _callers(results, "app.jsx::helper") == {"app.jsx::run"}
        assert _callers(results, "app.jsx::clickHeader") == {"app.jsx::App"}

    def test_a_function_nested_in_an_exported_typescript_function_is_a_function_of_its_own(self):
        results = _resolve({"app.ts": """
export function outerT(x: number): number {
  function helperT(y: number): number { return y + 1; }
  return helperT(x);
}
"""})
        assert _callers(results, "app.ts::outerT.helperT") == {"app.ts::outerT"}


class TestAFunctionValueIsAReference:
    def test_a_function_in_a_module_level_array_and_object_is_read_through_its_name(self):
        results = _resolve({"app.js": """
function a() {}
function b() {}
const L = [a];
const O = { k: b };
function use() { return [L, O]; }
"""})
        assert set(results["app.js::use"][1]) == {"app.js::a", "app.js::b"}

    def test_an_argument_to_a_call_is_a_reference(self):
        results = _resolve({"app.js": """
function cb(d) { return d; }
function cmp(a, b) { return a - b; }
function use(d) { return [d].map(cb).sort(cmp); }
"""})
        assert _callers(results, "app.js::cb") == {"app.js::use"}
        assert _callers(results, "app.js::cmp") == {"app.js::use"}

    def test_a_return_value_an_assignment_and_a_default_value_are_references(self):
        results = _resolve({"app.js": """
function cb1() {}
function bound() {}
function fb() {}
function ret() { return cb1; }
function asg() { const g = bound; return g; }
function dflt(h = fb) { return h; }
"""})
        assert _callers(results, "app.js::cb1") == {"app.js::ret"}
        assert _callers(results, "app.js::bound") == {"app.js::asg"}
        assert _callers(results, "app.js::fb") == {"app.js::dflt"}

    def test_a_shorthand_property_and_a_jsx_prop_are_references(self):
        results = _resolve({"app.jsx": """
function f() {}
function C() {}
function short() { return { f }; }
function App() { return <div onClick={C} />; }
"""})
        assert _callers(results, "app.jsx::f") == {"app.jsx::short"}
        assert _callers(results, "app.jsx::C") == {"app.jsx::App"}

    def test_an_export_is_not_a_use(self):
        results = _resolve({"app.js": """
function f() {}
export { f };
export default f;
"""})
        assert _callers(results, "app.js::f") == set()

    def test_an_imported_function_used_as_a_value_is_a_reference_to_the_import(self):
        results = _resolve({
            "lib.js": "export function thing(d) { return d; }",
            "app.js": "import { thing } from './lib';\nfunction use() { return [thing]; }\n",
        })
        assert _callers(results, "lib.js::thing") == {"app.js::use"}


class TestWhatHidesAName:
    def test_a_parameter_hides_a_function_of_the_same_name_as_a_call(self):
        results = _resolve({"app.js": "function helper() {}\nfunction use(helper) { return helper(); }"})
        assert results["app.js::use"][0] == {}

    def test_a_parameter_hides_a_function_of_the_same_name_as_a_value(self):
        results = _resolve({"app.js": "function fb() {}\nfunction use(fb) { return [fb]; }"})
        assert results["app.js::use"][1] == {}

    def test_a_local_hides_a_module_function_of_the_same_name(self):
        # (a local bound to an arrow is a function of its own: see the next test)
        results = _resolve({"app.js": "function helper() {}\nfunction use() { let helper = 1; return helper(); }"})
        assert results["app.js::use"][0] == {}

    def test_a_function_bound_to_a_local_name_is_the_nested_one_not_the_module_one(self):
        results = _resolve({"app.js": "function helper() {}\nfunction use() { const helper = () => 1; return helper(); }"})
        assert results["app.js::use"][0] == {"app.js::use.helper": "EXTRACTED"}

    def test_a_catch_variable_and_a_destructured_name_hide_a_function(self):
        results = _resolve({"app.js": """
function h() {}
function caught() { try { return 1; } catch (h) { return h(); } }
function destructured({ h }) { return h(); }
"""})
        assert results["app.js::caught"][0] == {}
        assert results["app.js::destructured"][0] == {}

    def test_a_loop_variable_hides_a_function(self):
        results = _resolve({"app.js": "function h() {}\nfunction loop(xs) { for (const h of xs) { h(); } }"})
        assert results["app.js::loop"][0] == {}

    def test_a_callback_parameter_hides_a_function_of_the_same_name(self):
        results = _resolve({"app.js": "function f() {}\nfunction run(d) { return [d].map((f) => f(d)); }"})
        assert _callers(results, "app.js::f") == set()

    def test_a_string_containing_the_name_gives_no_edge(self):
        results = _resolve({"app.js": 'function helper() {}\nfunction use() { return "helper() and helper"; }'})
        assert results["app.js::use"] == ({}, {})

    def test_a_property_name_is_not_the_function(self):
        results = _resolve({"app.js": "function stepA() {}\nfunction use(obj) { obj.stepA(); return { stepA: 1 }; }"})
        assert _callers(results, "app.js::stepA") == set()

    def test_an_interface_member_with_the_name_of_a_function_is_not_a_read(self):
        results = _resolve({"app.ts": "function f(): number { return 1; }\nfunction use(o: { f: number }) { return o; }\ninterface I { f: number }"})
        assert _callers(results, "app.ts::f") == set()

    def test_a_type_only_name_in_typescript_is_not_a_value_reference(self):
        results = _resolve({"app.ts": "function f(d: number): number { return d; }\nfunction use() { let x: typeof f; return x; }"})
        assert _callers(results, "app.ts::f") == set()
