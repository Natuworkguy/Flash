<p align="center">
  <a href="https://github.com/Natuworkguy/Flash"><img src="docs/images/banner.svg" alt="Flash: the fast local agent shell" width="100%"></a>
</p>

<p align="center">
  <b>An AI agent for your terminal and your browser,<br>running on models you choose (<a href="https://ollama.com">Ollama</a> by default).</b>
</p>

<p align="center">
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square" alt="Python 3.10+"></a>
  <a href="https://ollama.com"><img src="https://img.shields.io/badge/runs%20on-Ollama-111?style=flat-square" alt="Runs on Ollama"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-f2a65a?style=flat-square" alt="MIT"></a>
</p>

<p align="center">
  <a href="#getting-started">Install</a> ·
  <a href="docs/GUIDE.md">Guide</a> ·
  <a href="docs/CONFIGURATION.md">Configuration</a> ·
  <a href="docs/EXTENSIONS.md">Extensions</a> ·
  <a href="https://www.youtube.com/watch?v=padyQR3tPUs">Video</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/web-dark.png">
    <img src="docs/images/web-light.png" alt="Flash's web UI: in the Shop project, Flash answers how its checkout fix did with stat tiles, a before and after chart and buttons to ship it, with its sparks in the sidebar" width="100%">
  </picture>
</p>

Flash reads your code, edits it a line at a time, runs your commands,
drives a real browser, talks out loud, and keeps a team of agents working
while you sleep. On your machine, on your models. No account, no API keys.

```bash
curl -fsSL https://raw.githubusercontent.com/Natuworkguy/Flash/main/install.sh | bash
flash
```


Getting started
---------------

