"""User-adjustable settings: the registry below, and the file they are read from.

A project's settings are one file, `_drspec/config.toml`: local, and git-ignored with the rest of `_drspec/`. It holds what a person chose,
and nothing else; the database keeps only internal state. A setting's value is the first of: the environment variable that names it (only
`output.format` has one: DRSPEC_FORMAT), the file, the default. A command's own flag comes before all of these, and is the caller's.

The file is read with its modified time and size as the cache key: an unchanged file costs one `stat` call per read, and an edit by hand is
seen by the next read (the CLI's next command, the MCP server's next request, the worker's next pass). A line that does not parse, or a
value that does not fit its setting, is a problem (`problems`, with the file and line): its key takes the default and the rest of the file
still applies. The parser is `tomllib` or `tomli` when either is importable, else the small built-in parser below (sections, `key = value`
with strings, integers, floats and booleans, comments).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from drspec.core.ignore_patterns import bad_entries

CONFIG_FILE = "config.toml"
#: The environment variable that sets a setting for one run (a flag of the command beats it, and the file does not).
ENVIRONMENT = {"output.format": "DRSPEC_FORMAT"}
#: The three lines the file starts with when `config set` creates it.
HEADER = (
    "# drspec settings for this project. _drspec/ is git-ignored: the file is local. Each line is `key = value` under its [section].",
    "# A change applies to the next command, the MCP server's next request and the background worker's next pass.",
    "# Deleting this file restores every default.",
)


@dataclass(frozen=True)
class Setting:
    key: str
    default: Any
    kind: type
    description: str
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: Optional[tuple] = None


SETTINGS: dict[str, Setting] = {
    s.key: s
    for s in [
        Setting("output.format", "compact", str, "How the CLI prints a result when no --format is given: compact (the shorter of the compact form and the labelled text, as the MCP server gives it), text (the labelled text) or json. `--format` and the DRSPEC_FORMAT environment variable override it.", choices=("text", "compact", "json")),
        Setting("worker.poll_interval", 60.0, float, "Seconds between background passes.", 1, 86400),
        Setting("worker.rescan_budget", 200, int, "Most files re-scanned in one batch (a background batch also ends after worker.pass_seconds; a scan that is being waited for uses worker.scan_budget instead).", 1, 1000),
        Setting("worker.scan_budget", 5000, int, "Most files published in one batch of a scan that is being waited for (`drspec scan`, `init --scan`). A publish costs more the more the index holds, so one large batch is several times faster than many small ones; the batch is held in memory until it is published. Measured peak of the worker and its parser processes together (resident memory summed over the process tree, sampled every 0.5 s): 1.2 GB for one batch of 4,649 files (31,000 functions); 6.0 GB for a first scan of 18,884 files and 176,850 functions at the default (3.7 GB of it the worker, which grows with what is indexed, and the rest its 12 parser processes). A smaller batch is not a memory lever: 2,000 files per batch peaked at 6.3 GB and took 62% longer.", 1, 100000),
        Setting("worker.pass_seconds", 1.0, float, "A background re-scan batch stops after this many seconds of parsing (at least one file), so a waiting request gets the worker. A scan that is being waited for is cut by worker.scan_budget alone.", 0.01, 600),
        Setting("worker.cpu_percent", 20, int, "Most of the whole machine's CPU (process CPU time over wall time and cores) the background re-scan may average.", 1, 100),
        Setting("worker.compact_idle_seconds", 600, int, "After this many seconds with nothing to do, the worker gives back the free space of the database file when more than 30% of it is free (the file is at least 32 MB). 0 turns it off.", 0, 86400),
        Setting("worker.yield_ms", 50, int, "Pause between two re-scan batches, so a waiting request is served first.", 0, 10000),
        Setting("worker.recent_days", 14.0, float, "A new file modified within this many days is indexed before older new files.", 0, 36500),
        Setting("worker.discovery_budget", 2000, int, "Files examined per pass when looking for new files.", 10, 1000000),
        Setting("worker.wake_min_gap", 5.0, float, "Minimum seconds between passes when a request wakes the worker.", 0, 3600),
        Setting("scan.workers", 0, int, "Parser processes a waiting scan uses; 0 means all cores but one. (The background drain uses as many as worker.cpu_percent of the machine allows.)", 0, 256),
        Setting("embedding.enabled", True, bool, "Embed in the background. Off also prevents the one-time model download."),
        Setting("embedding.top_n", 2000, int, "How many of the most-used nodes, edges and references get embedded.", 1, 10000000),
        Setting("embedding.half_life_days", 7.0, float, "Days for a usage score to halve.", 0.01, 3650),
        Setting("embedding.cpu_percent", 25, int, "Average share of one core the embedding process may use.", 1, 100),
        Setting("embedding.threads", 1, int, "Threads the embedding process may use (at most the number of cores).", 1, os.cpu_count() or 1),
        Setting("embedding.max_load_per_core", 1.0, float, "Pause embedding while the 1-minute load average per core exceeds this.", 0.05, 100),
        Setting("embedding.min_available_memory_mb", 1500, int, "Pause embedding while available memory is below this.", 0, 10000000),
        Setting("resolve.infer_by_unique_name", True, bool, "A C++ or Rust call on a receiver whose type is not known (`x.name()`, `p->name()`) gets an INFERRED edge to the one method called `name` when exactly one method of that name is defined in the project; two or more get none, and a Rust name the standard library also has (`new`, `len`, `push`...) gets none. Turn off to keep only the edges the declared types give (applied at the next publish; `drspec scan --full` applies it to every file)."),
        Setting("docs.enabled", False, bool, "Index Markdown documents as searchable sections linked to the code they name. Off by default; turn it on with: drspec config set docs.enabled true, then scan."),
        Setting("docs.extensions", "md,markdown", str, "Comma-separated extensions of the document files that are indexed."),
        Setting("docs.max_file_kb", 1024, int, "Document files larger than this are skipped.", 1, 1000000),
        Setting("strings.enabled", True, bool, "Read the YAML config files of the project: their keys, and the code that reads them by name (drspec strings get). On by default; turn it off with: drspec config set strings.enabled false, then scan."),
        Setting("strings.max_file_kb", 1024, int, "YAML config files larger than this are not read.", 1, 1000000),
        Setting("docs.keywords_per_section", 12, int, "Keywords kept per document section.", 1, 100),
        Setting("docs.max_links_per_section", 50, int, "Most code links kept for one document section (the best).", 1, 10000),
        Setting("docs.link_min_score", 0.3, float, "A link below this score is not stored.", 0, 1),
        Setting("docs.common_name_limit", 8, int, "A bare name carried by more functions than this creates no link on its own.", 1, 100000),
        Setting("docs.auto_ack_on_edit", True, bool, "Editing a section clears its links that were marked as drifted, and records the edit."),
        Setting("contracts.guidance", "guided", str, "Whether the assistant is told it may start the contract workflow (proposer, then critic) in a sub-agent by itself. Contracts themselves are always on (the contract tools, verify, the proposer and critic prompts, manual use); this only sets the guidance. guided (default): only on the three triggers (a PENDING or STALE function with callers about to change, a why/how question, changed functions from a scan), with the caps. free: the assistant may write a contract whenever it judges one useful, with the same caps. off: no auto-contract guidance in the MCP instructions, and the drspec-contracts skill is not written; the agent starts the workflow only when asked. The MCP server reads it when it starts; `drspec init --ide claude-code` rewrites the skill.", choices=("off", "guided", "free")),
        Setting("scan.ignore", "", str, "Comma-separated patterns of files and folders never indexed, although git tracks them. An entry with no glob is a folder (everything below it) or an exact file path relative to the project (docs/archive). A name with no `/` matches at any depth (`*.pb.cc`, `generated`), as in .gitignore; `*` and `?` stay within one folder, `**` crosses folders, `[ab]` is a set; a trailing `/` means folders only. A comma separates entries, so a pattern cannot contain one. It is applied after scan.include, so it wins. Example: drspec config set scan.ignore '*.pb.cc,**/generated/**,docs/archive'. Generated build folders (CMake build trees, catkin devel and install) are left out by default; see scan.include."),
        Setting("scan.include", "", str, "Comma-separated folders (not patterns) indexed although .gitignore ignores them, for example generated code people read. Also the way to read a generated build folder (CMake build tree, catkin devel or install) that is left out by default."),
        Setting("usage.search_weight", 1.0, float, "Usage score added when a search returns an item.", 0, 1000),
        Setting("usage.lookup_weight", 5.0, float, "Usage score added when source_get/deps_get returns an item.", 0, 1000),
        Setting("trace.level", "off", str, "Write a trace of what drspec does to a log outside the project (see: drspec trace path): off, slow (only events at or above trace.slow_ms) or all.", choices=("off", "slow", "all")),
        Setting("trace.slow_ms", 500.0, float, "At trace.level slow, the shortest event that is written.", 0, 3600000),
        Setting("trace.max_mb", 20.0, float, "Size at which a project's trace log is renamed to <name>.log.1 (one older file is kept).", 0.01, 100000),
        Setting("trace.keep_days", 7.0, float, "Trace logs (of every project) not written for this many days are deleted when the worker starts.", 0.01, 3650),
        Setting("trace.max_total_mb", 200.0, float, "When all trace logs together exceed this, the oldest are deleted first (the one in use stays).", 1, 1000000),
    ]
}


class SettingError(ValueError):
    """An unknown key or a value that does not fit the setting."""


def _setting(key: str) -> Setting:
    try:
        return SETTINGS[key]
    except KeyError:
        raise SettingError(f"Unknown setting: {key!r}. Known: {', '.join(sorted(SETTINGS))}.") from None


def parse_value(setting: Setting, raw: Any) -> Any:
    """`raw` (a CLI string, a file value or an MCP JSON value) as the setting's type, or `SettingError`."""
    try:
        if setting.kind is bool:
            if isinstance(raw, bool):
                value: Any = raw
            elif str(raw).strip().lower() in ("true", "on", "yes", "1"):
                value = True
            elif str(raw).strip().lower() in ("false", "off", "no", "0"):
                value = False
            else:
                raise ValueError
        elif setting.kind is str:
            value = str(raw).strip().lower()
        elif setting.kind is int:
            if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
                raise ValueError
            value = int(raw)
        else:
            if isinstance(raw, bool):
                raise ValueError
            value = float(raw)
    except (TypeError, ValueError):
        raise SettingError(f"{setting.key} expects {setting.kind.__name__}, got {raw!r}.") from None

    if setting.choices is not None and value not in setting.choices:
        raise SettingError(f"{setting.key} must be one of {', '.join(setting.choices)}, got {raw!r}.")
    if setting.kind not in (bool, str):
        if setting.minimum is not None and value < setting.minimum:
            raise SettingError(f"{setting.key} must be at least {setting.minimum:g}, got {value:g}.")
        if setting.maximum is not None and value > setting.maximum:
            raise SettingError(f"{setting.key} must be at most {setting.maximum:g}, got {value:g}.")
    return value


