# -*- coding: utf-8 -*-
"""
WhisperFlow - Lokale Speech-to-Text per Hotkey (0 Euro, komplett offline).

Drueck den Hotkey (Standard: Strg+Alt+W), sprich, druecke ihn erneut ->
der erkannte Text wird an der Cursorposition eingefuegt.

Alles laeuft lokal auf deinem Rechner. Keine Cloud, keine Kosten.
"""

import os
import sys
import json
import atexit
import time
import queue
import logging
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

# HuggingFace-Cache-Warnung unter Windows unterdruecken (rein kosmetisch)
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import numpy as np
import sounddevice as sd

from .hotkey import parse_hotkey
from .segmenter import Segmenter
from .history import History, state_dir, save_wav

SAMPLE_RATE = 16000  # beide Engines erwarten 16 kHz
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
LOG_PATH = os.path.join(ROOT, "whisperflow.log")

DEFAULTS = {
    "hotkey": "ctrl+alt+w",
    "mode": "toggle",            # "toggle" oder "push_to_talk"
    "engine": "parakeet",        # "parakeet" (schnell, genau) oder "whisper"
    "parakeet_model": "nemo-parakeet-tdt-0.6b-v3",
    "parakeet_quantization": "int8",
    "model": "small",            # nur whisper: tiny | base | small | medium | large-v3 | large-v3-turbo
    "language": "de",            # nur whisper: "de", "en", ... oder "auto" (Parakeet erkennt selbst)
    "device": "cpu",
    "compute_type": "int8",
    "beam_size": 1,
    "vad_filter": True,
    "live_insert": True,          # Abschnitte schon waehrend der Aufnahme einfuegen
    "min_chunk_s": 6.0,           # Abschnitt fruehestens nach so vielen Sekunden an einer Pause schneiden
    "max_chunk_s": 30.0,          # spaetestens hier schneiden (an der leisesten Stelle)
    "paste_method": "clipboard",  # "clipboard" (Strg+V) oder "type" (tippen)
    "paste_keys": "ctrl+v",       # z. B. "ctrl+shift+v" fuer Linux-Terminals
    "keep_in_clipboard": True,    # Ergebnis bleibt danach in der Zwischenablage
    "add_trailing_space": True,
    "sounds": True,
    "initial_prompt": "",         # nur whisper
    "linux_backend": "auto",      # "auto" | "evdev" | "pynput" (nur Linux)
    "status_file": True,          # Zustand fuer andere Apps (z. B. Developer Island) mitschreiben
    "history": True,              # Verlauf in history.jsonl (enthaelt den Text!)
    "history_max": 500,
    "keep_last_audio": True,      # letzte Aufnahme als last.wav (fuer --retry)
}

log = logging.getLogger("whisperflow")


def status_path():
    """Windows: %LOCALAPPDATA%\\WhisperFlow\\status.json, Linux: ~/.local/state/whisperflow/status.json"""
    return os.path.join(state_dir(), "status.json")


class StatusFile:
    """Schreibt nur den aktuellen Zustand (kein Audio, kein Text) in eine kleine JSON-Datei,
    damit andere Programme anzeigen koennen, ob WhisperFlow gerade aufnimmt oder transkribiert.
    Zustaende: loading, ready, recording, transcribing, done, empty, error, stopped.
    Fehler beim Schreiben werden ignoriert - die Statusdatei darf WhisperFlow nie stoeren."""

    def __init__(self, enabled):
        self.path = status_path() if enabled else None
        self._lock = threading.Lock()

    def write(self, state):
        if not self.path:
            return
        data = {
            "version": 1,
            "state": state,
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "pid": os.getpid(),
        }
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                temp = f"{self.path}.{os.getpid()}.tmp"
                with open(temp, "w", encoding="utf-8") as f:
                    json.dump(data, f)
                os.replace(temp, self.path)
            except OSError:
                pass


