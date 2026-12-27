"""Python: a nested function called by name, a function used as a value, and the names that hide them (a parameter, a local,
a loop or comprehension variable, an import alias). In-memory: the snippet is parsed and resolved, with no scan and no worker."""

from __future__ import annotations

from types import SimpleNamespace

from drspec.core.call_resolver import CallSite, ResolutionInput, resolve_calls
from drspec.core.python_scope import FileScopes
from drspec.core.reference_resolver import resolve_function_values
from drspec.parsers.python_parser import PythonParser

REPRO = """
def outer(x):
    def helper(y):
        return y + 1

    def second(z):
        return helper(z) * 2

    return second(x)

def step_a(d): return d
def step_b(d): return d
def step_c(d): return d
def method_ref(d): return d
def kw_ref(d): return d

STEPS = (step_a, step_b)
TABLE = {"c": step_c}

def run(d):
    out = [f(d) for f in STEPS]
    out.append(TABLE["c"](d))
    out.append(list(map(method_ref, [d])))
    out.append(sorted([d], key=kw_ref))
    return out

def really_dead(d): return d

def entry():
    return outer(1), run(2)
"""


def _resolve(source: str) -> dict:  # pattern-ok: local-copy-of-product-code a harness that calls the product resolver, not a copy of it
    """`{qualified name: (calls {callee qualified: confidence}, references {callee qualified: site})}` for every function of
    the source, resolved the way graph_sync resolves them (a file's lexical scopes, its module functions, its containers)."""
    parsed = PythonParser().parse(source, "app.py")
    funcs = [
        SimpleNamespace(
            function_id=f"app.py::{f.qualified_name}", qualified_name=f.qualified_name, name=f.name, parent=f.parent,
            local_names=f.local_names, symbol_reads=f.symbol_reads, calls=f.calls, module_containers=f.module_containers,
            language="python", file_path="app.py",
        )
        for f in parsed.functions
    ]
    names = {func.function_id: func.qualified_name for func in funcs}
    scopes = FileScopes(funcs)
    module = {}
    for func in funcs:
        if func.parent is None:
            module.setdefault(func.name, []).append(func.function_id)
    results = {}
    for func in funcs:
        lexical, shadowed = scopes.lexical(func)
        calls = resolve_calls(ResolutionInput(
            caller_id=func.function_id,
            call_sites=[CallSite(receiver=c.receiver, name=c.name, text=c.text) for c in func.calls],
            same_file_functions=module, lexical_functions=lexical, shadowed_names=shadowed,
        ))
        refs = resolve_function_values(
            [(read.name, read.text) for read in func.symbol_reads], lexical, shadowed, module, {}, func.module_containers,
        )
        results[func.qualified_name] = (
            {names[c.callee_id]: c.confidence for c in calls},
            {names[r.callee_id]: r.reference_site for r in refs},
        )
    return results


def _callers(results: dict, callee: str) -> set:
    return {caller for caller, (calls, refs) in results.items() if callee in calls or callee in refs}


class TestTheRepro:
    def test_the_nested_and_value_uses_have_their_callers(self):
        results = _resolve(REPRO)
        assert _callers(results, "outer.helper") == {"outer.second"}
        for name in ("step_a", "step_b", "step_c", "method_ref", "kw_ref"):
            assert _callers(results, name) == {"run"}, name

    def test_really_dead_stays_listed_and_only_entry_and_it_have_no_caller(self):
        results = _resolve(REPRO)
        listed = {q for q in results if not _callers(results, q)}
        assert listed == {"really_dead", "entry"}


class TestNestedFunctions:
    def test_a_sibling_nested_function_is_called(self):
        results = _resolve(REPRO)
        assert results["outer.second"][0] == {"outer.helper": "EXTRACTED"}

    def test_the_enclosing_function_calls_its_nested_function(self):
        results = _resolve("""
def outer():
    def inner(): return 1
    return inner()
""")
        assert results["outer"][0] == {"outer.inner": "EXTRACTED"}

    def test_a_function_nested_two_levels_down_sees_the_outer_nested_function(self):
        results = _resolve("""
def a():
    def helper(): return 1
    def b():
        def c():
            return helper()
        return c()
    return b()
""")
        assert results["a.b.c"][0] == {"a.helper": "EXTRACTED"}

    def test_a_nested_function_is_not_a_module_function_for_another_function(self):
        results = _resolve("""
def outer():
    def helper(): return 1
def other():
    return helper()
""")
        assert results["other"][0] == {}


