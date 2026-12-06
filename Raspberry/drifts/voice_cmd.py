"""Hears the start menu's spoken choices: "Start calibration", "Start driving", "Repeat".

Offline, with Vosk's small English model (Apache 2.0, ~40 MB, installed by
WHISPLAY=1 bash deploy/install.sh into Raspberry/models/vosk-small-en). The
recogniser is limited to a grammar of these few words, so it only has to tell
them apart: far more reliable than open speech-to-text, and light enough for
the Pi Zero 2 W. It runs only while the LCD's start menu is up, and nothing
heard is saved.

    cl = CommandListener(device="default")
    cl.start(muted=lambda: speaker_is_playing)   # background thread
    cl.poll()                                     # -> "calibrate", "drive", "repeat" or None
    cl.stop()
"""

from __future__ import annotations

import json
import logging
import queue
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).resolve().parents[1] / "models" / "vosk-small-en"
RATE = 16000
MIN_CONF = 0.55

# What can be said. Single words count too ("calibrate", "drive"), so a driver
# who only says half the phrase is still understood.
WORDS = {
    "calibrate": {"calibration", "calibrate", "calibrating"},
    "drive": {"driving", "drive"},
    "repeat": {"repeat", "again", "options"},
}
GRAMMAR = ["start calibration", "start driving", "calibrate", "calibration", "drive", "driving",
           "repeat", "say again", "options", "[unk]"]


def match_command(result: dict) -> Optional[str]:
    """The one command in a Vosk result (with SetWords), or None. Words heard with low
    confidence are dropped; two different commands in one breath count as no answer."""
    words = [(w.get("word", ""), float(w.get("conf", 0.0))) for w in result.get("result") or []]
    if not words and result.get("text"):
        words = [(t, 1.0) for t in result["text"].split()]
    found = {cmd for word, conf in words if conf >= MIN_CONF
             for cmd, names in WORDS.items() if word in names}
    return found.pop() if len(found) == 1 else None


def _import_vosk():
    """vosk's __init__ imports srt, requests and tqdm for its download / subtitle helpers,
    which DRIFTS never uses. Stand-ins let it load when only the vosk wheel (and cffi) were
    copied to an offline Pi."""
    for name in ("srt", "requests", "tqdm"):
        try:
            __import__(name)
        except ImportError:
            stub = types.ModuleType(name)
            stub.tqdm = object                                   # from tqdm import tqdm
            sys.modules[name] = stub
    import vosk
    return vosk


class CommandListener:
    def __init__(self, model_dir: Path = MODEL_DIR, device: str = "default"):
        self.model_dir, self.device = Path(model_dir), device
        self._model = None
        self.why: Optional[str] = None             # why it isn't available
        self._q: "queue.Queue[str]" = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self.heard: list = []                      # (command, text) for the log and tests

    # ------------------------------------------------------------ set-up
    def available(self) -> bool:
        if self._model is not None:
            return True
        try:
            vosk = _import_vosk()
        except ImportError:
            self.why = "vosk is not installed (WHISPLAY=1 bash deploy/install.sh)"
            return False
        if not (self.model_dir / "am").exists():
            self.why = f"no speech model in {self.model_dir} (WHISPLAY=1 bash deploy/install.sh)"
            return False
        if not shutil.which("arecord"):
            self.why = "arecord is not installed"
            return False
        vosk.SetLogLevel(-1)
        self._model = vosk.Model(str(self.model_dir))
        return True

    @property
    def listening(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------ run
    def start(self, muted: Optional[Callable[[], bool]] = None) -> bool:
        """Starts listening in the background. muted(): True while the speaker talks (its
        own voice is not a command). False if it can't listen (see why)."""
        if self.listening:
            return True
        self._stop.clear()
        while not self._q.empty():
            self._q.get_nowait()
        self._thread = threading.Thread(target=self._run, args=(muted,), name="voice-cmd", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None:
            proc.terminate()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._thread = None

    def unload(self) -> None:
        """Frees the model's memory (~80 MB) once driving starts."""
        self.stop()
        self._model = None

    def poll(self) -> Optional[str]:
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def _run(self, muted) -> None:
        if not self.available():                           # loads the model (a few seconds)
            log.warning("[VOICE] Spoken commands off: %s", self.why)
            return
        vosk = _import_vosk()
        rec = vosk.KaldiRecognizer(self._model, RATE, json.dumps(GRAMMAR))
        rec.SetWords(True)
        try:
            self._proc = subprocess.Popen(["arecord", "-q", "-D", self.device, "-f", "S16_LE", "-r", str(RATE),
                                           "-c", "1", "-t", "raw"], stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL)
        except OSError as exc:
            log.warning("[VOICE] arecord failed: %s", exc)
            return
        log.info("[VOICE] Listening for: start calibration / start driving / repeat")
        was_muted = False
        skip = 0
        try:
            while not self._stop.is_set():
                data = self._proc.stdout.read(RATE // 5 * 2)        # 0.2 s of audio
                if not data:
                    break
                if muted is not None and muted():
                    was_muted = True                           # DRIFTS is talking: not a command
                    continue
                if was_muted:                                  # its prompt says "Start driving" too:
                    rec.Reset()                                # drop it and the room's echo (0.4 s)
                    was_muted, skip = False, 2
                if skip:
                    skip -= 1
                    continue
                if rec.AcceptWaveform(data):
                    result = json.loads(rec.Result())
                    cmd = match_command(result)
                    if cmd:
                        self.heard.append((cmd, result.get("text", "")))
                        log.info("[VOICE] Heard %r -> %s", result.get("text", ""), cmd)
                        self._q.put(cmd)
        finally:
            proc, self._proc = self._proc, None
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()


class FakeListener:
    """For tests and the simulator: say() queues a command."""

    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.unloaded = False
        self._q: list = []
        self.listening = False
        self.why = None

    def start(self, muted=None) -> bool:
        self.started += 1
        self.listening = True
        return True

    def stop(self) -> None:
        self.stopped += 1
        self.listening = False

    def unload(self) -> None:
        self.stop()
        self.unloaded = True

    def say(self, cmd: str) -> None:
        self._q.append(cmd)

    def poll(self) -> Optional[str]:
        return self._q.pop(0) if self._q and self.listening else None
