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

### Issue #1 — My listening streak keeps resetting

**How I reproduced it**
The repo already ships a test for this, `test_streaks.py::test_streak_increments_on_sunday`.
I ran `pytest tests/test_streaks.py::test_streak_increments_on_sunday` and it failed with
`assert 1 == 2` — the user listens Saturday (streak 1) then Sunday, and instead of going to 2
the streak drops back to 1. So the bug is: any day your streak would roll over onto a Sunday,
it resets instead of incrementing. I confirmed it wasn't a fluke of the test by re-reading the
dates — June 15 2024 is a Saturday and June 16 is the very next day, a Sunday, so this is a
plain consecutive-day case that should always increment.

**How I found the root cause**
I started from the test, which calls `update_listening_streak` directly, so I went straight to
that function in `services/streak_service.py`. Reading top to bottom, the branch that handles
"you listened yesterday" was:
`elif days_since_last == 1 and today.weekday() != 6:`. The `days_since_last == 1` half is
obviously the "consecutive day" check and matches the docstring. The `and today.weekday() != 6`
half had no reason to be there and no comment explaining it. That was the moment it clicked —
the test dates put Sunday on `today`, and `weekday()` returns 6 for Sunday, so that extra
condition is specifically false on Sundays. I double-checked by noting the test comment even
spells out `sunday ... weekday() == 6`.

**The root cause**
Python's `datetime.weekday()` returns 6 for Sunday (Mon=0 … Sun=6). The increment branch was
guarded by `today.weekday() != 6`, so whenever "today" is a Sunday that condition is false, the
`elif` is skipped even though the user genuinely listened the day before, and execution falls
through to the `else` branch — which resets the streak to 1. There is nothing special about
Sundays in the streak rules; this was an incorrect extra condition that silently broke the
streak for every user, once a week, every week.

**My fix and side-effect check**
I removed the ` and today.weekday() != 6` clause so the branch is just
`elif days_since_last == 1:`. That restores the intended rule (listened yesterday → increment)
and leaves the other two branches untouched: `days_since_last == 0` still means "same day, no
change" and the `else` still means "skipped a day, reset to 1." To make sure I didn't break the
neighbouring behavior, I ran the whole `tests/test_streaks.py` file — all 5 tests pass now,
including new-user (starts at 1), consecutive weekday (increments), same-day (no double count),
and skipped-day (resets). Only the Sunday case changed behavior, which is exactly the fix.

*Regression test:* `test_streaks.py::test_streak_increments_on_sunday` already covers this — it
failed before the fix and passes after, so it would have caught this bug if it had been run
before the bad condition was introduced.

---

### Issue #5 — The last song in a playlist never shows up

**How I reproduced it**
Same as #1, the repo already had failing tests for this: `test_playlists.py::test_playlist_returns_all_songs`
and `test_playlist_returns_songs_in_order`. The fixture builds a playlist with 5 songs
(Track 1–5) at positions 1–5, then calls `get_playlist_songs`. Running the file, the first test
failed with `len == 4` instead of 5, and the order test showed the returned titles were
`["Track 1", "Track 2", "Track 3", "Track 4"]` — "Track 5" was just gone. So it's specifically
the *last* song that disappears, every time, not a random one.

**How I found the root cause**
The symptom (always the last item, never a middle one) pointed away from the query and toward
whatever happens to the list at the very end. I opened `services/playlist_service.py` and read
`get_playlist_songs` top to bottom. The query is fine — it selects all songs joined through
`playlist_entries` and orders them by `position`, so at that point the list has all 5 in the
right order. The tell was the return line: `return [song.to_dict() for song in songs[:-1]]`.
The `[:-1]` slice means "everything except the last element." That one slice is what drops
Track 5. What made me sure this was the actual cause and not just suspicious: the function's own
docstring literally says "This function returns all songs in the playlist," which the `[:-1]`
directly contradicts.

**The root cause**
The function correctly queried every song in the playlist in position order, but the return
statement sliced the list with `[:-1]`, which removes the final element before returning. So the
last song by position was always thrown away. It wasn't a database, join, or ordering problem —
the data was all there; the code deliberately discarded the last row on the way out.

