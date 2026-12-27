"""Output formatting for DrSpec CLI.

Provides consistent response formatting for all CLI commands. The default
output is Graphify-style labeled plain text — the same label vocabulary
and the same record/edge rendering rules apply to every command's
response, regardless of that response's own shape. `--json` remains an
explicit opt-in for scripts/automation that need strict, stable machine
parsing.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import click
import typer

from drspec.core import tracing
from drspec.core.compact_format import has_body
from drspec.core.settings import value_of as settings_value


# =============================================================================
# Error Code Catalog
# =============================================================================


class ErrorCode(str, Enum):
    """Standard error codes for DrSpec CLI responses.

    All error codes use SCREAMING_SNAKE_CASE convention.
    """

    # Initialization errors
    DB_NOT_INITIALIZED = "DB_NOT_INITIALIZED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    INIT_FAILED = "INIT_FAILED"
    PATH_NOT_FOUND = "PATH_NOT_FOUND"

    # Command errors
    SCAN_ERROR = "SCAN_ERROR"
    STATUS_ERROR = "STATUS_ERROR"
    DATABASE_BUSY = "DATABASE_BUSY"

    # Contract errors
    CONTRACT_NOT_FOUND = "CONTRACT_NOT_FOUND"
    INVALID_SCHEMA = "INVALID_SCHEMA"
    INVALID_FUNCTION_ID = "INVALID_FUNCTION_ID"

    # Function/artifact errors
    FUNCTION_NOT_FOUND = "FUNCTION_NOT_FOUND"

    # Parsing errors
    PARSE_ERROR = "PARSE_ERROR"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    INVALID_JSON = "INVALID_JSON"

    # Verification errors
    VERIFICATION_FAILED = "VERIFICATION_FAILED"

    # General errors
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INVALID_INPUT = "INVALID_INPUT"
    EXECUTION_ERROR = "EXECUTION_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"


# =============================================================================
# Response Builders
# =============================================================================


def success_response(data: dict[str, Any]) -> dict[str, Any]:
    """Create a success response wrapper.

    Args:
        data: Response data payload (must use snake_case keys).

    Returns:
        Standard success response wrapper.

    Example:
        >>> success_response({"function_id": "foo.py::bar", "status": "VERIFIED"})
        {
            "success": True,
            "data": {"function_id": "foo.py::bar", "status": "VERIFIED"},
            "error": None
        }
    """
    return {
        "success": True,
        "data": data,
        "error": None,
    }


def error_response(
    code: str | ErrorCode,
    message: str,
    details: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create an error response wrapper.

    Args:
        code: Error code (SCREAMING_SNAKE_CASE).
        message: Human-readable error message.
        details: Optional additional error details.

    Returns:
        Standard error response wrapper.

    Example:
        >>> error_response("FUNCTION_NOT_FOUND", "No function with ID foo.py::bar")
        {
            "success": False,
            "data": None,
            "error": {
                "code": "FUNCTION_NOT_FOUND",
                "message": "No function with ID foo.py::bar",
                "details": {}
            }
        }
    """
    # Convert ErrorCode enum to string if needed
    code_str = code.value if isinstance(code, ErrorCode) else code
    error: dict[str, Any] = {"code": code_str, "message": message, "details": details or {}}
    if code_str in WORKER_HINT_CODES:
        error["hint"] = WORKER_STOP_HINT  # a worker still holds the database or its lock: this is what clears it

    return {"success": False, "data": None, "error": error}


#: The errors that a worker still holding the database (or its lock) causes, and the fix every one of them ends with.
WORKER_HINT_CODES = frozenset({"DATABASE_BUSY", "MIGRATION_FAILED"})
WORKER_STOP_HINT = "Stop the old worker with `drspec worker stop`, then run the command again."


# =============================================================================
# JSON Serialization
# =============================================================================


class DrSpecEncoder(json.JSONEncoder):
    """Custom JSON encoder for DrSpec types.

    Handles:
    - datetime objects (ISO format)
    - Pydantic models (.model_dump())
    - Enum values
    - Path objects
    """

    def default(self, obj: Any) -> Any:
        """Encode non-standard types."""
        # Handle datetime
        if isinstance(obj, datetime):
            return obj.isoformat()

        # Handle Pydantic models
        if hasattr(obj, "model_dump"):
            return obj.model_dump()

        # Handle Enum
        if isinstance(obj, Enum):
            return obj.value

        # Handle pathlib.Path
        if hasattr(obj, "__fspath__"):
            return str(obj)

        return super().default(obj)


