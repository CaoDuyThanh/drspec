"""`drspec init` and its .gitignore step: `--no-gitignore` leaves the file alone (CLI and MCP), and the `Gitignore:` line says what was
done, saying 'tracked' only when git tracks the file. In memory: the init runs with the kept DuckDB, the worker start and the git check
are patched, so no process starts and no database file is written."""

from __future__ import annotations

import json
import re

import pytest
from typer.testing import CliRunner

from drspec.cli.app import app
from drspec.cli.commands import init as init_module
from drspec.cli.commands.init import GITIGNORE_ENTRY, GITIGNORE_LEFT_ALONE, apply_gitignore, describe_gitignore

pytestmark = pytest.mark.unit

runner = CliRunner()


@pytest.fixture
def project(tmp_path, monkeypatch, kept_duckdb, cached_cli_command):
    """An empty folder for `init`: its database is the kept in-memory one, the worker is not started, and git tracks nothing."""
    monkeypatch.setattr(init_module, "start_indexing", lambda db_path: {"started": False})
    monkeypatch.setattr(init_module, "is_tracked", lambda root, name: False)
    return tmp_path


def _init(root, *flags: str, json_output: bool = False):
    prefix = ["--json"] if json_output else []
    return runner.invoke(app, [*prefix, "init", "--no-ide", "--non-interactive", "--project-root", str(root), *flags])  # pattern-ok: init-for-setup what init does to .gitignore is the objective; the database is the kept in-memory one


class TestTheGitignoreLine:
    def test_a_new_entry_names_the_file_and_the_line_and_how_to_skip_it(self, tmp_path, monkeypatch):
        monkeypatch.setattr(init_module, "is_tracked", lambda root, name: False)
        assert describe_gitignore(tmp_path, True) == f"added '{GITIGNORE_ENTRY}' to .gitignore (use --no-gitignore to skip)"

    def test_a_tracked_file_says_tracked(self, tmp_path, monkeypatch):
        monkeypatch.setattr(init_module, "is_tracked", lambda root, name: name == ".gitignore")
        assert describe_gitignore(tmp_path, True) == f"added '{GITIGNORE_ENTRY}' to .gitignore (tracked file; use --no-gitignore to skip)"

    def test_an_entry_that_was_already_there_is_said(self, tmp_path):
        assert describe_gitignore(tmp_path, False) == f"already has '{GITIGNORE_ENTRY}'"


class TestApplyGitignore:
    def test_skip_leaves_an_existing_file_as_it_was(self, tmp_path):
        (tmp_path / ".gitignore").write_text("node_modules/\n")
        assert apply_gitignore(tmp_path, skip=True) == (False, GITIGNORE_LEFT_ALONE)
        assert (tmp_path / ".gitignore").read_text() == "node_modules/\n"

    def test_skip_creates_no_file(self, tmp_path):
        assert apply_gitignore(tmp_path, skip=True) == (False, GITIGNORE_LEFT_ALONE)
        assert not (tmp_path / ".gitignore").exists()

    def test_by_default_the_entry_is_added_and_the_text_says_so(self, tmp_path, monkeypatch):
        monkeypatch.setattr(init_module, "is_tracked", lambda root, name: False)
        updated, text = apply_gitignore(tmp_path, skip=False)
        assert updated is True and (tmp_path / ".gitignore").read_text() == f"{GITIGNORE_ENTRY}\n"
        assert text == f"added '{GITIGNORE_ENTRY}' to .gitignore (use --no-gitignore to skip)"


class TestTheInitCommand:
    def test_no_gitignore_does_not_create_or_change_the_file(self, project):
        result = _init(project, "--no-gitignore", json_output=True)
        data = json.loads(result.output)["data"]
        assert result.exit_code == 0, result.output
        assert not (project / ".gitignore").exists()
        assert data["gitignore_updated"] is False and data["gitignore"] == GITIGNORE_LEFT_ALONE

    def test_no_gitignore_says_left_alone_in_the_text(self, project):
        result = _init(project, "--no-gitignore")
        assert result.exit_code == 0, result.output
        assert f"Gitignore: {GITIGNORE_LEFT_ALONE}" in result.output
        assert "Gitignore Updated" not in result.output

    def test_the_default_says_what_it_added_once_and_the_json_keeps_the_boolean(self, project):
        result = _init(project)
        assert result.exit_code == 0, result.output
        assert f"Gitignore: added '{GITIGNORE_ENTRY}' to .gitignore (use --no-gitignore to skip)" in result.output
        assert "Gitignore Updated" not in result.output
        assert (project / ".gitignore").read_text().count(GITIGNORE_ENTRY) == 1

    def test_the_json_of_the_default_keeps_the_boolean(self, project):
        result = _init(project, json_output=True)
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)["data"]
        assert data["gitignore_updated"] is True and "Gitignore Updated" not in result.output

    def test_the_help_documents_the_flag_and_says_no_ide_keeps_the_gitignore_edit(self):
        # the command's own help (its callback's options): nothing runs; the box drawing of the help is taken out to read the sentences
        text = " ".join(re.sub(r"[│╭╮╰╯─]+", " ", runner.invoke(init_module.app, ["--help"]).output).split())
        assert "--no-gitignore" in text
        assert "it does not skip the .gitignore edit" in text


class TestTheMcpTool:
    @staticmethod
    def _call(tmp_path, **arguments):
        from drspec.mcp_server import _tool_init

        return _tool_init(tmp_path / "unused.db", {"project_root": str(tmp_path), "no_index": True, **arguments})

    def test_no_gitignore_leaves_the_file_alone(self, project):
        data, is_error = self._call(project, no_gitignore=True)
        assert not is_error and data["gitignore"] == GITIGNORE_LEFT_ALONE and data["gitignore_updated"] is False
        assert not (project / ".gitignore").exists()

    def test_the_default_adds_the_entry_and_says_so(self, project):
        data, is_error = self._call(project)
        assert not is_error and data["gitignore_updated"] is True
        assert data["gitignore"] == f"added '{GITIGNORE_ENTRY}' to .gitignore (use --no-gitignore to skip)"
        assert GITIGNORE_ENTRY in (project / ".gitignore").read_text()

    def test_the_schema_lists_no_gitignore(self):
        from drspec.mcp_server import _TOOLS

        init_tool = next(tool for tool in _TOOLS if tool["name"] == "init")
        assert init_tool["inputSchema"]["properties"]["no_gitignore"]["type"] == "boolean"
