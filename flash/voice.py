"""Speech recognition and speech synthesis for voice mode.

Both models run locally and are downloaded on first use: Parakeet (on a
Mac with Apple silicon), Moonshine or Vosk for listening, and Piper or
Kokoro for speaking. Nothing here
prints; the caller is handed progress and state through callbacks so the
CLI keeps one voice for its output.
"""

import array
import difflib
import io
import json
import logging
import math
import os
import platform
import re
import shutil
import sys
import threading
import time
import unicodedata
import wave
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.error import URLError
from urllib.request import Request, urlopen

from . import (
    apple_listen,
    onyx3,
    realspeech,
    serif,
    siri,
    visuals,
)
from .paths import MODELS_DIR


def _install_command() -> str:
    """How to add the voice packages to this particular install.

    pipx keeps Flash in an environment of its own, and pip cannot reach
    into it, so a pipx install has to inject them instead.
    """

    if "pipx" in sys.prefix.lower():
        return "pipx inject flash vosk piper-tts sounddevice"

    return 'pip install "flash[voice]"'


INSTALL_HINT = (
    "Voice mode needs the vosk, piper-tts, and sounddevice packages. "
    f"Install them with `{_install_command()}`."
)

KOKORO_PACKAGE = "kokoro-onnx"
_ADD = "pipx inject flash" if "pipx" in sys.prefix.lower() else "pip install"
KOKORO_HINT = (
    f"Kokoro voices need the {KOKORO_PACKAGE} package. Install it with "
    f"`{_ADD} {KOKORO_PACKAGE}`."
)

PHONON_PACKAGE = "ptts"
PHONON_HINT = (
    f"Phonon voices need the {PHONON_PACKAGE} package. Install it with "
    f"`{_ADD} {PHONON_PACKAGE}`."
)
MOONSHINE_PACKAGE = "moonshine-voice"
MOONSHINE_HINT = (
    f"Moonshine listening needs the {MOONSHINE_PACKAGE} package. Install "
    f"it with `{_ADD} {MOONSHINE_PACKAGE}`."
)
PARAKEET_PACKAGE = "parakeet-mlx"
PARAKEET_HINT = (
    f"Parakeet listening needs the {PARAKEET_PACKAGE} package. Install "
    f"it with `{_ADD} {PARAKEET_PACKAGE}`."
)
PARAKEET_NOT_HERE = (
    "Parakeet runs on a Mac with Apple silicon. Pick another listening "
    "model."
)

MIC_HINT = (
    "No microphone is available. Check that one is connected and that "
    "this terminal is allowed to use it."
)


def _setting(name: str, default: str) -> str:
    """Read a setting when it is used, never when this module is imported.

    Flash loads ~/.flash/settings.env after importing its modules, so anything
    read at import time would only ever see the real environment, and
    /set VOICE_... would look like it did nothing.
    """

    value = (os.getenv(name) or "").strip()

    return value or default


def _device(name: str) -> Optional[str]:
    """A sound device named in a setting, or None for the system default.

    sounddevice matches the name, or any part of it, so a virtual device
    such as BlackHole, Loopback or VB-Cable can carry Flash's voice.
    """

    return _setting(name, "") or None


def input_device() -> Optional[str]:
    """Where Flash listens: VOICE_INPUT_DEVICE, else the system microphone."""

    return _device("VOICE_INPUT_DEVICE")


def output_device() -> Optional[str]:
    """Where Flash speaks: VOICE_OUTPUT_DEVICE, else the system speakers."""

    return _device("VOICE_OUTPUT_DEVICE")


def _number(name: str, default: float, *, minimum: float) -> float:
    """A numeric setting that falls back rather than crashing on nonsense.

    A typo in the env file must not take the whole CLI down with it, so
    an unreadable value is treated as if it were absent.
    """

    try:
        return max(minimum, float(_setting(name, str(default))))
    except ValueError:
        return default


def default_listening() -> str:
    """What listens when nothing is picked: Parakeet, the most accurate
    and quickest, on a Mac with Apple silicon that has its package. The
    small Vosk model everywhere else, and on such a Mac until Parakeet's
    package is in, so voice mode never stops working for want of it."""

    if parakeet_supported() and parakeet_ready():
        return DEFAULT_PARAKEET
    return DEFAULT_VOSK_MODEL


# What Parakeet v3 was trained on.
_PARAKEET_V3 = ("bg", "hr", "cs", "da", "nl", "en", "et", "fi", "fr", "de",
                "el", "hu", "it", "lv", "lt", "mt", "pl", "pt", "ro", "sk",
                "sl", "es", "sv", "ru", "uk")


def hears() -> Optional[list[str]]:
    """The languages the listening model in use knows, as codes, or None
    when that can't be told."""

    name = vosk_model()
    if is_parakeet(name):
        return list(_PARAKEET_V3) if name.endswith("v3") else ["en"]
    if is_moonshine(name):
        return ["en"]
    if is_vosk(name):
        found = re.search(r"-([a-z]{2})(?:-|$)", name.replace("-us", ""))
        code = found.group(1) if found else "en"
        return ["zh" if code == "cn" else code]
    return None


def listening_picked() -> bool:
    """Whether a listening model was picked, rather than the default."""

    picked = _setting("VOICE_VOSK_MODEL", "")
    return bool(picked and (onyx3.VOICE_ROLES_EXPOSED or
                            not picked.startswith(onyx3.PREFIX)))


def vosk_model() -> str:
    """Name of the model used for listening: Parakeet, Moonshine or a
    Vosk one."""

    picked = _setting("VOICE_VOSK_MODEL", default_listening())
    if not onyx3.VOICE_ROLES_EXPOSED and picked.startswith(onyx3.PREFIX):
        return default_listening()
    return picked


def is_vosk(name: str) -> bool:
    return str(name or "").startswith("vosk")


def wake_model() -> str:
    """The Vosk model that listens for "Hey Flash": the one in use, or,
    while another engine listens, a Vosk model already here, the small
    one first."""

    name = vosk_model()
    if is_vosk(name):
        return name
    for choice in LISTENING:
        if is_vosk(choice.name) and listening_installed(choice.name):
            return choice.name
    return DEFAULT_VOSK_MODEL


def piper_voice() -> str:
    """Name of the Piper voice used for speaking."""

    picked = _setting("VOICE_PIPER_VOICE", DEFAULT_PIPER_VOICE)
    if not onyx3.VOICE_ROLES_EXPOSED and picked.startswith(onyx3.PREFIX):
        return DEFAULT_PIPER_VOICE
    return picked


# How a reply read aloud is cut off: by the interrupt word only, or by
# anything the user says over it. One for Flash's own voice mode, one for
# calls with sparks.
INTERRUPT_HOWS = ("word", "anything")
INTERRUPT_SETTINGS = {"voice": ("VOICE_INTERRUPT", "anything"),
                      "calls": ("CALL_INTERRUPT", "anything")}


def interrupt_how(kind: str) -> str:
    """How talking over a reply cuts it off for KIND, "voice" (Flash's
    voice mode) or "calls" (a call with a spark): "word" or "anything"."""

    name, default = INTERRUPT_SETTINGS[kind]
    how = _setting(name, default).lower()
    return how if how in INTERRUPT_HOWS else default


def _talked_over(said: str, line: str) -> bool:
    """Whether SAID, heard while LINE is read out, is the user talking
    over it: a few words, most of them not LINE's own coming back."""

    words = re.sub(r"[^a-z0-9' ]", " ", (said or "").lower()).split()
    if len(words) < 2:
        return False
    spoken = set(re.sub(r"[^a-z0-9' ]", " ", (line or "").lower()).split())
    return sum(w in spoken for w in words) / len(words) <= 0.6


def voice_style() -> str:
    """How Flash's voice delivers what it says: one of STYLES."""

    style = _setting("VOICE_STYLE", DEFAULT_STYLE).lower()
    return style if style in STYLES else DEFAULT_STYLE


def silence_seconds() -> float:
    """How long a pause has to be before a spoken turn counts as over."""

    return _number("VOICE_SILENCE_SECONDS", 1.2, minimum=0.2)


def no_speech_seconds() -> float:
    """How long a listening turn waits for someone to start speaking.

    Voice mode listens again after every reply, so this is also what
    ends a hands-free conversation.
    """

    return _number("VOICE_NO_SPEECH_SECONDS", 8.0, minimum=1.0)


def _end_pause(heard: str, settled: bool = False) -> float:
    from . import humanvoice

    return humanvoice.end_pause(heard, settled)


def silence_threshold() -> float:
    """Level (of 32768) above which a block is speech, not room noise."""

    return _number("VOICE_SILENCE_THRESHOLD", 500.0, minimum=0.0)


def max_speech_chars() -> int:
    """Longest reply read aloud before it is cut at a sentence."""

    return int(_number("VOICE_MAX_CHARS", 700.0, minimum=80.0))


def wake_sensitivity() -> int:
    """How readily "Hey Flash" wakes Flash, from 0 (only a clear one,
    said in full) to 100 (the moment it is heard)."""

    return int(min(100.0, _number("VOICE_WAKE_SENSITIVITY", 50.0,
                                  minimum=0.0)))


def interrupt_word() -> str:
    """The word that stops a reply when said over the top of it."""

    return _setting("VOICE_INTERRUPT_WORD", "interrupt").lower()


# Vosk ships one archive per model; the small English one is accurate
# enough for dictation and small enough to download once.
DEFAULT_VOSK_MODEL = "vosk-model-small-en-us-0.15"
VOSK_BASE = "https://alphacephei.com/vosk/models"

# Piper voices are a pair of files: the ONNX network and its config.
DEFAULT_PIPER_VOICE = "en_US-amy-medium"
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"

# Kokoro speaks far more naturally than Piper, at a little more cost: one
# network and one file of voices, shared by every Kokoro voice, so the
# second voice tried downloads nothing. A voice is named kokoro-<its own
# name>, its first letter its accent (a American, b British).
KOKORO = "kokoro-"
KOKORO_BASE = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0"
)
KOKORO_FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
KOKORO_SIZE = 92_361_271 + 28_214_398
KOKORO_RATE = 24000
KOKORO_ACCENTS = {"a": "en-us", "b": "en-gb"}

# Phonon speaks the most naturally of them, and the quickest: a small
# network that starts talking before a sentence is done, on any CPU. One
# model shared by every Phonon voice, and a small file for each voice,
# all fetched together, so a spark's own voice is there when it calls. A
# voice is named phonon-<its own name>.
PHONON = "phonon-"
PHONON_BASE = "https://huggingface.co/gradium/phonon-31m-en/resolve/main"
PHONON_VOICES_BASE = (
    "https://huggingface.co/gradium/phonon-voices/resolve/main/voices"
)
PHONON_REMOTE = "hf://gradium/phonon-31m-en"
# The model's files, and their sizes.
PHONON_FILES = {
    "config.json": 4_634, "model.q8.gguf": 64_512_352,
    "tokenizer.model": 65_045, "tokenizer.json": 277_967,
}
# Flash's name for each voice: the catalog's name for it, its file, and
# its accent.
PHONON_VOICES = {
    "harper": ("Harper", "4SZHfMpw-p46Ywgs", "en-us"),
    "juniper": ("Juniper", "NIWIOv5vTi5eRMj8", "en-us"),
    "hadley": ("Hadley", "bXwrkHhURL1VFJdG", "en-us"),
    "miles": ("Miles", "d9XCyhjo4JhkHF1d", "en-us"),
    "easton": ("Easton", "LMDIYE0Oa377Qh6Z", "en-us"),
    "maeve": ("Maeve", "6PWnV0Nq4wu7RVBT", "en-gb"),
    "spencer": ("Spencer", "JOW0vchyswkQUMDS", "en-gb"),
    "edwin": ("Edwin", "zUCxzrOrugTSis03", "en-gb"),
}
PHONON_VOICE_SIZE = 256_136
PHONON_SIZE = sum(PHONON_FILES.values()) + \
    PHONON_VOICE_SIZE * len(PHONON_VOICES)
PHONON_RATE = 24000

# Moonshine hears more accurately than Vosk, and streams: the words while
# someone talks come from the same model that hears them in the end. A
# model is a folder of files from Moonshine's own server, pinned here as
# Kokoro's are; named moonshine-<its size>. "Hey Flash" stays with a Vosk
# model, which can be held to the wake phrases.
MOONSHINE = "moonshine-"
MOONSHINE_BASE = "https://download.moonshine.ai/model"
MOONSHINE_RELEASE = "quantized_26_08_21"
MOONSHINE_FILES = (
    "adapter.ort", "cross_kv.ort", "decoder_kv.ort", "encoder.ort",
    "frontend.model.ort", "frontend.weights.ort", "streaming_config.json",
    "tokenizer.bin",
)
# Each one's architecture, as moonshine_voice.ModelArch names it, and
# the size of each of its files, in MOONSHINE_FILES' order.
MOONSHINE_MODELS = {
    f"{MOONSHINE}tiny": ("TINY_STREAMING", (
        1_319_664, 1_287_544, 32_583_720, 7_675_440, 23_344, 2_093_464,
        509, 249_974,
    )),
    f"{MOONSHINE}small": ("SMALL_STREAMING", (
        2_870_368, 5_356_536, 81_878_600, 44_148_576, 26_944, 7_769_464,
        512, 249_974,
    )),
    f"{MOONSHINE}medium": ("MEDIUM_STREAMING", (
        3_651_296, 11_643_776, 146_972_408, 94_705_376, 28_720, 11_889_560,
        513, 249_974,
    )),
}


def _moonshine_size(name: str) -> int:
    return sum(MOONSHINE_MODELS[name][1])


# Parakeet hears the most accurately of all Flash offers, and the most
# quickly: about 6% of words wrong on the public English benchmarks, near
# the best open models many times its size, and it hears a whole sentence
# in a blink on Apple silicon's GPU, through MLX. It runs only there. A
# model is the MLX copy's two files, pinned to one revision, named
# parakeet-<version>. "Hey Flash" stays with a Vosk model, as for
# Moonshine.
PARAKEET = "parakeet-"
PARAKEET_BASE = "https://huggingface.co/mlx-community"
PARAKEET_FILES = ("config.json", "model.safetensors")
# Each one's repository, revision, and the size of each of its files, in
# PARAKEET_FILES' order.
PARAKEET_MODELS = {
    f"{PARAKEET}v2": (
        "parakeet-tdt-0.6b-v2", "8ae155301e23d820d82aa60d24817c900e69e487",
        (36_176, 2_471_559_904),
    ),
    f"{PARAKEET}v3": (
        "parakeet-tdt-0.6b-v3", "ed2b7e8c15f9aaa0b5772e2efb986255eaef7e15",
        (244_093, 2_508_288_736),
    ),
}
DEFAULT_PARAKEET = f"{PARAKEET}v2"


def _parakeet_size(name: str) -> int:
    return sum(PARAKEET_MODELS[name][2])


# Vosk is trained on 16 kHz mono audio and resamples nothing itself.
SAMPLE_RATE = 16000
BLOCK_FRAMES = 1600  # 100 ms of audio per read

MAX_TURN_SECONDS = 120.0


@dataclass(frozen=True)
class Choice:
    """A model Settings offers: its name, download size, and who it suits."""

    name: str
    size: int
    label: str


