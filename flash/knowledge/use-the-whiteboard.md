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
   - A picture: sketch with figure (star, heart, house, person, cloud, sun, check, cross, lightning, smile, arrow, triangle), or strokes in any units for your own.
   - Marking what is there: draw with around (box, circle, underline, highlight) or between / from and to (arrow, line). These fit the real bounds.
3. Change in place; never write a second copy:
   - A new title: change with id 'title' and text.
   - New words for one line or box label: change with its id and text. A box grows to fit.
   - Rewrite a whole set of notes: notes with replace set to its group (g1).
   - Move: change with near (beside something), or dx and dy. Arrows follow their boxes.
   - Bigger or smaller: change with scale. Color or pen: change with color or width.
   - Remove: erase with the id. Undo takes back the last change, yours or the user's.
   - Things on top of each other: tidy.
4. Check before you say it is done. Every result says what it made, its box, and anything it overlaps. If a result or read says something overlaps, fix it (change with near, or tidy) before you answer.
5. Then tell the user in a sentence what is on the board. Do not describe what you did not check.

Good diagrams:
- Short node words (two to five), one idea per box. Put detail in notes, not in boxes.
- Label an arrow only when the link needs a word ("syncs", "uses").
- Six to twelve nodes; split a bigger picture into two diagrams.

## Examples

Map of projects beside the notes:
```
whiteboard {"action": "diagram", "kind": "mind", "near": "g1", "nodes": ["Flash: AI brain", "Flash Bot: voice", "Isola: live view", "Ember: watch ideas", "Riptide: studio"], "edges": [["Flash: AI brain", "Flash Bot: voice"], ["Flash: AI brain", "Isola: live view"], ["Flash: AI brain", "Ember: watch ideas"], ["Flash: AI brain", "Riptide: studio", "MCP"]]}
```

A new title:
```
whiteboard {"action": "change", "id": "title", "text": "XN Ecosystem"}
```

A bar chart:
```
whiteboard {"action": "graph", "kind": "bar", "title": "Hours a week", "labels": ["Flash", "Isola", "Riptide"], "values": [20, 6, 9]}
```
