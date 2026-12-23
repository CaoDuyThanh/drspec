"""Call resolution for Rust.

A call is tied to a function through the module tree, never through its spelling alone:

1. a bare call `f()` is a function declared in the caller (nested), in its module, or a name the module
   brought in with `use` (an alias, a group, a glob such as `use super::*`, a `pub use` re-export);
2. a path call `a::b::f()`, `crate::x::y()`, `super::f()`, `Self::helper()` and `Type::new()` follows the
   path through modules and types; an associated function is looked for in the type's inherent `impl`
   blocks, then its trait implementations, then the default methods of the traits it implements;
3. `self.m()` looks at the type of the enclosing `impl` (or at the trait, inside a trait's default method);
4. `v.m()` uses the type `v` was declared with, or built with (`Type::new(..)`, `Type { .. }`), seen through
   references and `Box`/`Rc`/`Arc`/`Option`; a generic parameter or `impl Trait` is its trait, and a call
   through a trait is one `AMBIGUOUS` edge to each implementer (and to the default method);
5. a user macro `name!` is the `macro_rules!` of that name in the same crate.

Module files come from `mod name;` declarations (`name.rs`, `name/mod.rs`, `#[path]`), crates from
`Cargo.toml`. A name from the standard library or another crate stays unresolved and is counted as external.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from drspec.core.call_resolver import ResolvedCall
from drspec.core.identity import qualified_name
from drspec.core.js_resolver import Resolution, _targets, _unique
from drspec.core.reference_resolver import ResolvedReference
from drspec.parsers.models import LOCAL_RECEIVER
from drspec.core.rust_modules import Crate, child_file, discover_crates

_RANK = {"AMBIGUOUS": 0, "INFERRED": 1, "EXTRACTED": 2}
_MAX_PASSES = 64  # most rounds of working out lookups that reach each other (it stops sooner, when nothing changes)
_EXTERNAL_ROOTS = frozenset({"std", "core", "alloc", "proc_macro", "test"})
_PRELUDE = frozenset({
    "Some", "None", "Ok", "Err", "Box", "Vec", "String", "Option", "Result", "Default", "Clone", "From", "Into", "Iterator",
    "ToString", "ToOwned", "Drop", "Fn", "FnMut", "FnOnce", "drop", "i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64",
    "usize", "isize", "f32", "f64", "bool", "char", "str",
})

Scope = Tuple[str, str]  # (file, inline module path)
Entity = Tuple  # ("fn", file, qualified) | ("type", file, mod, name, kind) | ("mod", file, mod) | ("ext", name)


@dataclass
class RustIndex:
    facts: Dict[str, dict] = field(default_factory=dict)
    by_qualified: Dict[Tuple[str, str], List[str]] = field(default_factory=dict)
    known_files: Set[str] = field(default_factory=set)
    crates: List[Crate] = field(default_factory=list)
    crate_of_file: Dict[str, str] = field(default_factory=dict)
    parent_scope: Dict[Scope, Scope] = field(default_factory=dict)
    children: Dict[Scope, Dict[str, Scope]] = field(default_factory=dict)
    crate_root: Dict[str, Scope] = field(default_factory=dict)
    _scopes_built: bool = False
    _impls: Optional[Dict[Entity, List[dict]]] = None
    _trait_impls: Optional[Dict[Entity, List[Entity]]] = None
    _macros: Dict[Tuple[str, str], List[str]] = field(default_factory=dict)
    # Everything below is derived from the facts once per index (one index lives for one publish) and looked up after.
    _final: Dict[Tuple, List[Entity]] = field(default_factory=dict)  # lookups worked out, see `lookup`
    _paths: Dict[Tuple, List[Entity]] = field(default_factory=dict)  # paths worked out
    _env: Optional[Dict[Tuple, List[Entity]]] = None  # the lookups being worked out together and what is known of each
    _order: List[Tuple] = field(default_factory=list)  # ... in the order they were met
    _inline: Dict[str, Set[str]] = field(default_factory=dict)
    _types: Dict[Scope, Dict[str, List[Entity]]] = field(default_factory=dict)
    _uses: Dict[Scope, Tuple[Dict[str, List[dict]], List[dict]]] = field(default_factory=dict)
    _associated: Dict[Tuple, list] = field(default_factory=dict)
    _self_entities: Optional[Dict[Tuple[str, str], Entity]] = None
    _implementers: Optional[Dict[Entity, List[Entity]]] = None
    _crate_files: Optional[Dict[str, List[str]]] = None
    file_of: Dict[str, str] = field(default_factory=dict)  # function id -> its file
    # `resolve.infer_by_unique_name`: a method call on a receiver of unknown type gets an INFERRED edge when exactly one
    # method of that name is defined in the project (set by the caller from the setting).
    infer_by_name: bool = False
    _fn_table: Dict[str, Dict[str, dict]] = field(default_factory=dict)
    _methods: Optional[Dict[str, List[str]]] = None
    _blankets: Optional[List[dict]] = None  # the blanket impls (`impl<R: Trait> Other for R`), see `blanket_impls`

    # ---- the module tree

    def build(self) -> None:
        if self._scopes_built:
            return
        self._scopes_built = True
        reached: Set[str] = set()
        for crate in self.crates:
            for index, root in enumerate(crate.roots):
                self._walk_file(root, "", crate.name if index == 0 or len(crate.roots) == 1 else f"{crate.name}:{posixpath.basename(root)}", None, True, reached)
            self.crate_root.setdefault(crate.name, (crate.roots[0], ""))
        for file in sorted(self.facts):
            if file not in reached:
                self._walk_file(file, "", f"({file})", None, True, reached)

    def _walk_file(self, file: str, inline: str, crate: str, parent: Optional[Scope], is_root: bool, reached: Set[str]) -> None:
        if file in reached and not inline:
            return
        scope = (file, inline)
        if not inline:
            reached.add(file)
            self.crate_of_file[file] = crate
            if parent is not None:
                self.parent_scope[scope] = parent
        if is_root and not inline:
            self.crate_root.setdefault(crate, scope)
        facts = self.facts.get(file, {})
        for mod in facts.get("mods", []):
            if mod["mod"] != inline:
                continue
            if mod["inline"]:
                child = (file, f"{inline}::{mod['name']}" if inline else mod["name"])
                self.parent_scope[child] = scope
                self.children.setdefault(scope, {})[mod["name"]] = child
                self._walk_file(file, child[1], crate, scope, False, reached)
            else:
                path = [part for part in inline.split("::") if part]
                target = child_file(file, path, mod["name"], mod.get("path"), is_root and not inline, self.known_files)
                if target is not None and target not in reached:
                    child = (target, "")
                    self.children.setdefault(scope, {})[mod["name"]] = child
                    self._walk_file(target, "", crate, scope, False, reached)
                elif target is not None:
                    self.children.setdefault(scope, {})[mod["name"]] = (target, "")

    # ---- names

    def functions_in(self, scope: Scope, name: str) -> List[str]:
        file, mod = scope
        qualified = f"{mod}::{name}" if mod else name
        if mod and mod not in self._inline_mods(file):
            return []
        return list(self.by_qualified.get((file, qualified), []))

    def _inline_mods(self, file: str) -> Set[str]:
        mods = self._inline.get(file)
        if mods is None:
            facts = self.facts.get(file, {})
            mods = self._inline[file] = {f"{m['mod']}::{m['name']}" if m["mod"] else m["name"] for m in facts.get("mods", []) if m["inline"]}
        return mods

    def types_in(self, scope: Scope, name: str) -> List[Entity]:
        table = self._types.get(scope)
        if table is None:
            file, mod = scope
            table = self._types[scope] = {}
            for t in self.facts.get(file, {}).get("types", []):
                if t["mod"] == mod:
                    table.setdefault(t["name"], []).append(("type", file, mod, t["name"], t["kind"]))
        return list(table.get(name, ()))

    def _uses_in(self, scope: Scope) -> Tuple[Dict[str, List[dict]], List[dict]]:
        """The `use` declarations of a module by the name they bring in, and its glob imports, in source order."""
        entry = self._uses.get(scope)
        if entry is None:
            by_alias: Dict[str, List[dict]] = {}
            globs: List[dict] = []
            for use in self.facts.get(scope[0], {}).get("uses", []):
                if use["mod"] != scope[1]:
                    continue
                by_alias.setdefault(use["alias"], []).append(use)
                if use["alias"] == "*":
                    globs.append(use)
            entry = self._uses[scope] = (by_alias, globs)
        return entry

    # A lookup follows `use` declarations that can lead back to where it started (`use super::*` in two modules that
    # glob each other, as a crate's prelude does). The lookups that reach each other are therefore worked out together:
    # each starts with nothing known, is worked out again from what the others have so far, and this repeats until none
    # changes. The result is what every route through the cycle contributes, however the cycle is entered, so it is
    # worked out once for a lookup and kept. (Walking every route as a path, cutting where it met itself, took time
    # that grew with the square of the number of modules, and gave a lookup in a cycle a different answer from each
    # entry.)

    def lookup(self, scope: Scope, name: str, outside: bool = False) -> List[Entity]:
        """What `name` means in `scope`. `outside` is a lookup through a path (`a::name`), which sees only what
        the module makes public by `pub use`, besides its own items."""
        key = (scope, name, outside)
        done = self._final.get(key)
        if done is not None:
            return done
        if self._env is not None:  # asked while others are being worked out: what is known of it so far
            known = self._env.get(key)
            if known is None:
                known = self._env[key] = []
                self._order.append(key)
            return known
        return self._solve(key)

    def _solve(self, root: Tuple) -> List[Entity]:
        self._env = {root: []}
        self._order = [root]
        try:
            for _ in range(_MAX_PASSES):
                met = len(self._order)
                changed = False
                for key in reversed(list(self._order)):  # what a lookup uses was met after it: work that out first
                    value = self._evaluate(key)
                    if value != self._env[key]:
                        self._env[key] = value
                        changed = True
                if not changed and len(self._order) == met:
                    break
            self._final.update(self._env)
        finally:
            self._env = None
            self._order = []
        return self._final[root]

    def _evaluate(self, key: Tuple) -> List[Entity]:
        scope, name, outside = key
        found: List[Entity] = []
        if self.functions_in(scope, name):
            found.append(("fn", scope[0], f"{scope[1]}::{name}" if scope[1] else name))
        found.extend(self.types_in(scope, name))
        child = self.children.get(scope, {}).get(name)
        if child is not None:
            found.append(("mod", child[0], child[1]))
        if not found:
            by_alias, globs = self._uses_in(scope)
            for use in by_alias.get(name, ()):
                if outside and not use.get("pub"):
                    continue
                found.extend(self.resolve_path(scope, use["path"].split("::"), use=True))
            if not found:
                for use in globs:
                    if outside and not use.get("pub"):
                        continue
                    for target in self.resolve_path(scope, use["path"].split("::"), use=True):
                        if target[0] == "mod":
                            found.extend(self.lookup((target[1], target[2]), name, True))
        return _unique(found)

    def resolve_path(self, scope: Scope, parts: List[str], use: bool = False) -> List[Entity]:
        """What a path means in `scope`: modules, then the type or function at its end."""
        if not parts:
            return []
        if self._env is not None:  # inside a lookup being worked out: from what is known so far, not kept
            return self._resolve_path(scope, parts, use)
        key = (scope, tuple(parts), use)
        done = self._paths.get(key)
        if done is None:
            done = self._paths[key] = self._resolve_path(scope, parts, use)
        return done

    def _resolve_path(self, scope: Scope, parts: List[str], use: bool) -> List[Entity]:
        first, rest = parts[0], parts[1:]
        current: List[Entity]
        if first == "crate":
            root = self.crate_root.get(self.crate_of_file.get(scope[0], ""))
            current = [("mod", root[0], root[1])] if root else [("mod", scope[0], "")]
        elif first == "self":
            current = [("mod", scope[0], scope[1])]
        elif first == "super":
            parent = self.parent_scope.get(scope)
            current = [("mod", parent[0], parent[1])] if parent else []
        else:
            current = self.lookup(scope, first, False)
            if not current:
                crate = self.crate_root.get(first)
                if crate is not None and first != self.crate_of_file.get(scope[0]):
                    current = [("mod", crate[0], crate[1])]
                elif first in _EXTERNAL_ROOTS or first in _PRELUDE:
                    return [("ext", "::".join(parts))]
        for part in rest:
            if part == "super" and current and current[0][0] == "mod":
                parent = self.parent_scope.get((current[0][1], current[0][2]))
                current = [("mod", parent[0], parent[1])] if parent else []
                continue
            following: List[Entity] = []
            for entity in current:
                if entity[0] == "mod":
                    following.extend(self.lookup((entity[1], entity[2]), part, True))
                elif entity[0] == "type":
                    following.extend(("fn", f[0], f[1]) for f in self.associated(entity, part, ids=False))
            current = _unique(following)
            if not current:
                return []
        return current

    # ---- types and impls

    def impls_by_type(self) -> Dict[Entity, List[dict]]:
        if self._impls is None:
            self.build()
            table: Dict[Entity, List[dict]] = {}
            for file, facts in self.facts.items():
                for impl in facts.get("impls", []):
                    if impl.get("blanket") is not None:  # its target is a parameter, not a type: see `blanket_impls`
                        continue
                    scope = (file, impl["mod"])
                    types = self.resolve_path(scope, (impl.get("type_path") or impl["type"]).split("::"))
                    target = next((t for t in types if t[0] == "type"), None) or ("ext", impl["type"])
                    trait = None
                    if impl.get("trait"):
                        trait = next((t for t in self.lookup(scope, impl["trait"]) if t[0] == "type"), None) or ("ext", impl["trait"])
                    table.setdefault(target, []).append({**impl, "file": file, "trait_entity": trait})
            self._impls = table
        return self._impls

    def implementers(self, trait: Entity) -> List[Entity]:
        if self._implementers is None:
            table: Dict[Entity, List[Entity]] = {}
            for entity, impls in self.impls_by_type().items():
                for implemented in dict.fromkeys(impl["trait_entity"] for impl in impls if impl["trait_entity"] is not None):
                    table.setdefault(implemented, []).append(entity)
            self._implementers = table
        return list(self._implementers.get(trait, ()))

    def blanket_impls(self) -> List[dict]:
        """Every blanket impl of the project, `impl<R: Trait> Other for R`: `{"file", "methods", "trait_entity" (Other), "bounds"
        (the traits R must implement, as type entities)}`. Its methods apply to every type with the bounds, not to one type."""
        if self._blankets is None:
            self.build()
            table: List[dict] = []
            for file, facts in self.facts.items():
                for impl in facts.get("impls", []):
                    if impl.get("blanket") is None:
                        continue
                    scope = (file, impl["mod"])
                    bounds: List[Entity] = []
                    for bound in impl["blanket"]["bounds"]:
                        for entity in self.resolve_path(scope, bound.split("::")):
                            if entity[0] == "type" and entity[4] == "trait" and entity not in bounds:
                                bounds.append(entity)
                    trait = next((t for t in self.lookup(scope, impl["trait"]) if t[0] == "type"), None) if impl.get("trait") else None
                    table.append({"file": file, "methods": list(impl["methods"]), "trait_entity": trait, "bounds": bounds})
            self._blankets = table
        return self._blankets

    def blanket_bounds_of(self, file: str, qualified: str) -> List[Entity]:
        """The bound traits of the blanket impl that holds the method `qualified` of `file` (empty when it holds none)."""
        for impl in self.blanket_impls():
            if impl["file"] == file and qualified in impl["methods"]:
                return list(impl["bounds"])
        return []

    def implements(self, entity: Entity, trait: Entity) -> bool:
        """Whether an impl of `trait` exists for the type `entity` in the project."""
        return any(impl["trait_entity"] == trait for impl in self.impls_by_type().get(entity, []))

    def self_entity_of(self, file: str, qualified: str) -> Optional[Entity]:
        """The type whose `impl` block in `file` holds the method `qualified` (the last one, when several do)."""
        if self._self_entities is None:
            table: Dict[Tuple[str, str], Entity] = {}
            for entity, impls in self.impls_by_type().items():
                for record in impls:
                    for method in record["methods"]:
                        table[(record["file"], method)] = entity
            self._self_entities = table
        return self._self_entities.get((file, qualified))

    def function_facts(self, file: str, qualified: str) -> Optional[dict]:
        """The facts the parser recorded for the function `qualified` of `file` (its returns, params and bindings)."""
        table = self._fn_table.get(file)
        if table is None:
            table = self._fn_table[file] = {entry["qualified"]: entry for entry in self.facts.get(file, {}).get("fns", [])}
        return table.get(qualified)

    def methods_named(self, name: str) -> List[str]:
        """The ids of every method of the project called `name` (inherent, trait implementation or trait default)."""
        if self._methods is None:
            table: Dict[str, List[str]] = {}
            for file, facts in self.facts.items():
                for entry in facts.get("fns", []):
                    if entry.get("method"):
                        ids = self.by_qualified.get((file, entry["qualified"]), [])
                        table.setdefault(entry["qualified"].rsplit("::", 1)[-1], []).extend(ids)
            self._methods = table
        return list(self._methods.get(name, []))

    def files_of_crate(self, crate: Optional[str]) -> List[str]:
        if self._crate_files is None:
            table: Dict[str, List[str]] = {}
            for file, name in self.crate_of_file.items():
                table.setdefault(name, []).append(file)
            self._crate_files = table
        return self._crate_files.get(crate, []) if crate is not None else []

    def trait_defaults(self, trait: Entity, name: str) -> List[str]:
        if trait[0] != "type" or trait[4] != "trait":
            return []
        return list(self.by_qualified.get((trait[1], f"{trait[2]}::{trait[3]}::{name}" if trait[2] else f"{trait[3]}::{name}"), []))

    def associated(self, entity: Entity, name: str, ids: bool = True):
        """Functions called `name` that belong to the type `entity`: its own `impl` blocks first, then the traits it
        implements. With `ids=False`, `(file, qualified)` pairs."""
        memo_key = (entity, name, ids)
        memo = self._associated.get(memo_key)
        if memo is not None:
            return memo
        found: List[Tuple[str, str]] = []
        impls = self.impls_by_type().get(entity, [])
        for pass_traits in (False, True):
            for impl in impls:
                if (impl["trait_entity"] is not None) != pass_traits:
                    continue
                for method in impl["methods"]:
                    if method.rsplit("::", 1)[-1] == name:
                        found.append((impl["file"], method))
                if pass_traits and impl["trait_entity"] is not None:
                    if self.trait_defaults(impl["trait_entity"], name):
                        owner = impl["trait_entity"]
                        found.append((owner[1], f"{owner[2]}::{owner[3]}::{name}" if owner[2] else f"{owner[3]}::{name}"))
            if found:
                break
        if entity[0] == "type" and entity[4] == "trait" and not found:
            owner = entity
            qualified = f"{owner[2]}::{owner[3]}::{name}" if owner[2] else f"{owner[3]}::{name}"
            if self.by_qualified.get((owner[1], qualified)):
                found.append((owner[1], qualified))
        found = list(dict.fromkeys(found))
        if ids:
            found = [function_id for file, qualified in found for function_id in self.by_qualified.get((file, qualified), [])]
        self._associated[memo_key] = found
        return found


def _scope_of(index: RustIndex, file: str, caller_qualified: str) -> Scope:
    """The module a function sits in: the longest prefix of its qualified name that is an inline module."""
    parts = caller_qualified.split("::")
    mods = index._inline_mods(file)
    for count in range(len(parts) - 1, 0, -1):
        prefix = "::".join(parts[:count])
        if prefix in mods:
            return (file, prefix)
    return (file, "")


def resolve_rust_calls(
    caller_id: str, caller_file: str, calls: List, declared_types: Dict[str, str], index: RustIndex,
    symbol_reads: Iterable = (), module_containers: Optional[Dict[str, List[str]]] = None,
) -> Resolution:
    """Resolve every call of one Rust function, and the functions it uses as values (`result.references`).

    A bare call whose receiver is `LOCAL_RECEIVER` is on a binding in reach at the call (a parameter, a `let`, a closure or pattern
    variable): it is a call to no function, as the parser found (`parsers.rust_parser`). `symbol_reads` are the value reads the
    parser kept (a read of a binding in reach is not one): a bare name or a path such as `Self::f`. `module_containers` are the
    file's constants that hold names (`const STEPS = [step_a, step_b]`), which a read of the constant refers to."""
    index.build()
    result = Resolution()
    caller_qualified = qualified_name(caller_id)
    scope = _scope_of(index, caller_file, caller_qualified)
    facts = index.facts.get(caller_file, {})

    self_entity: Optional[Entity] = index.self_entity_of(caller_file, caller_qualified)
    if self_entity is None:
        for trait in facts.get("traits", []):
            qualified_prefix = f"{trait['mod']}::{trait['name']}" if trait["mod"] else trait["name"]
            if caller_qualified.startswith(qualified_prefix + "::"):
                self_entity = next(iter(index.types_in((caller_file, trait["mod"]), trait["name"])), None)

    bounds_here = index.blanket_bounds_of(caller_file, caller_qualified)  # the traits a blanket impl's method may use as `self`
    by_callee: Dict[str, List[str]] = {}
    confidence: Dict[str, str] = {}

    def record(found: List[Tuple[str, str]], text: str) -> None:
        for callee_id, tier in found:
            by_callee.setdefault(callee_id, []).append(text)
            if callee_id not in confidence or _RANK[tier] > _RANK[confidence[callee_id]]:
                confidence[callee_id] = tier

    def functions(entities: List[Entity]) -> List[str]:
        return [i for e in entities if e[0] == "fn" for i in index.by_qualified.get((e[1], e[2]), [])]

    def external(parts: List[str]) -> bool:
        return parts[0] in _EXTERNAL_ROOTS or parts[0] in _PRELUDE or any(e[0] == "ext" for e in index.resolve_path(scope, parts))

    def through_type(entity: Entity, name: str, tier: str) -> List[Tuple[str, str]]:
        if entity[0] == "type" and entity[4] == "trait":
            ids = list(index.associated(entity, name))
            for implementer in index.implementers(entity):
                ids.extend(index.associated(implementer, name))
            return _targets(ids, tier) if ids else []
        ids = index.associated(entity, name)
        return _targets(ids, tier) if ids else []

    def type_entity(type_name: str, at: Scope = scope) -> Optional[Entity]:
        entities = index.resolve_path(at, type_name.split("::"))
        return next((e for e in entities if e[0] == "type"), None) or next((e for e in entities if e[0] == "ext"), None)

    def receiver_entity(receiver: str, env: Dict[str, Tuple[object, Scope]]) -> Optional[Entity]:
        """The type of a plain receiver: its declared type (as before), else the type the function's bindings give it."""
        if receiver in declared_types:
            type_name = declared_types[receiver]
            return type_entity(type_name) if type_name else None
        value = env.get(receiver)
        if value is not None:
            return entity_of_value(value)
        # A unit struct named as a value (`A.run()`): its one value is of that type.
        named = index.lookup(scope, receiver)
        types = [e for e in named if e[0] == "type" and e[4] == "struct"]
        return types[0] if len(types) == 1 and len(named) == 1 else None

    def entity_of_value(value: Tuple[object, Scope]) -> Optional[Entity]:
        """The type a bound value is: an Option is seen through, as a declared type is."""
        desc, at = value
        while isinstance(desc, list) and desc and desc[0] == "option":
            desc = desc[1]
        return type_entity(desc, at) if isinstance(desc, str) else None

    def resolve(kind: str, name: str, receiver: Optional[str], env: Dict[str, Tuple[object, Scope]]) -> Tuple[List[Tuple[str, str]], str]:
        """The callees of one call, and why there are none when there are none."""
        found: List[Tuple[str, str]] = []
        reason = "not found"
        if kind == "macro":
            candidates = []
            for file in index.files_of_crate(index.crate_of_file.get(caller_file)):
                candidates.extend(index.by_qualified.get((file, name), []))
            found = _targets(candidates) if candidates else []
            reason = "macro"
        elif receiver == LOCAL_RECEIVER:
            pass  # a binding in reach at the call (a parameter, a local, a closure or pattern variable): not a function of that name
        elif receiver is None:
            local = [i for ancestor in _function_ancestors(index, caller_file, caller_qualified) for i in index.by_qualified.get((caller_file, f"{ancestor}::{name}"), [])]
            entities = [("fn", caller_file, f"{_ancestors(caller_qualified)[0]}::{name}")] if local else index.lookup(scope, name)
            ids = local or functions(entities)
            found = _targets(ids) if ids else []
            if not found:
                reason = "external package" if (name in _PRELUDE or any(e[0] == "ext" for e in entities) or not entities and name[:1].isupper()) else "not found"
        elif kind == "path":
            parts = receiver.split("::")
            if parts == ["Self"] and self_entity is not None:
                found = through_type(self_entity, name, "EXTRACTED")
            else:
                targets = index.resolve_path(scope, parts)
                ids: List[str] = []
                for entity in targets:
                    if entity[0] == "mod":
                        ids.extend(functions(index.lookup((entity[1], entity[2]), name, True)))
                    elif entity[0] == "type":
                        found.extend(through_type(entity, name, "EXTRACTED"))
                if ids:
                    found.extend(_targets(ids))
                if not found:
                    reason = "external package" if external(parts) else "not found"
        elif receiver == "self":
            if self_entity is not None:
                found = through_type(self_entity, name, "EXTRACTED")
                if not found:  # a method of a blanket impl that applies to this type
                    found = _targets(_blanket_targets(index, self_entity, name), "INFERRED")
            elif bounds_here:
                # In a blanket impl `self` is any type with the bound traits: a call through each bound trait, each implementer's
                # method (and the trait's default) an AMBIGUOUS edge, as a call through a trait is
                ids: List[str] = []
                for trait in bounds_here:
                    ids.extend(callee for callee, _ in through_type(trait, name, "AMBIGUOUS"))
                found = [(callee, "AMBIGUOUS") for callee in dict.fromkeys(ids)]
            reason = "unknown receiver"
        elif receiver in multi:
            # the name is bound to several types in this function, and which one a call means is not known: the method
            # of every candidate type that defines it, each an AMBIGUOUS edge (none defines it: the fallback below)
            for entity in multi[receiver]:
                found.extend(through_type(entity, name, "AMBIGUOUS"))
            reason = "unknown receiver"
        else:
            entity = receiver_entity(receiver, env)
            if entity is None:
                reason = "unknown receiver"
            elif entity[0] == "ext":
                reason = "external package"
            else:
                found = through_type(entity, name, "INFERRED")
                if not found:  # no method of that name on the type: a blanket impl's method, if the type implements its bound
                    found = _targets(_blanket_targets(index, entity, name), "INFERRED")
        return found, reason

    def source_value(source: dict, env: Dict[str, Tuple[object, Scope]]) -> Optional[Tuple[object, Scope]]:
        """What a binding's source is: a name's type, or the type a callee returns (or a closure's parameter type)."""
        if "name" in source:
            name = source["name"]
            if name in env:  # the function's own bindings: they know `Vec<T>` where the declared map keeps only `Vec`
                return env[name]
            if name in declared_types:
                return (declared_types[name], scope) if declared_types[name] else None
            return None
        call = source["call"]
        found, _ = resolve(call["kind"], call["name"], call["receiver"], env)
        ids = list(dict.fromkeys(callee for callee, _ in found))
        if len(ids) != 1:  # two or none: the type is not known, and it is not guessed
            return None
        file = index.file_of.get(ids[0])
        if file is None:
            return None
        callee_qualified = qualified_name(ids[0])
        callee = index.function_facts(file, callee_qualified)
        if callee is None:
            return None
        if "param" in source:
            params = callee["params"]
            desc = params[source["param"]] if source["param"] < len(params) else None
        else:
            desc = callee["returns"]
        return (desc, _scope_of(index, file, callee_qualified)) if desc is not None else None

    def pick(value: Optional[Tuple[object, Scope]], step: list) -> Optional[Tuple[object, Scope]]:
        """The part of a type a pattern or a `for` loop reaches: a tuple's item, an Option's or Result's or Vec's inner, or a
        closure parameter of an `Fn(..)` bound."""
        if value is None:
            return None
        desc, at = value
        if not isinstance(desc, list):
            return None
        if step[0] == "tuple" and desc[0] == "tuple" and step[1] < len(desc[1]):
            inner = desc[1][step[1]]
        elif step[0] == "inner" and desc[0] in ("option", "result", "vec"):
            inner = desc[1]
        elif step[0] == "fn_arg" and desc[0] == "fn" and step[1] < len(desc[1]):
            inner = desc[1][step[1]]
        else:
            return None
        return (inner, at) if inner is not None else None

    # The function's own bindings, in the order they are written (a later one replaces an earlier one; one whose type is not
    # known removes it). The calls carry no position, so the environment is the function's, not each call's.
    env: Dict[str, Tuple[object, Scope]] = {}
    multi: Dict[str, List[Entity]] = {}  # a name bound to several distinct types in this function (filled below)
    seen_values: Dict[str, List[Optional[Tuple[object, Scope]]]] = {}
    own = index.function_facts(caller_file, caller_qualified)
    for binding in (own["bindings"] if own is not None else []):
        name = binding["name"]
        value: Optional[Tuple[object, Scope]] = None
        if binding.get("type") is not None:
            value = (binding["type"], scope)
        elif binding.get("source") is not None:
            value = source_value(binding["source"], env)
            for step in binding.get("pick", []):
                value = pick(value, step)
        seen_values.setdefault(name, []).append(value)
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    # A name whose bindings give several types is not "the last one": a call on it may mean any of them. Only when every
    # binding of it has a known type (a type that cannot be read is not guessed at, and the name stays as `env` has it).
    for name, seen in seen_values.items():
        candidates: List[Entity] = []
        for value in seen:
            entity = entity_of_value(value) if value is not None else None
            if entity is None or entity[0] != "type":
                candidates = []
                break
            if entity not in candidates:
                candidates.append(entity)
        if len(candidates) >= 2:
            multi[name] = candidates

    for call in calls:
        kind = getattr(call, "kind", "call")
        name, receiver, text = call.name, call.receiver, call.text
        found, reason = resolve(kind, name, receiver, env)
        if not found and reason == "unknown receiver" and kind == "method" and receiver != "self":
            found = _unique_name_target(index, name)
        if found:
            record(found, text)
        else:
            result.unresolved[text] = reason
    # The functions it uses as values. A bare name it reads means the function of its nearest scope (a nested function of the
    # function or of one it is in, then the module's, a `use`d one), unless it binds the name itself. A path reads through the
    # type or module it names. A constant it reads gives the functions it holds. Only a single, known function is a reference.
    def function_of(entities: List[Entity]) -> Optional[str]:
        if any(entity[0] != "fn" for entity in entities):
            return None  # a type or an external name of the same name: not a function, so no guess
        ids = list(dict.fromkeys(functions(entities)))
        return ids[0] if len(ids) == 1 else None

    def read_target(name: str, text: str) -> Optional[str]:
        if "::" in text:  # `Self::f`, `module::f`, `Type::f`
            found_here, _ = resolve("path", name, text.rsplit("::", 1)[0], env)
            ids = [callee for callee, tier in found_here if tier == "EXTRACTED"]
            return ids[0] if len(ids) == 1 else None
        for ancestor in _function_ancestors(index, caller_file, caller_qualified):
            local_ids = list(dict.fromkeys(index.by_qualified.get((caller_file, f"{ancestor}::{name}"), [])))
            if local_ids:
                return local_ids[0] if len(local_ids) == 1 else None
        return function_of(index.lookup(scope, name))

    references: Dict[str, List[str]] = {}
    containers = module_containers or {}
    for read in symbol_reads:
        callee = read_target(read.name, read.text)
        if callee is not None:
            references.setdefault(callee, []).append(read.text)
        elif "::" not in read.text and read.name in containers:
            for held in containers[read.name]:  # the constant is not a function; the functions it holds are read through it
                held_id = function_of(index.lookup((caller_file, ""), held))
                if held_id is not None:
                    references.setdefault(held_id, []).append(read.text)
    result.references = [
        ResolvedReference(callee_id=callee, reference_site="; ".join(dict.fromkeys(sites))) for callee, sites in references.items()
    ]

    result.resolved = [ResolvedCall(callee_id=callee, call_site="; ".join(sites), confidence=confidence[callee]) for callee, sites in by_callee.items()]
    return result


