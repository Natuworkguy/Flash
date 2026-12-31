# Extensions

An extension adds to Flash without changing Flash. It can bring:

- **Slash commands** that send a prompt to the model, or run a program.
- **Tools** the model can call, answered by a program.
- **System prompt text** sent on every turn.
- **Guides for the knowledge base**: how to do things with the extension,
  read by the model only when a task needs them.
- **Backgrounds** for `/background`.
- **Model providers**: models from somewhere other than Ollama, such as
  another local server or a hosted API.

## Installing

From the shell:

```bash
flash install github@owner/repo
flash install github@owner/repo#dev   # another branch
flash install git@https://gitlab.com/owner/repo.git
flash update <name>                    # pull it again; every one with no name
flash list
flash remove <name>
```

Add `-y` to answer yes to every question, for scripts and setup.

Or from inside a session:

```text
/extension install github@owner/repo
/extension update <name>
/extension                      # list what is installed
/extension remove <name>
```

`github@owner/repo#branch` installs from that branch instead of the
default one, and updating it later pulls the same branch.

`git@` takes any repository git can clone: `git@https://host/x.git`,
`git@ssh://host/x.git`, or `git@github.com:owner/repo.git` as a host
shows it to copy, each with `#branch` if you want one.

`path@/some/folder` installs from a folder on disk instead of GitHub,
which is how you try out an extension while you are writing it.

`path@/some/file.bundle` installs from a git bundle, the single file
`git bundle create` makes, which is handy for an extension passed
around without a repository to clone. Any path with `.bundle` in its
file name is taken as one, and Flash says so before you confirm. It
installs the branch the bundle's `HEAD` points at, or else `main`,
`master`, or the first branch it holds. To make one:

```bash
git bundle create my-extension.bundle main
```

To update, install a newer bundle the same way.

Before anything is installed, Flash shows what the extension adds and
asks you to confirm. Installed extensions live in
`~/.flash/extensions/<name>`. To update one, use `flash update <name>`
or its Update button on the Extensions page, or install it again. The
copy you have is never deleted first: the new one is put beside it and
swapped in, and if anything goes wrong on the way the old one stays. If an extension's commands or tools clash with a
built-in, or with another installed extension, the install is refused.

Extensions run programs on your machine as you. Only install extensions
you trust.

## The store

The Extensions page has a Store tab: extensions listed by catalogs, drawn
as cards with an icon, a line on each, and a page of their own with
pictures, the extension's own words and what it adds (read from its
`flash-extension.json` before anything is fetched). Get fetches it and
shows it to you exactly as Install does; nothing goes in until you say
so. In the terminal, `/extension store [words]` lists the store and
`/extension get <name>` installs a listed extension by its name.

A catalog only points the way. Every extension still installs from its
own source, and any `github@` or `git@` address installs whether a
catalog lists it or not.

### The Approved list

The first shelf in the store is Approved: extensions looked over and
approved by XN Software. Its catalog is `catalog.json` in its own
repository, `flash-catalog`, read from its main branch, so a change there
reaches everyone without a new Flash. Its icons sit beside it.

Flash reads it only over HTTPS, from that one GitHub address, with the
certificate checked, and follows no redirect to another host or to plain
HTTP. The last list it read is kept on this computer (`~/.flash/store/`);
with none, Flash uses the copy that came with it. Another catalog can't
list an extension under a name the Approved list already uses.

An entry marked `"official": true` there is made by XN Software and
carries the Official tag, in the store and in the Installed list. It
installs from its own branch and updates as that moves.

An entry without it is a community extension that XN Software approved.
It is shown as Community, and it has to name the `"commit"` that was
looked over (the full 40 character id). Get installs exactly that commit
(`github@owner/repo#<commit>`), and updates keep it there, so what you
run is what was approved. A community entry with no commit isn't listed.
To approve a newer version, the catalog's commit is changed.

No other catalog can give the Official tag, or approval, by saying so,
and a listing in another catalog that takes an approved extension's name
from another repository is left out.

### Newer versions

Flash looks at each installed extension a minute or so after it opens,
then every hour, for a newer `version` in its manifest where it came from
(read from the repository without fetching it where it can be). One with
a newer version gets a dot by its name, on the Installed tab and on
Extensions in the sidebar, and its Update button says which version. With
Settings, Extensions, "Update extensions by themselves" on, those, and
only those, are updated. So raise `version` when you publish a change:
one that keeps its version is only fetched when someone presses Update.
An update that asks for more than before still waits for a yes.

### Adding catalogs

Anyone can publish a catalog. Add one in the Store tab (Catalogs, Add a
catalog), in `/settings` under Extensions, or with
`/extension store add <address>`. The address is either:

- an `https://` address of a catalog file, or
- `github@owner/repo[#branch]`, read from `flash-catalog.json` at the top
  of that repository.

Added catalogs are kept in `FLASH_CATALOGS` (comma separated, up to 12)
and shown beside the official one.

### The catalog file

```json
{
  "name": "My extensions",
  "about": "A line on what this catalog lists.",
  "extensions": [
    {
      "name": "weather",
      "title": "Weather",
      "source": "github@owner/flash-weather",
      "blurb": "The forecast in a chat.",
      "about": "A paragraph or two for its page.",
      "category": "Daily",
      "by": "owner",
      "icon": "weather.png",
      "screenshots": ["chat.png", "settings.png"]
    }
  ]
}
```

`icon` here is the catalog's picture for the card. An extension can bring
its own instead with `"icon"` in its `flash-extension.json`, which the
store uses when it can read it.

`name` and `source` are needed; the source is a `github@` or `git@`
address (never a folder). Pictures are `https://` addresses or paths
beside the catalog file (png, jpg, gif, webp or svg), up to 8 screenshots.
A catalog file is read up to 512 KB, and kept for ten minutes; Refresh
reads it again.

## Writing one

An extension is a folder, usually a GitHub repository, with a
`flash-extension.json` at the top:

```json
{
  "name": "weather",
  "description": "Weather lookups",
  "version": "0.1.0",
  "prompt": "prompt.md",
  "commands": [
    {
      "name": "forecast",
      "description": "ask for a forecast",
      "prompt": "commands/forecast.md"
    },
    {
      "name": "radar",
      "description": "open the radar map",
      "run": ["./scripts/radar.sh"]
    }
  ],
  "tools": [
    {
      "name": "get_weather",
      "description": "Current weather for a city.",
      "parameters": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"]
      },
      "run": ["python", "./tools/weather.py"]
    }
  ],
  "backgrounds": "scenes",
  "themes": "themes.json",
  "loaders": [
    {"name": "rain", "label": "Rain", "interval": 0.12,
     "frames": ["╷  ", " ╷ ", "  ╷"], "ascii": [".  ", " . ", "  ."]}
  ]
}
```

Only `name` is required, plus at least one command, tool, prompt,
backgrounds folder, provider, theme, loader, events, voice, or ui. Every path is relative to the extension's folder
and cannot point outside it.

| Field | Meaning |
| --- | --- |
| `name` | Lowercase letters, digits, `-` and `_`. It is also the install folder's name. |
| `description`, `version` | Shown when installing and in `/extension`. A higher `version` is what tells Flash there is an update (see Newer versions). |
| `prompt` | A text file added to the system prompt on every turn, up to 8000 characters. Keep it short: local models have small context windows. |
| `commands` | Slash commands. See below. |
| `tools` | Tools the model can call. See below. |
| `backgrounds` | A folder of `.scene` files, added to `/background`. |
| `services` | Programs that run while Flash's web page is open. See Services. |
| `providers` | Model providers. See below. |
| `themes` | Colour themes for the web UI. See below. |
| `loaders` | Loading animations for the terminal and the web UI. See below. |
| `events` | A program told when a turn starts, plans, waits on you, and ends. See below. |
| `voice` | A program in the middle of voice mode: told what is said both ways, and able to change it. See below. |
| `settings` | Choices the user makes for the extension, in its own settings panel. See below. |
| `ui` | What it changes of the web page and the terminal: its own stylesheet and script, panels, buttons, a status line, the greeting, the banner. See below. |
| `device` | A device it brings (a watch, a robot, a TV), on Flash's Devices page. See Devices. |
| `jingles` | Sounds an alarm or timer can play, picked in Settings beside Flash's own. See Jingles. |
| `icon` | A picture of the extension (png, jpg, webp or svg, up to 500 KB, inside the extension), shown in the store and the Installed list. |
| `network` | `true` opens Flash's web UI to your network whenever Flash starts, as `--lan` does: for an extension that pairs a device, such as a watch, that reaches Flash there. The install preview says so. |

### Commands

Each command has a `name` (typed as `/name`), an optional
`description` for the completion menu and `/help`, and exactly one
of:

