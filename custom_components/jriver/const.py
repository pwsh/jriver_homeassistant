"""Constants for the JRiver Media Center integration."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

DOMAIN: Final = "jriver"

# config entry data keys (in addition to the homeassistant.const ones)
CONF_BROWSE_PATHS: Final = "browse_paths"
CONF_DEVICE_PER_ZONE: Final = "per_zone"
CONF_DEVICE_ZONES: Final = "device_zones"
CONF_EXTRA_FIELDS: Final = "extra_fields"
CONF_USE_WOL: Final = "use_wol"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_TURN_OFF_BEHAVIOUR: Final = "turn_off_behaviour"
CONF_DSP_PRESETS: Final = "dsp_presets"
CONF_TRAKT_CLIENT_ID: Final = "trakt_client_id"
# a list of "Name = user/list-name" lines, one per timeline
CONF_TIMELINES: Final = "timelines"

DEFAULT_PORT: Final = 52199
DEFAULT_SSL: Final = False
DEFAULT_TIMEOUT: Final = 10
DEFAULT_DEVICE_PER_ZONE: Final = False
DEFAULT_POLL_INTERVAL: Final = 2
MIN_POLL_INTERVAL: Final = 1
MAX_POLL_INTERVAL: Final = 60
IDLE_POLL_MULTIPLIER: Final = 3

DEFAULT_BROWSE_PATHS: Final = [
    "Audio,Artist|Album Artist (auto),Album",
    "Audio,Album|Album",
    "Audio,Recent|Album",
    "Audio,Genre|Genre,Album Artist (auto),Album",
    "Audio,Composer|Composer,Album",
    "Audio,Podcast",
    "Video,Movies",
    "Video,Shows|Series,Season",
    "Video,Music|Artist,Album",
]

# how often the cheap Alive call is made (seconds)
ALIVE_REFRESH_INTERVAL: Final = 300
# how often browse rules are reloaded (seconds)
BROWSE_PATHS_REFRESH_INTERVAL: Final = 900

# fields requested when loading the playing now list
PLAYLIST_FIELDS: Final = ["Key", "Name", "Artist", "Album", "Duration", "Media Type"]
# upper bound on the number of playing now entries held in memory
MAX_PLAYLIST_ENTRIES: Final = 500
# how many upcoming entries are exposed as an attribute on the playlist sensor
NEXT_UP_COUNT: Final = 10

# how long the list of movies is kept before it is reloaded (seconds)
MOVIES_REFRESH_INTERVAL: Final = 300
# the fields needed to list movies, kept short as every movie is loaded
MOVIE_LIST_FIELDS: Final = [
    "Date Imported",
    "Genre",
    "Image File",
    "MPAA Rating",
    # to recognise copies of the same movie, and pick the best one
    "TheMovieDB Movie ID",
    "Dimensions",
    "HDR Format",
    "Audio Codec",
    "Channels",
    # the file's own name, for the formats JRiver doesn't hold and to find 3D copies
    "Filename",
    "Date (year)",
    "Date",
    # play state: whether it was watched, when, and where to resume
    "Number Plays",
    "Last Played",
    "Bookmark",
    "Duration",
]
# a bookmark this early isn't somewhere to resume
MIN_RESUME_SECONDS: Final = 120
# nor one this close to the end, as a part of the movie's length
RESUME_END_FRACTION: Final = 0.95
# how old, in seconds, the movie list may be when a timeline is built
TIMELINE_MAX_AGE: Final = 15
# a chapter jump has landed if the position is this many ms or less after the start
CHAPTER_LANDING_MS: Final = 3000
# JRiver counts a play near the end, so a counted movie is watched despite its bookmark
WATCHED_NEEDS_NO_BOOKMARK: Final = False
# Trakt lists in story order, offered the first time the timelines step is shown
SUGGESTED_TIMELINES: Final = [
    "Marvel = donxy/marvel-cinematic-universe",
    "Star Wars = xrayblaster/star-wars-chronological-order",
    "Star Trek = carsongallo/star-trek-the-chronological-order",
    "X-Men = arias/x-men-movies-in-chronological-order",
    "DC Extended Universe = oldbenkenobi/dceu-dc-extended-universe-chronological-order",
    "Harry Potter = strangerer/harry-potter",
    "Mission: Impossible = Trakt/mission-impossible-collection",
]
# the playlist group in JRiver that holds one playlist per timeline
TIMELINE_PLAYLIST_GROUP: Final = "Timelines"
# how often, in hours, the timelines are fetched from Trakt again
TIMELINE_SYNC_HOURS: Final = 24
MOVIE_DETAIL_FIELDS: Final = [
    *MOVIE_LIST_FIELDS,
    "Description",
    "Dimensions",
    "Filename",
    "HDR Format",
]
MAX_MOVIES_PER_PAGE: Final = 24
MAX_DESCRIPTION_LENGTH: Final = 400
MAX_QUERY_LENGTH: Final = 64
MAX_JUMP_LENGTH: Final = 3
# jump_to's value for titles starting with a digit or symbol, which sort first
JUMP_TO_START: Final = "#"
MIN_POSTER_SIZE: Final = 32
MAX_POSTER_SIZE: Final = 800


class TurnOffBehaviour(StrEnum):
    """What media_player.turn_off should do."""

    STOP = "stop"
    CLOSE_PROGRAM = "close_program"


DEFAULT_TURN_OFF_BEHAVIOUR: Final = TurnOffBehaviour.STOP

# entity kinds, used to build unique ids
KIND_MEDIA_PLAYER: Final = "media_player"
KIND_REMOTE: Final = "remote"
KIND_ACTIVE_ZONE: Final = "active_zone"
KIND_UI_MODE: Final = "ui_mode"
KIND_VERSION: Final = "version"
KIND_PLAYING_NOW: Final = "playing_now"
KIND_PLAYLIST: Final = "playlist"
KIND_AUDIO_DIRECT: Final = "audio_direct"
KIND_TIMELINES: Final = "timelines"

# services
SERVICE_WAKE: Final = "wake"
SERVICE_GET_PLAYLIST: Final = "get_playlist"
SERVICE_SEARCH: Final = "search"
SERVICE_LIST_MOVIES: Final = "list_movies"
SERVICE_GET_MOVIE: Final = "get_movie"
SERVICE_LIST_GENRES: Final = "list_genres"
SERVICE_ADD_SEARCH: Final = "append_search_results_to_playlist"
SERVICE_PLAY_PLAYLIST: Final = "play_playlist"
SERVICE_PLAY_SEARCH: Final = "play_search"
SERVICE_SEEK_RELATIVE: Final = "seek_relative"
SERVICE_GO_TO_CHAPTER: Final = "go_to_chapter"
SERVICE_ADJUST_VOLUME: Final = "adjust_volume"
SERVICE_ACTIVATE_ZONE: Final = "activate_zone"
SERVICE_SEND_MCC: Final = "send_mcc"
SERVICE_STOP_AFTER: Final = "stop_after"
SERVICE_LOAD_DSP_PRESET: Final = "load_dsp_preset"
SERVICE_SYNC_TIMELINES: Final = "sync_timelines"
SERVICE_LIST_TIMELINES: Final = "list_timelines"
SERVICE_LIST_TIMELINE: Final = "list_timeline"
SERVICE_MARK_WATCHED: Final = "mark_watched"

# the wake_on_lan core integration stopped exporting its service name in 2026.11
WOL_DOMAIN: Final = "wake_on_lan"
SERVICE_SEND_MAGIC_PACKET: Final = "send_magic_packet"

# service attributes
ATTR_PLAYLIST_PATH: Final = "playlist_path"
ATTR_QUERY: Final = "query"
ATTR_PLAY_MODE: Final = "play_mode"
ATTR_SEEK_DURATION: Final = "seek_duration"
ATTR_NUMBER: Final = "number"
ATTR_DELTA: Final = "delta"
ATTR_ZONE_NAME: Final = "zone_name"
ATTR_MCC_COMMAND: Final = "command"
ATTR_MCC_PARAMETER: Final = "parameter"
ATTR_MCC_BLOCK: Final = "block"
ATTR_MINUTES: Final = "minutes"
ATTR_TRACKS: Final = "tracks"
ATTR_CURRENT: Final = "current"
ATTR_PRESET: Final = "preset"
ATTR_FIELDS: Final = "fields"
ATTR_LIMIT: Final = "limit"
ATTR_SORT: Final = "sort"
ATTR_GENRE: Final = "genre"
ATTR_MAX_RATING: Final = "max_rating"
ATTR_OFFSET: Final = "offset"
ATTR_JUMP_TO: Final = "jump_to"
ATTR_KEY: Final = "key"
ATTR_ID: Final = "id"
ATTR_WATCHED: Final = "watched"
ATTR_POSTER_WIDTH: Final = "poster_width"
ATTR_POSTER_HEIGHT: Final = "poster_height"
ATTR_BACKDROP_WIDTH: Final = "backdrop_width"
ATTR_BACKDROP_HEIGHT: Final = "backdrop_height"