# Method names of the standard library and of the common crates: a call to one of them on an unknown receiver is most likely a
# library call, so the project's one method of that name is not guessed for it (`unique-name` fallback only, see `_unique_name_target`).
_STD_METHOD_NAMES = frozenset({
    "new", "default", "clone", "clone_from", "len", "is_empty", "push", "pop", "push_str", "get", "get_mut", "insert", "remove",
    "contains", "contains_key", "iter", "iter_mut", "into_iter", "map", "filter", "filter_map", "collect", "fold", "for_each",
    "unwrap", "unwrap_or", "unwrap_or_else", "unwrap_or_default", "expect", "ok", "err", "and_then", "or_else", "is_some",
    "is_none", "is_ok", "is_err", "as_ref", "as_mut", "as_str", "as_slice", "to_string", "to_owned", "to_vec", "into", "from",
    "try_into", "try_from", "borrow", "borrow_mut", "lock", "read", "write", "send", "recv", "join", "next", "take", "skip",
    "chain", "zip", "sum", "count", "min", "max", "cmp", "partial_cmp", "eq", "ne", "hash", "fmt", "drop", "keys", "values",
    "entry", "split", "trim", "parse", "starts_with", "ends_with", "sort", "sort_by", "extend", "clear", "first", "last",
    "chars", "bytes", "lines", "add", "sub", "mul", "div", "call", "deref", "poll", "wait", "spawn", "build", "run", "start",
    "stop", "set", "update", "apply", "process", "handle", "execute", "open", "close", "flush", "read_to_string", "write_all",
})


