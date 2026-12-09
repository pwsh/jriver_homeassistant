---
title: Changelog
nav_order: 12
---

# Changelog

{: .note }
> This is a copy. `CHANGELOG.md` in the
> [repository](https://github.com/pwsh/jriver_homeassistant/blob/main/CHANGELOG.md) is
> canonical; if the two disagree, believe the repository.

## Unreleased

- Add `formats` to `jriver.list_movies`, `jriver.get_movie` (the movie and each version),
  `jriver.list_timelines`, `jriver.list_timeline` and the playing now sensor: `resolution`, `hdr`,
  `audio` and `3d`. JRiver's fields come first, then the words in the file's own name.
- Label a 3D copy `3D` and list it last in `versions`. It is never the movie's best copy when
  there is another.
- Give HLG its own `hdr` value, and read `DD+5.1` in file names.
- Add `chapters` to the playing now sensor and `jriver.go_to_chapter`, which jumps to a chapter
  counted from 1.
- Read the movies' play state afresh when a movie stops, so its bookmark and play count show at
  once.

## 2.6.0

- Add timelines: public Trakt lists in story order, set up in the options with a Trakt client
  ID. Each becomes a playlist under `Timelines` in Media Center, holding the movies you have, in
  order. They are fetched once a day; a failed fetch keeps the last timeline.
- Add `jriver.sync_timelines`, which fetches the lists now and reports what matched and what's
  missing.
- Add `jriver.list_timelines` and `jriver.list_timeline`: each timeline's progress and next
  movie, and one timeline's movies in order.
- Add `jriver.mark_watched`. Unmarking the movie marked last puts back its plays and last play
  exactly.
- Add `watched` and `resume_seconds` to `jriver.get_movie`.
- Add a diagnostic sensor that counts the timeline movies Media Center hasn't, and repair issues
  for when Trakt refuses the client ID or a list can't be fetched.

## 2.5.1

- Sort `jriver.list_movies` A to Z ignoring accents too, so *Édith* is under E, not after Z.
- Skip punctuation at the start of a title in A to Z, so *¡Three Amigos!* is under T and
  *"Wuthering Heights"* under W.

## 2.5.0

- Add `query` (title search) and `jump_to` (start an A to Z page at some letters) to
  `jriver.list_movies`, and a `year` to each movie it lists.
- Sort `jriver.list_movies` A to Z ignoring a leading "The", so *The Matrix* is under M.

## 2.4.0

- Add `audio` to each copy in `jriver.get_movie`'s `versions`, such as `Atmos` or `DTS-HD MA 5.1`.

## 2.3.1

- Look for `panel-backdrop.jpg` instead of `backdrop.jpg` as the second backdrop, a name Plex and
  Kodi ignore.

## 2.3.0

- Add `backdrop` to `jriver.get_movie`: artwork beside the video, cropped to fill the size asked
  for with `backdrop_width` and `backdrop_height`.

## 2.2.1

- Fix `media_player.media_pause` resuming a movie that was already paused.
- Fix the `jriver.get_movie` docs, where the rest of the page showed as code.

## 2.2.0

- Add `max_rating` to `jriver.list_movies`, and `rating` to `jriver.get_movie`.
- List copies of a movie that share a TMDB number once, playing the best copy, and return every
  copy as `versions` from `jriver.get_movie`.

## 2.1.0

- Add `jriver.list_movies`, `jriver.get_movie` and `jriver.list_genres`, with posters served
  through Home Assistant.
- `media_player.play_media` with an unknown `K|` key now raises an error and leaves the current
  playing now list alone.

## 2.0.2

- Fix setup failing on Home Assistant 2026.11, where the `wake_on_lan` integration no longer
  exports `SERVICE_SEND_MAGIC_PACKET`.
- Add local brand images and an integration category for the Home Assistant Marketplace.
- Link zone devices to the server with `via_device_id`, as `via_device` stops working in Home
  Assistant 2027.8.
- Point the manifest's code owner, documentation and issue tracker at this fork.

## 2.0.1

- Remove the empty per-entity devices left behind by 0.4.x and devices for zones that no
  longer exist on the server, on every load. Stale devices can also be deleted from the UI.

## 2.0.0

A rework of the integration. Existing config entries and entities are migrated automatically the
first time Home Assistant loads the new version.

### Breaking changes

- **Entity unique ids changed.** Config entries are migrated to version 2 and the entity registry
  is rewritten so entity ids and history are preserved. Zone entities are now keyed by zone id
  rather than zone name, so renaming a zone in Media Center no longer orphans its entities.
- **`jriver.add_to_playlist` has been removed.** It had multiple defects and duplicated
  `jriver.append_search_results_to_playlist` (for a query) and `jriver.play_playlist` (for a
  playlist path). Automations that used it must be updated.
- **The audio direct sensor is now a `binary_sensor`.** The old `sensor` entity is removed during
  migration and a `binary_sensor.<server>_<zone>_audio_direct` takes its place.
- **The playlist sensor now reports a track count**, with the next ten entries as a bounded
  attribute, instead of dumping the whole playing now list into state attributes (which broke the
  recorder's 16 KB limit). Use the new `jriver.get_playlist` action for the full list.
- **YAML configuration has been removed.** The integration has been config flow only for some
  time; the leftover `media_player:` platform import no longer exists.
- **The `hamcws` dependency has been dropped.** A fixed and extended copy of the client is
  vendored in `custom_components/jriver/mcws/`, so the integration now has zero requirements.
- Configuration values such as browse paths, zones and extra fields have moved from entry data to
  entry options. This happens automatically during migration.

### Added

- Stale device cleanup. The empty per entity devices created by 0.4.4, and devices for zones that
  no longer exist on the server, are removed on load; anything else no longer backed by the server
  can be deleted from its device page.
- Reauthentication and reconfiguration flows.
- A full options flow: poll interval, turn off behaviour, DSP presets, zone topology, zone
  allowlist, browse paths, MAC addresses and extra fields.
- Working `repeat` and `shuffle` state and control.
- `MediaPlayerEnqueue` support in `play_media` (`replace`, `add`, `next`, `play`), plus
  `media_content_type: query` and `playlist`.
- `select_source` in single device mode (switches the active zone) and `grouping` in per zone
  mode (zone linking).
- `select_sound_mode` backed by DSP presets configured in the options.
- New actions: `jriver.play_search`, `jriver.stop_after`, `jriver.load_dsp_preset`,
  `jriver.get_playlist` (response) and `jriver.search` (response).
- A diagnostics platform that redacts credentials, the access key and MAC addresses.
- Entity translations, icon translations and enum device classes for the sensors.
- A version sensor (diagnostic, disabled by default).

### Changed

- One device for the server, and in per zone mode one device per zone linked to it, instead of a
  device per entity.
- Runtime state lives on `ConfigEntry.runtime_data` rather than `hass.data`.
- The coordinator now polls adaptively (2 s while playing, 3× slower when idle), calls `Alive`
  every 5 minutes rather than every tick, reloads browse rules every 15 minutes, only polls zones
  in the allowlist plus the active zone, and only refetches playlists and audio paths when the
  file key or the playing now change counter changes.
- Per zone failures are isolated: one bad zone no longer fails the whole update, and the previous
  good value is kept.
- The config entry is identified by the Media Center access key when one is available, so a
  change of IP address no longer creates a duplicate entry.
- Action failures now raise `HomeAssistantError` instead of being logged and swallowed.
- Artwork is proxied through Home Assistant using an authenticated MCWS token.
- The media player's `linked_zones` attribute now lists zone **names**, matching what Media Center
  actually returns in `Playback/Info` (it previously tried to parse them as ids and was always
  empty). `group_members` maps those names to the corresponding zone entity ids.
- A zone with no file loaded no longer reports the stale duration, position, title, media type or
  artwork that Media Center leaves behind from the previous track.
- The zone name attribute falls back to the configured zone name for the local zone, which
  `Playback/Info` reports without a `ZoneName`.
- `jriver.search` and `jriver.append_search_results_to_playlist` now pass the limit to
  `Files/Search` instead of fetching the whole result set and trimming it locally.
- Loudness now uses the real `DSP/Loudness` endpoint; the previous `Playback/Loudness` call does
  not exist and always failed. (Not exposed to Home Assistant users.)
- `Playback/Info` also parses `RemainingTimeDisplay`, `PositionDisplay`,
  `PlayingNowPositionDisplay`, `LipSyncAdjustmentMS` and `Rating`, which appear on the playing now
  sensor.

### Fixed

- `media_content_id` reported `-1` when nothing was loaded.
- `jriver.seek_relative` performed an absolute seek.
- `jriver.adjust_volume` used two different code paths for positive and negative deltas.
- `media_player.play` paused a zone that was already playing.
- `repeat_set` raised `NotImplementedError` despite the feature being advertised.
- `jriver.wake` could not resolve its target entity.
- The coordinator mutated the previous (frozen) snapshot and never pruned removed zones.
- Sensors could hold a stale state because they returned early without writing.
- The `select_zones` form field was unlabelled.
- The password field in the config flow is now a password input.
- The configured connection timeout is honoured instead of a hard coded 20 seconds.
- The test workflow measured coverage of the wrong package and used a broken cache key.
