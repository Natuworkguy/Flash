# pylint: disable=C0114,C0115,C0116

import array
import sys
import threading
import types

import pytest

from flash import updater, voice


def _pcm(amplitude: int, seconds: float) -> bytes:
    return array.array(
        "h", [amplitude] * int(voice.SAMPLE_RATE * seconds)).tobytes()


class _FakeModel:
    def __init__(self, path):
        self.path = path


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")


@pytest.fixture
def parakeet(mac, monkeypatch, tmp_path):
    """Parakeet's package and its v2 model here, heard by a stand-in that
    says how many seconds of audio it was handed each time."""

    module = types.ModuleType("parakeet_mlx")
    made = []

    def from_pretrained(path):
        made.append(path)
        return _FakeModel(path)

    module.from_pretrained = from_pretrained
    module.made = made
    monkeypatch.setitem(sys.modules, "parakeet_mlx", module)
    monkeypatch.setattr(voice, "parakeet_ready", lambda: True)
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(voice, "_parakeet", None)
    monkeypatch.setattr(voice, "PARAKEET_IDLE_SECONDS", 3600.0)
    heard = []

    def text(model, pcm):
        seconds = round(len(pcm) / (voice.SAMPLE_RATE * 2), 1)
        heard.append(seconds)
        return f"heard {seconds}"

    monkeypatch.setattr(voice, "_parakeet_text", text)
    module.heard = heard
    folder = tmp_path / voice.DEFAULT_PARAKEET
    folder.mkdir()
    for file in voice.PARAKEET_FILES:
        (folder / file).write_bytes(b"model")
    monkeypatch.delenv("VOICE_VOSK_MODEL", raising=False)
    monkeypatch.setenv("VOICE_SILENCE_THRESHOLD", "500")
    return module


def test_parakeet_listens_by_default_on_a_mac_with_apple_silicon(parakeet):
    assert voice.vosk_model() == voice.DEFAULT_PARAKEET  # nosec B101
    assert voice.engine_of(voice.vosk_model()) == "Parakeet"  # nosec
    assert voice.listening_picked() is False  # nosec B101
    names = [c.name for c in voice.offered("listening")]
    # Offered first, the best of them.
    assert names[:2] == [  # nosec B101
        voice.DEFAULT_PARAKEET, f"{voice.PARAKEET}v3"]
    assert voice.find_model("parakeet-v3")[0] == "listening"  # nosec B101


def test_vosk_stays_the_default_elsewhere(monkeypatch):
    monkeypatch.delenv("VOICE_VOSK_MODEL", raising=False)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")

    assert voice.vosk_model() == voice.DEFAULT_VOSK_MODEL  # nosec B101
    assert not any(voice.is_parakeet(c.name)  # nosec B101
                   for c in voice.offered("listening"))


def test_vosk_stays_the_default_until_parakeets_package_is_in(
        mac, monkeypatch):
    monkeypatch.delenv("VOICE_VOSK_MODEL", raising=False)
    monkeypatch.setattr(voice, "parakeet_ready", lambda: False)

    assert voice.vosk_model() == voice.DEFAULT_VOSK_MODEL  # nosec B101
    # Still offered, to install from Settings.
    assert voice.DEFAULT_PARAKEET in {  # nosec B101
        c.name for c in voice.offered("listening")}


def test_a_picked_model_is_kept_over_parakeet(parakeet, monkeypatch):
    monkeypatch.setenv("VOICE_VOSK_MODEL", "moonshine-small")

    assert voice.vosk_model() == "moonshine-small"  # nosec B101
    assert voice.listening_picked() is True  # nosec B101


def test_parakeet_hears_a_recording_a_stretch_at_a_time(parakeet,
                                                        tmp_path):
    said = _pcm(3000, 2.0) + _pcm(0, 1.0) + _pcm(3000, 1.5)

    text, why = voice.transcribe(said)

    assert why == ""  # nosec B101
    # Two stretches, split at the pause, each heard whole once (the
    # second with a moment of the quiet before it): nothing heard again
    # while nobody watches the words.
    assert text == "heard 2.6 heard 1.8"  # nosec B101
    assert parakeet.heard == [2.6, 1.8]  # nosec B101
    assert parakeet.made == [  # nosec B101
        str(tmp_path / voice.DEFAULT_PARAKEET)]
    voice.transcribe(said)
    assert len(parakeet.made) == 1  # nosec B101  (loaded once)


def test_parakeet_shows_the_words_as_they_come(parakeet):
    first, _ = voice.hear_live("a", _pcm(3000, 0.5))
    second, _ = voice.hear_live("a", _pcm(3000, 0.5))

    assert first == "heard 0.5"  # nosec B101
    assert second == "heard 1.0"  # nosec B101
    voice.hear_live("a", b"", end=True)


