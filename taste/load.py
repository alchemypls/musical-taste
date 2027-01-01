"""Load one play file into DuckDB: a manifest, the plays, and every bad line with its reason.

A load is all or nothing: it runs in one transaction, and any failure, or rejects over the stop
line, leaves every table as it was.

How the lines are read: the file goes through in bundles of about BUNDLE_LINES lines, top to
bottom, each cut where the listener changes, so one bundle is in memory at a time. DuckDB's reader
can't take every byte a file may hold (broken UTF-8 is dropped, a carriage return fails the whole
file), so each bundle is first copied with an empty line in place of each line DuckDB couldn't
read, keeping that line's raw bytes. DuckDB then reads the copy in parallel, one row per line, in
file order: row N of the bundle is its Nth line. A bundle's repeats are checked against every play
stored before it, this load's earlier bundles too, so a listener whose lines come back later in
the file is still stored once.
"""

import hashlib
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

SCHEMA = Path(__file__).with_name("schema.sql")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"  # Last.fm-1K: 2009-04-08T01:57:47Z, UTC
DELIMITER = b"\x01\x02\x03\x04"  # DuckDB must not split lines: a separator no text line holds
CHUNK = 16 * 1024 * 1024
BUNDLE_LINES = 250_000  # lines per bundle, before the cut at the next change of listener
MEMORY_LIMIT = "2GB"  # DuckDB's cap; the process needs about 1 GB more, and the box has 3.6 GB
EXAMPLES = 5  # line numbers shown per reason when a load stops

# One reason per reject: the first check it fails, in this order. The first two are found while
# copying, the rest in SQL.
REASONS = ["bad_encoding", "bad_line", "bad_fields", "no_listener", "no_time", "bad_time",
           "time_out_of_range"]


class LoadRefused(Exception):
    """The file's checksum is already in a manifest: it was loaded before."""


class LoadStopped(Exception):
    """More rejects than the stop line allows: nothing was written."""

    def __init__(self, row_count: int, stop_line: float, rejects: dict, examples: dict):
        self.row_count, self.stop_line = row_count, stop_line
        self.rejects_by_reason, self.examples = rejects, examples
        total = sum(rejects.values())
        lines = [
            f"Stopped: {total} rejects of {row_count} lines ({total / row_count:.2%}), more than"
            + f" the stop line of {stop_line:.2%}. Nothing was written, and the file is kept."
        ]
        for reason, count in sorted(rejects.items()):
            shown = ", ".join(str(n) for n in examples[reason])
            more = ", ..." if count > len(examples[reason]) else ""
            lines.append(f"  {reason}: {count} (lines {shown}{more})")
        super().__init__("\n".join(lines))


@dataclass
class LoadResult:
    manifest_id: int
    row_count: int
    plays: int
    duplicates: int
    rejects_by_reason: dict


def connect(db: str | os.PathLike, memory_limit: str = MEMORY_LIMIT) -> duckdb.DuckDBPyConnection:
    """Open the database. Its tables are made by the first load that commits."""
    return duckdb.connect(str(db), config={"memory_limit": memory_limit, "threads": 4})


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _lines(path: Path):
    """The file's lines as bytes, without their newline; a last line without one counts too."""
    rest = b""
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            *lines, rest = (rest + block).split(b"\n")
            yield from lines
    if rest:
        yield rest


def _listener(line: bytes) -> bytes:
    return line.split(b"\t", 1)[0]


def bundles(path: Path, size: int):
    """The file's lines in bundles of at least `size` lines, each cut where the listener changes
    (the last may be smaller). The cut only keeps memory small; a listener's lines may come back
    in a later bundle."""
    bundle: list[bytes] = []
    for line in _lines(path):
        if len(bundle) >= size and _listener(line) != _listener(bundle[-1]):
            yield bundle
            bundle = []
        bundle.append(line)
    if bundle:
        yield bundle


def copy_readable(lines: list[bytes], first: int, copy: Path) -> list[tuple[int, bytes, str]]:
    """Copy a bundle whose first line is line `first`, blanking lines DuckDB can't read. Returns
    the blanked lines (line number, raw bytes, reason)."""
    blanked: list = []
    with open(copy, "wb") as dst:
        _copy_lines(b"\n".join(lines) + b"\n", first - 1, dst, blanked)
    return blanked


