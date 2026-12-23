"""`refs get` for Python: the accesses of a member name, read from the project's files at query time (nothing stored). A `self`/`cls` access of
a method whose class declares the name is resolved to the class; any other receiver is unresolved (with its text and the reason). Written
as a read (`read`), a write (`write`), an augmented assignment (`readwrite`) or a `del` (`delete`); a method call is not an access; a file
with a syntax error is left out and named; a file without the `.NAME` text is never parsed. In memory: a kept DuckDB project, scanned once."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.parsers.python_parser import PythonParser

pytestmark = pytest.mark.unit

runner = CliRunner()

MODELS = (
    "class Tasks:\n"
    "    convert_mesh_task_id = None\n"
    "\n\n"
    "class File:\n"
    "    tasks = None\n"
    '    name = ""\n'
    "\n"
    "    def rename(self, n):\n"
    "        self.name = n\n"
    "        return self.name\n"
    "\n"
    "    def refresh(self):\n"
    "        return 1\n"
)
USE = (
    "def start(job):\n"
    '    db_file = File.objects(name="a").first()\n'
    "    db_file.tasks.convert_mesh_task_id = job\n"
    "    if db_file.tasks.convert_mesh_task_id:\n"
    "        return db_file.name\n"
)
COUNTER = (
    "class Counter:\n"
    "    count = 0\n"
    "\n"
    "    def bump(self):\n"
    "        self.count += 1\n"
    "        x = self.count()\n"
    "        del self.count\n"
    "        return x\n"
    "\n"
    "\n"
    "print(Counter.count)\n"
)
BROKEN = "def broken(:\n    db.convert_mesh_task_id = 1\n"


@pytest.fixture
def project(kept_project):
    (kept_project / "src").mkdir()
    (kept_project / "src" / "models.py").write_text(MODELS)
    (kept_project / "src" / "use.py").write_text(USE)
    (kept_project / "src" / "counter.py").write_text(COUNTER)
    (kept_project / "src" / "broken.py").write_text(BROKEN)
    (kept_project / "src" / "plain.py").write_text("x = 1\n")
    assert runner.invoke(app, ["--json", "scan", "."]).exit_code == 0
    return kept_project


def _refs(*args: str) -> dict:
    result = runner.invoke(app, ["--json", "refs", "get", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["data"]


def _owner_accesses(data: dict, owner: str) -> list:
    return [access for entry in data["owners"] if entry["owner_class"] == owner for file in entry["files"] for function in file["functions"] for access in function["accesses"]]


def _unresolved_lines(data: dict) -> list:
    return [(function["file_path"], line["line"], line["kind"], line["receiver"], line["reason"]) for function in data["unresolved"]["functions"] for line in function["lines"]]


class TestTheRepro:
    def test_the_self_accesses_are_resolved_to_the_class(self, project):
        accesses = _owner_accesses(_refs("File::name", "--unresolved", "full"), "File")
        assert sorted((a["kind"], a["line"]) for a in accesses) == [("read", 11), ("write", 10)]

    def test_the_other_receivers_are_unresolved_with_their_text_and_the_reason(self, project):
        data = _refs("convert_mesh_task_id", "--unresolved", "full")
        assert data["owners"] == []
        assert sorted(_unresolved_lines(data)) == [("src/use.py", 3, "write", "db_file.tasks", "receiver_untyped"), ("src/use.py", 4, "read", "db_file.tasks", "receiver_untyped")]

    def test_a_receiver_that_is_not_self_is_unresolved_for_the_owned_name_too(self, project):
        data = _refs("File::name", "--unresolved", "full")
        assert ("src/use.py", 5, "read", "db_file", "receiver_untyped") in _unresolved_lines(data)


class TestTheKinds:
    def test_an_augmented_assignment_is_readwrite_and_a_del_is_delete(self, project):
        kinds = sorted((a["kind"], a["line"]) for a in _owner_accesses(_refs("Counter::count"), "Counter"))
        assert kinds == [("delete", 7), ("readwrite", 5)]

    def test_a_method_call_of_the_name_is_not_an_access(self, project):
        data = _refs("count", "--unresolved", "full")  # `self.count()` on line 6 is a call of the name, not an access
        lines = [(file_path, line) for file_path, line, *_rest in _unresolved_lines(data)]
        assert ("src/counter.py", 6) not in lines and ("src/counter.py", 11) in lines

    def test_the_kind_filter_writes_include_the_del_and_the_read_includes_the_readwrite(self, project):
        writes = sorted(a["kind"] for a in _owner_accesses(_refs("Counter::count", "--kind", "write"), "Counter"))
        reads = sorted(a["kind"] for a in _owner_accesses(_refs("Counter::count", "--kind", "read"), "Counter"))
        assert writes == ["delete", "readwrite"] and reads == ["readwrite"]


class TestTheModuleLevelAndTheSkippedFile:
    def test_a_module_level_access_has_no_function_of_its_own(self, project):
        data = _refs("Counter::count", "--unresolved", "full")
        assert ("src/counter.py", 11, "read", "Counter", "receiver_untyped") in _unresolved_lines(data)
        module = next(f for f in data["unresolved"]["functions"] if f["file_path"] == "src/counter.py" and f["function_id"].endswith("(module level)"))
        assert module["function_name"] == "(module level)"

    def test_a_file_with_a_syntax_error_is_left_out_and_named(self, project):
        data = _refs("convert_mesh_task_id")
        assert all(function["file_path"] != "src/broken.py" for function in data["unresolved"].get("functions", []))
        assert "src/broken.py" in data["python_note"] and data["python"]["files_parsed"] == 2


class TestThePreFilter:
    def test_a_file_without_the_text_is_never_parsed(self, project, monkeypatch):
        parsed: list[str] = []
        real = PythonParser.member_accesses

        def counting(self, source_code, name):
            parsed.append(source_code)
            return real(self, source_code, name)

        monkeypatch.setattr(PythonParser, "member_accesses", counting)
        data = _refs("convert_mesh_task_id")
        # use.py and broken.py hold `.convert_mesh_task_id`; models.py, counter.py and plain.py do not: five files, two parsed
        assert len(parsed) == 2 and data["python"]["files_parsed"] == 2 and data["python"]["files_without_name"] == 3
        assert all("convert_mesh_task_id" in text for text in parsed)

    def test_a_path_prefix_keeps_the_files_under_it(self, project):
        data = _refs("convert_mesh_task_id", "--path-prefix", "src/models")
        assert data["total_accesses"] == 0 and data["unresolved"]["count"] == 0
