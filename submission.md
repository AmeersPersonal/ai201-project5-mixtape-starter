# Project 5 — Mixtape Bug Hunt

## AI Usage
*(I'll fill this in at the end once I've actually done the bug work, so I can be honest about where AI helped and where I had to check things myself.)*

---

## Codebase Map

I spent the first chunk of time just reading before touching anything. Here's how I understand the app so far.

### The big picture

It's a Flask JSON API (no HTML frontend, which threw me off at first — hitting `/` in the
browser just 404s because nothing is mounted there). The whole thing is wired together in
`app.py` through an application factory. There's no `/` route on purpose; everything lives
under four blueprint prefixes: `/songs`, `/playlists`, `/users`, `/feed`.

The layering is pretty strict and consistent: **routes parse the request and format the
response, services hold all the actual logic, models are the SQLAlchemy tables.** Once I
noticed that pattern it made navigating way easier — if an endpoint misbehaves, the bug is
almost always down in the matching `services/` file, not the route.

### Main files and what they do

- **`app.py`** — the app factory (`create_app`). Sets up the SQLite DB (`instance/mixtape.db`,
  not the repo root, which confused me when `ls mixtape.db` came up empty), registers the four
  blueprints, and calls `db.create_all()`. Also where the shared `db` object lives.

- **`models.py`** — 7 models plus 3 association tables. The models are `User`, `Tag`, `Song`,
  `ListeningEvent`, `Rating`, `Playlist`, and `Notification`. Every model has a string UUID
  primary key and a `to_dict()` used for JSON output. The three join tables are the interesting
  part:
  - `friendships` — self-referential many-to-many so a user can have friends who are also users.
  - `song_tags` — many-to-many between songs and tags.
  - `playlist_entries` — many-to-many between playlists and songs, but it carries extra columns:
    `position`, `added_by`, and `added_at`. So songs in a playlist have an **explicit order**,
    not just insertion order. That `position` column is clearly meant to matter.

- **`routes/`** — one blueprint file per resource. They're thin. Each handler pulls values off
  `request.get_json()` or `request.args`, does a quick presence check, calls a service function,
  and wraps the result in `jsonify`. The one repeated trick: services raise `ValueError` for
  "not found" / bad input, and the routes catch it and turn it into a 400 or 404. Worth noting
  the search route expects the param `q`, not `query` (`GET /songs/search?q=...`).

- **`services/`** — the logic layer, and per the README this is where all five bugs live:
  - `streak_service.py` — records listening events and bumps/resets a user's daily streak.
  - `feed_service.py` — "friends listening now" (recent) and a general activity feed.
  - `search_service.py` — song search by title/artist.
  - `notification_service.py` — creating/reading notifications, plus adding songs to playlists
    and rating songs (both of those are *supposed* to notify the song's original sharer).
  - `playlist_service.py` — creating playlists and reading back their ordered songs.

- **`seed_data.py`** — populates the DB with test users, songs, tags, playlists, friendships,
  and listening events so there's realistic data to hit the endpoints against.

- **`tests/`** — pytest tests for streaks, search, and playlists. Good to know: running
  `pytest tests/` right now already shows **3 failures out of 13** (two in playlists, one in
  streaks), which lines up with two of the open issues. The other 10 passing tests are my
  "don't break anything" baseline.

### Data flow I traced: adding a song to a playlist → notification

This is the flow I followed end to end to make sure I understood the route → service → model
chain:

1. Client sends `POST /playlists/<playlist_id>/songs` with JSON `{ "song_id": ..., "added_by": ... }`.
2. `routes/playlists.py` → `add_song()` grabs those two fields, checks they're present, and
   calls `add_to_playlist(playlist_id, song_id, added_by)`.
3. That function actually lives in **`services/notification_service.py`** (slightly surprising
   place for it, but it makes sense since adding a song is what triggers a notification). It
   loads the `Song`, the adding `User`, and the `Playlist`, and if the song isn't already on the
   playlist it appends it and commits.
4. Then the key bit: `if song.shared_by != added_by`, it calls `create_notification(...)` for
   the **original sharer** of the song, with type `"song_added_to_playlist"`. So you don't get
   pinged for adding your own song, only when someone else adds yours.
5. `create_notification()` writes a `Notification` row and commits.
6. Later, `GET /users/<user_id>/notifications` → `get_notifications()` reads those rows back,
   newest first.

The reason I traced this one specifically: Issue #4 says rating a song *doesn't* notify the
sharer even though adding to a playlist *does*. Now that I've seen how the playlist side wires
up its notification, I know exactly what to compare the rating path against.

### Patterns I noticed

- **Thin routes, fat services.** Every route delegates immediately. If behavior is wrong, read
  the service.
- **`ValueError` as the "expected failure" signal.** Services raise it, routes translate it to
  an HTTP status. No custom exception classes.
- **Everything is UUID strings + `to_dict()`.** Consistent serialization everywhere.
- **Datetimes are UTC-aware on creation** (`datetime.now(timezone.utc)`), but some stored values
  can come back naive, so a few places re-attach `tzinfo`. That's a smell I'll keep in mind for
  the streak / feed date-comparison bugs.
- **Ordering is explicit in playlists** via `playlist_entries.position` — so any "wrong order"
  or "missing song" issue in a playlist should be about how that ordered query is read back.

---

## Root Cause Analysis Entries
*(One entry per bug I fix — added as I go, not at the end.)*
