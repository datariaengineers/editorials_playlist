"""Unit tests for the pure decision helpers in src/processor.py."""

from datetime import date

from src.consts import PARTIAL_RESPONSE_DROP, Editorial
from src.embed import PlaylistTrack
from src.processor import diff_playlist, is_partial_response, rows_for_new_stints

# --- diff_playlist ---------------------------------------------------------- #

def test_first_run_opens_everything():
    to_open, to_close, to_keep = diff_playlist({"a", "b"}, set())
    assert to_open == {"a", "b"}
    assert to_close == set()
    assert to_keep == set()


def test_steady_state_keeps_everything():
    to_open, to_close, to_keep = diff_playlist({"a", "b"}, {"a", "b"})
    assert (to_open, to_close, to_keep) == (set(), set(), {"a", "b"})


def test_new_and_gone_together():
    to_open, to_close, to_keep = diff_playlist({"a", "c"}, {"a", "b"})
    assert to_open == {"c"}
    assert to_close == {"b"}
    assert to_keep == {"a"}


def test_returning_track_is_reopened():
    to_open, to_close, _ = diff_playlist({"a"}, set())
    assert to_open == {"a"}
    assert to_close == set()


# --- is_partial_response --------------------------------------------------- #

def test_partial_when_drop_at_or_above_threshold():
    assert is_partial_response(80, 80 + PARTIAL_RESPONSE_DROP) is True
    assert is_partial_response(0, PARTIAL_RESPONSE_DROP) is True


def test_not_partial_for_small_drop_or_growth():
    assert is_partial_response(80, 80 + PARTIAL_RESPONSE_DROP - 1) is False
    assert is_partial_response(100, 100) is False
    assert is_partial_response(120, 100) is False  # playlist grew


def test_not_partial_on_first_run_when_nothing_open():
    assert is_partial_response(50, 0) is False


def test_merge_tracked_adds_scouting_playlists_once():
    from src.consts import Editorial
    from src.processor import merge_tracked

    static = (Editorial("A", "Static A"), Editorial("B", "Static B"))
    out = merge_tracked(static, [("B", "dup"), ("C", "Scouting C")])
    assert [e.playlist_id for e in out] == ["A", "B", "C"]
    assert out[1].name == "Static B"  # the static name wins


# --- rows_for_new_stints ---------------------------------------------------- #

ED = Editorial("pl1", "Test playlist")
TODAY = date(2026, 12, 10)


def _keys(rows):
    return [(r.track_id, r.artist_name) for r in rows]


def test_rows_one_per_artist_only_for_new_tracks():
    tracklist = [
        PlaylistTrack(1, "t1", "Song 1", "A, B"),
        PlaylistTrack(2, "t2", "Song 2", "C"),
    ]
    rows = rows_for_new_stints(ED, tracklist, {"t1"}, TODAY)
    assert _keys(rows) == [("t1", "A"), ("t1", "B")]
    assert all(r.start_date == TODAY and r.end_date is None for r in rows)


def test_rows_repeated_artist_yields_one_row():
    tracklist = [PlaylistTrack(1, "t1", "Stalemate", "Julia, Julia")]
    rows = rows_for_new_stints(ED, tracklist, {"t1"}, TODAY)
    assert _keys(rows) == [("t1", "Julia")]


def test_rows_track_listed_twice_opens_one_stint():
    tracklist = [
        PlaylistTrack(1, "t1", "Song", "A"),
        PlaylistTrack(7, "t1", "Song", "A"),
    ]
    rows = rows_for_new_stints(ED, tracklist, {"t1"}, TODAY)
    assert _keys(rows) == [("t1", "A")]


def test_rows_missing_artist_string_keeps_null_row():
    tracklist = [PlaylistTrack(1, "t1", "Song", "")]
    rows = rows_for_new_stints(ED, tracklist, {"t1"}, TODAY)
    assert _keys(rows) == [("t1", None)]


def test_position_rows_keeps_first_position_of_a_repeated_track():
    from datetime import date

    from src.embed import PlaylistTrack
    from src.processor import position_rows

    rows = position_rows(
        "p", [PlaylistTrack(1, "a", "", ""), PlaylistTrack(2, "b", "", ""), PlaylistTrack(3, "a", "", "")], date(2026, 12, 10)
    )
    assert [(r["track_id"], r["position"]) for r in rows] == [("a", 1), ("b", 2)]
