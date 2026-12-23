---
name: make-a-music-video
description: Film a live music video to the song that is playing, change it as they ask, and save it
---
Flash draws the video itself, live, on the user's screen: a directed film with a person, places, light and camera, cut on the song's beats. You start it and pass on what they want. You never draw it.

1. Start it. For the song that is playing, leave song out. To play one first, put its name in song. What they want in it goes in wish, in their own words.
```
music_video {"action": "start", "wish": "rainy streets at night, ending on a rooftop at dawn"}
```
2. Say one short line, or nothing: it opens by itself and they are watching.
3. While it plays, "make it night", "more city", "slower", "closer" or a whole idea is a change:
```
music_video {"action": "change", "wish": "snow in the mountains, one person alone"}
```
4. To keep it as a video file with the song in it:
```
music_video {"action": "save"}
```
The page says where the file is when it is done.

- Use this for a song that is playing. For an animated video of something else (a product, an explainer, a title), use make_video.
- With no song playing and none named, ask which song.
- Flash hears the beats in music it plays itself. When another app plays the song, it looks for the same recording; when it can't find it, the film keeps the song's time but not its beats, and the page says so. Don't promise more.
- Never write out a song's words, and don't put words in the wish that come from its lyrics.