def setup_logging():
    log.setLevel(logging.INFO)
    try:
        fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s"))
        log.addHandler(fh)
    except OSError:
        pass
    # Unter pythonw (Autostart ohne Fenster) gibt es kein stdout
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(sh)

    def thread_excepthook(args):
        log.error("Unbehandelter Fehler im Thread %s", args.thread.name if args.thread else "?",
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = thread_excepthook


def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:  # -sig: Editor-BOM tolerieren
                cfg.update(json.load(f))
        except Exception as e:
            log.warning("[WARN] config.json konnte nicht gelesen werden: %s", e)
    return cfg


def load_platform():
    if sys.platform == "win32":
        from . import platform_windows as plat
    elif sys.platform.startswith("linux"):
        from . import platform_linux as plat
    else:
        raise SystemExit(f"Nicht unterstuetztes Betriebssystem: {sys.platform}")
    return plat


# ---------------------------------------------------------------------------
# Audioaufnahme
# ---------------------------------------------------------------------------
class Recorder:
    """Nimmt auf und reicht jeden Audioblock sofort an on_audio weiter (fuer die
    Live-Transkription). stop() liefert zusaetzlich die komplette Aufnahme."""

    def __init__(self):
        self._chunks = []
        self._stream = None
        self._rate = SAMPLE_RATE
        self.on_audio = None  # Callable(block_16k)

    @property
    def recording(self):
        return self._stream is not None

    def _callback(self, indata, frames, time_info, status):
        block = indata.copy().reshape(-1)
        self._chunks.append(block)
        cb = self.on_audio
        if cb is not None:
            cb(block, self._rate)

    def _open(self):
        try:
            rate = SAMPLE_RATE
            stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                                    callback=self._callback)
        except sd.PortAudioError:
            # Manche Geraete (v. a. ALSA unter Linux) koennen kein 16 kHz ->
            # native Rate nehmen und spaeter umrechnen
            rate = int(sd.query_devices(kind="input")["default_samplerate"])
            stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32",
                                    callback=self._callback)
        self._rate = rate
        stream.start()
        return stream

    def start(self):
        if self._stream is not None:
            return
        self._chunks = []
        try:
            self._stream = self._open()
        except Exception as e:
            # PortAudio merkt sich die Geraeteliste vom Programmstart. Nach Standby
            # oder Headset-Wechsel ist sie veraltet -> neu initialisieren, nochmal.
            log.warning("[WARN] Mikrofon-Fehler (%s) - initialisiere Audio neu ...", e)
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
            self._stream = self._open()

    def stop(self):
        stream, self._stream = self._stream, None
        if stream is None:
            return np.zeros(0, dtype=np.float32)
        try:
            stream.stop()
            stream.close()
        except Exception as e:
            log.warning("[WARN] Audio-Stream liess sich nicht sauber schliessen: %s", e)
        chunks, self._chunks = self._chunks, []
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return resample(np.concatenate(chunks).astype(np.float32), self._rate)


def resample(audio, rate):
    if rate == SAMPLE_RATE or audio.size == 0:
        return audio
    n = int(len(audio) * SAMPLE_RATE / rate)
    return np.interp(np.linspace(0, len(audio) - 1, n),
                     np.arange(len(audio)), audio).astype(np.float32)


# ---------------------------------------------------------------------------
# Ablaufsteuerung
# ---------------------------------------------------------------------------
class Session:
    """Eine Aufnahme: wird waehrend des Sprechens in Abschnitte zerlegt, die einzeln
    transkribiert (und bei live_insert sofort eingefuegt) werden."""

    def __init__(self, cfg):
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.started = datetime.now(timezone.utc)
        self.stopped_at = None
        self.segmenter = Segmenter(SAMPLE_RATE, float(cfg.get("min_chunk_s", 6.0)),
                                   float(cfg.get("max_chunk_s", 30.0)))
        self.parts = []
        self.inserted_upto = 0
        self.insert_failed = False
        self.failed = False
        self.audio = None
        self.recording = True

    @property
    def text(self):
        return " ".join(self.parts)


