# Now playing

What Flash plays itself (on this computer with no window, on a paired device
that plays music, or on AirPlay speakers) can be shown and driven by any paired app, the same way
Flash's own page does. Every request carries the paired device's key in the
`X-Flash-Device` header.

## Reading it

Ask once when the app opens:

    POST /api/command  {"name": "music-now"}
    -> {"now": {...}, "shows": "all", "own_state": "playing"}
       ("now" is {} when nothing plays, or nothing is to be shown)

Then keep it current from the event stream, `GET /api/events`. Every change
(a new song, pause, play, seek, volume, moved somewhere else, stopped) comes
as one event:

    {"type": "now-playing", "now": {...}, "shows": "all", "own_state": "playing"}

`shows` is what the user lets a player show: `all` (every song), `own`
(only what Flash plays itself) or `off` (no player anywhere). It is applied
before `now` is sent, so an app that puts its player away on an empty `now`
follows it with nothing more to do; read `shows` to say why there is none.
`own_state` is `playing` or `paused` while Flash itself plays something,
shown or not, else empty: use it to keep a microphone from hearing the song,
or to answer "pause the music", when `now` is empty. A Flash from before
these fields sends neither, and shows every song.

`now` holds:

| Field | Meaning |
| --- | --- |
| `own` | true when Flash itself plays it; false when the song is another app's |
| `player`, `player_id` | the app playing it, a name to show ("Flash", a music app's, a browser's), and its bundle id on the Mac, empty for Flash or when it isn't known |
| `title`, `artist` | the song and who made it (`artist` may be empty) |
| `art` | an https address of its cover, or empty |
| `position`, `duration` | seconds in, and its length (0 when unknown or live) |
| `at` | when `position` was true, in seconds since 1970 |
| `paused` | true when paused; `held` true while Flash Bot is being spoken to |
| `starting` | true from the start until the first sound is heard: show it as loading, not playing |
| `volume` | 0 to 100 |
| `where` | a name to show: "this computer", the device's name, the speakers |
| `out`, `device` | `computer`, `device` (`device` is its id), `airplay`, or `app`: a music app on the Mac playing it itself (`app` names it) |
| `live` | a station with no start or end |
| `can_seek`, `has_next`, `has_previous` | which controls to offer |

Name `player` as what plays, never Flash for every song: `own` false is a
song somebody started in another app, which Flash only shows and drives.
With `out` `app`, that app plays it on the computer Flash runs on, so an app
on that same computer that already sees what plays there should leave it out
and show it once, as the computer reports it. A Flash from before these
fields sends neither: there, `out` `app` alone says it is another app's.

An empty `now` means nothing plays: put the player away.

When a song dies before its end, the event's `now` is empty and it carries `error`, why (the player's own words); Flash's page shows it, and the same words go to `~/.flash/player.log`.

While it plays and is not paused, show the time moving yourself:
`position + (now - at)`, held to `duration`. Flash sends a fresh event at
every change, so there is no need to ask over and over.

Music playing on a paired device is included: it plays what Flash sends it,
so Flash always knows where it is, and its own controls come back to Flash
as the same commands below.

On a Mac, when Flash's own player is idle, `now` is the song the Music or
Spotify app plays itself (`out` is `app`), so a player can show and drive
it too; the same controls below go to that app, and `move` with a device
sends the app's sound there. A change of song in the app comes as an event
within a few seconds.

When neither has a song, `now` is what any other app or browser tab plays,
as the Mac's own Now Playing shows it (`app` is `elsewhere`; it has no
volume and can't be moved). An ordinary video on a video site is left out:
it isn't music. The Mac doesn't say which site a tab is on, so Flash asks
the browser for its tabs, and macOS asks once whether it may (Privacy &
Security, Automation). A browser that can't be asked shows only what names
an album. Pause and play still reach a video left out, as the media keys do.

When a song plays to its end, Flash plays the next one in its mix in the
same place (`next`), the same one again (`loop`) or nothing (`stop`), as the
`music-after` setting says; the new song comes as one event, with no empty
`now` between. Each place keeps its own volume.

`"arg": "like"` keeps what plays in the user's liked songs, which a spoken
"play" then finds by its whole name or a short one.

