"""Tests for `drspec source get`.

The commands run in this process on a database held in memory (`kept_duckdb`): what is checked is what `source get` answers for the rows it
finds, not that a file reaches a disk. The project folder is the working folder (`project`); no `init` is run."""

import json

import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.db import get_connection, init_schema, insert_artifact

runner = CliRunner()


def _store(conn, function_id: str, signature: str, body: str, language: str, start_line: int, end_line: int, code_hash: str) -> None:
    path, name = function_id.split("::")
    insert_artifact(
        conn, function_id=function_id, file_path=path, function_name=name, signature=signature, body=body,
        code_hash=code_hash, language=language, start_line=start_line, end_line=end_line,
    )


def _get(function_id: str):
    result = runner.invoke(app, ["--json", "source", "get", function_id])
    return result, json.loads(result.output)


@pytest.fixture
def project(tmp_path, monkeypatch, kept_duckdb, cached_cli_command):
    """The working folder of a project whose database is initialised, and its open connection (the commands see the same database)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "_drspec").mkdir()
    connection = get_connection(tmp_path / "_drspec" / "contracts.db")
    init_schema(connection)
    yield connection
    connection.close()


class TestSourceGetCommand:
    def test_get_requires_init(self, tmp_path, monkeypatch, kept_duckdb, cached_cli_command):
        monkeypatch.chdir(tmp_path)  # a folder with no `_drspec`
        result, response = _get("src/test.py::func")

        assert result.exit_code == 1
        assert response["success"] is False
        assert response["error"]["code"] == "DB_NOT_INITIALIZED"

    def test_get_invalid_function_id_no_separator(self, project):
        result, response = _get("invalid_id")

        assert result.exit_code == 1
        assert response["success"] is False
        assert response["error"]["code"] == "INVALID_FUNCTION_ID"
        assert "::" in response["error"]["message"]

    def test_get_invalid_function_id_empty_parts(self, project):
        for function_id in ("::func", "src/test.py::"):
            result, response = _get(function_id)
            assert result.exit_code == 1
            assert response["error"]["code"] == "INVALID_FUNCTION_ID"

    def test_get_function_not_found(self, project):
        result, response = _get("src/test.py::nonexistent")

        assert result.exit_code == 1
        assert response["success"] is False
        assert response["error"]["code"] == "FUNCTION_NOT_FOUND"
        assert "suggestions" in response["error"]["details"]

    def test_get_function_not_found_with_suggestions(self, project):
        _store(
            project, "src/utils.py::helper_func", "def helper_func(x: int) -> int:",
            "def helper_func(x: int) -> int:\n    return x + 1", "python", 10, 12, "hash1",
        )

        result, response = _get("src/other.py::helper")

        assert result.exit_code == 1
        assert response["error"]["code"] == "FUNCTION_NOT_FOUND"
        assert "src/utils.py::helper_func" in response["error"]["details"]["suggestions"]

    def test_get_success(self, project):
        body = """def calculate_total(items: list) -> float:
    \"\"\"Calculate the total price of items.\"\"\"
    total = 0.0
    for item in items:
        total += item.price
    return total"""
        _store(
            project, "src/payments/calc.py::calculate_total", "def calculate_total(items: list) -> float:",
            body, "python", 45, 51, "hash123",
        )

        result, response = _get("src/payments/calc.py::calculate_total")

        assert result.exit_code == 0
        assert response["success"] is True
        data = response["data"]
        assert data["function_id"] == "src/payments/calc.py::calculate_total"
        assert data["file_path"] == "src/payments/calc.py"
        assert data["function_name"] == "calculate_total"
        assert data["language"] == "python"
        assert data["start_line"] == 45
        assert data["end_line"] == 51
        assert data["signature"] == "def calculate_total(items: list) -> float:"
        assert "calculate_total" in data["body"]
        assert data["hints"] == []

    def test_get_with_invariant_hints_python(self, project):
        body = """def reconcile(pending, posted):
    \"\"\"Reconcile transactions.\"\"\"
    # @invariant: No duplicate transaction IDs in output
    result = []
    seen = set()
    # @invariant: Sum of amounts must equal input sum
    for tx in pending:
        if tx.id not in seen:
            result.append(tx)
            seen.add(tx.id)
    return result"""
        _store(project, "src/reconcile.py::reconcile", "def reconcile(pending, posted):", body, "python", 10, 21, "hash456")

        result, response = _get("src/reconcile.py::reconcile")

        assert result.exit_code == 0
        assert response["success"] is True
        hints = response["data"]["hints"]
        assert len(hints) == 2
        assert hints[0]["line"] == 12  # start_line (10) + line index (2)
        assert hints[0]["text"] == "No duplicate transaction IDs in output"
        assert hints[1]["line"] == 15  # start_line (10) + line index (5)
        assert hints[1]["text"] == "Sum of amounts must equal input sum"

    def test_get_with_invariant_hints_javascript(self, project):
        body = """function validate(input) {
    // @invariant: Input must be non-null
    if (!input) throw new Error('Invalid');
    /* @invariant: Return value is always positive */
    return Math.abs(input);
}"""
        _store(project, "src/utils.js::validate", "function validate(input)", body, "javascript", 1, 6, "hash789")

        result, response = _get("src/utils.js::validate")

        assert result.exit_code == 0
        hints = response["data"]["hints"]
        assert len(hints) == 2
        assert hints[0]["text"] == "Input must be non-null"
        assert hints[1]["text"] == "Return value is always positive"

    def test_get_with_invariant_hints_cpp(self, project):
        body = """int process(int* arr, int size) {
    // @invariant: arr must not be null
    if (!arr) return -1;
    // @invariant: size must be positive
    int sum = 0;
    for (int i = 0; i < size; i++) {
        sum += arr[i];
    }
    return sum;
}"""
        _store(project, "src/processor.cpp::process", "int process(int* arr, int size)", body, "cpp", 20, 29, "hash_cpp")

        result, response = _get("src/processor.cpp::process")

        assert result.exit_code == 0
        hints = response["data"]["hints"]
        assert len(hints) == 2
        assert hints[0]["text"] == "arr must not be null"
        assert hints[1]["text"] == "size must be positive"

    def test_get_no_hints_when_none_present(self, project):
        body = """def simple_func():
    # This is a regular comment
    \"\"\"Just a docstring.\"\"\"
    return 42"""
        _store(project, "src/simple.py::simple_func", "def simple_func():", body, "python", 1, 4, "hash_simple")

        result, response = _get("src/simple.py::simple_func")

        assert result.exit_code == 0
        assert response["data"]["hints"] == []

    def test_get_case_insensitive_invariant(self, project):
        body = """def test():
    # @INVARIANT: uppercase hint
    # @Invariant: mixed case hint
    pass"""
        _store(project, "src/test.py::test", "def test():", body, "python", 1, 4, "hash_case")

        result, response = _get("src/test.py::test")

        assert result.exit_code == 0
        hints = response["data"]["hints"]
        assert len(hints) == 2
        assert hints[0]["text"] == "uppercase hint"
        assert hints[1]["text"] == "mixed case hint"

    def test_get_help(self):
        result = runner.invoke(app, ["source", "get", "--help"])
        assert result.exit_code == 0
        assert "function_id" in result.stdout.lower()
        assert "filepath::name#hash" in result.stdout.lower()


BIG_BODY = "\n".join(f"step{index}()" if 0 < index < 19 else ("def big():" if index == 0 else "return 0") for index in range(20))
BIG = "src/e.py::big#00000001"


class TestTheOptions:
    """`--lines`, `--max-lines`, `--signature-only`, several ids and `--format compact` (`core/source_view.py`). One id with no option is
    the whole text, as before (the class above)."""

    @pytest.fixture
    def big(self, project):
        _store(project, BIG, "def big():", BIG_BODY, "python", 6, 25, "h1")
        return BIG

    def test_lines_prints_the_range_numbered_as_in_the_file(self, big):
        result = runner.invoke(app, ["source", "get", big, "--lines", "8-9"])
        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == [big, "Lines 8-9 of 20 (the function is lines 6-25)", "8  step2()", "9  step3()"]

    def test_a_range_outside_the_function_is_an_error_that_names_the_valid_range(self, big):
        result = runner.invoke(app, ["source", "get", big, "--lines", "30-31"])
        assert result.exit_code == 1
        assert "lines 30-31 are outside" in result.output and "lines 6-25" in result.output

    def test_max_lines_keeps_the_head_and_the_tail_with_one_marker(self, big):
        result = runner.invoke(app, ["source", "get", big, "--max-lines", "10"])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        assert lines[2] == "6  def big():" and lines[-1] == "25  return 0"
        assert [line for line in lines if line.startswith("...")] == ["... 10 lines omitted (use --lines to read them) ..."]

    def test_signature_only_is_the_header_block_and_no_body(self, big):
        result = runner.invoke(app, ["source", "get", big, "--signature-only"])
        assert result.exit_code == 0, result.output
        assert "Signature: def big():" in result.output and "End Line: 25" in result.output
        assert "step" not in result.output

    def test_several_ids_are_answered_in_order_and_an_unknown_one_is_its_own_error(self, big):
        result = runner.invoke(app, ["source", "get", big, "src/e.py::nope#00000000", big, "--lines", "6"])
        assert result.exit_code == 1  # (one ID failed)
        blocks = result.output.split("\n\n")
        assert blocks[0].startswith(big) and "error:" in blocks[1] and "nope" in blocks[1] and blocks[2].startswith(big)

    def test_json_of_several_ids_is_a_list_under_functions(self, big):
        result = runner.invoke(app, ["--json", "source", "get", big, "src/e.py::nope#00000000"])
        data = json.loads(result.output)["data"]
        assert [entry["function_id"] for entry in data["functions"]] == [big, "src/e.py::nope#00000000"]
        assert data["functions"][0]["lines"] == "6-25" and "error" in data["functions"][1]

    def test_json_of_one_id_with_a_range_adds_the_view_keys(self, big):
        data = json.loads(runner.invoke(app, ["--json", "source", "get", big, "--lines", "8-9"]).output)["data"]
        assert data["lines"] == "8-9" and data["total_lines"] == 20 and data["omitted_lines"] == 0
        assert data["body"] == "step2()\nstep3()"

    def test_json_of_one_id_with_no_option_keeps_its_keys(self, big):
        data = json.loads(runner.invoke(app, ["--json", "source", "get", big]).output)["data"]
        assert "lines" not in data and "total_lines" not in data and "omitted_lines" not in data

    def test_compact_is_the_compact_form_when_it_is_shorter_and_the_text_otherwise(self, big):
        text = runner.invoke(app, ["source", "get", big, big]).output
        result = runner.invoke(app, ["source", "get", big, big, "--format", "compact"])
        assert result.exit_code == 0, result.output
        assert len(result.output) <= len(text)
        assert result.output == text or result.output.splitlines()[0] == "~S"

    def test_an_invalid_range_is_refused_before_any_lookup(self, big):
        result = runner.invoke(app, ["source", "get", big, "--lines", "x-y"])
        assert result.exit_code == 1 and "--lines is a range" in result.output


class TestTheFullOption:
    """`--full` is the whole body, which the CLI gives without it too (the MCP default cap does not reach the CLI); it does not go with a
    shape option."""

    BODY = "\n".join(f"step{index}()" if 0 < index < 151 else ("def long():" if index == 0 else "return 0") for index in range(152))

    @pytest.fixture
    def long(self, project):
        _store(project, "src/a.py::long", "def long():", self.BODY, "python", 6, 157, "h1")
        return "src/a.py::long"

    def test_full_gives_the_same_whole_text_as_no_option(self, long):
        plain = runner.invoke(app, ["source", "get", long])
        full = runner.invoke(app, ["source", "get", long, "--full"])
        assert plain.exit_code == 0 and full.exit_code == 0
        assert full.output == plain.output and "omitted" not in full.output

    def test_full_does_not_go_with_a_shape_option(self, long):
        result = runner.invoke(app, ["--json", "source", "get", long, "--full", "--lines", "1-2"])
        assert result.exit_code == 1 and "--full is the whole body" in result.output