def output_json(response: dict[str, Any]) -> None:
    """Output compact JSON to stdout — the `--json` opt-in's own format.

    Args:
        response: Response dictionary to output.
    """
    typer.echo(json.dumps(response, cls=DrSpecEncoder, separators=(",", ":")))


# =============================================================================
# Label Vocabulary
# =============================================================================

# Shared across every command so the same label always means the same
# underlying field everywhere — `ID` is always `function_id`, never
# `function_name` in one command and `function_id` in another. Not
# exhaustive: any key missing here falls back to `key.replace("_", " ").title()`.
_LABELS: dict[str, str] = {
    "function_id": "ID",
    "file_path": "File",
    "function_name": "Name",
    "signature": "Signature",
    "status": "Status",
    "confidence": "Confidence",
    "language": "Language",
    "possibly_stale": "Possibly Stale",
    "priority": "Priority",
    "reason": "Reason",
    "code_hash": "Hash",
    "source_hash": "Hash",
    "has_contract": "Has Contract",
    "depth": "Depth",
    "direction": "Direction",
    "pattern": "Pattern",
    "significance": "Significance",
    "commit_sha": "Commit",
}

# Picking a list-of-records block's own header value — first of these
# present in a record wins, and is never also repeated as an indented
# field under itself.
_RECORD_HEADER_FIELDS = ("function_id", "section_id", "finding_id", "id", "commit_sha", "key")

# `deps get`'s own edge-shaped lists (`core/dependency_info.py`) — rendered
# with Graphify-style arrow notation instead of generic record blocks.
# `callees` point away from the centered function, `callers` point into it.
_EDGE_LIST_ARROWS = {"callees": "outgoing", "callers": "incoming"}


_FIELD_NAME = re.compile(r"[A-Za-z0-9_]+")


def _label(key: str) -> str:
    if key in _LABELS:
        return _LABELS[key]
    # Some dict keys are data, not field names (function IDs, file paths);
    # title-casing those would corrupt an ID a caller copies back into a tool.
    if not _FIELD_NAME.fullmatch(key):
        return key
    return key.replace("_", " ").title()


def _format_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if value is None:
        return "-"
    return str(value)


def _render_fields(data: dict[str, Any], indent: int, skip: frozenset[str] = frozenset()) -> None:
    for key, value in data.items():
        if key in skip:
            continue
        if key == "unresolved_callers" and isinstance(value, dict) and "callers" in data:
            continue  # printed under Callers
        _render_field(key, value, indent)
        if key == "callers" and isinstance(data.get("unresolved_callers"), dict):
            _render_unresolved_callers(data["unresolved_callers"], indent + 1)


def _render_unresolved_callers(found: dict[str, Any], indent: int) -> None:
    """Under an empty `Callers:`: the call sites that name the function but could not be resolved to it."""
    pad = "  " * indent
    typer.echo(f"{pad}({found.get('message', 'call sites name this function but could not be resolved')})")
    for site in found.get("sites", []):
        where = f"{site['file_path']}:{site['line']}" if site.get("line") else site["file_path"]
        function = site["function_id"]
        function = function[len(site["file_path"]) + 2 :] if function.startswith(site["file_path"] + "::") else function
        reason = f"  [{site['reason']}]" if site.get("reason") else ""
        typer.echo(f"{pad}  {where}  in {function}: {site.get('call', '')}{reason}")
    if found.get("sites_omitted"):
        typer.echo(f"{pad}  ... and {found['sites_omitted']} more")


