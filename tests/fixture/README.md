# The fixture

A few made-up plays, and the answers the pipeline must give for them, written first, from the design's rules, before any
pipeline code exists. The full answers, with the sums, are in `answers.toml`. Lines are numbered from 1;
a line number alone is in `plays.tsv`. Listener 1 is `fixture_listener_01`, and so on.

| Rule | Rows | Answer | Why |
|---|---|---|---|
| A burst is 10 or more plays, each under 30 s after the one before | 1-9 | No flag | 9 plays: one short |
| | 10-19 | All 10 flagged, kept as plays | 10 plays, 29 s apart |
| | 20-29 | No flag | The 30 s gap after line 24 splits them into 5 and 5 |
| | listeners 8 and 9, 109-118 | No flag | 10 plays 14 s apart, but taking turns: a burst is one listener's, and each has 5 |
| A play time must be from 2002-01-01 to the dump date, 2009-05-05 | 36 (2009-05-05 23:59:59) | A play | On the dump date |
| | 37 (2009-05-06 00:00:00) | Rejected: time out of range | A day after |
| | 38 (2002-01-01 00:00:00) | A play | The first allowed second |
| | 39 (2001-12-31 23:59:59) | Rejected: time out of range | A second before |
| A play is stored once: same listener, time and recording name | 31, 32 | Two plays | Recording names differ |
| | 33, 34 | 33 a play, 34 a duplicate | Exact repeat in one file: the first line is kept |
| | 35 | A duplicate of 33 | Only the artist differs, and it isn't in the key |
| | `returning-user.tsv` 1-6 | 4 and 5 are duplicates of 1 and 3 | A repeat counts wherever its listener's lines sit in the file |
| A missing MusicBrainz id isn't bad | 30 | A play | No ids at all |
| Bad rows are rejected with a reason | 40, 41, 42, 43 | Rejected: no listener, no time, bad time, wrong number of fields | 42 is 30 February |
| A new dump only adds | `plays-dump2.tsv` 1, 2 | 1 is a duplicate of line 30; 2 is a new play | Loads only add |
| Loading the same file twice is refused | `plays.tsv` again | Refused, nothing changes | Its checksum is in a manifest |
| Too many rejects stop the load: only more than the stop line, not equal | `plays.tsv`, line at 20% | Loads | 6 of 118 is 5.1% |
| | `stop-line-at.tsv`, line at 10% | Loads 9 plays | 1 of 10 is 10%: equal |
| | `stop-line-over.tsv`, line at 10% | Stops: no plays, raw file kept | 2 of 10 is 20%: more |
| A pause counts for the cut only between two unflagged plays | 9→10, 19→20 | Left out | They touch the burst |
| The cut is the 95th percentile of a listener's pauses: a real pause, the 19th of 20, compared exactly, never rounded | listener 3, 46-66 | Cut 20 min: 1199 s and 1200 s stay in, 1201 s starts a new session | 20 pauses sorted, the 19th is 1200 s |
| Fewer than 20 pauses: a fixed 30 min instead | listener 1, 1-29, 44, 45 | 19 pauses: 30 min, so the 1801 s pause cuts | The percentile would have been 1801 s: no cut |
| The cut is never under 10 min | listener 5, 67-87 | One session: 599 s and 600 s stay in | The 19th pause is 599 s, raised to 600 |
| The cut is never over 2 h | listener 6, 88-108 | Three sessions: 7201 s and 7202 s both cut | The 19th pause is 7201 s, lowered to 7200 |
| Every play is in exactly one session; flagged plays count | all | 16 sessions, 111 plays; 10-19 is one session with 10 flagged | Bursts sit in sessions, they don't set the cut |
| The clean plays view shows unflagged plays | all | 101 rows | 111 plays - 10 flagged |

Rules about how a run behaves (a second run refused, a killed run rerun, a log per run) have no rows:
their answers are in `answers.toml` as the behaviour the pipeline must show. Three answers wait for
data the fixture can't hold: the real-listener sample and the two benchmark rules.
