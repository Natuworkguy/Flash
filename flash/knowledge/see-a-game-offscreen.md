---
name: see-a-game-offscreen
description: Look at a Kiln game (Open Road) as pictures without opening a window or taking focus
---
tools/offscreen_render.py in the Kiln project runs a game with no window, no focus and no sound, and saves PNG frames from a short JSON script. Use it to check how a change looks, or to answer "what does it look like" without disturbing the user.

1. Write a script: {"size": [960, 540], "settings": {"map": "airport", "hour": 14}, "steps": [...]}. Steps run in order: {"console": "map airport"} (any console command), {"wait": 2}, {"hold": ["f", "run"], "seconds": 3}, {"press": "talk"} (E is talk, F is exit), {"walk_to": [x, z], "run": true}, {"onfoot": true}, {"teleport": [x, y, z], "heading": 90}, {"hour": 21}, {"camera": {"pos": [x, y, z], "look": [x, y, z]}} (a fixed camera; "game" gives the game its own back), {"shot": "name"}, {"report": true}.
2. Run it with Kiln's own Python: ~/Desktop/Projects/Kiln/.venv/bin/python ~/Desktop/Projects/Kiln/tools/offscreen_render.py script.json --out DIR (add --hud to paint the HUD over the pictures, --size WxH to change the size; --json '{...}' takes the script inline).
3. Read the output: each picture is a line "SHOT <path>"; the last line is "DONE <n> shots" or "FAIL <reason>". Open the PNGs with view_image if the model can see images; otherwise say plainly that you could only check pixel values.
4. The game it opens is Open Road.kiln (found in Downloads/assets, Downloads or ~/.kiln/games; --pack names another file, --dir an unpacked copy). The first run unpacks it into ~/.kiln/cache/offscreen/. A run takes 10 to 40 seconds.
5. Aircraft models are read from the user's X-Plane 11 install at run time and are never copied into the game or the pictures' source files.

Example: pictures of the Riverside terminal at night.
{"settings": {"map": "airport"}, "steps": [{"console": "time 21"}, {"camera": {"pos": [0, 14.7, 492], "look": [0, 14, 470]}}, {"shot": "hall"}]}
