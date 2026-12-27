"""The part of a function's source `source_get` returns when asked for less than the whole: a range of its lines, a cap on the lines with an
omitted marker, its signature only, several functions in one answer, and a compact form. A call with none of these gives the whole text
as it always did (the callers keep that path); this module is only for the other calls.

Body line `i` of a function is file line `start_line + i`: the lines are numbered as in the file."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, List, Optional, Tuple

from drspec.core import declarations, usage
from drspec.core import docs as documents
from drspec.core.hints import extract_hints_simple
from drspec.core.index_notice import add_index_notice
from drspec.core.partial import partial_function_ids
from drspec.core.scanner import LANGUAGE_MAP
from drspec.core.staleness import stale_paths_checked
from drspec.db import get_artifact
from drspec.db.queries import AmbiguousFunctionId, resolve_function_id

#: One answer covers at most this many functions.
MAX_IDS = 10
#: The marker written in place of the lines a cap leaves out.
OMITTED = "... {count} lines omitted (use --lines to read them) ..."
#: The marker of the MCP default cap: it names the ways to read the lines left out.
DEFAULT_OMITTED = '... {count} lines omitted (use around="<text>" context=N, lines="a-b", or full=true) ...'
#: The most body lines an MCP `source_get` shows when no shape is asked for: the first half and the last half.
DEFAULT_MAX_LINES = 60
#: The most body lines `full: true` shows (MCP only): the head, then a marker that names the next range of lines to read.
FULL_MAX_LINES = 200
#: The most lines an MCP `around` shows when no `max_lines` is asked for: the windows, cut at this many lines in all.
AROUND_MAX_LINES = 80
#: The marker of `full` past FULL_MAX_LINES: the lines left, and the ranges and the regex that read on (`next_lines` is the next 100).
FULL_OMITTED = '... {count} more lines (full stops at {cap}; use lines="{start}-{end}" or around="<text>" context=N) ...'
#: The marker of an MCP `around` cut at AROUND_MAX_LINES: it names the two ways to read more.
AROUND_OMITTED = "... {count} lines omitted (raise max_lines, or narrow the pattern) ..."
#: The cap kinds of the MCP tool, and the lines each one shows: `default` (the head and the tail), `full` (the head), `around` (the windows).
CAP_LINES = {"default": DEFAULT_MAX_LINES, "full": FULL_MAX_LINES, "around": AROUND_MAX_LINES}
#: The first line of the compact form.
COMPACT_MARK = "~S"


def omitted_marker(count: int, cap: Optional[str] = None, next_lines: Optional[Tuple[int, int]] = None) -> str:
    """The marker written in place of `count` lines a cap leaves out, one text per cap kind: `default` (the MCP default cap, which names
    `full`), `full` (which names `next_lines`, the range to read on), `around` (the cut windows, which name `max_lines`), or None (an
    explicit `max_lines`: the CLI's and the callers' marker)."""
    if cap == "full":
        start, end = next_lines
        return FULL_OMITTED.format(count=count, cap=FULL_MAX_LINES, start=start, end=end)
    if cap == "around":
        return AROUND_OMITTED.format(count=count)
    return (DEFAULT_OMITTED if cap == "default" else OMITTED).format(count=count)


def body_count(data: dict) -> int:
    """The number of body lines of a function's data, counted as `shape` counts them."""
    return len((data.get("body") or "").split("\n"))


class ViewError(ValueError):
    """A request that cannot be answered as asked: a range outside the function, a range that is not a range."""


def parse_lines(text: str) -> Tuple[int, int]:
    """`40-80` (or `40` for one line) as `(40, 80)`."""
    found = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", text or "")
    if found is None:
        raise ViewError(f"--lines is a range such as 40-80 (or one line such as 40): {text!r}")
    start = int(found.group(1))
    end = int(found.group(2)) if found.group(2) else start
    if start < 1 or end < start:
        raise ViewError(f"--lines {text}: the range must start at line 1 or later and end at or after its start")
    return start, end


