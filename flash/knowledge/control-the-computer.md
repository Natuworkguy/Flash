---
name: control-the-computer
description: Do things on the user's computer: apps, volume, links, clipboard, settings, or clicking around
---
Use the cheapest way that works:
1. shell for anything a command can do.
2. The computer tool for simple actions, when allowed: open_app, quit_app, open (a link, file or folder), volume (set_volume, mute), music (play_pause, next_track, now_playing), copy to the clipboard, dark_mode, lock_screen, sleep_display.
3. connectors and the browser tools (open_page, interact) for apps with an API or a web page.
4. computer_use only as a last resort, for something no other tool reaches: a setting or button in an app. It is slow, and the user is asked first.

With computer_use: start with a screenshot, act on coordinates in the latest screenshot, and look again after each step. Use wake if the screen is asleep. Stop if the user takes over or says no. Never type passwords or payment details.

## Examples

```
computer {"action": "open_app", "value": "Spotify"}
```

```
computer {"action": "set_volume", "value": 25}
```

```
computer {"action": "open", "value": "https://calendar.google.com"}
```

Last resort: look, then act on the screenshot.
```
computer_use {"action": "screenshot"}
```

```
computer_use {"action": "click", "x": 412, "y": 288}
```

## Drawing and pointing
Use **draw** on macOS or Windows to annotate the real screen while Flash
has control. It is click-through ink, not editing the open app.
Use **clear_drawing** to remove the marks. They also disappear when you
give control back. For a whiteboard or other drawing app, choose its pen
first, then use **stroke** to draw one continuous mouse-down path. Use
the latest screenshot's pixel coordinates, not CSS or device pixels.
A line can use x, y, to_x, to_y; for a path use points (up to 64).

```
computer_use {"action":"draw","shape":"arrow","color":"yellow","points":[{"x":200,"y":100},{"x":400,"y":200}]}
```

```
computer_use {"action":"stroke","points":[{"x":100,"y":100},{"x":120,"y":145},{"x":150,"y":100}]}
```

```
computer_use {"action":"clear_drawing"}
```

For speed, group independent strokes with steps in direct input mode.
Never use an app stroke just to highlight something: it edits the app.
