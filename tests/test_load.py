"""The load gives the answers in tests/fixture/answers.toml, for all the fixture files."""

import ast
import hashlib
import tomllib
from pathlib import Path

import pytest

from taste import load as loader
from taste.__main__ import main
from taste.load import LoadRefused, LoadStopped, connect, load

FIXTURE = Path(__file__).parent / "fixture"
ANSWERS = tomllib.loads((FIXTURE / "answers.toml").read_text())
SETTINGS, EXPECT = ANSWERS["settings"], ANSWERS["expect"]
TABLES = ["manifests", "plays", "rejects"]


def run(con, name, version="1", stop_line=SETTINGS["stop_line_share"]):
    return load(con, FIXTURE / name, source="fixture", version=version,
                dump_date=SETTINGS["dump_date"], time_from=SETTINGS["time_from"].date(),
                stop_line=stop_line)


@pytest.fixture(autouse=True, params=[1, 3, loader.BUNDLE_LINES])
def bundle_lines(request, monkeypatch):
    # Every test at three bundle sizes: tiny bundles cut the fixture files into many.
    monkeypatch.setattr(loader, "BUNDLE_LINES", request.param)
    return request.param


@pytest.fixture
def con():
    c = connect(":memory:")
    yield c
    c.close()


def counts(con):
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}


def outcome(con, manifest_id):
    plays = [n for (n,) in con.execute(
        "SELECT line FROM plays WHERE manifest_id = ? ORDER BY line", [manifest_id]).fetchall()]
    rejects = [{"line": n, "reason": r} for n, r in con.execute(
        "SELECT line, reason FROM rejects WHERE manifest_id = ? ORDER BY line", [manifest_id]
    ).fetchall()]
    row = con.execute("""SELECT row_count, plays, duplicates, rejects_by_reason FROM manifests
                         WHERE id = ?""", [manifest_id]).fetchone()
    manifest = dict(zip(["row_count", "plays", "duplicates", "rejects_by_reason"], row))
    return plays, rejects, manifest


def check(con, result, key):
    plays, rejects, manifest = outcome(con, result.manifest_id)
    assert plays == EXPECT[key]["plays"]
    assert rejects == EXPECT[key]["rejects"]
    assert manifest == EXPECT[key]["manifest"]


def test_plays_tsv(con):
    check(con, run(con, "plays.tsv"), "plays_tsv")


def test_a_listener_coming_back_is_still_stored_once(con):
    check(con, run(con, "returning-user.tsv"), "returning_user_tsv")


def test_bundles_cut_only_where_the_listener_changes(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_bytes(b"a\t1\na\t2\nb\t3\nb\t4\nb\t5\nc\t6")  # no newline after the last line
    assert [len(b) for b in loader.bundles(f, 1)] == [2, 3, 1]
    assert [len(b) for b in loader.bundles(f, 3)] == [5, 1]  # 3 lines reached inside b's lines
    assert [len(b) for b in loader.bundles(f, 10)] == [6]


def test_second_dump_only_adds(con):
    run(con, "plays.tsv")
    check(con, run(con, "plays-dump2.tsv", version="2"), "plays_dump2_tsv")
    assert counts(con)["plays"] == EXPECT["after_both_loads"]["plays"]


def test_a_play_is_stored_once(con):
    run(con, "plays.tsv")
    run(con, "plays-dump2.tsv", version="2")
    total, keys = con.execute("""SELECT count(*), count(DISTINCT (listener, time, recording_name))
                                 FROM plays""").fetchone()
    assert total == keys


def test_plays_keep_their_line_as_written(con):
    # Every stored play is its cited line, field for field (storage/play-cites).
    run(con, "plays.tsv")
    lines = (FIXTURE / "plays.tsv").read_text().split("\n")
    for listener, time, aid, artist, rid, recording, n in con.execute(
        """SELECT listener, strftime(time, '%Y-%m-%dT%H:%M:%SZ'), coalesce(artist_id, ''),
                  artist_name, coalesce(recording_id, ''), recording_name, line FROM plays"""
    ).fetchall():
        assert lines[n - 1].split("\t") == [listener, time, aid, artist, rid, recording]


def test_manifest_records_the_source(con):
    result = run(con, "plays.tsv")
    row = con.execute("""SELECT source, version, file_name, checksum, time_from, dump_date,
                                stop_line FROM manifests WHERE id = ?""",
                      [result.manifest_id]).fetchone()
    checksum = hashlib.sha256((FIXTURE / "plays.tsv").read_bytes()).hexdigest()
    assert row == ("fixture", "1", "plays.tsv", checksum, SETTINGS["time_from"].replace(
        tzinfo=None), SETTINGS["dump_date"], SETTINGS["stop_line_share"])


def test_same_file_twice_is_refused(con):
    run(con, "plays.tsv")
    before = counts(con)
    with pytest.raises(LoadRefused):
        run(con, "plays.tsv", version="1 again")
    assert counts(con) == before


def test_stop_line_equal_loads(con):
    result = run(con, "stop-line-at.tsv", stop_line=SETTINGS["stop_line_share_edge_files"])
    check(con, result, "stop_line_at_tsv")


def test_stop_line_over_stops_and_writes_nothing(con):
    with pytest.raises(LoadStopped) as stopped:
        run(con, "stop-line-over.tsv", stop_line=SETTINGS["stop_line_share_edge_files"])
    assert con.execute("SELECT count(*) FROM duckdb_tables()").fetchone() == (0,)
    assert con.execute("SELECT count(*) FROM duckdb_sequences()").fetchone() == (0,)
    assert (FIXTURE / "stop-line-over.tsv").exists()
    assert stopped.value.rejects_by_reason == {"no_listener": 1, "no_time": 1}
    message = str(stopped.value)
    assert "2 rejects of 10 lines" in message
    assert "no_listener: 1 (lines 9)" in message and "no_time: 1 (lines 10)" in message


def test_stopped_first_command_leaves_no_database(tmp_path, capsys):
    db = tmp_path / "taste.duckdb"
    argv = ["load", str(FIXTURE / "stop-line-over.tsv"), "--db", str(db), "--source", "fixture",
            "--version", "1", "--dump-date", str(SETTINGS["dump_date"]),
            "--stop-line", str(SETTINGS["stop_line_share_edge_files"])]
    assert main(argv) == 1
    assert "Nothing was written" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_quotes_and_broken_characters(con):
    result = run(con, "odd-text.tsv", stop_line=SETTINGS["stop_line_share_odd_text"])
    check(con, result, "odd_text_tsv")
    names = con.execute("SELECT artist_name, recording_name FROM plays ORDER BY line").fetchall()
    exp = EXPECT["odd_text_tsv"]
    assert names == list(zip(exp["artist_names"], exp["recording_names"]))
    raw = con.execute("SELECT raw FROM rejects WHERE line = 3").fetchone()[0]
    assert raw == ast.literal_eval(exp["raw_line_3"])


def test_a_failed_load_changes_nothing_and_reruns_whole(con, monkeypatch):
    run(con, "plays.tsv")
    before = counts(con)
    write_rows = loader._write_rows

    def fail_after_writing(con, manifest_id):
        write_rows(con, manifest_id)  # the rows are in; the load dies before it commits
        raise RuntimeError("killed")

    monkeypatch.setattr(loader, "_write_rows", fail_after_writing)
    with pytest.raises(RuntimeError):
        run(con, "plays-dump2.tsv", version="2")
    assert counts(con) == before
    monkeypatch.undo()
    check(con, run(con, "plays-dump2.tsv", version="2"), "plays_dump2_tsv")
