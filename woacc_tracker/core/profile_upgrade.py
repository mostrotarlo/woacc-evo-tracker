"""Back up a shared profile or import a legacy Tracker profile without overwriting either."""
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from shutil import copyfile
from tempfile import mkdtemp


def _absolute(value, base):
    path = Path(value).expanduser()
    return (base / path).resolve()


def upgrade_profile(source, target):
    source, target = source.resolve(), target.resolve()
    if source.is_dir():
        source = source / "config.json"
    original = source.read_bytes()
    settings = json.loads(original.decode("utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError("The source config must contain a JSON object.")
    database = _absolute(settings.get("database_path") or "woacc_tracker.db", source.parent)
    if not database.is_file():
        raise FileNotFoundError(f"Tracker database not found: {database}")
    reuse = source == target
    target_db = target.parent / "woacc_tracker.db"
    if not reuse and (target.exists() or any(Path(str(target_db) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal"))):
        raise FileExistsError("Destination already has a profile. No data was overwritten.")

    backup_root = target.parent / "upgrade_backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    backup = Path(mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=backup_root))
    (backup / "config.json").write_bytes(original)
    snapshot = backup / "woacc_tracker.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(snapshot)) as out:
            db.backup(out)
            if out.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("The database backup failed its integrity check.")
            if not out.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                raise ValueError("The source database does not contain Tracker sessions.")
    if reuse:
        return "backup", backup

    settings["database_path"] = str(target_db)
    for key in ("evo_manager_path", "accweb_path"):
        if settings.get(key):
            settings[key] = str(_absolute(settings[key], source.parent))
    for entry in settings.get("sources") or []:
        for key in ("path", "server_log_path"):
            if entry.get(key):
                entry[key] = str(_absolute(entry[key], source.parent))
    created_db = False
    created_config = False
    try:
        # Exclusive creation protects against a destination appearing after the check.
        with target_db.open("xb"):
            created_db = True
        copyfile(snapshot, target_db)
        with target.open("x", encoding="utf-8") as file:
            created_config = True
            json.dump(settings, file, ensure_ascii=False, indent=2)
    except Exception:
        if created_config:
            target.unlink(missing_ok=True)
        if created_db:
            target_db.unlink(missing_ok=True)
        raise
    return "import", backup


def main(argv):
    import argparse
    from .config import CONFIG_PATH

    parser = argparse.ArgumentParser(description="Back up or import an existing WOACC Tracker profile.")
    parser.add_argument("source", nargs="?", type=Path, help="Old profile directory or config.json")
    args = parser.parse_args(argv)
    source = args.source or CONFIG_PATH
    if args.source is None and not source.is_file():
        raw = input("Old profile folder / Ancienne configuration / Vecchia cartella dati / Carpeta de datos: ").strip().strip('"')
        if not raw:
            return 1
        source = Path(raw)
    try:
        action, backup = upgrade_profile(source, CONFIG_PATH)
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError) as error:
        print(f"Upgrade failed / Aggiornamento non riuscito: {error}")
        return 1
    print(f"{action.upper()} OK - {backup}")
    return 0
