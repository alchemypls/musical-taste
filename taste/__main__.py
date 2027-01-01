"""Command line: uv run python -m taste load FILE --source ... --version ... --dump-date ..."""

import argparse
import sys
from datetime import date
from pathlib import Path

from taste.load import BUNDLE_LINES, MEMORY_LIMIT, LoadRefused, LoadStopped, connect, load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m taste")
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("load", help="load one play file into the database")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--db", type=Path, default=Path("data/taste.duckdb"))
    cmd.add_argument("--source", required=True, help="e.g. lastfm-1k")
    cmd.add_argument("--version", required=True, help="this dump of the source")
    cmd.add_argument("--dump-date", type=date.fromisoformat, required=True,
                     help="a play on a later day is rejected")
    cmd.add_argument("--time-from", type=date.fromisoformat, default=date(2002, 1, 1),
                     help="a play before this day is rejected (default 2002-01-01)")
    cmd.add_argument("--stop-line", type=float, default=0.001,
                     help="stop if more than this share of lines are rejects (default 0.001)")
    cmd.add_argument("--bundle-lines", type=int, default=BUNDLE_LINES,
                     help=f"lines read at a time, cut where the listener changes (default {BUNDLE_LINES})")
    cmd.add_argument("--memory-limit", default=MEMORY_LIMIT,
                     help=f"DuckDB's memory cap (default {MEMORY_LIMIT})")
    args = parser.parse_args(argv)

    args.db.parent.mkdir(parents=True, exist_ok=True)
    new_db = not args.db.exists()
    con = connect(args.db, args.memory_limit)
    done = False
    try:
        result = load(con, args.file, source=args.source, version=args.version,
                      dump_date=args.dump_date, time_from=args.time_from,
                      stop_line=args.stop_line, work_dir=args.db.parent,
                      bundle_lines=args.bundle_lines)
        done = True
    except LoadRefused as refused:
        print(refused, file=sys.stderr)
        return 2
    except LoadStopped as stopped:
        print(stopped, file=sys.stderr)
        return 1
    finally:
        con.close()
        if new_db and not done:  # a first load that didn't finish leaves no database behind
            args.db.unlink(missing_ok=True)
            args.db.with_name(args.db.name + ".wal").unlink(missing_ok=True)
    rejects = ", ".join(f"{r} {n}" for r, n in sorted(result.rejects_by_reason.items()))
    print(f"Loaded {args.file.name}: {result.row_count} lines, {result.plays} new plays, "
          f"{result.duplicates} repeats skipped, rejects: {rejects or 'none'}. "
          f"Manifest {result.manifest_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
