# -*- coding: utf-8 -*-
"""Spracherkennungs-Engines. Alle laufen lokal auf der CPU.

parakeet (Standard): NVIDIA Parakeet TDT 0.6B v3 ueber onnx-asr. Auf der CPU deutlich
    schneller und genauer als Whisper small, setzt selbst Satzzeichen und erkennt die
    Sprache (25 europaeische Sprachen) automatisch.
whisper: faster-whisper wie bisher (tiny ... large-v3-turbo). Kann 99 Sprachen und
    nimmt ein initial_prompt fuer Fachbegriffe.
"""

import logging

import numpy as np

log = logging.getLogger("whisperflow")

SAMPLE_RATE = 16000


class WhisperEngine:
    def __init__(self, cfg):
        from faster_whisper import WhisperModel
        self.cfg = cfg
        self.name = f"whisper/{cfg['model']}"
        self.model = WhisperModel(cfg["model"], device=cfg["device"], compute_type=cfg["compute_type"])

    def transcribe(self, audio, context=""):
        language = self.cfg.get("language", "de")
        kwargs = dict(
            language=None if language == "auto" else language,
            beam_size=int(self.cfg.get("beam_size", 1)),
            vad_filter=bool(self.cfg.get("vad_filter", True)),
        )
        # Vorheriger Abschnitt als Kontext: haelt Schreibweisen und Stil ueber Schnitte hinweg
        prompt = " ".join(p for p in (self.cfg.get("initial_prompt", ""), context[-200:]) if p)
        if prompt:
            kwargs["initial_prompt"] = prompt
        segments, _info = self.model.transcribe(audio, **kwargs)
        return "".join(seg.text for seg in segments).strip()


class ParakeetEngine:
    def __init__(self, cfg):
        import onnx_asr
        model = cfg.get("parakeet_model", "nemo-parakeet-tdt-0.6b-v3")
        quant = cfg.get("parakeet_quantization", "int8") or None
        self.name = f"parakeet/{model}" + (f"/{quant}" if quant else "")
        self.model = onnx_asr.load_model(model, quantization=quant)

    def transcribe(self, audio, context=""):
        return str(self.model.recognize(audio, sample_rate=SAMPLE_RATE)).strip()


ENGINES = {"parakeet": ParakeetEngine, "whisper": WhisperEngine}


def load_engine(cfg):
    kind = cfg.get("engine", "parakeet")
    if kind not in ENGINES:
        raise ValueError(f"Unbekannte engine {kind!r} (erlaubt: {', '.join(ENGINES)})")
    engine = ENGINES[kind](cfg)
    # Erster Durchlauf ist langsamer (Speicher, Graph-Optimierung) -> einmal vorwaermen
    engine.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32))
    return engine
