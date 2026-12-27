"""The one-time move of the settings out of the database into `_drspec/config.toml`.

Before the settings file, the settings were rows of the database's `config` table (`setting:<key>`). On the first start after the upgrade
(the worker's start, or `init`), when the file does not exist yet, the rows with a value that is not the default are written to the file, and
then every settings row is deleted from the table. A backup of the database is taken first, in a new folder for each run. Running it again
does nothing once the file exists. A failure before the rows are deleted leaves the database as it was, and the report says so.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from drspec.core.settings import CONFIG_FILE, SETTINGS, SettingError, parse_value, render_file, write_text

ROW_PREFIX = "setting:"
MOVED_NOTE = "# moved from the database: these settings were rows of the database's config table."


def _backup(db_path: Path, conn) -> Path:
    """A copy of the database (and its write-ahead log) in a new folder of its own: `_drspec/backups/settings-<time>/`."""
    conn.execute("CHECKPOINT")
    folder = db_path.parent / "backups" / f"settings-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    folder.mkdir(parents=True, exist_ok=False)
    shutil.copy2(db_path, folder / db_path.name)
    wal = db_path.with_name(db_path.name + ".wal")
    if wal.exists():
        shutil.copy2(wal, folder / wal.name)
    return folder


def migrate_from_database(db_path: Path) -> str:
    """Move the settings rows of the database into the settings file, once. Returns one line for the person (or '' when there is nothing to
    say: no file to make, no rows to move)."""
    config = db_path.parent / CONFIG_FILE
    if config.exists() or not db_path.exists():
        return ""
    import duckdb

    conn = duckdb.connect(str(db_path))
    try:
        rows = conn.execute("SELECT key, value FROM config WHERE key LIKE ?", [ROW_PREFIX + "%"]).fetchall()
        if not rows:
            return ""
        moved: dict = {}
        skipped: list = []
        for key, raw in rows:
            name = key[len(ROW_PREFIX):]
            if name not in SETTINGS:
                skipped.append(name)
                continue
            try:
                value = parse_value(SETTINGS[name], json.loads(raw))
            except (SettingError, ValueError, TypeError):
                skipped.append(name)
                continue
            if value != SETTINGS[name].default or type(value) is not type(SETTINGS[name].default):
                moved[name] = value
        folder = _backup(db_path, conn)
        wrote = False
        try:
            if moved:
                write_text(config, render_file(moved, note=MOVED_NOTE))
                wrote = True
            conn.execute("DELETE FROM config WHERE key LIKE ?", [ROW_PREFIX + "%"])
        except Exception as error:  # noqa: BLE001 - the rows go only after the file is written; a failure leaves both as they were
            if wrote:
                config.unlink(missing_ok=True)  # (so the next start moves them again)
            return f"could not move the settings out of the database ({error}); the database is unchanged (backup: {folder})"
        notes = [f"moved {len(moved)} setting(s) from the database to {config}" if moved else f"removed {len(rows)} settings row(s) from the database (all at their defaults: no file written)"]
        if skipped:
            notes.append(f"dropped {len(skipped)} row(s) that do not fit a setting: {', '.join(sorted(set(skipped)))}")
        notes.append(f"backup: {folder}")
        return "; ".join(notes)
    finally:
        conn.close()
