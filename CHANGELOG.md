# CHANGELOG
All notable changes to this project will be documented in this file.
- **Added** - new features
- **Changed** - updates to existing functionality
- **Deprecated** - features soon to be removed
- **Removed** - features removed in this release
- **Fixed** - bug fixes

## v2.0.0

Existing indexes are re-read automatically after the upgrade. Run `drspec scan --full` once to update Python `deps unused` results and the language label of `.c` files.

**Added**
- `drspec refs get <Owner::member>` (MCP `refs_get`): who reads and writes a C++ member, with `--kind`, `--path-prefix` and `--unresolved`.
- `drspec strings get <key>` (MCP `strings_get`): where a YAML config key is set and which code reads it.
- `drspec legend`, `drspec status --partial`, `drspec init --scan` / `--no-index`.
- `search --lines --by-function`; `search` also matches qualified names.
- `source get` options `--lines`, `--max-lines`, `--signature-only`, and several IDs in one call.
- Glob patterns in `scan.ignore`.
- Contract workflow guidance for the assistant, controlled by `contracts.guidance` (`off`, `guided`, `free`).
- Line spans on function results, and a notice when a file behind an answer changed since the last scan.

**Changed**
- Output is the compact form by default, in the CLI and MCP. Choose with `--format`, `DRSPEC_FORMAT` or `output.format`.
- Settings moved from the database to `_drspec/config.toml`; existing values are moved on first start.
- `status` and `scan` print a short summary (`status --details` and `scan --verbose` give the full one).
- `drspec init` starts background indexing.
- First scans and incremental updates are much faster, and Ctrl-C on a scan returns quickly.
- Generated CMake and catkin build folders are skipped.
- A `scan.ignore` entry without `/` now matches at any depth.
- `.c` files and C headers are labelled `c`, not `cpp`.
- The index takes less disk space, and the database file is compacted when idle.
- MCP server instructions now say when to use drspec instead of grep.

**Fixed**
- Far more C++ calls and member accesses resolve (inheritance, templates, type aliases, smart pointers, return types), and fewer files are read only in part.
- Rust: more calls on locally bound values resolve.
- `deps unused` no longer lists functions that are nested or passed as values (Python, JavaScript, TypeScript, Rust).
- Partly parsed or skipped functions are reported instead of looking absent.
- Very large first scans no longer stall.
- Upgrading while the worker is busy no longer interrupts its scan.
- OpenCV-style YAML files are read.
- Removed or ignored files no longer leave stale entries behind.
- DuckDB is limited to below 1.5 (below 1.3 on Python 3.8), because scans fail after a function rename on DuckDB 2.0, and 1.3 has to be compiled on 3.8.

**Removed**
- The `prefer_drspec` hook.

## v1.0.0

**Added**
- Background indexing worker and persistent code/dependency graph with incremental rescans.
- Local-embedding semantic search, qualified-name search, member references, and YAML key lookup.
- MCP server, agent tools, and IDE setup for assistant integrations.
- C, Rust, and TypeScript scanning, plus a live graph viewer.
- Parser diagnostics, trace tools, and worker status commands.

**Changed**
- Scans publish larger, cancellable batches; parser changes trigger background reindexing.
- Search and reference results identify stale or partially indexed files.
- Status and scan output is concise by default, with details available on request.
- Unreadable files are parked until changed or explicitly rescanned.

**Fixed**
- C/C++ and Rust parsing, call resolution, and template/member references.
- Worker startup, cancellation, and large-project indexing reliability.
- File deletion and parser migrations keep index records consistent.
- Semantic search reports embedding coverage and unavailable results.

**Removed**
- Legacy function `drspec queue` commands and table; the worker manages indexing and rescan work.
- The `prefer_drspec` grep hook; MCP instructions guide tool selection.

## v0.1.0

**Added**
- Initial CLI framework using Typer with command groups (init, scan, status, queue, contract, source, deps, learn, verify, vision)
- Project initialization command (`drspec init`) that creates `_drspec/` folder, database, and agent templates
- Code scanning with tree-sitter parsers for Python, JavaScript/TypeScript, and C++
- DuckDB database storage with schema for contracts, artifacts, queue, dependencies, and reasoning traces
- Contract management commands (save, get, list) with confidence scoring
- Queue system for processing functions with peek/next operations
- JSON output formatter with `--json` and `--pretty` flags for agent compatibility
- PyInstaller binary setup for standalone executable distribution
- Status command for project overview
- Source code extraction and artifact management
- Runtime verification framework
- Learning system for bug-driven contract improvement
- Vision analysis for visual debugging and anomaly detection
- Dependency analysis and visualization
- Comprehensive test suite covering CLI, parsers, database, and core functionality
