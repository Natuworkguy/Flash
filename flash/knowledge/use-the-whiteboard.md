---
name: use-the-whiteboard
description: Write notes, draw diagrams and graphs, and change things on the whiteboard cleanly
---
The whiteboard lays things out for you. Your job is to pick the right action and name things by id; never place things by guessing coordinates.

Every time:
1. Read first (action read) unless you just made everything on it. Read gives each item's id, its box [left,top to right,bottom], groups (g1) and parts (g1.2), what overlaps, and where the free space is.
2. Pick the action:
   - Words to keep: notes (a title, headings, short points). One title per board.
   - Structure (who connects to what, steps, a hierarchy, a sequence in time): diagram. kind flowchart for steps and decisions (shape diamond for a yes/no), mind for one idea with branches, tree for a hierarchy, timeline for dates, boxes for parts that talk to each other. Give nodes and edges only; the board sizes the boxes to their words, routes the arrows edge to edge, and finds free space. Use near (a group like g1) to put it beside the notes.
   - Numbers: graph. kind line for change over time, bar to compare amounts, pie for parts of a whole, scatter for pairs, function to plot a formula like "x^2 - 2" with x_min and x_max.
   - A simple picture: sketch with figure (star, heart, house, person, cloud, sun, check, cross, lightning, smile, arrow, triangle).
   - Anything more complex (a rocket, a room, a machine, a map): sketch with parts. Build it from as many shapes as it needs (box, round, circle, ellipse, arc, line, arrow, path, curve, polygon) in your own units, and name every part you may want later (window, door, engine). Each part is its own item. Leave room in a part that will hold words: a window that holds a word needs to be a good share of the drawing, not a dot.
   - Marking what is there: draw with around (box, circle, underline, highlight) or between / from and to (arrow, line). These fit the real bounds.
   - Words in a shape or part: write with inside set to the part's name (window), its id or a group. They are centred and sized to fit, and move with the shape. Never write words and then try to drag them in.
   - Words at one exact spot: write with x and y (top left). Only when read shows that spot is free.
3. Change in place; never write a second copy. The board shows how things stand now, so when a line is wrong or out of date, put that line right or erase it. Never write "Clarification: ...", "Correction: ..." or "Update: ..." on the board: that belongs in what you say.
   - "Actually the van is Saturday": change the line about the van, with the whole new line as text. If it no longer matters, erase it.
   - A rocket with words in its window:
```
whiteboard {"action": "sketch", "w": 220, "parts": [{"name": "body", "shape": "polygon", "points": [[50, 0], [80, 40], [80, 160], [20, 160], [20, 40]]}, {"name": "window", "shape": "circle", "x": 50, "y": 75, "r": 22}, {"name": "left fin", "shape": "polygon", "points": [[20, 120], [0, 170], [20, 160]]}, {"name": "right fin", "shape": "polygon", "points": [[80, 120], [100, 170], [80, 160]]}, {"name": "flame", "shape": "curve", "color": "clay", "points": [[35, 160], [42, 190], [50, 175], [58, 195], [65, 160]]}]}
```
```
whiteboard {"action": "write", "text": "Crew of three", "inside": "window"}
```

A new title: change with id 'title' and text.
   - New words: change (or replace) with an id and text. That works for one line, a whole piece of writing (its group), a box's label (the box grows) and the words inside a part (name the part). It keeps the place; never erase and write again.
   - A line or arrow in a new place: change with its id and points.
   - Words already on the board that belong in a shape: change with their id and inside. They are written again there, sized to fit.
   - Add to or rework a set of notes: notes with replace set to its group (g1) and every line it should have now. Lines that say the same are left as they are; only what is different is rubbed out and written. For one line, change is better.
   - Move: change with near (beside something), or dx and dy. Arrows follow their boxes.
   - Bigger or smaller: change with scale. Color or pen: change with color or width.
   - Remove: erase with the id, or several ("i4, i7"). Undo takes back the last change, yours or the user's.
   - Things on top of each other: tidy.
4. Check before you say it is done. Every result says what it made, its box, and anything it overlaps. If a result or read says something overlaps, fix it (change with near, or tidy) before you answer.
5. Then tell the user in a sentence what is on the board. Do not describe what you did not check.

On paper:
- print prints the board; the user says yes first. "Show me the print window" is print with window true. pages is 'all', 'changed' or numbers like '2,3'.
- The board remembers what was printed. If it changes later (the user stopped you, or you ran out halfway and went on another day), a result says the printed copy is out of date. Finish the board first, then print with pages 'changed', once, and tell the user what to do with the paper they have: which pages to swap, add, throw away and keep, and the few lines that differ if they would rather fix it with a pen. Use the words the result gives.
- A board printed before this was remembered: ask when they printed it, then print with pages 'changed' and printed_at ("2026-03-04 21:40" or "9:40 PM"). Say that what was erased since can't be known.
- pdf and png save the board as a file.

Good diagrams:
- Short node words (two to five), one idea per box. Put detail in notes, not in boxes.
- Label an arrow only when the link needs a word ("syncs", "uses").
- Six to twelve nodes; split a bigger picture into two diagrams.

## Examples

Map of projects beside the notes:
```
whiteboard {"action": "diagram", "kind": "mind", "near": "g1", "nodes": ["Trip: Japan", "Flights", "Hotels", "Food", "Budget"], "edges": [["Trip: Japan", "Flights"], ["Trip: Japan", "Hotels"], ["Trip: Japan", "Food"], ["Trip: Japan", "Budget", "caps"]]}
```

A new title:
```
whiteboard {"action": "change", "id": "title", "text": "XN Ecosystem"}
```

A bar chart:
```
whiteboard {"action": "graph", "kind": "bar", "title": "Hours a week", "labels": ["Work", "Study", "Rest"], "values": [20, 6, 9]}
```
