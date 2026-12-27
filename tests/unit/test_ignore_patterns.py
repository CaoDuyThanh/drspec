"""`scan.ignore` patterns: the match function of core/ignore_patterns.py (pure) and one listing of a temp tree that uses it (no git,
no init, no database)."""

from __future__ import annotations

import pytest

from drspec.core.ignore_patterns import Rules, bad_entries, ignored, parse_entries
from drspec.core.project_files import list_project_files
from drspec.core.scanner import Scanner


@pytest.mark.parametrize(
    "setting, path, expected",
    [
        # a plain folder: everything below it, and only that folder
        ("docs/archive", "docs/archive/z.py", True),
        ("docs/archive", "docs/archive2/z.py", False),
        ("docs/archive", "docs/z.py", False),
        ("docs/archive", "x/docs/archive/z.py", False),
        # an exact file path
        ("keep/one.py", "keep/one.py", True),
        ("keep/one.py", "keep/one.py.bak", False),
        ("keep/one.py", "keep/two.py", False),
        # a glob with no `/`: a name at any depth
        ("*.pb.cc", "a/b/y.pb.cc", True),
        ("*.pb.cc", "y.pb.cc", True),
        ("*.pb.cc", "y.cc", False),
        ("gen*", "a/gen_out/x.py", True),
        # a plain name with no `/`: a file or folder of that name at any depth (as .gitignore does)
        ("generated", "generated/x.py", True),
        ("generated", "a/b/generated/x.py", True),
        ("generated", "a/generated_x.py", False),
        # `**/x/**`: the whole path, `**` across folders
        ("**/gen/**", "gen/x.cc", True),
        ("**/gen/**", "a/gen/x.cc", True),
        ("**/gen/**", "a/gen/b/x.cc", True),
        ("**/gen/**", "a/genx/x.cc", False),
        ("**/gen/**", "a/gen.cc", False),
        # `*` and `?` stay within one segment
        ("build/*.o", "build/x.o", True),
        ("build/*.o", "build/sub/x.o", False),
        ("file?.py", "file1.py", True),
        ("file?.py", "x/file2.py", True),
        ("file?.py", "file12.py", False),
        # `[ab]` is a set
        ("[ab].cc", "a.cc", True),
        ("[ab].cc", "b.cc", True),
        ("[ab].cc", "c.cc", False),
        # a trailing `/` means folders only
        ("build/", "a/build/x.py", True),
        ("build/", "build/x.py", True),
        ("build/", "build", False),
        # Windows separators count as `/`
        ("**/gen/**", "a\\gen\\x.cc", True),
        ("docs\\archive", "docs/archive/z.py", True),
        # empty entries are ignored; spaces around commas are trimmed
        ("docs/archive,,", "docs/archive/z.py", True),
        (",,", "keep.py", False),
        (" *.pb.cc , docs/archive ", "a/y.pb.cc", True),
        (" *.pb.cc , docs/archive ", "docs/archive/z.py", True),
        (" *.pb.cc , docs/archive ", "keep.py", False),
        ("", "keep.py", False),
    ],
)
def test_the_match_function(setting, path, expected):
    assert ignored(path, setting) is expected


SETTING = "*.pb.cc,**/gen/**,docs/archive"


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    """One small tree shared by the listing tests (no git, so the walk is the scanner's own)."""
    root = tmp_path_factory.mktemp("ignore_tree")
    for relative in ("a/gen/x.cc", "a/y.pb.cc", "docs/archive/z.py", "keep.py"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
    return root


class TestTheListing:
    def test_a_pattern_leaves_out_files_and_folders_and_the_rest_is_read(self, tree):
        listed = list_project_files(tree, Scanner(), (), {"scan.ignore": SETTING}, count_ignored=False)
        assert listed.files == ["keep.py"]
        assert listed.ignored == {"a/gen/x.cc", "a/y.pb.cc", "docs/archive/z.py"}

    def test_removing_the_setting_brings_them_back(self, tree):
        listed = list_project_files(tree, Scanner(), (), {}, count_ignored=False)
        assert listed.files == ["a/gen/x.cc", "a/y.pb.cc", "docs/archive/z.py", "keep.py"]
        assert listed.ignored == set()


class TestAMalformedEntry:
    def test_it_does_not_raise_and_the_other_entries_still_apply(self):
        assert ignored("a.py", "[z-a]") is False
        assert ignored("docs/archive/z.py", "[z-a],docs/archive") is True

    def test_the_problem_names_the_entry(self):
        problems = bad_entries("[z-a],docs/archive,*.pb.cc")
        assert len(problems) == 1 and '"[z-a]"' in problems[0]

    def test_the_listing_does_not_break(self, tree):
        listed = list_project_files(tree, Scanner(), (), {"scan.ignore": "[z-a],docs/archive"}, count_ignored=False)
        assert "docs/archive/z.py" in listed.ignored

    def test_the_settings_problems_name_it_once(self, tmp_path):
        from drspec.core.settings import problems_of, set_setting

        (tmp_path / "_drspec").mkdir()
        database = tmp_path / "_drspec" / "contracts.db"  # (a path: the settings file is beside it, nothing is opened)
        set_setting(database, "scan.ignore", "[z-a]")
        messages = [message for message in problems_of(database) if "scan.ignore" in message]
        assert len(messages) == 1 and '"[z-a]"' in messages[0]


class TestABracketIsNoWarning:
    def test_a_class_holding_a_bracket_compiles_without_a_warning(self):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error")  # a FutureWarning ("nested set") would raise here
            rules = Rules(parse_entries("[[]*"))
        assert rules.ignored("[a.py") is True
        assert rules.ignored("a.py") is False


class TestScanIgnoreWinsOverScanInclude:
    def test_a_folder_named_in_both_settings_is_left_out(self, tree):
        listed = list_project_files(
            tree, Scanner(), (), {"scan.include": "docs/archive", "scan.ignore": "docs/archive"}, count_ignored=False
        )
        assert "docs/archive/z.py" not in listed.files
        assert "docs/archive/z.py" in listed.ignored