Flash needs Python 3.10+ and an [Ollama](https://ollama.com) server, on
this computer or another one. Pull a model that can call tools (Flash
Onyx, below, is made for it), then run Flash:

```bash
ollama pull <model>
flash               # the terminal
flash --run         # start Flash in the background, no window
flash --web         # the same agent in your browser
flash --web --lan   # ... and on your phone, with a QR code to scan
flash --stop        # stop the web UI running on this computer (or Settings > General > Stop Flash)
flash --url         # print the running web UI's links, with a QR code for your phone
```

The installer uses [pipx](https://pipx.pypa.io/); on Windows, run
`install.ps1` in PowerShell. Run in a terminal, it shows its progress
there. To install without a terminal, there is an installer app: *Install
Flash.app* on a Mac (`installer/mac/build.sh` makes it; it is also built by
CI) and *Install Flash.cmd* on Windows (`installer/windows`), which set
Flash up in a native window of their own, asking for a password in the
system's own dialog when a step needs one. Every installer puts in what Flash
uses as well as Flash: ffmpeg, mpv, yt-dlp, poppler, ImageMagick, LibreOffice,
llama.cpp, Ollama, the voices and speech models, and a browser for page
screenshots, then checks each one and says in plain words what didn't go in.
Home Assistant is left out unless you choose it: the box in the installer
app, or `--home-assistant` (`-HomeAssistant` on Windows). Add it from Flash
any time, with Settings, Connectors, Smart home, Set up for me, or `flash
setup home-assistant`: Flash finds one on your network, or runs one in
Docker, installing Docker first if you say so, and links it to its smart home
tools. Settings, General, Tools on this computer installs, upgrades and
removes Ollama, llama.cpp and Docker, and so does `flash setup ollama`,
`llama.cpp` or `docker`, with `--remove` to take one away. Models you
downloaded, and Docker's containers, images and volumes, stay unless you
choose to delete them too (`--purge`); on Windows, Docker's own uninstaller
always deletes them, and Flash says so first. `flash setup models` fetches
the speech models again. `--dev` (`-Dev` on
Windows) installs the dev branch, where changes land first. For updates,
`flash --update --dev -y` is shorthand for `flash --update --branch dev -y`
and follows dev even when a different branch was previously selected.
The installer also adds a Flash shortcut (the Start menu on
Windows, ~/Applications on a Mac, the applications menu on Linux) that
opens Flash as an app of its own, starting it out of sight if it is not
running; `flash --shortcut` makes it again, `flash --shortcut remove`
takes it away. On a Mac with Apple's Command Line Tools
(`xcode-select --install`), the Flash app opens Flash in a window of its
own, with its own Dock icon, menus, microphone for voice mode, uploads
and downloads. On Windows and Linux it is a window of its own from Edge,
Chrome, Brave or Chromium, with no tabs or address bar (a browser tab
when none of them is there). Settings, General, Flash shortcut, or
`FLASH_WINDOW=0 flash --shortcut`, keeps it in the browser. When Flash
can't start from the shortcut, it says why on screen; what it said is in
`~/.flash/background.log`.

### Local backups

Flash makes a private local snapshot once a day while it runs (Settings →
General → Backups). Snapshots in `~/.flash-backups` survive removing
the Flash profile (`~/.flash`). They may contain
credentials and personal information: they are not encrypted or uploaded.
Downloaded models, caches, temporary files, remembered browser sessions,
and linked external files are not included. At most seven snapshots and
4 GiB are retained; a profile over 2 GiB is refused, rather than silently
creating a partial backup.

Run `flash backup now` to snapshot immediately, `flash backup list` to
see snapshots, `flash backup on` or `flash backup off` to change the daily
schedule. To restore, quit Flash and its background host/services and
move `~/.flash` aside (also move any not-yet-migrated legacy
`~/.flash.env` and `~/.flash_memory.md*` files aside). Then run
`flash backup restore --snapshot NAME` (replace NAME with a listed
snapshot). Restore does not overwrite an existing profile.
Use `flash backup delete --snapshot NAME` to delete a saved copy.
Restoring an older archive also migrates its settings and memory into
`~/.flash`, without leaving data outside the profile.

To reset Flash without uninstalling it, quit every Flash process first.
Once the updated app has run and migrated its old files, remove
`~/.flash` (on macOS/Linux: `rm -rf ~/.flash`). This permanently deletes
the active profile, but leaves `~/.flash-backups` and independently
installed provider logins alone.

To uninstall from a supported macOS or Linux standalone web installation,
open Settings > General > Uninstall Flash, review the data choice and
type the confirmation shown. The default keeps your profile. The host
will only close and uninstall when it is idle, and the control is local
to the owner's signed-in browser. Other installation types use the CLI.

To take Flash off a machine, run `flash uninstall`. It turns off the
sparks and Hey Flash services that start at login, removes the flash://
handler and the shortcut, then the flash command itself. It asks before
deleting your chats, memories and settings in `~/.flash`; `--purge`
deletes them without asking, `--keep-data` keeps them. The installer
does the same with `--uninstall` (`-Uninstall` on Windows), plus
`--purge` (`-Purge`).

Point it at another machine with `/host`, or add hosts
in the web UI's model menu. A clone works too: `pip install -r
requirements.txt && python3 run.py`.


It does the work
----------------

Ask in plain words. Flash plans anything with steps and ticks them off as
it goes:

```console
> add latex rendering to the response renderer

⏺ Plan(2/4 done)
  ⎿  ☒ Read the response renderer
     ☒ Add the LaTeX module
     ☐ Wire it into the render path
     ☐ Add tests
```

- **Edits by the line.** A one-line fix in a thousand-line file costs one
  line of output, and several changes land whole or not at all. `/undo`
  takes back everything the last turn touched.
- **Asks first.** Commands and edits wait for your yes, as side-by-side
  diffs when you run it in VS Code. `/auto` lets it run, and
  [System One](docs/GUIDE.md#system-one), a small fast model, checks
  each one before it runs.
- **Sees and clicks.** It screenshots the pages it builds, clicks through
  them, and reads their network log and console like DevTools.
- **Splits the work.** Sub-agents take independent pieces in the
  background and report back when they are done.
- **Hand work to the right model and computer.** In a Flash chat, say
  “Have Astra review this proposal, then have Neon build it on Mac mini.”
  Flash discovers the actual connected model names, waits for the review,
  and shares the explicit build task with the selected computer after
  confirmation. Models must already be available through Flash on their
  respective machines. Add and sign in to the other Flash in **Computers**
  (both machines need this update); choose its existing project for a
  build. A task runs in a separate chat on the destination, with its own
  permissions no broader than the sender's, and returns its final answer.
  The Background panel identifies the model and computer and can stop the
  job. No automatic copying of local files or credentials, and no silent
  model substitution. Connection loss is reported rather than rerunning
  the task on a different machine.

- **Learns.** It saves what worked as skills for next time, remembers
  what you tell it, and keeps a profile of how you work and like replies
  that you can read and edit in Settings, Memory.
- **Remembers past chats.** Ask about something from an earlier
  conversation and it searches your chats, on the web page and in the
  terminal, reads the one that fits and sums it up.
- **Makes things.** 3D models that open in Blender, MIDI tunes with a
  piano roll to play them, PDFs, images and documents, all shown in the
  web UI's side panel.
- **Designs.** Pages, app screens, one-pagers, social posts and decks,
  built live in the side panel. Comment on any part, edit the words in
  place, drag the sliders it gives you, see it at phone width, export it
  as a PNG, PDF or slides, or have it build the design for real. Design
  systems made from your code keep every design on brand.
- **Answers with more than words.** Where they say it better, replies
  hold live charts, side-by-side comparisons, calculators you can change,
  diagrams (flowcharts, sequences, timelines), and buttons for what you
  say next. A document can be a slide deck you present full screen.
- **Talks.** `/voice on` and you talk to it, hands free, with speech
  recognition and a voice that run on your machine.


Sparks
------

A sub-agent does one job and is gone. A spark keeps one.

```text
> make a spark that checks my repo every morning for new issues and
  tells me which look like bugs. never comment on anything.
```

A spark has a name, a goal, a schedule, and lines it must never cross.
It works on its own, keeps its notes between shifts, and files a report
when there is something worth saying: `● Scout has news · /sparks scout`.
Teach it with a sentence and every later shift remembers. With `/sparks
always on`, it keeps working when Flash is closed.

Then give them a company:

- **Teams** with leads, drawn as a live org chart. Reports roll up, so
  you read one instead of six.
- **A team chat** where you and your sparks talk in one room, with
  `@mentions`, `@everyone`, replies, reactions, and voice.
- **Team rules**, budgets, hires that wait for your yes, and an audit
  log that shows any edit made by hand.
- **On call** sparks that work only when someone asks them to.

They live in the sidebar as little faces that float, blink, work, nap,
and jump when they have news. [More on sparks](docs/GUIDE.md#sparks).


Commands
--------

| Command | What it does |
| --- | --- |
| `/model [name]` | Pick a model, or download one |
| `/host [name\|url]` | Switch Ollama server: `add`, `remove`, `list` |
| `/btw <question>` | A side question, even mid-turn, that doesn't interrupt the work; Flash sees it at its next step |
| `/email progress on` | Email yourself a request's milestones as it goes: started, plan steps, needs you, done |
| `/loader [name]` | Pick the loading animation; `morph on` cycles them |
| `/auto [on\|off]` | Run commands and edits without asking |
| `/sparks` | Your sparks: `new`, `chat`, `teams`, `teamchat` and more, with Tab completion |
| `/web [lan]` | Open Flash in your browser, or on your phone |
| `/voice [on\|off\|models\|pull <name>]` | Talk to Flash, and pick its listening and speaking models |
| `/undo` | Take back the last turn's file changes |
| `/plan` | The checklist it is working through |
| `/agents` | Watch sub-agents work live |
| `/skills` | What Flash has learned |
| `/compact` | Summarize to free up context |
| `/review` | Review your uncommitted changes for bugs (or a branch: `/review main`) |
| `/extension` | List, install or remove extensions |
| `!<command>` | Run a shell command yourself |

`/help` lists the rest, and `@` picks a file to point it at. The
[guide](docs/GUIDE.md#usage) has every command and key.


Flash Onyx
----------

Flash runs on any Ollama model that calls tools. **Flash Onyx** is its
own: an open base model with Flash's persona and tuned settings baked in, in a
`12b` for consumer GPUs and a `31b` flagship. Each release is a Modelfile
under `models/`; build the newest one:

```bash
python3 models/build.py models/flash-onyx-<version>.Modelfile
```

Then set `MODEL=flash-onyx-<version>:31b` in `~/.flash/settings.env`.
[Building Onyx](docs/GUIDE.md#flash-onyx-recommended-model).


Make it yours
-------------

Extensions add slash commands, tools, prompt text and backgrounds, and
install from GitHub (`/extension install github@you/my-ext`).
[Write one](docs/EXTENSIONS.md). Every setting lives in `~/.flash/settings.env`
or your environment: [Configuration](docs/CONFIGURATION.md).


## Project Stack
The project is mainly built in **Python** and **HTML**, and has other languages in small proportions for auxiliar functionalities.

It uses **Modelfiles** and **Powershell/Bash** too.

## License
License
-------

The Flash CLI, the Modelfiles under `models/`, and the system prompts in them
are MIT licensed. See [LICENSE](LICENSE).

A published Flash Onyx model is a derivative of the base model it is built on,
and that base license travels with it. The MIT license above covers the
Modelfile and the prompt, not the weights underneath:

- **Flash Onyx 2.x** is built on `gemma4`, which Ollama ships under the Apache
  License 2.0.
- **Flash Onyx 1** is built on `llama3.1`, which ships under the
  [Llama 3.1 Community License](https://www.llama.com/llama3_1/license/). Its
  terms include a naming requirement for any derivative model you distribute.

`models/build.py` copies this repository's `LICENSE` into every model it
builds, together with a pointer to the base model's own terms, so
`ollama show --license flash-onyx-<version>:12b` prints both. Check the base model's
license with `ollama show --license gemma4` before publishing a build.


### Using Onyx 3 for chat and System One

Start the native HTTP server from [Onyx 3](https://github.com/Natuworkguy/onyx3)
with the checkpoints you have trained. In Flash, open **Settings → General →
Onyx 3**, enter its address (default `http://127.0.0.1:8090`) and access key
if it is on another computer, verify you trust the server, and select its
available roles. A checkpoint with both completion and decision support
can be selected in the usual chat and System One pickers at the same time.
The roles are independently selected. System One answers still pass Flash's
typed checks and its existing approval rules.

Native Onyx audio training and server capabilities remain available in the
Onyx project, but Flash's listening and speaking pickers intentionally do
not offer Onyx 3 for now. An old Onyx listening or speaking selection uses
Flash's ordinary local defaults instead; explicit audio input in a chat
still follows the chosen chat model's supported capabilities.

Use a server you control on an authenticated private network or HTTPS.
Connecting tests readiness without sending chats, recordings or reply text;
choosing a role explicitly sends only what is necessary for it. You may also
set `ONYX3_URL` and `ONYX3_API_KEY` in the Flash environment to connect via
the CLI. Checkpoints that have not yet been trained are not offered as ready.

The server reports each checkpoint's actual trained context window. A small
window (for example, 1,024 tokens) may not fit Flash's full system
instructions and tool catalog even in a new chat. Flash reports an overflow
instead of silently dropping those instructions. For the main model, train
a checkpoint with a context large enough for the full Flash request.
