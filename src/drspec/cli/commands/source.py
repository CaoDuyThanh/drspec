"""Source command - Get source code for functions."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import typer

from drspec.cli.output import ErrorCode, error_response, output, render_text, success_response
from drspec.cli.validators import resolve_or_exit, validate_function_id
from drspec.core.declarations import declared_in, is_declaration_only
from drspec.core import docs as documents
from drspec.core.docs import documented_in
from drspec.core.hints import extract_hints_simple
from drspec.core import source_view
from drspec.core.index_notice import add_index_notice
from drspec.core.partial import not_found_with_reason, partial_function_ids
from drspec.core import usage
from drspec.core.staleness import stale_paths_checked
from drspec.db import get_artifact
from drspec.worker_ipc import WorkerIPCError, get_worker_connection

def documents_extensions() -> tuple:
    """The suffixes a document path can end in (the default list: reading the setting needs the database)."""
    return documents.extensions({})


app = typer.Typer(
    name="source",
    help="Get source code for functions",
)


def find_similar_functions(
    conn,
    function_id: str,
    limit: int = 5,
) -> list[str]:
    """Similar function IDs for suggestions (one implementation for every command: `core.dependency_info.find_similar_functions`)."""
    from drspec.core.dependency_info import find_similar_functions as shared

    return shared(conn, function_id, limit)


@app.command()
def get(
    ctx: typer.Context,
    function_ids: List[str] = typer.Argument(
        ...,
        help="Function ID(s) (format: filepath::name#hash as printed by search; the #hash may be left out when only one function in the file has that name). Several: one answer with an entry for each, at most 10.",
    ),
    lines: Optional[str] = typer.Option(None, "--lines", help="Only these lines of the function, numbered as in the file: a range such as 40-80 (or one line such as 40)."),
    max_lines: Optional[int] = typer.Option(None, "--max-lines", min=1, help="At most N lines: the first ceil(N/2) and the last floor(N/2), with a marker for the lines left out."),
    signature_only: bool = typer.Option(False, "--signature-only", help="The header block and the signature, no body."),
    around: Optional[str] = typer.Option(None, "--around", help="Only the lines within --context lines of a line that contains this text (a literal, or a regex with --regex), merged where they touch."),
    context: int = typer.Option(5, "--context", min=0, help="Lines each side of a match for --around (default 5)."),
    regex: bool = typer.Option(False, "--regex", help="--around is a regular expression."),
    full: bool = typer.Option(False, "--full", help="The whole body: the default here (the MCP tool caps a long body unless `full: true`). Not with the options above."),
    format: Optional[str] = typer.Option(None, "--format", help="`text` (the default: the whole body, as it always was), or `compact` (one record line per function, then its numbered body lines)."),
) -> None:
    """Read several functions in one call: function_ids \\[id, ...] (max 10). Get the source code of one or more functions.

    One function with no option: the whole source, as it always was. With --lines, --max-lines or --signature-only, or several IDs: the
    part asked for, numbered as in the file, with the range and the function's total lines on one line. A range outside the function, or
    an ID that names no function, is reported for that ID; the others are still answered (the exit code is 1 when any ID failed).

    Examples:
        drspec source get src/payments/reconcile.py::reconcile_transactions
        drspec source get src/engine.cpp::Engine::bigFunction --lines 40-80
        drspec source get src/engine.cpp::Engine::bigFunction --max-lines 60
        drspec source get src/engine.cpp::Engine::bigFunction --signature-only
        drspec source get src/engine.cpp::Engine::bigFunction --around "publish(" --context 3
    """
    cli_ctx = ctx.obj or {}
    json_output = cli_ctx.get("json_output", False)
    format = (format or "text").lower()  # (the whole text by default, whatever the setting: its code is copied as it is)
    if format not in ("text", "compact"):
        output(error_response(ErrorCode.INVALID_INPUT, f"Invalid format: {format!r}. Must be text or compact."), json_output=json_output)
        raise typer.Exit(1)
    if not 1 <= len(function_ids) <= source_view.MAX_IDS:
        output(error_response(ErrorCode.INVALID_INPUT, f"Give one to {source_view.MAX_IDS} function IDs per call (got {len(function_ids)})."), json_output=json_output)
        raise typer.Exit(1)
    if full and (lines is not None or max_lines is not None or signature_only or around is not None):
        output(error_response(ErrorCode.INVALID_INPUT, "--full is the whole body: it does not go with --lines, --max-lines, --signature-only or --around."), json_output=json_output)
        raise typer.Exit(1)
    if len(function_ids) == 1 and lines is None and max_lines is None and not signature_only and around is None and format == "text":
        _get_single(ctx, function_ids[0])
        return
    window = (around, regex, context) if around is not None else None
    _get_views(ctx, function_ids, lines, max_lines, signature_only, format, window)


def _get_views(ctx: typer.Context, function_ids: List[str], lines: Optional[str], max_lines: Optional[int], signature_only: bool, form: str, around: Optional[tuple] = None) -> None:
    """The part asked for of one or several functions (see `source_view`); the whole text of one function is `_get_single`."""
    cli_ctx = ctx.obj or {}
    json_output = cli_ctx.get("json_output", False)
    try:
        window = source_view.parse_lines(lines) if lines is not None else None
    except source_view.ViewError as error:
        output(error_response(ErrorCode.INVALID_INPUT, str(error)), json_output=json_output)
        raise typer.Exit(1)
    db_path = cli_ctx.get("db_path") or Path.cwd() / "_drspec" / "contracts.db"
    if not db_path.parent.exists() or not db_path.exists():
        output(error_response(ErrorCode.DB_NOT_INITIALIZED, "DrSpec not initialized. Run 'drspec init' first.", {"expected_path": str(db_path.parent)}), json_output=json_output)
        raise typer.Exit(1)
    try:
        conn = get_worker_connection(db_path, read_only=True)
    except WorkerIPCError as e:
        output(error_response(ErrorCode.DATABASE_BUSY, f"Could not reach the drspec worker: {e}", {"db_path": str(db_path)}), json_output=json_output)
        raise typer.Exit(1)
    try:
        answer = source_view.lookup(conn, function_ids, window, max_lines, signature_only, around)
    finally:
        conn.close()
    if json_output:
        if not answer.many and answer.failed:
            entry = answer.failed[0]
            code = ErrorCode.FUNCTION_NOT_FOUND if entry.get("code") == "not_found" else ErrorCode.INVALID_INPUT
            output(error_response(code, entry["error"], {"function_id": entry["function_id"]}), json_output=True)
        else:
            output(success_response(answer.payload()), json_output=True)
    elif form == "compact":  # the shorter of the two, as the MCP tool gives it: the whole text of one function is today's text
        compact = answer.compact()
        text = render_text(success_response(answer.entries[0])) if answer.is_whole() else answer.text()
        typer.echo(compact if len(compact) <= len(text) else text)
    else:
        typer.echo(answer.text())
    if answer.failed:
        raise typer.Exit(1)


def _get_single(
    ctx: typer.Context,
    function_id: str,
) -> None:
    """Get the source code for a specific function.

    Returns the function source code as stored in artifacts, including
    signature, body, line numbers, and any @invariant hints found in comments.

    Examples:
        drspec source get src/payments/reconcile.py::reconcile_transactions
    """
    cli_ctx = ctx.obj or {}
    json_output = cli_ctx.get("json_output", False)
    db_path_override = cli_ctx.get("db_path")

    drspec_dir = Path.cwd() / "_drspec"
    if db_path_override:
        db_path = db_path_override
    else:
        db_path = drspec_dir / "contracts.db"

    if not db_path.parent.exists() or not db_path.exists():
        response = error_response(
            ErrorCode.DB_NOT_INITIALIZED,
            "DrSpec not initialized. Run 'drspec init' first.",
            {"expected_path": str(drspec_dir)},
        )
        output(response, json_output=json_output)
        raise typer.Exit(1)

    is_valid, error_msg = validate_function_id(function_id)
    if not is_valid and "::" not in function_id and not function_id.lower().endswith(tuple(documents_extensions())):
        message, details = error_msg, {"function_id": function_id, "expected_format": "filepath::function_name"}
        try:  # a bare name that a parse error kept out of the index is said to be that, not only malformed
            probe = get_worker_connection(db_path, read_only=True)
            try:
                message, details = not_found_with_reason(probe, message, function_id, details)
            finally:
                probe.close()
        except WorkerIPCError:
            pass
        output(error_response(ErrorCode.INVALID_FUNCTION_ID, message, details), json_output=json_output)
        raise typer.Exit(1)

    try:
        conn = get_worker_connection(db_path, read_only=True)
    except WorkerIPCError as e:
        response = error_response(
            ErrorCode.DATABASE_BUSY,
            f"Could not reach the drspec worker: {e}",
            {"db_path": str(db_path)},
        )
        output(response, json_output=json_output)
        raise typer.Exit(1)

    target = documents.document_target(conn, function_id)
    if target is not None:  # a document section or a document: its text
        try:
            data = documents.section_source(conn, *target)
        finally:
            conn.close()
        output(success_response(data), json_output=json_output)
        return
    if not is_valid:
        message, details = not_found_with_reason(conn, error_msg, function_id, {"function_id": function_id, "expected_format": "filepath::function_name"})
        conn.close()
        output(error_response(ErrorCode.INVALID_FUNCTION_ID, message, details), json_output=json_output)
        raise typer.Exit(1)

    function_id = resolve_or_exit(conn, function_id, json_output)

    try:
        artifact = get_artifact(conn, function_id)

        if artifact is None:
            suggestions = find_similar_functions(conn, function_id)
            message, details = not_found_with_reason(
                conn, f"No function exists with ID '{function_id}'", function_id, {"function_id": function_id, "suggestions": suggestions}
            )
            response = error_response(ErrorCode.FUNCTION_NOT_FOUND, message, details)
            output(response, json_output=json_output)
            raise typer.Exit(1)

        hints = extract_hints_simple(artifact.body, artifact.start_line)

        data = {
            "function_id": artifact.function_id,
            "file_path": artifact.file_path,
            "function_name": artifact.function_name,
            "language": artifact.language,
            "start_line": artifact.start_line,
            "end_line": artifact.end_line,
            "signature": artifact.signature,
            "body": artifact.body,
            "hints": hints,
            "possibly_stale": artifact.file_path in stale_paths_checked(conn, [artifact.file_path]),
        }
        usage.record_usage(conn, usage.nodes([artifact.function_id]), "usage.lookup_weight")
        if artifact.function_id in partial_function_ids(conn, [artifact.file_path]):
            data["partial"] = True  # kept although its body was read in part
        headers = declared_in(conn, artifact.function_id)
        if headers:
            data["declared_in"] = headers
        if is_declaration_only(conn, artifact.function_id):
            data["declaration_only"] = True
        documented = documented_in(conn, artifact.function_id)
        if documented:
            data["documented_in"] = documented
        add_index_notice(conn, data)

        response = success_response(data)
        output(response if json_output else success_response(source_view.lean_record(data)), json_output=json_output)  # the text: lean

    except typer.Exit:
        raise
    except Exception as e:
        response = error_response(
            ErrorCode.INTERNAL_ERROR,
            f"Error getting source: {str(e)}",
            {"function_id": function_id},
        )
        output(response, json_output=json_output)
        raise typer.Exit(1)
    finally:
        conn.close()
