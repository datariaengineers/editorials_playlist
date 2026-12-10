"""Playlist followers via ScrapeCreators: the embed page does not carry them.

Same endpoint the scouting pipeline uses (Scouting_repo, src/spotify.py). One
credit per call; the run asks once a day per playlist (see processor.py).
"""

import requests

from src.consts import REQUEST_TIMEOUT, SCRAPECREATORS_PLAYLIST_URL


def fetch_followers(session: requests.Session, playlist_id: str) -> int | None:
    """Followers of the playlist, or None when ScrapeCreators does not have them."""
    resp = session.get(
        SCRAPECREATORS_PLAYLIST_URL,
        params={"url": f"https://open.spotify.com/playlist/{playlist_id}"},
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    followers = data.get("followers")
    return int(followers) if data.get("success") and followers is not None else None