# What Settings offers to listen with, lightest first. Sizes are the
# downloads, measured from the servers that host them.
LISTENING = (
    Choice(DEFAULT_VOSK_MODEL, 41_205_931,
           "Small and quick, for weaker machines"),
    Choice(f"{MOONSHINE}tiny", _moonshine_size(f"{MOONSHINE}tiny"),
           "Moonshine Tiny, quick and far more accurate"),
    Choice("vosk-model-en-us-0.22-lgraph", 130_557_655,
           "Balanced, noticeably more accurate"),
    Choice(f"{MOONSHINE}small", _moonshine_size(f"{MOONSHINE}small"),
           "Moonshine Small, the best balance"),
    Choice(f"{MOONSHINE}medium", _moonshine_size(f"{MOONSHINE}medium"),
           "Moonshine Medium, its most accurate"),
    Choice("vosk-model-en-us-0.22", 1_913_365_522,
           "Vosk's largest, for strong machines"),
)

# Offered only on a Mac with Apple silicon, first, being the best.
PARAKEET_CHOICES = (
    Choice(DEFAULT_PARAKEET, _parakeet_size(DEFAULT_PARAKEET),
           "Parakeet, the most accurate and quickest, in English"),
    Choice(f"{PARAKEET}v3", _parakeet_size(f"{PARAKEET}v3"),
           "Parakeet v3, as good in 25 European languages"),
)

# And to speak with: the best first, Phonon, then the second best, Kokoro,
# then Piper's, lightest first.
SPEAKING = (
    # One download for all of them.
    Choice(f"{PHONON}harper", PHONON_SIZE,
           "Phonon Harper, the best: confident and friendly"),
    Choice(f"{PHONON}juniper", PHONON_SIZE, "Phonon Juniper, cheerful"),
    Choice(f"{PHONON}hadley", PHONON_SIZE, "Phonon Hadley, calm and kind"),
    Choice(f"{PHONON}miles", PHONON_SIZE, "Phonon Miles, warm and decisive"),
    Choice(f"{PHONON}easton", PHONON_SIZE, "Phonon Easton, crisp and close"),
    Choice(f"{PHONON}maeve", PHONON_SIZE, "Phonon Maeve, British, sparky"),
    Choice(f"{PHONON}spencer", PHONON_SIZE,
           "Phonon Spencer, British, patient"),
    Choice(f"{PHONON}edwin", PHONON_SIZE, "Phonon Edwin, British, firm"),
    # One download for all of them.
    Choice(f"{KOKORO}af_heart", KOKORO_SIZE,
           "Kokoro Heart, second best: natural and warm"),
    Choice(f"{KOKORO}af_bella", KOKORO_SIZE, "Kokoro Bella, bright"),
    Choice(f"{KOKORO}am_michael", KOKORO_SIZE, "Kokoro Michael, calm"),
    Choice(f"{KOKORO}bf_emma", KOKORO_SIZE, "Kokoro Emma, British"),
    Choice(f"{KOKORO}bm_george", KOKORO_SIZE, "Kokoro George, British"),
    Choice("en_US-amy-low", 63_104_526, "Amy, fastest, for weaker machines"),
    Choice(DEFAULT_PIPER_VOICE, 63_201_294, "Amy, balanced"),
    # Every medium voice is the same size of model.
    Choice("en_US-kristin-medium", 63_201_294, "Kristin, warm and gentle"),
    Choice("en_US-hfc_female-medium", 63_201_294,
           "HFC, bright and friendly"),
    Choice("en_US-lessac-high", 113_895_201, "Lessac, clearest"),
    Choice("en_US-ryan-high", 120_786_792,
           "Ryan, clearest, for strong machines"),
)

# How the voice delivers a reply: its pace (Piper's length scale, above 1
# slower), how much its intonation and voice vary from the flat reading
# (noise scale), how much its rhythm does (noise width), and the breath
# between sentences, in seconds. "plain" is Piper's own reading, as Flash
# spoke before it had styles.


@dataclass(frozen=True)
class Style:
    label: str
    pace: float = 1.0
    feeling: float = 0.0
    rhythm: float = 0.0
    breath: float = 0.0


STYLES = {
    "warm": Style("Warm: unhurried and friendly, with room to breathe",
                  pace=1.06, feeling=0.74, rhythm=0.9, breath=0.32),
    "lively": Style("Lively: brighter and quicker, with more bounce",
                    pace=0.95, feeling=0.86, rhythm=1.0, breath=0.22),
    "calm": Style("Calm: slow, soft and even",
                  pace=1.16, feeling=0.6, rhythm=0.72, breath=0.45),
    "plain": Style("Plain: the voice's own reading"),
}
DEFAULT_STYLE = "warm"

# A sentence's own shape on top of the style: a question lifts and takes
# its time, an exclamation comes a little quicker and more alive, and a
# trailing-off sentence leaves a longer pause after it.
# Where one sentence ends and the next starts: a mark, maybe a closing
# quote or bracket, then a space; not the point in "3.5".
_SENTENCE_BREAK = re.compile(
    r"(?<=[.!?\u2026][\"')\]])\s+|(?<=[.!?\u2026])\s+"
)

DOWNLOAD_TIMEOUT = 30
DOWNLOAD_CHUNK = 1 << 16

Progress = Callable[[str, int], None]
State = Callable[[str], None]


def vosk_model_dir(name: str = "") -> Path:
    """Where an unpacked Vosk model lives once downloaded."""

    return MODELS_DIR / (name or wake_model())


def piper_paths(name: str = "") -> tuple[Path, Path]:
    """A Piper voice's network and its config file."""

    onnx = MODELS_DIR / f"{name or piper_voice()}.onnx"

    return onnx, onnx.with_suffix(".onnx.json")


def is_extension(name: str) -> bool:
    """A voice or listening model from an extension: @extension/name."""

    return str(name or "").startswith("@")


def _extension_speech(name: str, kind: str):
    from . import extensions

    return extensions.find_speech(name, kind)


def extension_choices(kind: str) -> list[Choice]:
    """What extensions add to KIND ("listening" or "speaking"): nothing
    to download, so no size."""

    from . import extensions

    return [Choice(extensions.speech_name(e, s), 0, s.label)
            for e, s in extensions.speech_models(kind)
            if not extensions.speech_name(e, s).startswith(onyx3.PREFIX)]


def siri_choices() -> list[Choice]:
    """The Siri voices installed on this Mac: nothing to download, so no
    size. None off a Mac, or with none installed."""

    return [Choice(v["name"], 0, v["label"]) for v in siri.voices()]


def offered(kind: str) -> tuple[Choice, ...]:
    """Every model of KIND Settings offers: extensions' first, then
    Flash's own, then this Mac's Siri voices."""

    native = onyx3.LISTEN if kind == "listening" else onyx3.SPEAK
    native_label = ("Onyx 3 native speech recognition" if kind == "listening"
                    else "Onyx 3 native speech synthesis")
    choices = (Choice(native, 0, native_label),) if (
        onyx3.VOICE_ROLES_EXPOSED and (
            onyx3.supports_voice(kind) or model_in_use(kind) == native)
    ) else ()
    return (*choices, *extension_choices(kind),
            *(parakeet_choices() if kind == "listening" else ()),
            *KINDS[kind],
            *(siri_choices() if kind == "speaking" else ()),
            *(apple_choices() if kind == "listening" else ()))


def parakeet_choices() -> tuple:
    """Parakeet's models, on a Mac with Apple silicon, the only kind of
    machine MLX runs them on."""

    return PARAKEET_CHOICES if parakeet_supported() else ()


def apple_choices() -> list[Choice]:
    """This Mac's own speech recognition, on a Mac that can build its helper;
    nothing to download."""

    return [Choice(apple_listen.NAME, 0,
                   apple_listen.LABEL)] if apple_listen.available() else []


def engine_of(name: str) -> str:
    """What runs model NAME: Vosk or Moonshine to listen, Piper or Kokoro
    to speak, or the extension it comes from."""

    if name in (onyx3.LISTEN, onyx3.SPEAK):
        return onyx3.LABEL
    if is_extension(name):
        return str(name)[1:].split("/", 1)[0]
    if siri.is_siri(name):
        return "Siri"
    if apple_listen.is_apple(name):
        return "Apple"
    if is_phonon(name):
        return "Phonon"
    if is_kokoro(name):
        return "Kokoro"
    if is_moonshine(name):
        return "Moonshine"
    if is_parakeet(name):
        return "Parakeet"
    return "Vosk" if is_vosk(name) else "Piper"


def engine_label(name: str) -> str:
    """What runs model NAME, said for a person: the engine, or "From the
    NAME extension" for one an extension adds."""

    if name in (onyx3.LISTEN, onyx3.SPEAK):
        return onyx3.LABEL + " server"
    if is_extension(name):
        return f"From the {engine_of(name)} extension"
    # The voices to speak with, ranked: the best, and the second best.
    ranked = {"Phonon": "Phonon, the best", "Kokoro": "Kokoro, second best",
              "Siri": "Siri, built into this Mac",
              "Apple": "Apple, built into this Mac",
              "Parakeet": "Parakeet, the best"}
    return ranked.get(engine_of(name), engine_of(name))


def by_engine(choices) -> list:
    """CHOICES with each engine's together, in the order they first come,
    and their own order kept within each."""

    order: list[str] = []
    for choice in choices:
        if engine_of(choice.name) not in order:
            order.append(engine_of(choice.name))
    return sorted(choices, key=lambda c: order.index(engine_of(c.name)))


def is_kokoro(name: str) -> bool:
    return str(name or "").startswith(KOKORO)


def is_phonon(name: str) -> bool:
    return str(name or "").startswith(PHONON)


def phonon_dir() -> Path:
    """Where Phonon's model and voices are kept, laid out as the model's
    own folder, with its voices and their catalog beside it."""

    return MODELS_DIR / "phonon"


def phonon_paths() -> list[Path]:
    """Every file Phonon voices run on: the model's and each voice's."""

    folder = phonon_dir()
    return [*(folder / name for name in PHONON_FILES),
            *(folder / "voices" / f"{file}.safetensors"
              for _name, file, _accent in PHONON_VOICES.values())]


def phonon_ready() -> bool:
    """Whether the package Phonon voices run on is installed."""

    try:
        import ptts  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def kokoro_paths() -> tuple[Path, Path]:
    """Kokoro's network and its voices, shared by every Kokoro voice."""

    folder = MODELS_DIR / "kokoro"
    return folder / KOKORO_FILES[0], folder / KOKORO_FILES[1]


def kokoro_ready() -> bool:
    """Whether the package Kokoro voices run on is installed."""

    try:
        import kokoro_onnx  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def is_moonshine(name: str) -> bool:
    return str(name or "").startswith(MOONSHINE)


def moonshine_ready() -> bool:
    """Whether the package Moonshine runs on is installed."""

    try:
        import moonshine_voice  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def is_parakeet(name: str) -> bool:
    return str(name or "").startswith(PARAKEET)


def parakeet_supported() -> bool:
    """Whether this is a Mac with Apple silicon, where MLX runs."""

    return platform.system() == "Darwin" and platform.machine() == "arm64"


def parakeet_ready() -> bool:
    """Whether the package Parakeet runs on is installed. Only looked
    for, not imported: MLX takes a moment to load."""

    import importlib.util

    try:
        return importlib.util.find_spec("parakeet_mlx") is not None
    except (ImportError, ValueError):
        return False


def listening_installed(name: str) -> bool:
    if name == onyx3.LISTEN:
        return onyx3.supports_voice("listening")
    if apple_listen.is_apple(name):
        return apple_listen.available()
    if is_extension(name):
        return _extension_speech(name, "listening") is not None
    if is_parakeet(name):
        return name in PARAKEET_MODELS and all(
            (MODELS_DIR / name / file).is_file() for file in PARAKEET_FILES
        )
    if is_moonshine(name):
        return name in MOONSHINE_MODELS and all(
            (MODELS_DIR / name / file).is_file() for file in MOONSHINE_FILES
        )
    return (vosk_model_dir(name) / "am").is_dir()


def voice_installed(name: str) -> bool:
    if name == onyx3.SPEAK:
        return onyx3.supports_voice("speaking")
    if is_extension(name):
        return _extension_speech(name, "speaking") is not None
    if siri.is_siri(name):
        return siri.installed(name)
    if is_phonon(name):
        return name[len(PHONON):] in PHONON_VOICES and all(
            path.is_file() for path in phonon_paths())
    paths = kokoro_paths() if is_kokoro(name) else piper_paths(name)
    return all(path.is_file() for path in paths)


def _piper_urls(name: str = "") -> tuple[str, str]:
    """The download addresses for the configured Piper voice.

    A voice is named locale-speaker-quality ("en_US-amy-medium"), and
    the files sit under language/locale/speaker/quality, so every part
    of the name has to come from the name itself. Raises ValueError on a
    name that is not shaped like a voice.
    """

    name = name or piper_voice()
    locale, speaker, quality = name.split("-", 2)
    language = locale.split("_")[0].lower()
    base = f"{PIPER_BASE}/{language}/{locale}/{speaker}/{quality}/{name}.onnx"

    return base, f"{base}.json"


def models_present() -> bool:
    """True when every model voice mode uses is already downloaded:
    Moonshine's listening needs a Vosk model too, for "Hey Flash"."""

    return (listening_installed(vosk_model())
            and listening_installed(wake_model())
            and voice_installed(piper_voice()))


def missing_packages() -> list[str]:
    """The voice packages that are not installed, in install order."""

    missing = []

    # The voice in use decides which speaks: Piper, Kokoro or Phonon. A
    # Siri voice is the Mac's own: no package.
    speaking = (
        None if siri.is_siri(piper_voice()) or piper_voice() == onyx3.SPEAK
        else ("kokoro_onnx", KOKORO_PACKAGE) if is_kokoro(piper_voice())
        else ("ptts", PHONON_PACKAGE) if is_phonon(piper_voice())
        else ("piper", "piper-tts")
    )
    # Vosk listens for "Hey Flash" even while Moonshine or Parakeet
    # does the rest.
    hearing = _hearing_package(vosk_model())
    hearing = [hearing] if hearing else []
    for module, package in (
        ("vosk", "vosk"),
        *hearing,
        *([speaking] if speaking else []),
        ("sounddevice", "sounddevice"),
    ):
        try:
            __import__(module)
        except Exception:  # noqa: BLE001
            # A package can also fail on its own native library, which
            # leaves voice mode just as unusable as a missing one.
            missing.append(package)

    return missing


def _hearing_package(name: str) -> Optional[tuple[str, str]]:
    """The module and package listening model NAME runs on, beside Vosk,
    if it needs one."""

    if is_moonshine(name):
        return "moonshine_voice", MOONSHINE_PACKAGE
    if is_parakeet(name):
        return "parakeet_mlx", PARAKEET_PACKAGE
    return None


def install_hint() -> str:
    """How to install what voice mode is missing."""

    missing = missing_packages()
    if PARAKEET_PACKAGE in missing:
        return PARAKEET_HINT
    if MOONSHINE_PACKAGE in missing:
        return MOONSHINE_HINT
    if PHONON_PACKAGE in missing:
        return PHONON_HINT
    return KOKORO_HINT if KOKORO_PACKAGE in missing else INSTALL_HINT


