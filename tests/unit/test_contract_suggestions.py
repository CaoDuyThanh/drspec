"""`contract get` suggests only functions that have a contract: the function asked for, which exists but has none, is never one of them
(the suggestion is the id asked for, so the next command says the same thing again). In-memory tables, no database file, no worker."""

from __future__ import annotations

import duckdb
import pytest

from drspec.cli.commands.contract import find_similar_functions as contract_suggestions
from drspec.core.dependency_info import find_similar_functions

ASKED = "pricing.py::cart_total#4dd55f76"  # exists, has no contract
WITH_CONTRACT = "shop/pricing.py::cart_total#1a2b3c4d"


@pytest.fixture
def conn():
    db = duckdb.connect(":memory:")
    db.execute("CREATE TABLE artifacts (function_id VARCHAR, function_name VARCHAR, file_path VARCHAR)")
    db.execute("CREATE TABLE contracts (function_id VARCHAR)")
    db.executemany(
        "INSERT INTO artifacts VALUES (?, ?, ?)",
        [
            (ASKED, "cart_total", "pricing.py"),
            (WITH_CONTRACT, "cart_total", "shop/pricing.py"),
            ("tax.py::total#aaaaaaaa", "total", "tax.py"),
        ],
    )
    db.execute("INSERT INTO contracts VALUES (?)", [WITH_CONTRACT])
    yield db
    db.close()


class TestContractGetSuggestions:
    def test_the_function_asked_for_is_never_suggested(self, conn):
        assert ASKED not in contract_suggestions(conn, ASKED)

    def test_the_suggestions_are_functions_that_have_a_contract(self, conn):
        assert contract_suggestions(conn, ASKED) == [WITH_CONTRACT]

    def test_the_mcp_tool_gets_the_same_suggestions(self, conn):
        # the MCP `contract_get` uses this same wrapper (mcp_server imports it as `_contract_similar_functions`)
        assert contract_suggestions(conn, ASKED) == find_similar_functions(conn, ASKED, with_contract=True)

    def test_without_a_contract_in_scope_nothing_is_suggested(self, conn):
        assert contract_suggestions(conn, "util.py::zzz#00000000") == []

    def test_the_other_commands_keep_listing_every_similar_function(self, conn):
        # `deps get`, `source get` and the rest do not ask for a contract: the asked id is a candidate there, as before
        assert ASKED in find_similar_functions(conn, ASKED)