# -----------------------------------------------------------------------------
# The file: where it is, how it is parsed, what it says
# -----------------------------------------------------------------------------


def config_path(target: Union[str, os.PathLike, Any, None]) -> Optional[Path]:
    """The settings file of a project, from its database file (a path) or from an open connection to it (its database file, read with
    `PRAGMA database_list`). None when the database has no file (in memory): its settings are the defaults and cannot be set."""
    if target is None:
        return None
    if isinstance(target, (str, os.PathLike)):
        return Path(target).parent / CONFIG_FILE
    try:
        rows = target.execute("PRAGMA database_list").fetchall()
    except Exception:  # noqa: BLE001 - a connection that cannot say where its file is: no file to read or write
        return None
    file = rows[0][2] if rows else None
    return Path(file).parent / CONFIG_FILE if file else None


def _library_loads():
    """`tomllib` (or `tomli`) `loads`, when one is importable; None otherwise (the built-in parser is used)."""
    for name in ("tomllib", "tomli"):
        try:
            module = __import__(name)
        except ImportError:
            continue
        return module.loads
    return None


_SECTION = re.compile(r"^\[\s*([A-Za-z0-9_-]+)\s*\]\s*(#.*)?$")
_ASSIGN = re.compile(r"^([A-Za-z0-9_.-]+)\s*=\s*(.*)$")
_INTEGER = re.compile(r"^[+-]?\d[\d_]*$")
_FLOAT = re.compile(r"^[+-]?\d[\d_]*(\.\d[\d_]*)?([eE][+-]?\d+)?$")
_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "r": "\r"}