def _blanket_targets(index: RustIndex, entity: Entity, name: str) -> List[str]:
    """The methods `name` of the blanket impls that a type gets: `impl<R: Trait> Other for R` gives `Other::name` to every type that
    implements `Trait`. Asked only after the type's own methods found nothing (an inherent or trait method of that name wins). A
    standard-library method name is not given when the type implements a trait from outside the project (its `clone`, `next`, `map`
    may come from that trait); a project type has no standard-library inherent method of its own to clash with."""
    if name in _STD_METHOD_NAMES and any(
        impl["trait_entity"] is not None and impl["trait_entity"][0] == "ext" for impl in index.impls_by_type().get(entity, [])
    ):
        return []
    ids: List[str] = []
    for impl in index.blanket_impls():
        if not any(method.rsplit("::", 1)[-1] == name for method in impl["methods"]):
            continue
        if not any(index.implements(entity, bound) for bound in impl["bounds"]):
            continue  # the type implements none of the bounds: the blanket impl does not apply to it
        for method in impl["methods"]:
            if method.rsplit("::", 1)[-1] == name:
                ids.extend(index.by_qualified.get((impl["file"], method), []))
    return list(dict.fromkeys(ids))


def _unique_name_target(index: RustIndex, name: str) -> List[Tuple[str, str]]:
    """The one method of the project called `name`, as an INFERRED edge, when the setting allows it, the name is not a
    standard-library one, and exactly one method of that name is defined in the project (two or more: no edge)."""
    if not index.infer_by_name or name in _STD_METHOD_NAMES:
        return []
    ids = list(dict.fromkeys(index.methods_named(name)))
    return _targets(ids, "INFERRED") if len(ids) == 1 else []


