# Handoff, Dec 18

## Done (on dev)

- "add a setting to let flash use my computer when its locked": 9c15b36.
  Settings, Computer Use, "Keep working when locked" (`COMPUTER_USE_WHEN_LOCKED`,
  `/computer use locked on`). While Flash has the computer, the screen is kept
  from sleeping or locking by itself (caffeinate -d -i on a Mac,
  systemd-inhibit on Linux, SetThreadExecutionState on Windows). A screen
  locked by hand stays locked: nothing can click or type past a lock screen,
  and Flash never keeps or types the password. Screen steps on a locked screen
  raise a clear error, and the model goes on with commands, files, opening
  apps and scripting. Code: flash/computeruse.py (when_locked, screen_locked,
  _hold_awake, _let_sleep, check in do()). Tests:
  tests/test_computer_use_locked.py.

## Not started: no code written yet

- "add skydive ... like a REALLY fast way to use computer use that works while
  i'm still speaking". Keep the other product's name out of code and commits.

  What that feature does: the model watches a live feed of the screen and hears
  the user's voice as it streams in. It starts the first step before the user
  finishes the sentence, takes corrections mid-task, and stops at Esc pressed
  twice or when the user moves the mouse. It stops for review before sending a
  message or deleting files.

  Plan for Flash, called "Act while I talk", under Settings, Computer Use:
  1. Page voice mode (flash/web/index.html: listenOnce, hearLive, voiceLoop,
     speakAsItComes) already streams words while the user talks
     (/api/voice/live, `turn.partial`). With the setting on, when the live
     words grow by a settled clause (a pause of at least 0.5 s inside the turn,
     or "and", "then", "and then"), send that clause at once. The first clause
     starts the reply (`/api/send`). Each later clause goes as a steer (mode
     "steer", which Session.send hands to the model at its next step).
  2. When the turn ends and `/api/voice/hear` returns the final words, send
     only what was not covered as a last steer ("What I said in full: ...").
     Do not start a second reply for the same words.
  3. Speed: for these replies, force computer use fast mode (elements by name,
     several actions a step, one screenshot after them), and keep screenshots
     small.
  4. The computer-use yes: ask once per voice session instead of every reply,
     and say so in the setting's text. Sends, payments and deletes keep their
     own asks.
  5. Stop: the user's speech takes priority (a new clause steers), and the stop
     keys and moving the mouse still take the computer back.
  6. Tests: a page test for the setting row and the clause splitter; a web.py
     test that a steer during a computer-use turn reaches the model.

## Rules

Commits authored and committed by "Nathan C.
<149914029+Natuworkguy@users.noreply.github.com>", unsigned
(commit.gpgsign=false), no co-author trailer, no other brands named in code
or commits. Push to dev without asking. Full suite:
`python -m pytest -q -p no:cacheprovider`.
