"""Python name scopes: which function a bare name means inside a function, and which names a function binds instead.

A function sees the functions defined directly inside it, and inside each function it is nested in (its lexical scope), before
the module's own functions and imports. A name the function binds itself (a parameter, a local, a loop or comprehension variable,
an import alias) hides what is outside it: a call on it is not a call to a same-named function. A method does not see its class's
names, and a nested function does not see a class body either (the class is no function here, so the chain stops at it).

`FileScopes` is built once per file from that file's functions (the parse of this scan, or the stored record of an unchanged file).
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Iterable, List, Tuple


class FileScopes:
    def __init__(self, functions: Iterable) -> None:
        functions = list(functions)
        self._by_qualified: Dict[str, object] = {}
        self._children: Dict[str, Dict[str, List[str]]] = {}
        for func in functions:
            self._by_qualified[func.qualified_name] = func
        for func in functions:
            if func.parent is not None:
                self._children.setdefault(func.parent, {}).setdefault(func.name, []).append(func.function_id)

    def lexical(self, caller) -> Tuple[Dict[str, List[str]], FrozenSet[str]]:
        """`(functions, shadowed)` for a call or a read in `caller`: the functions visible by name, and the names that are bound
        in a scope the caller sees but are not such a function (a call on one of them means that local, not a module function)."""
        chain = [caller]
        parent = caller.parent
        while parent is not None and parent in self._by_qualified:
            scope = self._by_qualified[parent]
            chain.append(scope)
            parent = scope.parent
        visible: Dict[str, List[str]] = {}
        shadowed: set = set()
        for scope in chain:
            for name, ids in self._children.get(scope.qualified_name, {}).items():
                if name not in visible and name not in shadowed:
                    visible[name] = list(ids)
            for name in scope.local_names:
                if name not in visible:
                    shadowed.add(name)
        return visible, frozenset(shadowed)