def _ancestors(qualified: str) -> List[str]:
    """The caller itself and the names it is nested in, innermost first, for a call to a nested function."""
    parts = qualified.split("::")
    return ["::".join(parts[:count]) for count in range(len(parts), 0, -1)]


def _function_ancestors(index: RustIndex, file: str, qualified: str) -> List[str]:
    """`_ancestors` that are functions: a function nested in a method sees the functions around it, but a method is never in scope by
    its bare name (`Type::method` is not `method`), so a type in the qualified name is no scope of its own."""
    return [ancestor for ancestor in _ancestors(qualified) if index.by_qualified.get((file, ancestor))]


def build_rust_index(conn, facts_of: Callable[[str], dict], known_files: Iterable[str], root=None) -> RustIndex:
    """Collect every Rust function of the project and the module facts of its files."""
    index = RustIndex(known_files=set(known_files))
    for function_id, file_path in conn.execute(
        "SELECT function_id, file_path FROM artifacts WHERE language = 'rust' AND function_id NOT IN (SELECT function_id FROM pending_removals)"
    ).fetchall():
        index.by_qualified.setdefault((file_path, qualified_name(function_id)), []).append(function_id)
        index.file_of[function_id] = file_path
        index.known_files.add(file_path)
    for file_path in list(index.known_files):
        if file_path.endswith(".rs"):
            index.facts[file_path] = facts_of(file_path)
    index.crates = discover_crates(root, index.known_files)
    return index
