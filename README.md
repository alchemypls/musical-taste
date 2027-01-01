# musical-taste

How people's taste in music forms, worked out from 19 million plays with Python and DuckDB.

The data is [Last.fm-1K](http://ocelma.net/MusicRecommendationDataset/lastfm-1K.html): the whole
listening history of a group of Last.fm users, one line per play. This repo turns those lines into a
warehouse that can answer questions about listening over time, starting with how plays group into
sittings.

## What works so far

- **The load.** One command reads a play file into a DuckDB database. Every line ends up as a play,
  a skipped repeat, or a reject with its reason and its raw bytes. Each file gets a manifest: where
  it came from, its checksum, and what happened to its lines. The same file can't be loaded twice.
  Too many rejects stop the load, and a stopped or failed load changes nothing. The file is read
  top to bottom in bundles of about 250,000 lines, cut where the listener changes, all inside one
  transaction, so only one bundle is in memory at a time.
- **The test answers.** Made-up plays in `tests/fixture/`, and the answers the pipeline must give
  for them, written before the code. The table in `tests/fixture/README.md` lists them.

Not built yet: marking bursts of implausible plays, cutting sessions, the read-only views, and
loading the real Last.fm-1K file.

## Run the tests

You need [uv](https://docs.astral.sh/uv/). Then:

```
uv sync --locked
uv run pytest
```

To load a file by hand:

```
uv run python -m taste load FILE --source lastfm-1k --version 2009-05-05 --dump-date 2009-05-05
```

The load caps DuckDB at 2 GB (`--memory-limit`): the process uses about 1 GB more than DuckDB
counts, and the server's box has 3.6 GB. `--bundle-lines` sets the bundle size.

DuckDB stays on version 1.5: 2.x needs a processor with BMI2 instructions, which the 2011 server
this runs on doesn't have (DuckDB 2.0.0 and 2.0.1 crash on import there).