@dataclass
class Document:
    """What a parse of the file gives: each key's value with its line, and the lines that do not parse (line, message)."""

    values: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)


def _value(text: str) -> Any:
    """One value of the built-in parser: a basic or literal string, true or false, an integer or a float, then an optional comment."""
    text = text.strip()
    if text[:1] in ('"', "'"):
        quote = text[0]
        out: list = []
        index = 1
        while index < len(text):
            char = text[index]
            if char == quote:
                rest = text[index + 1 :].strip()
                if rest and not rest.startswith("#"):
                    raise ValueError("text after the string")
                return "".join(out)
            if char == "\\" and quote == '"':
                escaped = text[index + 1 : index + 2]
                if escaped not in _ESCAPES:
                    raise ValueError("an unknown escape in the string")
                out.append(_ESCAPES[escaped])
                index += 2
                continue
            out.append(char)
            index += 1
        raise ValueError("the string is not closed")
    token = text.split("#", 1)[0].strip()
    if token == "true":
        return True
    if token == "false":
        return False
    if _INTEGER.match(token):
        return int(token.replace("_", ""))
    if _FLOAT.match(token):
        return float(token.replace("_", ""))
    raise ValueError("a value must be a string, a number or true or false")


def _parse_lines(text: str) -> Document:
    """The built-in parser: sections and `key = value` lines. A line it cannot read is a problem, and the others still count."""
    document = Document()
    section = ""
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = _SECTION.match(line)
        if header:
            section = header.group(1)
            continue
        assign = _ASSIGN.match(line)
        if assign is None:
            document.problems.append((number, "not a setting: write `key = value` under a [section]"))
            continue
        key = f"{section}.{assign.group(1)}" if section else assign.group(1)
        if key in document.values:
            document.problems.append((number, f"{key} is set twice"))
            continue
        try:
            document.values[key] = (_value(assign.group(2)), number)
        except ValueError as error:
            document.problems.append((number, f"{key}: {error}"))
    return document