class Controller:
    """Hotkey-Threads rufen nur hotkey_down/hotkey_up auf; die eigentliche Arbeit
    passiert in eigenen Threads. So kann ein langsames Mikrofon, eine blockierte
    Konsole oder ein Fehler niemals die Hotkey-Erkennung lahmlegen.

    Threads: events (Hotkey -> Start/Stopp), segment (Audio -> Abschnitte an Pausen),
    transcribe (Abschnitt -> Text -> einfuegen)."""

    def __init__(self, cfg, engine, plat, status, history=None):
        self.cfg = cfg
        self.engine = engine
        self.plat = plat
        self.status = status
        self.history = history
        self.inserter = plat.TextInserter(cfg)
        self.recorder = Recorder()
        self.push_to_talk = cfg.get("mode", "toggle") == "push_to_talk"
        self.live = bool(cfg.get("live_insert", True))
        self._session = None
        self._events = queue.Queue()
        self._audio = queue.Queue()
        self._jobs = queue.Queue()
        threading.Thread(target=self._event_loop, name="events", daemon=True).start()
        threading.Thread(target=self._segment_loop, name="segment", daemon=True).start()
        threading.Thread(target=self._job_loop, name="transcribe", daemon=True).start()

    def hotkey_down(self):
        self._events.put("down")

    def hotkey_up(self):
        self._events.put("up")

    def beep(self, kind):
        if self.cfg.get("sounds", True):
            try:
                self.plat.beep(kind)
            except Exception:
                pass

    def _event_loop(self):
        while True:
            event = self._events.get()
            try:
                if event == "down":
                    if not self.recorder.recording:
                        self._start_recording()
                    elif not self.push_to_talk:
                        self._stop_recording()
                elif event == "up" and self.push_to_talk and self.recorder.recording:
                    self._stop_recording()
            except Exception:
                log.exception("[ERR] Fehler bei der Hotkey-Verarbeitung")
                self.beep("error")
                self._report_result("error")

    def _start_recording(self):
        session = Session(self.cfg)
        self.recorder.on_audio = lambda block, rate: self._audio.put((session, block, rate))
        try:
            self.recorder.start()
        except Exception as e:
            log.error("[ERR] Mikrofon konnte nicht geoeffnet werden: %s", e)
            self.beep("error")
            self._report_result("error")
            return
        self._session = session
        if self.push_to_talk:
            log.info("[REC] Aufnahme laeuft ... (Hotkey loslassen zum Stoppen)")
        else:
            log.info("[REC] Aufnahme laeuft ... (Hotkey erneut druecken zum Stoppen)")
        self.status.write("recording")
        self.beep("start")

    def _stop_recording(self):
        session = self._session
        audio = self.recorder.stop()
        self.beep("stop")
        log.info("[REC] Stop. %.1fs Audio aufgenommen.", audio.size / SAMPLE_RATE)
        self.status.write("transcribing")
        if session is None:
            return
        session.audio = audio
        session.stopped_at = time.time()
        session.recording = False
        self._audio.put((session, None, None))  # Ende -> Rest abschliessen

    # -- Audio -> Abschnitte -------------------------------------------------
    def _segment_loop(self):
        while True:
            session, block, rate = self._audio.get()
            if block is None:
                try:
                    chunk, speech = session.segmenter.flush()
                except Exception:
                    log.exception("[ERR] Segmentierung fehlgeschlagen")
                    chunk, speech = np.zeros(0, dtype=np.float32), 0.0
                self._jobs.put((session, chunk, speech, True))
                continue
            try:
                for chunk, speech in session.segmenter.feed(resample(block, rate)):
                    self._jobs.put((session, chunk, speech, False))
            except Exception:
                log.exception("[ERR] Segmentierung fehlgeschlagen")

    # -- Abschnitte -> Text --------------------------------------------------
    def _job_loop(self):
        while True:
            session, chunk, speech, final = self._jobs.get()
            try:
                self._process_chunk(session, chunk, speech, final)
            except Exception:
                log.exception("[ERR] Transkription fehlgeschlagen")
                session.failed = True
            if final:
                try:
                    self._finish(session)
                except Exception:
                    log.exception("[ERR] Abschluss der Aufnahme fehlgeschlagen")
                    self.beep("error")
                    self._report_result("error")

    def _process_chunk(self, session, chunk, speech, final):
        if chunk.size < SAMPLE_RATE * 0.3 or speech < 0.2:  # (fast) nur Stille
            return
        t0 = time.time()
        text = self.engine.transcribe(chunk, context=session.text)
        log.info("[..] Abschnitt %d: %.1fs Audio in %.1fs%s", len(session.parts) + 1,
                 chunk.size / SAMPLE_RATE, time.time() - t0, "" if final else " (live)")
        if text:
            session.parts.append(text)
            if self.live and not (self.push_to_talk and session.recording):
                # Bei push_to_talk waehrend des Haltens nicht einfuegen: gedrueckte
                # Modifier wuerden aus Strg+V z. B. Strg+Alt+V machen.
                self._insert_pending(session)

    def _insert_pending(self, session):
        trailing = " " if self.cfg.get("add_trailing_space", True) else ""
        while session.inserted_upto < len(session.parts):
            part = session.parts[session.inserted_upto]
            session.inserted_upto += 1
            try:
                self.inserter.insert(part + trailing)
            except Exception:
                log.exception("[ERR] Einfuegen fehlgeschlagen")
                session.insert_failed = True

    def _finish(self, session):
        text = session.text
        dt = time.time() - (session.stopped_at or time.time())
        if text:
            self._insert_pending(session)
            if self.cfg.get("keep_in_clipboard", True):
                try:
                    import pyperclip
                    pyperclip.copy(text)
                except Exception as e:
                    log.warning("[WARN] Zwischenablage nicht nutzbar: %s", e)
        if self.cfg.get("keep_last_audio", True) and session.audio is not None and session.audio.size:
            save_wav(session.audio)
        if self.history is not None and text:
            self.history.append({
                "version": 1,
                "id": session.id,
                "at": session.started.isoformat(timespec="seconds"),
                "duration_s": round((session.audio.size if session.audio is not None else 0) / SAMPLE_RATE, 1),
                "engine": self.engine.name,
                "text": text,
                "inserted": not session.insert_failed,
            })
        if not text:
            log.info("[--] Nichts erkannt (%.1fs).", dt)
            self.beep("error")
            self._report_result("error" if session.failed else "empty")
            return
        log.info("[OK] (%.1fs nach Stopp) -> %r", dt, text)
        self.beep("done")
        self._report_result("error" if session.failed else "done")

    def _report_result(self, state):
        """Ergebnis melden - ausser es laeuft schon die naechste Aufnahme oder Transkription,
        dann bleibt deren Zustand stehen."""
        if self.recorder.recording:
            return
        if not self._jobs.empty() or not self._audio.empty():
            return
        self.status.write(state)


