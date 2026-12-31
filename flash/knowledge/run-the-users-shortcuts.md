---
name: run-the-users-shortcuts
description: Run the user's own Apple Shortcuts on their Mac for what no other tool reaches (Home scenes, a Focus, Notes)
---
- shortcuts list shows their names. run runs one by its name; input hands it text, only when it takes some. What it gives back comes back as text.
- Good for what other tools can't do: scenes and accessories in Apple's Home app, turning a Focus on, adding to Notes, and any app that gives Shortcuts an action.
- The user is asked before a shortcut runs for the first time, and every time when it is handed text. A no means do not try again.
- Nothing fits? Say which shortcut would do it and give the steps to make one: open Shortcuts, press +, add the action (say, Control Home), name it the way they would say it. From then on both you and Siri can run it by that name.
- Only on a Mac, while Shortcuts is on in Settings, General, Siri and Apple's apps.
- Don't use a shortcut for what a tool of yours does already: timers, reminders, calendar events, music, messages.

Example:
shortcuts {"action": "list"}
shortcuts {"action": "run", "name": "Good Night"}