def _key_lines(text: str) -> dict:
    """The line of each key, found by the same scan of section and key lines (for messages about values the library parsed)."""
    lines: dict = {}
    section = ""
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        header = _SECTION.match(line) if line else None
        if header:
            section = header.group(1)
            continue
        assign = _ASSIGN.match(line) if line and not line.startswith("#") else None
        if assign:
            key = f"{section}.{assign.group(1)}" if section else assign.group(1)
            lines.setdefault(key, number)
    return lines


def _flatten(table: dict, prefix: str = "") -> list:
    found: list = []
    for name, value in table.items():
        key = f"{prefix}{name}"
        if isinstance(value, dict):
            found.extend(_flatten(value, key + "."))
        else:
            found.append((key, value))
    return found


def parse_document(text: str) -> Document:
    """The settings of a file's text. The library parser when one is importable and the text parses; else the built-in parser, which
    keeps every line that parses and reports the others (so a broken line costs its own key only)."""
    loads = _library_loads()
    if loads is not None:
        try:
            table = loads(text)
        except Exception:  # noqa: BLE001 - a syntax error: the built-in parser finds the line and keeps the rest
            return _parse_lines(text)
        lines = _key_lines(text)
        document = Document()
        for key, value in _flatten(table):
            document.values[key] = (value, lines.get(key, 0))
        return document
    return _parse_lines(text)


