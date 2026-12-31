# Siri and the wake word

Ideas for working with Siri on Apple devices, and why "Hey Siri" and "Alexa" are so much better at hearing their wake word than Flash, with what Flash does and could do about it.

## Why Siri and Alexa hear their wake word so well

Flash listens for "Hey Flash" with Vosk, a general speech recognizer, held to a short list of phrases. It then hears the last few seconds again, freely, to check the name is really in them. Siri and Alexa work differently in five ways.

1. **A detector made for the phrase.** Apple and Amazon each train a small neural network on hundreds of thousands of recordings of exactly "Hey Siri" or "Alexa", said by many voices, in many rooms, at many distances. It scores every 10 ms of sound continuously. A general recognizer has never been taught the phrase as one thing. It has to build it out of words and wait for a pause before it decides.
2. **Two stages.** A tiny, always-on first stage (on the iPhone it runs on the motion coprocessor) passes anything likely to a much larger second model. Alexa sends the moment to the cloud for a third check before it answers. Each stage can be tuned to be generous, because the next one catches its mistakes.
3. **Your voice.** Setting up "Hey Siri" asks you to say it five times. Apple keeps a profile of your voice and checks every wake against it, which is why it rarely wakes for someone on TV.
4. **Hardware that cleans the sound first.** Several microphones steer toward the speaker (beamforming). The device takes its own speaker's sound out of what it hears (echo cancellation), and loudness is evened out before the detector ever runs.
5. **Tuning on enormous amounts of not-the-wake-word.** Thresholds are set against thousands of hours of TV, music and conversation, so false wakes are counted and pushed down to a few a week.

## What Flash does now

- **The listening model, held to the phrase**, then a second free hearing to confirm (the two-stage idea from item 2).
- **Your voice, new.** Settings, Voice, "Your voice", Teach it: say the wake word four times. Flash keeps how you say it (MFCC templates in `~/.flash/wake_voice`) and compares what it hears against them with dynamic time warping. A very close match wakes Flash even when the listening model missed the phrase. A fairly close one stands in for the free hearing when a noisy room drowned it out. Nothing is downloaded and nothing leaves the computer. See `flash/wake_voice.py`.
- **Browser clean-up.** The page asks the browser for echo cancellation and noise suppression on the microphone (item 4, in software).

## What could come next

- **A real wake-word detector.** openWakeWord's approach fits Flash: a fixed, shared speech-embedding model (about 1 MB, ONNX) and a tiny classifier on top, trained per wake word. The classifier can be trained on this computer from **synthetic speech**: Flash's own voices (Kokoro, Phonon, Siri's) say the wake word thousands of ways, mixed with room noise, music and other speech. This is how openWakeWord makes custom words without anyone recording them. It would replace the Vosk grammar as the first stage, scoring every 80 ms, with the free hearing and your voice as the later stages.
- **Learning from mistakes.** When you cancel straight after a wake, keep those seconds as a "not the wake word" example. When you say it twice in a row, keep the first as a missed one. Retrain the classifier or retune the thresholds weekly.
- **A level-evener before the detector** (automatic gain control), and a simple voice-activity gate so nothing is scored in silence. That saves power and avoids false wakes on hiss.
- **Not listening to itself.** While Flash is speaking, subtract its own output from the microphone, or at least raise the threshold.

## Siri and Apple's apps

Flash is meant to sit inside what somebody already does with Siri, not beside it: one thing to ask, and each part done where it belongs.

### Asking Flash through Siri

`flash/siri_actions.swift` holds what Siri, Shortcuts and Spotlight can ask of Flash: ask it anything, check whether it is done, stop it, tell a spark, get the briefing, run a flow, control what it plays, open a chat. The same file is in the iPhone app and the watch app, so all three take the same words. Asked again within five minutes, it is the same chat. When Flash needs a yes or no on the way, Siri asks for it and hands it back, on an unlocked device only. Siri gives an action half a minute, so a long job ends with "You'll get a notification when it's done".

- **On an iPhone with iOS 27.3 and Apple Intelligence**, Siri picks these by itself from what is said, in any words ("have Flash find the invoice I saved on Friday, then text it to Sam"). The app has to be built with Xcode 27.3 or later; a free developer account will do.
- **On a watch, an older iPhone and a Mac**, they answer to phrases: "Hey Siri, ask Flash", "Is Flash done", "Stop Flash", "Get my Flash briefing".
- **On a Mac** they are built into Flash.app when there is an Xcode: only Xcode makes the list of an app's actions that macOS reads (`_siri_build` in `flash/launcher.py`). Without one, or when Xcode won't, Flash.app is the window alone, as before, and Settings, General, Siri and Apple's apps says what is missing. What Xcode said is in `~/.flash/siri-build.log`.

Spotlight finds chats by title and by the last thing Flash said in them. Private chats, archived ones and any about the user's health are left out (`chats-brief` in `flash/web.py`).

### What Flash hands to Apple's apps

- **Reminders.** "Remind me at 6 to call Sam" goes into Apple Reminders on a Mac, so it rings on the iPhone and watch too and Siri can move it or tick it off. Flash rings it itself only when Reminders won't take it, or when it is less than a minute and a half away. `FLASH_APPLE_REMINDERS=off` keeps them all in Flash.
- **Timers** go to the Mac's Clock (`flash/sysclock.py`), and to the iPhone's own.
- **Calendar.** The Calendar app, read and added to (`flash/calendars.py`).
- **Shortcuts.** The user's own shortcuts are a tool Flash can use (`flash/mac_shortcuts.py`): scenes in the Home app, a Focus, a note, any app with Shortcuts actions. Each is asked about before its first run, and every time when it is handed words. `FLASH_SHORTCUTS=off` turns it off.
- **Voices and hearing.** Siri's own voices can speak Flash's replies (`flash/siri.py`), and the "apple" listening model is the one behind dictation (`flash/apple_listen.py`).

### Not talking over each other

"Hey Siri, ask Flash about my flight" has Flash's name in it. Flash hears the few seconds again freely, and when the name comes after Siri's it stays asleep: Siri asks it (`_after_siri` in `flash/voice.py`). "Hey Flash" said after that still wakes it.

### What Apple leaves to itself

- No app can start Siri or hand it a request. Flash uses Apple's apps instead, and Shortcuts for the rest.
- No app can replace Siri or answer to "Hey Siri" itself. The side button can start another assistant only in Japan.
- Siri picks up a request that doesn't name Flash only while Flash is in front, has a Live Activity up, or was just used in the same conversation.
- Siri picking an app's actions by itself isn't in the EU on an iPhone or iPad, nor in mainland China, nor on a watch.