def test_a_long_stretch_is_cut_so_hearing_it_again_stays_quick(parakeet):
    hearing, _ = voice._hearing(live=False)
    hearing.feed(_pcm(3000, voice.PARAKEET_LONGEST_SECONDS + 5))

    pieces = hearing.ended()

    assert len(pieces) == 2  # nosec B101
    assert max(parakeet.heard) <= voice.PARAKEET_LONGEST_SECONDS  # nosec


def test_silence_alone_is_never_heard(parakeet):
    assert voice.transcribe(_pcm(0, 3.0)) == ("", "")  # nosec B101
    assert parakeet.heard == []  # nosec B101


def test_hey_flash_stays_with_vosk_while_parakeet_listens(parakeet,
                                                          monkeypatch):
    assert voice.wake_model() == voice.DEFAULT_VOSK_MODEL  # nosec B101
    monkeypatch.setattr(voice, "voice_installed", lambda name: True)
    fetched = []
    monkeypatch.setattr(voice, "download_listening",
                        lambda name, *a, **k: fetched.append(name) or "")

    assert voice.ensure_models(lambda *a: None) == ""  # nosec B101
    assert fetched == [  # nosec B101
        voice.DEFAULT_PARAKEET, voice.DEFAULT_VOSK_MODEL]


def test_parakeet_without_its_package_says_how_when_picked(parakeet,
                                                           monkeypatch):
    monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)
    monkeypatch.setitem(sys.modules, "parakeet_mlx", None)

    assert voice.PARAKEET_PACKAGE in voice.missing_packages()  # nosec
    assert voice.install_hint() == voice.PARAKEET_HINT  # nosec B101
    assert voice.listening_missing() == [voice.PARAKEET_PACKAGE]  # nosec
    assert voice.transcribe(_pcm(3000, 1.0)) == (  # nosec B101
        "", voice.PARAKEET_HINT)


def test_vosk_hears_when_the_default_parakeet_will_not_load(
        parakeet, monkeypatch, tmp_path):
    def broken(path):
        raise RuntimeError("no GPU")

    parakeet.from_pretrained = broken
    (tmp_path / voice.DEFAULT_VOSK_MODEL / "am").mkdir(parents=True)

    class Recognizer:
        def __init__(self, model, rate):
            self.rate = rate

    vosk = types.ModuleType("vosk")
    vosk.KaldiRecognizer = Recognizer
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    monkeypatch.setattr(voice, "_load_vosk", lambda directory: object())

    hearing, why = voice._hearing()

    assert why == ""  # nosec B101
    assert isinstance(hearing, voice.Hearing)  # nosec B101


def test_a_picked_parakeet_that_will_not_load_says_why(parakeet,
                                                       monkeypatch):
    monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)

    def broken(path):
        raise RuntimeError("no GPU")

    parakeet.from_pretrained = broken

    hearing, why = voice._hearing()

    assert hearing is None and "no GPU" in why  # nosec B101


@pytest.mark.parametrize("picked", [False, True])
def test_runtime_inference_failure_uses_only_default_fallback(
        parakeet, monkeypatch, tmp_path, picked):
    if picked:
        monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)
    (tmp_path / voice.DEFAULT_VOSK_MODEL / "am").mkdir(parents=True)

    def broken(model, pcm):
        raise RuntimeError("private recording contents")

    monkeypatch.setattr(voice, "_parakeet_text", broken)
    seen = []

    class Recognizer:
        def __init__(self, model, rate):
            pass

        def AcceptWaveform(self, pcm):
            seen.append(pcm)
            return False

        def FinalResult(self):
            return '{"text":"fallback heard"}'

    vosk = types.ModuleType("vosk")
    vosk.KaldiRecognizer = Recognizer
    monkeypatch.setitem(sys.modules, "vosk", vosk)
    monkeypatch.setattr(voice, "_load_vosk", lambda directory: object())
    pcm = _pcm(3000, 1.0)
    text, why = voice.transcribe(pcm)
    if picked:
        assert not text and "listening model failed" in why
        assert "private recording contents" not in why and not seen
    else:
        assert (text, why) == ("fallback heard", "")
        assert b"".join(seen) == pcm


def test_parakeet_elsewhere_says_where_it_runs(monkeypatch):
    monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)
    monkeypatch.setattr("platform.system", lambda: "Linux")

    assert voice._hearing() == (None, voice.PARAKEET_NOT_HERE)  # nosec


