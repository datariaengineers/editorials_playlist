"""EditorialsTracker: the daily run.

The pipeline keeps one row per *stint* — a continuous period a track spent in an
editorial playlist. The database is the state: a stint is open while its
`end_date` is NULL. Each run:

  - track in the playlist now, no open stint   -> new row (`end_date` NULL);
  - track in the playlist now, already open    -> nothing;
  - track with an open stint, gone now         -> `end_date = today`.

Safety rails against bad embed responses:
  - a playlist that fails to fetch, or returns nothing, is skipped;
  - a playlist whose tracklist is >= PARTIAL_RESPONSE_DROP tracks shorter than
    its current open-stint count is treated as a partial response: skipped, DB
    untouched, loud WARNING;
  - if more than half the editorials are skipped for any of those reasons, the
    run aborts without writing anything (circuit breaker);
  - the count of skipped playlists is emitted as a CloudWatch metric.
"""

import json
import logging
import os
import sys
import time
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, SQLModel

from src.artists import split_artist_names
from src.consts import (
    EDITORIALS,
    HTTP_HEADERS,
    PARTIAL_RESPONSE_DROP,
    POSITION_PLAYLISTS,
    REQUEST_DELAY,
    RUN_LOCK_KEY,
    RUN_TIMEZONE,
    SKIPPED_METRIC,
    Editorial,
)
from src.db import create_db_engine, db_config_from_env
from src.embed import PlaylistTrack, PlaylistUnavailable, fetch_playlist
from src.covers import needs_upload, s3_client, upload_cover
from src.followers import fetch_followers
from src.models import EditorialPlaylist, EditorialPlaylistPosizione, EditorialPlaylistStorico

logger = logging.getLogger(__name__)

_OWNED_TABLES = [
    EditorialPlaylist.__table__,
    EditorialPlaylistStorico.__table__,
    EditorialPlaylistPosizione.__table__,
]


def merge_tracked(static, scouting_rows) -> list[Editorial]:
    """Static EDITORIALS first, then the scouting rows (id, name) not already in it."""
    ids = {e.playlist_id for e in static}
    return list(static) + [Editorial(pid, name) for pid, name in scouting_rows if pid not in ids]


def diff_playlist(
    present_ids: set[str], open_ids: set[str]
) -> tuple[set[str], set[str], set[str]]:
    """Split the current tracklist against the open stints in the DB.

    Returns (to_open, to_close, to_keep):
      - to_open  : present now, no open stint   -> start a new stint;
      - to_close : had an open stint, gone now  -> close it;
      - to_keep  : present now and already open -> nothing to do.
    """
    return (
        present_ids - open_ids,
        open_ids - present_ids,
        present_ids & open_ids,
    )


def is_partial_response(present_count: int, open_count: int) -> bool:
    """True when today's tracklist is suspiciously short vs the open stints.

    `present_count` tracks came back; we currently have `open_count` open stints
    for that playlist. A drop of PARTIAL_RESPONSE_DROP or more is treated as a
    partial/broken response, not a real mass exit.
    """
    return open_count - present_count >= PARTIAL_RESPONSE_DROP


def _emit_metric(name: str, value: int) -> None:
    """One JSON line on stdout; a Terraform log-metric-filter turns it into a
    CloudWatch metric (terraform/alarms.tf)."""
    print(json.dumps({"metric": name, "value": value}), flush=True)


def rows_for_new_stints(
    editorial: Editorial,
    tracklist: list[PlaylistTrack],
    to_open: set[str],
    today: date,
) -> list[EditorialPlaylistStorico]:
    """One row per (track, artist name) for the tracks starting a new stint.

    A track with no parseable artist string still yields a single row (with
    artist_name NULL) so the stint is recorded.
    """
    rows: list[EditorialPlaylistStorico] = []
    seen: set[str] = set()  # a track listed twice must still open one stint
    for pt in tracklist:
        if pt.spotify_id not in to_open or pt.spotify_id in seen:
            continue
        seen.add(pt.spotify_id)
        for name in split_artist_names(pt.artists) or [None]:
            rows.append(
                EditorialPlaylistStorico(
                    playlist_id=editorial.playlist_id,
                    playlist_name=editorial.name,
                    track_name=pt.title or None,
                    track_id=pt.spotify_id,
                    artist_name=name,
                    start_date=today,
                    end_date=None,
                )
            )
    return rows


