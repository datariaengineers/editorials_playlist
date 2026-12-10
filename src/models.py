"""SQLModel tables for the editorials_playlist pipeline.

Owned by this pipeline (created at runtime with `metadata.create_all(...,
checkfirst=True)` — no migration tool in this repo):

- `EditorialPlaylist` — registry of the tracked playlists (id + name). Holds
  `EDITORIALS` from src/consts.py (source='static', re-upserted on every run)
  plus the playlists added by the scouting pipeline (source='scouting').
- `EditorialPlaylistStorico` — stint history and state in one: one row per
  (playlist, track, artist name, stint); `end_date IS NULL` marks an open stint.
"""

from datetime import date

from sqlmodel import Field, SQLModel

from src.consts import DB_SCHEMA


class EditorialPlaylist(SQLModel, table=True):
    """Registry row: one tracked editorial playlist."""

    __tablename__ = "editorial_playlists"
    __table_args__ = {"schema": DB_SCHEMA}

    playlist_id: str = Field(primary_key=True)
    playlist_name: str
    # Added by the Radar Talent scouting pipeline (Scouting_repo, flow finalize): source='scouting'.
    # Rows from EDITORIALS in consts.py are source='static'. See sql/schema.sql.
    kind: str = Field(default="editorial")  # editorial | curated
    source: str = Field(default="static")   # static | scouting
    owner: str | None = Field(default=None)
    active: bool = Field(default=True)
    added_at: date = Field(default_factory=date.today)
    # Cover from the embed, rewritten on every run (NMF changes it weekly).
    image_url: str | None = Field(default=None)
    # From ScrapeCreators, once a day (followers_date = day of the last reading).
    followers: int | None = Field(default=None)
    followers_date: date | None = Field(default=None)


class EditorialPlaylistStorico(SQLModel, table=True):
    """One stint of a track in an editorial playlist, one row per credited artist.

    A "stint" is a continuous period the track was in the playlist:
    - `start_date` — first run that saw the track in the playlist (this stint);
    - `end_date`   — NULL while the track is still in the playlist; set to the
      run date that first found it gone.

    This table is the state: a stint is open while `end_date IS NULL`. A track
    that leaves and later returns gets a new row.
    """

    __tablename__ = "editorial_playlists_storico"
    __table_args__ = {"schema": DB_SCHEMA}

    id: int | None = Field(default=None, primary_key=True)

    playlist_id: str = Field(
        foreign_key=f"{DB_SCHEMA}.editorial_playlists.playlist_id",
        index=True,
    )
    playlist_name: str | None = Field(default=None)
    track_name: str | None = Field(default=None)
    track_id: str = Field(index=True)
    artist_name: str | None = Field(default=None)  # one credited artist (embed subtitle, split)
    start_date: date = Field(index=True)
    end_date: date | None = Field(default=None, index=True)


class EditorialPlaylistPosizione(SQLModel, table=True):
    """A track's position in a playlist on a day, only for POSITION_PLAYLISTS.

    Hourly runs overwrite the day's row: it holds the last position seen that day.
    """

    __tablename__ = "editorial_playlists_posizioni"
    __table_args__ = {"schema": DB_SCHEMA}

    playlist_id: str = Field(
        primary_key=True, foreign_key=f"{DB_SCHEMA}.editorial_playlists.playlist_id"
    )
    track_id: str = Field(primary_key=True)
    day: date = Field(primary_key=True)
    position: int  # 1-based, as in the embed track list
