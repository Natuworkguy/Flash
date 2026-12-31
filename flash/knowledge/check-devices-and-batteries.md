---
name: check-devices-and-batteries
description: Say what is connected and how charged, the Mac, AirPods and other Bluetooth devices, the Apple Watch
---
- devices is read-only. On a Mac it gives the Mac's battery (or that it has none and is on power), the network it is on, and the Bluetooth devices connected now with their battery where macOS knows it (AirPods give left, right and case).
- The case of AirPods: headphones case says when it was last seen near the Mac, how full it is and whether its lid is open, once the user turned "Use the case as a button" on. headphones ring_case is for "ring my case": only Find My can play a sound on it, so it opens Find My, and the sound still has to be pressed there. Not every case has a speaker.
- The paired Apple Watch sends its battery when Flash is opened on it, so devices says its level and when it was last heard from; an old time means the level may have changed.
- Off a Mac, only the watch is reported.

Example:
devices {}
