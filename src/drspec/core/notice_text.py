"""The sentences the index notice and the line search say (no imports: the CLI's start-up reads them without the database).
"""

NOTE = "Index incomplete: {pending} of {total} files are not scanned yet; results may be missing. Run 'drspec scan <path>' to scan now."
#: What a line search says about the files it read that are not in the graph yet (`unscanned_files.hint`).
UNSCANNED_HINT = "Searched, but not in the graph yet, so hits in them are unlabelled. Run 'drspec scan' to add them."
#: What the MCP tool `unused` says about its list (`caveat`).
UNUSED_CAVEAT = (
    "Includes both functions with no caller/reference at all, and ones whose "
    "*only* caller/reference is itself a test (design.md §23 — see "
    "'only_test_callers' per function) — a dead-code candidate list, not proof "
    "either way. CLI entry points and anything reflection/framework-invoked are "
    "not excluded automatically (only dunder/magic methods are); use path_prefix "
    "to exclude a known entry-point directory."
)
