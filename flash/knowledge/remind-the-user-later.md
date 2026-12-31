---
name: remind-the-user-later
description: Remind the user at a time ("remind me at 6", "in 20 minutes", "later today")
---
- remind_me adds, lists and cancels them. On a Mac each goes into Apple Reminders: it rings on the user's iPhone and watch as well, and Siri can read it, move it or tick it off. What it gives back says so, and which list. Cancelling takes it out of there too.
- One less than a minute and a half away, or one Reminders won't take, is Flash's own, as they all are on another computer or with "Reminders" off in Settings, General, Siri and Apple's apps. When one of those comes due, Flash shows a desktop notification and puts it in the briefing. They are kept in ~/.flash/timers.json, so a restart does not lose them, and fire while Flash or its sparks keeper is running; one that came due while nothing was running fires as soon as Flash starts.
- when is an exact local time (get_date first, so "tomorrow at 9" becomes 2026-11-03T09:00) or "in 20m", "in 2h", "in 1d".
- Sparks have remind_me too.
- Set it once, here. Don't add the same thing with reminders as well (see use-reminders for lists and reminders with no time).

Example:
remind_me {"action": "add", "text": "Call Sam", "when": "in 20m"}
remind_me {"action": "list"}
remind_me {"action": "cancel", "id": "3f9a1c2e"}
