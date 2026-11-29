# -*- coding: utf-8 -*-
"""Verlauf der Transkriptionen, damit nichts verloren geht, wenn das Einfuegen
danebengeht (falsches Fenster, Fokus weg, Absturz).

Windows: %LOCALAPPDATA%\\WhisperFlow\\history.jsonl  (Linux: ~/.local/state/whisperflow/)
Eine JSON-Zeile pro Aufnahme:
  {"version":1,"id":"...","at":"...","duration_s":12.3,"engine":"...","text":"...","inserted":true}
Dazu liegt die letzte Aufnahme als last.wav daneben (fuer --retry).

Andere Programme (z. B. Developer Island) koennen die Datei lesen; sie wird nur
angehaengt und beim Kuerzen atomar ersetzt.
"""

import os
import sys
import json
import wave
import threading

import numpy as np

SAMPLE_RATE = 16000


def state_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "WhisperFlow")
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "whisperflow")


def history_path():
    return os.path.join(state_dir(), "history.jsonl")


def last_audio_path():
    return os.path.join(state_dir(), "last.wav")


class History:
    def __init__(self, max_entries=500, path=None):
        self.path = path or history_path()
        self.max_entries = int(max_entries)
        self._lock = threading.Lock()

    def append(self, entry):
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                self._trim()
            except OSError:
                pass

    def _trim(self):
        # Erst kuerzen, wenn deutlich zu lang -> nicht bei jeder Aufnahme neu schreiben
        with open(self.path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) <= self.max_entries + 50:
            return
        temp = f"{self.path}.{os.getpid()}.tmp"
        with open(temp, "w", encoding="utf-8") as f:
            f.writelines(lines[-self.max_entries:])
        os.replace(temp, self.path)


def read_history(n=None, path=None):
    path = path or history_path()
    entries = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return entries[-n:] if n else entries


def save_wav(audio, path=None):
    path = path or last_audio_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
        temp = f"{path}.{os.getpid()}.tmp"
        with wave.open(temp, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm.tobytes())
        os.replace(temp, path)
    except OSError:
        pass


def load_wav(path=None):
    with wave.open(path or last_audio_path(), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