def _unreadable(text: bytes) -> str | None:
    """Why DuckDB couldn't read this text as whole lines, or None if it can."""
    try:
        text.decode("utf-8")
    except UnicodeDecodeError:
        return "bad_encoding"
    if b"\r" in text or DELIMITER in text:  # a carriage return fails DuckDB's whole read
        return "bad_line"
    return None


def _copy_lines(block: bytes, count: int, dst, blanked: list) -> int:
    if _unreadable(block) is None:  # the usual case: the whole block at once
        dst.write(block)
        return count + block.count(b"\n")
    for line in block.split(b"\n")[:-1]:
        count += 1
        reason = _unreadable(line)
        if reason is None:
            dst.write(line + b"\n")
        else:
            blanked.append((count, line, reason))
            dst.write(b"\n")
    return count


def load(
    con: duckdb.DuckDBPyConnection,
    path: str | os.PathLike,
    *,
    source: str,
    version: str,
    dump_date: date,
    time_from: date = date(2002, 1, 1),
    stop_line: float = 0.001,
    work_dir: str | os.PathLike | None = None,
    bundle_lines: int | None = None,
) -> LoadResult:
    """Load one file. work_dir holds one bundle's readable copy at a time (default: the system's
    temp folder). bundle_lines: lines per bundle (default BUNDLE_LINES)."""
    path = Path(path)
    size = bundle_lines or BUNDLE_LINES
    file_checksum = checksum(path)
    with tempfile.TemporaryDirectory(dir=work_dir) as work:
        copy = Path(work) / "readable.tsv"
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(SCHEMA.read_text())  # inside the transaction: a stopped load adds no tables
            if con.execute("SELECT 1 FROM manifests WHERE checksum = ?", [file_checksum]).fetchone():
                raise LoadRefused(f"Refused: {path.name} was loaded before (checksum {file_checksum}).")
            manifest_id = con.execute("SELECT nextval('manifest_ids')").fetchone()[0]
            stored = {n for (n,) in con.execute("SELECT DISTINCT listener FROM plays").fetchall()}
            row_count = 0
            for lines in bundles(path, size):
                blanked = copy_readable(lines, row_count + 1, copy)
                _load_bundle(con, copy, row_count + 1, len(lines), blanked, dump_date, time_from,
                             manifest_id, stored)
                row_count += len(lines)
            result = _finish(con, manifest_id, path.name, file_checksum, row_count, source,
                             version, dump_date, time_from, stop_line)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            for table in ["_raw", "_lines", "_blanked", "_checked", "_new"]:
                con.execute(f"DROP TABLE IF EXISTS {table}")
        return result


def _load_bundle(con, copy, first, count, blanked, dump_date, time_from, manifest_id,
                 stored: set) -> None:
    """stored: the listeners with plays in the table, before this bundle; the bundle adds its own."""
    _read_lines(con, copy, first, count, blanked)
    _check_lines(con, dump_date, time_from)
    listeners = {n for (n,) in con.execute(
        "SELECT DISTINCT listener FROM _checked WHERE reason IS NULL").fetchall()}
    _pick_new_plays(con, check_stored=not listeners.isdisjoint(stored))
    _write_rows(con, manifest_id)
    stored |= listeners


def _finish(con, manifest_id, file_name, file_checksum, row_count, source, version, dump_date,
            time_from, stop_line) -> LoadResult:
    """After the last bundle: stop over the stop line, else write the manifest."""
    rejects = dict(con.execute(
        "SELECT reason, count(*) FROM rejects WHERE manifest_id = ? GROUP BY reason", [manifest_id]
    ).fetchall())
    if row_count and sum(rejects.values()) / row_count > stop_line:
        examples = {
            reason: [n for (n,) in con.execute(
                """SELECT line FROM rejects WHERE manifest_id = ? AND reason = ?
                   ORDER BY line LIMIT ?""", [manifest_id, reason, EXAMPLES]
            ).fetchall()]
            for reason in rejects
        }
        raise LoadStopped(row_count, stop_line, rejects, examples)
    good = row_count - sum(rejects.values())
    new = con.execute("SELECT count(*) FROM plays WHERE manifest_id = ?", [manifest_id]).fetchone()[0]
    con.execute(
        """INSERT INTO manifests (id, source, version, file_name, checksum, row_count, plays,
               duplicates, rejects_by_reason, time_from, dump_date, stop_line, loaded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, MAP(?::VARCHAR[], ?::BIGINT[]), ?, ?, ?, ?)""",
        [manifest_id, source, version, file_name, file_checksum, row_count, new, good - new,
         list(rejects), list(rejects.values()), time_from, dump_date, stop_line,
         datetime.now(UTC).replace(tzinfo=None)],
    )
    return LoadResult(manifest_id, row_count, new, good - new, rejects)


