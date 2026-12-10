"""Unit tests for src/artists.py."""

from src.artists import split_artist_names


def test_split_artist_names_single_and_multi():
    assert split_artist_names("Bresh") == ["Bresh"]
    assert split_artist_names("Angelina Mango, Marco Mengoni") == [
        "Angelina Mango",
        "Marco Mengoni",
    ]
    assert split_artist_names(" Samurai Jay ,Vito Salamanca ") == [
        "Samurai Jay",
        "Vito Salamanca",
    ]


def test_split_artist_names_empty():
    assert split_artist_names(None) == []
    assert split_artist_names("") == []
    assert split_artist_names("  ,  ") == []


def test_split_artist_names_drops_repeated_names():
    # The embed credited "Stalemate" as "Julia, Julia": two identical names
    # would open two identical rows and break the ux_eps_open unique index.
    assert split_artist_names("Julia, Julia") == ["Julia"]
    assert split_artist_names("A, B, A") == ["A", "B"]
