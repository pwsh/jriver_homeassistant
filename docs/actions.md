---
title: Actions
nav_order: 6
---

# Actions

The integration registers twenty `jriver.*` actions. Ten are entity actions targeted at a
media player or a remote. The other ten are domain actions that take an entity or device id as a
field; for `jriver.wake` this is because Home Assistant will not call an entity action on an
unavailable entity.

| Action | Target | Response |
| --- | --- | --- |
| `jriver.play_search` | `media_player` entity | no |
| `jriver.append_search_results_to_playlist` | `media_player` entity | no |
| `jriver.play_playlist` | `media_player` entity | no |
| `jriver.seek_relative` | `media_player` entity | no |
| `jriver.go_to_chapter` | `media_player` entity | no |
| `jriver.adjust_volume` | `media_player` entity | no |
| `jriver.activate_zone` | `remote` entity | no |
| `jriver.send_mcc` | `remote` entity | no |
| `jriver.stop_after` | `remote` entity | no |
| `jriver.load_dsp_preset` | `remote` entity | no |
| `jriver.wake` | `entity_id` and/or `device_id` field | no |
| `jriver.get_playlist` | `entity_id` field | yes |
| `jriver.search` | `entity_id` field | yes |
| `jriver.list_movies` | `entity_id` field | yes |
| `jriver.get_movie` | `entity_id` field | yes |
| `jriver.list_genres` | `entity_id` field | yes |
| `jriver.sync_timelines` | `entity_id` field | optional |
| `jriver.list_timelines` | `entity_id` field | yes |
| `jriver.list_timeline` | `entity_id` field | yes |
| `jriver.mark_watched` | `entity_id` field | optional |

Failures raise `HomeAssistantError` with a translated message, so they surface in the UI and
stop the automation rather than being logged and swallowed.

---

## `jriver.play_search`

