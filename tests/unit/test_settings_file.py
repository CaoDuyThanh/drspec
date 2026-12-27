"""The settings file `_drspec/config.toml`: precedence, reload on an edit, edits that keep the comments, the built-in parser (the same tests run
against it), a broken line, the one-time migration out of the database (its backup and its re-run), and a deleted database.
In memory, except the migration tests, which make a small DuckDB file in their own folder (the backup and the rows are the subject)."""

from __future__ import annotations

import os

import pytest

from drspec.core import settings as settings_module
from drspec.core.settings import (
    SettingError,
    config_path,
    get_setting,
    parse_document,
    problems_of,
    read_all_settings,
    reset_setting,
    set_setting,
    snapshot,
    value_of,
)

pytestmark = pytest.mark.unit

COMMENTED = """# my settings: kept as I wrote them
[scan]
include = "gen"   # generated folders people read

[worker]
# how often the worker looks
poll_interval = 30.0
rescan_budget = 200

[embedding]
enabled = false
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "_drspec").mkdir()
    return tmp_path / "_drspec" / "contracts.db"  # (the database path; no file is made at it)


@pytest.fixture(params=["library", "builtin"])
def parser(request, monkeypatch):
    """Every test that reads or writes the file runs twice: with the library parser (`tomllib` / `tomli`) and with the built-in one (the
    library is forced away: `_library_loads` answers None, as in an environment with neither)."""
    if request.param == "builtin":
        monkeypatch.setattr(settings_module, "_library_loads", lambda: None)
    return request.param


def write(project, text):
    """The settings file of `project`, written by hand the way an editor saves it: a new file replaces the old one (a new inode)."""
    path = config_path(project)
    temporary = path.with_name(path.name + ".edit")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return path


class TestPrecedence:
    def test_the_file_beats_the_default_and_the_environment_beats_the_file(self, project, parser, monkeypatch):
        monkeypatch.delenv("DRSPEC_FORMAT", raising=False)
        write(project, "[output]\nformat = \"text\"\n")
        assert value_of("output.format", project, environ={}) == ("text", "file")
        assert value_of("output.format", project, environ={"DRSPEC_FORMAT": "json"}) == ("json", "environment")
        assert value_of("worker.poll_interval", project, environ={}) == (60.0, "default")

    def test_an_invalid_environment_value_is_not_used_and_the_file_is_(self, project, parser):
        write(project, "[output]\nformat = \"text\"\n")
        assert value_of("output.format", project, environ={"DRSPEC_FORMAT": "yaml"}) == ("text", "file")


class TestReloadOnAnEdit:
    def test_an_edit_by_hand_is_seen_by_the_next_read(self, project, parser):
        write(project, "[worker]\npoll_interval = 30\n")
        assert get_setting(project, "worker.poll_interval") == 30.0
        write(project, "[worker]\npoll_interval = 45\n")
        assert get_setting(project, "worker.poll_interval") == 45.0

    def test_an_unchanged_file_is_not_parsed_again(self, project, parser, monkeypatch):
        write(project, "[worker]\npoll_interval = 30\n")
        calls = []
        real = settings_module.parse_document
        monkeypatch.setattr(settings_module, "parse_document", lambda text: (calls.append(1), real(text))[1])
        for _ in range(5):
            read_all_settings(project)
        assert len(calls) == 1  # the first read parses; the next ones see the same modified time and size: one stat call each

    def test_a_file_that_is_removed_restores_the_defaults(self, project, parser):
        path = write(project, "[worker]\npoll_interval = 30\n")
        assert get_setting(project, "worker.poll_interval") == 30.0
        path.unlink()
        assert get_setting(project, "worker.poll_interval") == 60.0


class TestEditsKeepTheFile:
    def test_a_change_touches_only_its_line(self, project, parser):
        write(project, COMMENTED)
        set_setting(project, "worker.poll_interval", 15)
        expected = COMMENTED.replace("poll_interval = 30.0", "poll_interval = 15.0")
        assert config_path(project).read_text() == expected  # the comments and the order are the person's

    def test_a_trailing_comment_on_the_line_is_kept(self, project, parser):
        write(project, COMMENTED)
        set_setting(project, "scan.include", "src,vendor")
        assert 'include = "src,vendor"   # generated folders people read' in config_path(project).read_text()

    def test_a_new_key_goes_under_its_section_and_a_new_section_at_the_end(self, project, parser):
        write(project, COMMENTED)
        set_setting(project, "worker.rescan_budget", 300)  # (already there: changed in place)
        set_setting(project, "worker.yield_ms", 80)  # (a new key in an existing section: appended under it)
        set_setting(project, "usage.search_weight", 2.5)  # (a new section: appended at the end)
        text = config_path(project).read_text()
        assert text.index("yield_ms = 80") < text.index("[embedding]")  # under [worker], before the next section
        assert text.endswith("[usage]\nsearch_weight = 2.5\n")

    def test_reset_removes_only_the_line_of_the_key(self, project, parser):
        write(project, COMMENTED)
        assert reset_setting(project, "worker.poll_interval") == 60.0
        expected = COMMENTED.replace("poll_interval = 30.0\n", "")
        assert config_path(project).read_text() == expected
        assert get_setting(project, "worker.poll_interval") == 60.0

    def test_the_first_change_writes_the_three_line_header(self, project, parser):
        set_setting(project, "embedding.enabled", False)
        lines = config_path(project).read_text().splitlines()
        assert lines[:3] == list(settings_module.HEADER)
        assert lines[-2:] == ["[embedding]", "enabled = false"]


class TestValidation:
    def test_a_value_that_does_not_fit_leaves_the_file_alone(self, project, parser):
        write(project, COMMENTED)
        before = config_path(project).read_text()
        for key, value in (("worker.poll_interval", 0), ("embedding.cpu_percent", 101), ("trace.level", "bogus"), ("nope", 1)):
            with pytest.raises(SettingError):
                set_setting(project, key, value)
        assert config_path(project).read_text() == before

    def test_a_value_that_does_not_fit_creates_no_file(self, project, parser):
        with pytest.raises(SettingError):
            set_setting(project, "worker.poll_interval", "abc")
        assert not config_path(project).exists()


class TestABrokenFile:
    BROKEN = "[worker]\npoll_interval = 30\nthis line is nothing\nrescan_budget = 300\n\n[embedding]\nenabled = \"maybe\"\n"

    def test_the_broken_line_is_named_and_the_rest_still_applies(self, project, parser):
        write(project, self.BROKEN)
        messages = problems_of(project)
        assert any(f"{config_path(project)}, line 3:" in message for message in messages)
        assert any(f"{config_path(project)}, line 7:" in message and "embedding.enabled expects bool" in message for message in messages)  # a value of the wrong type
        assert get_setting(project, "worker.poll_interval") == 30.0  # the good line still counts
        assert get_setting(project, "worker.rescan_budget") == 300
        assert get_setting(project, "embedding.enabled") is True  # the key with the wrong value takes its default

    def test_a_key_set_twice_is_a_problem_and_its_first_value_is_kept(self, project, parser):
        write(project, "[worker]\npoll_interval = 30\npoll_interval = 45\n")
        assert any("poll_interval is set twice" in message for message in problems_of(project))
        assert get_setting(project, "worker.poll_interval") == 30.0

    def test_an_unknown_setting_is_a_problem_not_a_crash(self, project, parser):
        write(project, "[worker]\nnot_a_setting = 1\n")
        assert any("unknown setting 'worker.not_a_setting'" in message for message in problems_of(project))
        assert read_all_settings(project)["worker.poll_interval"] == 60.0

    def test_a_file_that_cannot_be_read_is_a_problem_and_the_defaults_are_used(self, project, parser):
        path = config_path(project)
        path.mkdir()  # (a folder where the file should be: it cannot be read as a file)
        assert problems_of(project) and "cannot be read" in problems_of(project)[0]
        assert get_setting(project, "worker.poll_interval") == 60.0


class TestTheBuiltInParser:
    def test_it_reads_sections_strings_numbers_booleans_and_comments(self, monkeypatch):
        monkeypatch.setattr(settings_module, "_library_loads", lambda: None)
        document = parse_document(
            "[scan]\ninclude = 'gen' # literal\nignore = \"a\\\"b\"\n\n[worker]\npoll_interval = 1_5.5\nrescan_budget = 12\n[embedding]\nenabled = true\n"
        )
        assert document.values == {
            "scan.include": ("gen", 2), "scan.ignore": ('a"b', 3), "worker.poll_interval": (15.5, 6),
            "worker.rescan_budget": (12, 7), "embedding.enabled": (True, 9),
        }
        assert document.problems == []

    def test_a_line_it_cannot_read_is_reported_with_its_line(self, monkeypatch):
        monkeypatch.setattr(settings_module, "_library_loads", lambda: None)
        document = parse_document("[worker]\npoll_interval = [1, 2]\nrescan_budget = 3\n")
        assert document.problems == [(2, "worker.poll_interval: a value must be a string, a number or true or false")]
        assert document.values == {"worker.rescan_budget": (3, 3)}

    def test_a_string_that_is_not_closed_is_reported(self, monkeypatch):
        monkeypatch.setattr(settings_module, "_library_loads", lambda: None)
        assert parse_document("[scan]\ninclude = \"gen\n").problems[0][0] == 2

    def test_the_library_and_the_built_in_parser_give_the_same_values(self, monkeypatch):
        text = "[scan]\ninclude = \"gen\"\n[worker]\npoll_interval = 30.0\nrescan_budget = 12\n[embedding]\nenabled = false\n"
        library = {key: value for key, (value, _line) in parse_document(text).values.items()}
        monkeypatch.setattr(settings_module, "_library_loads", lambda: None)
        built_in = {key: value for key, (value, _line) in parse_document(text).values.items()}
        assert library == built_in == {"scan.include": "gen", "worker.poll_interval": 30.0, "worker.rescan_budget": 12, "embedding.enabled": False}


class TestTheMigration:
    """The settings rows of an old database move into the file once. The database is a small DuckDB file in the test's own folder."""

    @pytest.fixture
    def old_database(self, tmp_path):
        import duckdb

        db = tmp_path / "_drspec" / "contracts.db"
        db.parent.mkdir()
        connection = duckdb.connect(str(db))  # pattern-ok: duckdb-file the migration reads, and backs up, a real database file in the test's own folder
        connection.execute("CREATE TABLE config (key VARCHAR PRIMARY KEY, value VARCHAR)")
        connection.execute("INSERT INTO config VALUES ('setting:scan.include', '\"gen\"'), ('setting:worker.poll_interval', '60.0'), ('scan:file:a.py', 'internal')")
        connection.close()
        return db

    def test_the_non_default_settings_move_to_the_file_with_a_note_and_the_rows_go(self, old_database, parser):
        from drspec.core.settings_migration import migrate_from_database

        report = migrate_from_database(old_database)

        assert "moved 1 setting(s)" in report and "backup:" in report
        text = config_path(old_database).read_text()
        assert "# moved from the database" in text and 'include = "gen"' in text
        assert "poll_interval" not in text  # its default is not written
        import duckdb

        connection = duckdb.connect(str(old_database), read_only=True)  # pattern-ok: duckdb-file the migration reads, and backs up, a real database file in the test's own folder
        assert connection.execute("SELECT key FROM config ORDER BY key").fetchall() == [("scan:file:a.py",)]  # the internal row stays
        connection.close()

    def test_a_backup_is_taken_in_a_new_folder_and_a_second_run_does_nothing(self, old_database, parser):
        from drspec.core.settings_migration import migrate_from_database

        migrate_from_database(old_database)
        backups = list((old_database.parent / "backups").iterdir())
        assert len(backups) == 1 and (backups[0] / old_database.name).exists()
        before = config_path(old_database).read_text()
        assert migrate_from_database(old_database) == ""  # the file exists: nothing to do
        assert config_path(old_database).read_text() == before
        assert len(list((old_database.parent / "backups").iterdir())) == 1

    def test_a_failed_write_leaves_the_database_as_it_was_and_says_so(self, old_database, parser, monkeypatch):
        from drspec.core import settings_migration

        def broken(path, text):
            raise OSError("disk full")

        monkeypatch.setattr(settings_migration, "write_text", broken)
        report = settings_migration.migrate_from_database(old_database)

        assert "the database is unchanged" in report and "disk full" in report
        assert not config_path(old_database).exists()
        import duckdb

        connection = duckdb.connect(str(old_database), read_only=True)  # pattern-ok: duckdb-file the migration reads, and backs up, a real database file in the test's own folder
        assert connection.execute("SELECT count(*) FROM config WHERE key LIKE 'setting:%'").fetchone()[0] == 2
        connection.close()


class TestADeletedDatabase:
    def test_the_settings_still_apply_when_the_database_is_deleted(self, project, parser):
        set_setting(project, "worker.poll_interval", 30)
        assert get_setting(project, "worker.poll_interval") == 30.0
        project.unlink(missing_ok=True)  # (the database is not there at all: the settings file is beside it)
        assert get_setting(project, "worker.poll_interval") == 30.0
        assert snapshot(project).values == {"worker.poll_interval": 30.0}