def listening_missing() -> list[str]:
    """What hearing alone still needs installed: no voice to speak with,
    and no sounddevice, since the page has the microphone."""

    package = _hearing_package(vosk_model())
    hearing = package[1] if package else "vosk"
    return [p for p in missing_packages() if p == hearing]


def web_missing(*, remote_stt=False, remote_tts=False) -> list[str]:
    """What voice in the web UI still needs installed.

    Listening and speaking only: the browser has the microphone and the
    speakers, so sounddevice is the terminal's business, not the page's.
    """

    missing = missing_packages()
    hearing = _hearing_package(vosk_model())
    listening = {"vosk"}
    if hearing:
        listening.add(hearing[1])
    return [p for p in missing if p != "sounddevice"
            and not (remote_stt and p in listening)
            and not (remote_tts and p not in listening)]


def web_models_present(*, remote_stt=False, remote_tts=False) -> bool:
    return ((remote_stt or (listening_installed(vosk_model())
                            and listening_installed(wake_model())))
            and (remote_tts or voice_installed(piper_voice())))


# What a download returns when it was called off: not a failure to
# report, and nothing of it is left on disk.
CANCELLED = "cancelled"


class _Stopped(Exception):
    """The download was called off between chunks."""


def _download(
    url: str, out: Path, label: str, on_progress: Progress,
    stop: Optional[threading.Event] = None,
) -> str:
    """Stream `url` to `out`, reporting percent complete as it goes.

    Setting `stop` calls it off at the next chunk, a moment at most, and
    it returns CANCELLED with the part it had deleted."""

    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(out.suffix + ".part")
    request = Request(url, headers={"User-Agent": "FlashCLI"})  # nosec B310

    try:
        opened = urlopen(request, timeout=DOWNLOAD_TIMEOUT)  # nosec B310

        with opened as response:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0

            with part.open("wb") as handle:
                while True:
                    if stop is not None and stop.is_set():
                        raise _Stopped
                    chunk = response.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break

                    handle.write(chunk)
                    done += len(chunk)
                    percent = int(done * 100 / total) if total else 0
                    on_progress(label, percent)

        part.replace(out)
    except _Stopped:
        part.unlink(missing_ok=True)
        return CANCELLED
    except (URLError, OSError, ValueError) as exc:
        part.unlink(missing_ok=True)
        return f"could not download {label}: {exc}"

    return ""


def _unpack(archive: Path, into: Path) -> str:
    """Extract a downloaded model archive, refusing unsafe entries."""

    try:
        with zipfile.ZipFile(archive) as bundle:
            for name in bundle.namelist():
                target = (into / name).resolve()
                if not str(target).startswith(str(into.resolve())):
                    return f"{archive.name} contains an unsafe path: {name}"

            bundle.extractall(into)  # nosec B202
    except (zipfile.BadZipFile, OSError) as exc:
        return f"could not unpack {archive.name}: {exc}"
    finally:
        archive.unlink(missing_ok=True)

    return ""


def ensure_models(
    on_progress: Progress, stop: Optional[threading.Event] = None,
    *, remote_stt: bool = False, remote_tts: bool = False,
) -> str:
    """Download whatever voice mode is missing. Returns "" when ready.

    Both models are large enough that the download is worth showing, so
    `on_progress` is called with a label and a percentage as each file
    arrives.
    """

    ready = (web_models_present(remote_stt=remote_stt, remote_tts=remote_tts)
             if remote_stt or remote_tts else models_present())
    if ready:
        return ""

    why = "" if remote_stt else (
        download_listening(vosk_model(), on_progress, stop)
        or download_listening(wake_model(), on_progress, stop))
    return why or ("" if remote_tts else
                   download_voice(piper_voice(), on_progress, stop))