## Turning the player off

    POST /api/command  {"name": "player-shows"}               reads it
    POST /api/command  {"name": "player-shows", "arg": "off"}  all, own or off

The answer is what `music-now` gives, and everyone who shows the player
hears the change as a `now-playing` event. What plays goes on playing, the
controls below still work, and a device that plays the music keeps its own
screen for it (`music-state`). Unless `shows` is `all`, Flash looks at what
other apps play only when the user asks it to pause, skip or name it. The
user finds it in Settings, Connectors, Music, and in the player's own menu.

## Driving it

    POST /api/command  {"name": "music-player", "arg": ACTION, ...}

| `arg` | Extra | Does |
| --- | --- | --- |
| `pause`, `resume`, `stop` | | as named |
| `previous` | | the start again; at the very start, the song before |
| `next` | | the next song in its YouTube mix, in the same place |
| `seek` | `"value": seconds` | jumps there |
| `volume` | `"value": 0-100` | send it once the slider settles |
| `move` | `"output": "computer"`, `"device:<id>"` or `"airplay:<name>"` | carries on there from the same spot |

The answer is `{"said": "...", "now": {...}}`, with `shows` and `own_state`. `said` is for a spoken or
written reply only: a player shows `now` and says nothing on success. A
failure comes back as an error with words to show.

Where it can play: `POST /api/command {"name": "music-outputs"}` gives
`{"outputs": [{"id", "label"}, ...]}`; skip the entry whose id is empty.

## Asked on a device that can't play

Asked to play a song on a paired device that doesn't play music (a phone,
a watch), with no place named and none set in Settings, Music, Flash plays
it on this computer, and says so, with the other places it can go. "Move it
to the kitchen" then carries on there.

## A device that plays

An extension whose device has `"plays_music": true` in its manifest makes
each of its paired devices a place music can go. Nothing else is built in.
It hears these signals, sent to the one device only:

| Signal | Data | Does |
| --- | --- | --- |
| `music` | `path`, `rate`, `title`, `artist`, `position`, `duration`, `next`, `seek`, `volume` | fetch `path` from Flash (16-bit mono PCM at `rate`) and play it |
| `music-stop` | | stop the sound (a pause sends this too) |
| `music-volume` | `volume` | 0 to 100 |
| `music-state` | `title`, `artist`, `position`, `duration`, `paused`, `volume`, `next`, `seek` | what to show; an empty `title` means it plays elsewhere now |

It drives the player with `music-player` as above, and once its sound is
heard it sends `{"name": "music", "arg": "heard", "value": seconds}` (how
long ago it started), so moving the song keeps the very spot. Spoken to
while it plays, `music` `hold` pauses it and `release` lets it go on.

## A device that sleeps

Every paired device whose extension says it plays music is a place to
play, awake or not. One that holds no event stream and hasn't asked for
anything in the last minute is listed as asleep (`"asleep": true` in
`music-outputs`, its label ending "(Asleep)"). Picking it plays on this
computer meanwhile (`now.waking` names the device) and asks it to wake:
the device takes the wake at its next `GET /api/wake` check, and one awake
after all hears an extension signal `wake`. Once it answers, the music
moves there. One that doesn't wake within five minutes is said
(`now-playing` with `error`), and the music stays where it is.

## The Mac's Now Playing

On a Mac, what Flash plays shows in Control Center and on the lock screen
(title, artist, cover, position), and the keyboard's play/pause, next and
previous keys work it, wherever it plays. A small helper does this
(flash/nowplaying.swift), built the first time something plays, with
Xcode's command line tools. Windows and Linux have no such helper yet.


## Voice mode while music plays

When Flash starts playing, voice mode on the page pauses, so the song isn't
heard as speech and Flash doesn't talk over it. Say "resume", or tap the
orb, to carry on, as after any pause. The voice page says "Paused while
music plays".

Every paired device hears where voice mode is, to show it on its screen:

```json
{"type": "voice-state", "state": "paused", "why": "music"}
```

`state` is one of setup, listening, hearing, thinking, speaking, paused,
asking or off; `why` is "music" when the music paused it, "muted" when
only their microphone is off, else empty. A page
sends it with `POST /api/voice/state` `{"state", "why"}`, only as it changes.