@dataclass(frozen=True)
class Snapshot:
    """The settings the file gives: the valid values, and the problems (each a message that names the file and the line)."""

    path: Optional[Path]
    values: dict
    problems: tuple


_EMPTY = Snapshot(None, {}, ())
_CACHE: dict = {}


def _build(path: Path, text: str) -> Snapshot:
    document = parse_document(text)
    values: dict = {}
    problems: list = []
    for key, (raw, line) in document.values.items():
        where = f"{path}, line {line}" if line else str(path)
        if key not in SETTINGS:
            problems.append(f"{where}: unknown setting {key!r} (known: {', '.join(sorted(SETTINGS))})")
            continue
        try:
            values[key] = parse_value(SETTINGS[key], raw)
        except SettingError as error:
            problems.append(f"{where}: {error}")
    for line, message in document.problems:
        problems.append(f"{path}, line {line}: {message}")
    return Snapshot(path, values, tuple(problems))


def snapshot(target: Any) -> Snapshot:
    """What the file of `target` (a database path or connection, see `config_path`) gives now. One `stat` call when the file is unchanged
    since the last read; the file is parsed again only when its modified time or size changed."""
    path = config_path(target)
    if path is None:
        return _EMPTY
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return Snapshot(path, {}, ())
    signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)  # (an editor's save or our own write replaces the file: a new inode)
    cached = _CACHE.get(str(path))
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        result = Snapshot(path, {}, (f"{path}: cannot be read ({error}); the defaults are used",))
    else:
        result = _build(path, text)
    _CACHE[str(path)] = (signature, result)
    return result


def problems_of(target: Any) -> list:
    """The messages about the file of `target` that a person should read (a line that does not parse, a value that does not fit, a
    `scan.ignore` entry that is not a valid pattern: it leaves out nothing, and the message names it)."""
    return list(snapshot(target).problems) + bad_entries(value_of("scan.ignore", target)[0])


def value_of(key: str, target: Any, environ: Optional[dict] = None) -> tuple:
    """The value of a setting and where it comes from: `environment` (its variable, when it is set and fits), `file`, or `default`."""
    setting = _setting(key)
    environment = os.environ if environ is None else environ
    variable = ENVIRONMENT.get(key)
    if variable and environment.get(variable, "").strip():
        try:
            return parse_value(setting, environment[variable].strip()), "environment"
        except SettingError:
            pass  # (an invalid environment value is reported by the command that reads it; the file is used here)
    found = snapshot(target).values
    if key in found:
        return found[key], "file"
    return setting.default, "default"


def get_setting(target: Any, key: str) -> Any:
    """The value of a setting (see `value_of`)."""
    return value_of(key, target)[0]


def read_all_settings(target: Any) -> dict:
    """Every setting as `{key: value}`, from one read of the file."""
    found = snapshot(target).values
    environment = os.environ
    values: dict = {}
    for key, setting in SETTINGS.items():
        variable = ENVIRONMENT.get(key)
        if variable and environment.get(variable, "").strip():
            try:
                values[key] = parse_value(setting, environment[variable].strip())
                continue
            except SettingError:
                pass
        values[key] = found.get(key, setting.default)
    return values


