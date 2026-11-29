# -*- coding: utf-8 -*-
"""python -m whisperflow            startet WhisperFlow
python -m whisperflow --last     letzte Transkription anzeigen + in die Zwischenablage
python -m whisperflow --history  die letzten 10 (oder --history 30) anzeigen
python -m whisperflow --retry    letzte Aufnahme (last.wav) erneut transkribieren
"""

import sys
import argparse


def _out(text):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(text)


def _copy(text):
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        return False


def main():
    p = argparse.ArgumentParser(prog="whisperflow", description="Lokale Speech-to-Text per Hotkey")
    p.add_argument("--last", action="store_true", help="letzte Transkription zeigen und kopieren")
    p.add_argument("--history", nargs="?", const=10, type=int, metavar="N", help="letzte N Eintraege zeigen")
    p.add_argument("--retry", action="store_true", help="last.wav erneut transkribieren")
    args = p.parse_args()

    if args.last or args.history:
        from .history import read_history, history_path
        entries = read_history(1 if args.last else args.history)
        if not entries:
            _out(f"Kein Verlauf gefunden ({history_path()}).")
            return
        if args.last:
            text = entries[-1].get("text", "")
            _out(text)
            if _copy(text):
                _out("\n[in die Zwischenablage kopiert]")
            return
        for e in entries:
            flag = "  [nicht eingefuegt]" if e.get("inserted") is False else ""
            _out(f"--- {e.get('at', '?')}  {e.get('duration_s', '?')}s  {e.get('engine', '')}{flag}")
            _out(e.get("text", ""))
        return

    if args.retry:
        import time
        from datetime import datetime, timezone
        from .app import load_config, SAMPLE_RATE
        from .engines import load_engine
        from .history import History, load_wav, last_audio_path
        from .segmenter import Segmenter
        try:
            audio = load_wav()
        except OSError:
            _out(f"Keine Aufnahme gefunden ({last_audio_path()}).")
            return
        cfg = load_config()
        engine = load_engine(cfg)
        seg = Segmenter(SAMPLE_RATE, float(cfg.get("min_chunk_s", 6.0)), float(cfg.get("max_chunk_s", 30.0)))
        t0 = time.time()
        chunks = seg.feed(audio) + [seg.flush()]
        parts = []
        for chunk, speech in chunks:
            if chunk.size >= SAMPLE_RATE * 0.3 and speech >= 0.2:
                t = engine.transcribe(chunk, context=" ".join(parts))
                if t:
                    parts.append(t)
        text = " ".join(parts)
        _out(text)
        _out(f"\n[{audio.size / SAMPLE_RATE:.1f}s Audio in {time.time() - t0:.1f}s, {engine.name}]")
        if text:
            if _copy(text):
                _out("[in die Zwischenablage kopiert]")
            if cfg.get("history", True):
                History(cfg.get("history_max", 500)).append({
                    "version": 1, "id": "retry-" + datetime.now().strftime("%Y%m%d-%H%M%S"),
                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "duration_s": round(audio.size / SAMPLE_RATE, 1), "engine": engine.name,
                    "text": text, "inserted": False, "retry": True,
                })
        return

    from .app import main as run
    run()


if __name__ == "__main__":
    main()