def _render_field(key: str, value: Any, indent: int) -> None:
    pad = "  " * indent
    label = _label(key)

    if key in _EDGE_LIST_ARROWS and isinstance(value, list):
        _render_edge_list(label, _EDGE_LIST_ARROWS[key], value, indent)
        return

    if key == "hits" and isinstance(value, list) and value:
        _render_hit_list(label, value, indent)
        return

    if key == "functions" and isinstance(value, list) and value and all(isinstance(row, dict) and "hits" in row and "lines" in row for row in value):
        _render_function_rows(label, value, indent)  # `search --lines --by-function` (refs' owner files have `functions` too: their rows have accesses)
        return

    if key == "outside_functions" and isinstance(value, list) and value and all(isinstance(row, dict) and "hits" in row for row in value):
        _render_outside_rows(label, value, indent)
        return

    if key == "blocks" and isinstance(value, list) and value:
        _render_block_list(label, value, indent)
        return

    if key == "leaves" and isinstance(value, list) and value:
        _render_leaf_list(label, value, indent)
        return

    if key == "yaml_sites" and isinstance(value, list) and value and len({site.get("file_path") for site in value}) < len(value):
        _render_site_groups(label, value, indent)  # a yaml file that sets the key more than once: its path once, above its lines
        return

    if isinstance(value, dict):
        if not value:
            typer.echo(f"{pad}{label}: (none)")
            return
        typer.echo(f"{pad}{label}:")
        _render_fields(value, indent + 1)
        return

    if isinstance(value, list):
        if not value:
            typer.echo(f"{pad}{label}: (none)")
            return
        if _is_function_records(value) and not _is_ranked(value):
            _render_grouped_records(key, label, value, indent)
            return
        if all(isinstance(v, dict) for v in value):
            typer.echo(f"{pad}{label}:")
            for i, record in enumerate(value):
                if i:
                    typer.echo()
                _render_record(record, indent + 1)
            return
        typer.echo(f"{pad}{label}:")
        for item in value:
            typer.echo(f"{pad}  - {_format_scalar(item)}")
        return

    if isinstance(value, str) and "\n" in value:  # a statement of several lines (a code site): its continuation lines under the label
        first, *rest = value.split("\n")
        typer.echo(f"{pad}{label}: {first}")
        for line in rest:
            typer.echo(f"{pad}  {line}".rstrip())
        return

    typer.echo(f"{pad}{label}: {_format_scalar(value)}")


def _render_record(record: dict[str, Any], indent: int) -> None:
    """One block per record — a header line naming it, then the rest of
    its fields indented underneath, mirroring Graphify's own
    `Node: want_bytes()` style."""
    header_key = next((k for k in _RECORD_HEADER_FIELDS if record.get(k) is not None), None)
    pad = "  " * indent
    if header_key is None:
        _render_fields(record, indent)
        return
    typer.echo(f"{pad}{_label(header_key)}: {record[header_key]}")
    _render_fields(record, indent + 1, skip=frozenset({header_key}))


def _identifier_key(record: dict[str, Any]) -> str:
    return "function_id" if isinstance(record.get("function_id"), str) else "section_id"


def _is_function_records(value: list) -> bool:
    """Functions, or document sections, each with the file it is in (a combined search lists both)."""
    return all(
        isinstance(v, dict)
        and (isinstance(v.get("function_id"), str) or isinstance(v.get("section_id"), str))
        and isinstance(v.get("file_path"), str)
        and v["file_path"]
        for v in value
    )


def _is_ranked(records: list) -> bool:
    """A list of functions whose order is a ranking (semantic search carries a score) stays in that order,
    each function with its file, rather than being regrouped by file. A section's score only says how well
    it matched; sections are grouped by document like functions are by file."""
    return any("score" in record for record in records if "function_id" in record)


def _id_value(record: dict[str, Any]) -> str:
    """The part of a function's identifier after its file: `Class.method#hash`. The file is
    printed once per group, and `File::<this value>` is the identifier to pass to other commands."""
    identifier, file_path = record[_identifier_key(record)], record["file_path"]
    prefix = file_path + "::"
    return identifier[len(prefix):] if identifier.startswith(prefix) else identifier