def _windows(numbered: List[Tuple[int, str]], pattern: str, regex: bool, context: int) -> Optional[set]:
    """The line numbers within `context` lines of a line that matches `pattern` (a literal, or a regex), or None when none does."""
    try:
        compiled = re.compile(pattern if regex else re.escape(pattern))
    except re.error as error:
        raise ViewError(f"invalid regex {pattern!r}: {error}") from error
    hits = [number for number, text in numbered if compiled.search(text)]
    if not hits:
        return None
    low, high = numbered[0][0], numbered[-1][0]
    wanted: set = set()
    for hit in hits:
        wanted.update(range(max(low, hit - context), min(high, hit + context) + 1))
    return wanted


def shape(
    data: dict,
    lines: Optional[Tuple[int, int]],
    max_lines: Optional[int],
    around: Optional[Tuple[str, bool, int]] = None,
    cap: Optional[str] = None,
) -> dict:
    """The lines asked for, numbered as in the file: `items` (`("line", number, text)` or `("marker", text)`), `partial` (a range, a cap or
    a window is applied), `shown` (the file lines shown, as ranges), `total_lines` (the function's lines), `omitted_lines`. A body of
    `max_lines` lines or fewer is whole, with no marker. `cap` names the kind of the cap (see `omitted_marker`): `full` keeps the head
    only, the others the head and the tail. `around` =
    (pattern, regex, context): only the lines within `context` lines of a line that matches, merged where they touch, with a marker where
    lines are left out between them. Raises `ViewError` for a range outside the function, or for a pattern no line of it matches."""
    first = int(data["start_line"])
    body = (data.get("body") or "").split("\n")
    last = first + len(body) - 1
    numbered = [(first + index, text) for index, text in enumerate(body)]
    if lines is not None:
        start, end = lines
        if start < first or end > last:
            raise ViewError(f"lines {start}-{end} are outside {data['function_name']}: it is lines {first}-{last} of {data['file_path']}")
        numbered = [(number, text) for number, text in numbered if start <= number <= end]
    if around is not None:
        pattern, regex, context = around
        wanted = _windows(numbered, pattern, regex, context)
        if wanted is None:
            raise ViewError(f"{pattern!r} is not in {data['function_name']}: it is lines {first}-{last} of {data['file_path']}")
        numbered = [(number, text) for number, text in numbered if number in wanted]
    seq: list = []
    previous = None
    for number, text in numbered:
        if around is not None and previous is not None and number - previous > 1:
            seq.append(("marker", omitted_marker(number - previous - 1)))
        seq.append(("line", number, text))
        previous = number
    omitted = 0
    if max_lines is not None and len(numbered) > max_lines:
        full = cap == "full"
        head = max_lines if full else -(-max_lines // 2)  # `full`: the first N lines; the others the first ceil(N/2) lines
        tail = 0 if full else max_lines // 2  # and the last floor(N/2)
        positions = [index for index, item in enumerate(seq) if item[0] == "line"]
        omitted = len(numbered) - head - tail
        head_end = positions[head]
        tail_start = positions[len(positions) - tail] if tail else len(seq)
        next_lines = (numbered[head][0], min(numbered[head][0] + 99, numbered[-1][0])) if full else None  # the next 100 lines, or the rest
        seq = seq[:head_end] + [("marker", omitted_marker(omitted, cap, next_lines))] + seq[tail_start:]
    partial = lines is not None or omitted > 0 or around is not None
    shown_numbers = [item[1] for item in seq if item[0] == "line"]
    if shown_numbers and partial:
        runs: list = []
        for number in shown_numbers:
            if runs and number == runs[-1][1] + 1:
                runs[-1][1] = number
            else:
                runs.append([number, number])
        shown = ", ".join(f"{a}-{b}" for a, b in runs)
    else:
        shown = f"{first}-{last}"
    return {"items": seq, "partial": partial, "shown": shown, "total_lines": len(body), "omitted_lines": omitted}


def shaped_body(data: dict) -> tuple[str, str]:
    """A function's body as `source_get` gives it by default (the MCP cap of `DEFAULT_MAX_LINES`, `full` aside): the whole body as it is
    when it is within the cap, else its first and last halves numbered as in the file with the marker between them. Returns the text and
    the span shown (`6-35, 128-157`, or the whole span `6-25`). `data` has `body`, `start_line` and `end_line`."""
    view = shape(data, None, DEFAULT_MAX_LINES, None, cap="default")
    if not view["partial"]:
        return data["body"], f"{data['start_line']}-{data['end_line']}"
    lines = [f"{item[1]}  {item[2]}" if item[0] == "line" else item[1] for item in view["items"]]
    return "\n".join(lines), view["shown"]


def function_data(conn: Any, artifact: Any) -> dict:
    """What `source_get` says of one function, as the MCP tool and the CLI both give it (the whole-text call builds the same keys)."""
    data = {
        "function_id": artifact.function_id,
        "file_path": artifact.file_path,
        "function_name": artifact.function_name,
        "language": artifact.language,
        "start_line": artifact.start_line,
        "end_line": artifact.end_line,
        "signature": artifact.signature,
        "body": artifact.body,
        "hints": extract_hints_simple(artifact.body, artifact.start_line),
        "possibly_stale": artifact.file_path in stale_paths_checked(conn, [artifact.file_path]),
    }
    usage.record_usage(conn, usage.nodes([artifact.function_id]), "usage.lookup_weight")
    if artifact.function_id in partial_function_ids(conn, [artifact.file_path]):
        data["partial"] = True
    headers = declarations.declared_in(conn, artifact.function_id)
    if headers:
        data["declared_in"] = headers
    if declarations.is_declaration_only(conn, artifact.function_id):
        data["declaration_only"] = True
    documented = documents.documented_in(conn, artifact.function_id)
    if documented:
        data["documented_in"] = documented
    add_index_notice(conn, data)
    return data


@dataclass
class Answer:
    """What a call for part of one or several functions answers: one entry per id, in the given order. An entry is a function's data
    (its whole body; the view is applied when the answer is written) or `{"function_id", "error"}` for an id that does not name a
    function, or whose range is outside it."""

    entries: List[dict]
    lines: Optional[Tuple[int, int]] = None
    max_lines: Optional[int] = None
    signature_only: bool = False
    many: bool = False  # several ids asked: the JSON holds a list under `functions`
    failed: List[dict] = field(default_factory=list)
    around: Optional[Tuple[str, bool, int]] = None  # (pattern, regex, context) of `--around`
    cap: Optional[str] = None  # `max_lines` is an MCP cap (`CAP_LINES`: default, full or around), not one the caller asked for

    def is_whole(self) -> bool:
        """One function, and no part of it asked for: its whole text is the answer. A cap does not make a body within it partial."""
        if self.many or self.failed or self.lines is not None or self.signature_only or self.around is not None:
            return False
        if self.max_lines is None:
            return True
        return self.cap is not None and body_count(self.entries[0]) <= self.max_lines

    def payload(self) -> dict:
        """The JSON-ready answer: each function's data with the view (the keys `lines`, `total_lines` and `omitted_lines` added; the body
        is the lines shown, or empty for the signature only). One id: that function's data; several: `{"functions": [...]}`."""
        shaped = [entry if "error" in entry else _with_view(entry, self.lines, self.max_lines, self.signature_only, self.around, self.cap) for entry in self.entries]
        return {"functions": shaped} if self.many else shaped[0]

    def text(self) -> str:
        """The plain text: one block per function (a blank line between blocks); an error is its id and the message."""
        blocks = []
        for entry in self.entries:
            if "error" in entry:
                blocks.append(f"{entry['function_id']}\nerror: {entry['error']}")
            else:
                blocks.append("\n".join(_text_lines(entry, self.lines, self.max_lines, self.signature_only, self.around, self.cap)))
        return "\n\n".join(blocks)

    def compact(self) -> str:
        """The compact form: `~S`, then per function one record line (`@id`, then tab-separated `name=`, `language=`, `lines=`, `body=` (the
        number of body lines that follow), and `shown=` and `omitted=` when a view is asked for, `hints=`), then those body lines: numbered
        as in the file (`NN text`) when a view is asked for, else as they are. A signature only is one `signature=` line. An error is one
        record line with `error=`. The record's count says where the body ends, so no line needs a mark."""
        out = [COMPACT_MARK]
        for entry in self.entries:
            if "error" in entry:
                out.append(f"@{entry['function_id']}\terror={_flat(entry['error'])}")
                continue
            hints = json.dumps(entry.get("hints") or [], separators=(",", ":")) if entry.get("hints") else "none"
            if self.signature_only:
                body = [f"signature={_flat(entry['signature'])}"]
                view_fields: List[str] = []
            else:
                view = shape(entry, self.lines, self.max_lines, self.around, self.cap)
                body = [item[1] if item[0] == "marker" else (f"{item[1]} {item[2]}" if view["partial"] else item[2]) for item in view["items"]]
                view_fields = [f"shown={view['shown']}", f"omitted={view['omitted_lines']}"] if view["partial"] else []
            fields = [f"@{entry['function_id']}", f"name={entry['function_name']}", f"language={entry['language']}", f"lines={entry['start_line']}-{entry['end_line']}", f"body={len(body)}"]
            out.append("\t".join(fields + view_fields + [f"hints={_flat(hints)}"]))
            out.extend(body)
        return "\n".join(out)


def lookup(
    conn: Any,
    function_ids: List[str],
    lines: Optional[Tuple[int, int]] = None,
    max_lines: Optional[int] = None,
    signature_only: bool = False,
    around: Optional[Tuple[str, bool, int]] = None,
    cap: Optional[str] = None,
) -> Answer:
    """The answer for `function_ids`: each id's data, or an error entry for an id that does not name a function (unknown, or a name that
    several functions share) or whose range is outside it. An id that fails does not fail the others. `cap`: `max_lines` is an MCP cap
    (see `Answer.cap`)."""
    entries: List[dict] = []
    for given in function_ids:
        try:
            stored = resolve_function_id(conn, given)
        except AmbiguousFunctionId as error:
            entries.append({"function_id": given, "error": str(error), "code": "invalid_input"})
            continue
        artifact = get_artifact(conn, stored)
        if artifact is None:
            entries.append({"function_id": given, "error": f"No function exists with ID '{given}'.", "code": "not_found"})
            continue
        data = function_data(conn, artifact)
        if not signature_only:
            try:
                shape(data, lines, max_lines, around)  # (checks the range and the pattern; the view is applied when the answer is written)
            except ViewError as error:
                entries.append({"function_id": artifact.function_id, "error": str(error), "code": "invalid_input"})
                continue
        entries.append(data)
    failed = [entry for entry in entries if "error" in entry]
    return Answer(
        entries=entries,
        lines=lines,
        max_lines=max_lines,
        signature_only=signature_only,
        many=len(function_ids) > 1,
        failed=failed,
        around=around,
        cap=cap,
    )


def _with_view(
    data: dict,
    lines: Optional[Tuple[int, int]],
    max_lines: Optional[int],
    signature_only: bool,
    around: Optional[Tuple[str, bool, int]] = None,
    cap: Optional[str] = None,
) -> dict:
    """The function's data with the view: the body replaced by the lines shown (empty for the signature only), and `lines`, `total_lines`
    and `omitted_lines` added (`signature_only: true` for the signature only)."""
    out = dict(data)
    if signature_only:
        out["body"] = ""
        out["lines"] = f"{data['start_line']}-{data['end_line']}"
        out["total_lines"] = len((data.get("body") or "").split("\n"))
        out["omitted_lines"] = 0
        out["signature_only"] = True
        return out
    view = shape(data, lines, max_lines, around, cap)
    out["body"] = "\n".join(item[2] if item[0] == "line" else item[1] for item in view["items"])
    out["lines"] = view["shown"]
    out["total_lines"] = view["total_lines"]
    out["omitted_lines"] = view["omitted_lines"]
    return out


def _text_lines(
    entry: dict,
    lines: Optional[Tuple[int, int]],
    max_lines: Optional[int],
    signature_only: bool,
    around: Optional[Tuple[str, bool, int]] = None,
    cap: Optional[str] = None,
) -> List[str]:
    """The text lines of one function's answer: the header block and the signature for the signature only, else the lines shown
    (numbered as in the file) under one line that says the range and the function's total lines."""
    if signature_only:
        hints = "; ".join(json.dumps(hint, separators=(",", ":")) for hint in entry.get("hints") or []) or "none"
        return [
            f"ID: {entry['function_id']}",
            f"File: {entry['file_path']}",
            f"Name: {entry['function_name']}",
            f"Language: {entry['language']}",
            f"Start Line: {entry['start_line']}",
            f"End Line: {entry['end_line']}",
            f"Hints: {hints}",
            f"Signature: {entry['signature']}",
        ]
    view = shape(entry, lines, max_lines, around, cap)
    if not view["partial"]:  # the whole body: its lines as they are, under the ID and the header fields
        head = f"Name: {entry['function_name']}  Language: {entry['language']}  Lines: {entry['start_line']}-{entry['end_line']}"
        return [entry["function_id"], head] + [item[2] for item in view["items"]]
    out = [entry["function_id"], f"Lines {view['shown']} of {view['total_lines']} (the function is lines {entry['start_line']}-{entry['end_line']})"]
    for item in view["items"]:
        out.append(f"{item[1]}  {item[2]}" if item[0] == "line" else item[1])
    return out


def _flat(text: Any) -> str:
    return str(text).replace("\t", " ").replace("\r", " ").replace("\n", " ")


#: The extensions a file's language is not settled by: a `.h` or `.hpp` is C or C++, a `.ts` or `.tsx` is TypeScript or TSX. Only these
#: (and a file with no extension, or one the scanner does not map) keep the Language line in the whole text.
AMBIGUOUS_EXTENSIONS = frozenset({".h", ".hpp", ".ts", ".tsx"})


def language_is_shown(file_path: str) -> bool:
    """True when the file's extension does not settle its language (see `AMBIGUOUS_EXTENSIONS`), so the Language line stays."""
    suffix = PurePosixPath(file_path or "").suffix
    return suffix not in LANGUAGE_MAP or suffix in AMBIGUOUS_EXTENSIONS


def lean_record(data: dict) -> dict:
    """One function's record as its text shows it. The signature is left out when the body starts with it (the signature is the first
    line of the body), `hints` when there are none, `possibly_stale` when it is false (the defaults). The ID spells the file and the name,
    so `file_path` and `function_name` are left out, and the language too unless `language_is_shown`; the span is one `lines` line
    (`59-81`). The JSON keeps every key: it does not use this."""
    out: dict = {}
    for key, value in data.items():
        if key in ("file_path", "function_name"):
            continue
        if key == "language" and not language_is_shown(data.get("file_path", "")):
            continue
        if key == "start_line":
            out["lines"] = f"{data['start_line']}-{data['end_line']}"
            continue
        if key == "end_line":
            continue
        out[key] = value
    signature = out.get("signature")
    if signature and (out.get("body") or "").startswith(signature):
        del out["signature"]
    if not out.get("hints"):
        out.pop("hints", None)
    if not out.get("possibly_stale"):
        out.pop("possibly_stale", None)
    return out
