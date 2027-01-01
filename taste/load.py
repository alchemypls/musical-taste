"""Load one play file into DuckDB: a manifest, the plays, and every bad line with its reason.

A load is all or nothing: it runs in one transaction, and any failure, or rejects over the stop
line, leaves every table as it was.

How the lines are read: DuckDB's reader can't take every byte a file may hold (broken UTF-8 is
dropped, a carriage return fails the whole file). So one Python pass first copies the file, and
puts an empty line in place of each line DuckDB couldn't read, keeping that line's raw bytes.
DuckDB then reads the copy in parallel, one row per line, in file order: row N is line N.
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


def connect(db: str | os.PathLike) -> duckdb.DuckDBPyConnection:
    """Open the database. Its tables are made by the first load that commits."""
    return duckdb.connect(str(db), config={"memory_limit": "3GB", "threads": 4})


def copy_readable(path: Path, copy: Path) -> tuple[str, int, list[tuple[int, bytes]]]:
    """Copy the file, blanking lines DuckDB can't read. Returns checksum, line count, the blanked
    lines (line number, raw bytes, reason)."""
    digest, count, blanked, rest = hashlib.sha256(), 0, [], b""
    with open(path, "rb") as src, open(copy, "wb") as dst:
        while block := src.read(CHUNK):
            digest.update(block)
            block, rest = rest + block, b""
            cut = block.rfind(b"\n") + 1
            block, rest = block[:cut], block[cut:]
            count = _copy_lines(block, count, dst, blanked)
        if rest:  # a last line without its newline
            count = _copy_lines(rest + b"\n", count, dst, blanked)
    return digest.hexdigest(), count, blanked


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
) -> LoadResult:
    """Load one file. work_dir holds the readable copy for the load's length (default: the
    system's temp folder); it needs as much free space as the file."""
    path = Path(path)
    with tempfile.TemporaryDirectory(dir=work_dir) as work:
        copy = Path(work) / "readable.tsv"
        checksum, row_count, blanked = copy_readable(path, copy)
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(SCHEMA.read_text())  # inside the transaction: a stopped load adds no tables
            if con.execute("SELECT 1 FROM manifests WHERE checksum = ?", [checksum]).fetchone():
                raise LoadRefused(f"Refused: {path.name} was loaded before (checksum {checksum}).")
            result = _load_in_transaction(
                con, copy, path.name, checksum, row_count, blanked,
                source, version, dump_date, time_from, stop_line,
            )
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            for table in ["_raw", "_lines", "_blanked", "_checked", "_new"]:
                con.execute(f"DROP TABLE IF EXISTS {table}")
        return result


def _load_in_transaction(con, copy, file_name, checksum, row_count, blanked,
                         source, version, dump_date, time_from, stop_line) -> LoadResult:
    _read_lines(con, copy, row_count, blanked)
    _check_lines(con, dump_date, time_from)
    rejects = dict(con.execute(
        "SELECT reason, count(*) FROM _checked WHERE reason IS NOT NULL GROUP BY reason"
    ).fetchall())
    if row_count and sum(rejects.values()) / row_count > stop_line:
        examples = {
            reason: [n for (n,) in con.execute(
                "SELECT n FROM _checked WHERE reason = ? ORDER BY n LIMIT ?", [reason, EXAMPLES]
            ).fetchall()]
            for reason in rejects
        }
        raise LoadStopped(row_count, stop_line, rejects, examples)
    _pick_new_plays(con)
    good = row_count - sum(rejects.values())
    new = con.execute("SELECT count(*) FROM _new").fetchone()[0]
    manifest_id = con.execute(
        """INSERT INTO manifests (source, version, file_name, checksum, row_count, plays,
               duplicates, rejects_by_reason, time_from, dump_date, stop_line, loaded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, MAP(?::VARCHAR[], ?::BIGINT[]), ?, ?, ?, ?)
           RETURNING id""",
        [source, version, file_name, checksum, row_count, new, good - new,
         list(rejects), list(rejects.values()), time_from, dump_date, stop_line,
         datetime.now(UTC).replace(tzinfo=None)],
    ).fetchone()[0]
    _write_rows(con, manifest_id)
    return LoadResult(manifest_id, row_count, new, good - new, rejects)


def _read_lines(con, copy, row_count, blanked) -> None:
    # Parallel read. With insertion order kept (DuckDB's default), rows get rowids in file order,
    # one apart; a temp table's first rowid isn't 0, so n counts from it.
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _raw AS
        SELECT line FROM read_csv('{copy}', columns = {{'line': 'VARCHAR'}},
            delim = '{DELIMITER.decode()}', quote = '', escape = '', header = false,
            auto_detect = false, new_line = '\\n')
    """)
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _lines AS
        SELECT rowid - (SELECT min(rowid) FROM _raw) + 1 AS n, line FROM _raw
    """)
    con.execute("DROP TABLE _raw")
    rows, first, last = con.execute("SELECT count(*), min(n), max(n) FROM _lines").fetchone()
    if rows != row_count or (rows and (first, last) != (1, rows)):  # never expected
        raise RuntimeError(f"DuckDB read {rows} lines of {row_count}, numbered {first} to "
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


def _pick_new_plays(con) -> None:
    # A play is stored once: the first line in file order, and only if no earlier file had it.
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _new AS
        SELECT c.* FROM _checked c
        WHERE c.reason IS NULL
          AND NOT EXISTS (SELECT 1 FROM plays p WHERE p.listener = c.listener
                          AND p.time = c.time AND p.recording_name = c.recording_name)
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