def test_parakeet_downloads_its_pinned_files_as_one(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path)
    name = f"{voice.PARAKEET}v3"
    repo, revision, sizes = voice.PARAKEET_MODELS[name]
    fetched, shown = [], []

    def download(url, out, label, on_progress, stop=None):
        fetched.append(url)
        on_progress(label, 100)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("wb") as handle:
            handle.truncate(sizes[voice.PARAKEET_FILES.index(out.name)])
        return ""

    monkeypatch.setattr(voice, "_download", download)

    assert voice.download_listening(  # nosec B101
        name, lambda label, percent: shown.append(percent)) == ""
    assert fetched == [  # nosec B101
        f"{voice.PARAKEET_BASE}/{repo}/resolve/{revision}/{file}"
        for file in voice.PARAKEET_FILES]
    assert shown == sorted(shown) and shown[-1] == 100  # nosec B101
    assert voice.listening_installed(name)  # nosec B101


def test_a_parakeet_file_that_arrives_short_is_not_kept(monkeypatch,
                                                        tmp_path):
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path)

    def download(url, out, label, on_progress, stop=None):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"short")
        return ""

    monkeypatch.setattr(voice, "_download", download)

    why = voice.download_listening(voice.DEFAULT_PARAKEET, print)

    assert "whole" in why  # nosec B101
    assert not voice.listening_installed(voice.DEFAULT_PARAKEET)  # nosec


def test_parakeet_sizes_add_up():
    offered = {c.name: c.size for c in voice.PARAKEET_CHOICES}

    for name, (_, revision, sizes) in voice.PARAKEET_MODELS.items():
        assert offered[name] == sum(sizes)  # nosec B101
        assert len(sizes) == len(voice.PARAKEET_FILES)  # nosec B101
        assert len(revision) == 40  # nosec B101


def test_parakeet_can_be_removed_but_not_hey_flashs_model(parakeet,
                                                          tmp_path):
    (tmp_path / voice.DEFAULT_VOSK_MODEL / "am").mkdir(parents=True)
    with pytest.raises(ValueError, match="Hey Flash"):
        voice.remove_listening(voice.DEFAULT_VOSK_MODEL)

    voice.remove_listening(f"{voice.PARAKEET}v3")


def test_an_update_puts_parakeet_in_on_a_mac_with_apple_silicon(mac):
    assert updater.PARAKEET_PACKAGE in updater.voice_packages()  # nosec


def test_parakeet_can_be_installed_from_the_page():
    from flash import installer

    assert voice.PARAKEET_PACKAGE in installer.PACKAGES  # nosec B101


def test_the_real_parakeet_hears_through_flash(tmp_path, monkeypatch):
    """With MLX here, a tiny Parakeet of random weights, built as the real
    ones are, goes through the whole of Flash's own path."""

    pytest.importorskip("parakeet_mlx")
    import json

    import mlx.core as mx
    from mlx.utils import tree_flatten
    from parakeet_mlx.utils import from_config

    vocab = ["▁a", "▁b", "▁hello", "▁world", "c", "d", "e", "f"]
    config = {
        "target": "nemo.collections.asr.models.rnnt_bpe_models."
                  "EncDecRNNTBPEModel",
        "model_defaults": {"tdt_durations": [0, 1, 2, 3, 4]},
        "preprocessor": {
            "sample_rate": 16000, "normalize": "per_feature",
            "window_size": 0.025, "window_stride": 0.01, "window": "hann",
            "features": 16, "n_fft": 512, "dither": 0.0},
        "encoder": {
            "feat_in": 16, "n_layers": 2, "d_model": 32, "n_heads": 2,
            "ff_expansion_factor": 2, "subsampling_factor": 8,
            "self_attention_model": "rel_pos", "subsampling": "dw_striding",
            "conv_kernel_size": 9, "subsampling_conv_channels": 16,
            "pos_emb_max_len": 5000},
        "decoder": {"blank_as_pad": True, "vocab_size": len(vocab),
                    "prednet": {"pred_hidden": 32, "pred_rnn_layers": 1}},
        "joint": {"num_classes": len(vocab), "vocabulary": vocab,
                  "num_extra_outputs": 5,
                  "jointnet": {"joint_hidden": 32, "activation": "relu",
                               "encoder_hidden": 32, "pred_hidden": 32}},
        "decoding": {"model_type": "tdt", "durations": [0, 1, 2, 3, 4],
                     "greedy": {"max_symbols": 10}},
    }
    folder = tmp_path / voice.DEFAULT_PARAKEET
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps(config))
    model = from_config(config)
    mx.save_safetensors(str(folder / "model.safetensors"),
                        dict(tree_flatten(model.parameters())))
    monkeypatch.setattr(voice, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(voice, "_parakeet", None)
    monkeypatch.setattr(voice, "parakeet_supported", lambda: True)
    monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)
    monkeypatch.setenv("VOICE_SILENCE_THRESHOLD", "100")

    noise = array.array("h", [(i * 7919) % 6000 - 3000
                              for i in range(16000 * 2)]).tobytes()
    words, why = voice.hear_live("real", noise)
    text, why_final = voice.transcribe(noise)
    voice.hear_live("real", b"", end=True)

    assert why == why_final == ""  # nosec B101
    assert isinstance(words, str) and isinstance(text, str)  # nosec B101