class TestAFunctionValueIsAReference:
    def test_a_function_in_a_tuple_list_set_and_dict_is_read_through_its_container(self):
        results = _resolve("""
def a(): pass
def b(): pass
def c(): pass
def d(): pass
TUPLE = (a,)
LIST = [b]
SET = {c}
DICT = {"k": d}
def use():
    return [TUPLE, LIST, SET, DICT]
""")
        assert set(results["use"][1]) == {"a", "b", "c", "d"}

    def test_an_argument_and_a_keyword_argument_are_references(self):
        results = _resolve("""
def m(d): return d
def k(d): return d
def use(data):
    return list(map(m, [data])), sorted(data, key=k)
""")
        assert set(results["use"][1]) == {"m", "k"}

    def test_a_return_value_and_an_assignment_are_references(self):
        results = _resolve("""
def target(): pass
def ret(): return target
def assign():
    handler = target
    return handler
""")
        assert results["ret"][1] == {"target": "target"}
        assert results["assign"][1] == {"target": "target"}

    def test_a_default_value_is_a_reference(self):
        results = _resolve("""
def fallback(): pass
def use(f=fallback): return f
""")
        assert results["use"][1] == {"fallback": "fallback"}

    def test_a_name_that_is_a_constant_not_a_function_gives_no_reference(self):
        results = _resolve("""
LIMIT = 3
def use(): return LIMIT
""")
        assert results["use"][1] == {}


class TestWhatHidesAName:
    def test_a_parameter_hides_a_nested_function_of_the_same_name(self):
        results = _resolve("""
def outer():
    def helper(): return 1
    def use(helper):
        return helper()
    return use
""")
        assert results["outer.use"][0] == {}

    def test_a_local_hides_a_module_function_of_the_same_name(self):
        results = _resolve("""
def helper(): return 1
def use():
    helper = lambda: 2
    return helper()
""")
        assert results["use"][0] == {}

    def test_a_loop_and_a_comprehension_variable_hide_a_function(self):
        results = _resolve("""
def helper(): return 1
def loop(items):
    for helper in items:
        helper()
def comp(items):
    return [helper() for helper in items]
""")
        assert results["loop"][0] == {}
        assert results["comp"][0] == {}

    def test_an_import_alias_inside_the_function_hides_a_function(self):
        results = _resolve("""
def helper(): return 1
def use():
    from elsewhere import thing as helper
    return helper()
""")
        assert results["use"][0] == {}

    def test_an_import_inside_the_function_resolves_to_what_it_names(self):
        """A function-level `from lib import thing` is the binding: a call and a value both reach `lib.thing`, not a module `thing`."""
        from drspec.core.reference_resolver import resolve_function_values

        call = resolve_calls(ResolutionInput(
            caller_id="app.py::use", call_sites=[CallSite(receiver=None, name="thing", text="thing()")],
            imported_names={"thing": ["lib.py::thing#1"]}, shadowed_names=frozenset({"thing"}),
        ))
        value = resolve_function_values([("thing", "thing")], {}, frozenset({"thing"}), {}, {"thing": ["lib.py::thing#1"]}, {})
        assert [c.callee_id for c in call] == ["lib.py::thing#1"]
        assert [r.callee_id for r in value] == ["lib.py::thing#1"]

    def test_a_loop_variable_hides_a_function_used_as_a_value(self):
        results = _resolve("""
def step(d): return d
def use(items):
    return [step for step in items]
""")
        assert results["use"][1] == {}

    def test_a_string_containing_the_name_gives_no_edge(self):
        results = _resolve("""
def helper(): return 1
def use():
    return "helper() and step"
""")
        assert results["use"] == ({}, {})

    def test_an_attribute_of_the_same_name_is_not_the_function(self):
        results = _resolve("""
def helper(): return 1
def use(obj):
    return obj.helper()
""")
        assert results["use"][0] == {}