def download_listening(
    name: str, on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch and unpack the Vosk model NAME, or fetch the Moonshine or
    Parakeet one.
    Returns "" once it is in."""

    if listening_installed(name):
        return ""
    if name == onyx3.LISTEN:
        return "Onyx 3's listening checkpoint is not ready on its server."

    if is_moonshine(name):
        return _download_moonshine(name, on_progress, stop)
    if is_parakeet(name):
        return _download_parakeet(name, on_progress, stop)

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    archive = MODELS_DIR / f"{name}.zip"
    why = _download(
        f"{VOSK_BASE}/{name}.zip", archive, "listening model", on_progress,
        stop,
    )
    if why:
        return why

    why = _unpack(archive, MODELS_DIR)
    if why:
        return why

    if not listening_installed(name):
        return (
            f"{name} did not unpack into {vosk_model_dir(name)}. Check the "
            "model name in VOICE_VOSK_MODEL."
        )
    return ""


def download_voice(
    name: str, on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch the Piper voice NAME, network and settings. Returns "" once
    it is in."""

    if voice_installed(name):
        return ""
    if name == onyx3.SPEAK:
        return "Onyx 3's speaking checkpoint is not ready on its server."

    if siri.is_siri(name):
        # Macs download them, in System Settings.
        return siri.HOW_TO_GET
    if is_kokoro(name):
        return _download_kokoro(on_progress, stop)
    if is_phonon(name):
        return _download_phonon(on_progress, stop)

    try:
        onnx_url, config_url = _piper_urls(name)
    except ValueError:
        return (
            f"'{name}' is not a Piper voice name. Use one shaped like "
            "en_US-amy-medium."
        )

    onnx, config = piper_paths(name)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    why = (_download(onnx_url, onnx, "voice", on_progress, stop)
           or _download(config_url, config, "voice settings", on_progress,
                        stop))
    # Called off between its two files: no voice without its settings.
    if why == CANCELLED:
        onnx.unlink(missing_ok=True)
    return why


def _download_kokoro(
    on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch what every Kokoro voice runs on, what of it is not here."""

    for path, label in zip(kokoro_paths(), ("Kokoro", "Kokoro voices")):
        if path.is_file():
            continue
        why = _download(f"{KOKORO_BASE}/{path.name}", path, label,
                        on_progress, stop)
        if why:
            return why
    return ""


def _download_phonon(
    on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch Phonon's model and every voice Flash offers in it, what of
    them is not here, and write the catalog that names the voices."""

    folder = phonon_dir()
    (folder / "voices").mkdir(parents=True, exist_ok=True)
    wanted = [(f"{PHONON_BASE}/{name}", folder / name, "Phonon")
              for name in PHONON_FILES]
    wanted += [(f"{PHONON_VOICES_BASE}/{file}.safetensors",
                folder / "voices" / f"{file}.safetensors",
                f"Phonon voice {shown}")
               for shown, file, _accent in PHONON_VOICES.values()]
    for url, path, label in wanted:
        if path.is_file():
            continue
        why = _download(url, path, label, on_progress, stop)
        if why:
            return why
    _write_phonon_catalog()
    return ""


def _write_phonon_catalog() -> None:
    """The voices Phonon is given, one a line, as its catalogs are."""

    lines = [json.dumps({
        "name": shown, "voice_id": file, "language": "en",
        "locale": accent, "filename": f"voices/{file}.safetensors",
    }) for shown, file, accent in PHONON_VOICES.values()]
    phonon_dir().mkdir(parents=True, exist_ok=True)
    (phonon_dir() / "voices.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")


def _download_moonshine(
    name: str, on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch the files of the Moonshine model NAME not here yet, shown as
    one download."""

    if name not in MOONSHINE_MODELS:
        return f"{name!r} is not a Moonshine model Flash offers."
    folder = MODELS_DIR / name
    size = name[len(MOONSHINE):]
    base = f"{MOONSHINE_BASE}/{size}-streaming-en/{MOONSHINE_RELEASE}"
    sizes = MOONSHINE_MODELS[name][1]
    total = sum(sizes)
    done = 0
    for file, file_size in zip(MOONSHINE_FILES, sizes):
        path = folder / file
        if not path.is_file():
            def overall(label: str, percent: int) -> None:
                on_progress(label, min(100, int(
                    (done + file_size * percent / 100) * 100 / total
                )))

            why = _download(f"{base}/{file}", path, "Moonshine", overall,
                            stop)
            if why:
                return why
        done += file_size
    return ""


def _download_parakeet(
    name: str, on_progress: Progress, stop: Optional[threading.Event] = None,
) -> str:
    """Fetch the files of the Parakeet model NAME not here yet, shown as
    one download, each checked against the size it should be."""

    if name not in PARAKEET_MODELS:
        return f"{name!r} is not a Parakeet model Flash offers."
    repo, revision, sizes = PARAKEET_MODELS[name]
    folder = MODELS_DIR / name
    base = f"{PARAKEET_BASE}/{repo}/resolve/{revision}"
    total = sum(sizes)
    done = 0
    for file, file_size in zip(PARAKEET_FILES, sizes):
        path = folder / file
        if not path.is_file():
            def overall(label: str, percent: int) -> None:
                on_progress(label, min(100, int(
                    (done + file_size * percent / 100) * 100 / total
                )))

            why = _download(f"{base}/{file}", path, "Parakeet", overall,
                            stop)
            if why:
                return why
            if path.stat().st_size != file_size:
                path.unlink(missing_ok=True)
                return (f"Parakeet's {file} did not arrive whole. Try the "
                        "download again.")
        done += file_size
    return ""


# The two kinds of model voice mode runs on, and the setting that names
# the one in use of each.
KINDS = {"listening": LISTENING, "speaking": SPEAKING}
SETTINGS = {"listening": "VOICE_VOSK_MODEL", "speaking": "VOICE_PIPER_VOICE"}


def find_model(query: str) -> tuple[str, Choice]:
    """The model Flash offers that QUERY names, and its kind: its whole
    name, or any part of it that only one has ("ryan", "lgraph"), any
    case. Raises ValueError saying why not."""

    wanted = " ".join(str(query or "").split()).lower()
    if not wanted:
        raise ValueError("Name a model. /voice models lists them.")
    every = [(kind, c) for kind in KINDS for c in offered(kind)]
    exact = [(kind, c) for kind, c in every if c.name.lower() == wanted]
    if exact:
        return exact[0]
    found = [(kind, c) for kind, c in every if wanted in c.name.lower()]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ValueError(
            f"No voice model called {query!r}. /voice models lists them."
        )
    raise ValueError(
        f"{query!r} could be {', '.join(c.name for _, c in found)}. "
        "Name one of them."
    )


def model_in_use(kind: str) -> str:
    return vosk_model() if kind == "listening" else piper_voice()


def model_installed(kind: str, name: str) -> bool:
    return (listening_installed(name) if kind == "listening"
            else voice_installed(name))


def download_model(
    kind: str, name: str, on_progress: Progress,
    stop: Optional[threading.Event] = None,
) -> str:
    """Fetch the model NAME of KIND. Returns "" once it is in, CANCELLED
    when called off, or why it could not be had."""

    if name in (onyx3.LISTEN, onyx3.SPEAK):
        return "" if model_installed(kind, name) else (
            "Onyx 3's selected speech checkpoint is not ready.")
    if is_extension(name):
        # Its extension runs it: nothing to fetch.
        return "" if model_installed(kind, name) else \
            f"{name} is not installed: its extension is gone."
    fetch = download_listening if kind == "listening" else download_voice
    return fetch(name, on_progress, stop)


def remove_model(kind: str, name: str) -> None:
    if name in (onyx3.LISTEN, onyx3.SPEAK):
        raise ValueError("This model belongs to your Onyx 3 server.")
    if is_extension(name):
        raise ValueError(
            f"{name} comes with an extension: remove the extension to take "
            "it out.")
    if siri.is_siri(name):
        raise ValueError(
            f"{name} belongs to macOS: remove it in System Settings, "
            "Accessibility, Spoken Content, System Voice, Manage Voices.")
    if apple_listen.is_apple(name):
        raise ValueError("This Mac's speech recognition belongs to macOS: "
                         "there is nothing to remove.")
    (remove_listening if kind == "listening" else remove_voice)(name)


def remove_listening(name: str) -> None:
    """Delete the listening model NAME, which must be one Settings
    offers."""

    if name not in {c.name for c in (*LISTENING, *PARAKEET_CHOICES)}:
        raise ValueError(f"{name!r} is not a listening model Flash offers")
    if (not is_vosk(vosk_model()) and name == wake_model()
            and listening_installed(name)):
        raise ValueError(
            f"{name} listens for \"Hey Flash\" while "
            f"{engine_of(vosk_model())} does the rest. Pick a Vosk model "
            "first."
        )
    shutil.rmtree(MODELS_DIR / name, ignore_errors=True)


def remove_voice(name: str) -> None:
    """Delete the Piper voice NAME, which must be one Settings offers."""

    if name not in {c.name for c in SPEAKING}:
        raise ValueError(f"{name!r} is not a voice Flash offers")
    if is_phonon(name):
        # Shared by them all, as Kokoro's is.
        if is_phonon(piper_voice()):
            raise ValueError(
                "Every Phonon voice shares one download, and one of them "
                "is in use. Pick another voice first."
            )
        for path in [*phonon_paths(), phonon_dir() / "voices.jsonl"]:
            path.unlink(missing_ok=True)
        return
    if is_kokoro(name):
        # Shared by them all: not from under the one speaking now.
        if is_kokoro(piper_voice()):
            raise ValueError(
                "Every Kokoro voice shares one download, and one of them "
                "is in use. Pick another voice first."
            )
        for path in kokoro_paths():
            path.unlink(missing_ok=True)
        return
    for path in piper_paths(name):
        path.unlink(missing_ok=True)


_listener = None
_speaker = None


def _level(block: bytes) -> float:
    """The root-mean-square loudness of one block of 16-bit audio."""

    samples = array.array("h")
    samples.frombytes(block[:len(block) - len(block) % 2])

    if not samples:
        return 0.0

    return math.sqrt(sum(sample * sample for sample in samples)
                     / len(samples))


# Speech recognition hands over bare words, so a spoken "/voice off" can
# never arrive. These are what "stop the conversation" sounds like
# instead; leaving voice mode for good stays a typed command.
EXIT_PHRASES = {
    "close",
    "close voice",
    "close voice mode",
    "close it",
    "voice off",
    "voice ah",
    "voice mode off",
    "turn off voice",
    "turn off voice mode",
    "turn voice off",
    "turn voice mode off",
    "exit voice",
    "exit voice mode",
    "quit voice",
    "quit voice mode",
    "stop voice",
    "stop voice mode",
    "stop listening",
    "disable voice",
    "disable voice mode",
}


# Said first, straight after the wake word, these mean it woke by mistake
# or is not wanted after all: no chat, no reply, back to waiting.
DISMISS_PHRASES = {
    "stop", "cancel", "never mind", "nevermind", "nothing", "no",
    "go away", "go back to sleep", "false alarm", "not you", "sorry",
    "wrong", "ignore that", "ignore me", "forget it", "bye", "goodbye",
    "nope", "not now", "nah",
}


def is_dismissal(text: str) -> bool:
    """True when the first words after the wake word say it is not wanted:
    an exit phrase, or one of DISMISS_PHRASES, with or without a greeting
    or the name in front ("okay never mind", "flash stop")."""

    words = re.sub(r"[^a-z ]", " ", (text or "").lower()).split()
    names = set(WAKE_GREETINGS) | wake_words()
    while words and words[0] in names:
        words = words[1:]
    said = " ".join(words)
    return is_exit_phrase(said) or said in DISMISS_PHRASES


def is_exit_phrase(text: str) -> bool:
    """True when what was said asks Flash to stop listening.

    Matched whole, never as a substring: a sentence that happens to
    mention voice mode is a message for the model, not a command.
    """

    said = re.sub(r"[^a-z ]", "", (text or "").lower())

    return " ".join(said.split()) in EXIT_PHRASES


def _load_listener():
    """Load and cache the Vosk model, which takes a moment to read.

    Cached against the directory it came from, so changing
    VOICE_VOSK_MODEL mid-session loads the new model instead of quietly
    keeping the old one.
    """

    return _load_vosk(vosk_model_dir())


def _load_vosk(directory: Path):
    global _listener

    if _listener is None or _listener[0] != directory:
        import vosk

        # Vosk logs its whole model layout to stderr at load.
        vosk.SetLogLevel(-1)
        _listener = (directory, vosk.Model(str(directory)))

    return _listener[1]


class Hearing:
    """Speech turned into words as it comes in: the words so far while
    the speaker talks, and all of them once they stop."""

    def __init__(self, recognizer, live: bool = True) -> None:
        self._recognizer = recognizer
        self._said: list[str] = []
        self._partial = ""
        # Only worth working out when someone is shown them.
        self._live = live

    def feed(self, pcm: bytes) -> str:
        """Hear PCM, 16 kHz mono 16-bit, and return the words so far."""

        if self._recognizer.AcceptWaveform(pcm):
            # A stretch of speech the model is done with: kept, since
            # the final result only has the stretch after it.
            piece = _result_text(self._recognizer.Result(), "text")
            if piece:
                self._said.append(piece)
            self._partial = ""
        elif self._live:
            self._partial = _result_text(
                self._recognizer.PartialResult(), "partial",
            )
        return self.words()

    def words(self) -> str:
        return " ".join([*self._said, self._partial]).strip()

    def pieces(self) -> list[str]:
        """What was said so far, a stretch at a time, the last one still
        being heard."""

        return [*self._said, self._partial]

    def ended(self) -> list[str]:
        """Every stretch of what was said, now it is over."""

        piece = _result_text(self._recognizer.FinalResult(), "text")
        return [*self._said, piece]

    def final(self) -> str:
        """Everything that was said."""

        return " ".join(p for p in self.ended() if p).strip()

    def close(self) -> None:
        """Let it go: a Vosk recognizer has nothing to free."""


def _result_text(result: str, key: str) -> str:
    try:
        return str(json.loads(result).get(key) or "").strip()
    except (ValueError, AttributeError):
        return ""


# Moonshine's transcriber is one native model; its streams are fed one
# at a time.
_moonshine = None
_moonshine_lock = threading.Lock()


def _load_moonshine():
    """Load and cache the Moonshine model in use, as _load_listener
    does Vosk's."""

    global _moonshine

    name = vosk_model()
    if _moonshine is None or _moonshine[0] != name:
        from moonshine_voice import ModelArch, Transcriber

        arch = ModelArch[MOONSHINE_MODELS[name][0]]
        _moonshine = (name, Transcriber(str(MODELS_DIR / name), arch))

    return _moonshine[1]


def _floats(pcm: bytes) -> list[float]:
    """16-bit PCM as the -1 to 1 samples Moonshine takes."""

    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    return [sample / 32768.0 for sample in samples]


class MoonshineHearing:
    """Hearing, with Moonshine: the words so far come from its stream as
    it works through them, a line at a time."""

    def __init__(self, transcriber) -> None:
        self._lines: dict[int, str] = {}
        with _moonshine_lock:
            self._stream = transcriber.create_stream()
            self._stream.add_listener(self._heard)
            self._stream.start()

    def _heard(self, event) -> None:
        line = getattr(event, "line", None)
        if line is not None:
            self._lines[line.line_id] = str(line.text or "").strip()

    def _take(self, transcript) -> None:
        for line in getattr(transcript, "lines", None) or ():
            self._lines[line.line_id] = str(line.text or "").strip()

    def feed(self, pcm: bytes) -> str:
        samples = _floats(pcm)
        if samples:
            with _moonshine_lock:
                self._stream.add_audio(samples, SAMPLE_RATE)
        return self.words()

    def words(self) -> str:
        return " ".join(text for text in self._lines.values() if text)

    def pieces(self) -> list[str]:
        return list(self._lines.values())

    def ended(self) -> list[str]:
        with _moonshine_lock:
            self._take(self._stream.stop())
        self.close()
        return self.pieces()

    def final(self) -> str:
        return " ".join(p for p in self.ended() if p).strip()

    def close(self) -> None:
        with _moonshine_lock:
            self._stream.close()


# Parakeet's model is one, on the GPU: it hears one piece at a time.
_parakeet = None
_parakeet_hearing_lock = threading.Lock()
# Guards the idle timer.
_parakeet_lock = threading.Lock()
# While someone talks, what they said so far is heard again after each
# half second more of it. A stretch of speech is done at a pause, or once
# it runs long, at the next quiet moment, and heard once more, whole: so
# no stretch heard again is ever long, whatever the length of the turn.
PARAKEET_LIVE_SECONDS = 0.5
PARAKEET_PAUSE_SECONDS = 0.6
PARAKEET_STRETCH_SECONDS = 15.0
# Quiet after the last word that has to be in what was heard before it is
# taken for the whole stretch, so the end of the word is not lost.
PARAKEET_TAIL_SECONDS = 0.15
PARAKEET_LONGEST_SECONDS = 25.0
# So listening never slows the rest of the Mac: the words so far are
# heard again only as often as leaves the GPU free most of the time (a
# hearing that took a while waits several times as long before the next),
# what MLX keeps for reuse after each hearing is given back, and the
# model itself (about 1.2 GB) is let go after a while unused.
PARAKEET_GPU_SHARE = 0.25
PARAKEET_IDLE_SECONDS = 300.0
_parakeet_used = 0.0
# When it last heard anything, and how long after that it is worth having
# it hear a moment of nothing (warm).
_parakeet_heard = float("-inf")
WARM_SECONDS = 60.0
_parakeet_timer: Optional[threading.Timer] = None


# MLX keeps to the thread it was started in: what one thread loads, another
# may not use ("There is no Stream in current thread"), and it only finds
# out once somebody speaks. The web server answers each request in a thread
# of its own, so all of it is done in this one.
_mlx_worker: Optional[ThreadPoolExecutor] = None
_mlx_lock = threading.Lock()
_mlx_here = threading.local()


def _on_mlx(work: Callable, *args):
    """WORK(*ARGS), done in the one thread that uses MLX."""

    global _mlx_worker

    if getattr(_mlx_here, "yes", False):
        return work(*args)
    with _mlx_lock:
        if _mlx_worker is None:
            _mlx_worker = ThreadPoolExecutor(
                1, "flash-listening",
                initializer=lambda: setattr(_mlx_here, "yes", True))
    return _mlx_worker.submit(work, *args).result()


def _load_parakeet():
    """Load and cache the Parakeet model in use, as _load_listener does
    Vosk's, in the half precision MLX runs it quickest in."""

    global _parakeet

    name = vosk_model()
    if _parakeet is None or _parakeet[0] != name:
        def load():
            from parakeet_mlx import from_pretrained

            model = from_pretrained(str(MODELS_DIR / name))
            weights = getattr(model, "parameters", None)
            if weights is not None:
                # Read in now, not as each is first needed.
                import mlx.core as mx

                mx.eval(weights())
            return model

        _parakeet = (name, _on_mlx(load))
    _parakeet_touch()

    return _parakeet[1]


def _parakeet_touch() -> None:
    """Parakeet was just used: let it go once it has been idle a while."""

    global _parakeet_used, _parakeet_timer

    _parakeet_used = time.monotonic()
    with _parakeet_lock:
        if _parakeet_timer is None:
            _parakeet_timer = threading.Timer(
                PARAKEET_IDLE_SECONDS, _parakeet_idle)
            _parakeet_timer.daemon = True
            _parakeet_timer.start()


def _parakeet_idle() -> None:
    """Let the model go if nothing has used it for PARAKEET_IDLE_SECONDS,
    else look again when that much time will have passed. A hearing still
    under way keeps its own hold on it until it ends."""

    global _parakeet, _parakeet_timer

    left = PARAKEET_IDLE_SECONDS - (time.monotonic() - _parakeet_used)
    with _parakeet_lock:
        if left > 0:
            _parakeet_timer = threading.Timer(left, _parakeet_idle)
            _parakeet_timer.daemon = True
            _parakeet_timer.start()
            return
        _parakeet_timer = None
    with _models_lock:
        _parakeet = None
    _parakeet_free()


def _parakeet_free() -> None:
    """Give back the memory MLX keeps for reuse."""

    def free() -> None:
        import mlx.core as mx

        mx.clear_cache()

    try:
        _on_mlx(free)
    except Exception:  # noqa: BLE001, S110  (MLX not here, or too old)
        pass


def _parakeet_text(model, pcm: bytes) -> str:
    """What was said in PCM, 16 kHz mono 16-bit, heard whole by MODEL."""

    return _on_mlx(_parakeet_words, model, pcm)


def _parakeet_words(model, pcm: bytes) -> str:
    import mlx.core as mx
    import numpy
    from parakeet_mlx.audio import get_logmel

    config = model.preprocessor_config
    samples = numpy.frombuffer(pcm[:len(pcm) - len(pcm) % 2], dtype="<i2")
    if len(samples) < max(config.hop_length, config.win_length):
        return ""
    audio = mx.array(samples.astype(numpy.float32) / 32768.0)
    global _parakeet_heard

    _parakeet_heard = time.monotonic()
    with _parakeet_hearing_lock:
        # The spectrum in full precision, then the model's own.
        mel = get_logmel(audio, config).astype(mx.bfloat16)
        result = model.generate(mel)[0]
        del mel, audio
        _parakeet_free()
    _parakeet_touch()
    return realspeech.Said.of(
        " ".join(str(result.text or "").split()),
        [t for s in getattr(result, "sentences", None) or []
         for t in getattr(s, "tokens", None) or []])


class ParakeetHearing:
    """Hearing, with Parakeet: the words so far are the stretch being
    said heard again as it grows, and each stretch is heard whole once
    it is done. SPEECH_ONLY leaves out the stretches that were only a
    noise (realspeech), for a conversation."""

    speech_only = False

    def __init__(self, model, live: bool = True) -> None:
        self._model = model
        self._live = live
        # The least sure of the stretches kept, for what is said of them.
        self.sure: Optional[float] = None
        self._said: list[str] = []
        self._pcm = bytearray()
        self._partial = ""
        self._heard_upto = 0
        # Where the last loud moment of the stretch ended.
        self._loud_upto = 0
        self._spoke = False
        self._quiet = 0.0
        self._threshold = silence_threshold()
        # How much more audio before the words so far are heard again.
        self._every = PARAKEET_LIVE_SECONDS

    def _seconds(self, size: int) -> float:
        return size / (SAMPLE_RATE * 2)

    def _done(self) -> None:
        """The stretch so far is over: hear it whole and keep it."""

        if self._pcm and self._spoke:
            piece = self._partial if self._heard_whole() else \
                _parakeet_text(self._model, bytes(self._pcm))
            if self._real(piece):
                self._said.append(piece)
        self._pcm = bytearray()
        self._partial = ""
        self._heard_upto = 0
        self._loud_upto = 0
        self._spoke = False
        self._quiet = 0.0

    def _real(self, piece: str) -> bool:
        """Whether PIECE, this stretch heard whole, was said by somebody."""

        sure = getattr(piece, "sure", None)
        if not piece or self.speech_only and realspeech.noise(
                bytes(self._pcm), sure, piece):
            return False
        if sure is not None:
            self.sure = min(sure, self.sure or 1.0)
        return True

    def _heard_whole(self) -> bool:
        """Whether the words so far are the whole stretch's: heard after
        the last loud moment of it, and a little of the quiet with it."""

        return self._heard_upto >= self._loud_upto + int(
            PARAKEET_TAIL_SECONDS * SAMPLE_RATE * 2) and self._spoke

    def settled(self) -> str:
        """All the words so far, with the stretch being said heard whole
        now rather than when its turn comes."""

        if self._spoke and self._pcm and not self._heard_whole():
            self._partial = _parakeet_text(self._model, bytes(self._pcm))
            self._heard_upto = len(self._pcm)
        if self._partial and not self._real(self._partial):
            return " ".join(p for p in self._said if p).strip()
        return self.words()

    def _block(self, block: bytes) -> None:
        self._pcm += block
        loud = _level(block) >= self._threshold
        self._spoke = self._spoke or loud
        if loud:
            self._loud_upto = len(self._pcm)
        self._quiet = 0.0 if loud else self._quiet + self._seconds(
            len(block))
        if not self._spoke:
            # Nothing said yet: none of the quiet before it is kept.
            self._pcm = self._pcm[-int(SAMPLE_RATE * 2 * 0.3):]
            return
        length = self._seconds(len(self._pcm))
        if (self._quiet >= PARAKEET_PAUSE_SECONDS
                or (length >= PARAKEET_STRETCH_SECONDS and not loud)
                or length >= PARAKEET_LONGEST_SECONDS):
            self._done()
        elif self._live and self._seconds(
                len(self._pcm) - self._heard_upto) >= self._every:
            self._heard_upto = len(self._pcm)
            began = time.monotonic()
            self._partial = _parakeet_text(self._model, bytes(self._pcm))
            took = time.monotonic() - began
            # Busy with something else, the GPU is left more of its time.
            self._every = max(PARAKEET_LIVE_SECONDS,
                              took / PARAKEET_GPU_SHARE)

    def feed(self, pcm: bytes) -> str:
        step = BLOCK_FRAMES * 2
        for start in range(0, len(pcm) - len(pcm) % 2, step):
            self._block(pcm[start:start + step])
        return self.words()

    def words(self) -> str:
        return " ".join(p for p in self.pieces() if p).strip()

    def pieces(self) -> list[str]:
        return [*self._said, self._partial]

    def ended(self) -> list[str]:
        self._done()
        return list(self._said)

    def final(self) -> str:
        return " ".join(p for p in self.ended() if p).strip()

    def close(self) -> None:
        self._pcm = bytearray()


def _fallback_hearing(live: bool, why: str):
    """When Parakeet was only the default and will not load, Vosk hears
    instead, the way it did before, if its small model is here."""

    if listening_picked() or not is_parakeet(vosk_model()):
        return None, why
    if not listening_installed(DEFAULT_VOSK_MODEL):
        return None, why
    try:
        import vosk

        with _models_lock:
            model = _load_vosk(vosk_model_dir(DEFAULT_VOSK_MODEL))
    except Exception:  # noqa: BLE001
        return None, why
    logging.getLogger(__name__).warning(
        "Parakeet could not listen (%s); Vosk is listening instead.", why)
    return Hearing(vosk.KaldiRecognizer(model, SAMPLE_RATE), live=live), ""


class ExtensionHearing:
    """Hearing through an extension's listening model: the audio is kept
    as it comes, and heard whole once the speaker stops, so there are no
    words while they talk."""

    def __init__(self, found) -> None:
        self._extension, self._speech = found
        self._pcm = bytearray()

    def feed(self, pcm: bytes) -> str:
        self._pcm += pcm
        return ""

    def words(self) -> str:
        return ""

    def pieces(self) -> list[str]:
        return []

    def ended(self) -> list[str]:
        return [self.final()]

    def final(self) -> str:
        from . import extensions

        if not self._pcm:
            return ""
        try:
            return extensions.transcribe_pcm(
                self._extension, self._speech, bytes(self._pcm))
        except extensions.ExtensionError:
            return ""
        finally:
            self._pcm = bytearray()

    def close(self) -> None:
        self._pcm = bytearray()


class OnyxHearing:
    """Keep a single utterance, sending it only once it is finished.

    Onyx's endpoint is not streaming; local wake/streaming models are
    unchanged, and abandoned recordings are never uploaded.
    """

    def __init__(self) -> None:
        self._pcm = bytearray()
        self.error = ""

    def feed(self, pcm: bytes) -> str:
        if len(self._pcm) + len(pcm) <= onyx3.MAX_PCM:
            self._pcm += pcm
        else:
            self.error = "Onyx 3 accepts at most 120 seconds of speech."
        return ""

    def words(self) -> str:
        return ""

    def pieces(self) -> list[str]:
        return []

    def ended(self) -> list[str]:
        return [self.final()]

    def final(self) -> str:
        try:
            if not self._pcm or self.error:
                return ""
            return onyx3.transcribe(bytes(self._pcm))
        except onyx3.OnyxError as exc:
            self.error = str(exc)
            return ""
        finally:
            self.close()

    def close(self) -> None:
        self._pcm.clear()


def _hearing(live: bool = True):
    """What hears speech with the listening model in use. Returns
    `(hearing, "")`, or `(None, reason)` when it cannot be used."""

    if apple_listen.is_apple(vosk_model()):
        if not apple_listen.available():
            return None, ("This Mac's speech recognition needs a Mac with "
                          "Xcode's command line tools.")
        return apple_listen.AppleHearing(), ""

    if vosk_model() == onyx3.LISTEN:
        if not onyx3.supports_voice("listening"):
            return None, "Onyx 3's listening checkpoint is not ready."
        return OnyxHearing(), ""

    if is_extension(vosk_model()):
        found = _extension_speech(vosk_model(), "listening")
        if found is None:
            return None, (f"{vosk_model()} is not installed: its extension "
                          "is gone. Pick another listening model.")
        return ExtensionHearing(found), ""

    if is_parakeet(vosk_model()):
        if not parakeet_supported():
            return None, PARAKEET_NOT_HERE
        if vosk_model() not in PARAKEET_MODELS:
            return None, (f"{vosk_model()} is not a Parakeet model Flash "
                          "offers. Pick another listening model.")
        try:
            import parakeet_mlx  # noqa: F401
        except Exception:  # noqa: BLE001
            return _fallback_hearing(live, PARAKEET_HINT)
        try:
            with _models_lock:
                return ParakeetHearing(_load_parakeet(), live=live), ""
        except Exception as exc:  # noqa: BLE001
            return _fallback_hearing(
                live, f"could not load the listening model: {exc}")

    moonshine = is_moonshine(vosk_model())
    try:
        if moonshine:
            import moonshine_voice  # noqa: F401
        else:
            import vosk
    except Exception:  # noqa: BLE001
        return None, install_hint() if moonshine else INSTALL_HINT

    try:
        with _models_lock:
            if moonshine:
                return MoonshineHearing(_load_moonshine()), ""
            model = _load_listener()
    except Exception as exc:  # noqa: BLE001
        return None, f"could not load the listening model: {exc}"

    return Hearing(vosk.KaldiRecognizer(model, SAMPLE_RATE), live=live), ""


# The words shown while someone talks can come from a model of their own:
# a small, quick one that keeps up word by word and may get a few wrong,
# while the listening model hears what was said once they stop, and that
# is what goes in. "same" lets the listening model show its own words as
# it hears them (what it always did), and "none" shows none at all. Kept
# light: Vosk Small runs on the processor, so the GPU stays free, and
# with it in use Parakeet hears each stretch only once, when it is done.
STREAMING_SETTING = "VOICE_LIVE_MODEL"
STREAMING_SAME = "same"
STREAMING_NONE = "none"
STREAMING_CHOICES = (
    Choice(STREAMING_SAME, 0,
           "The listening model: its own words, as it hears you"),
    Choice(DEFAULT_VOSK_MODEL, 41_205_931,
           "Vosk Small: instant and the lightest, a little rough"),
    Choice(f"{MOONSHINE}tiny", _moonshine_size(f"{MOONSHINE}tiny"),
           "Moonshine Tiny: quick, and closer to right"),
    Choice(f"{MOONSHINE}small", _moonshine_size(f"{MOONSHINE}small"),
           "Moonshine Small: smoother still, a little more work"),
    Choice(STREAMING_NONE, 0, "None: the words show once you stop"),
)
# The streaming model loaded, apart from the listening model's own.
_streamer = None


def streaming_model() -> str:
    """The streaming model picked (VOICE_LIVE_MODEL): a model's name,
    "same" or "none". Anything else is "same"."""

    picked = _setting(STREAMING_SETTING, STREAMING_SAME).strip()
    names = {c.name for c in STREAMING_CHOICES}
    return picked if picked in names else STREAMING_SAME


def streaming_installed(name: str) -> bool:
    """Whether streaming model NAME can be used as it is."""

    if name in (STREAMING_SAME, STREAMING_NONE):
        return True
    return listening_installed(name)


def streaming_needs(name: str) -> str:
    """How to install what streaming model NAME runs on, if it is not."""

    if is_moonshine(name) and not moonshine_ready():
        return MOONSHINE_HINT
    return ""


def streaming_apart() -> str:
    """The streaming model in use apart from the listening model, or ""
    when the listening model shows its own words (or none are shown).
    One picked but not here yet, or the listening model itself, is ""."""

    name = streaming_model()
    if name in (STREAMING_SAME, STREAMING_NONE) or name == vosk_model():
        return ""
    if not streaming_installed(name) or streaming_needs(name):
        return ""
    if is_vosk(name):
        try:
            import vosk  # noqa: F401
        except Exception:  # noqa: BLE001
            return ""
    return name


def _streaming_hearing(name: str):
    """A hearing with streaming model NAME, which only shows words."""

    global _streamer

    with _models_lock:
        if _streamer is None or _streamer[0] != name:
            if is_moonshine(name):
                from moonshine_voice import ModelArch, Transcriber

                arch = ModelArch[MOONSHINE_MODELS[name][0]]
                _streamer = (name, Transcriber(str(MODELS_DIR / name), arch))
            else:
                import vosk

                vosk.SetLogLevel(-1)
                _streamer = (name, vosk.Model(str(vosk_model_dir(name))))
        model = _streamer[1]
    if is_moonshine(name):
        return MoonshineHearing(model)
    import vosk

    return Hearing(vosk.KaldiRecognizer(model, SAMPLE_RATE), live=True)


def _streaming_apart_hearing():
    """A hearing with the streaming model apart, or None when there is
    none, or it would not load (the listening model's own words show)."""

    name = streaming_apart()
    if not name:
        return None
    try:
        return _streaming_hearing(name)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "The streaming model %s could not load (%s); the listening "
            "model shows the words instead.", name, exc)
        return None


def live_hearing():
    """What shows the words while someone talks: the streaming model, or
    the listening model itself. Returns `(hearing, "")`, `(None, "")`
    when no words are shown, or `(None, reason)`."""

    if streaming_model() == STREAMING_NONE:
        return None, ""
    apart = _streaming_apart_hearing()
    if apart is not None:
        return apart, ""
    return _hearing()


# The audio of the last turn listen() recorded, on each thread, for telling
# who said it (voiceprint). Kept only until the next turn.
_last_turn = threading.local()
# The longest stretch of it kept.
LAST_TURN_SECONDS = 30


def last_heard() -> bytes:
    """The audio of the turn listen() last recorded on this thread."""

    return getattr(_last_turn, "pcm", b"")


def listen(
    on_state: State, on_words: Optional[Callable[[str], None]] = None,
    settle: bool = False, limit: float = MAX_TURN_SECONDS,
    stop: Optional[Callable[[], bool]] = None,
) -> tuple[str, str]:
    """Record until the speaker stops, and return what was said. ON_WORDS
    is told the words so far, as they change, while they talk. SETTLE
    also ends the turn once the words have stopped changing for a
    pause, for a room that is never quiet (a video playing). LIMIT is
    the longest a turn can run, in seconds. STOP, asked about once a
    second, ends the turn at once with nothing heard when it says so
    (a call that went on elsewhere).

    Returns `(text, "")`, where `text` is empty when nothing was heard,
    or `("", reason)` when the microphone or the model was not usable.
    """

    try:
        import sounddevice
    except Exception:  # noqa: BLE001
        return "", INSTALL_HINT

    # The words shown come from the streaming model, when one apart is
    # in use: the listening model then only hears what goes in.
    showing = on_words is not None and streaming_model() != STREAMING_NONE
    streamer = _streaming_apart_hearing() if showing or settle else None
    hearing, why = _hearing(
        live=streamer is None and (showing or settle))
    if hearing is None:
        if streamer is not None:
            streamer.close()
        return "", why

    def close() -> None:
        hearing.close()
        if streamer is not None:
            streamer.close()

    shown = ""
    heard = False
    quiet = 0.0
    elapsed = 0.0
    # What was said, heard whole at this pause, so a finished sentence
    # ends the turn sooner: None until then.
    whole: Optional[str] = None
    settled = getattr(hearing, "settled", None)
    # When the words last changed.
    changed = 0.0
    asked = 0.0
    step = BLOCK_FRAMES / SAMPLE_RATE

    # Read once per turn so a /set during the session takes effect.
    threshold = silence_threshold()
    pause = silence_seconds()
    patience = no_speech_seconds()

    try:
        with sounddevice.RawInputStream(
            device=input_device(),
            samplerate=SAMPLE_RATE,
            blocksize=BLOCK_FRAMES,
            dtype="int16",
            channels=1,
        ) as stream:
            on_state("listening")
            _last_turn.pcm = b""
            kept: list[bytes] = []
            room = LAST_TURN_SECONDS * SAMPLE_RATE * 2

            while elapsed < limit:
                block, _overflowed = stream.read(BLOCK_FRAMES)
                block = bytes(block)
                if room > 0:
                    kept.append(block)
                    room -= len(block)
                words = hearing.feed(block)
                if streamer is not None:
                    words = streamer.feed(block)
                if words != shown:
                    shown = words
                    changed = elapsed
                    if showing:
                        on_words(words)
                elapsed += step

                if stop is not None and elapsed - asked >= 1.0:
                    asked = elapsed
                    if stop():
                        close()
                        return "", ""

                # A turn that trails off ("so, umm", "and the") waits
                # longer for the rest; a finished one goes at the pause.
                wait = pause * (_end_pause(shown) if whole is None
                                else _end_pause(whole, True))
                if settle and shown and elapsed - changed >= wait:
                    break

                if _level(block) >= threshold:
                    heard = True
                    quiet = 0.0
                    whole = None
                    continue

                quiet += step
                if heard and whole is None and settled is not None \
                        and quiet >= SETTLE_PAUSE:
                    whole = settled()

                if heard and quiet >= wait:
                    break

                if not heard and elapsed >= patience:
                    close()
                    return "", ""
    except KeyboardInterrupt:
        # Cancelling a turn is not a microphone fault, and the caller
        # says so differently, so it goes straight up.
        close()
        raise
    except Exception as exc:  # noqa: BLE001
        close()
        return "", f"{MIC_HINT} ({exc})"

    on_state("transcribing")
    _last_turn.pcm = b"".join(kept)
    if streamer is not None:
        streamer.close()

    text = hearing.final()
    why = getattr(hearing, "error", "")
    return ("", why) if why else (text, "")


# Said while Flash is talking, the interrupt word cuts the reply off. It
# is matched as a whole word, so "interrupted" does not trigger it.
INTERRUPT_PHRASES = {"stop talking", "be quiet", "shut up"}


def _heard_interruption(text: str) -> bool:
    """True when what came through the microphone asks Flash to stop."""

    said = re.sub(r"[^a-z ]", "", (text or "").lower())
    said = " ".join(said.split())

    if not said:
        return False

    word = interrupt_word()

    # A one-word setting has to match a whole word, so "interrupted"
    # does not trigger it; a phrase is matched as the phrase.
    if word in said if " " in word else word in said.split():
        return True

    return any(phrase in said for phrase in INTERRUPT_PHRASES)


class _Barge:
    """Listens for an interruption while a reply is being read aloud.

    Recognition runs on a thread of its own so playback is never held up
    waiting for it, and every failure here is silent: a machine that
    cannot open the microphone can still be listened to, it just cannot
    be talked over.
    """

    def __init__(self, how: str = "word", line: str = "") -> None:
        self.heard = threading.Event()
        self._done = threading.Event()
        self._thread = None
        # "anything": any words said over LINE, not LINE's own, cut it.
        self.how = how
        self.line = line

    def __enter__(self):
        try:
            import sounddevice
            import vosk

            model = _load_listener()
        except Exception:  # noqa: BLE001
            return self

        self._thread = threading.Thread(
            target=self._watch,
            args=(sounddevice, vosk, model),
            daemon=True,
        )
        self._thread.start()

        return self

    def __exit__(self, *_) -> bool:
        self._done.set()

        if self._thread is not None:
            self._thread.join(timeout=1.0)

        return False

    def _watch(self, sounddevice, vosk, model) -> None:
        recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE)

        try:
            with sounddevice.RawInputStream(
                device=input_device(),
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                dtype="int16",
                channels=1,
            ) as stream:
                while not self._done.is_set():
                    block, _overflowed = stream.read(BLOCK_FRAMES)

                    # Partial results are what make this feel immediate:
                    # the word lands before the sentence is finished.
                    if recognizer.AcceptWaveform(bytes(block)):
                        said = json.loads(recognizer.Result()).get("text")
                    else:
                        said = json.loads(
                            recognizer.PartialResult()
                        ).get("partial")

                    if _heard_interruption(said) or (
                            self.how == "anything"
                            and _talked_over(said, self.line)):
                        self.heard.set()
                        return
        except Exception:  # noqa: BLE001, S110  # nosec B110
            # No microphone here just means the reply cannot be cut off.
            pass


def _load_speaker():
    """Load and cache the Piper voice and the sample rate it speaks at.

    Cached against the voice file, so a new VOICE_PIPER_VOICE is heard
    rather than ignored in favour of the one already loaded.
    """

    global _speaker

    name = piper_voice()
    if name == onyx3.SPEAK:
        return _OnyxVoice(), _OnyxVoice.rate
    if is_extension(name):
        found = _extension_speech(name, "speaking")
        if found is None:
            raise RuntimeError(f"{name} is not installed: its extension is "
                               "gone. Pick another voice.")
        voice = _ExtensionVoice(*found)
        return voice, voice.rate
    if siri.is_siri(name):
        return _SiriVoice(name), SIRI_RATE
    if is_kokoro(name):
        if _speaker is None or _speaker[0] != name:
            _speaker = (name, _KokoroVoice(name), KOKORO_RATE)
        return _speaker[1], _speaker[2]
    if is_phonon(name):
        if _speaker is None or _speaker[0] != name:
            _speaker = (name, _PhononVoice(name), PHONON_RATE)
        return _speaker[1], _speaker[2]

    onnx, config = piper_paths()

    if _speaker is None or _speaker[0] != onnx:
        from piper import PiperVoice

        # A sound the voice lacks is dropped either way; Piper saying so
        # in the terminal, once per sound, only gets in the way.
        logging.getLogger("piper").setLevel(logging.ERROR)

        settings = json.loads(config.read_text(encoding="utf-8"))
        rate = int(settings.get("audio", {}).get("sample_rate", 22050))
        _speaker = (onnx, PiperVoice.load(str(onnx)), rate)

    return _speaker[1], _speaker[2]


# Symbols a voice cannot say as written, with the words it can. Longer
# ones first, so "->" is not read as "-" then ">".
_SAID_AS = (
    ("->", " to "), ("=>", " to "), ("\u2192", " to "), ("\u21d2", " to "),
    (">=", " at least "), ("\u2265", " at least "),
    ("<=", " at most "), ("\u2264", " at most "),
    ("!=", " is not "), ("\u2260", " is not "), ("==", " equals "),
    ("&&", " and "), ("||", " or "), ("&", " and "),
    ("\u00b1", " plus or minus "), ("\u00d7", " times "),
    ("\u00f7", " divided by "), ("\u00b0", " degrees "),
    ("\u2044", " over "),
    ("+", " plus "), ("=", " equals "), ("@", " at "),
)
# Marks from code and Markdown, said as a pause, not spelled out.
# Brackets above all: Piper takes [[ ... ]] as raw phonemes, and reads
# whatever is inside as sounds its voice may not have.
_UNSAID = re.compile(r"[\[\]{}<>|`*#^~_\\\u2022\u2023\u25e6]+")


def fit_for_voice(text: str) -> str:
    """TEXT in words a voice can say.

    Code, paths, and symbols come through otherwise as sounds the voice
    has none of: Piper drops them with a warning, and what is left comes
    out garbled.
    """

    # Compatibility forms first: ² as 2, ﬁ as fi, a full-width letter
    # as itself.
    text = unicodedata.normalize("NFKC", text or "")
    for mark, words in _SAID_AS:
        text = text.replace(mark, words)
    text = _UNSAID.sub(" ", text)
    return " ".join(text.split())


def sentences(text: str) -> list[str]:
    """TEXT in sentences, each with the mark that ends it."""

    return [s.strip() for s in _SENTENCE_BREAK.split(text or "") if s.strip()]


def delivery(sentence: str, style: Style) -> tuple[dict, float]:
    """How SENTENCE is said in STYLE: Piper's settings for it, and the
    seconds of quiet after it. Empty settings leave the voice's own."""

    if not style.feeling:
        return {}, 0.0
    pace, feeling, breath = style.pace, style.feeling, style.breath
    end = sentence.rstrip("\"')] ")
    if end.endswith("?"):
        pace *= 1.04
        feeling += 0.04
    elif end.endswith("!"):
        pace *= 0.95
        feeling += 0.08
    elif end.endswith(("...", "\u2026")):
        pace *= 1.06
        breath *= 1.6
    return {
        "length_scale": round(pace, 3),
        "noise_scale": round(feeling, 3),
        "noise_w": style.rhythm,
    }, breath


# A voice that makes a whole piece before any of it plays (Kokoro, an
# extension's) starts sooner on a short one: a long sentence is said in
# parts, cut at a comma or the like past this many characters.
FIRST_PART_CHARS = 90


def _parts(sentence: str) -> list[str]:
    if len(sentence) <= FIRST_PART_CHARS:
        return [sentence]
    out, rest = [], sentence
    while len(rest) > FIRST_PART_CHARS:
        cut = max(rest.rfind(mark, 30, FIRST_PART_CHARS + 40)
                  for mark in (", ", "; ", ": ", " - "))
        if cut < 0:
            break
        out.append(rest[:cut + 1].strip())
        rest = rest[cut + 1:].strip()
    return [*out, rest] if rest else out


def _pcm_chunks(voice, text: str, rate: int = 22050):
    """Yield raw 16-bit audio for `text`, across Piper's two APIs: a
    sentence at a time, each said as the voice style has it, with a
    breath after it."""

    from . import humanvoice

    text = humanvoice.for_ear(text or "")
    if not fit_for_voice(humanvoice.strip(text)) and \
            not humanvoice.pieces(text)[1]:
        return

    whole = isinstance(voice, (_KokoroVoice, _PhononVoice, _ExtensionVoice,
                               _SiriVoice))
    style = STYLES[voice_style()]
    if not style.feeling and not whole and text == humanvoice.strip(text):
        yield from _said(voice, fit_for_voice(text), {})
        return
    for sentence in sentences(text):
        mood, pieces = humanvoice.pieces(sentence)
        said = humanvoice.strip(sentence)
        settings, breath = delivery(said, style) if style.feeling \
            else ({}, 0.0)
        how = humanvoice.delivery(mood, said, vary=bool(style.feeling))
        if how.pace != 1.0:
            settings = {**settings, "length_scale": round(
                settings.get("length_scale", 1.0) * how.pace, 3)}
        for kind, piece in pieces:
            if kind == "sound":
                yield from _sound(voice, piece, rate, settings)
                continue
            piece = fit_for_voice(piece)
            for part in (_parts(piece) if whole else [piece]):
                if part:
                    raw = b"".join(_said(voice, part, settings))
                    yield humanvoice.louder(
                        humanvoice.color_audio(raw, rate, mood), how.gain)
        if breath:
            yield b"\x00\x00" * int(rate * breath)


def _sound(voice, name: str, rate: int, settings: dict):
    """The sound NAME a person makes ([laugh], [sigh], ...): a rush of
    air, or a word said as the sound, a little quicker and softer than
    the words around it. Breathing is not voiced."""

    from . import humanvoice

    if name in humanvoice.SILENT_SOUNDS:
        return
    if name in humanvoice.SAID_SOUNDS:
        quicker = {**settings, "length_scale": round(
            settings.get("length_scale", 1.0) * 0.9, 3)}
        yield humanvoice.louder(b"".join(_said(
            voice, humanvoice.SAID_SOUNDS[name], quicker)), 0.8)
        return
    yield humanvoice.air(rate, name)
    yield b"\x00\x00" * int(rate * 0.08)


# Kokoro's network, once loaded: every Kokoro voice speaks with it.
_kokoro = None


class _KokoroVoice:
    """A Kokoro voice, speaking as Flash asks a Piper voice to: 16-bit
    audio for each piece of text, at a pace."""

    def __init__(self, name: str) -> None:
        global _kokoro

        try:
            from kokoro_onnx import Kokoro
        except Exception:  # noqa: BLE001
            raise RuntimeError(KOKORO_HINT) from None
        onnx, voices = kokoro_paths()
        if _kokoro is None or _kokoro[0] != onnx:
            _kokoro = (onnx, Kokoro(str(onnx), str(voices)))
        self.model = _kokoro[1]
        self.voice = name[len(KOKORO):]
        self.lang = KOKORO_ACCENTS.get(self.voice[:1], "en-us")

    def pcm(self, text: str, pace: float = 1.0) -> bytes:
        import numpy

        samples, _rate = self.model.create(
            text, voice=self.voice, speed=1.0 / max(pace, 0.5),
            lang=self.lang,
        )
        clipped = numpy.clip(samples, -1.0, 1.0)
        return (clipped * 32767).astype("<i2").tobytes()


# Phonon's model, once loaded: every Phonon voice speaks with it.
_phonon = None


def _phonon_model():
    """Phonon's model, from its folder here; from its own download if that
    will not load, which it keeps in a cache of its own."""

    global _phonon

    try:
        import ptts
    except Exception:  # noqa: BLE001
        raise RuntimeError(PHONON_HINT) from None
    if _phonon is None:
        folder = phonon_dir()
        catalog = folder / "voices.jsonl"
        if not catalog.is_file():
            _write_phonon_catalog()
        try:
            _phonon = ptts.TTS(str(folder), lang="en", quant="q8",
                               voice_catalog=str(catalog))
        except Exception:  # noqa: BLE001
            _phonon = ptts.TTS(PHONON_REMOTE, lang="en", quant="q8",
                               voice_catalog=str(catalog))
    return _phonon


class _PhononVoice:
    """A Phonon voice, speaking as Flash asks a Piper voice to: 16-bit
    audio for each piece of text. It keeps its own pace: Phonon has no
    setting for one."""

    def __init__(self, name: str) -> None:
        key = name[len(PHONON):]
        if key not in PHONON_VOICES:
            raise RuntimeError(f"{name} is not a Phonon voice Flash has.")
        self.voice = PHONON_VOICES[key][0]
        self.model = _phonon_model()

    def pcm(self, text: str, pace: float = 1.0) -> bytes:
        import numpy

        samples = self.model.synth(text, voice=self.voice)
        clipped = numpy.clip(numpy.asarray(samples, dtype="float32"),
                             -1.0, 1.0)
        return (clipped * 32767).astype("<i2").tobytes()


class _OnyxVoice:
    """Onyx 3 native synthesis, exposed to the normal voice renderer."""

    rate = 22050

    def pcm(self, text: str, pace: float = 1.0) -> bytes:
        pcm, rate = onyx3.speak_pcm(text)
        return pcm if rate == self.rate else _resample(pcm, rate, self.rate)


class _ExtensionVoice:
    """An extension's voice, speaking as a Piper voice is asked to."""

    def __init__(self, extension, speech) -> None:
        self.extension = extension
        self.speech = speech
        self.rate = speech.rate

    def pcm(self, text: str, pace: float = 1.0) -> bytes:
        from . import extensions

        try:
            pcm, rate = extensions.speak_pcm(
                self.extension, self.speech, text, pace)
        except extensions.ExtensionError as exc:
            raise RuntimeError(str(exc)) from None
        if rate != self.rate:
            pcm = _resample(pcm, rate, self.rate)
        return pcm


SIRI_RATE = 48000


class _SiriVoice:
    """A Siri voice of this Mac, speaking as a Piper voice is asked to. It
    keeps its own delivery: only the pace is passed on."""

    rate = SIRI_RATE

    def __init__(self, name: str) -> None:
        if not siri.installed(name):
            raise RuntimeError(f"{name} is not installed. {siri.HOW_TO_GET}")
        self.name = name

    def pcm(self, text: str, pace: float = 1.0) -> bytes:
        try:
            pcm, rate = siri.speak_pcm(self.name, text, pace)
        except siri.SiriError as exc:
            raise RuntimeError(str(exc)) from None
        if rate != self.rate:
            pcm = _resample(pcm, rate, self.rate)
        return pcm


def _resample(pcm: bytes, rate: int, wanted: int) -> bytes:
    """16-bit mono PCM at RATE, at WANTED instead: the nearest sample."""

    import array

    samples = array.array("h", pcm[:len(pcm) - len(pcm) % 2])
    count = int(len(samples) * wanted / rate)
    out = array.array("h", (samples[min(len(samples) - 1,
                                        int(i * rate / wanted))]
                            for i in range(count)))
    return out.tobytes()


def _said(voice, text: str, settings: dict):
    """TEXT in VOICE, with SETTINGS, in whichever API this Piper has, or
    in Kokoro or an extension's voice, which take the pace and leave the
    rest."""

    if isinstance(voice, (_KokoroVoice, _PhononVoice, _ExtensionVoice,
                          _SiriVoice, _OnyxVoice)):
        yield voice.pcm(text, settings.get("length_scale", 1.0))
        return

    if hasattr(voice, "synthesize_stream_raw"):
        yield from voice.synthesize_stream_raw(text, **settings)
        return

    config = None
    if settings:
        try:
            from piper import SynthesisConfig
        except ImportError:  # a Piper without it reads in its own way
            SynthesisConfig = None
        if SynthesisConfig is not None:
            config = SynthesisConfig(
                length_scale=settings["length_scale"],
                noise_scale=settings["noise_scale"],
                noise_w_scale=settings["noise_w"],
            )
    for chunk in voice.synthesize(text, syn_config=config):
        audio = getattr(chunk, "audio_int16_bytes", None)
        yield audio if audio is not None else bytes(chunk)


def speak(text: str, speaker: str = "",
          kind: str = "voice") -> tuple[str, bool]:
    """Read `text` aloud, stopping if it is interrupted: in Flash's voice,
    or in SPEAKER, another Kokoro voice (a spark's, on a call). KIND
    "voice" or "calls" says which interrupting setting applies.

    Returns `(reason, interrupted)`: `reason` is "" unless the reply
    could not be played at all, and `interrupted` says whether saying
    "interrupt" (or Ctrl+C) cut it short.
    """

    text = text.strip()

    if not text:
        return "", False

    try:
        import sounddevice
    except Exception:  # noqa: BLE001
        return INSTALL_HINT, False

    try:
        if speaker and is_kokoro(speaker) and is_kokoro(piper_voice()):
            voice, rate = _KokoroVoice(speaker), KOKORO_RATE
        elif speaker and is_phonon(speaker) and is_phonon(piper_voice()):
            voice, rate = _PhononVoice(speaker), PHONON_RATE
        else:
            voice, rate = _load_speaker()
    except Exception as exc:  # noqa: BLE001
        return f"could not load the voice: {exc}", False

    # Audio is written a tenth of a second at a time so an interruption
    # lands on the word being said, not at the end of the sentence.
    slice_bytes = max(2, (rate // 10) * 2)
    interrupted = False

    try:
        # In a terminal nothing takes Flash's own voice back out of what
        # the microphone hears, so there it waits for the word until told
        # otherwise.
        how = interrupt_how(kind) if kind != "voice" or \
            _setting("VOICE_INTERRUPT", "") else "word"
        with _Barge(how, text) as barge, \
                sounddevice.RawOutputStream(
            device=output_device(),
            samplerate=rate,
            dtype="int16",
            channels=1,
        ) as stream:
            for chunk in ahead(_pcm_chunks(voice, text, rate),
                               barge.heard):
                for start in range(0, len(chunk or b""), slice_bytes):
                    if barge.heard.is_set():
                        interrupted = True
                        break

                    stream.write(chunk[start:start + slice_bytes])

                if interrupted:
                    # Drop whatever is still queued, rather than letting
                    # the device finish the buffered sentence.
                    _abort(stream)
                    break
            # Cut off while the next piece was still being made.
            if not interrupted and barge.heard.is_set():
                interrupted = True
                _abort(stream)
    except KeyboardInterrupt:
        # Cutting the reply short is a normal way to use voice mode, not
        # a failure worth reporting.
        return "", True
    except Exception as exc:  # noqa: BLE001
        return f"could not play the reply: {exc}", False

    return "", interrupted


# How many pieces of speech are made ahead of the one playing: the next
# sentence is being made while this one is said, so there is no gap.
AHEAD = 2


def ahead(pieces, stop: Optional[threading.Event] = None):
    """PIECES, made on a thread of their own, AHEAD of the one being
    taken: while one plays, the next is made. Stops making them when
    STOP is set."""

    import queue

    made: queue.Queue = queue.Queue(maxsize=AHEAD)
    done = object()
    failed: list = []

    def make() -> None:
        try:
            for piece in pieces:
                while True:
                    if stop is not None and stop.is_set():
                        return
                    try:
                        made.put(piece, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except Exception as exc:  # noqa: BLE001  (raised where it is taken)
            failed.append(exc)
        finally:
            while True:
                try:
                    made.put(done, timeout=0.1)
                    return
                except queue.Full:
                    if stop is not None and stop.is_set():
                        return

    threading.Thread(target=make, daemon=True).start()
    while True:
        piece = made.get()
        if piece is done:
            break
        yield piece
    if failed:
        raise failed[0]


def _abort(stream) -> None:
    """Discard audio the device has already buffered, if it can."""

    try:
        stream.abort()
    except Exception:  # noqa: BLE001, S110  # nosec B110
        # Stopping mid-reply is best effort; closing the stream ends it
        # either way.
        pass


# The page asks for both from threads of its own; loading a model twice
# at once would only waste the memory of one, and Piper is not promised
# to be safe to call from two threads together.
_models_lock = threading.Lock()


def transcribe(pcm: bytes, turn: bool = False) -> tuple[str, str]:
    """What was said in PCM: 16 kHz mono 16-bit audio, as the web page
    records it. Returns `(text, "")`, or `("", reason)` when the listening
    model cannot be used. TURN: said in a conversation, so what was only a
    noise is nothing."""

    def finish(hearing):
        block = BLOCK_FRAMES * 2
        own = isinstance(hearing, ParakeetHearing)
        if own:
            hearing.speech_only = turn
        try:
            for start in range(0, len(pcm) - len(pcm) % 2, block):
                hearing.feed(pcm[start:start + block])
            text = hearing.final()
            # Apple's recognizer reports errors separately from valid silence.
            why = getattr(hearing, "error", "")
            if turn and text and not own and realspeech.noise(pcm):
                text = ""
            if own and text:
                said = realspeech.Said(text)
                said.sure = hearing.sure
                text = said
            return ("", why) if why else (text, "")
        except Exception:
            try:
                hearing.close()
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "Could not close a failed listening stream.")
            raise

    try:
        hearing, why = _hearing(live=False)
        if hearing is None:
            return "", why
        return finish(hearing)
    except Exception as exc:  # noqa: BLE001 -- speech engine runtime failure
        # Never include the actual audio, transcript or extension error
        # contents in the log. A native runtime can fail after loading.
        why = _broke(exc)
        logging.getLogger(__name__).warning("%s", why)
        # Keep the established policy: only the automatically selected
        # Parakeet model may transparently fall back to installed Vosk.
        try:
            fallback, _ = _fallback_hearing(False, why)
            if fallback is not None:
                return finish(fallback)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "The local listening fallback also failed.")
        return "", why


# The web page's words as they are spoken: it sends the microphone a
# piece at a time while the speaker talks, and shows what comes back,
# heard by the streaming model. What it sends once they stop is heard
# whole by the listening model, in transcribe(), and takes their place.
LIVE_IDLE_SECONDS = 60.0
LIVE_STREAMS = 8
# A pause this long, in seconds, and what was said so far is heard whole,
# to tell a finished sentence from a breath in the middle of one.
SETTLE_PAUSE = 0.25
# The longest recording heard again, all of it, at a pause (settle).
SETTLE_SECONDS = 20
_live: dict[str, tuple[float, object, threading.Lock]] = {}
_live_lock = threading.Lock()
# What each of them has recorded so far, and, from settle(), a turn heard
# whole at the first pause in it: by how much had been recorded then.
_live_pcm: dict[str, bytearray] = {}
_settled: dict[str, tuple[float, bytes, str]] = {}


def hear_live(stream: str, pcm: bytes, end: bool = False) -> tuple[str, str]:
    """The words so far in STREAM, once PCM (16 kHz mono 16-bit) is
    heard too. END lets it go. Returns `(words, "")`, or `("", reason)`
    when the listening model cannot be used."""

    now = time.monotonic()
    with _live_lock:
        # A page that went away without saying it was done.
        gone = [_live.pop(k) for k, v in list(_live.items())
                if now - v[0] > LIVE_IDLE_SECONDS]
        if end and stream in _live:
            gone.append(_live.pop(stream))
        found = None if end else _live.get(stream)
        for old in [k for k in _live_pcm if k not in _live]:
            del _live_pcm[old]
    _let_go(gone)
    if end:
        return "", ""
    if found is None:
        # The streaming model, when one is picked: it keeps up word by
        # word, and the listening model hears it all once they stop.
        hearing, why = live_hearing()
        if hearing is None:
            return "", why
        if isinstance(hearing, ParakeetHearing):
            hearing.speech_only = True
        found = (now, hearing, threading.Lock())
        with _live_lock:
            while len(_live) >= LIVE_STREAMS:
                oldest = min(_live, key=lambda k: _live[k][0])
                gone.append(_live.pop(oldest))
            kept = _live.setdefault(stream, found)
        if kept is not found:
            gone.append(found)
        _let_go(gone)
        found = kept
    _, hearing, lock = found

    def feed(sound: bytes) -> str:
        block = BLOCK_FRAMES * 2
        said = hearing.words()
        for start in range(0, len(sound) - len(sound) % 2, block):
            said = hearing.feed(sound[start:start + block])
        return said

    with lock:
        kept_pcm = _live_pcm.setdefault(stream, bytearray())
        if len(kept_pcm) < MAX_TURN_SECONDS * SAMPLE_RATE * 2:
            kept_pcm += pcm
        try:
            words = feed(pcm)
        except Exception as exc:  # noqa: BLE001 -- the engine broke
            # What hears instead starts from the beginning of the turn.
            hearing, why = _fallback_hearing(True, _broke(exc))
            if hearing is None:
                with _live_lock:
                    _live.pop(stream, None)
                return "", why
            words = feed(bytes(kept_pcm))
    with _live_lock:
        if stream in _live:
            _live[stream] = (time.monotonic(), hearing, lock)
    return words, ""


def _broke(exc: Exception) -> str:
    """What to say of a listening model that failed as it was used: never
    what it was hearing."""

    return (f"The listening model failed ({type(exc).__name__}). Pick "
            "another listening model in Settings > Voice models.")


def warm() -> None:
    """Load what listens, and have it hear a moment of nothing, so the
    first words said are heard as quickly as the rest. Kept loaded too,
    for as long as this is asked now and then."""

    try:
        hearing, _why = _hearing(live=False)
        if hearing is None:
            return
        model = getattr(hearing, "_model", None)
        if isinstance(hearing, ParakeetHearing) and \
                time.monotonic() - _parakeet_heard > WARM_SECONDS:
            _parakeet_text(model, bytes(SAMPLE_RATE * 2))
        hearing.close()
    except Exception:  # noqa: BLE001, S110  # nosec B110 -- it loads then
        pass


def settle(stream: str) -> Optional[tuple[int, str]]:
    """STREAM's turn heard whole now, at a pause in it, rather than once
    the pause has run long enough to be the end of it: `(how much was
    recorded, the words)`, kept for take_settled(). None when it can't be,
    or when hearing it twice would cost something (an extension's model),
    and then the turn is heard once it is over, as ever."""

    if is_extension(vosk_model()):
        return None
    with _live_lock:
        found = _live.get(stream)
    if found is None:
        return None
    _, hearing, lock = found
    with lock:
        pcm = bytes(_live_pcm.get(stream, b""))
        own = getattr(hearing, "settled", None)
        # The listening model's own live words: only the last stretch is
        # left to hear, not all of the turn again.
        try:
            text = own() if own is not None and not streaming_apart() \
                else None
        except Exception:  # noqa: BLE001 -- heard whole at the end, then
            return None
    if text is None:
        if len(pcm) > SETTLE_SECONDS * SAMPLE_RATE * 2:
            return None
        text, why = transcribe(pcm, turn=True)
        if why:
            return None
    elif not text:
        pass
    elif not isinstance(hearing, ParakeetHearing):
        if realspeech.noise(pcm):
            text = ""
    else:
        text = realspeech.Said(text)
        text.sure = hearing.sure
    now = time.monotonic()
    with _live_lock:
        for old in [k for k, v in _settled.items()
                    if now - v[0] > LIVE_IDLE_SECONDS]:
            del _settled[old]
        while len(_settled) >= LIVE_STREAMS:
            del _settled[next(iter(_settled))]
        _settled[stream] = (now, pcm, text)
    return len(pcm), text


def take_settled(stream: str, size: int) -> Optional[tuple[bytes, str]]:
    """The recording and words settle() kept for STREAM, once, if they are
    for the first SIZE bytes of it: `(pcm, words)`, else None."""

    with _live_lock:
        found = _settled.pop(stream, None)
    if found is None or len(found[1]) != size or not size:
        return None
    return found[1], found[2]


def _let_go(gone: list) -> None:
    """Close the live hearings that were let go, each once it is not
    being fed."""

    for _, hearing, lock in gone:
        with lock:
            hearing.close()
    gone.clear()


# Listening for "Hey Flash" while the web page is open, so voice mode
# starts without a click. The page sends the microphone a piece at a time;
# the recognizer here is held to the wake phrases, which keeps it light
# and keeps everything else said out of it. Nothing it hears is kept.
WAKE_PHRASES = ("hey flash", "hi flash", "okay flash", "ok flash")
WAKE_SETTING = "VOICE_WAKE_WORD"
DEFAULT_WAKE_WORD = "hey flash"
WAKE_GREETINGS = ("hey", "hi", "okay", "ok")
MAX_WAKE_WORDS = 4
WAKE_IDLE_SECONDS = 30.0
WAKE_STREAMS = 4
_wake: dict[str, tuple[float, object, threading.Lock]] = {}
_wake_lock = threading.Lock()
# The last few seconds each stream heard, to hear again when it seems to
# have said the wake word.
WAKE_CONFIRM_SECONDS = 3.5
_wake_audio: dict[str, bytearray] = {}
# How close a word heard freely must sound to the name ("flesh" for "flash").
WAKE_NAME_LIKENESS = 0.75
# How close a word has to sound to Siri's name: series, syria and serie are.
SIRI_LIKENESS = 0.6


# At this sensitivity and above, the phrase wakes Flash as soon as it is
# heard, mid phrase. Below, only once it is said in full, and only when
# the listening model is sure enough of its words: less sure at higher
# sensitivity, so a video or a song sets it off less the lower it is.
WAKE_EAGER = 80
WAKE_WORDS = {"hey", "hi", "okay", "ok", "flash"}


def _wake_clean(text: str) -> str:
    return " ".join(re.findall(r"[a-z']+", str(text or "").lower()))


def wake_word() -> str:
    """What wakes Flash, as set (VOICE_WAKE_WORD): "hey flash" unless
    changed, in lower case."""

    return _wake_clean(_setting(WAKE_SETTING, DEFAULT_WAKE_WORD)) \
        or DEFAULT_WAKE_WORD


def wake_title() -> str:
    """The wake word as the page and the terminal write it: Hey Flash."""

    return " ".join(w.capitalize() for w in wake_word().split())


def wake_phrases(word: str = "") -> tuple[str, ...]:
    """Every phrase that wakes Flash: the wake word, and it after any
    greeting, so "hey nova" also takes "hi nova" and "okay nova", and
    "computer" also takes "hey computer"."""

    word = _wake_clean(word) or wake_word()
    first, _, rest = word.partition(" ")
    if first in WAKE_GREETINGS and rest:
        found = [f"{g} {rest}" for g in WAKE_GREETINGS]
    else:
        found = [word] + [f"{g} {word}" for g in WAKE_GREETINGS]
    return tuple(dict.fromkeys(found))


def wake_words() -> set[str]:
    return {w for phrase in wake_phrases() for w in phrase.split()}


def check_wake_word(word: str) -> str:
    """Why WORD cannot wake Flash, or "": one to four plain words, each
    one the listening model knows (it hears nothing else)."""

    cleaned = _wake_clean(word)
    if not cleaned:
        return "Say a word or two, in letters."
    if len(cleaned.split()) > MAX_WAKE_WORDS:
        return f"At most {MAX_WAKE_WORDS} words."
    if len(cleaned.replace(" ", "")) < 3:
        return "Too short: it would wake on almost anything."
    try:
        with _models_lock:
            model = _load_listener()
    except Exception:  # noqa: BLE001
        return ""  # no model yet: it is checked again once there is one
    finder = getattr(model, "find_word", None)
    if finder is None:
        return ""
    unknown = [w for w in cleaned.split() if finder(w) < 0]
    if unknown:
        return (f"The listening model does not know "
                f"{', '.join(repr(w) for w in unknown)}: pick words it "
                "knows, like a common name or word.")
    return ""


def _woke(result: str, key: str) -> bool:
    said = " ".join(_result_text(result, key).lower().split())
    return any(phrase in said for phrase in wake_phrases())


def wake_confidence(sensitivity: int) -> float:
    """How sure of each wake word the model has to be."""

    return 0.97 - 0.006 * max(0, min(100, sensitivity))


def _woke_surely(result: str, sensitivity: int) -> bool:
    """Whether a finished RESULT holds a wake phrase, every word of it
    heard surely enough for SENSITIVITY."""

    if not _woke(result, "text"):
        return False
    try:
        words = json.loads(result).get("result") or []
    except (ValueError, AttributeError):
        words = []
    sure = [
        float(word.get("conf", 1.0)) for word in words
        if isinstance(word, dict)
        and str(word.get("word", "")).lower() in wake_words()
    ]
    # A model that gives no confidences has only its words to go by.
    return not sure or min(sure) >= wake_confidence(sensitivity)


def _after_siri(heard: list[str]) -> list[str]:
    """HEARD without what was said to Siri: "hey Siri, ask Flash" is for
    Siri, which asks Flash itself, so the name in it wakes nothing here.
    Only a greeting said again after it starts afresh. The listening model
    doesn't always know Siri's name, so what sounds like it counts, where
    it is said as one: first, or straight after a greeting."""

    for at, word in enumerate(heard):
        if word in wake_words():
            continue
        if at and heard[at - 1] not in WAKE_GREETINGS:
            continue
        if difflib.SequenceMatcher(None, "siri", word).ratio() \
                < SIRI_LIKENESS:
            continue
        rest = heard[at + 1:]
        again = [n for n, w in enumerate(rest) if w in WAKE_GREETINGS]
        return heard[:at] + (_after_siri(rest[again[0]:]) if again else [])
    return heard


def _name_heard(said: str, phrases: list[str]) -> bool:
    """Whether SAID, heard freely, holds a wake phrase's name: each of its
    words other than a greeting, or something that sounds close to it."""

    heard = _after_siri(re.sub(r"[^a-z ]", " ", said.lower()).split())
    for phrase in phrases:
        names = [w for w in phrase.split() if w not in WAKE_GREETINGS] \
            or phrase.split()
        if all(any(difflib.SequenceMatcher(None, name, w).ratio()
                   >= WAKE_NAME_LIKENESS for w in heard) for name in names):
            return True
    return False


def _hear_freely(audio: bytes) -> Optional[str]:
    """AUDIO heard again with every word the model knows, or None from a
    model that cannot hear freely."""

    try:
        import vosk

        with _models_lock:
            model = _load_listener()
        free = vosk.KaldiRecognizer(model, SAMPLE_RATE)
        free.AcceptWaveform(audio)
        return _result_text(free.FinalResult(), "text")
    except Exception:  # noqa: BLE001
        return None


def _said_to_siri(said: str) -> bool:
    """Whether SAID was to Siri, with the wake word's name only in what
    Siri was asked."""

    heard = re.sub(r"[^a-z ]", " ", said.lower()).split()
    return _after_siri(heard) != heard and not _name_heard(
        said, wake_phrases())


def _wake_whose(audio: bytes) -> str:
    """Whose voice said the wake word in AUDIO, when knowing voices is used
    for the wake word only (voiceprint.wake_check); "" otherwise."""

    try:
        from . import voiceprint

        return voiceprint.wake_check(audio)
    except Exception:  # noqa: BLE001
        return ""


def hear_wake(stream: str, pcm: bytes, end: bool = False) -> tuple[bool, str]:
    """Whether the wake word was just said in STREAM, now PCM (16 kHz mono
    16-bit) is heard too. END lets it go. Returns `(woke, "")`, or
    `(False, reason)` when the listening model cannot be used."""

    now = time.monotonic()
    with _wake_lock:
        for key in [k for k, v in _wake.items()
                    if now - v[0] > WAKE_IDLE_SECONDS]:
            del _wake[key]
        for key in [k for k in _wake_audio if k not in _wake and k != stream]:
            del _wake_audio[key]
        if end:
            _wake.pop(stream, None)
            _wake_audio.pop(stream, None)
            return False, ""
        found = _wake.get(stream)
        heard = _wake_audio.setdefault(stream, bytearray())
        heard += pcm
        del heard[
            : max(0, len(heard) - int(WAKE_CONFIRM_SECONDS * SAMPLE_RATE * 2))
        ]
        recent = bytes(heard)
    phrases = wake_phrases()
    if found is not None and found[3] != phrases:
        # The wake word changed: a recognizer held to the old one goes.
        found = None
    if found is None:
        try:
            import vosk
        except Exception:  # noqa: BLE001
            return False, INSTALL_HINT
        try:
            with _models_lock:
                model = _load_listener()
        except Exception as exc:  # noqa: BLE001
            return False, f"could not load the listening model: {exc}"
        # Only the wake phrases, and "[unk]" for everything else said,
        # with how sure it is of each word.
        grammar = json.dumps([*phrases, "[unk]"])
        recognizer = vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar)
        if hasattr(recognizer, "SetWords"):
            recognizer.SetWords(True)
        found = (now, recognizer, threading.Lock(), phrases)
        with _wake_lock:
            while len(_wake) >= WAKE_STREAMS and stream not in _wake:
                del _wake[min(_wake, key=lambda k: _wake[k][0])]
            if stream in _wake and _wake[stream][3] == phrases:
                found = _wake[stream]
            else:
                _wake[stream] = found
    _, recognizer, lock, _ = found
    woke = False
    # The phrase, heard in full but less surely than the sensitivity asks:
    # the owner's voice saying it (voiceprint.wake_check) still wakes Flash.
    half_heard = False
    sensitivity = wake_sensitivity()
    with lock:
        block = BLOCK_FRAMES * 2
        for start in range(0, len(pcm) - len(pcm) % 2, block):
            piece = pcm[start:start + block]
            if recognizer.AcceptWaveform(piece):
                result = recognizer.Result()
                woke = _woke_surely(result, sensitivity)
                half_heard = half_heard or (not woke
                                            and _woke(result, "text"))
            elif sensitivity >= WAKE_EAGER:
                woke = _woke(recognizer.PartialResult(), "partial")
            if woke:
                # Heard once: the next phrase starts from nothing.
                recognizer.Reset()
                break
    # Listening only for the wake word, the model hears it in anything a
    # little like it (a TV, a cough, a word with the same vowels). So the
    # last few seconds are heard again, with every word it knows, and it
    # wakes only if the name is really in them.
    # With the owner's own sayings of it kept (wake_voice), a close match to
    # those can vouch for a phrase the free hearing missed in a noisy room,
    # and a very close one wakes Flash even when the model missed it.
    try:
        from . import wake_voice

        own = wake_voice.verdict(recent)
        # Whatever the model made of it, no voice in it is no wake word: a
        # tap or a rustle, heard as the phrase.
        voiced = not wake_voice.no_voice_in(recent)
    except Exception:  # noqa: BLE001
        own, voiced = "", True
    # With knowing voices used for the wake word only: whose voice it is,
    # asked only when there is a wake to make or to rescue.
    whose = ""
    if woke or half_heard or own == "tight":
        whose = _wake_whose(recent)
    if not woke and half_heard and whose == "owner":
        woke = not _said_to_siri(_hear_freely(recent) or "")
    elif woke and own != "tight":
        # A model that cannot hear freely is taken at its word.
        said = _hear_freely(recent)
        if said is not None and not _name_heard(said, phrases):
            # "Hey Siri, ask Flash" is Siri's, whoever says it.
            woke = (own == "loose" or whose == "owner") \
                and not _said_to_siri(said)
    elif not woke and own == "tight":
        woke = True
    # A voice Flash does not know (a TV, a video, a caller) wakes nothing.
    woke = woke and voiced and whose != "stranger"
    if woke and half_heard:
        with lock:
            recognizer.Reset()
    if woke:
        with _wake_lock:
            if stream in _wake_audio:
                _wake_audio[stream].clear()
    with _wake_lock:
        if stream in _wake:
            _wake[stream] = (time.monotonic(), recognizer, lock, phrases)
    return woke, ""


# Kokoro voices a spark on a call can be given, one each: clear, and
# unlike one another.
SPARK_KOKORO = ("af_heart", "am_michael", "bf_emma", "am_adam", "af_nicole",
                "bm_george", "af_sarah", "am_fenrir", "bf_isabella",
                "bm_lewis")
# With a voice that has no others, a spark's is Flash's set higher or
# lower, by this many cents.
SPARK_DETUNE = (-260, 220, -140, 320, -380, 120)


def can_speak_with(name: str) -> bool:
    """Whether voice NAME is ready to speak with now: downloaded, and
    what it runs on installed."""

    if not name or not voice_installed(name):
        return False
    if is_phonon(name):
        return phonon_ready()
    return kokoro_ready() if is_kokoro(name) else True


def spark_voice(spark_id: str, chosen: Optional[str] = None,
                pitch: Optional[int] = None) -> dict:
    """The voice SPARK_ID speaks in on a call: {"voice": NAME} for a voice
    of its own, and {"detune": cents} for the page to shift it by. The
    one the user chose for it, when it can speak with that; else one
    picked for it: another Kokoro voice when Flash speaks with Kokoro, or
    Flash's own voice shifted. {} for Flash."""

    if not spark_id:
        return {}
    import zlib

    from . import sparks  # deferred: sparks imports half of Flash

    # CHOSEN and PITCH: ones being tried, in place of what it has saved.
    spark = sparks.find(spark_id)
    if chosen is None:
        chosen = (getattr(spark, "voice", "") or "") if spark else ""
    if pitch is None:
        pitch = int(getattr(spark, "pitch", 0) or 0) if spark else 0
    found: dict
    if chosen and can_speak_with(chosen):
        found = {"voice": chosen}
    else:
        pick = zlib.crc32(spark_id.encode("utf-8"))
        own = piper_voice()
        if is_phonon(own):
            others = [v for v in PHONON_VOICES if PHONON + v != own]
            found = {"voice": PHONON + others[pick % len(others)]}
        elif is_kokoro(own):
            others = [v for v in SPARK_KOKORO if KOKORO + v != own]
            found = {"voice": KOKORO + others[pick % len(others)]}
        else:
            found = {"detune": SPARK_DETUNE[pick % len(SPARK_DETUNE)]}
    if pitch:
        # Chosen by the user: in place of any picked shift.
        found["detune"] = pitch * 100
    return found


_others: dict = {}  # name -> (voice, rate): voices besides Flash's own


def _other_speaker(name: str):
    """Voice NAME, loaded beside Flash's own, for a spark that speaks in
    it: a Kokoro voice, an extension's, or another Piper voice."""

    if is_kokoro(name):
        return _KokoroVoice(name), KOKORO_RATE
    if is_phonon(name):
        return _PhononVoice(name), PHONON_RATE
    if siri.is_siri(name):
        return _SiriVoice(name), SIRI_RATE
    if name == onyx3.SPEAK:
        if not onyx3.VOICE_ROLES_EXPOSED:
            raise RuntimeError(
                "Onyx 3 is not a Flash speech model at present.")
        return _OnyxVoice(), _OnyxVoice.rate
    if is_extension(name):
        found = _extension_speech(name, "speaking")
        if found is None:
            raise RuntimeError(f"{name} is not installed: its extension is "
                               "gone.")
        speaker = _ExtensionVoice(*found)
        return speaker, speaker.rate
    if name not in _others:
        from piper import PiperVoice

        onnx, config = piper_paths(name)
        settings = json.loads(config.read_text(encoding="utf-8"))
        rate = int(settings.get("audio", {}).get("sample_rate", 22050))
        _others[name] = (PiperVoice.load(str(onnx)), rate)
    return _others[name]


def synthesize(text: str, speaker: str = "") -> tuple[bytes, str]:
    """TEXT spoken, as a WAV file the web page can play: in Flash's voice,
    or in SPEAKER, another voice ready to speak with (a spark's on a
    call). Returns `(wav, "")`, or `(b"", reason)` when the voice cannot
    be used."""

    return synthesize_line(text, speaker)[:2]


def pitch_of(text: str) -> int:
    """How many cents higher or lower TEXT is said, for the page to shift
    its audio by: its feeling's, and its own small variation."""

    from . import humanvoice

    first = next(iter(sentences(humanvoice.for_ear(text or ""))), "")
    mood, _pieces = humanvoice.pieces(first)
    feeling = bool(STYLES[voice_style()].feeling)
    if not feeling and mood not in humanvoice.VOICE_EFFECTS:
        return 0
    return humanvoice.delivery(
        mood, humanvoice.strip(first), vary=feeling,
    ).detune


def synthesize_line(text: str, speaker: str = "") -> tuple[bytes, str, int]:
    """synthesize, and the cents the page shifts the line by (pitch_of):
    a voice here has no pitch of its own to set."""

    text = (text or "").strip()
    if not text:
        return b"", "", 0

    try:
        with _models_lock:
            if speaker and speaker != piper_voice() and \
                    can_speak_with(speaker):
                voice, rate = _other_speaker(speaker)
            else:
                voice, rate = _load_speaker()
            pcm = b"".join(
                chunk or b"" for chunk in _pcm_chunks(voice, text, rate)
            )
    except ImportError:
        return b"", INSTALL_HINT, 0
    except Exception as exc:  # noqa: BLE001
        return b"", f"could not speak the reply: {exc}", 0

    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return out.getvalue(), "", pitch_of(text)


def speakable(line: str) -> str:
    """One line of a reply, as the page reads it off the screen, made fit
    to hear: an address is said as "a link", not spelled out, and emojis
    are left unsaid."""

    from . import humanvoice

    line = humanvoice.drop_device_cues(line or "")
    return " ".join(_EMOJI.sub("", _URL.sub("a link", line)).split())


# Said to a paused session, these wake it; said as a whole turn, these
# pause it. Matched on the words alone, like the exit phrases.
RESUME_WORD = "resume"
PAUSE_PHRASES = {"pause", "pause voice", "pause voice mode", "hold on"}


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z' ]", "", (text or "").lower()).split()


def voice_command(text: str, speaking: str = "", first: bool = False) -> dict:
    """What a turn of speech asks of voice mode, beyond being a message.

    `speaking` is the line Flash was reading out when it was heard: said
    over a reply, "interrupt" cuts it off, but not when the word came
    from the reply itself, echoing back through the microphone. `first`:
    the first words after the wake word, where "never mind" and the like
    end it too, before any chat is made.
    """

    from . import music

    words = _words(text)
    # "Pause the music" is for Flash to do, like anything else asked of
    # it, and not for voice mode.
    wants = music.intent(text)
    return {
        "exit": (is_dismissal(text) if first else is_exit_phrase(text))
        and not wants,
        "pause": " ".join(words) in PAUSE_PHRASES and not wants,
        "resume": RESUME_WORD in words and not wants,
        "interrupt": _heard_interruption(text)
        and not _heard_interruption(speaking),
        # Only the interrupt word, with nothing playing to cut off.
        "alone": " ".join(words) == interrupt_word(),
    }


CODE_ONLY = "That reply is code. It is on screen."
CUT_SHORT = "The rest is on screen."

_FENCE = re.compile(r"```.*?```", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"<?https?://\S+>?")
# Pictographs, dingbats, flags, and the joiners and selectors that knit
# them together: seen on screen, never read out.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF"
    "\uFE0E\uFE0F\u200D\u20E3\U000E0020-\U000E007F]"
)
_TABLE = re.compile(r"^\s*\|.*$", re.MULTILINE)
_RULE = re.compile(r"^\s*([-*_]\s*){3,}$", re.MULTILINE)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+", re.MULTILINE)
_QUOTE = re.compile(r"^\s*>\s?", re.MULTILINE)
_INLINE_CODE = re.compile(r"`+([^`]*)`+")
_EMPHASIS = re.compile(r"(\*\*|__|\*|_|~~)")
_BLANKS = re.compile(r"\n{2,}")
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")