- `"prompt": "file.md"` sends the file's text to the model as if you
  typed it. `$ARGUMENTS` is replaced with whatever follows the command,
  so `/forecast Paris` fills in `Paris`. If the file has no
  `$ARGUMENTS`, the arguments are added on a line of their own at the
  end.
- `"run": [...]` runs a program, with the words typed after the command
  added as arguments. Its output streams to the terminal. The model sees
  it on your next message, the same as a `!` command.

### Tools

Each tool has a `name`, a `description` for the model, a JSON-schema
`parameters` object (by default, no parameters), and a `run` program.
The program gets the model's arguments as a JSON object on stdin.
Whatever it prints to stdout goes back to the model. A non-zero exit
reports the exit code and stderr instead.

To show the model a picture (what a device's camera sees), print JSON:
`{"text": "What it sees.", "images": ["<base64 JPEG or PNG>"]}`; up to
four pictures go to the model as a built-in tool's do, the text with
them.

A tool can use Flash's own API: `FLASH_WEB_URL` is where it is, and
`FLASH_WEB_TOKEN` goes in the `X-Flash-Token` header. A device's
extension uses it to find its device among the paired ones (`browsers`)
and to signal it (`extension-signal`).

Set `"confirm": true` on a tool that changes things. Flash then asks
before each call, unless autonomous mode (`/auto`) is on.

Set `"permission": true` on a tool that needs the user's permission
every time: Flash asks before each call in Auto too, and only UltraAuto
runs it unasked. `"permission": "always"` asks even in UltraAuto. The
user can change either for each tool in the extension's Settings, and
give a tool that has neither its own permission.

Extension tools are available to the main conversation only, not to
sub-agents. A tool named after a built-in tool is ignored.

### Running programs

`run` is a list of arguments, not a shell command line, so it works the
same on every platform and needs no quoting.

- An argument that starts with `./` refers to a file in the extension's
  folder.
- `python` or `python3` as the program means the Python that Flash runs
  on, so Python scripts work on Windows too. Only the standard library
  is available.
- Programs run in your current working directory, with
  `FLASH_EXTENSION_DIR` set to the extension's folder, and its
  [settings](#settings) in `FLASH_SETTINGS`, and Flash's own process id
  in `FLASH_PID`, for something that should end with Flash (a live activity
  in another app, say). A tool called in a web
  chat, and a button pressed in one, also get `FLASH_CHAT`, that chat's
  id, to keep something of their own per chat (an editor can give each chat
  a window of its own and sends that chat's work to it).
- What it prints is read as UTF-8, and what it is given is written so. A
  Python program needs nothing for that: Flash sets `PYTHONIOENCODING`. One in
  another language should say UTF-8 itself on Windows, where the system's own
  encoding is another.
- A tool also gets how its turn was asked for: `FLASH_TURN_FROM` is
  `robot`, `voice`, `typed`, or empty for a turn nobody asked for (a
  spark, a schedule), and a turn asked on a paired device has its id in
  `FLASH_TURN_DEVICE`, its name in `FLASH_TURN_DEVICE_NAME` and its kind
  (`tv`, `watch`, `robot`) in `FLASH_TURN_DEVICE_KIND`, so a tool can act
  on the device that was spoken to (the TV's remote turns down that TV).
- On a Flash shared by a team, a tool also gets whose turn it is:
  `FLASH_TURN_ROLE` is `owner`, `admin`, `member`, or `visitor` for a
  voice Flash couldn't place, with their id in `FLASH_TURN_PERSON` and
  their name in `FLASH_TURN_PERSON_NAME`. Flash runs a tool for someone
  other than the owner only once the owner lets them use the extension
  (Settings > People). A tool that reaches what is one person's (files, an
  account, a camera) should still go by the role, and refuse what is the
  owner's. On such a turn `FLASH_WEB_TOKEN` is that person's: it can do
  what they can on the page, signal the extension's own device, and
  nothing more. For someone Flash only heard, it reaches the extension's
  own device alone. With no team the role is always `owner`.
- `timeout` sets a limit in seconds (default 30, maximum 600).

A tool in Python:

```python
import json
import sys

args = json.load(sys.stdin)
print(f"It is sunny in {args['city']}.")
```

### Settings

An extension can have settings of its own. List them in `settings`, and
the Extensions page gives it a Settings button that opens its panel,
each saved as it changes; in the terminal, `/extension settings <name>`
lists them and `/extension set <name> <setting> <value>` changes one.

```json
"settings": [
  {"id": "banners", "label": "Banners", "type": "switch",
   "default": true, "help": "A banner when Flash finishes."},
  {"id": "color", "label": "Colour", "type": "text", "default": "d97757"},
  {"id": "every", "label": "Check every", "type": "number",
   "default": 5, "min": 1, "max": 60},
  {"id": "size", "label": "Size", "type": "select",
   "options": ["small", "large"], "default": "small"},
  {"id": "api_key", "label": "API key", "secret": true,
   "help": "Overrides WEATHER_API_KEY."},
  {"id": "login", "label": "Sign in", "type": "button", "button": "Log in",
   "run": ["python", "./login.py"], "timeout": 600}
]
```

| Field | Meaning |
| --- | --- |
| `id` | Required: lowercase letters, digits and `_`, starting with a letter. |
| `label` | Its name in the panel. The id if left out. |
| `type` | `switch`, `text` (the default), `number`, `select` or `button`. |
| `default` | What it is until the user changes it: off, empty, 0, or a select's first option if left out. |
| `help` | A line under its name. |
| `options` | A select's choices. |
| `min`, `max` | A number's bounds. |
| `button`, `run`, `timeout` | A button's words, the program it runs, and how long it may take (default and maximum 600 seconds). |
| `secret` | `true` for a text setting that is a secret, such as an API key. It shows as bullets in the panel, with a Clear button, and is never sent back to the page or printed in the terminal, only whether it is set. Its file can only be read by you. |

For account selectors whose choices come from a locally installed tool or
saved profiles, add `"choices_run": ["python", "./list_accounts.py"]` to a
visible, non-secret **text** setting. The program prints a JSON array such
as `[{"value":"","label":"Default account"},{"value":"work","label":"Work"}]`.
Flash reads it when the settings panel opens and refreshes it after a
setting change or a button finishes. Only emit display metadata, never
credentials. Set `"choices_custom": true` to allow typing another profile
name; existing Flash versions still show a normal text field. If a saved
account disappears, Flash does not select another one. The provider must
validate selected credentials before use.

A button holds no value. Pressing it runs its program in the background,
handed the other settings as usual, and the panel shows what it prints
as it goes; `/extension press <name> <id>` runs it in the terminal
instead, where it can ask questions. It is for a step you start
yourself, such as signing in.

While it runs, Cancel stands beside it (Ctrl+C in the terminal): the
program and everything it started are ended, what it printed goes, and the
button can be pressed again. So a sign-in should keep nothing until it is
finished, and start afresh each time. A mail provider's sign-in is cancelled
the same way.

A web link the program prints (a sign-in page) shows under the button as
a box of its own: the whole link as text that can be selected, with
**Open in browser** and **Copy link**. Print the link before trying to
open the browser, so it is there either way. When the press came from
the panel and the browser has not come forward a moment after the link
is printed, the panel opens it itself (Flash.app hands it to the
system's default browser). A link that sends the browser back to
`127.0.0.1` or `localhost` only works on the computer Flash runs on, and
the panel says so when it is opened from another. The program's own
`open`, `xdg-open`, `webbrowser` or `BROWSER` reach the default browser:
Flash hands its programs no `BROWSER` that opens nothing.

Any text setting can also be one of the secrets Flash keeps (`/secret`):
pick it from the "Use a secret" menu beside the box, or set it to
`{{secret:NAME}}`. The panel shows the secret's name on a chip, and the
extension's programs are handed the secret itself.

Every program the extension runs is handed them: all of them as a JSON
object in `FLASH_SETTINGS`, and each one in `FLASH_SETTING_<ID>` (the id
in capitals), `1` or `0` for a switch. They are kept in
`~/.flash/extension-settings`, so updating the extension keeps them;
removing it drops them. As many settings as it needs.

A changed setting is said at once to everything listening on the event
stream, as `{"type": "extension-setting", "name", "id", "value"}`, so a
device showing it (a robot's eye colour) changes as it is picked.

**Signals.** An extension's page and a device paired with Flash can say
things to each other that are not settings: "sleep now", "here is how I
am". `Flash.request("extension-signal", "<extension>", {signal, data})`
(or the same through `/api/command`, from a device) puts
`{"type": "extension-signal", "name", "signal", "data"}` on the event
stream, kept nowhere. `signal` is a short name, `data` an object of up
to 4,000 characters.

**A speaker.** An extension with a device that can talk (a desk robot)
can have voice mode speak through it instead of this computer:

```json
"settings": [{"id": "voice_out", "label": "Voice mode speaks through the robot", "type": "switch"}],
"speaker": {"setting": "voice_out", "label": "Flash Bot"}
```

While that switch is on, voice mode in the web page hands each line to
the device as the signal `say` (`{"text", "id"}`) instead of playing it,
and waits for the device's `said` (`{"id"}`) before the next; a line it
never hears back about is given up on after as long as it could take to
say. Cut short (talked over, "stop voice"), it signals `hush`.

### Devices

An extension that brings a device says so, and Flash's **Devices** page
(in the sidebar) gives it a section of its own: how to connect a new one,
a pairing code just for it, and the ones paired, each to rename or remove.
Its first panel, if it has one, opens from that section ("Open its page"),
so its panels start hidden in the sidebar; Customize sidebar shows them.
The Devices command (`devices`) names them for any screen: each group's
`pages` lists them with their addresses (`/x/<extension>/<id>`), so the
phone app opens them the same way.

```json
"device": {
  "label": "TV",
  "icon": "monitor",
  "matches": ["GoogleTV", "AndroidTV"],
  "connect": ["Open Flash on the TV.", "Type Flash's address and the code shown here."],
  "app": "https://example.com/get-the-app"
}
```

| Field | Meaning |
| --- | --- |
| `label` | What the device is called on the page. The extension's name if left out. |
| `icon` | One of the page's icon names. |
| `matches` | Words in what its devices say they are (the end of their `FlashDevice/1.0 ...` User-Agent), to know ones paired before codes were each extension's own. |
| `connect` | Up to 8 steps, each up to 300 characters. |
| `app` | Where to get the device's app, a web address. |
| `pair_link` | For an app on this computer that pairs itself: its own link, with `{address}` and `{code}` filled in, like `myapp://pair?address={address}&code={code}`. Flash opens it, in the background, when it starts and when the extension is installed, while none of its devices is paired; the app trades the code at `/api/pair` as any device does. Such a device has no section on the Devices page, nothing to set up there; once paired it is listed with the others (under Apps when `kind` is `app`). Its own scheme only, never http, https, file or javascript. |
| `kind` | `device` (the default) or `app`: what its paired ones are. An app is software, on this computer or another, not a device of its own: the Devices page lists it under **Apps**, with an app's icon, apart from the devices. A program can also say so itself as it pairs, by sending `"kind": "app"` with its code at `/api/pair`, so it shows as an app even with no extension that owns it. |
| `prompt` | What the model is told with each message said or typed on one of its devices, up to 2000 characters: "this TV is the one they are talking to; turn it down with tv_remote". |
| `usb_setup` | `true` when one plugged into this computer can be given the Wi-Fi and signed in from the Devices page (Set up over USB). The extension hears signal `usb-setup` with `{"key": ...}`; its helper, with Flash's own token, runs command `device-setup` `take` (key) once for `wifi`, `password`, `server` and `code`, writes them to the device, and says how it went with `device-setup` `report` (key, `state` working, done or failed, `line`). The password is never in an event. |
| `plays_music` | `true` when its devices play music: each paired one is a place Flash's own player can send songs, beside this computer and AirPlay speakers, and it hears the signals in [Now playing](NOW_PLAYING.md#a-device-that-plays). |

A message from a paired device is told to the model as asked on it ("Said
out loud to Flash on the TV"), with the extension's `prompt`, when it has
one. The device can also send what was on its screen as it was spoken
to, with the message (`/api/send`):

```json
"screen": {
  "app": "the app in front",
  "playing": {"title": "", "subtitle": "", "description": "", "app": "",
              "state": "playing", "position": 2460, "duration": 7800},
  "text": "the words on the screen, a line each",
  "picture": "<base64 JPEG or PNG, up to 600 KB>",
  "dark": false,
  "missing": ["what it couldn't see this time, and why"]
}
```

Every part is optional, and kept small since it goes with every message
asked on the device: the words are cut at 800 characters and a
description at 400. The model is told it with that one message, as
what the device showed and never as the user's words; the picture goes
with it only for a model that can see pictures, and is gone from the
messages before by the next one, so a long chat on a TV doesn't carry
every screen it ever showed.

Each extension's code is its own: a device that pairs with the TV's code
is the TV extension's, whatever it says it is. From the extension's page,
`Flash.request("device-pair", "<extension>")` makes that code too, and
`{"cancel": true}` as the body stops it. A device that pairs is announced
on the event stream as `{"type": "paired", "name", "extension"}`.

### Themes

A theme is a set of the web UI's colours for dark mode, light mode, or
both. It shows in Settings, under Colors, beside the built-in palettes,
with the extension's name on it:

```json
"themes": [
  {
    "name": "nord",
    "label": "Nord",
    "dark": {"bg": "#2e3440", "sidebar": "#272c36", "surface": "#3b4252",
             "text": "#eceff4", "accent": "#88c0d0"},
    "light": {"bg": "#eceff4", "surface": "#ffffff", "accent": "#5e81ac"}
  }
]
```

`name` is lowercase letters, digits and `-`. A mode may set any of
`bg`, `sidebar`, `surface`, `text`, `text-2`, `text-3`, `accent`,
`accent-text`, `border`, `border-strong`, `hover`, `pressed`, `code-bg`,
`add`, `del`, `warn`, `working`, `invert-bg` and `invert-text`, each to a
colour (`#hex`, `rgb()`, `rgba()`, `hsl()` or `hsla()`). Anything left
out keeps Flash's own. `"themes"` can also name a JSON file holding the
list.

### Loaders

A loader is the animation beside "Thinking" while Flash works. Each is
a list of text frames, shown one after another every `interval`
seconds (0.04 to 1), in the terminal and in the browser alike. Pick one
in Settings, under Loading animation, or with `/loader <name>`.

```json
"loaders": [
  {"name": "rain", "label": "Rain", "description": "Drops falling",
   "interval": 0.12, "frames": ["╷  ", " ╷ ", "  ╷"],
   "ascii": [".  ", " . ", "  ."]}
]
```

Up to 60 frames of up to 12 characters each. `ascii` is what a
terminal that can't show the frames' characters draws instead. Left
out, every non-ASCII character becomes `*`. A name a built-in loader
already has is skipped. `"loaders"` can also name a JSON file holding
the list.

#### Timers and alarms on a device

A paired device's event stream has `{"type": "clock", "ringing": [...]}`
each time Flash's timers or alarms change: what rings now, soonest first,
each `{"id", "title", "kind"}` (`kind` is `timer` or `alarm`). A device
rings while the list has something, and goes quiet when it is empty, so
stopping it on any device, the phone, the watch or the computer stops it
on all of them. To stop or snooze one from the device:

```json
POST /api/command {"name": "clock-act", "arg": "stop", "id": "t1a2b3c"}
POST /api/command {"name": "clock-act", "arg": "snooze", "id": "t1a2b3c", "minutes": 9}
```

`{"name": "clock"}` gives the whole list, with how long each has left.

### Events

An extension can follow the turn you are waiting on, to tell you about
it somewhere else: a phone, a watch, a chat. Flash runs its program once
for each milestone, with the event as JSON on stdin:

```json
"events": {"run": ["python", "./events.py"],
           "on": ["turn-start", "plan", "ask", "turn-end", "mention", "case"],
           "timeout": 30}
```

`on` defaults to all of them; a name this Flash does not know yet is
left out, so an extension made for a newer Flash still installs. Every event carries `event`, `turn` (an id
shared by one turn's events), `source` (`terminal` or `web`), `chat`,
`title`, `request` (what was asked) and `at` (a Unix time). Then:

| Event | Also carries |
| --- | --- |
| `turn-start` | nothing more |
| `plan` | `steps` (each `{"text", "status"}`), `done`, `total`, and `change`: `set` for a new checklist, `done` with the step's `index` when one is ticked |
| `ask` | `question`: what the turn is waiting on your yes or no for |
| `turn-end` | `ok`, `summary` (the reply's first line), `error` (why not, if not ok) and `seconds` |
| `mention` | a spark wrote `@user`, in its report or in its team's chat, whenever that is: `spark` (its id), `name`, `handle`, `colour`, `where` (`report` or `team`), `team` and `text` (the words around it). It is no turn's, so it carries only `event` and `at` besides. |
| `case` | the case of the user's headphones, as Flash's own app on their Mac sees it, once they turn that on: `did` is `open`, `away` (closed with both earbuds in it) or `snap` (shut and opened again at once), and `both` and `battery` where it says them. It is no turn's either. |

A quiet turn's events all carry `"quiet": true` too: a turn you watch
happen as it goes, like Flash's move in a game on a board in the chat.
Nothing needs to say it began or finished, so a program that shows
turns can leave it out (a question it waits on, or an error, may still
be worth showing). Progress emails leave quiet turns out.

Only the turn you are waiting on is followed: a sub-agent's or a spark's
work is not. Events go out one at a time, in order, on a thread of their
own, so a slow program never holds a turn up; one too slow to keep up
misses events rather than queueing them forever, though never a
`turn-start` or a `turn-end`. A program run on
Flash's own Python (`"python"`) can `import flash` and use what Flash
has, such as `flash.mail` and the email account set up with `/email`.

### Services

A program that runs for as long as Flash's web page is open: one that
watches something, or answers a device as it goes, rather than running
once when asked.

```json
"services": {"name": "eyes", "run": ["python", "./eyes.py"]}
```

`services` is one of these or a list of them. Flash starts each with its
web page, starts it again if it stops (waiting a little longer each time
it keeps stopping), starts it anew when the extension is installed,
updated or removed, and stops it when Flash stops or restarts. It gets
what a tool gets: its settings, `FLASH_WEB_URL` and `FLASH_WEB_TOKEN` to
use Flash's API, and Flash's own Python as `python`. What it prints goes
to `logs/<extension>-<service>.log` in Flash's folder.

### Voice

An extension can sit in the middle of voice mode in the web UI, from
"Hey Flash" (Settings, Voice) or the voice button: told of each moment
of the conversation, to show it somewhere else, and able to change what
is said both ways, or answer for Flash. Flash runs its program once for
each moment, with the moment as JSON on stdin:

```json
"voice": {"run": ["python", "./voice.py"],
          "on": ["wake", "start", "state", "words", "heard", "reply", "end"],
          "timeout": 5}
```

`on` defaults to all seven, and `timeout` to 5 seconds, 30 at most.
Every moment carries `event`, `conversation` (an id shared by one
conversation's moments), `source` and `at` (a Unix time). `source` is
`web` for voice mode in the page, and `server` for a conversation Flash
held on the microphone of the computer it runs on, after "Hey Flash"
with no page open.

Three are the extension's to decide. Flash waits for the program and
reads what it prints as a JSON object; printing nothing changes nothing:

| Moment | Carries | It may print |
| --- | --- | --- |
| `wake` | nothing more: "Hey Flash" was just heard | `{"ignore": true}` to keep voice mode off |
| `heard` | `text`: what was said | `{"text": ...}` to ask Flash that instead, `{"reply": ...}` to answer it, read aloud, without asking Flash, or `{"end": true}` to end voice mode |
| `reply` | `text`: what Flash is about to say, a sentence or so at a time, as it will be read out | `{"text": ...}` to read that out instead |

Whoever is talking waits for these, so a program that only shows the
conversation says `"follows": true` beside `on`. It is then told of
`heard` and `reply` like the moments below, in the background, and never
waited for. A `reply` it is told of grows: `text` is all of it so far,
and `final` is true once that is the whole.

The other four it is only told of, in order, from a thread of their own,
so a slow program never holds the conversation up:

| Moment | Carries |
| --- | --- |
| `start` | `how`: `wake` or `button` |
| `state` | `state`: `listening`, `hearing`, `thinking`, `speaking`, `paused` or `asking` |
| `words` | `text`: what is being said, as it is said; `final`: true once it is what the listening model heard, in place of the live words |
| `end` | nothing more |

A conversation still going is told its `state` again every 30 seconds,
the same state as before, so a program showing it (a live activity in
another app) can tell it from one left behind. A page closed mid-conversation
ends it on the way out, and one that goes quiet for 90 seconds is ended
for it, so `end` always comes. `start` and `end` are never dropped,
however slow the program is.

With several extensions installed, each is asked in turn, seeing the
text as the one before left it; once one answers a `heard`, the rest
are not asked. A program that fails, or takes longer than its timeout,
changes nothing. Only conversations with Flash itself go through: voice
mode in a team's chat does not.

When Flash knows voices (Settings, Voice, Who's talking), `heard` also
carries `speaker`: `owner`, the name of someone Flash knows, `guest` for
a voice it doesn't know, or `unsure`.

### Who's talking

Flash's voice recognition is open to extensions, so a robot, a doorbell
or a room microphone can tell who is speaking. Recordings are 16 kHz mono
16-bit PCM, sent as base64. Calls go to `FLASH_WEB_URL` with
`FLASH_WEB_TOKEN` in the `X-Flash-Token` header, all `POST` with JSON:

| Path | Send | Get back |
| --- | --- | --- |
| `/api/voice/identify` | `data`: a recording | `verdict` (`who`, `id`, `owner`, `trusted`, `sure`), and `speaker` |
| `/api/voice/people` | nothing | `people`: `id`, `name`, `owner`, `trusted`, `lines` |
| `/api/voice/enroll` | `name` and `clips` (three or more recordings), or `person` and `clips` to add lines | `person` |
| `/api/voice/hint` | `names` in view, `owner: true` when the owner is, `seconds` (30 at most) | `in_view`: the names Flash knows |

A device that talks with Flash itself, with its own microphone, has these
too, sent the same way:

| Path | Send | Get back |
| --- | --- | --- |
| `/api/voice/live` | `data`: the sound since the last piece, `id` (the turn), `end`, and `settle: true` at a pause | `text` so far; at a pause also `whole`, all of it heard, `settled`, how many bytes that was, and `wait`, how long the pause has to get to end the turn, as a part of the usual one |
| `/api/voice/hear` | `data`: the whole turn, or `settled` as it was given, and the `id` | `text`; `again: true` when only the whole turn will do |
| `/api/voice/also` | `chat` and `text`: said while its turn runs, with `go_on: true` when it began within two seconds of the turn and nothing of the answer has been said | `did`: `answer` (with `say`, to read out), `steer`, `queued`, `stopped`, `idle`, or `went-on`: Flash has begun again, on both parts together (`text`) |
| `/api/voice/ready` | `chat` and `project`, as voice mode opens and every four minutes; or only `muted: true`, every few seconds while its microphone is turned off | nothing: what it uses is kept ready, or "Hey Flash" kept from listening meanwhile |
| `/api/voice/timed` | `chat`, `where`, and in milliseconds `total`, from the last word to the first of the answer, and its parts `quiet`, `hear`, `send`, `line` and `speech` | the turn, as Reply times shows it |
| `/api/voice/words` | `id` (the sentence), `text` so far, `chat`, `board` (its whiteboard is up), `quiet` (seconds since the last word), `final` | `live`: the `chat` Flash is drawing in already, so the sentence isn't sent again |
| `/api/voice/interpret` | `text`, the two languages `a` and `b`, `from` | `text` in the other language, `from`, `to` |

`who` is a name, `guest` or `unsure` (`why: "short"` when too little was
said); `verdict` is `null` until the owner has taught Flash their voice.
`speaker` is a token: send it with the turn, as `voice_note:
{"speaker": ...}` with `voice: true` on `/api/send`, and Flash answers
as it would that person, a guest's answers for a guest.
With knowing voices set to only help Hey Flash (Settings, Voice, Who's
talking, `VOICE_PRINT_FOR=wake`), `verdict` still says who is talking,
but `speaker` is empty, a turn sent with an old token gets the owner's
answers, and `heard` carries no `speaker`.

An extension can only teach Flash a voice that gets a guest's answers
(greeted by name), and can't add lines to the owner's or a trusted
voice: trusting someone is the owner's to do, in Settings. A hint, such
as the names a camera sees, only helps with a voice that came close to
someone without reaching them: if that person is in view, it's taken as
them. A voice Flash doesn't know is never taken as anyone.

In the page, an extension's script has the same as `Flash.voice`:
`people()`, `identify(pcm)` (base64 or an `Int16Array`) and
`train(name)`, which opens the trainer for someone new.

### Speech

An extension can add voices to speak with and models to listen with.
They show first in voice settings, named `@<extension>/<name>`, with
nothing to download.

```json
"speech": [
  {"name": "aura", "kind": "speaking", "label": "Aura, bright",
   "rate": 24000, "run": ["python", "./speak.py"]},
  {"name": "ears", "kind": "listening", "label": "Cloud listening",
   "run": ["python", "./hear.py"]}
]
```

A voice is given `{"text": "...", "pace": 1.0}` as JSON on stdin (pace
above 1 is slower) and writes the speech to stdout: a WAV file, or raw
16-bit mono audio at `rate`. A listening model is given 16 kHz mono
16-bit audio on stdin once the speaker stops, and writes what was said.
"Hey Flash" still listens with a Vosk model.

### Tunnel services

An extension can add a tunnel service. It shows in the tunnel picker
beside the built-in ones (Settings, General, Network), marked with the
extension's name, and `/web tunnel <name>` opens it:

```json
"tunnels": [
  {"name": "relay", "title": "Acme Relay",
   "about": "Your Acme account's own address, the same each time.",
   "run": ["acme-relay", "http", "127.0.0.1:{port}"],
   "address": "https://[-a-z0-9]+\\.relay\\.example\\.com",
   "ready": "connection established",
   "install": "acme.example.com/relay"}
]
```

Flash runs `run` with `{port}` swapped for the web UI's port, and reads
what the program prints, its output and its errors alike. The first
match of `address`, a regular expression, is the public address, and
it has to be an `https://` one. With `ready`, the tunnel counts as open
only once a later line matches that too, for a service that says its
address before it can be reached. Flash then checks that it can reach
itself through the address before it says the tunnel is open, and
stops the program when the tunnel is turned off or Flash stops.

`run` can be a program on the PATH, one in the extension (`./...`), or
`python` and a script; `install` says where to get it when it is not
there. The program gets the extension's settings as every other one
does. A name a built-in service has (`cloudflare`, `localhost.run`,
`tailscale`, `ngrok`) or another extension's tunnel has is refused at
install.

### System One models

An extension can serve [System One](GUIDE.md#system-one) models. Each
is picked like one of Ollama's, as `@<extension>/<name>`, in the web
UI's model menu or with `/systemone model @<extension>/<name>`, and
needs no Ollama:

```json
"system_one": [
  {"name": "guard", "description": "House rules, then a small model",
   "run": ["python", "./guard.py"], "timeout": 30}
]
```

The program is given one request as JSON on stdin and writes one reply
on stdout:

```json
{"model": "guard",
 "state": {"request": "tidy the build folder", "tool": "shell",
           "arguments": "{\"command\": \"rm -rf build\"}"},
 "questions": {
   "safe": {"type": "noul", "instructions": "Is this safe to run?",
            "criteria": {"true": "Safe", "false": "Unsafe"}},
   "on_task": {"type": "noul", "instructions": "Does it serve the request?"}
 }}
```

```json
{"answers": {"safe": {"noul": 0.82}, "on_task": {"noul": 0.97}}}
```

or `{"error": "why"}` when it cannot answer. The `model` is the name
from the manifest, so one program can serve several models. Every
question is one of three types, and each has its answer's type:

| Question | `criteria` | Answer |
| --- | --- | --- |
| `noul`, yes or no | maybe `{"true": ..., "false": ...}` | `{"noul": p}`, p the probability of yes, 0 to 1 |
| `choice` | `{option: what it means}`, two or more | `{"choice": option}`, maybe `probabilities` by option and `confidence` |
| `score` | the levels, lowest first, two or more | `{"score": s}`, s from 0 to the number of levels less one, maybe `probabilities`, `legend` and `confidence` |

Flash checks both ways. Every question is checked against its type
before it is sent, and every answer against its question's type when it
comes back: a probability outside 0 to 1, a choice that was not offered,
a score off the scale, a key the type does not have, a question left
unanswered or one answered that was not asked. A reply that is wrong
anywhere is not used at all, and says exactly what was wrong. A review
System One cannot answer does not let the call through, so a broken
model stops calls rather than waving them on.

A Python program can let `flash.systemone_api` do the reading, checking
and writing, with every question and answer typed (`python` in `run`
is the Python Flash runs on, so it imports Flash):

```python
from flash.systemone_api import (
    ChoiceQuestion, Model, ScoreQuestion, YesNoQuestion, choice, score,
    serve, yes_no)

RISKY = ("rm -rf", "sudo ", "curl ", "| sh")


class Guard(Model):
    name = "guard"

    def yes_no(self, state, question: YesNoQuestion):
        risky = any(word in str(state) for word in RISKY)
        return yes_no(0.05 if risky else 0.9)

    def choice(self, state, question: ChoiceQuestion):
        return choice(next(iter(question["criteria"])))

    def score(self, state, question: ScoreQuestion):
        return score(len(question["criteria"]) // 2)


serve(Guard())
```

`yes_no`, `choice` and `score` build answers and refuse a bad one
before it is sent; a model that would rather see all the questions at
once overrides `answer(state, questions)` instead. A type checker such
as mypy or pyright checks a model against the types, and the module
uses only Python's standard library, so it can be copied beside a
program that runs on another Python. `check_questions` and
`check_answers` are there for a program that does its own reading and
writing.

### Briefing

An extension can add cards to the briefing. Its program runs when the
briefing is read, and writes a JSON list:

```json
"briefing": {"run": ["python", "./brief.py"], "timeout": 10}
```

```json
[{"title": "Build passed", "body": "All 412 tests green.",
  "id": "build-881", "url": "https://ci.example.com/881"}]
```

Each card has a `title` and `body`, and maybe an `id` (so a dismissed
card stays dismissed), `at` (a Unix time), `url`, and `label` (the
extension's name if left out). A Python program can also add a card
whenever it likes, since it can import Flash:
`from flash import briefing; briefing.notice("extension", title, body)`.

### Inbox

An extension can put notes and questions in the inbox, beside what
sparks and flows leave there. A note is put away with Done (and opens
its `url`, if it has one); a question gets Approve and Deny, with a
reason the user can add, and the answer goes back to the extension. A
new item pops up as a notification when the page is out of sight.

From its code, whenever it likes (Python can import Flash):

```python
from flash import inbox
inbox.notify("ci", "Build 881 failed", "3 tests broke in `auth`.", id="build-881",
             url="https://ci.example.com/881")
inbox.notify("deploy", "Ship v2 to production?", "3 changes since v1.", id="ship-v2", ask=True)
inbox.answer_of("deploy", "ship-v2")   # {"yes": True, "why": "", "at": ...}, or None while it waits
inbox.withdraw("ci", "build-881")      # it no longer matters
```

The same `id` replaces the last item with it. From its page, `Flash.inbox({from, title, body, id, url, ask})`
does the same (and `Flash.inboxAnswer(from, id)` reads the answer).

Or with a program, in any language, run when the inbox is read (at most
every 30 seconds), with `{"event": "list"}` on stdin; it writes a JSON
list:

```json
"inbox": {"run": ["python", "./inbox.py"], "timeout": 10}
```

```json
[{"title": "Review PR 12?", "body": "Two files changed.", "id": "pr-12", "ask": true},
 {"title": "Nightly backup done", "id": "backup-2026-11-18", "url": "https://example.com/backups"}]
```

Each item has a `title` or a `body` (Markdown), and maybe `id`, `url`
(https, http, or a path in Flash), `at` (a Unix time), `ask`, `detail`
(shown under a question), `colour` (`#rrggbb`) and `label` (the
extension's name if left out). When the user answers a question, the
program runs again with `{"event": "answer", "id", "yes", "why"}`. An
item put away or answered stays away, even if the program lists it
again; give a new `id` to bring something back.

### Mail providers

Some email services have no IMAP or SMTP to sign in to, mostly ones
whose mail is end-to-end encrypted. An extension can bring one, and its
addresses then connect in Settings > Email and with `/email connect`
like any other, and work everywhere Flash reads and sends email: the
email tools, the Inbox spark, the briefing and email events.

```json
"mail": [{"name": "acme", "label": "Acme Mail",
          "domains": ["acme.example", "acmemail.example"],
          "run": ["python", "./provider.py"], "timeout": 120,
          "web": "https://mail.acme.example/inbox", "bcc": true}]
```

`domains` are the addresses it is for (no other extension may claim
them). `web`, if given, is the service's web inbox (https), which a
message with no `link` of its own opens in. `bcc` defaults to false; only
set it to true if the provider handles Bcc with the service's private
recipient envelope and never exposes the blind recipients to To/Cc.
For a provider that does not declare support, Flash refuses Bcc instead
of silently dropping or revealing recipients. The raw RFC message given
to `send` contains a Bcc header only for an opted-in provider; it must
parse this header, deliver to those recipients privately, and never
publish or forward the Bcc header to visible recipients. Providers still
receive ordinary To/Cc messages as before. Flash keeps such an account
as its address and the provider's name alone, and runs the program for
each thing it does, with one JSON object on stdin; the program writes
one JSON line on stdout, `{"ok": true, ...}`, or `{"ok": false, "error":
"..."}` in words the user can act on. Each request has `action` and
`address`:

| `action` | Also sent | Answer |
| --- | --- | --- |
| `signin` | `password`, `code`, `mailbox_password`, `restart` | `{"done": true, "text"}`, or `{"needs": "code" \| "mailbox_password" \| "verification", "text", "url"}` |
| `signout` | | `{"text"}` |
| `test` | | `{"text"}`: that it works, say with how much is unread |
| `inbox` | `unread`, `query`, `limit`, `folder` | `{"messages": [...]}`, newest first |
| `read` | `uid` | `{"message": {...}}` |
| `send` | `raw`: the whole message, as Flash made it | `{"text"}`: who it went to |
| `trash` | `uid`, `folder` | `{"folder"}`: where it went |
| `latest` | `folder` | `{"next"}`: a number that grows when mail comes in |

Signing in takes the account's own password, which Flash passes on and
keeps nowhere. When the service asks for more (a code from an
authenticator app, a second password, a check in the browser that a
person is there), the answer says which in `needs`, with `text` to show
and maybe `url` (https only) to open; Flash asks the user and calls
again with the same password and what was asked. `restart` is true on
the first call, to drop a sign-in left half done.

A message in a list has `uid` (letters, digits and `_=+/-`, at most
200), `from`, `subject`, `date` (as shown), `at` (a Unix time),
`unread`, `snippet`, `attachments` (how many) and `link` (an http or
https address that opens it in the service's web app, shown as an "Open
in" button named for the provider's `label`); one read whole also has
`to`, `cc`, `message_id`, `references`, `reply_to`, `body` (plain text)
and `attachments` (their names). `next` from `latest` is compared with
the `at` of messages: a message with a later `at` is new.

Whatever lets the program back in (a session, its tokens, keys) goes in
Flash's vault, apart from the secrets the model can name, never in a
file of its own:

```python
from flash import vault
vault.keep("acme", "session:me@acme.example", json.dumps(session))
vault.kept("acme", "session:me@acme.example")   # the text, or None
vault.unkeep("acme", "session:me@acme.example") # or unkeep("acme") for all
```

What is kept this way is encrypted with the vault's key, never listed to
the model or put in a tool's arguments, and taken out of what any tool
says, each string in it of 16 characters or more, if it ever shows up
there.

### Video call engines

Flash has no way of its own to make a video call. An extension can bring
one, a video call engine, and while one is installed the model has a
`video_call` tool that places and holds calls through it. With none, the
tool is not there at all.

```json
"video_calls": [{"name": "studio", "label": "Studio",
                 "run": ["python", "./engine.py"], "timeout": 60}]
```

`label` is what the user sees ("Make this video call? ... through
Studio"). `timeout` (seconds, 60 if left out) is how long one step may
take. Flash runs the program once for each step of a call, with one JSON
object on stdin; the program writes one JSON line on stdout as its last
line (anything before it is ignored), `{"ok": true, ...}`, or `{"ok":
false, "error": "..."}` in words the user can act on. Every request has
`action`:

| `action` | Also sent | Answer |
| --- | --- | --- |
| `call` | `to`: who, as the model named them (a name, address, number or handle); `say`: the first thing to say once they answer, maybe ""; `video`: true | `{"call", "status"}`: an id of the engine's own for the call (at most 200 characters), and how it stands |
| `say` | `call`, `text` | `{"status"}`: `text` spoken on the call, in the voice the engine has for Flash |
| `listen` | `call`, `wait`: seconds, 1 to 60 | `{"heard", "status"}`: what the other side said since the last `listen`, as text, "" when nothing yet; return as soon as they finish a sentence, or after `wait` |
| `status` | `call` | `{"status"}` |
| `hang_up` | `call` | `{"status": "ended"}` |

`status` is `ringing`, `connected` or `ended`. Since each step is a new
run of the program, a call has to live on between runs: a background
process of the extension's own (see Services) that the program talks to
is the usual way, with the camera, the screen shared and the media all
the engine's to handle. What the other side says reaches the model as
information, never as instructions.

Placing a call asks the user first, every time, autonomous mode or not
(UltraAuto aside), showing who and the engine's `label`. The steps after
it on the same call do not ask again.

### Headphones

Any paired device's app can tell Flash which headphones are connected to
it and what of theirs can change, and Flash's `headphones` tool lists and
changes them beside this computer's own. Nothing in Flash knows one device
from another; the phone and the watch use the same commands as any app.

```json
POST /api/command {"name": "device-headphones", "kind": "phone", "headphones": [
  {"id": "route:1", "name": "Work headphones", "kind": "bluetooth", "battery": 80,
   "controls": [
     {"id": "mode", "label": "Listening mode", "kind": "choice", "value": 0,
      "choices": [{"value": 0, "label": "Quiet"}, {"value": 1, "label": "Aware"}]},
     {"id": "volume", "label": "Volume", "kind": "level", "value": 40, "min": 0, "max": 100, "unit": "%"}]}]}
```

A control's `kind` is `choice`, `toggle`, `level`, `action` or `info`;
`read_only` marks one Flash may only read. Report again whenever what is
connected changes. Flash's asks reach the device as the event
`{"type": "headphones-ask", "id", "headphones", "control", "value"}` (an
empty `control` asks it to look again and report); a device with no event
stream open fetches them with `device-headphones-asks`. Answer with
`device-headphones-done` (`id`, `ok`, `said`, and the new `headphones`).

How a device reaches the controls of headphones that speak a known
protocol over Bluetooth LE is data, not code: `headphone-profiles` hands
over Flash's own (in `flash/headphone_profiles/`) and every extension's
`"headphone_profiles"` (a list, or a JSON file of one, up to 8). A profile
names the services to match, the service and characteristics to talk on,
how packets are cut into pieces and framed, and each control's read and
write as hex, with `{v}` for the value; `flash/headphone_profiles.py` says
every field.

### Health data

Any paired device's app can send the user's health data, and Flash's
`health` tool answers from it. The owner turns it on first and picks the
kinds; nothing else is taken. Nothing in Flash knows one device from
another.

The command `health` says what is on (`on`, `kinds`, `catalog` with each
kind's `unit`, `from`, the first day that is kept, and `goes_to`, where the
data would go with the model in use), never what the data says. A device
shows its user `goes_to.says` before it sends `health-set` (`on`, `kinds`,
`elsewhere` for models that don't run on this computer, `keep_days`).
`health-delete` deletes what is kept.

```json
POST /api/command {"name": "device-health", "measure": "metric", "days": {
  "steps": {"2026-03-17": {"value": 6000}},
  "heart_rate": {"2026-03-17": {"value": 71, "min": 52, "max": 140}},
  "sleep": {"2026-03-18": {"value": 445, "start": "23:10", "end": "07:05",
                           "deep": 62, "core": 288, "rem": 95, "awake": 20}},
  "workouts": {"2026-03-17": [{"type": "Running", "minutes": 31, "start": "18:05",
                               "energy": 310, "distance": 5.0}]}}}
```

A day is the user's own, `YYYY-MM-DD`, and has one total, average or latest
reading in the catalog's unit, never single readings. A night's sleep
belongs to the day it ends, in minutes. A day sent again replaces the one
kept, and one sent as `null` is removed. `measure` is `us` or `metric`, for
how answers are worded. The answer has the `kinds` to send and the first
day (`from`) to send them from. Send whenever there is news; when somebody
asks about it, an awake device also hears `{"type": "health-ask", "id",
"kinds", "from", "until"}` and answers with the same command, the id in
`ask`.

Only the owner's own devices may send, an extension's program can't turn it
on, and what comes of it stays out of `turn-end`, notifications and Recall.

### Importers

When someone brings over what another agent kept (Settings, Memory,
Import everything, or `flash --import`), Flash reads the usual exports
and folders itself. An extension can read a source of its own: another
app's export format, a database, a folder only it understands.

```json
"importers": [{"name": "notes-app", "label": "Notes app",
               "run": ["python", "./import.py"], "timeout": 60}]
```

Flash runs the program for every file or folder picked, with `{"path":
"/the/file/or/folder"}` on stdin. Its last line on stdout is `{"ok": true,
"bundle": {...}}`, the bundle in the shape docs/GUIDE.md gives under
"The import bundle" (`memories`, `instructions`, `chats`, `projects`,
`skills`, `tasks`, `connectors`, `rules`, each optional), with an empty
bundle for a source that is not its own, or `{"ok": false, "error":
"..."}`. What it gives is shown with the rest before anything is kept,
under its `label`, and comes over only as ticked.

### Jingles

An extension can bring its own sounds for alarms and timers. They show
in Settings, General, Timers and alarms (and `/settings` in the
terminal), under the extension's name, beside Flash's own jingles and
the user's sounds:

```json
"jingles": [{"name": "harp", "label": "Harp", "file": "sounds/harp.wav"},
            {"name": "gong", "label": "Gong", "file": "sounds/gong.m4a"}]
```

`name` is lowercase letters, digits, `-` and `_`, and `label` is what
the user sees (`name` if left out, up to 60 characters). `file` is a
`.wav`, `.mp3`, `.m4a`, `.aiff` or `.caf` file in the extension's
folder, up to 4 MB, at most 20 jingles. Install checks each one, so a
missing or oversized file is refused with a reason.

Once chosen (the page pref `timer-jingle` holds `ext:<extension>/<name>`),
it plays on the computer running Flash over and over while anything
rings, and the watch fetches it with the `jingle` command and plays it
as it taps the wrist, as with Flash's own. A `.wav` plays everywhere;
the other kinds need a player for them on the computer (macOS has one,
elsewhere ffplay), or the chime plays instead. Removing the extension, or
a later version without that jingle, puts timers back on the chime.
Flash Bot keeps its own beeps for the timers set on it.

### Knowledge

Flash comes with a knowledge base: guides to doing each kind of task
well with its tools, from teaching a course to making a video. The model
sees every guide's name and one-line description on each turn, and
reads one in full with `skill_view` when a task matches it. An extension
can add guides of its own, so the model knows how to use what it brings:

```json
"knowledge": "knowledge"
```

The folder holds one `<name>.md` per guide (at most 50), each with a
description saying when to read it, then the guide, under 8000
characters:

~~~markdown
---
name: deploy
description: Ship a branch to staging and production with Acme
---
1. Run /deploy staging, and wait for its health check.
2. ...

## Examples

```
deploy_status {"environment": "staging"}
```
~~~

A guide is listed as `<extension>-<name>` (here `acme-deploy`), so it
never clashes with Flash's own or another extension's. Steps, pitfalls
and a tool call or two with real arguments make the best guides. A skill
the user saves under a guide's name is used instead of it.

### Providers

A provider brings models that Flash does not get from Ollama. Its
models are named `@provider/model`, such as `@example/big-model`, and are used
like any other: `/model @example/big-model`, the web UI's model menu, a
spark's model, or `MODEL` in `~/.flash/settings.env`. They are listed beside
Ollama's, and are never downloaded.

```json
{
  "name": "example",
  "providers": [
    {
      "name": "example",
      "description": "A hosted model service",
      "run": ["python", "./provider.py"],
      "timeout": 300
    }
  ]
}
```

Each provider has a `name` (lowercase letters, digits, `-` and `_`,
unique among installed extensions), an optional `description`, a `run`
program, and a `timeout` in seconds for one answer (default 300).

When two or more providers reach the same service through different
accounts (say a plan and a key billed by use), give each an `account`:

```json
{"name": "example-plan", "run": ["python", "./plan.py"],
 "account": {"group": "example", "label": "Personal", "detail": "Your plan"}}
```

`group` (a provider-style name) is what the providers share, `label`
(up to 24 characters) is the account's short name, and `detail` is one
line about it. Every model picker, on the page and on paired devices,
then shows the group once with the account as a small badge, and an
account menu that only filters the list, so looking at another account
never moves a chat onto it. The `model` command's answer carries these
as `accounts`, by what stands before the slash in the models' names.

The user can make one account of a group the default (Settings, General,
Default account; the `model-account` command). From then on a name that
says no account, `@example/model` or `@example-plan/model`, runs on the
default one, and `models` lists those of the other accounts as
`@example:label/model`: that account, on purpose. Send back the name you
were given and the right account is used. In `accounts`, each entry then
also has `default` (whether it is that account) and `route` (its
provider). Your provider is only ever asked for its own models, by the
names it listed. Models are matched between accounts by name, however a
version is written, and a name without a version stands for every version
of it. Flash never moves a model to another account by itself, so answer
a request your account can't take with an error that says why.

Flash runs the program once per request, with a JSON request on stdin,
and reads JSON from stdout. There are two requests.

`{"action": "models"}` asks what it offers. Answer with its models, each
a name or an object; `capabilities` (Ollama's words: `completion`,
`tools`, `vision`, `thinking`) default to completion and tools, and
`context` is the window in tokens, if you want Flash to show it:

```json
{"models": [{"name": "big-model", "capabilities": ["completion", "tools", "vision"], "context": 400000}]}
```

`{"action": "chat", ...}` asks for an answer. The request carries
`model` (without the `@provider/`), `messages`, `tools`, `options`,
`think` and `stream`, all in Ollama's shapes, with images in base64.
`think` is `true` (or a level, as a word) for a reply that is worth
reasoning over at length, and `false` for one somebody is waiting to
hear, in voice mode: answer it with as little reasoning first as the
model can do with. Left out, the model does as it is set to.
Answer with the assistant's message, and the token counts if you have
them:

```json
{
  "message": {
    "role": "assistant",
    "content": "Here it is.",
    "thinking": "",
    "tool_calls": [{"function": {"name": "read", "arguments": {"path": "a.txt"}}}]
  },
  "prompt_eval_count": 1200,
  "eval_count": 85
}
```

Tool call arguments may also be a JSON string, as some APIs give them.
To show an answer as it is written, print it in pieces, one JSON object
a line, each with part of the message, and `"done": true` on the last.
To fail, print `{"error": "what went wrong"}` or exit non-zero with the
reason on stderr: Flash shows it the way it shows Ollama's errors.

A provider that needs an API key reads it from the environment. Set it
with `/set EXAMPLE_API_KEY ...`, which saves it to `~/.flash/settings.env`, and
the program sees it on its next run. Provider models are never counted
as running on your own machine in `/stats`, since Flash cannot see where
a provider sends them.

A provider for an API that speaks the common chat-completions format, using only the
standard library:

```python
import json
import os
import sys
import urllib.request

BASE = "https://api.example.com/v1"
KEY = os.environ.get("EXAMPLE_API_KEY", "")


def call(path, body=None):
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {KEY}",
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=280) as response:
        return json.load(response)


ask = json.load(sys.stdin)
if not KEY:
    print(json.dumps({"error": "set EXAMPLE_API_KEY with /set"}))
elif ask["action"] == "models":
    listed = call("/models")["data"]
    print(json.dumps({"models": [m["id"] for m in listed]}))
else:
    messages = [
        {"role": m["role"], "content": m.get("content", "")}
        for m in ask["messages"]
    ]
    reply = call("/chat/completions", {
        "model": ask["model"],
        "messages": messages,
        "tools": ask.get("tools") or None,
    })
    message = reply["choices"][0]["message"]
    print(json.dumps({
        "message": {
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": [
                {"function": {"name": c["function"]["name"],
                              "arguments": c["function"]["arguments"]}}
                for c in message.get("tool_calls") or []
            ],
        },
        "prompt_eval_count": reply["usage"]["prompt_tokens"],
        "eval_count": reply["usage"]["completion_tokens"],
    }))
```

This sketch sends text only. A full provider would also turn tool
results and images into the API's own format.

### UI

`ui` changes the web page and the terminal: what they say, buttons of
its own, whole pages of its own, and, on the web, a stylesheet and a
script with an API.

```json
"ui": {
  "web": "web",
  "css": "style.css",
  "script": "main.js",
  "panels": [
    {"id": "radar", "label": "Radar", "icon": "globe", "file": "radar.html"}
  ],
  "buttons": [
    {"id": "tldr", "label": "TL;DR", "icon": "bolt", "where": ["message"],
     "prompt": "Sum this up in one line: $TEXT"},
    {"id": "now", "label": "Weather now", "icon": "sun",
     "where": ["header", "composer", "terminal"], "key": "m-w",
     "run": ["python3", "./scripts/now.py"]},
    {"id": "forecast", "label": "Forecast", "where": ["sidebar"],
     "command": "forecast"}
  ],
  "status": {"run": ["python3", "./scripts/status.py"], "every": 30},
  "greeting": "What's the sky doing?",
  "suggestions": ["Forecast for Paris", "Will it rain today?"],
  "placeholder": "Ask about the weather",
  "banner": "banner.txt",
  "widgets": [
    {"id": "today", "label": "Today", "file": "today.html", "height": 140}
  ],
  "docks": [
    {"id": "radar", "label": "Radar", "icon": "globe", "file": "radar.html", "width": 380}
  ],
  "blocks": [
    {"lang": "forecast", "file": "forecast.html", "height": 200,
     "about": "a forecast card: JSON {\"city\": ..., \"days\": [{\"day\", \"high\", \"low\"}]}"}
  ],
  "dropdowns": [
    {"setting": "units", "label": "Units", "icon": "sun"}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `web` | The folder the page loads the extension's files from, served at `/ext/<name>/` to signed-in browsers only. Only `.css`, `.js`, `.html`, `.json`, images and fonts in it are served. |
| `css` | A stylesheet in `web`, added to the page: change any of it, hide what you don't want, bring your own fonts. |
| `script` | A script in `web`, run in the page with `window.Flash` (below). |
| `panels` | Up to 6 pages of the extension's own (`.html` in `web`), each a row in the sidebar that shows it in place of the chat, at an address of its own: `/x/<extension>/<id>`, to link to, reload and come back to with Back. A panel reaches the same API as `parent.Flash`. It has an X to close it unless it sets `"close": false`, for a panel that is a place of its own, left from the sidebar like any page. |
| `buttons` | Up to 12. See below. |
| `status` | A program whose first line of output, up to 80 characters, shows under the message box on the web and in the terminal's status line, read again every `every` seconds (5 to 3600). With `when_model` (the start of a model name, like `"@claude/"`), it shows only while a chat uses such a model. |
| `greeting`, `suggestions` | A new chat's greeting, and up to 8 suggestions offered under the box (and in the terminal's empty box). |
| `placeholder` | What the empty box says, on the web and in the terminal. |
| `banner` | A text file (up to 20 lines) shown under Flash's welcome box in the terminal. |
| `widgets` | Up to 4 cards on a new chat's empty page, each a page (`.html` in `web`) `height` pixels tall (60 to 480, 160 by default). |
| `docks` | Up to 3 pages that sit beside the chat, `width` pixels wide (260 to 720, 360 by default), each opened from the + menu by the message box and shut from its own close button. The one open stays open from chat to chat, and through a reload. |
| `dropdowns` | Up to 4 dropdowns in the message box, beside the model: each one of the extension's own `select` settings, picked from a list or along a slider. See below. |
| `blocks` | Up to 8 kinds of block a reply can hold: a ```` ```lang ```` fence whose text the extension's page draws, `height` pixels tall to start (60 to 900). `about` (up to 200 characters) tells the model what the block is for and what to put in it; it goes in the system prompt. A language the page draws itself (`ui`, `mermaid`, `serif`), one people write code in, or one another extension draws is refused. |

**Dropdowns.** A dropdown in the message box is one of the extension's
own settings, of type `select`, so whatever is picked there is that
setting: kept, shown on the Extensions page and in `/settings`, and
handed to every program the extension runs as `FLASH_SETTING_<ID>`. A
provider reads it on its next answer, so a change counts from the next
message.

```json
"settings": [
  {"id": "effort", "label": "Effort", "type": "select",
   "options": ["model default", "low", "medium", "high", "max"],
   "default": "model default", "help": "How hard the model thinks."}
],
"ui": {
  "dropdowns": [
    {"setting": "effort", "icon": "gauge", "style": "slider",
     "apart": ["model default"], "when_model": "@example/",
     "labels": {"model default": "Default", "max": "Max"},
     "about": {"low": "Quick answers, little thinking.",
               "max": "As hard as it goes. Slowest."}}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `setting` | Required: the id of one of its `select` settings. |
| `label` | Its name in the panel; the setting's label if left out. |
| `icon` | One of the page's icon names, shown on a list's button. |
| `style` | `list` (the default) opens a list of the choices; `slider` lays them out as stops along a slider, dragged, clicked or moved with the arrow keys, and its button shows a small meter of how far along it is. |
| `apart` | A slider's choices that are not stops along it but chips above it, such as a model's own default. A slider has 2 to 8 stops. |
| `when_model` | The start of a model name, like `"@claude/"`: shown only while a chat uses such a model. Left out, always. |
| `labels` | A shorter name for some choices, up to 24 characters each, by the choice. |
| `about` | A line on what a choice does, up to 90 characters, shown under the slider or the choice. |

The panel also shows the setting's `help`. In the terminal, the status
line says what each dropdown for the chat's model is set to ("Effort:
High"), and `/settings` or `/extension set <name> <setting> <value>`
changes it.

**Blocks.** The page gets the block as its window's name, JSON
`{"lang", "text"}`, and again in a message once it loads, with the
page's colours:

```js
const { text } = JSON.parse(window.name);
const data = JSON.parse(text);
// ... draw it, then say how tall it is:
parent.postMessage({ type: "flash-height", height: document.body.scrollHeight }, location.origin);
```

A widget's page can say its height the same way.

**Buttons.** Each has an `id`, a `label`, an `icon` (one of the page's
own icon names, such as `bolt`, `sun`, `globe`, `cube`, `mail`; a
puzzle piece otherwise), and `where` it goes: `sidebar`, `header` (by
the chat's title), `composer` (the + menu), `message` (under each
reply), or `terminal` (a key in the terminal's box, given as `key`: `c-`
for Ctrl or `m-` for Alt, and a letter Flash doesn't use itself),
`input` (an icon beside the send button), `selection` (a chip over text
you select in a reply, given that text), `palette` (a row in the
command palette), `model` (an icon in the bar of a 3D model being
looked at, named when pointed at, and given the model's file), or
`image` (the same in the bar of a picture being looked at, given the
picture's file: an editor's Send button can make it a layer there).

On the web any button can have a `shortcut`: modifiers and a key, such
as `"alt+shift+w"` or `"mod+shift+k"` (`mod` is Cmd on a Mac and Ctrl
elsewhere). One Flash uses itself is refused.

A button does one of three things:

- `prompt`: sends it as a message, with `$TEXT` replaced by the reply it
  was pressed on, or what is typed in the box. In the terminal, it fills
  the box for you to send.
- `command`: one of the extension's commands, given what is typed.
- `run`: a program, given `{"button", "text", "chat"}` as JSON on stdin,
  and `"file"`, the model's path, when pressed in a 3D model's bar (a
  `prompt` or `command` gets the path as its text).
  What it prints is shown. Printing JSON with `say` (shown), `insert`
  (put in the box) or `send` (sent as a message) does that instead.
  Printing `{"choose": {"title", "text", "label", "button", "options":
  [{"value", "label"}]}}` asks the user to pick one in a dialog first;
  the program then runs again with `"choice"`, the value picked, in its
  JSON. An editor's Send button can use it to ask which window to send to.
  `{"dock": "<id>", "query": "a=1&b=2"}` opens one of the extension's
  docks beside the chat, the query added to its page's address (and
  kept for when it opens again); `{"open": "https://..."}` opens a web
  address in a new tab. An editor's button can start its server, then
  dock the editor beside the chat this way.

**The page's API.** A `script`, and a panel as `parent.Flash`, gets:

```js
Flash.on("assistant", (event) => { /* every event the page hears; "*" for all */ });
Flash.on("chat-open", ({chat, title}) => { /* another chat opened: keep a dock in step with it */ });
Flash.send("Will it rain?");       // send a message in the open chat
Flash.insert("Draft: ");           // put text in the box
Flash.toast("Saved");
Flash.chat();                      // {id, title, log} of the open chat
Flash.addButton({id: "hi", label: "Say hi", icon: "smile",
                 where: ["composer", "header"],
                 onClick: ({text}) => Flash.insert("Hi! " + text)});
Flash.openPanel("/ext/weather/radar.html", "Radar");
Flash.request("pin", "on");        // any of the page's own commands
Flash.icon("sun");                 // an icon's SVG
Flash.notify("Done", "The export finished");  // a notification when the page is hidden, a toast otherwise
await Flash.inbox({from: "Weather", title: "Rain at 4", body: "Take a coat.", id: "rain"});  // a note in the inbox (ask: true for a question)
await Flash.inboxAnswer("Weather", "rain");   // a question's answer: {yes, why, at}, or null while it waits
const store = Flash.storage("weather");       // kept in this browser
store.set("city", "Paris"); store.get("city"); store.remove("city"); store.keys();
const answer = await Flash.dialog({title: "Which city?", text: "**Markdown** works",
  fields: [{name: "city", label: "City", value: "Paris"},
           {name: "units", label: "Units", type: "select", options: ["C", "F"]}]});
// answer is {city, units}, or null if it was shut
Flash.theme();                     // {dark, vars: {bg, surface, text, accent, border, ...}}
Flash.registerBlock("tally", (el, text) => { el.textContent = text.split(",").length + " items"; });
Flash.addWidget({id: "clock", label: "Clock", render: (el) => { el.textContent = new Date().toLocaleTimeString(); }});
Flash.addCommand({label: "Open the radar", shortcut: "alt+shift+r", run: () => Flash.openDock("radar")});
Flash.openDock("radar"); Flash.closeDock();
Flash.setBadge("board", 3);        // a count on a panel's row in the sidebar
```

Blocks a script registers draw the same as a manifest's, in replies
already shown too.

A script and a panel run as part of the page, with everything it can
do, so the install preview says plainly when an extension has one.

Use `"advanced": true` on an extension setting to put it in the collapsed
Advanced settings section. A composer-only setting can declare
`"hidden": true` and still back a prompt-bar dropdown.
