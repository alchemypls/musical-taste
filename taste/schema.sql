-- The load's tables. Times are UTC. Readers will get views later; these are for the pipeline.

CREATE SEQUENCE IF NOT EXISTS manifest_ids START 1;

-- One row per loaded file: where it came from, what it held, and what the load did with it.
CREATE TABLE IF NOT EXISTS manifests (
    id                INTEGER PRIMARY KEY DEFAULT nextval('manifest_ids'),
    source            VARCHAR NOT NULL,        -- e.g. lastfm-1k
    version           VARCHAR NOT NULL,        -- one dump of the source
    file_name         VARCHAR NOT NULL,
    checksum          VARCHAR NOT NULL UNIQUE, -- sha256 of the file's bytes
    row_count         BIGINT NOT NULL,         -- lines in the file
    plays             BIGINT NOT NULL,         -- lines stored as new plays
    duplicates        BIGINT NOT NULL,         -- good lines skipped: the play was already stored
    rejects_by_reason MAP(VARCHAR, BIGINT) NOT NULL,
    time_from         TIMESTAMP NOT NULL,      -- earliest allowed play time
    dump_date         DATE NOT NULL,           -- a play on a later day is impossible
    stop_line         DOUBLE NOT NULL,         -- the share of rejects the load allowed
    loaded_at         TIMESTAMP NOT NULL
);

-- A play is stored once: (listener, time, recording name) is its key.
CREATE TABLE IF NOT EXISTS plays (
    listener       VARCHAR NOT NULL,
    time           TIMESTAMP NOT NULL,
    artist_id      VARCHAR,                  -- MusicBrainz id; NULL when the file has none
    artist_name    VARCHAR NOT NULL,
    recording_id   VARCHAR,
    recording_name VARCHAR NOT NULL,
    manifest_id    INTEGER NOT NULL,         -- the file it came from...
    line           BIGINT NOT NULL           -- ...and its line there, counted from 1
);
-- No PRIMARY KEY: the load keeps the key unique itself, bundle by bundle, checking each bundle
-- against every play stored before it, and the tests check it.

-- Every line that couldn't be a play, with its raw bytes: the raw file is deleted later.
CREATE TABLE IF NOT EXISTS rejects (
    manifest_id INTEGER NOT NULL,
    line        BIGINT NOT NULL,
    raw         BLOB NOT NULL,
    reason      VARCHAR NOT NULL,
    PRIMARY KEY (manifest_id, line)
);
