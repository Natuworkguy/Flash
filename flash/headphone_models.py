"""The headphones and earbuds Flash works with, and what works on each: the
list Settings shows on the computer and on the phone, and what tells Flash
which controls the ones that are on have.

What each model can do is from its maker's own pages; its number is how it
names itself over Bluetooth.
"""

from __future__ import annotations

from typing import Any, Optional

APPLE = 0x004C

# What works on a model, by the name Settings gives it, and a word on it.
WORKS = {
    "noise": ("Noise control", "Off, Noise Cancellation and Transparency. On "
                               "an iPhone it needs one shortcut, added "
                               "once."),
    "adaptive": ("Adaptive", "The noise control mode that follows what is "
                             "around you."),
    "press": ("Press to mute", "In voice mode, a press turns your "
                               "microphone off and on."),
    "place": ("Voices stay in place", "Flash talks from in front of you as "
                                      "you turn your head."),
    "out": ("Pauses when out", "Flash stops when you take them out, and "
                               "goes on when they are back in."),
    "camera": ("Camera button", "On an iPhone with iOS 26, a press takes "
                                "the picture you show Flash."),
    "clear": ("Clear microphone", "On an iPhone with iOS 26, voice mode "
                                  "records you in studio quality."),
    "lid": ("Case as a button", "Flash's own app on a Mac sees the case "
                                "open and close, and does what you pick."),
    "speaker": ("Case speaker", "Only Find My may play a sound on it. Ask "
                                "Flash to ring your case and it opens Find "
                                "My there."),
}
EVERY = [
    "Connect and disconnect them, see their battery and pick them for "
    "sound or as the microphone, on a Mac",
    "Set their volume",
    "Press them to pause, skip or go back in what Flash plays on a Mac or "
    "reads aloud",
    "Hear when long work is done",
]
_HEAD = ("press", "place", "out")
_NEW = _HEAD + ("camera", "clear")
_ALL = ("noise", "adaptive") + _NEW
_LID = ("lid",)
_CASE = _LID + ("speaker",)

# Name, the numbers it goes by, what works.
MODELS: list[tuple[str, tuple[int, ...], tuple[str, ...]]] = [
    ("AirPods 5 with Wireless Charging Case", (0x2030,), _ALL + _CASE),
    ("AirPods 5", (0x2036,), _ALL + _LID),
    ("AirPods 4 with Active Noise Cancellation", (0x201B,), _ALL + _CASE),
    ("AirPods 4", (0x2019,), _NEW + _LID),
    ("AirPods 3", (0x2013,), _HEAD + _LID),
    ("AirPods 2", (0x200F,), _LID),
    ("AirPods 1", (0x2002,), _LID),
    ("AirPods Pro 3", (0x2027,), _ALL + _CASE),
    ("AirPods Pro 2", (0x2014, 0x2024), _ALL + _CASE),
    ("AirPods Pro 1", (0x200E,), ("noise",) + _HEAD + _LID),
    ("AirPods Max 2", (0x202D,), _ALL),
    ("AirPods Max 1", (0x200A, 0x201F), ("noise",) + _HEAD),
]
OWN = [
    "QuietComfort Ultra Headphones",
    "QuietComfort Ultra Headphones (2nd Gen)",
    "QuietComfort Headphones", "QuietComfort 45", "QuietComfort Earbuds",
    "QuietComfort Ultra Earbuds (2nd Gen)",
]

# Noise control as the headphones' own maker names it, best first.
NOISE = {2: "Noise Cancellation", 4: "Adaptive", 3: "Transparency", 1: "Off"}


def known(vendor: Any, product: Any) -> Optional[dict]:
    """{"name", "works"} for the model with these numbers, else None."""

    if vendor != APPLE:
        return None
    return next(({"name": name, "works": list(works)}
                 for name, numbers, works in MODELS if product in numbers),
                None)


def noise_modes(vendor: Any, product: Any) -> list[dict]:
    """The noise control modes of the model, [] when it has none. One made
    since this list was written has them all: it says no to what it
    lacks."""

    if vendor != APPLE:
        return []
    found = known(vendor, product)
    works = found["works"] if found else ["noise", "adaptive"]
    if "noise" not in works:
        return []
    return [{"id": k, "name": v} for k, v in NOISE.items()
            if v != "Adaptive" or "adaptive" in works]


def listing() -> dict:
    """What Settings shows as "Supported headphones and earbuds"."""

    return {
        "title": "Supported headphones and earbuds",
        "every": EVERY,
        "groups": [
            {"name": "AirPods", "about": "",
             "models": [{"name": name, "works": [WORKS[w][0] for w in works]}
                        for name, _numbers, works in MODELS]},
            {"name": "Bose", "about": (
                "Listening modes, battery, own voice, bass, midrange and "
                "treble, and two devices at once, where the model and its "
                "firmware confirm them."),
             "models": [{"name": name, "works": []} for name in OWN]},
            {"name": "Any other Bluetooth pair", "about": "", "models": []},
        ],
        "words": [{"name": name, "about": about}
                  for name, about in WORKS.values()],
        "limits": (
            "Apple has no official way for apps to change these on AirPods, "
            "so they stay in the headphones' own settings: Conversation "
            "Awareness, Personalized Volume, Loud Sound Reduction, what a "
            "press or a swipe does, ear detection, their equalizer, their "
            "name and Find My. The button or the tap on the front of the "
            "case is for pairing alone, and its speaker is Find My's: no "
            "app hears the one or plays the other. An iPhone also tells "
            "apps neither their battery, nor whether the case is open, nor "
            "the noise control mode they are on. On a Mac, "
            "noise control is macOS's own switch, which Apple doesn't "
            "promise to keep open to apps."),
    }
