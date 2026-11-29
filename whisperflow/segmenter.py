# -*- coding: utf-8 -*-
"""Zerlegt eine laufende Aufnahme an Sprechpausen in Abschnitte.

So kann jeder Abschnitt schon waehrend der Aufnahme transkribiert werden. Nach dem
Stopp bleibt nur noch der letzte, kurze Rest - die Wartezeit haengt nicht mehr von
der Laenge der Aufnahme ab. Geschnitten wird nur in Pausen, nie mitten im Wort,
damit das Modell keine Woerter verliert.

Reines numpy, keine Abhaengigkeit vom Mikrofon - dadurch einfach testbar.
"""

import numpy as np

FRAME_S = 0.03  # Laenge eines Analyse-Frames


class Segmenter:
    def __init__(self, rate=16000, min_chunk_s=6.0, max_chunk_s=30.0, min_pause_s=0.45):
        self.rate = rate
        self.frame = int(rate * FRAME_S)
        self.min_frames = int(min_chunk_s / FRAME_S)
        self.max_frames = int(max_chunk_s / FRAME_S)
        self.pause_frames = max(1, int(min_pause_s / FRAME_S))
        self._pending = np.zeros(0, dtype=np.float32)  # noch nicht in Frames zerlegt
        self._frames = []      # Audio-Frames des aktuellen Abschnitts
        self._rms = []         # Lautstaerke je Frame des aktuellen Abschnitts
        self._all_rms = []     # Lautstaerke aller Frames (fuer den Grundrauschpegel)

    # -- Lautstaerke ---------------------------------------------------------
    def _threshold(self):
        """Grundrauschen = leiseste 15 % aller bisherigen Frames. Alles deutlich darueber
        gilt als Sprache. Passt sich so an Mikrofon und Umgebung an."""
        if len(self._all_rms) < 30:
            return None
        floor = float(np.percentile(self._all_rms, 15))
        return max(floor * 3.0, floor + 0.004)

    def _speech_frames(self, rms, thr):
        if thr is None:
            return len(rms)
        return int(np.sum(np.asarray(rms) >= thr))

    # -- Schnittpunkte -------------------------------------------------------
    def _find_cut(self, thr):
        n = len(self._frames)
        if n < self.min_frames or thr is None:
            return None
        # 1) Laeuft gerade eine ausreichend lange Pause? -> mitten hinein schneiden
        run = 0
        for i in range(n - 1, -1, -1):
            if self._rms[i] >= thr:
                break
            run += 1
        if run >= self.pause_frames:
            return n - run + self.pause_frames // 2
        # 2) Abschnitt zu lang -> in der zweiten Haelfte die laengste Pause suchen,
        #    notfalls die leiseste Stelle
        if n >= self.max_frames:
            silent = np.asarray(self._rms) < thr
            best_len, best_mid, cur = 0, None, 0
            for i in range(n // 2, n):
                cur = cur + 1 if silent[i] else 0
                if cur > best_len:
                    best_len, best_mid = cur, i - cur // 2
            if best_mid is not None and best_len >= 3:
                return best_mid + 1
            window = np.convolve(self._rms[n // 2:], np.ones(10), mode="valid")
            return n // 2 + int(np.argmin(window)) + 5
        return None

    def _take(self, cut):
        thr = self._threshold()
        chunk = np.concatenate(self._frames[:cut]) if cut else np.zeros(0, dtype=np.float32)
        speech = self._speech_frames(self._rms[:cut], thr)
        self._frames = self._frames[cut:]
        self._rms = self._rms[cut:]
        return chunk, speech * FRAME_S

    # -- oeffentliche Schnittstelle ------------------------------------------
    def feed(self, samples):
        """Neue Samples (16 kHz, float32). Gibt fertige Abschnitte als Liste von
        (audio, sekunden_sprache) zurueck - meist leer."""
        data = np.concatenate([self._pending, samples.reshape(-1).astype(np.float32)])
        usable = len(data) // self.frame * self.frame
        self._pending = data[usable:]
        out = []
        thr = self._threshold()  # einmal pro Block reicht
        for start in range(0, usable, self.frame):
            f = data[start:start + self.frame]
            r = float(np.sqrt(np.mean(f * f)))
            self._frames.append(f)
            self._rms.append(r)
            self._all_rms.append(r)
            cut = self._find_cut(thr)
            if cut is not None:
                out.append(self._take(cut))
        if len(self._all_rms) > 20000:  # ~10 min Verlauf reicht fuer den Rauschpegel
            self._all_rms = self._all_rms[-20000:]
        return out

    def flush(self):
        """Rest am Ende der Aufnahme als (audio, sekunden_sprache)."""
        if len(self._pending):
            self._frames.append(self._pending)
            f = self._pending
            self._rms.append(float(np.sqrt(np.mean(f * f))))
            self._pending = np.zeros(0, dtype=np.float32)
        return self._take(len(self._frames))