Plays the results of a library search in the targeted zone.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `query` | yes | | A [JRiver search expression](https://wiki.jriver.com/index.php/Search_Language) |
| `play_mode` | no | `replace` | `replace`, `add` or `next` |

`replace` clears the playing now list first. `add` appends, `next` queues after the current
file.

```yaml
action: jriver.play_search
target:
  entity_id: media_player.music_room
data:
  query: "[Album Artist (auto)]=[AIR] ~sort=[Date],[Album],[Track #]"
  play_mode: replace
```

## `jriver.append_search_results_to_playlist`

Appends the results of a search to the end of the playing now list. Equivalent to
`jriver.play_search` with `play_mode: add`.

| Field | Required | Notes |
| --- | --- | --- |
| `query` | yes | A JRiver search expression |

```yaml
action: jriver.append_search_results_to_playlist
target:
  entity_id: media_player.music_room
data:
  query: "[Album Artist (auto)]=[AIR]"
```

## `jriver.play_playlist`

Plays a stored playlist. The path is the Media Center playlist path, with backslashes
separating the folders.

| Field | Required | Notes |
| --- | --- | --- |
| `playlist_path` | yes | Rejected when blank or whitespace |

```yaml
action: jriver.play_playlist
target:
  entity_id: media_player.music_room
data:
  playlist_path: 'Alarms\Morning\Wakeup'
```

## `jriver.seek_relative`

Moves forward or backward from the current position. The result is clamped to zero at the
bottom and to the file's duration at the top. Fails if the zone has nothing loaded.

| Field | Required | Notes |
| --- | --- | --- |
| `seek_duration` | yes | Seconds, −3600 to 3600. Negative seeks backwards. |

```yaml
action: jriver.seek_relative
target:
  entity_id: media_player.music_room
data:
  seek_duration: -30
```

## `jriver.go_to_chapter`

Jumps to a chapter of the playing file. Chapters are counted from 1, and the playing now
sensor's `chapters` attribute lists them. Fails with `unknown_chapter` when the playing file has
no such chapter, or when nothing is playing.

| Field | Required | Notes |
| --- | --- | --- |
| `number` | yes | Integer, 1 or more. The first chapter is 1 |

```yaml
action: jriver.go_to_chapter
target:
  entity_id: media_player.music_room
data:
  number: 5
```

After the jump, Media Center is asked where it is. If it is in neither that chapter nor within 3
seconds after the chapter's start, the integration seeks to the chapter's start instead.

## `jriver.adjust_volume`

Changes the volume by a signed percentage of full scale.

| Field | Required | Notes |
| --- | --- | --- |
| `delta` | yes | Integer, −100 to 100 |

```yaml
action: jriver.adjust_volume
target:
  entity_id: media_player.music_room
data:
  delta: -5
```

## `jriver.activate_zone`

Makes the named zone the active zone. The name is checked against the zones the server
currently reports.

| Field | Required | Notes |
| --- | --- | --- |
| `zone_name` | yes | A Media Center zone name |

```yaml
action: jriver.activate_zone
target:
  entity_id: remote.music_room
data:
  zone_name: Office
```

## `jriver.send_mcc`

Sends a raw [Media Center Core Command](https://wiki.jriver.com/index.php/Media_Center_Core_Commands)
via `MCWS/v1/Control/MCC`.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `command` | yes | | Integer, 10000 to 40000 |
| `parameter` | no | | Integer |
| `block` | no | `true` | Wait for the command to complete |
| `zone_name` | no | | Target a specific zone |

```yaml
action: jriver.send_mcc
target:
  entity_id: remote.music_room
data:
  command: 22009
  parameter: 3
  block: true
```

## `jriver.stop_after`

A sleep timer. Supply exactly one of the three fields; the schema treats them as mutually
exclusive and the action fails if none is given. It always targets the **active** zone.

| Field | Required | Notes |
| --- | --- | --- |
| `minutes` | one of | 1 to 1440. Sets a stop-after-delay. |
| `tracks` | one of | 1 to 100. Sends MCC 10068. |
| `current` | one of | `true` stops at the end of the current file. |

```yaml
action: jriver.stop_after
target:
  entity_id: remote.music_room
data:
  minutes: 45
```

## `jriver.load_dsp_preset`

Loads a DSP preset by name. Unlike `media_player.select_sound_mode`, the name does not have
to be listed in the options, and a zone can be named explicitly.

| Field | Required | Notes |
| --- | --- | --- |
| `preset` | yes | The preset name as it exists in Media Center |
| `zone_name` | no | Defaults to the server's own target zone |

```yaml
action: jriver.load_dsp_preset
target:
  entity_id: remote.music_room
data:
  preset: Night
  zone_name: Player
```

## `jriver.wake`

Sends a wake on LAN magic packet to every MAC address configured for the resolved server(s).

| Field | Required | Notes |
| --- | --- | --- |
| `entity_id` | one of | One or more JRiver entities |
| `device_id` | one of | One or more JRiver devices |

At least one of the two must be given. This is a domain action rather than an entity action
precisely so it can be called while the server is off and its entities are unavailable.

It fails with `no_wake_target` if nothing resolves to a loaded entry, `wol_unavailable` if the
Home Assistant Wake on LAN integration is not set up, and `no_mac_addresses` if no MAC
addresses are configured.

```yaml
action: jriver.wake
data:
  entity_id: remote.music_room
```

## `jriver.get_playlist`

Returns the playing now list for the zone behind the given media player.

| Field | Required | Notes |
| --- | --- | --- |
| `entity_id` | yes | A single JRiver media player |

```yaml
action: jriver.get_playlist
data:
  entity_id: media_player.music_room_player
response_variable: playing_now
```

Response shape — at most 500 entries, each carrying the fields `Key`, `Name`, `Artist`,
`Album`, `Duration` and `Media Type`:

```yaml
zone: Player
entries:
  - Key: "123456"
    Name: Cemetery Party
    Artist: AIR
    Album: Love 2
    Duration: "212"
    Media Type: Audio
```

## `jriver.search`

Runs a library search and returns the matches.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `entity_id` | yes | | A single JRiver media player; only the server it belongs to matters |
| `query` | yes | | A JRiver search expression |
| `fields` | no | `Key`, `Name`, `Artist`, `Album`, `Duration`, `Media Type` | Library fields to return |
| `limit` | no | 100 | 1 to 500; passed to `Files/Search` |

```yaml
action: jriver.search
data:
  entity_id: media_player.music_room
  query: "[Album Artist (auto)]=[AIR]"
  fields: [Name, Artist, Album]
  limit: 50
response_variable: matches
```

Response shape:

```yaml
results:
  - Name: Cemetery Party
    Artist: AIR
    Album: Love 2
```

## `jriver.list_movies`

Returns one page of the movies in the library, for building a movie browser.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `entity_id` | yes | | A single JRiver media player; only the server it belongs to matters |
| `sort` | no | `recent` | `recent` (newest import first) or `title` (A to Z, ignoring accents, and punctuation and "The" at the start) |
| `genre` | no | | A name returned by `jriver.list_genres` |
| `max_rating` | no | | `G`, `PG`, `PG-13`, `R` or `NC-17`. Only movies rated this or lower |
| `query` | no | | Title search, 1 to 64 characters. See below |
| `jump_to` | no | | With `sort: title` only. 1 to 3 characters, or `#`. See below |
| `offset` | no | 0 | Movies to skip |
| `limit` | no | 9 | 1 to 24 |
| `poster_width`, `poster_height` | no | 136, 204 | 32 to 800; the box each poster must fit in |

```yaml
total: 412
offset: 0
movies:
  - key: "18234"
    title: The Long Orbit
    year: 2019                       # null if unknown
    poster: /api/jriver/poster/...   # null if there is no artwork
    formats:                         # the best copy's; see Formats below
      resolution: 2160p
      hdr: dolby_vision
      audio: atmos
      "3d": false
```

`total` counts every match, not just this page.

**`query`** keeps the movies whose title holds every word of it, anywhere in the title and in
any order. Case, accents and punctuation are ignored, and a word can also run on over the title's
spaces if it begins where a title word begins. So `thor rag` finds *Thor: Ragnarok*, `amelie` finds *Amélie*, `atrix` finds *The
Matrix*, and `spiderman` finds *Spider-Man*. It combines with `genre` and `max_rating`, and pages
like any other list. A query with no letters or digits is refused.

**`jump_to`** starts the page at the first title that sorts at or after the letters, ignoring
case, and the response's `offset` says where that is, so the next page is `offset` plus `limit`.
It wins over `offset`. `#` starts at the beginning, where titles beginning with a digit sort.
Past the last title, the last full page is returned.

A to Z ignores case, accents, and punctuation and "The" at the start, so *The Matrix* is under M,
next to *Matrix* titles without one, *Édith* is under E and *¡Three Amigos!* is under T. The title itself is returned as written.

With `max_rating`, unrated movies are left out, including `NR`, because their content is
unknown. US TV ratings count as the film rating they match: `TV-Y`, `TV-Y7` and `TV-G` as `G`,
`TV-PG` as `PG`, `TV-14` as `PG-13` and `TV-MA` as `R`. The rating is read from Media Center's
`MPAA Rating` field.

Copies of the same movie, such as a 4K and a 1080p file, are listed once when they share a
`TheMovieDB Movie ID`. The entry's `key` is the best copy: any copy but a 3D one, then the widest picture, then HDR,
then the lowest key. The newest copy decides where it appears with `sort: recent`, genres and ratings
come from every copy, and the poster is the best copy's that has artwork. Movies without a TMDB
number are always listed separately. The list is reloaded from Media Center at most
every 5 minutes. Play a movie with `media_player.play_media` and the content id `K|<key>`.

Poster paths need no login and last 2 hours, or until Home Assistant restarts. They return a
baseline JPEG.

### Formats

`formats` says what a copy's picture and sound are. It has four keys, each null when unknown,
except `3d`, which is true or false.

| Key | Values |
| --- | --- |
| `resolution` | `2160p`, `1080p`, `720p`, `SD` |
| `hdr` | `dolby_vision`, `hdr10_plus`, `hdr10`, `hlg`, `sdr` |
| `audio` | `atmos`, `dtsx`, `truehd`, `dts_hd_ma`, `dts`, `dd_plus`, `dd`, `pcm`, `other` |
| `3d` | `true` for a 3D copy, otherwise `false` |

JRiver's fields come first, then the file name. Resolution comes from the picture's width. `hdr`
comes from `HDR Format`, and any text there that isn't Dolby Vision, HDR10+ or HLG is `hdr10`.
`audio` comes from the first entry in `Audio Codec`, and any codec not listed is `other`. When a
field is empty, the words in the file's own name are tried: `2160p`, `4K` or `UHD`, `DV`, `HDR10+`,
`HLG`, `Atmos`, `TrueHD`, `DTS-HD MA`, `DD+5.1` and the like. A folder name is never read. `sdr`
is given only when the resolution is known and neither JRiver nor the file name says HDR.

A movie's `formats` are its best copy's. In `jriver.get_movie`, each version has its own.

A copy is `3D` when its name ends in `(3D)` or `[3D]`, or its file's own name holds `SBS`, `HSBS`
or `MVC`. A bare `3D` in a title or file name, as in *Step Up 3D*, doesn't count. A 3D copy's
`label` is just `3D`, and it is listed last in `versions`, after every other copy. It is never
the movie's `key`, unless it is the only copy.

## `jriver.get_movie`

Takes `entity_id`, `key`, `poster_width` (190), `poster_height` (282), `backdrop_width` (480)
and `backdrop_height` (800).

Returns the `key`, `title`, `year`, `runtime_minutes`, `genres`, `rating`, `description` and
`poster` of a single video. `rating` is the `MPAA Rating` text as Media Center holds it, such as
`PG-13` or `NR`, or null.

`versions` lists every copy of the movie, best first, 3D copies last, each with its `key` and a
`label` such as `2160p HDR`, `1080p`, `720p`, `SD` or `3D` (null when the size is unknown). It always holds at least
the video asked about, so offer a choice only when there's more than one. Labels go by the
picture's width, so a widescreen 1920 × 800 film is still `1080p`.

Each copy's `audio` names its main soundtrack, the first track in Media Center's `Audio Codec`,
or is null when that's unknown. Atmos and DTS:X tracks are just `Atmos` and `DTS:X`. Any other
is its codec followed by the speaker layout from `Channels`, such as `DTS-HD MA 7.1` or
`AAC 2.0`. Copies often differ in sound as well as picture, so show both when offering a choice.

```yaml
versions:
  - key: "18234"
    label: 2160p HDR
    audio: Atmos
    formats:
      resolution: 2160p
      hdr: hdr10
      audio: atmos
      "3d": false
  - key: "9120"
    label: 1080p
    audio: AAC 2.0
    formats:
      resolution: 1080p
      hdr: sdr
      audio: other
      "3d": false
```

`formats` is also given for the movie itself, as its best copy's. See Formats above.

`backdrop` is a path to artwork for behind the controls of a now playing screen, or null. It
comes from an image beside the video, the first of these that Media Center can read:

1. `keyart.jpg`, Kodi's name for a poster without text, which suits a portrait screen best;
2. `panel-backdrop.jpg`, a textless background, named so that Plex and Kodi ignore it;
3. `fanart.jpg`.

For a disc, the images sit beside its `BDMV` or `VIDEO_TS` folder. When the video has none, the
backdrop of another copy of the movie is used. Media Center reads the image from its own
computer, so nothing needs setting up in Home Assistant.

Unlike a poster, the backdrop fills the box: it is scaled until it covers `backdrop_width` ×
`backdrop_height` and cropped evenly, so it is exactly that size. Backdrop paths need no login,
last 2 hours, and return a baseline JPEG.

`watched` is true when any copy of the movie has been played: its `Number Plays` in Media
Center is above 0. Media Center counts a play near the end of a movie, not when it starts.

`resume_seconds` is where the movie would resume, in whole seconds, or null. It comes from the
best copy's `Bookmark`. It is null for a watched movie, which starts again from the beginning. It
is also null when the bookmark is in the first 2 minutes, or in the last 5% of the movie. When the
length is unknown, only the first 2 minutes are ignored.

```yaml
watched: false
resume_seconds: 3412
```

For a key that isn't a movie, `watched` is false and `resume_seconds` is null.

## `jriver.list_genres`

Takes `entity_id` and returns `genres`, the genres that have at least one movie, A to Z.

## Timelines

A timeline is a public Trakt list that puts movies in story order, such as the Marvel films in
the order their stories happen. You set them up in the
[options]({{ site.baseurl }}/options/#step-6-timelines). The integration fetches each list, keeps
its movies in the list's order, and matches them to your library by their TMDB number. A movie
counts as in your library when one of its files has the same `TheMovieDB Movie ID`. TV episodes,
seasons and shows on a list are skipped, and a movie listed twice is kept once, at its first place.

Each timeline also becomes a playlist in Media Center, `Timelines\<name>`, holding the movies you
have, in story order.

The rules for watched and resume are the same as in
[`jriver.get_movie`](#jriverget_movie): a movie is watched when any copy has been played, and
`resume_seconds` is only given for an unwatched movie, past the first 2 minutes and before the
last 5%.

## `jriver.sync_timelines`

Fetches every timeline from Trakt now, stores it, and updates its playlist. The integration also
does this by itself once a day, and when it starts if a timeline was never fetched, its last
fetch is over a day old, the timelines changed in the options, or a Trakt repair issue is open.

| Field | Required | Notes |
| --- | --- | --- |
| `entity_id` | yes | A single JRiver media player; only the server it belongs to matters |

```yaml
action: jriver.sync_timelines
data:
  entity_id: media_player.music_room
response_variable: sync
```

Response shape, one entry per timeline in the order of the options:

```yaml
timelines:
  - id: marvel
    name: Marvel
    matched: 31            # movies on the list that Media Center has
    missing:               # movies on the list that it hasn't, as Title (year)
      - The Incredible Hulk (2008)
    playlist: written      # written, unchanged or failed
    error: null            # null, auth, not_found or unreachable
```

`playlist` is `written` when the playlist was filled again, `unchanged` when it already held
these movies in this order, and `failed` when Media Center couldn't be read or the playlist
couldn't be written. A failed playlist is written again on the next sync.

`error` says why a list couldn't be fetched: `auth` when Trakt refused the client ID,
`not_found` when the list doesn't exist or is private, and `unreachable` when Trakt couldn't be
reached or gave no movies. When a fetch fails or gives no movies, the timeline keeps the list
from its last good fetch. That list is still matched against your library, so if the library
changed, the playlist is rebuilt from it. The lists are stored in Home Assistant, so a restart
needs no Trakt.

If none of a timeline's movies match, though some did before, the playlist is left alone. That
is more likely a library that is empty or wrong for now than movies that are all gone.

The playlist keeps its Media Center ID: a sync empties it and fills it again rather than making a
new one. A new playlist is made only when there is none yet, or Media Center no longer has the
stored one. Renaming a timeline in the options makes a new playlist under the new name and
leaves the old one behind in Media Center; delete it there if you don't want it. A timeline
taken out of the options leaves its playlist behind too.

It fails with `no_trakt_client_id` when no Trakt client ID is set in the options.

## `jriver.list_timelines`

Returns each timeline with how many of its movies are watched, when one was last watched, and
the next one to watch.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `entity_id` | yes | | A single JRiver media player; only the server it belongs to matters |
| `poster_width`, `poster_height` | no | 96, 144 | 32 to 800; the box each poster must fit in |

```yaml
action: jriver.list_timelines
data:
  entity_id: media_player.music_room
response_variable: timelines
```

Response shape:

```yaml
timelines:
  - id: marvel                       # pass this to jriver.list_timeline
    name: Marvel
    total: 31                        # movies Media Center has from the list
    watched: 12
    last_watched: "2026-12-06T21:14:03-05:00"   # local time; null if none was watched
    next:                            # null when every movie is watched
      key: "18234"
      title: "Captain America: The Winter Soldier"
      year: 2014
      poster: /api/jriver/poster/... # null if there is no artwork
      resume_seconds: 3412           # null unless it was stopped part way
      formats: {resolution: 2160p, hdr: hdr10, audio: atmos, "3d": false}
```

The most recently watched timeline comes first. Timelines with nothing watched follow, in the
order of the options.

**Next** is the first movie in story order that isn't watched. A movie watched out of order
doesn't move it on: if you watched the third movie but not the second, the second is next.

`total` and `watched` count only the movies Media Center has. The answer comes from what was last
fetched from Trakt, so it needs no Trakt. Play state is at most 15 seconds old.

## `jriver.list_timeline`

Returns one page of a timeline's movies in story order, each marked watched or not, and where the
next one to watch is.

| Field | Required | Default | Notes |
| --- | --- | --- | --- |
| `entity_id` | yes | | A single JRiver media player; only the server it belongs to matters |
| `id` | yes | | A timeline's `id`, as `jriver.list_timelines` gives it |
| `offset` | no | 0 | Movies to skip |
| `limit` | no | 6 | 1 to 24 |
| `poster_width`, `poster_height` | no | 48, 72 | 32 to 800; the box each poster must fit in |

```yaml
action: jriver.list_timeline
data:
  entity_id: media_player.music_room
  id: marvel
response_variable: timeline
```

Response shape:

```yaml
id: marvel
name: Marvel
total: 31
offset: 0
next_index: 12        # the next movie's place in the timeline, from 0; null if all are watched
items:
  - key: "20411"
    title: "Captain America: The First Avenger"
    year: 2011
    poster: /api/jriver/poster/...
    resume_seconds: null
    watched: true
    formats: {resolution: 1080p, hdr: sdr, audio: dts, "3d": false}   # the best copy's
```

`next_index` counts from the start of the timeline, not the page. To show the page that holds
the next movie, pass an `offset` at or below `next_index`. Play a movie with
`media_player.play_media` and the content id `K|<key>`.

It fails with `unknown_timeline` when no timeline has that `id`.

## `jriver.mark_watched`

Marks a movie watched or not watched, in Media Center itself.

| Field | Required | Notes |
| --- | --- | --- |
| `entity_id` | yes | A single JRiver media player; only the server it belongs to matters |
| `key` | yes | The key of any copy of the movie |
| `watched` | yes | `true` marks it watched, `false` marks it not watched |

```yaml
action: jriver.mark_watched
data:
  entity_id: media_player.music_room
  key: "18234"
  watched: true
response_variable: mark
```

Response shape:

```yaml
key: "18234"
watched: true
```

Marking a movie watched sets the best copy's `Number Plays` to 1 and its `Last Played` to now. If
a copy has been played already, the movie is watched and nothing is written. The bookmark is not
touched.

Marking it not watched has an undo. When it is the movie last marked watched, each copy's
`Number Plays` and `Last Played` are put back exactly as they were before that mark. Only the last
mark that wrote something can be put back, and it is only kept in memory. When there is nothing
to put back, for example after a restart of Home Assistant or a reload of the integration, every
copy's `Number Plays` goes to 0 and `Last Played` is left as it is.

Play state is read from Media Center just before a mark, so a play that has just ended isn't
marked over.

It fails with `not_a_movie` when the key isn't a movie in the library.

---

# Standard actions

## `media_player.play_media`

See [Media]({{ site.baseurl }}/media/) for the content id formats. `enqueue` accepts
`replace` (the default, which clears the playing now list first), `add`, `next` and `play`.
`play` queues next and then skips to it.

## `media_player.repeat_set` and `media_player.shuffle_set`

`repeat` takes `off`, `all` or `one`. Both are unavailable on Media Center versions that do
not implement `Playback/Repeat` and `Playback/Shuffle`; the coordinator stops asking after the
first rejection and the state reads as unknown.

## `media_player.select_source`

Single device mode only. The source is a zone name; selecting one changes the active zone.

## `media_player.join` and `media_player.unjoin`

Per zone mode only. They map onto `Playback/LinkZones` and `Playback/UnlinkZones`.

```yaml
action: media_player.join
target:
  entity_id: media_player.music_room_player
data:
  group_members:
    - media_player.music_room_office
```

`unjoin` unlinks the targeted zone. Members that are not JRiver media players belonging to the
same config entry are ignored.

## `media_player.select_sound_mode`

Loads one of the DSP presets configured in the options. Anything not on that list is
rejected; use `jriver.load_dsp_preset` for presets you have not listed.

```yaml
action: media_player.select_sound_mode
target:
  entity_id: media_player.music_room
data:
  sound_mode: Night
```

## `media_player.turn_on` and `media_player.turn_off`

`turn_on` sends MCC 22009 with parameter 0, which shows the standard view. It cannot start
Media Center if the machine is off; use `jriver.wake`.

`turn_off` calls `Playback/StopAll` and, when the
[turn off behaviour option]({{ site.baseurl }}/options/#turn-off-behaviour) is
`close_program`, additionally sends MCC 20007. `remote.turn_on` and `remote.turn_off` behave
identically.

## `remote.send_command`

Sends one or more key presses via `Control/Key`, joined with `;` and delivered with focus.

Each command is matched first against the key **names**, then against their **values**, and
is otherwise passed to Media Center verbatim.

| Name | Value | | Name | Value |
| --- | --- | --- | --- | --- |
| `UP` | `Up` | | `MENU` | `Menu` |
| `DOWN` | `Down` | | `DELETE` | `Delete` |
| `LEFT` | `Left` | | `PLUS` | `+` |
| `RIGHT` | `Right` | | `MINUS` | `-` |
| `ENTER` | `Enter` | | `BACKSPACE` | `Backspace` |
| `HOME` | `Home` | | `ESCAPE` | `Escape` |
| `END` | `End` | | `APPS` | `Apps` |
| `PAGE_UP` | `Page Up` | | `SPACE` | `Space` |
| `PAGE_DOWN` | `Page Down` | | `PRINT_SCREEN` | `Print Screen` |
| `CTRL` | `Ctrl` | | `TAB` | `Tab` |
| `SHIFT` | `Shift` | | `INSERT` | `Insert` |
| `ALT` | `Alt` | | | |

```yaml
action: remote.send_command
target:
  entity_id: remote.music_room
data:
  command:
    - DOWN
    - DOWN
    - ENTER
```
