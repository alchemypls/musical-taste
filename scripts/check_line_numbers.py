"""By hand: load a big made-up file and check every play's line number, and which repeat is kept.

    uv run python scripts/check_line_numbers.py [LINES]

Writes data/check-lines.tsv (about 60 MB for a million lines; gitignored) and a fresh database
next to it, then deletes both. Each line's artist name is its own line number, so a play whose
stored line differs from its artist name was numbered wrong. Every 1000th line is repeated 500
lines later: the first of the two must be the one kept. A few broken lines are spread through.
"""

import resource
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # run as a script: the taste package is in the repo folder
from taste.load import connect, load

DATA = ROOT / "data"


def write(path: Path, count: int) -> tuple[set, set]:
    repeats, broken = set(), {7, count // 3, count // 3 + 1, count // 2, count - 1}
    with open(path, "wb") as f:
        for n in range(1, count + 1):
            if n in broken:
                f.write(b"listener_x\t2008-01-01T00:00:00Z\t\tline %d \xff\t\tBroken\n" % n)
                continue
            first = n - 500
            if first > 0 and first % 1000 == 0 and first not in broken:
                repeats.add(n)  # the same play as line `first`
                n_key = first
            else:
                n_key = n
            seconds = n_key % 86400
            stamp = b"2008-%02d-%02dT%02d:%02d:%02dZ" % (
                1 + n_key % 12, 1 + n_key % 28, seconds // 3600, seconds // 60 % 60, seconds % 60)
            f.write(b"listener_%03d\t%s\t\tline %d\t\tsong %d\n"
                    % (n_key % 997, stamp, n, n_key))
    return repeats, broken


def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    DATA.mkdir(exist_ok=True)
    path, db = DATA / "check-lines.tsv", DATA / "check-lines.duckdb"
    db.unlink(missing_ok=True)
    repeats, broken = write(path, count)
    con = connect(db)
    start, cpu = time.perf_counter(), time.process_time()
    result = load(con, path, source="check", version="1", dump_date=date(2009, 5, 5),
                  stop_line=0.01, work_dir=DATA)
    wall, cpu = time.perf_counter() - start, time.process_time() - cpu
    wrong = con.execute(
        "SELECT count(*) FROM plays WHERE artist_name <> 'line ' || line").fetchone()[0]
    kept_second = con.execute(
        f"SELECT count(*) FROM plays WHERE line IN ({','.join(map(str, repeats))})"
    ).fetchone()[0]
    rejected = {n for (n,) in con.execute("SELECT line FROM rejects").fetchall()}
    con.close()
    path.unlink()
    db.unlink()
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"{result.row_count} lines: {result.plays} plays, {result.duplicates} repeats, "
          f"rejects {result.rejects_by_reason}")
    print(f"load: {wall:.1f} s, {cpu:.1f} s of processor time ({cpu / wall:.1f} cores busy), "
          f"peak memory {peak:.0f} MB")
    print(f"plays with a wrong line number: {wrong}")
    print(f"repeats where the second line was kept: {kept_second} of {len(repeats)}")
    print(f"broken lines rejected at their own line: {rejected == broken}")
    ok = (wrong == 0 and kept_second == 0 and rejected == broken
          and result.duplicates == len(repeats))
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