def test_words_so_far_are_heard_less_often_when_the_gpu_is_busy(
        parakeet, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    heard = []

    def slow(model, pcm):
        heard.append(len(pcm))
        clock[0] += 0.5  # each hearing takes half a second
        return "words"

    monkeypatch.setattr(voice, "_parakeet_text", slow)
    hearing, _ = voice._hearing()
    hearing.feed(_pcm(3000, 6.0))

    # Half a second of hearing in each two seconds of speech at most,
    # rather than one every half second.
    assert len(heard) <= 3  # nosec B101
    assert hearing.words() == "words"  # nosec B101


def test_parakeet_is_let_go_after_a_while_unused(parakeet, monkeypatch):
    timers = []

    class Timer:
        def __init__(self, seconds, run):
            self.seconds, self.run = seconds, run
            timers.append(self)
            self.daemon = False

        def start(self):
            pass

    clock = [100.0]
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(voice.threading, "Timer", Timer)
    monkeypatch.setattr(voice, "_parakeet_timer", None)
    freed = []
    monkeypatch.setattr(voice, "_parakeet_free", lambda: freed.append(1))

    voice._hearing()
    assert voice._parakeet is not None and len(timers) == 1  # nosec

    # Used again partway: it looks again later, and keeps the model.
    clock[0] += voice.PARAKEET_IDLE_SECONDS / 2
    voice._parakeet_touch()
    clock[0] += voice.PARAKEET_IDLE_SECONDS / 2
    timers[-1].run()
    assert voice._parakeet is not None and len(timers) == 2  # nosec
    assert timers[-1].seconds == voice.PARAKEET_IDLE_SECONDS / 2  # nosec

    clock[0] += voice.PARAKEET_IDLE_SECONDS
    timers[-1].run()
    assert voice._parakeet is None and freed  # nosec B101
    assert voice._parakeet_timer is None  # nosec B101


def test_mlx_is_only_ever_used_from_one_thread(parakeet, monkeypatch):
    # The web server hears each piece in a thread of its own, and MLX
    # refuses what another thread loaded.
    monkeypatch.undo()
    seen = []

    def load(path):
        seen.append(("load", threading.get_ident()))
        return _FakeModel(path)

    def words(model, pcm):
        seen.append(("hear", threading.get_ident()))
        return "hello"

    monkeypatch.setattr(voice, "_parakeet", None)
    monkeypatch.setattr(voice, "_parakeet_words", words)
    module = types.ModuleType("parakeet_mlx")
    module.from_pretrained = load
    monkeypatch.setitem(sys.modules, "parakeet_mlx", module)
    said = []
    for work in (voice._load_parakeet,
                 lambda: said.append(voice._parakeet_text(None, b"")),
                 lambda: said.append(voice._parakeet_text(None, b""))):
        one = threading.Thread(target=work)
        one.start()
        one.join()

    assert [what for what, _ in seen] == ["load", "hear", "hear"]  # nosec
    assert len({ident for _, ident in seen}) == 1  # nosec B101
    assert said == ["hello", "hello"]  # nosec B101


@pytest.mark.parametrize("picked", [False, True])
def test_live_words_go_on_when_parakeet_breaks(parakeet, monkeypatch,
                                               picked):
    if picked:
        monkeypatch.setenv("VOICE_VOSK_MODEL", voice.DEFAULT_PARAKEET)

    def broken(model, pcm):
        raise RuntimeError("private recording contents")

    class Other:
        got = b""

        def words(self):
            return ""

        def feed(self, pcm):
            self.got += pcm
            return "heard by the other"

        def close(self):
            pass

    other = Other()
    monkeypatch.setattr(voice, "_parakeet_text", broken)
    monkeypatch.setattr(
        voice, "_fallback_hearing",
        lambda live, why: (None, why) if picked else (other, ""))
    said = _pcm(3000, 1.0)
    text, why = voice.hear_live("broken", said)
    voice.hear_live("broken", b"", end=True)
    if picked:
        assert not text and "listening model failed" in why  # nosec B101
        assert "private" not in why  # nosec B101
    else:
        assert (text, why) == ("heard by the other", "")  # nosec B101
        assert other.got == said  # nosec B101