def position_rows(playlist_id: str, tracklist: list[PlaylistTrack], today: date) -> list[dict]:
    """One row per track for the day; a track listed twice keeps its first position."""
    rows: dict[str, dict] = {}
    for pt in tracklist:
        rows.setdefault(
            pt.spotify_id,
            {"playlist_id": playlist_id, "track_id": pt.spotify_id, "day": today, "position": pt.position},
        )
    return list(rows.values())


class EditorialsTracker:
    """Maintain the stint history of every track in the tracked editorials."""

    def __init__(self) -> None:
        self.engine = create_db_engine(db_config_from_env())
        self.session = requests.Session()
        self.session.headers.update(HTTP_HEADERS)

    # ------------------------------------------------------------------ #
    # setup                                                             #
    # ------------------------------------------------------------------ #
    def _ensure_tables(self) -> None:
        """Create the owned tables if missing (no migration tool here)."""
        try:
            SQLModel.metadata.create_all(
                self.engine, tables=_OWNED_TABLES, checkfirst=True
            )
        except Exception:
            logger.exception(
                "could not create the owned tables - have a DBA apply "
                "sql/schema.sql, then re-run"
            )
            raise

    def _upsert_registry(self, db: Session) -> None:
        """Make `editorial_playlists` match `EDITORIALS`."""
        stmt = pg_insert(EditorialPlaylist.__table__).values(
            [{"playlist_id": e.playlist_id, "playlist_name": e.name} for e in EDITORIALS]
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["playlist_id"],
            set_={"playlist_name": stmt.excluded.playlist_name},
        )
        db.execute(stmt)
        db.commit()

    def _save_covers(self, db: Session, covers: dict[str, str]) -> None:
        """Upload to S3 the covers that changed and save their url in the registry.

        A failure only costs a warning: the cover is retried on the next run.
        """
        if not covers:
            return
        try:
            saved = dict(
                db.execute(
                    select(EditorialPlaylist.playlist_id, EditorialPlaylist.image_url).where(
                        EditorialPlaylist.playlist_id.in_(list(covers))
                    )
                ).all()
            )
        except SQLAlchemyError:
            db.rollback()
            logger.warning("could not read image_url (apply sql/schema.sql)")
            return
        todo = {pid: url for pid, url in covers.items() if needs_upload(url, saved.get(pid))}
        if not todo:
            return
        s3 = s3_client()
        uploaded = 0
        for pid, url in todo.items():
            try:
                s3_url = upload_cover(s3, self.session, pid, url)
                db.execute(
                    update(EditorialPlaylist)
                    .where(EditorialPlaylist.playlist_id == pid)
                    .values(image_url=s3_url)
                )
                db.commit()
                uploaded += 1
            except Exception:
                db.rollback()
                logger.warning("cover of %s not saved", pid, exc_info=True)
        logger.info("covers: %d/%d uploaded", uploaded, len(todo))

    def _save_positions(self, fetched, today: date) -> None:
        """Daily position for POSITION_PLAYLISTS; never touches the stint history."""
        rows = [
            r
            for ed, tracklist in fetched
            if ed.playlist_id in POSITION_PLAYLISTS
            for r in position_rows(ed.playlist_id, tracklist, today)
        ]
        if not rows:
            return
        stmt = pg_insert(EditorialPlaylistPosizione.__table__).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["playlist_id", "track_id", "day"],
            set_={"position": stmt.excluded.position},
        )
        try:
            with Session(self.engine) as db:
                db.execute(stmt)
                db.commit()
        except SQLAlchemyError:
            logger.exception("could not save the positions")

    def _refresh_followers(self, tracked: list[Editorial], today: date) -> None:
        """Followers via ScrapeCreators, once a day per playlist (the first run of the day).

        Optional: without SCRAPECREATORS_API_KEY it does nothing. A failure never
        touches the stint history and is not counted in the skipped metric.
        """
        key = os.environ.get("SCRAPECREATORS_API_KEY")
        if not key:
            return
        try:
            with Session(self.engine) as db:
                done = set(
                    db.execute(
                        select(EditorialPlaylist.playlist_id).where(
                            EditorialPlaylist.followers_date == today
                        )
                    ).scalars()
                )
        except SQLAlchemyError:
            logger.warning("could not read followers_date (apply sql/schema.sql)")
            return
        todo = [ed for ed in tracked if ed.playlist_id not in done]
        if not todo:
            return
        sc = requests.Session()
        sc.headers["x-api-key"] = key
        read = 0
        with Session(self.engine) as db:
            for ed in todo:
                try:
                    followers = fetch_followers(sc, ed.playlist_id)
                except (requests.RequestException, ValueError):
                    logger.warning("followers: %s (%s) not read", ed.name, ed.playlist_id)
                    continue
                if followers is None:
                    continue
                db.execute(
                    update(EditorialPlaylist)
                    .where(EditorialPlaylist.playlist_id == ed.playlist_id)
                    .values(followers=followers, followers_date=today)
                )
                db.commit()
                read += 1
        logger.info("followers: %d/%d playlists read", read, len(todo))

    def _tracked(self) -> list[Editorial]:
        """EDITORIALS plus the active playlists the scouting pipeline added to the registry."""
        try:
            with Session(self.engine) as db:
                rows = db.execute(
                    select(EditorialPlaylist.playlist_id, EditorialPlaylist.playlist_name)
                    .where(EditorialPlaylist.source == "scouting", EditorialPlaylist.active.is_(True))
                ).all()
        except SQLAlchemyError:
            logger.warning(
                "could not read scouting playlists (sql/schema.sql columns missing?) - "
                "tracking only EDITORIALS"
            )
            return list(EDITORIALS)
        return merge_tracked(EDITORIALS, rows)

    def _open_stints(self, db: Session) -> dict[str, set[str]]:
        """Currently-open stints, straight from the DB: {playlist_id: {track_id}}."""
        open_by_playlist: dict[str, set[str]] = defaultdict(set)
        try:
            rows = db.execute(
                select(
                    EditorialPlaylistStorico.playlist_id,
                    EditorialPlaylistStorico.track_id,
                )
                .where(EditorialPlaylistStorico.end_date.is_(None))
                .distinct()
            ).all()
        except SQLAlchemyError:
            db.rollback()
            logger.warning(
                "could not read %s (not created yet?) - treating every track as new",
                EditorialPlaylistStorico.__tablename__,
            )
            return open_by_playlist
        for playlist_id, track_id in rows:
            open_by_playlist[playlist_id].add(track_id)
        return open_by_playlist

    # ------------------------------------------------------------------ #
    # run                                                               #
    # ------------------------------------------------------------------ #
    def run(self, dry_run: bool = False) -> bool:
        """Run once; False when another run holds the lock and this one did nothing.

        A writing run holds a session-level Postgres advisory lock on its own
        connection for its whole length: a run that starts while the previous
        one is still going exits at once instead of writing the same rows.
        """
        if dry_run:
            self._run(dry_run=True)
            return True
        with self.engine.connect() as lock_conn:
            acquired = lock_conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": RUN_LOCK_KEY}
            ).scalar()
            if not acquired:
                logger.warning(
                    "another run holds advisory lock %d - exiting without work",
                    RUN_LOCK_KEY,
                )
                return False
            try:
                self._run(dry_run=False)
            finally:
                lock_conn.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": RUN_LOCK_KEY}
                )
        return True

    def _run(self, dry_run: bool) -> None:
        today = datetime.now(ZoneInfo(RUN_TIMEZONE)).date()
        if not dry_run:
            self._ensure_tables()

        # 1. fetch every playlist up front
        tracked = self._tracked()
        fetched: list[tuple[Editorial, list[PlaylistTrack]]] = []
        fetch_failed: list[str] = []
        covers: dict[str, str] = {}
        for ed in tracked:
            try:
                tracklist, cover = fetch_playlist(ed.playlist_id, self.session)
            except PlaylistUnavailable:
                logger.warning(
                    "editorial %s (%s) still 404s after retries - skipping",
                    ed.name, ed.playlist_id,
                )
                fetch_failed.append(ed.name)
            except Exception:
                logger.exception("skipping editorial %s (%s)", ed.name, ed.playlist_id)
                fetch_failed.append(ed.name)
            else:
                if not tracklist:
                    logger.warning(
                        "editorial %s (%s) returned no tracks - skipping",
                        ed.name, ed.playlist_id,
                    )
                    fetch_failed.append(ed.name)
                else:
                    fetched.append((ed, tracklist))
                    if cover:
                        covers[ed.playlist_id] = cover
                    logger.info("%s: %d tracks", ed.name, len(tracklist))
            time.sleep(REQUEST_DELAY)

        with Session(self.engine) as db:
            if not dry_run:
                self._upsert_registry(db)
                self._save_covers(db, covers)

            open_by_playlist = self._open_stints(db)

            # 2. per-playlist plan + partial-response check
            plans: dict[str, tuple[set[str], set[str], set[str]]] = {}
            partial: list[str] = []  # names of playlists with a suspicious response
            for ed, tracklist in fetched:
                present_ids = {pt.spotify_id for pt in tracklist}
                open_ids = open_by_playlist.get(ed.playlist_id, set())
                plans[ed.playlist_id] = diff_playlist(present_ids, open_ids)
                if is_partial_response(len(present_ids), len(open_ids)):
                    partial.append(ed.name)
                    logger.warning(
                        "%s: %d tracks vs %d open stints (>= %d fewer) - response "
                        "looks PARTIAL, not touching the DB for this playlist",
                        ed.name, len(present_ids), len(open_ids), PARTIAL_RESPONSE_DROP,
                    )

            skipped_total = len(fetch_failed) + len(partial)

            # 3. circuit breaker: too many playlists unusable -> abort, write nothing
            if skipped_total > len(tracked) // 2:
                logger.error(
                    "circuit breaker: %d/%d editorials skipped this run "
                    "(fetch-failed: %s | partial: %s) - aborting without writing",
                    skipped_total, len(tracked),
                    ", ".join(fetch_failed) or "-", ", ".join(partial) or "-",
                )
                _emit_metric(SKIPPED_METRIC, skipped_total)
                if not dry_run:
                    sys.exit(1)
                return

            # 4. apply per playlist: close the gone ones, insert the new stints
            partial_ids = {
                ed.playlist_id for ed, _ in fetched if ed.name in partial
            }
            opened = closed = 0
            write_failed: list[str] = []  # names of playlists whose write rolled back
            for ed, tracklist in fetched:
                if ed.playlist_id in partial_ids:
                    continue
                to_open, to_close, to_keep = plans[ed.playlist_id]
                new_rows = rows_for_new_stints(ed, tracklist, to_open, today)
                opened += len(to_open)
                closed += len(to_close)

                if dry_run:
                    logger.info(
                        "%s: open %d new stint(s) (%d rows), close %d, keep %d",
                        ed.name, len(to_open), len(new_rows), len(to_close),
                        len(to_keep),
                    )
                    continue

                try:
                    if to_close:
                        db.execute(
                            update(EditorialPlaylistStorico)
                            .where(
                                EditorialPlaylistStorico.playlist_id == ed.playlist_id,
                                EditorialPlaylistStorico.track_id.in_(to_close),
                                EditorialPlaylistStorico.end_date.is_(None),
                            )
                            .values(end_date=today)
                        )
                    db.add_all(new_rows)
                    db.commit()
                except Exception:
                    db.rollback()
                    logger.exception("write failed for editorial %s", ed.playlist_id)
                    write_failed.append(ed.name)
                    opened -= len(to_open)
                    closed -= len(to_close)
                    continue

            # Write failures count as skipped too: the playlist's history did
            # not move this run, so the alarm must fire.
            skipped_total += len(write_failed)
            _emit_metric(SKIPPED_METRIC, skipped_total)

            skipped_names = (
                fetch_failed
                + [f"{n} (partial)" for n in partial]
                + [f"{n} (write failed)" for n in write_failed]
            )
            logger.info(
                "done: %s - fetched %d/%d playlists, opened %d, closed %d, "
                "skipped %d%s",
                today, len(fetched), len(tracked), opened, closed,
                skipped_total,
                f" [{', '.join(skipped_names)}]" if skipped_names else "",
            )

        if not dry_run:
            self._save_positions(fetched, today)
            self._refresh_followers(tracked, today)
