# Configuration

FLASH CLI is configured entirely through environment variables. Values are
read once at startup from your shell environment and from an optional
`settings.env` file in your `~/.flash` directory.

## Where configuration is loaded from

1. Real environment variables (highest priority).
2. A `settings.env` file inside the Flash profile directory
   (`~/.flash/settings.env`, e.g. `C:\Users\<you>\.flash\settings.env` on Windows).

If a variable is set in both places, the real environment variable wins.
On first launch after upgrading, Flash moves its legacy settings and memory
(including memory metadata) into `~/.flash`. If the new and old files differ,
the new one stays active and the older copy is preserved privately in
`~/.flash/profile-migration-conflicts`, not read automatically.

Example `~/.flash/settings.env`:

```env
MODEL=my-model:8b
OLLAMA_HOST=http://localhost:11434
```

## Backend

FLASH uses [Ollama](https://ollama.com) as its backend. It does not require
an API key. Instead, it connects to an Ollama server over HTTP, either on your
own machine (the default) or on another host.

Requirements:

- An Ollama server must be running and reachable at `OLLAMA_HOST`.
- The model named in `MODEL` must already be pulled on that server
  (`ollama pull <model>`).
- For tool calling (shell / web search / OS info) to work, choose a model that
  supports tools.
- For `/image` and the `view_image` tool to work, the model must also be
  vision-capable.

## Options

| Variable | Required | Default | Minimum | Description |
| -------- | -------- | ------- | ------- | ----------- |
| `MODEL` | Yes | - | - | Name of the Ollama model to use, e.g. `my-model:8b`. Must be pulled on the target server. |
| `OLLAMA_HOST` | No | `http://localhost:11434` | - | Base URL of the Ollama server. Change this to switch from a local server to a remote one. |
| `OLLAMA_API_KEY` | No | unset | - | Sent as `Authorization: Bearer <key>` to a server behind a proxy that asks for a key. A key saved with a host in the web UI's Add host form wins for that host; this covers the rest, the terminal included. |
| `LLAMACPP_URL` | No | unset | - | Address of a llama.cpp server (`llama-server`) to run models on, set from onboarding in the web UI. Its models are named `@llamacpp/<model>`. Unset, llama.cpp is not offered. |
| `LLAMACPP_API_KEY` | No | unset | - | Sent as `Authorization: Bearer <key>` to a llama.cpp server started with `--api-key`. |
| `EMBED_MODEL` | No | unset | - | An Ollama embedding model (pulled with `ollama pull`) that the `search_files` tool uses to find passages by meaning as well as by their words. Left unset, it searches by words alone. |
| `MAX_HISTORY_MESSAGES` | No | unset | `2` | Hard cap on how many messages of history are kept. Left unset, the token budget below decides, which is almost always the better answer; set it only to force a smaller history than the budget would allow. |
| `MAX_HISTORY_CHARS` | No | unset | `1000` | Hard cap on the total characters of history kept, applied on top of the token budget. Left unset, the budget decides. |
| `AUTO_COMPACT` | No | `0` | - | `1` has the model summarize the turns that no longer fit and keep the summary at the head of the conversation. Off by default: they are dropped instead, and the last three exchanges always stay word for word. The web UI switches it under Settings, General. `/compact` runs it by hand at any time. |
| `COMPACT_AMOUNT` | No | `0` | `0` | With `AUTO_COMPACT` on, how much of the history each summary takes at once, in percent, up to 90. `0` summarizes only what no longer fits, a little each turn once the window is full; `50` summarizes half the history in one go, so it happens less often and leaves room for the turns after. The last three exchanges always stay word for word. The web UI sets it under Settings, General, as How much to summarize. |
| `MODEL_TITLES` | No | `1` | - | On, the model names each web UI chat in a few words after its first reply, instead of naming it after its first message. Written once, and never over a name you gave the chat yourself. The web UI switches it under Settings, General. |
| `VERIFY_CHANGES` | No | `1` | - | `0` stops the reminder Flash gets, once a turn, to check code it changed before it finishes. The verify tool stays. |
| `HOME_ASSISTANT_URL` | No | unset | - | Home Assistant's address, for smart home control. Its long-lived access token is kept in the vault as `HOME_ASSISTANT_TOKEN`. Set both with `/smarthome connect <address>` or in the web UI's Settings, Connectors. |
| `VISUALS` | No | `more` | - | Rich answers: replies can mix their text with charts, side-by-side comparisons, stat tiles, steps, diagrams, calculators, buttons and forms, which the web UI draws live and the terminal shows as Markdown. `less` keeps replies to text, with one only when you ask for it or the answer needs it. The web UI sets it under Settings, General. |
| `KEEP_AT_IT` | No | `1` | `0` | A step that fails the same way twice is called out to the model, which is told to find out why and try another way, and an answer that says "done" while a step still fails is sent back once, to fix it or say plainly what did not work. |
| `APPLE_BUNDLE_PREFIX` | No | what Xcode used last | `com.yourname` | How the bundle IDs of iPhone apps Flash makes start; the app's own name goes after it. Unset, Flash takes what you last gave Xcode, else `com.` and your name on this Mac. The web UI sets it under Settings, General, Apple apps. |
| `APPLE_TEAM_ID` | No | the one Xcode has | `ABCDE12345` | The team that signs apps for your own iPhone, when Xcode is signed in to more than one. |
| `CONTEMPLATE_TAKES` | No | `3` | `5` | How many takes `/contemplate` and Contemplate in the web UI run at once, 2 to 6. |
| `MAX_TOOL_ROUNDS` | No | `50` | `1` | Tool-calling rounds a request gets, in the terminal, the web UI, sub-agents and the learning review. At the limit, the steps the model last asked for still run, then it answers from what it found. |
| `MAX_TOOL_OUTPUT_CHARS` | No | `4000` | `500` | Tool output longer than this is truncated (middle removed) before being sent back to the model. The model can raise it for the rest of a task with the `more_output` tool, which also shows the last cut result again in full. |
| `MAX_OUTPUT_TOKENS` | No | `8192` | `128` | Maximum tokens the model may generate per response, tool calls included, so a file written in one call has to fit in it. Maps to Ollama's `num_predict` option, and overrides the model's own. |
| `NUM_CTX` | No | unset | - | Context window to ask Ollama for: a token count, or `max` for the largest the model's architecture supports. Left unset, the model keeps whatever its Modelfile pins (Flash Onyx pins 65536) and Ollama's default applies to models that pin nothing. The cache is allocated when the model loads, whether or not a session fills it, so raising this costs memory up front. |
| `SKILL_REVIEW_AFTER` | No | `10` | `0` | Once this many tool calls have built up since the last review, Flash reviews the conversation in the background after the reply and saves or fixes a skill. `0` turns this off. See [Learning](../README.md#learning). |
| `SKILL_TRIALS` | No | `managed` | `all` | Which skills Flash rewrites on its own when their runs keep going badly: `managed` (only ones it wrote), `all`, or `off`. A rewrite is tried on the next 3 uses and kept only if it scores better. See [Learning](../README.md#learning). |
| `MEMORY_REVIEW_EVERY` | No | `10` | `0` | Every this many messages, the same background review also saves facts worth remembering about you and your setup. `0` turns this off. |
| `COMPUTER_ACTIONS` | No | `0` | - | `1` lets Flash do simple things on this computer when asked: control music and the volume, open and quit apps, open links and files, lock the screen, copy to the clipboard, switch dark mode, and on a Mac, read recent iMessages and send one (asked about every time). Usually set with `/computer on` or in the web UI's Settings. See [Your computer](GUIDE.md#your-computer). |
| `COMPUTER_OFF` | No | empty | - | What Flash may not do on this computer even with `COMPUTER_ACTIONS` on, comma-separated, from `music`, `volume`, `apps`, `open`, `screen`, `clipboard`, `dark_mode`, `imessage_read` (reading iMessages) and `imessage` (sending them). Everything is on until switched off. Usually set with `/computer off <name>` or the switches under "Let Flash act on this computer" in Settings. |
| `COMPUTER_USE` | No | `0` | - | `1` offers Computer Use (beta): Flash sees the screen and clicks, types and scrolls itself, only for what its tools cannot do, and asks before every reply that wants it, autonomous mode or not (UltraAuto aside). Needs `COMPUTER_ACTIONS` on too. Ctrl+Alt+Esc (Control+Option+Esc on a Mac), or moving the mouse, takes the computer back. Usually set with `/computer use on` or in Settings. See [Computer Use](GUIDE.md#computer-use-beta). |
| `COMPUTER_USE_MOUSE_STOPS` | No | `1` | - | `0` lets you move the mouse while Computer Use works: only the stop keys take the computer back. Usually set with `/computer use mouse off` or in Settings. |
| `COMPUTER_USE_WHEN_LOCKED` | No | `0` | `1` | Keep working when locked: while Computer Use has the computer, its screen does not sleep or lock by itself. A screen locked by hand stays locked, and steps that need the screen say so while the rest goes on. Usually set with `/computer use locked on` or in Settings. |
| `COMPUTER_USE_HUMAN` | No | `0` | - | `1` enables human-like movement and paced typing instead of direct input. Set with `/computer use human on` or Move like a person in Settings. |
| `SANDBOX` | No | `0` | - | `1` runs every command Flash runs in the OS sandbox (sandbox-exec on a Mac, bubblewrap on Linux): it writes only in the folder Flash works in and temp folders, and can't see keys or passwords. Usually set with `/sandbox on` or in Settings. |
| `SANDBOX_AUTO_ALLOW` | No | `0` | - | `1` lets a sandboxed command run without asking in Ask first. Usually set with `/sandbox auto on` or in Settings. |
| `SPARK_EVENTS` | No | `0` | - | `1` lets sparks start the moment a new email, a new iMessage, or a change in a connected MCP server comes in, for the sparks given those under "Start when". Flash looks without the model. Set with `/sparks events on` or under Settings, General, Sparks. |
| `ULTRA_AUTO_ALLOWED` | No | `0` | - | `1` offers UltraAuto as a third mode, beside ask first and autonomous. Usually set in Settings > General > UltraAuto, or by `/auto ultra`, each after a warning. `0` leaves UltraAuto at once. See [UltraAuto](GUIDE.md#ultraauto). |
| `ULTRA_AUTO` | No | `0` | - | `1`, with `ULTRA_AUTO_ALLOWED`, is UltraAuto: autonomous mode, and nothing else asks either (email, iMessages, hires, team chat tools, connector changes, wait commands, Computer Use). System One still reviews each step. Set by the mode button, Shift+Tab or `/auto ultra`. |
| `SYSTEM_ONE` | No | `0` | - | `1` (with `SYSTEM_ONE_MODEL` set) puts System One to work in autonomous mode: a small model that reviews each command and edit before it runs and answers the model's quick questions. Needs Ollama v0.35 or later. Usually set with `/systemone on` or in the web UI's Settings, which check the server's version first. See [System One](../README.md#system-one). |
| `SYSTEM_ONE_MODEL` | No | unset | - | The model System One asks: any model on the server whose capabilities include `decision`, such as `nimble`. Unset, System One stays off until one is picked; `/systemone on` picks the first such model it finds. |
| `WEB_REMEMBER_BROWSERS` | No | `0` | - | `1` keeps browsers signed in to the web UI across restarts of Flash, so after opening the link once a browser opens Flash at its plain address. Usually set under Settings, Security. |
| `FLASH_APPLE_REMINDERS` | No | on, on a Mac | - | `off` keeps reminders Flash sets in Flash instead of Apple Reminders (Settings, General, Siri and Apple's apps). |
| `FLASH_SHORTCUTS` | No | on, on a Mac | - | `off` stops Flash from running your own shortcuts. On, it asks before the first run of each. |
| `FLASH_NO_LOADER` | No | unset | - | `1` skips the robot's face that fills the terminal while Flash starts. It only shows when starting takes longer than a moment, and goes as soon as Flash is ready. |
| `FLASH_NO_DOCK` | No | unset | - | `1` takes the message box and status bar down while Flash works, as it was before you could steer or queue mid-turn. |
| `PROGRESS_EMAIL` | No | `0` | - | `1` emails you a request's milestones as it goes (see the guide's Progress emails). Set with `/email progress on` or under Settings, Email. |
| `PROGRESS_EMAIL_TO` | No | your default address | - | Where progress emails go. |
| `PROGRESS_EMAIL_FROM` | No | your default account | - | Which connected account sends them. |
| `PROGRESS_EMAIL_KINDS` | No | `start,plan,ask,end` | - | Which milestones are emailed. |
| `SHOW_TIPS` | No | `1` | - | While the model is working, a one-line tip about a feature under the spinner (under the message box in the web UI), a new one every 30 seconds. `0` turns them off. |
| `SHOW_STATS` | No | `1` | - | Prints a dim line under each reply with the tokens the turn used, how long it took, the generation rate, and how full the context got. `0` hides it. |
| `VOICE` | No | `0` | - | `1` turns voice mode on at startup: press Enter on an empty prompt to speak, and replies are read aloud. Usually set with `/voice on` rather than by hand. |
| `VOICE_VOSK_MODEL` | No | `parakeet-v2` on a Mac with Apple silicon that has the `parakeet-mlx` package, else `vosk-model-small-en-us-0.15` | - | The model used for listening: Parakeet (`parakeet-v2` in English, `parakeet-v3` in 25 European languages), the most accurate and quickest, on a Mac with Apple silicon only, needing the `parakeet-mlx` package; a Moonshine one (`moonshine-tiny`, `moonshine-small` or `moonshine-medium`), which needs the `moonshine-voice` package; or a [Vosk model](https://alphacephei.com/vosk/models). Downloaded to `~/.flash/models` on first use. |
| `VOICE_LIVE_MODEL` | No | `same` | - | What shows your words as you talk, before the listening model's take their place once you stop: `same` (the listening model itself), `none`, or a quick streaming model: `vosk-model-small-en-us-0.15` (the lightest, on the processor), `moonshine-tiny` or `moonshine-small`. One not downloaded yet is picked in Settings, Voice models, Live words. |
| `VOICE_PRINT_FOR` | No | `answers` | - | What knowing who's talking does, when it is on: `answers` (a voice Flash doesn't know gets a guest's answers) or `wake` (nobody's answers change; the owner's voice wakes Flash on a Hey Flash the listening model half heard, and a voice Flash doesn't know doesn't wake it). Settings, Voice, Who's talking. |
| `VOICE_PIPER_VOICE` | No | `en_US-amy-medium` | - | The voice used for speaking: a [Piper voice](https://huggingface.co/rhasspy/piper-voices), as `locale-speaker-quality`, a Phonon voice, as `phonon-<voice>` (`phonon-harper`, `phonon-maeve`...), the best and quickest, which needs the `ptts` package, or a Kokoro voice, as `kokoro-<voice>` (`kokoro-af_heart`, `kokoro-bf_emma`...), the second best, which needs the `kokoro-onnx` package, or on a Mac a downloaded Siri voice, as `siri-<name>` (`siri-natural.Nora`), which needs Xcode's command line tools. |
| `VOICE_SILENCE_SECONDS` | No | `1.2` | `0.2` | How long you have to stop talking before Flash decides your turn is over. After a whole question or sentence Flash waits a little under half of this; after "umm" or a sentence left open, longer. |
| `VOICE_QUICK` | No | `1` | - | What you say in voice mode is answered without long thinking first, and with the tools a conversation uses, the rest fetched when one is needed. `0` treats it as if you had typed it. Settings, General, Quick answers in voice mode. |
| `VOICE_INTERRUPT_WORD` | No | `interrupt` | - | Word that stops a reply being read aloud when you say it over the top. Matched as a whole word; "stop talking" and "be quiet" always work as well. |
| `VOICE_INTERRUPT` | No | `anything` | `word` | How a reply in voice mode is cut off: `anything` stops it as soon as you talk over it and takes what you said as your next turn, `word` waits for the interrupt word (a terminal always does, unless this is set to `anything`). Settings, General, Interrupting Flash. |
| `VOICE_ALONG` | No | `0` | `1` | `1` lets you talk to Flash while it works in voice mode: a change joins the work, a question is answered at once. Settings, General, Talk to Flash while it works. |
| `FLASH_PLAYER` | No | `all` | `off` | What the player shows, on the page and in paired apps: `all` (every song, other apps' too on a Mac), `own` (only what Flash plays itself) or `off` (no player; music still plays). Settings, Connectors, Music, Show the player. |
| `QUICK_WRITE` | No | `0` | - | `1` has a key you hold type what you say into whatever app you are in. Usually set with Write in any app by voice in Settings. |
| `QUICK_WRITE_TIDY` | No | `1` | - | `0` types what you dictate word for word, ums included. Usually set with Tidy what I dictate in Settings. |
| `CALL_INTERRUPT` | No | `anything` | `word` | The same for calls with sparks: talk over the spark (`anything`), or say the interrupt word (`word`). Settings, General, Interrupting on spark calls. |
| `SPARK_RETRY` | No | `1` | - | `1` has a spark whose model failed try again on its next shift, on its schedule. `0` stops it until you press Try again or give it another model. Usually set with Try again every shift in Settings, Sparks. |
| `SPARK_CALLS` | No | `1` | - | `0` stops sparks from calling you: they are not offered the call and @mention you instead. Usually set with Let sparks call me in Settings, or `/call incoming off`. |
| `TEAM_CHAT_QUICK_REACT` | No | 👍 | - | The emoji a double tap on a team chat message reacts with, in the web UI on a phone or tablet; a second double tap takes it back. Any one emoji. Usually set with Double-tap to react in Settings, Sparks. |
| `TEAM_BRIEF` | No | `1` | - | `0` stops each team's lead from posting a morning brief in its chat as your quiet hours end (or at 8:00 with none set). Usually set with Team morning brief in Settings, Sparks. |
| `DREAMS` | No | `0` | - | `1` has Flash learn a few lessons each night from your ratings and corrections, without retraining, and add them to the system prompt. Usually set with Dream overnight in Settings, Memory, or `/dream on`. |
| `DREAM_AT` | No | `03:00` | - | When the night's dream runs, as 24-hour HH:MM. It still runs up to 5 hours later if Flash was closed then. Usually set with Dream at in Settings, Memory, or `/dream at <time>`. |
| `DREAM_MODEL` | No | `MODEL` | - | The model a dream asks. Set a smaller one to keep the nightly call cheap. |
| `VOICE_NO_SPEECH_SECONDS` | No | `8` | `1` | How long a listening turn waits for you to start speaking before handing the prompt back. This is what ends a hands-free conversation. |
| `VOICE_SILENCE_THRESHOLD` | No | `500` | `0` | Loudness (0-32768) above which audio counts as speech. Raise it in a noisy room; lower it if a quiet voice is missed. |
| `VOICE_INPUT_DEVICE` | No | system default | — | Name (or part of it) of the sound device Flash listens on, e.g. `BlackHole 2ch` to hear through a virtual device. |
| `VOICE_OUTPUT_DEVICE` | No | system default | — | Name (or part of it) of the sound device Flash speaks through, e.g. `Loopback Audio` or `CABLE Input` for a virtual device. |
| `CALL_MIC_DEVICE` | No | `BlackHole 2ch` | — | Virtual device Flash speaks into on calls: the call's microphone. |
| `CALL_SPEAKER_DEVICE` | No | `BlackHole 16ch` | — | Virtual device the call plays into, which Flash listens on. |
| `CALL_MONITOR` | No | `on` | — | Whether you hear calls as they happen: the other side and Flash's voice, played on your own speakers. `off` turns it off. |
| `CALL_MONITOR_DEVICE` | No | your speakers | — | Device you hear calls on. Unset, the Mac's output from before the call (or the default output, on joined calls). Never one of the two call devices above, so the call can't feed back into itself. |
| `VOICE_WAKE_ALWAYS` | No | `0` | - | `1` has the web server listen for "Hey Flash" on the microphone of the computer it runs on, for as long as it runs, with or without a page open, and answer out loud there. The conversation is kept as a chat. Settings, Voice, "Listen even with no page open". |
| (service) | No | off | - | "Hey Flash" with Flash closed: Settings, Voice, "“Hey Flash” with Flash closed" registers `flash --listen` to start at login (a systemd user service or autostart entry on Linux, a launchd agent on macOS, a scheduled task on Windows), listening on this computer's microphone even after Flash is quit. Its conversations are kept as chats. Run `flash --listen` yourself to try it. Only one Flash listens at a time, and a page listening has the microphone first. |
| `VOICE_WAKE_SENSITIVITY` | No | `50` | `0` | How readily "Hey Flash" wakes Flash, 0 to 100. From 80 up it wakes mid phrase; below, only once the words are said in full and the listening model is sure enough of them, surer the lower it is. Lower it if a video sets it off. Settings, Voice. |
| `VOICE_MAX_CHARS` | No | `700` | `80` | Longest reply spoken aloud. Past this the voice stops at a sentence and says the rest is on screen. |

### How much conversation is kept

Flash sizes the history against the model's real context window rather
than a fixed number of messages. The window comes from `NUM_CTX` when
you set one, otherwise from whatever the model's Modelfile pins. Off the
top come the system prompt, the tool schemas, and the room a reply
needs; the history gets a share of what is left.

What falls off the end falls off in whole exchanges: a user message and
every tool call and result that answered it go together, so the model is
never shown a tool result whose call has already been dropped. `/context`
shows what the conversation is currently using, and `/compact`
summarizes it on demand.

### Notes on the voice options

- Every `VOICE_*` option is read when it is used, so `/set` followed by
  `/refresh` changes voice mode without restarting Flash, including
  swapping the voice or the listening model.
- An unreadable value (a typo, a unit like `8 seconds`) falls back to the
  default rather than failing.

- Voice mode needs the `vosk`, `piper-tts`, and `sounddevice` packages.
  The installers add them for every install; `/voice on` prints the right
  command if they are somehow missing, and downloads the two models the
  first time it runs.
- Voice mode listens again after each reply, so a conversation continues
  without a keypress. It stops when you stay quiet for
  `VOICE_NO_SPEECH_SECONDS`, press Ctrl+C, or leave voice mode.
- While a reply is being read aloud, Flash listens for
  `VOICE_INTERRUPT_WORD`. Saying it cuts the reply off and starts
  listening for your next message.
- Saying "voice off" (or "exit voice mode", "stop listening") ends the
  conversation and hands the prompt back, leaving `VOICE` set so Enter
  starts talking again. Typing `/voice off` is what turns the feature off,
  since a dictated slash command cannot reach Flash.
- The models live in `~/.flash/models`. Deleting that directory frees the
  space; the next `/voice on` downloads them again.

### Voice effects mid-conversation

In regular Flash desktop/browser voice mode, say **“Use a deep voice”**,
**“Use a bright voice”**, **“Use a soft voice”**, or **“Use a robot voice”**.
Flash changes how it reads the next replies, without picking a different
installed speaker or asking the chat model. Say **“Reset your voice”** to
return to the default, or **“Use your normal voice”** to stop model-chosen
effects until you reset or leave voice mode. Your choice isn't saved.

Flash can also vary individual lines by itself. For example, ask
“Say one line in a robot voice, then one in a deep voice.” It modulates
the current synthetic voice with pitch, timing, level, and (for the robot
voice) a filtered pulse. This isn't voice cloning or a true whisper.
Only the direct spoken controls are limited to regular desktop/browser
voice chat; model cues are supported when the reply uses Flash's updated
speech engine.

### Letting Flash talk on a call you are on (Google Meet)

In UltraAuto, on a Mac with the loopback devices installed
(`brew install blackhole-2ch blackhole-16ch switchaudio-osx`):

1. Join the call yourself, then in Meet's settings (Audio) set
   **Microphone** to `BlackHole 2ch` and **Speakers** to `BlackHole 16ch`
   (or whatever `CALL_MIC_DEVICE` and `CALL_SPEAKER_DEVICE` name).
2. Tell Flash "talk to my friend", with what you want said.
3. Flash says it is an automated assistant, then listens and answers until
   you tell it to stop, the call goes quiet, or ten minutes pass. It never
   hangs up your call. Switch Meet back to your own mic and speakers after.

While Meet uses those devices you will not hear the call or be heard on it.

### Notes on the numeric options

- All numeric options are clamped to their listed **Minimum**. For example,
  setting `MAX_OUTPUT_TOKENS=10` is treated as `128`.
- Non-integer or empty values fall back to the listed **Default**.

## Switching between local and remote servers

The backend is switched purely with `OLLAMA_HOST`.

### Local (default)

Leave `OLLAMA_HOST` unset, or set it explicitly:

```env
MODEL=my-model:8b
OLLAMA_HOST=http://localhost:11434
```

### Remote server

Point FLASH at another machine running Ollama:

```env
MODEL=my-model:8b
OLLAMA_HOST=http://192.168.1.50:11434
```

Or a server behind a hostname / reverse proxy:

```env
MODEL=my-model:8b
OLLAMA_HOST=https://ollama.example.com
```

When using a remote server:

- Ensure the Ollama server is started with network access enabled
  (for example by setting `OLLAMA_HOST=0.0.0.0:11434` on the **server** so it
  listens on all interfaces).
- Ensure any firewall allows access to the Ollama port (default `11434`).
- Ensure the model in `MODEL` has been pulled on that server.

## Remote speech processing

Flash can keep conversations on the main computer and use a second computer
for transcription, text-to-speech, or both. This is off by default, and is
separate from a remote chat model and from pairing a Watch or iPhone.

**Use only a server you trust.** Remote transcription sends the finished
microphone recording; remote text-to-speech sends the text Flash is about to
read, which may contain personal information. The server can see or retain
that material even though the connection uses HTTPS. Flash does not send
chat history, attachments, login tokens, or speaker profiles to the worker.

### Set up in Flash (no terminal or config files)

On the faster computer, open **Settings → General → Remote speech**. Set up
local voice models if needed, choose **Local network** or **Tailscale**, then
select **Start sharing**. Flash creates a private TLS speech-only listener on
the chosen interface and fills its address automatically. Choose **Copy
connection code**; it includes the separate, revocable key and the certificate
that the client verifies. You can also enter an existing private HTTPS address
that already reaches the Flash host. Sharing does not create a public tunnel
or change your network, including firewall settings.

On the main computer, open the same Remote speech settings, paste the
connection code under **Use another Flash**, select Listening and/or Speaking,
and confirm you trust the other computer. **Test connection** checks the key,
HTTPS and whether the models are ready without sending speech. **Connect**
saves the settings and applies them immediately. **Disconnect** returns to
local speech; **Stop sharing** (on the other computer) revokes its key.

Both computers must be on the same local network or connected to the same
Tailscale network with permission to reach each other. Keep the faster
computer's Flash host running. A firewall may ask you to allow the private
connection; Flash does not change it or expose your chat server publicly.

### Set up from a terminal

On a headless or SSH-connected speech computer, run:

```bash
flash speech share --network tailscale
```

Use `--network lan` for the local network, or leave it out to prefer
Tailscale automatically. Flash offers to install any missing speech
packages and downloads the models. It prints a private connection code.
If Flash's web host is running, it shares from that host; otherwise the
speech-only worker starts in the background, so an SSH logout is fine.
For a foreground worker with progress/errors, run `flash speech serve`.
There is no need to configure Tailscale Serve or edit the environment file.

On the main computer, paste the code into Settings → General → Remote
speech, or run `flash speech connect` and paste it at the private prompt.
Choose only one direction with `--speech-mode stt` or `--speech-mode tts`.
The terminal setup controls desktop and browser voice mode, just like Settings.

- `flash speech status`: show whether speech sharing and remote speech are on.
- `flash speech code`: show the running private speech connection code again.
- `flash speech test`: test a saved connection without sending speech.
- `flash speech stop`: stop sharing on the server and revoke the code.
- `flash speech disconnect`: return the client to local speech.
- `flash speech prepare`: install and download local speech models ahead of time.

### Speech fallbacks

Under Settings → General → Remote speech, connect a primary server.
Paste a second server's code, choose listening/speaking, confirm trust, and
select **Add code as fallback**. Move the choices up/down to set the order.
Local speech is the default final fallback; install local voice models
to use it, or remove it. Only selected, explicitly trusted servers receive
speech. Failed remote routes are retried after a short cooldown; a valid
empty transcript (silence) does not trigger failover. Streaming partial
transcripts and wake word stay local.

From the CLI:

- `flash speech add-fallback [--speech-mode stt|tts|both]`: privately pair
  another speech server without replacing the primary.
- `flash speech fallback-local`: add local speech as a fallback.
- `flash speech fallbacks`: list saved fallback order.
- `flash speech move-fallback --fallback-index 2 --direction up`: reorder.
- `flash speech remove-fallback --fallback-index 1`: remove a fallback.

Disconnect removes the primary and saved fallback connections. Speech
then runs locally.

### Standalone worker (advanced)

1. On the faster computer, install this version of Flash's voice dependencies
   and choose its speech models using the usual Flash settings. If those
   models aren't downloaded yet, run `python -m flash.speechworker --setup`.
2. Generate a long, random, dedicated key (for example,
   `python -c 'import secrets; print(secrets.token_urlsafe(32))'`).
   Set `FLASH_SPEECH_WORKER_KEY` on that computer, then start
   `python -m flash.speechworker`. The worker only listens on
   `127.0.0.1:7434` and provides speech endpoints, not the Flash chat app.
3. Give the worker a private HTTPS URL. For example, on that machine run
   `tailscale serve --https=8443 http://127.0.0.1:7434`, using a free port
   and an HTTPS-enabled tailnet. Keep access limited to your devices. Do not
   use Funnel. Leave the existing Flash app tunnel and its port unchanged.
4. Add the settings below to the main Flash computer's config or launch
   environment, then restart Flash. Enable either direction independently.

```dotenv
FLASH_REMOTE_SPEECH_URL=https://speech-computer.example.ts.net:8443
FLASH_REMOTE_SPEECH_KEY=<the same dedicated speech-only key>
FLASH_REMOTE_STT=1
FLASH_REMOTE_TTS=1
```

This applies to desktop and browser voice mode and clients of the web host's
voice endpoints, not to terminal listening. With remote transcription, live
partial captions are off; only the finished recording is sent. Wake word and
speaker verification remain local. With remote synthesis, the worker's
configured voice is used. A failed worker request is shown as an error, not
retried on an unconfigured service. Network delay can make a distant worker
slower than using a local model.

## Verifying the active configuration

Inside FLASH, run:

```FLASH
/model
```

This prints the active model and the Ollama host FLASH is connected to.
