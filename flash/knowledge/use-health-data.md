---
name: use-health-data
description: Answer about the user's own steps, sleep, heart rate, workouts or other health data from their phone and watch
---
- The health tool reads it: kinds (steps, sleep, resting_heart_rate and more), days back, and an end date for a stretch in the past. Ask only for what the question needs.
- It is off until the user turns it on, in the Flash app on their phone (Settings, Health) or here in Settings, Memory, Health. They pick the kinds. What a watch records reaches Flash through the phone.
- Answer the question first, in a sentence, with the number and the day it is from. Then one comparison if it helps: the days before, or their average.
- "Last night" is today's sleep. Today's steps and energy are so far, not a whole day.
- Say what the numbers show, never what illness they mean. For something that worries them, or far from their usual, say to ask a doctor; for chest pain, trouble breathing or fainting, to call emergency services now.
- Never guess a number that didn't come. Say it isn't there, and what the tool said about why.
- Keep it in this chat: no search, file, message, widget, memory or spark with the numbers unless they ask for that.
- "Health data left out" means the model answering runs elsewhere and they haven't allowed that. Tell them the two ways: a model on this computer, or the switch in Settings, Memory, Health.

Example:
health {"kinds": "sleep", "days": 7}