def main():
    setup_logging()
    cfg = load_config()
    plat = load_platform()

    if not plat.acquire_single_instance():
        log.error("[ERR] WhisperFlow laeuft bereits (z. B. ueber den Autostart). Beende diese Instanz.")
        sys.exit(1)
    plat.prepare_console()

    # Erst nach der Einzelinstanz-Pruefung: eine zweite Instanz darf den Status nicht ueberschreiben.
    status = StatusFile(cfg.get("status_file", True))
    atexit.register(status.write, "stopped")
    status.write("loading")

    try:
        hotkey = parse_hotkey(cfg.get("hotkey", "ctrl+alt+w"))
    except ValueError as e:
        log.error("[ERR] %s", e)
        sys.exit(1)

    log.info("=" * 56)
    log.info(" WhisperFlow - lokale Speech-to-Text")
    log.info("=" * 56)
    if cfg["engine"] == "whisper":
        log.info(" Engine:    whisper/%s (%s/%s), Sprache %s", cfg["model"], cfg["device"],
                 cfg["compute_type"], cfg["language"])
    else:
        log.info(" Engine:    %s/%s", cfg["engine"], cfg.get("parakeet_model"))
    log.info(" Hotkey:    %s", cfg["hotkey"])
    log.info(" Modus:     %s%s", cfg["mode"], ", live einfuegen" if cfg.get("live_insert", True) else "")
    log.info("-" * 56)
    log.info(" Lade Modell ... (beim 1. Mal wird es heruntergeladen)")

    from .engines import load_engine

    t0 = time.time()
    try:
        engine = load_engine(cfg)
    except Exception:
        log.exception("[ERR] Modell konnte nicht geladen werden")
        sys.exit(1)
    log.info(" Modell geladen in %.1fs.", time.time() - t0)
    log.info("-" * 56)

    history = History(cfg.get("history_max", 500)) if cfg.get("history", True) else None
    controller = Controller(cfg, engine, plat, status, history)
    listener = plat.create_hotkey_listener(cfg, hotkey, controller.hotkey_down, controller.hotkey_up)
    try:
        listener.start()
    except Exception as e:
        log.error("[ERR] Hotkey konnte nicht eingerichtet werden: %s", e)
        sys.exit(1)

    if controller.push_to_talk:
        log.info(" Bereit. Halte '%s' gedrueckt und sprich.", cfg["hotkey"])
    else:
        log.info(" Bereit. Druecke '%s' zum Starten/Stoppen.", cfg["hotkey"])
    log.info(" Beenden: Strg+C in diesem Fenster (oder Fenster schliessen).")
    log.info(" Log-Datei: %s", LOG_PATH)
    if status.path:
        log.info(" Status:    %s", status.path)
    if history is not None:
        log.info(" Verlauf:   %s  (python -m whisperflow --last)", history.path)
    log.info("=" * 56)
    status.write("ready")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("Beendet.")
    finally:
        listener.stop()
