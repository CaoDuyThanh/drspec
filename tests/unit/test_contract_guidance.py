"""The guidance that tells a user's assistant when to run the contract workflow in a sub-agent, and how much per run: written into the
skill that `init --ide claude-code` installs and into the MCP server's instructions, from the numbers of one module."""

from __future__ import annotations

import json
import re
from io import StringIO
from pathlib import Path

import pytest

from drspec import mcp_server
from drspec.cli.commands.init import setup_ide_integrations
from drspec.core import contract_guidance
from drspec.core.settings import get_setting, problems_of, render_file
from drspec.mcp_server import handle_message

MCP_LIMIT = 3400  # the characters of the instructions the MCP server sends (guided, the default, is 3379 today)


def _numbers(text: str) -> dict:
    """What the text says about the cap: functions per run, after the user says yes, per sub-agent."""
    return {
        "run": int(re.search(r"at most (\d+) functions per run", text, re.IGNORECASE).group(1)),
        "consent": int(re.search(r"at most (\d+) after\s+the user says\s+yes", text, re.IGNORECASE).group(1)),
        "group": int(re.search(r"a group of at most\s+(\d+)", text, re.IGNORECASE).group(1)),
    }


class TestTheText:
    def test_it_says_when_when_not_how_and_how_much(self):
        text = contract_guidance.guidance_section()
        assert "PENDING or STALE" in text and "callers" in text and "why or how a function behaves" in text and "scan result lists changed functions" in text
        assert all(word in text for word in ("VERIFIED", "tests", "one-line wrappers", "generated files", "not about those functions"))
        assert "proposer, then the critic" in text and "contract id" in text and "not the transcript" in text and "whole function bodies" in text
        assert "how many PENDING and STALE functions remain" in text

    def test_it_is_a_short_section(self):
        assert len(contract_guidance.guidance_section().strip().splitlines()) <= 40

    def test_the_numbers_of_the_text_are_the_constants(self):
        expected = {"run": contract_guidance.MAX_FUNCTIONS_PER_RUN, "consent": contract_guidance.MAX_FUNCTIONS_WITH_CONSENT, "group": contract_guidance.MAX_FUNCTIONS_PER_SUB_AGENT}
        assert (expected["run"], expected["consent"]) == (5, 20)
        assert _numbers(contract_guidance.guidance_section()) == expected
        assert _numbers(contract_guidance.mcp_instructions()) == expected

    def test_a_changed_constant_changes_every_text(self, monkeypatch):
        monkeypatch.setattr(contract_guidance, "MAX_FUNCTIONS_PER_RUN", 7)
        monkeypatch.setattr(contract_guidance, "MAX_FUNCTIONS_WITH_CONSENT", 31)
        for text in (contract_guidance.guidance_section(), contract_guidance.mcp_instructions(), contract_guidance.skill_file()):
            flat = text.replace("\n", " ").lower()
            assert "at most 7 functions per run" in flat and "at most 31 after" in flat


@pytest.mark.usefixtures("fixed_launcher")  # `init` looks the `drspec` launcher up on the PATH
class TestWhatInitInstalls:
    def test_init_for_claude_code_writes_the_skill_with_the_section(self, tmp_path):
        result = setup_ide_integrations(tmp_path, ["claude-code"])
        path = tmp_path / ".claude" / "skills" / "drspec-contracts" / "SKILL.md"
        assert result["claude-code"]["skill"] == ".claude/skills/drspec-contracts/SKILL.md"
        content = path.read_text()
        assert content.startswith("---\nname: drspec-contracts\n") and content == contract_guidance.skill_file()
        assert content.count(contract_guidance.BEGIN_MARK) == 1 and "PENDING or STALE" in content

    def test_a_second_init_updates_the_section_and_does_not_repeat_it(self, tmp_path):
        setup_ide_integrations(tmp_path, ["claude-code"])
        path = tmp_path / ".claude" / "skills" / "drspec-contracts" / "SKILL.md"
        path.write_text("---\nname: drspec-contracts\n---\n\nan older text of the guidance\n")  # (what an earlier release wrote)
        setup_ide_integrations(tmp_path, ["claude-code"])
        setup_ide_integrations(tmp_path, ["claude-code"])
        content = path.read_text()
        assert content == contract_guidance.skill_file() and "an older text" not in content
        assert content.count(contract_guidance.BEGIN_MARK) == 1 and content.count("## Contracts: when to run the workflow") == 1

    def test_the_launchers_are_still_written_and_other_ides_get_no_skill(self, tmp_path):
        result = setup_ide_integrations(tmp_path, ["claude-code", "cursor"])
        assert result["claude-code"]["files_created"] == 6 and "skill" not in result["cursor"]
        assert not (tmp_path / ".cursor" / "skills").exists()


