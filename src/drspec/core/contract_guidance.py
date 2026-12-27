"""When an assistant should run the contract workflow in a sub-agent, and how much per run.

drspec starts nothing by itself: the background worker calls no model, and the agent launchers `init` installs only load a prompt
when the user calls them. This text is what tells the user's assistant when to start the proposer, the critic and the judge on its
own and where to stop. It is written into the skill `init --ide claude-code` installs and into the MCP server's instructions, from
the numbers below, so the text and the cap cannot disagree.

The setting `contracts.guidance` picks the text: `guided` (the default: the three triggers below), `free` (the assistant decides
when a contract is useful, with the same caps) or `off` (no contract text; the skill is not written).
"""

from __future__ import annotations

from typing import Any

from drspec.core import compact_format

#: Functions the assistant may run the workflow for in one run without asking the user.
MAX_FUNCTIONS_PER_RUN = 5
#: Functions in one run after the user said yes to more.
MAX_FUNCTIONS_WITH_CONSENT = 20
#: Functions one sub-agent takes (one function, or a small group).
MAX_FUNCTIONS_PER_SUB_AGENT = 5

#: The values of the setting `contracts.guidance`, and the mode a missing or unknown value acts as.
MODES = ("off", "guided", "free")
DEFAULT_MODE = "guided"

SKILL_NAME = "drspec-contracts"
SKILL_DESCRIPTION = (
    "When to run drspec's contract workflow (proposer, critic, then judge, which saves) in a sub-agent, when not to, how, and how many functions per run."
)

#: The marks around the section in a file the user may also write in: a second `init` replaces what is between them.
BEGIN_MARK = "<!-- drspec:contract-guidance:begin -->"
END_MARK = "<!-- drspec:contract-guidance:end -->"
#: The line a CLI reader needs before its first call: the default output is compact, and `drspec legend` says how to read it.
OUTPUT_POINTER = "Output is compact by default (read it: drspec legend; plain text: drspec --format text <command>)."


def mode_of(value: Any) -> str:
    """The guidance mode of a setting value. A value that is not one of `MODES` acts as the default (the settings file says so)."""
    return value if value in MODES else DEFAULT_MODE


def guidance_section(mode: str = DEFAULT_MODE) -> str:
    """The guidance, as Markdown, with the numbers above (empty when the mode is `off`)."""
    mode = mode_of(mode)
    if mode == "off":
        return ""
    if mode == "free":
        return _free_section()
    return _guided_section()


def _how() -> str:
    """The sub-agent's steps, the same in every mode (the judge is the step that saves)."""
    return f"""**How:** one sub-agent per function (or a group of at most {MAX_FUNCTIONS_PER_SUB_AGENT}) that runs the proposer, then the critic, then
the judge. The judge saves the contract (`drspec contract save <function_id> --confidence <score>`, or MCP `contract_save`). The agent
prompts are the ones `drspec init` installed (`/drspec-proposer`, `/drspec-critic`, `/drspec-judge`). The sub-agent returns the saved
contract id and its confidence, not the transcript. If you cannot start a sub-agent, run the three steps yourself under the same caps.
Do not read the whole function bodies again in the main conversation when a sub-agent does it.
"""


def _how_much() -> str:
    """The caps of one run, read at call time."""
    return f"""**How much:** at most {MAX_FUNCTIONS_PER_RUN} functions per run without asking the user, at most {MAX_FUNCTIONS_WITH_CONSENT} after
the user says yes. Then stop and say how many PENDING and STALE functions remain (`status`, or `search` with `status`) instead of
continuing.
"""


def _guided_section() -> str:
    return f"""## Contracts: when to run the workflow in a sub-agent

A first scan leaves thousands of functions PENDING. Do not write contracts for every function you meet: do it when it helps the work
at hand, a few at a time.

**Start it when** (the status is in `search`/`status`, the callers in `deps_get`):
- you are about to change a function whose contract status is PENDING or STALE and that has callers (`deps_get` callers not empty);
- the user asks why or how a function behaves;
- a scan result lists changed functions that have callers.

**Do not start it for:** a function with a VERIFIED contract and an unchanged hash, tests, one-line wrappers, generated files, or any
request that is not about those functions.

{_how()}
{_how_much()}"""


