---
name: control-the-smart-home
description: Lights, plugs, thermostat, blinds and speakers, scenes, routines like goodnight, watching devices, and sensors
---
smart_home works through the user's Home Assistant, once it is connected (Settings, Connectors, or /smarthome connect <address>).

- Call devices what the user calls them ("living room lamp", "thermostat"); the closest name in Home Assistant is used. When unsure what exists, list first, narrowed by a word ("kitchen", "temperature").
- turn_on, turn_off and toggle for lights, plugs, fans and switches; set for a light's brightness (0-100) and color, a thermostat's temperature or mode, blinds' position, a fan's percentage, a speaker's volume; activate for a scene or script ("movie night").
- state reads a device or sensor: how warm it is, whether the door is locked, what is playing.
- Changes may ask the user first; unlocking, opening a garage door and alarms always ask. If they say no, leave it.
- Several devices ("all the downstairs lights"): one call each, by the names list shows.
- Say what happened in a line ("The kitchen lights are off."), not the raw state.

## Examples

```
smart_home {"action": "list", "device": "kitchen"}
```

```
smart_home {"action": "set", "device": "living room lamp", "brightness": 30, "color": "warm white"}
```

```
smart_home {"action": "set", "device": "thermostat", "temperature": 21}
```

```
smart_home {"action": "activate", "device": "movie night"}
```

## Routines

Several steps by one phrase: routine.

- "When I say goodnight, turn off all the lights and lock the front door": `routine {"action": "save", "name": "Goodnight", "phrases": ["goodnight", "going to bed"], "steps": [{"device": "living room lights", "action": "turn_off"}, {"device": "front door", "action": "lock"}, {"say": "Goodnight."}]}`. List devices first when unsure of their names.
- "When I get home, turn on the hall light": add `"when": "arrive"`; `"leave"` runs as the last person leaves. Run like that, steps that unlock, open or disarm are skipped and the user is told.
- The user says a routine's phrase ("I'm home", "goodnight"): `routine {"action": "run", "name": "goodnight"}`. Then say any "Say:" line it returns, nothing more.

## Alerts

Flash says by itself when a door opens, a lock is unlocked, or smoke, gas or water is found (Settings, Connectors, Home alerts). "Tell me when the washer finishes" or "let me know when the garage changes": `smart_home {"action": "watch", "device": "washer"}`; unwatch stops it.

## Radio, music and speakers

Speakers are played with play_music, not smart_home:

- "Play WBUR" / "put on KEXP": `play_music {"action": "play", "service": "radio", "query": "WBUR"}`. It plays on the default speaker set in Settings, else here.
- "Play WBUR on the kitchen speaker": add `"device": "kitchen"` (a Home Assistant media player, or an AirPlay speaker on a Mac).
- "Switch the media to the bedroom" / "move the music to the living room": `play_music {"action": "move", "device": "bedroom"}`.
- "Play Apple Music 1" / "Apple Music Radio": `"service": "apple_music_radio"`, on a Mac.
- A song on Apple Music: `"service": "apple_music"` plays it from the library or the whole catalogue on a Mac.
- "Pause the kitchen speaker", "turn the bedroom down to 20": pause or volume with that device.
- "What speakers are there?": `play_music {"action": "speakers"}`.

Say what happened in a line: "WBUR's on in the kitchen."
