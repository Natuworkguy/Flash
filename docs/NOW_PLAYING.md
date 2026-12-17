# Now playing

What Flash plays itself (on this computer with no window, on Flash Bot, or
on AirPlay speakers) can be shown and driven by any paired app, the same way
Flash's own page does. Every request carries the paired device's key in the
`X-Flash-Device` header.

## Reading it

Ask once when the app opens:

    POST /api/command  {"name": "music-now"}
    -> {"now": {...}}     ({} when nothing plays)

Then keep it current from the event stream, `GET /api/events`. Every change
(a new song, pause, play, seek, volume, moved somewhere else, stopped) comes
as one event:

    {"type": "now-playing", "now": {...}}

`now` holds:

| Field | Meaning |
| --- | --- |
| `title`, `artist` | the song and who made it (`artist` may be empty) |
| `art` | an https address of its cover, or empty |
| `position`, `duration` | seconds in, and its length (0 when unknown or live) |
| `at` | when `position` was true, in seconds since 1970 |
| `paused` | true when paused; `held` true while Flash Bot is being spoken to |
| `volume` | 0 to 100 |
| `where` | a name to show: "this computer", the robot's name, the speakers |
| `out`, `device` | `computer`, `bot` (device is the robot's id) or `airplay` |
| `live` | a station with no start or end |
| `can_seek`, `has_next`, `has_previous` | which controls to offer |

An empty `now` means nothing plays: put the player away.

While it plays and is not paused, show the time moving yourself:
`position + (now - at)`, held to `duration`. Flash sends a fresh event at
every change, so there is no need to ask over and over.

Music playing on Flash Bot is included: the robot plays what Flash sends it,
so Flash always knows where it is, and the robot's own screen controls come
back to Flash as the same commands below.

## Driving it

    POST /api/command  {"name": "music-player", "arg": ACTION, ...}

| `arg` | Extra | Does |
| --- | --- | --- |
| `pause`, `resume`, `stop` | | as named |
| `previous` | | the start again; at the very start, the song before |
| `next` | | the next song in its YouTube mix, in the same place |
| `seek` | `"value": seconds` | jumps there |
| `volume` | `"value": 0-100` | send it once the slider settles |
| `move` | `"output": "computer"`, `"bot:<id>"` or `"airplay:<name>"` | carries on there from the same spot |

The answer is `{"said": "...", "now": {...}}`. `said` is for a spoken or
written reply only: a player shows `now` and says nothing on success. A
failure comes back as an error with words to show.

Where it can play: `POST /api/command {"name": "music-outputs"}` gives
`{"outputs": [{"id", "label"}, ...]}`; skip the entry whose id is empty.