def _free_section() -> str:
    return f"""## Contracts: you may write them when they help

You MAY run the contract workflow for a function whenever you judge a contract useful for the work at hand: to understand or change
the function, or when the user asks why or how it behaves. There is no fixed list of triggers. A first scan leaves thousands of
functions PENDING, so take a few at a time, where they help.

**Not for:** a function with a VERIFIED contract and an unchanged hash, tests, one-line wrappers, generated files, or any request
that is not about those functions.

{_how()}
{_how_much()}"""


def skill_file(mode: str = DEFAULT_MODE) -> str:
    """The whole file `init --ide claude-code` writes as `.claude/skills/<SKILL_NAME>/SKILL.md`; empty when the mode is `off`."""
    mode = mode_of(mode)
    if mode == "off":
        return ""
    return (
        f"---\nname: {SKILL_NAME}\ndescription: {SKILL_DESCRIPTION}\n---\n\n"
        f"{BEGIN_MARK}\n{OUTPUT_POINTER}\n{guidance_section(mode)}{END_MARK}\n"
    )


_NAVIGATION = (
    "Codebase navigation: drspec first; no grep, rg, find or shell text search for code when a drspec tool answers the question.\n"
    "- callers, callees, dependencies: `deps_get`\n"
    "- where a function is defined; find by name, text or meaning: `search` (`semantic: true` for meaning)\n"
    "- text of live lines, constants included: `search` with `lines: true`\n"
    "- who reads or writes a member (C++): `refs_get`\n"
    "- a yaml/config key set and read in code: `strings_get`\n"
    "- unused functions: `unused`; one function's code: `source_get`; what is indexed or stale: `status`\n"
    "Shell search is for what drspec does not index (logs, build output, files outside the project) or when drspec is unavailable; "
    "an incomplete index is no reason to skip it. A claim that nothing calls, uses or sets something is checked with `search` in "
    "`lines` mode, not shell grep: unresolved calls and changed files can hide a use.\n"
)


def _mcp_contracts(mode: str) -> str:
    """The contract paragraph of the MCP instructions for `mode`, built at call time so a changed cap shows in every text."""
    paragraphs = {
        "guided": (
            "Contracts: not for every function (a first scan leaves thousands PENDING). Run the workflow in a sub-agent "
            "only before changing a PENDING or STALE function with callers, when asked why or how a function behaves, or when "
            "a scan lists changed functions; not for VERIFIED functions with an unchanged hash, tests, one-line wrappers or generated "
            "files. The workflow is the proposer, the critic, then the judge, which saves (`contract_save` or `drspec contract "
            "save`). One sub-agent per function (a group of at most "
            f"{MAX_FUNCTIONS_PER_SUB_AGENT}) returns the contract id and confidence, not the transcript. At most "
            f"{MAX_FUNCTIONS_PER_RUN} functions per run without asking the user, at most {MAX_FUNCTIONS_WITH_CONSENT} after the user says "
            "yes; then say how many PENDING and STALE functions remain. Without a sub-agent, run the three steps yourself under the "
            "same caps.\n"
        ),
        "free": (
            "Contracts: you MAY run the contract workflow (the proposer, the critic, then the judge, which saves: `contract_save` or "
            "`drspec contract save`) whenever you judge a contract useful for the work at hand (understanding or changing a function, or "
            "the user asks why or how it behaves), with no fixed list of triggers. Not for VERIFIED functions with an unchanged hash, "
            "tests, one-line wrappers or generated files. One sub-agent per function (a group of at most "
            f"{MAX_FUNCTIONS_PER_SUB_AGENT}) returns the contract id and confidence, not the transcript. At most "
            f"{MAX_FUNCTIONS_PER_RUN} functions per run without asking the user, at most {MAX_FUNCTIONS_WITH_CONSENT} after the user says "
            "yes; then say how many PENDING and STALE functions remain. Without a sub-agent, run the three steps yourself under the "
            "same caps.\n"
        ),
        "off": "",
    }
    return paragraphs[mode]


def mcp_instructions(mode: str = DEFAULT_MODE) -> str:
    """The short form the MCP server sends with its `initialize` answer, to a client that shows it to the model. The contract
    paragraph follows the mode (none when it is `off`)."""
    return _NAVIGATION + _mcp_contracts(mode_of(mode)) + compact_format.legend()