def for_speech(text: str, limit: int = 0) -> str:
    """Turn a Markdown reply into something worth hearing.

    Code blocks, tables, and URLs are on screen already and are painful
    read aloud, so they come out; the prose that is left is cut at a
    sentence once it runs past `limit`.
    """

    # A spoken reply that runs on for minutes is worse than a short one
    # the reader can finish on screen.
    limit = limit or max_speech_chars()

    from . import humanvoice

    # A passage set apart in Newsreader is prose, not code: its words
    # are read like the rest. A device's cue ("[bot:love]") is not said.
    text = serif.plain(humanvoice.drop_device_cues(text or ""))
    # A rich answer's piece says its few spoken words; its numbers and
    # boxes are on screen.
    text = visuals.plain(text)
    stripped = _EMOJI.sub("", _FENCE.sub(" ", text))
    stripped = _IMAGE.sub(" ", stripped)
    stripped = _LINK.sub(r"\1", stripped)
    stripped = _URL.sub("a link", stripped)
    stripped = _TABLE.sub(" ", stripped)
    stripped = _RULE.sub(" ", stripped)
    stripped = _HEADING.sub("", stripped)
    stripped = _BULLET.sub("", stripped)
    stripped = _QUOTE.sub("", stripped)
    stripped = _INLINE_CODE.sub(r"\1", stripped)
    stripped = _EMPHASIS.sub("", stripped)
    stripped = _BLANKS.sub("\n", stripped).strip()

    if not stripped:
        return CODE_ONLY if text.strip() else ""

    return _shorten(stripped, limit)


def _shorten(text: str, limit: int) -> str:
    """Cut `text` at the last sentence that fits, saying that it was cut."""

    if len(text) <= limit:
        return text

    ends = [match.end() for match in _SENTENCE_END.finditer(text[:limit])]
    cut = ends[-1] if ends else text[:limit].rfind(" ")

    if cut <= 0:
        cut = limit

    return f"{text[:cut].strip()} {CUT_SHORT}"