def list_settings(target: Any) -> list:
    rows = []
    for key, setting in SETTINGS.items():
        value, source = value_of(key, target)
        rows.append({"key": key, "value": value, "default": setting.default, "is_default": value == setting.default, "source": source,
                     "description": setting.description})
    return rows


# -----------------------------------------------------------------------------
# Writing: one line at a time, the comments and the order of the file kept
# -----------------------------------------------------------------------------


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _comment_of(rest: str) -> tuple:
    """(the spacing before the comment, the comment) of the rest of a value line (the comment starts at its `#` outside any string),
    or ('', '') when there is none."""
    quote = None
    for index, char in enumerate(rest):
        if quote:
            if char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif char == "#":
            head = rest[:index]
            return head[len(head.rstrip()):] or " ", rest[index:].rstrip()
    return "", ""


def _section_bounds(lines: list, section: str) -> Optional[tuple]:
    """(the index of the `[section]` line, the index of the next section's line or the end of the file), or None when there is none."""
    start = None
    for index, raw in enumerate(lines):
        header = _SECTION.match(raw.strip())
        if start is None:
            if header and header.group(1) == section:
                start = index
        elif header:
            return start, index
    return (start, len(lines)) if start is not None else None


def _with_value(text: Optional[str], key: str, value: Any) -> str:
    section, name = key.split(".", 1)
    assignment = f"{name} = {_literal(value)}"
    if not text:
        return "\n".join(list(HEADER) + ["", f"[{section}]", assignment]) + "\n"
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{section}]", assignment]
        return "\n".join(lines) + "\n"
    start, end = bounds
    for index in range(start + 1, end):
        found = re.match(rf"^(\s*){re.escape(name)}\s*=(.*)$", lines[index])
        if found:
            gap, comment = _comment_of(found.group(2))
            lines[index] = f"{found.group(1)}{assignment}{gap}{comment}"
            return "\n".join(lines) + "\n"
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, assignment)
    return "\n".join(lines) + "\n"


def _without_value(text: str, key: str) -> str:
    section, name = key.split(".", 1)
    lines = text.splitlines()
    bounds = _section_bounds(lines, section)
    if bounds is None:
        return text
    start, end = bounds
    for index in range(start + 1, end):
        if re.match(rf"^\s*{re.escape(name)}\s*=", lines[index]):
            del lines[index]
            return "\n".join(lines) + "\n"
    return text


def write_text(path: Path, text: str) -> None:
    """The file written whole, through a temporary file in the same folder (a reader never sees half of it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def set_setting(target: Any, key: str, raw: Any) -> Any:
    """Validate, then write the one line of the key (creating the file with its header on the first setting). A value that does not fit
    raises `SettingError` and the file is not touched. Returns the stored value."""
    setting = _setting(key)
    value = parse_value(setting, raw)
    path = config_path(target)
    if path is None:
        raise SettingError("this database has no folder of its own to keep the settings in (it is in memory).")
    current = path.read_text(encoding="utf-8") if path.exists() else None
    write_text(path, _with_value(current, key, value))
    return value


def reset_setting(target: Any, key: str) -> Any:
    """Remove the line of the key (the others stay). Returns the default."""
    setting = _setting(key)
    path = config_path(target)
    if path is not None and path.exists():
        text = path.read_text(encoding="utf-8")
        edited = _without_value(text, key)
        if edited != text:
            write_text(path, edited)
    return setting.default


def render_file(values: dict, note: str = "") -> str:
    """A whole settings file holding `values` (a dotted key to its value), in the registry's order: the header, the note if any, then one
    section per prefix with its `key = value` lines."""
    lines = list(HEADER) + [""]
    if note:
        lines += [note, ""]
    current = None
    for key in SETTINGS:
        if key not in values:
            continue
        section, name = key.split(".", 1)
        if section != current:
            if current is not None:
                lines.append("")
            lines.append(f"[{section}]")
            current = section
        lines.append(f"{name} = {_literal(values[key])}")
    return "\n".join(lines) + "\n"