def _group_by_file(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(record["file_path"], []).append(record)
    return groups


def _group_title(file_path: str, group: list[dict[str, Any]], noun: str) -> str:
    """`File: path   (python, 3 matches)`; `noun` is the singular (`match`, `function`)."""
    languages = {r.get("language") for r in group if r.get("language")}
    language = f"{next(iter(languages))}, " if len(languages) == 1 else ""
    count = len(group)
    return f"File: {file_path}   ({language}{count} {noun if count == 1 else noun + 'es' if noun.endswith('ch') else noun + 's'})"


_rule_stated = False
"""Whether the current output has already said how to rebuild an identifier (once is enough)."""


def _state_id_rule(pad: str) -> None:
    global _rule_stated
    if not _rule_stated:
        typer.echo(f"{pad}Function ID: <File>::<ID>")
        _rule_stated = True


_GROUPED_SKIP = frozenset({"function_id", "section_id", "file_path", "function_name", "language"})


def _render_grouped_records(key: str, label: str, records: list[dict[str, Any]], indent: int) -> None:
    """Functions listed under the file they are in: the file, its language and the number of
    functions once per group, then each function by the part of its identifier that follows
    the file. Every other field stays on every function (nothing is implied by absence)."""
    pad = "  " * indent
    _state_id_rule(pad)
    typer.echo(f"{pad}{label}:")
    noun = "match" if key == "matches" else "function"
    for number, (file_path, group) in enumerate(_group_by_file(records).items()):
        if number:
            typer.echo()
        typer.echo(f"{pad}  {_group_title(file_path, group, noun)}")
        for record in group:
            typer.echo(f"{pad}    ID: {_id_value(record)}")
            body = has_body(record)  # a function row of `search --with-source`; any other record keeps all its fields
            _render_fields(record, indent + 3, skip=_GROUPED_SKIP | _SOURCE_FIELDS if body else _GROUPED_SKIP)
            if body:
                _render_source_body(record, indent + 3)  # the body under its row


#: The keys of a function row's body (`search --with-source`): the text is written under the row by `_render_source_body`.
_SOURCE_FIELDS = frozenset({"source", "source_lines"})


def _render_source_body(record: dict[str, Any], indent: int) -> None:
    """A function row's body, if it has one: its span shown on a line, then the body's lines as `source_get` shows them (numbered as in
    the file when the body is cut)."""
    if not isinstance(record.get("source"), str):
        return
    pad = "  " * indent
    typer.echo(f"{pad}Source (lines {record['source_lines']}):")
    for line in record["source"].split("\n"):
        typer.echo(f"{pad}  {line}")


def _chain_skip(edge: dict[str, Any]) -> frozenset[str]:
    """The chain fields `deps get` leaves out of the text: `Top`/`Leaf` only when true, and no `Via` on a depth-1 entry (the first hop
    is reached from the target itself, so its label says nothing). The JSON keeps all three on every entry."""
    skip = set()
    if not edge.get("top"):
        skip.add("top")
    if not edge.get("leaf"):
        skip.add("leaf")
    if edge.get("depth") == 1:
        skip.add("via")
    return frozenset(skip)


def _render_edge_list(label: str, direction: str, edges: list[dict[str, Any]], indent: int) -> None:
    """Graphify-style arrow notation: `.verify_signature() --calls [EXTRACTED]--> want_bytes()`.
    `get_dependency_info` doesn't carry a per-edge confidence tier, so the
    bracket from that example is omitted rather than invented."""
    pad = "  " * indent
    if edges and _is_function_records(edges):
        _state_id_rule(pad)
        typer.echo(f"{pad}{label}:")
        for number, (file_path, group) in enumerate(_group_by_file(edges).items()):
            if number:
                typer.echo()
            typer.echo(f"{pad}  {_group_title(file_path, group, 'function')}")
            for edge in group:
                relation = edge.get("relation", "calls")
                arrow = f"--{relation}--> " if direction == "outgoing" else f"<--{relation}-- "
                typer.echo(f"{pad}    {arrow}{_id_value(edge)}")
                _render_fields(edge, indent + 3, skip=_GROUPED_SKIP | {"relation"} | _chain_skip(edge))
        return
    typer.echo(f"{pad}{label}:")
    for i, edge in enumerate(edges):
        if i:
            typer.echo()
        relation = edge.get("relation", "calls")
        target = edge.get("function_id", "?")
        if direction == "outgoing":
            typer.echo(f"{pad}  --{relation}--> {target}")
        else:
            typer.echo(f"{pad}  <--{relation}-- {target}")
        _render_fields(edge, indent + 2, skip=frozenset({"relation", "function_id"}))


def _in_function(function_ids: list[str]) -> str:
    return f"  [in {', '.join(function_ids)}]" if function_ids else ""


def _clipped_note(entry: dict[str, Any]) -> str:
    """Text mode's counterpart of the `line_length` key: a clipped line says
    how long it really was."""
    length = entry.get("line_length")
    return f"  [clipped, line is {length} chars]" if length else ""


def _line_numbers_text(row: dict[str, Any]) -> str:
    """The line numbers of a `--by-function` row: `1, 2, 3`, and `(20 shown, +25)` after them when more hits were counted than shown."""
    text = ", ".join(str(number) for number in row["lines"])
    return f"{text} ({len(row['lines'])} shown, +{row['more_lines']})" if row.get("more_lines") else text


def _render_function_rows(label: str, rows: list[dict[str, Any]], indent: int) -> None:
    """`search --lines --by-function`: the functions with a hit, grouped by file (the file is printed once above its functions), one line
    per function: its name and id tail, the hit count and the line numbers. With `--with-text` the first hit's line under it."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["file_path"], []).append(row)
    for number, (path, group) in enumerate(groups.items()):
        if number:
            typer.echo()
        typer.echo(f"{pad}  {path}")
        for row in group:
            name = row["function_id"][len(path) + 2:]  # the id without its file: `Class::fn#hash`
            typer.echo(f"{pad}    {name}  hits: {row['hits']}  lines: {_line_numbers_text(row)}")
            if "text" in row:
                typer.echo(f"{pad}        {row['text'].strip()}")


def _render_outside_rows(label: str, rows: list[dict[str, Any]], indent: int) -> None:
    """The hits of a `--by-function` search that are in no function (module level, a yaml file): one line per file."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    for row in rows:
        typer.echo(f"{pad}  {row['file_path']} (no function)  hits: {row['hits']}  lines: {_line_numbers_text(row)}")
        if "text" in row:
            typer.echo(f"{pad}      {row['text'].strip()}")


def _render_hit_list(label: str, hits: list[dict[str, Any]], indent: int) -> None:
    """`live_search` line hits, in grep's own `file:line:text` shape."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    for hit in hits:
        function_id = hit.get("function_id")
        suffix = "  [yaml]" if hit.get("kind") == "yaml" else _in_function([function_id] if function_id else [])  # a yaml line: no function
        typer.echo(f"{pad}  {hit['file_path']}:{hit['line']}:{hit['text']}{_clipped_note(hit)}{suffix}")


def _render_site_groups(label: str, sites: list[dict[str, Any]], indent: int) -> None:
    """Sites of a key in yaml, grouped by file (only when a file repeats: a single site keeps its own block)."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    groups: dict[str, list[dict[str, Any]]] = {}
    for site in sites:
        groups.setdefault(site["file_path"], []).append(site)
    for path, group in groups.items():
        typer.echo(f"{pad}  {path}" + (f" ({len(group)})" if len(group) > 1 else ""))
        for site in group:
            typer.echo(f"{pad}    {site['line']}  value {site['value']}")


def _render_leaf_list(label: str, leaves: list[dict[str, Any]], indent: int) -> None:
    """The config leaves of a prefix (`strings get <prefix>/`), one line each, grouped by their yaml file: the file is printed once above its
    leaves (with the count when there is more than one), and a reader file the line above already named is not named again."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    groups: dict[str, list[dict[str, Any]]] = {}
    for leaf in leaves:
        groups.setdefault(leaf["file_path"], []).append(leaf)  # (groups in the order of their first leaf; leaves keep their order)
    for path, group in groups.items():
        typer.echo(f"{pad}  {path}" + (f" ({len(group)})" if len(group) > 1 else ""))
        previous_reader: str | None = None  # the reader file of the line above, within this group
        for leaf in group:
            reader_file = leaf.get("read_file")
            if not reader_file:
                reader = "read: none"
                previous_reader = None
            elif reader_file == previous_reader:
                reader = f"read: {leaf['read_function']}"
            else:
                reader = f"read: {reader_file} {leaf['read_function']}"
                previous_reader = reader_file
            typer.echo(f"{pad}    {leaf['line']}  {leaf['key']} = {leaf['value']}  {reader}")


def _render_block_list(label: str, blocks: list[dict[str, Any]], indent: int) -> None:
    """`live_search` context blocks, like grep -C: `:` marks a matching
    line, `-` a context line."""
    pad = "  " * indent
    typer.echo(f"{pad}{label}:")
    for i, block in enumerate(blocks):
        if i:
            typer.echo(f"{pad}  --")
        typer.echo(
            f"{pad}  {block['file_path']} (lines {block['start_line']}-{block['end_line']})"
            f"{_in_function(block.get('functions') or [])}"
        )
        matched = set(block["matched_lines"])
        width = len(str(block["end_line"]))
        for entry in block["context"]:
            separator = ":" if entry["line"] in matched else "-"
            typer.echo(f"{pad}    {entry['line']:>{width}}{separator} {entry['text']}{_clipped_note(entry)}")


# =============================================================================
# Human-Readable Output (the default)
# =============================================================================


def output_pretty(response: dict[str, Any]) -> None:
    """Output the default, Graphify-style labeled plain text.

    Args:
        response: Response dictionary to output.
    """
    global _rule_stated
    _rule_stated = False
    if response.get("success"):
        _output_success_pretty(response.get("data", {}))
    else:
        _output_error_pretty(response.get("error", {}))


#: The tail of a line search that the text and compact renderings leave out: the examples, the hint and the list of unreadable files
#: are data for `status --details` and not for every search. The JSON keeps every key.
SEARCH_TAIL_KEYS = ("unscanned_files", "unreadable_files")
#: What the text and compact renderings leave out of an answer: the search tail, and `excluded` (what `--exclude-path`/`--no-tests` removed:
#: the note says it in one line; the JSON keeps the key).
TEXT_LEFT_OUT = (*SEARCH_TAIL_KEYS, "excluded")
SEARCHED_NOT_IN_GRAPH = "{count} searched file(s) are not in the graph yet (queued): results about functions may be missing"


def _without_common_indent(block: dict[str, Any]) -> dict[str, Any]:
    """A context block with the indent all of its non-blank lines share taken off (so they keep their indentation relative to each
    other) and the trailing whitespace taken off. The same block object when nothing in it changes."""
    lines = block["context"]
    indents = [len(line["text"]) - len(line["text"].lstrip()) for line in lines if line["text"].strip()]
    common = min(indents, default=0)
    shown = [{**line, "text": line["text"][common:].rstrip() if line["text"].strip() else ""} for line in lines]
    if all(new["text"] == line["text"] for new, line in zip(shown, lines)):
        return block
    return {**block, "context": shown}


def _stripped_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """A hit whose line has no leading or trailing whitespace. The same hit object when it has none."""
    return hit if hit["text"] == hit["text"].strip() else {**hit, "text": hit["text"].strip()}


def _shown_text(data: Any) -> Any:
    """`search --lines` hits and context blocks as the text and compact views show them. A hit's line loses its leading and trailing
    whitespace (its number says where it is); a block loses only the indent its lines share. JSON keeps the raw text. An answer with
    nothing to trim is returned as the same object."""
    if not isinstance(data, dict) or "pattern" not in data:
        return data
    changes: dict[str, Any] = {}
    hits = data.get("hits")
    if isinstance(hits, list):
        shown = [_stripped_hit(hit) if isinstance(hit, dict) and isinstance(hit.get("text"), str) else hit for hit in hits]
        if any(new is not old for new, old in zip(shown, hits)):
            changes["hits"] = shown
    blocks = data.get("blocks")
    if isinstance(blocks, list):
        shown = [_without_common_indent(block) if isinstance(block, dict) and isinstance(block.get("context"), list) else block for block in blocks]
        if any(new is not old for new, old in zip(shown, blocks)):
            changes["blocks"] = shown
    return {**data, **changes} if changes else data


#: The keys of a call expression's text (`deps get`'s unresolved call sites): a call spread over several lines is one line in text and compact.
_CALL_TEXT_KEYS = ("call", "call_site", "call_sites")


def _collapsed_calls(value: Any) -> Any:
    """The call expressions of the answer with every run of spaces, tabs and newlines as one space (text and compact only: the JSON keeps
    the raw text). The same object when nothing changes."""
    if isinstance(value, list):
        items = [_collapsed_calls(item) for item in value]
        return value if all(new is old for new, old in zip(items, value)) else items
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    changed = False
    for key, item in value.items():
        new = " ".join(item.split()) if key in _CALL_TEXT_KEYS and isinstance(item, str) else _collapsed_calls(item)
        changed = changed or new != item
        out[key] = new
    return out if changed else value


def _with_spans(value: Any) -> Any:
    """The answer with the line span of each function row (`search`, `deps get`, `refs get`) as one field, `lines` (`99-610`), in the
    place of its `start_line` and `end_line`. A function row is a record with `function_id`, `start_line` and `end_line` and no `body`
    (a `source_get` record keeps its two numbers and its body: its text is the function's own). Anything else is returned as it is."""
    if isinstance(value, list):
        items = [_with_spans(item) for item in value]
        return value if all(new is old for new, old in zip(items, value)) else items  # (nothing to add: the same list)
    if not isinstance(value, dict):
        return value
    row = "function_id" in value and "start_line" in value and "end_line" in value and "body" not in value
    out: dict[str, Any] = {}
    changed = row
    for key, item in value.items():
        if row and key == "start_line":
            out["lines"] = f"{value['start_line']}-{value['end_line']}"
        elif row and key == "end_line":
            continue
        else:
            new = _with_spans(item)
            changed = changed or new is not item
            out[key] = new
    return out if changed else value  # (no row to add a span to, and nothing under it changed: the same object, as `text_view` gives it)


#: The call-line numbers of a `deps get` record as JSON lists (`core/call_lines.py`): the text and compact forms show `at` and `context`.
CALL_LIST_KEYS = ("call_lines", "call_lines_more")


def _call_records_view(data: Any, compact: bool) -> Any:
    """The callers and callees of a `deps get` as the text and compact forms show them: the JSON-only lists of call lines are left out. A
    compact table needs the same keys in every row, so when some row of a side has `at` (or `context`), the compact form gives every row
    that key too, empty when the row has no line (the compact form leaves an empty default out). A key no row has is not added: its name
    would be a column of the table's header for nothing. The same object when nothing changes."""
    if not isinstance(data, dict):
        return data
    changes: dict[str, Any] = {}
    for side in ("callers", "callees"):
        records = data.get(side)
        if not isinstance(records, list):
            continue
        dicts = [record for record in records if isinstance(record, dict)]
        fill = [key for key in ("at", "context") if compact and any(key in record for record in dicts)]
        shown = []
        for record in records:
            if not isinstance(record, dict):
                shown.append(record)
                continue
            if not any(key in record for key in CALL_LIST_KEYS) and all(key in record for key in fill):
                shown.append(record)
                continue
            view = {key: value for key, value in record.items() if key not in CALL_LIST_KEYS}
            for key in fill:
                view.setdefault(key, "")
            if compact and isinstance(view.get("at"), str):
                view["at"] = view["at"].replace(", ", ",")  # the compact cell has no space: `at=11,12`
            shown.append(view)
        if any(new is not old for new, old in zip(shown, records)):
            changes[side] = shown
    return {**data, **changes} if changes else data


def text_view(data: Any, compact: bool = False) -> Any:
    """The answer as the text and compact renderings show it: the search tail (`SEARCH_TAIL_KEYS`) is dropped, and when files the
    search read are not in the graph yet, one sentence in `note` says how many. Not when the index-incomplete note is shown (its `index`
    key): that note already says it. The lines of a search are shown without their indentation (`_shown_text`). Anything else is
    returned unchanged."""
    data = _collapsed_calls(_with_spans(_shown_text(_call_records_view(data, compact))))
    if not isinstance(data, dict) or not any(key in data for key in TEXT_LEFT_OUT):
        return data
    view = {key: value for key, value in data.items() if key not in TEXT_LEFT_OUT}
    unscanned = data.get("unscanned_files")
    if unscanned and "index" not in data:  # the index-incomplete note is shown (its `index` key): it already says the same

        sentence = SEARCHED_NOT_IN_GRAPH.format(count=unscanned["count"])
        view["note"] = f"{view['note']} {sentence}" if view.get("note") else sentence
    return view


def _output_success_pretty(data: dict[str, Any]) -> None:
    """Format success data for human reading."""
    data = text_view(data)
    if "message" in data:
        typer.echo(typer.style("✓ ", fg=typer.colors.GREEN, bold=True) + str(data["message"]))
        typer.echo()

    # `init` says .gitignore in one `Gitignore:` line; the boolean beside it stays in the JSON only
    skip = {"message", "gitignore_updated"} if "gitignore" in data else {"message"}
    _render_fields(data, indent=0, skip=frozenset(skip))


def _output_error_pretty(error: dict[str, Any]) -> None:
    """Format error for human reading."""
    code = error.get("code", "UNKNOWN_ERROR")
    message = error.get("message", "An unknown error occurred")
    details = error.get("details", {})

    typer.echo(typer.style("✗ Error: ", fg=typer.colors.RED, bold=True) + message)
    typer.echo(typer.style(f"  Code: {code}", fg=typer.colors.YELLOW))
    if error.get("hint"):
        typer.echo(f"  Hint: {error['hint']}")

    if details:
        typer.echo("  Details:")
        _render_fields(details, indent=2)


# =============================================================================
# Output Helper
# =============================================================================


def render_text(response: dict[str, Any]) -> str:
    """Render `response` as the default Graphify-style labeled plain
    text and return it as a string instead of printing it.

    Exists for `mcp_server.py`: it needs this rendering as a string to
    put into a tool result's `content[0].text`, not written to the
    real process stdout `output_pretty` targets. Reuses `output_pretty`
    itself — capturing its `typer.echo` calls via `redirect_stdout` —
    rather than a second copy of `_render_fields`/`_render_record`/
    `_render_edge_list`.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        output_pretty(response)
    return buffer.getvalue().rstrip("\n")


#: The forms a result is printed in. `compact` is the shorter of the compact form and the labelled text: the MCP server's own default, rendered
#: by the MCP server's own function (no second selector). `text` is the labelled text; `json` is the JSON document (the same as `--json`).
FORMATS = ("text", "compact", "json")
FORMAT_ENVIRONMENT = "DRSPEC_FORMAT"


def _root_obj() -> dict[str, Any]:
    ctx = click.get_current_context(silent=True)
    if ctx is None or not isinstance(ctx.find_root().obj, dict):
        return {}
    return ctx.find_root().obj


def _command_format() -> Optional[str]:
    """The `--format` the command that runs was given (`status` names its own `output_format`)."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return None
    value = ctx.params.get("format") or ctx.params.get("output_format")
    return value.lower() if isinstance(value, str) and value else None


def stored_format() -> Optional[str]:
    """The `output.format` the project's settings file (`_drspec/config.toml`) sets, or None when it does not set one. The file is read
    directly (no database and no worker): the CLI's output needs no other process."""
    db_path = _root_obj().get("db_path") or Path.cwd() / "_drspec" / "contracts.db"
    value, source = settings_value("output.format", db_path, environ={})
    return value if source == "file" and value in FORMATS else None


def explicit_format() -> Optional[str]:
    """The form asked for on this command line or in the environment: the command's `--format`, the global `--format`, DRSPEC_FORMAT. None
    when none of them is given (the stored setting and the default are not asked for)."""
    root = _root_obj().get("format")
    environment = os.environ.get(FORMAT_ENVIRONMENT, "").strip().lower()
    return _command_format() or (root if root in FORMATS else None) or (environment if environment in FORMATS else None)


def chosen_format(json_output: bool = False) -> str:
    """The form a result is printed in: `--json` (json), else the explicit form (`explicit_format`), else the stored `output.format`; `compact`
    when none of them is set. A flag beats the environment and the setting."""
    if json_output:
        return "json"
    return explicit_format() or stored_format() or "compact"


def _tool_name() -> Optional[str]:
    """The MCP tool of the command that runs: `deps get` is `deps_get`. None when the command has no tool of that name."""
    ctx = click.get_current_context(silent=True)
    words: list[str] = []
    while ctx is not None and ctx.parent is not None:  # (the names from the command down to the root's child: not the program's own command path)
        words.insert(0, ctx.info_name or "")
        ctx = ctx.parent
    if not words:
        return None
    from drspec import mcp_server

    name = _CLI_TOOL_NAMES.get("_".join(words), "_".join(words))
    return name if name in mcp_server.tool_names() else None


#: The CLI commands whose MCP tool has another name (`deps unused` is the tool `unused`).
_CLI_TOOL_NAMES = {"deps_unused": "unused"}


def compact_text(response: dict[str, Any]) -> Optional[str]:
    """The text the MCP server gives the same answer without `format`: the compact form, or the labelled text when that is shorter. None
    when the command has no MCP tool, or its answer is not a record (the command's own text is then printed)."""
    tool = _tool_name()
    payload = response.get("data")
    if tool is None or not isinstance(payload, dict):
        return None
    from drspec import mcp_server

    return mcp_server._render_tool_result(payload, mcp_server._format_of(tool, "compact"), tool)


def output(response: dict[str, Any], json_output: bool = False) -> None:
    """Output response in the form `chosen_format` picks (see there): the JSON document, the compact form (the MCP's), or the labelled text.

    Errors are always the labelled text. The stdout is the answer alone: progress and messages go to stderr as before.

    Args:
        response: Response dictionary to output.
        json_output: True for `--json`: the JSON document.
    """
    if tracing.enabled():
        _note_result(response, json_output)
    form = chosen_format(json_output)
    if form == "json":
        output_json(response)
        return
    if form == "compact" and response.get("success"):
        typer.echo(compact_or_text(response, render_text(response)))
        return
    output_pretty(response)


def compact_or_text(response: dict[str, Any], own_text: str) -> str:
    """The answer in the compact form (the MCP's own rendering, `compact_text`) when that is not longer than `own_text`, the text this command
    prints by default; else `own_text`. So the default is never longer than the text it replaces."""
    compact = compact_text(response) if response.get("success") else None
    return compact if compact is not None and len(compact) <= len(own_text) else own_text


def _note_result(response: dict[str, Any], json_output: bool) -> None:
    """Tell the trace how the command ended and how large its output is."""
    try:
        error = response.get("error") or {}
        status = "ok" if response.get("success") else str(error.get("code", "error"))
        text = json.dumps(response) if json_output else render_text(response)
        tracing.set_result(status, len(text.encode("utf-8")))
    except Exception:  # noqa: BLE001 - tracing must never affect a command
        pass
