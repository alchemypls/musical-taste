"""The fixture's expected answers are complete and consistent.

This checks the answers file against the fixture rows only. It doesn't run a pipeline (there is
none yet) and doesn't compute any answer: the answers were written first, from the rules.
"""

import tomllib
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixture"
ANSWERS = tomllib.loads((FIXTURE / "answers.toml").read_text())

# Every first-version guard in the design (shape.json, phase "first"), as page/id.
GUARDS = {
    "consumer/one-command", "consumer/no-licensed-rows",
    "storage/manifest-first", "storage/play-cites",
    "ingestion/bad-rows", "ingestion/not-bad", "ingestion/stop-line",
    "ingestion/dump-is-version", "ingestion/play-key",
    "recovery/all-or-nothing", "recovery/one-writer", "recovery/leftover-raw",
    "interface/read-views", "interface/views-carry-run", "interface/run-row",
    "quality/flag-implausible", "quality/flags-from-rule",
    "tests/fixture-truth", "tests/slice-alarm", "tests/retry-same", "tests/answers-fixed",
    "performance/bench-record", "performance/within-budget",
    "operations/locked-versions", "operations/pinned-checksum", "operations/log-per-run",
    "timing/session-cover", "timing/session-settings",
}
# Rules that aren't guards but still need an answer.
RULES = {"timing/session-cut"}
# Answers that data can trigger, so they must name fixture rows. The rest are about how a run
# behaves, or need data the fixture can't hold.
NEEDS_ROWS = {
    "ingestion/bad-rows", "ingestion/not-bad", "ingestion/stop-line", "ingestion/play-key",
    "ingestion/dump-is-version", "storage/play-cites", "storage/manifest-first",
    "recovery/leftover-raw", "recovery/all-or-nothing", "quality/flag-implausible",
    "quality/flags-from-rule", "timing/session-cut", "timing/session-cover",
    "operations/pinned-checksum", "tests/retry-same",
}


FILES = [("plays.tsv", "plays_tsv"), ("plays-dump2.tsv", "plays_dump2_tsv"),
         ("stop-line-at.tsv", "stop_line_at_tsv"), ("odd-text.tsv", "odd_text_tsv"),
         ("returning-user.tsv", "returning_user_tsv")]
ALL_FILES = [name for name, _ in FILES] + ["stop-line-over.tsv"]


def lines(name: str) -> list[str]:
    # Bytes, because odd-text.tsv line 3 isn't valid UTF-8 on purpose; split at "\n" only,
    # because line 6 holds a carriage return on purpose.
    text = (FIXTURE / name).read_bytes().decode("utf-8", errors="replace")
    return text.removesuffix("\n").split("\n")


def name(answer: dict) -> str:
    return answer.get("guard") or answer["rule"]


def test_every_guard_and_rule_has_one_answer():
    named = [name(a) for a in ANSWERS["answer"]]
    assert sorted(named) == sorted(GUARDS | RULES)


def line_numbers(ranges: str) -> list[int]:
    # "37, 39-43" -> [37, 39, 40, 41, 42, 43]
    out = []
    for part in ranges.split(","):
        first, _, last = part.strip().partition("-")
        out += range(int(first), int(last or first) + 1)
    return out


def test_data_answers_name_rows_that_exist():
    for a in ANSWERS["answer"]:
        if name(a) not in NEEDS_ROWS:
            continue
        assert a["status"] == "ready" and a["rows"], name(a)
        for row in a["rows"]:
            if row == "all plays":
                continue
            file, _, ranges = row.partition(" ")
            assert file in ALL_FILES, (name(a), row)
            if ranges:
                count = len(lines(file))
                assert all(1 <= n <= count for n in line_numbers(ranges)), (name(a), row)


def test_every_answer_is_written_out():
    for a in ANSWERS["answer"]:
        assert a["status"] in {"ready", "waiting"}
        assert a["expect"].strip() and a["why"].strip()
        if a["status"] == "waiting":
            assert a["waits_on"].strip()


def test_every_line_has_exactly_one_outcome():
    for name, key in FILES:
        exp = ANSWERS["expect"][key]
        outcomes = exp["plays"] + exp["duplicates"] + [r["line"] for r in exp["rejects"]]
        assert sorted(outcomes) == list(range(1, len(lines(name)) + 1)), name


def test_manifest_counts_match_the_line_lists():
    for _, key in FILES:
        exp = ANSWERS["expect"][key]
        man = exp["manifest"]
        assert man["plays"] == len(exp["plays"])
        assert man["duplicates"] == len(exp["duplicates"])
        assert sum(man["rejects_by_reason"].values()) == len(exp["rejects"])
        assert man["row_count"] == man["plays"] + man["duplicates"] + len(exp["rejects"])


def test_flagged_lines_are_plays():
    exp = ANSWERS["expect"]["plays_tsv"]
    assert set(exp["flags"]) <= set(exp["plays"])


def test_rows_are_made_up():
    # Made-up listeners, artists and recordings only: no Last.fm-1K rows (consumer/no-licensed-rows).
    numbers = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
    for name in ALL_FILES:
        for line in lines(name):
            fields = line.split("\t")
            assert fields[0] in {""} | {f"fixture_listener_{i:02d}" for i in range(1, 11)}
            artist = fields[3].replace('"', "").rstrip("\ufffd")
            assert artist in {f"Fixture Artist {n}" for n in numbers} | {"Other Artist"}


def test_sessions_hold_every_play_once():
    # timing/session-cover, checked on the answers: each play of both loads in exactly one session.
    sessions = ANSWERS["expect"]["session"]
    main = sorted(n for s in sessions for n in s["lines"])
    dump2 = sorted(n for s in sessions for n in s.get("dump2_lines", []))
    assert main == sorted(ANSWERS["expect"]["plays_tsv"]["plays"])
    assert dump2 == ANSWERS["expect"]["plays_dump2_tsv"]["plays"]
    assert len(main) + len(dump2) == ANSWERS["expect"]["after_both_loads"]["plays"]


def test_session_times_and_listeners_match_the_rows():
    # Start and end are the first and last play's time; every play is the session's listener's.
    rows = [line.split("\t") for line in lines("plays.tsv")]
    dump2 = [line.split("\t") for line in lines("plays-dump2.tsv")]
    for s in ANSWERS["expect"]["session"]:
        plays = [rows[n - 1] for n in s["lines"]] + [dump2[n - 1] for n in s.get("dump2_lines", [])]
        assert {p[0] for p in plays} == {s["listener"]}
        times = sorted(p[1] for p in plays)
        assert times[0] == s["start"].strftime("%Y-%m-%dT%H:%M:%SZ")
        assert times[-1] == s["end"].strftime("%Y-%m-%dT%H:%M:%SZ")
        assert s["flagged"] == len(set(s["lines"]) & set(ANSWERS["expect"]["plays_tsv"]["flags"]))
