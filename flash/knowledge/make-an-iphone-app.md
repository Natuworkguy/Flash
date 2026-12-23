---
name: make-an-iphone-app
description: Make, change, fix or test an iPhone app with Xcode: from an idea to one you built, used and checked
---
The goal is an app you have used yourself, not code that compiles. Go round this loop until a check comes back clean.

1. See what is here: `setup`. If something is missing, tell the user exactly what, and the step. Xcode is theirs to install. A simulator you may offer, and `install_simulator` asks them. Never install either with a command.
2. Say up front what they will meet on their own iPhone. `new` and `setup` say it: with a free Apple account the app opens for 7 days, then is installed again, and push, iCloud, CarPlay and Apple Pay are out (Shortcuts and Siri through App Intents work). Don't design around those.
3. A new app: `new` with its name. An app they have: `schemes` on its folder, read its code first, and keep to how it is written.
4. Write it in SwiftUI, a file for each screen, in the app's folder. A file there is in the project at once, so never edit the .xcodeproj. The name, version, permissions and signing are lines in App.xcconfig: an app that uses the camera, the microphone, photos or location without its reason there closes by itself.
5. Give every button a name people would say (`Button("Add", systemImage: "plus")`, or `.accessibilityLabel`). You find things by those names, and so does VoiceOver.
6. `build`. Errors come with their file and line: fix the first ones, since later ones often follow from them, and build again. Never hide an error by deleting the feature.
7. Use it: `use` with steps, as the user would, for the thing the app is for. Look at the picture each time, not only at the names. Try the empty screen, a long name, a wrong entry, leaving halfway and coming back.
8. Write tests for what you used: the logic in the Tests folder (Swift Testing), the main path in the UITests folder.
9. Draw it an icon: a 1024 by 1024 .svg or .html page with one bold shape on a full background, no text, no rounded corners (iOS cuts them). Then `icon`, and look at it on the Home Screen.
10. `check` with the same steps, and `after` with what it should have kept. It tries first open, opened again, dark, larger text, no network, a small and a large phone, Apple's accessibility check and the app's own tests. Fix what fails, then check again.
11. Tell the user what you tried and what came of it, in a few lines, with the pictures that show it (send_image). Say what was not tried. If it never ran here, say that and nothing more hopeful.

On their own iPhone: `run` with target iphone. Before you do, tell them the notes it gives. The first time they turn on Developer Mode and trust the account on the phone themselves.

When something goes wrong:
- It closes by itself: `crashes` has the line. Fix that line, not the symptom.
- It stops answering: `backtrace` while it is stuck. Work on the main thread is the usual cause.
- "Nothing on screen goes by": look with no steps and use the name or the #number you see. A thing with no name needs a label in the code.
- A step is slow to settle: something keeps moving. An animation that never ends does that.

Look for in every picture: text cut off with dots, dark text on dark, things under the keyboard, on top of each other or against the edge, and a screen that is blank while it loads.

Pitfalls:
- The simulator is not a phone: no camera, no real notifications, and it is faster. Say what still needs a real one.
- A test that only checks that the app opens proves little. Check what the user would notice.
- `check` with no steps only tries the first screen.

## Examples

```
xcode {"action": "setup"}
```

```
xcode {"action": "new", "name": "Water Log"}
```

Build it, open it and look.
```
xcode {"action": "use", "project": "WaterLog", "scheme": "WaterLog"}
```

Use it as a person would.
```
xcode {"action": "use", "steps": [{"tap": "Add"}, {"type": "Cold tea", "into": "Drink"}, {"tap": "Save"}, {"expect": "Cold tea"}]}
```

```
xcode {"action": "icon", "project": "WaterLog", "path": "icon.svg"}
```

Try it every way, and that it keeps what was added.
```
xcode {"action": "check", "project": "WaterLog", "scheme": "WaterLog", "steps": [{"tap": "Add"}, {"type": "Milk", "into": "Drink"}, {"tap": "Save"}, {"expect": "Milk"}], "after": [{"expect": "Milk"}]}
```

```
xcode {"action": "run", "project": "WaterLog", "scheme": "WaterLog", "target": "iphone"}
```