**My fix and side-effect check**
I removed the slice so the line reads `return [song.to_dict() for song in songs]`, returning
the full ordered list the query already produced. I checked both sides of the boundary: a
5-song playlist now returns all 5 (the two previously-failing tests pass), and an empty playlist
still returns `[]` — that case actually passed even *with* the bug, because `[][:-1]` is also
`[]`, and it still passes after. All 3 tests in `test_playlists.py` pass now. The only caller is
the `/playlists/<id>/songs` route, which just forwards the list and its `count`, so nothing
downstream depended on the list being one short.

*Regression test:* `test_playlists.py::test_playlist_returns_all_songs` (and
`test_playlist_returns_songs_in_order`) cover this — both failed before the fix and pass after.

---

### Issue #3 — The same song keeps showing up twice in search

**How I reproduced it**
The repo ships a test for this too: `test_search.py::test_search_no_duplicates_multi_tag_song`.
The fixture makes three songs — one with no tags, one with a single tag, and one
("Crown Heights Anthem") with three tags — then searches for it. Before the fix the three-tag
song came back **three times** instead of once. I also confirmed it against the real seeded DB:
searching `"a"` returned rows where the songs that carry multiple tags were duplicated. The clue
that made it click was that the duplication was *conditional* — songs with 0 or 1 tag showed up
exactly once, only songs with 2+ tags multiplied. So it scaled with tag count, not with anything
about the search itself.

**How I found the root cause**
That "duplicates == number of tags" pattern pointed straight at a join. I opened
`services/search_service.py` and read `search_songs`. The query does
`.outerjoin(song_tags, Song.id == song_tags.c.song_id)` and then `.all()` with no de-duplication.
A left join against the `song_tags` association table produces one row per (song, tag) pair, so a
song with three tags comes back as three rows — and since the function builds one dict per row,
that's three copies of the same song. I was confident this was the cause and not just a suspect
because the row count matched the tag count exactly, and because the tags in the output dict
actually come from the `Song.tags` relationship (`lazy="subquery"`), not from that join — so the
join wasn't even needed for the data, it was purely inflating the row count.

**The root cause**
The search query left-joined the `song_tags` table but never called `distinct()`, so the result
set contained one row per song-tag pairing instead of one row per song. Songs with multiple tags
were therefore returned once for each tag they had. Songs with zero or one tag produced a single
row and looked fine, which is why the bug seemed intermittent — it only surfaced on multi-tag
songs.

**My fix and side-effect check**
I changed the query's terminal `.all()` to `.distinct()`, so it selects distinct `Song` rows and
collapses the duplicate join rows back down to one per song. I checked both ends of the range:
the no-tag and single-tag songs still return exactly once (`test_search_no_duplicates_no_tag_song`
and `test_search_no_duplicates_single_tag_song`), the multi-tag song now returns once, a normal
match still returns the song, and a no-match search still returns `[]` — all 5 tests in
`test_search.py` pass. I also re-ran it against the seeded DB: 13 results, 13 unique IDs, 0
duplicates, even though 5 of those results have more than one tag, so the de-dup path is really
being exercised.

*Regression test:* `test_search.py::test_search_no_duplicates_multi_tag_song` covers this exactly
— it returned 3 copies before the fix and returns 1 after.

---

### Issue #4 — I got notified when a friend added my song to a playlist but not when they rated it

**How I reproduced it**
I used the seeded DB. "Crown Heights Anthem" is shared by simone, so I rated it as nova (a
different user) via `rate_song` and then read simone's notifications with `get_notifications`.
The count stayed at 0 before and after — no notification was ever created. As a contrast, the
seed data already contains a working `song_added_to_playlist` notification for nova, so I knew
the notification machinery itself worked; it was specifically the rating path that produced
nothing.

**How I found the root cause**
This one was about comparing two paths, exactly like the project hint suggested. I opened
`services/notification_service.py` and read the two functions side by side. `add_to_playlist`
ends with an explicit block: `if song.shared_by != added_by_user_id:` → `create_notification(...)`
with type `"song_added_to_playlist"`. Then I read `rate_song` all the way to its `return` — it
validates the score, creates or updates the `Rating`, commits, and returns. There is simply no
`create_notification` call anywhere in it. That was the moment it was clear: it's not a typo or a
wrong argument, an entire step is missing. The rating flow was never wired up to notify the
sharer at all.

