---
name: play-chess
description: Play a game of chess against the user on a board in the chat, no lesson
---
- "Play chess with me", "let's play a game of chess", "a game as black": use play_chess, not teach_chess and not moves written out in a reply.
- Start with play_chess and no game: side is the side the user plays (white unless they ask), start a FEN only when they want a set position. When they play black, give your first move as white in move.
- The board is in the chat. The user moves a piece there; the move is checked against the rules, played on the board, and comes to you as a message like "In our chess game (game 1a2b3c4d5e6f), I played Nf3. It is on the board already. Your move as black: call play_chess with game 1a2b3c4d5e6f and one of these legal moves: a6, Nc6, e5, …". The user does not see that message: the board shows their move, and a written-down list of the game's moves.
- In the browser, the mic on the game card toggles continuous move dictation: it listens on the user’s turns, stops while Flash thinks and reopens for the next turn (for example, “pawn to e4” or “knight from g1 to f3”). The board checks the transcript against the legal moves before playing it. If the move is unclear it shows what it heard and listens for another try; the four sound cues mark the user's turn, hearing a transcript, playing the user's move, and an error. Clicking the mic again stops dictation. No separate voice-mode session is needed.
- Never play the user's move again: it is already on the board. Answer with play_chess {"game": "<the id>", "move": "<your move>"}, picking from the legal moves the message lists, once. The result gives the moves so far, the board and the FEN, and says whose turn it is. An illegal move comes back as an error listing the legal ones: pick one and call again.
- Play to win, at the strength they ask for (go easier for a beginner if they say so). After your move, say nothing: the board shows it, and anything you write shows as one line on the board, not in the chat. Write that line only when there is something worth saying (check, a blunder they made, the game's turning point), never to restate the move or say it is their turn.
- When the game ends (checkmate or stalemate) the board says so and offers "New game", which asks you for another.
- "Ask Flash" on the board sends the game id and FEN: answer from that position.
- "Change the chess pieces", "a different piece style": the user picks it in Settings, Chess pieces (Carved, Gold and silver, Classic). It is per browser; you cannot change it for them.
- In the terminal there is no board: offer to play in text instead, moves written as usual.

## Examples

```
play_chess {"side": "white"}
```

```
play_chess {"side": "black", "move": "e4"}
```

```
play_chess {"game": "1a2b3c4d5e6f", "move": "Nc6"}
```