def _read_lines(con, copy, first, row_count, blanked) -> None:
    # Parallel read. With insertion order kept (DuckDB's default), rows get rowids in file order,
    # one apart; a temp table's first rowid isn't 0, so n counts from it, and from the bundle's
    # first line.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _raw AS
        SELECT line FROM read_csv('{copy}', columns = {{'line': 'VARCHAR'}},
            delim = '{DELIMITER.decode()}', quote = '', escape = '', header = false,
            auto_detect = false, new_line = '\\n')
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _lines AS
        SELECT rowid - (SELECT min(rowid) FROM _raw) + ? AS n, line FROM _raw
    """, [first])
    con.execute("DROP TABLE _raw")
    rows, low, last = con.execute("SELECT count(*), min(n), max(n) FROM _lines").fetchone()
    if rows != row_count or (rows and (low, last) != (first, first + rows - 1)):  # never expected
        raise RuntimeError(f"DuckDB read {rows} lines of {row_count}, numbered {low} to "
                           f"{last}; nothing was loaded.")
    con.execute("CREATE OR REPLACE TEMP TABLE _blanked (n BIGINT, raw BLOB, reason VARCHAR)")
    if blanked:
        con.executemany("INSERT INTO _blanked VALUES (?, ?, ?)", blanked)


def _check_lines(con, dump_date, time_from) -> None:
    # One reason per line, the first check it fails, in REASONS order.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _checked AS
        WITH split AS (
            SELECT l.n, l.line, b.raw, b.reason AS blanked_reason,
                   string_split(l.line, chr(9)) AS f
            FROM _lines l LEFT JOIN _blanked b ON b.n = l.n
        ), parsed AS (
            SELECT *, try_strptime(f[2], '{TIME_FORMAT}') AS t FROM split
        )
        SELECT n,
            coalesce(raw, encode(coalesce(line, ''))) AS raw,
            CASE WHEN blanked_reason IS NOT NULL THEN blanked_reason
                 WHEN line IS NULL OR len(f) <> 6 THEN 'bad_fields'
                 WHEN f[1] = '' THEN 'no_listener'
                 WHEN f[2] = '' THEN 'no_time'
                 WHEN t IS NULL THEN 'bad_time'
                 WHEN t < ?::TIMESTAMP OR t >= ?::DATE + INTERVAL 1 DAY THEN 'time_out_of_range'
            END AS reason,
            f[1] AS listener, t AS time, nullif(f[3], '') AS artist_id, f[4] AS artist_name,
            nullif(f[5], '') AS recording_id, f[6] AS recording_name
        FROM parsed
    """, [time_from, dump_date])


def _pick_new_plays(con, check_stored: bool) -> None:
    # A play is stored once: the first line in file order, and only if no play stored before it
    # has its key: an earlier file's, or an earlier bundle's of this load. A stored play can only
    # match one of its own listener, so when no listener of the bundle has stored plays
    # (check_stored False) that check is skipped: it reads every stored play.
    stored_check = """AND NOT EXISTS (SELECT 1 FROM plays p WHERE p.listener = c.listener
                          AND p.time = c.time AND p.recording_name = c.recording_name)"""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _new AS
        SELECT c.* FROM _checked c
        WHERE c.reason IS NULL
          {stored_check if check_stored else ""}
        QUALIFY row_number() OVER (PARTITION BY listener, time, recording_name ORDER BY n) = 1
    """)


def _write_rows(con, manifest_id: int) -> None:
    con.execute("""
        INSERT INTO rejects SELECT ?, n, raw, reason FROM _checked WHERE reason IS NOT NULL
    """, [manifest_id])
    con.execute("""
        INSERT INTO plays SELECT listener, time, artist_id, artist_name, recording_id,
            recording_name, ?, n FROM _new
    """, [manifest_id])