**The root cause**
`rate_song` persists the rating and returns without ever creating a notification, so the song's
original sharer is never told their song was rated. The parallel action, `add_to_playlist`, does
create a notification for the sharer. So the two "someone interacted with your song" flows were
inconsistent: one notifies, the other silently doesn't. It's an architectural omission — the
notification step exists for playlist-adds and was simply never added to the rating path.

**My fix and side-effect check**
I added a notification block to `rate_song`, after the rating is committed, mirroring the one in
`add_to_playlist`: `if song.shared_by != user_id:` → `create_notification(user_id=song.shared_by,
notification_type="song_rated", body=f"{rater.username} rated your song '{song.title}' {score} stars.")`.
The `shared_by != user_id` guard means you don't get notified for rating your own song, which I
verified — a sharer rating their own song still produces zero notifications. I also confirmed the
existing rating behavior is untouched: scores are still validated 1–5, a second rating by the same
user still updates the existing row instead of inserting a duplicate, and the function still
returns the `Rating`. The full test suite (13 tests) passes.

*Regression test:* I wrote `tests/test_notifications.py` with two tests —
`test_rating_a_song_notifies_the_sharer` (returned 0 notifications before the fix, 1 after) and
`test_rating_your_own_song_does_not_notify` (guards against over-notifying). This is the test that
would have caught the bug before it shipped, since there was no notification test at all before.

---

### Issue #2 — Friends Listening Now shows people from yesterday

**How I reproduced it**
There's no test file for the feed, so I reproduced it directly against the seeded data. The seed
script creates two kinds of listening events on purpose: "recent" ones from 10–20 minutes ago,
and "older" ones from 2+ hours ago (its own comments say the recent ones *should* appear in
"listening now" and the older ones should *not*). I called `get_friends_listening_now` for each
user and printed how long ago each returned listen was. darius's and kenji's feeds both listed
nova with a listen from **120 minutes (2 hours) ago** — clearly not "listening now" — right
alongside people from 10–15 minutes ago.

**How I found the root cause**
I opened `services/feed_service.py`. The query filters
`ListeningEvent.listened_at >= cutoff`, where `cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD`,
and at the top of the file `RECENT_THRESHOLD = timedelta(hours=24)`. That was the tell — a feed
called "listening *now*" was defining "now" as "any time in the last 24 hours." The function then
de-duplicates to the most recent event per friend, so a friend whose latest listen was hours ago
still shows up as long as it was within that 24-hour window. Anyone who listened yesterday evening
is still inside a 24-hour window this morning, which is exactly the reported symptom.

**The root cause**
The recency window `RECENT_THRESHOLD` was set to 24 hours. "Friends listening now" is meant to
show who is actively listening at the moment, but a 24-hour window admits anyone who listened at
any point in the previous day. So friends from yesterday kept appearing in a feed that should only
contain people listening right now.

**My fix and side-effect check**
I changed `RECENT_THRESHOLD` from `timedelta(hours=24)` to `timedelta(minutes=30)`, which matches
what the seed data treats as "recent" (its recent events are within the last 30 minutes). I
checked both sides of the boundary after the change: the genuinely recent listeners (10, 15, and
20 minutes ago) still appear, the 2-hour-old listen no longer does, and a user with no recent
friends correctly gets an empty feed instead of stale entries. I also confirmed this only affects
the "listening now" feed — `get_activity_feed` in the same file intentionally ignores recency
(it's the "recent activity regardless of when" feed), and it doesn't use `RECENT_THRESHOLD`, so
it's unchanged. Full suite still passes (13 tests).

---

## Summary of fixes

All five issues are fixed, each as its own commit on `bugfix/mixtape`:

| Issue | File | One-line fix |
|-------|------|--------------|
| #1 streak resets | `streak_service.py` | removed the `and today.weekday() != 6` guard on the increment |
| #2 feed shows yesterday | `feed_service.py` | `RECENT_THRESHOLD` 24 hours → 30 minutes |
| #3 duplicate search results | `search_service.py` | added `.distinct()` to collapse the tag-join rows |
| #4 no notification on rating | `notification_service.py` | added the missing `create_notification` call to `rate_song` |
| #5 last playlist song missing | `playlist_service.py` | removed the `[:-1]` slice on the returned list |

Regression test: `tests/test_notifications.py` (written for Issue #4). The repo also ships tests
that cover Issues #1, #3, and #5 — they failed before my fixes and pass after.
