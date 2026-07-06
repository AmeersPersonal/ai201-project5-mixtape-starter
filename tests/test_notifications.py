"""
tests/test_notifications.py — Mixtape

Tests for notification creation, focused on the "rate a song" flow (Issue #4).
Before the fix, rating a song created no notification for the song's original
sharer, even though adding a song to a playlist did. These tests would have
caught that regression.
"""

import pytest
from app import create_app, db
from models import User, Song
from services.notification_service import rate_song, get_notifications


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def sharer_song_and_rater(app):
    """A song shared by one user, plus a different user who will rate it."""
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Neon City", artist="The Wanderers", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_a_song_notifies_the_sharer(app, sharer_song_and_rater):
    """
    Rating someone else's song should create a 'song_rated' notification for the
    user who originally shared it. This is the core of Issue #4.
    """
    with app.app_context():
        sharer = sharer_song_and_rater["sharer"]
        rater = sharer_song_and_rater["rater"]
        song = sharer_song_and_rater["song"]

        assert len(get_notifications(sharer.id)) == 0  # none to start

        rate_song(rater.id, song.id, 5)

        notes = get_notifications(sharer.id)
        assert len(notes) == 1  # Bug caused this to be 0
        assert notes[0]["type"] == "song_rated"
        assert "rater" in notes[0]["body"]
        assert song.title in notes[0]["body"]


def test_rating_your_own_song_does_not_notify(app, sharer_song_and_rater):
    """A user rating their own shared song should not be notified about it."""
    with app.app_context():
        sharer = sharer_song_and_rater["sharer"]
        song = sharer_song_and_rater["song"]

        rate_song(sharer.id, song.id, 4)

        assert len(get_notifications(sharer.id)) == 0