class TestTheModes:
    def test_guided_is_the_text_of_today(self):
        assert contract_guidance.guidance_section("guided") == contract_guidance.guidance_section()
        assert contract_guidance.mcp_instructions("guided") == contract_guidance.mcp_instructions()
        assert "Start it when" in contract_guidance.guidance_section("guided")

    def test_free_says_it_may_decide_and_keeps_the_caps(self):
        for text in (contract_guidance.guidance_section("free"), contract_guidance.mcp_instructions("free")):
            flat = " ".join(text.split())
            assert "MAY run the contract workflow" in flat and "no fixed list of triggers" in flat
            assert "then the judge" in flat and "contract_save" in flat
            assert "VERIFIED" in flat and "tests" in flat and "generated files" in flat
            assert "contract id" in flat and "not the transcript" in flat
            assert "how many PENDING and STALE functions remain" in flat
        assert _numbers(contract_guidance.guidance_section("free")) == _numbers(contract_guidance.guidance_section())
        assert _numbers(contract_guidance.mcp_instructions("free")) == _numbers(contract_guidance.mcp_instructions())
        assert "Start it when" not in contract_guidance.guidance_section("free")

    def test_off_has_no_contract_text_in_the_instructions(self):
        assert contract_guidance.guidance_section("off") == ""
        assert contract_guidance.skill_file("off") == ""
        instructions = contract_guidance.mcp_instructions("off")
        assert "Contracts:" not in instructions and "sub-agent" not in instructions  # (the legend's own PENDING example is not guidance)
        assert "Codebase navigation" in instructions  # the navigation rules stay in every mode

    @pytest.mark.parametrize("mode", contract_guidance.MODES)
    def test_the_instructions_of_every_mode_fit_the_limit(self, mode):
        assert len(contract_guidance.mcp_instructions(mode)) <= MCP_LIMIT

    def test_free_is_no_longer_than_guided_and_off_is_shorter(self):
        guided = len(contract_guidance.mcp_instructions("guided"))
        assert len(contract_guidance.mcp_instructions("free")) <= guided
        assert len(contract_guidance.mcp_instructions("off")) < guided

    def test_an_unknown_value_acts_as_guided(self):
        assert contract_guidance.mode_of("bogus") == "guided" and contract_guidance.mode_of(None) == "guided"
        assert contract_guidance.mode_of("free") == "free"


class TestAnUnknownSettingValue:
    def test_it_acts_as_guided_and_is_a_problem(self, tmp_path):
        (tmp_path / "_drspec").mkdir()
        (tmp_path / "_drspec" / "config.toml").write_text(render_file({"contracts.guidance": "bogus"}))
        database = tmp_path / "_drspec" / "contracts.db"  # (a path: only its settings file is read)
        assert get_setting(database, "contracts.guidance") == "guided"
        assert any("contracts.guidance" in message for message in problems_of(database))


@pytest.mark.usefixtures("fixed_launcher")
class TestTheSkillPerMode:
    def _configure(self, project, mode):
        (project / "_drspec").mkdir(exist_ok=True)
        (project / "_drspec" / "config.toml").write_text(render_file({"contracts.guidance": mode}))

    def test_free_writes_the_skill_with_the_free_text(self, tmp_path):
        self._configure(tmp_path, "free")
        setup_ide_integrations(tmp_path, ["claude-code"])
        content = (tmp_path / ".claude" / "skills" / "drspec-contracts" / "SKILL.md").read_text()
        assert content == contract_guidance.skill_file("free") and "MAY run the contract workflow" in content
        assert content.count(contract_guidance.BEGIN_MARK) == 1

    def test_off_writes_no_skill_removes_an_older_one_and_keeps_the_launchers(self, tmp_path):
        setup_ide_integrations(tmp_path, ["claude-code"])  # guided: the skill is written
        path = tmp_path / ".claude" / "skills" / "drspec-contracts" / "SKILL.md"
        assert path.is_file()
        self._configure(tmp_path, "off")
        result = setup_ide_integrations(tmp_path, ["claude-code"])
        assert not path.exists() and "skill" not in result["claude-code"]
        assert (tmp_path / ".claude" / "commands" / "drspec").is_dir()  # the proposer and critic launchers stay

    def test_off_leaves_a_skill_file_that_is_not_drspecs(self, tmp_path):
        self._configure(tmp_path, "off")
        path = tmp_path / ".claude" / "skills" / "drspec-contracts" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("my own notes, without drspec's marks\n")
        setup_ide_integrations(tmp_path, ["claude-code"])
        assert path.read_text() == "my own notes, without drspec's marks\n"


