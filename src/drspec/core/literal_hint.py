"""The one-line hint of a literal search that finds nothing for a pattern that looks like a regex (`A|B|C`, `.*`, `\\s`, an anchor with a
bracket). The answer names the regex form and asks whether to run it as one; it does not run it. A literal that matches is searched as it
always was, and a regex (`regex: true`) or an inverted search (`-v`) is never hinted. Used by the CLI and the MCP tool, in every mode that
takes a pattern (the function list, `--lines`, `--count`, `--files-with-matches`)."""

from __future__ import annotations

from typing import Any, Optional

#: One table of the regex-looking patterns: (the markers any of which is in the pattern, the markers one of which must also be in it (or
#: none), the hint's text, where `{token}` is the marker found). The first entry that fits gives the hint.
REGEX_HINTS = (
    (("|",), (), "'{token}' is alternation only with regex: true (--regex)"),
    ((".*",), (), "'{token}' is a regex wildcard only with regex: true (--regex)"),
    (("\\s", "\\w", "\\d"), (), "'{token}' is a regex class only with regex: true (--regex)"),
    (("^", "$"), ("(", "["), "'{token}' is an anchor only with regex: true (--regex)"),
)
#: What every hint ends with: the question, not an action.
HINT_QUESTION = "; run again as a regex?"
#: The keys that carry the total of the answer, in the order they are looked at (function list, lines, count, files).
TOTAL_KEYS = ("total_matches", "total_hits", "count", "file_count")


def literal_hint(pattern: str, regex: bool) -> Optional[str]:
    """The hint for a literal `pattern` (not a regex) that looks like one, or None."""
    if regex:
        return None
    for markers, needs, text in REGEX_HINTS:
        token = next((marker for marker in markers if marker in pattern), None)
        if token is not None and (not needs or any(marker in pattern for marker in needs)):
            return f"No literal match for '{pattern}'. {text.format(token=token)}{HINT_QUESTION}"
    return None


def add_literal_hint(data: dict[str, Any], pattern: str, regex: bool, invert_match: bool) -> dict[str, Any]:
    """`data` with the hint as its `note` (added after any note it has) when the answer has no match and the pattern is a literal that
    looks like a regex. The same object otherwise. The total is the answer's own (the matches, the hits, the count or the files)."""
    if invert_match:
        return data
    total = next((data[key] for key in TOTAL_KEYS if key in data), None)
    if total != 0:
        return data
    hint = literal_hint(pattern, regex)
    if hint is None:
        return data
    return {**data, "note": f"{data['note']} {hint}" if data.get("note") else hint}
