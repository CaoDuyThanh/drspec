"""Config command - view and change drspec settings, kept in the project's `_drspec/config.toml`."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from drspec.cli.output import ErrorCode, error_response, output, success_response
from drspec.core.settings import (
    SETTINGS,
    SettingError,
    list_settings,
    problems_of,
    reset_setting,
    set_setting,
    value_of,
)

app = typer.Typer(
    name="config",
    help="View and change drspec settings (kept in _drspec/config.toml: background worker, embedding, scan, ...)",
    no_args_is_help=True,
)


#: Settings the MCP server and the skill read only when they are written: the command says so after a change.
RESTART_NOTES = {
    "contracts.guidance": "contracts.guidance is read when the MCP server starts: restart the MCP client; run `drspec init --ide claude-code "
    "--force` again to rewrite the skill.",
}


def setting_record(key: str, value: object, source: Optional[str] = None) -> dict:
    setting = SETTINGS[key]
    record = {
        "key": key,
        "value": value,
        "default": setting.default,
        "is_default": value == setting.default,
        "description": setting.description,
    }
    if source is not None:
        record["source"] = source  # where the value comes from: default, file (_drspec/config.toml) or environment
    return record


def _target(ctx: typer.Context, json_output: bool) -> Path:
    """The project's database path (the settings file is beside it); a command in a folder with no drspec project is an error."""
    cli_ctx = ctx.obj or {}
    db_path = cli_ctx.get("db_path") or (Path.cwd() / "_drspec" / "contracts.db")
    if not db_path.parent.exists():
        output(
            error_response(ErrorCode.DB_NOT_INITIALIZED, "DrSpec not initialized. Run 'drspec init' first.", {"db_path": str(db_path)}),
            json_output=json_output,
        )
        raise typer.Exit(1)
    return db_path


def _fail_setting(error: SettingError, json_output: bool) -> None:
    output(error_response(ErrorCode.INVALID_INPUT, str(error)), json_output=json_output)
    raise typer.Exit(1)


@app.command("get")
def get_command(
    ctx: typer.Context,
    key: Optional[str] = typer.Argument(None, help="Setting key. Omit to list every setting."),
) -> None:
    """Show one setting, or all of them, with where each value comes from (default, file or environment).

    Examples:
        drspec config get
        drspec config get worker.poll_interval
    """
    json_output = (ctx.obj or {}).get("json_output", False)
    target = _target(ctx, json_output)
    if key is None:
        output(success_response({"settings": list_settings(target), "problems": problems_of(target)}), json_output=json_output)
        return
    try:
        value, source = value_of(key, target)
    except SettingError as e:
        _fail_setting(e, json_output)
    output(success_response(setting_record(key, value, source)), json_output=json_output)


@app.command("set")
def set_command(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Setting key."),
    value: str = typer.Argument(..., help="New value."),
) -> None:
    """Change a setting: its line in _drspec/config.toml is written (the file is created on the first change). The next command, the next
    MCP request and the worker's next pass use it.

    Examples:
        drspec config set worker.poll_interval 30
        drspec config set embedding.enabled false
    """
    json_output = (ctx.obj or {}).get("json_output", False)
    target = _target(ctx, json_output)
    try:
        set_setting(target, key, value)
        stored, source = value_of(key, target)
    except SettingError as e:
        _fail_setting(e, json_output)
    if key in RESTART_NOTES:
        typer.echo(RESTART_NOTES[key], err=True)
    output(success_response(setting_record(key, stored, source)), json_output=json_output)


@app.command("reset")
def reset_command(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Setting key."),
) -> None:
    """Restore a setting's default: its line is removed from _drspec/config.toml (the other lines stay).

    Examples:
        drspec config reset worker.poll_interval
    """
    json_output = (ctx.obj or {}).get("json_output", False)
    target = _target(ctx, json_output)
    try:
        default = reset_setting(target, key)
        if key in RESTART_NOTES:
            typer.echo(RESTART_NOTES[key], err=True)
        stored, source = value_of(key, target)
    except SettingError as e:
        _fail_setting(e, json_output)
    output(success_response({**setting_record(key, stored, source), "reset_to": default}), json_output=json_output)