class TestTheServerReadsTheModeWhenItStarts:
    def test_run_sends_the_instructions_of_the_configured_mode(self, tmp_path, monkeypatch):
        (tmp_path / "_drspec").mkdir()
        (tmp_path / "_drspec" / "config.toml").write_text(render_file({"contracts.guidance": "free"}))
        monkeypatch.setattr(mcp_server, "_instructions", None)  # (restored after the test)
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
        out = StringIO()
        mcp_server.run(tmp_path / "_drspec" / "contracts.db", StringIO(json.dumps(request) + "\n"), out)
        response = json.loads(out.getvalue().splitlines()[0])
        assert response["result"]["instructions"] == contract_guidance.mcp_instructions("free")

    def test_off_removes_no_contract_tool(self, monkeypatch):
        def tool_names():
            answer = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, None)
            return {tool["name"] for tool in answer["result"]["tools"]}

        guided = tool_names()
        monkeypatch.setattr(mcp_server, "_instructions", contract_guidance.mcp_instructions("off"))
        assert tool_names() == guided
        assert {"contract_get", "contract_save", "verify_run"} <= guided


class TestTheFlowNamesTheSavingStep:
    @pytest.mark.parametrize("mode", ["guided", "free"])
    def test_the_section_and_the_instructions_name_the_judge_as_the_step_that_saves(self, mode):
        for text in (contract_guidance.guidance_section(mode), contract_guidance.mcp_instructions(mode)):
            flat = " ".join(text.split())
            assert "the proposer, then the critic, then the judge" in flat or "proposer, the critic, then the judge" in flat
            assert "judge saves the contract" in flat or "the judge, which saves" in flat
            assert "contract_save" in flat and "drspec contract save" in flat

    @pytest.mark.parametrize("mode", ["guided", "free"])
    def test_a_missing_sub_agent_is_said_and_the_same_caps_apply(self, mode):
        for text in (contract_guidance.guidance_section(mode), contract_guidance.mcp_instructions(mode)):
            flat = " ".join(text.split())
            assert "cannot start a sub-agent" in flat or "Without a sub-agent" in flat
            assert "run the three steps yourself" in flat and "same caps" in flat

    def test_the_skill_description_names_the_judge(self):
        assert "judge" in contract_guidance.skill_file("guided").splitlines()[2]  # (line 3 is the `description:` of the frontmatter)

    def test_off_names_no_judge(self):
        assert "judge" not in contract_guidance.mcp_instructions("off").lower()

    def test_the_skill_and_the_cli_hint_give_the_form_that_works(self):
        from drspec.cli.app import HINT

        assert contract_guidance.OUTPUT_POINTER in contract_guidance.skill_file("guided")
        assert "plain text: drspec --format text <command>" in contract_guidance.OUTPUT_POINTER
        assert "plain text: drspec --format text <command>" in HINT


@pytest.mark.usefixtures("fixed_launcher")
class TestTheJudgeLauncherIsWritten:
    def test_init_writes_a_launcher_named_for_the_judge(self, tmp_path):
        setup_ide_integrations(tmp_path, ["claude-code"])
        launchers = list((tmp_path / ".claude" / "commands" / "drspec").glob("*.md"))
        assert any("name: 'drspec-judge'" in path.read_text() for path in launchers)


class TestThePartyModeAsksOnlyWithAUser:
    def test_the_proposer_asks_only_when_a_user_is_there(self):
        import drspec

        text = (Path(drspec.__file__).parent / "agents" / "proposer.md").read_text()
        assert "only when a user is in this session" in text
        assert "run Critic and Judge without asking" in text


class TestTheMcpServerSaysItToo:
    def test_initialize_carries_the_instructions(self):
        response = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, None)
        assert response["result"]["instructions"] == contract_guidance.mcp_instructions()
        assert response["result"]["capabilities"] == {"tools": {}} and response["result"]["serverInfo"]["name"] == "drspec"
