"""Legend command - how to read the compact output, for a reader that has no MCP instructions."""

from __future__ import annotations

import typer

from drspec.cli.output import output_json, success_response
from drspec.core.compact_format import legend as compact_legend


def legend_command(ctx: typer.Context) -> None:
    """Print the legend of the compact form: how to read a compact result and how to get a function id back.

    The same text the MCP server sends in its instructions (one function, no copy). With --json: the JSON document with the text under `legend`.
    """
    text = compact_legend()
    if (ctx.obj or {}).get("json_output"):
        output_json(success_response({"legend": text}))
        return
    typer.echo(text)
