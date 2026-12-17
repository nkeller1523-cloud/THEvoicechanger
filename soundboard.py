"""Unlimited soundboard: any number of tiles, layered or exclusive playback, per-tile volume / speed / loop, plus the live voice looper."""
import math
import threading
import random
import numpy as np

SR = 48000


def load_audio(path, sr=SR):
    """Load .wav/.mp3/.ogg/.flac into a (2, n) float32 array at the engine sample rate."""
    import soundfile as sf
    from scipy.signal import resample_poly
    data, rate = sf.read(path, dtype="float32", always_2d=True)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    if rate != sr:
        g = math.gcd(int(rate), sr)
        data = resample_poly(data, sr // g, int(rate) // g, axis=0).astype(np.float32)
    return np.ascontiguousarray(data.T)


def waveform_bins(data, bins=160):
    """Peak envelope (0..1) for the little waveform previews."""
    if data is None or data.size == 0:
        return np.zeros(bins)
    mono = np.abs(data).max(axis=0)
    n = len(mono) // bins
    if n < 1:
        out = np.zeros(bins); out[:len(mono)] = mono[:bins]; return out
    v = mono[:n * bins].reshape(bins, n).max(axis=1)
    return v / max(float(v.max()), 1e-6)


class Voice:
    __slots__ = ("tile", "data", "pos", "speed", "vol", "loop", "fade", "dead")

    def __init__(self, tile, data, speed, vol, loop):
        self.tile = tile; self.data = data; self.pos = 0.0; self.speed = speed
        self.vol = vol; self.loop = loop; self.fade = 1.0; self.dead = False


class Tile:
    def __init__(self, tid, path, name=None, color="#2b6cb0"):
        self.id = tid; self.path = path; self.name = name or tid; self.color = color
        self.volume = 1.0; self.speed = 1.0; self.loop = False; self.hotkey = ""
        self.data = None; self.error = ""

    def load(self):
        try:
            self.data = load_audio(self.path); self.error = ""
        except Exception as e:  # missing file, unsupported format
            self.data = None; self.error = str(e)

    def to_json(self):
        return {"id": self.id, "path": self.path, "name": self.name, "color": self.color, "volume": self.volume,
                "speed": self.speed, "loop": self.loop, "hotkey": self.hotkey}


class SoundBoard:
    def __init__(self):
        self.tiles = {}
        self.voices = []
        self.lock = threading.Lock()
        self.master = 1.0
        self.overlap = True
        self._n = 0

    # ---------------------------------------------------------- tiles
    def add(self, path, tid=None):
        self._n += 1
        tid = tid or "t%d_%d" % (self._n, random.randint(1000, 9999))
        import os
        t = Tile(tid, path, os.path.splitext(os.path.basename(path))[0])
        t.load()
        self.tiles[tid] = t
        return t

    def remove(self, tid):
        self.stop(tid)
        self.tiles.pop(tid, None)

    # ---------------------------------------------------------- playback
    def play(self, tid):
        t = self.tiles.get(tid)
        if t is None or t.data is None:
            return
        with self.lock:
            if not self.overlap:
                for v in self.voices:
                    v.dead = True
            self.voices.append(Voice(tid, t.data, t.speed, t.volume, t.loop))

    def stop(self, tid):
        with self.lock:
            for v in self.voices:
                if v.tile == tid:
                    v.dead = True

    def toggle(self, tid):
        if self.is_playing(tid): self.stop(tid)
        else: self.play(tid)

    def stop_all(self):
        with self.lock:
            for v in self.voices:
                v.dead = True

    def play_random(self):
        ok = [t.id for t in self.tiles.values() if t.data is not None]
        if ok:
            self.play(random.choice(ok))

    def is_playing(self, tid):
        with self.lock:
            return any(v.tile == tid and not v.dead for v in self.voices)

    def any_playing(self):
        return bool(self.voices)

    def live_update(self, tid):
        t = self.tiles.get(tid)
        if t is None: return
        with self.lock:
            for v in self.voices:
                if v.tile == tid: v.speed = t.speed; v.vol = t.volume; v.loop = t.loop

    # ---------------------------------------------------------- audio thread
    def mix(self, n):
        out = np.zeros((2, n), dtype=np.float32)
        if not self.voices:
            return out
        fade_step = n / (0.012 * SR)
        with self.lock:
            keep = []
            for v in self.voices:
                total = v.data.shape[1]
                idx = v.pos + np.arange(n) * v.speed
                if v.loop:
                    idx = idx % total
                    alive = True
                else:
                    alive = idx[-1] + 1 < total
                valid = idx < total - 1
                i0 = np.minimum(idx.astype(np.int64), total - 2 if total > 1 else 0)
                fr = (idx - i0).astype(np.float32)
                if total > 1:
                    s = v.data[:, i0] * (1 - fr) + v.data[:, i0 + 1] * fr
                else:
                    s = v.data[:, i0]
                if not v.loop:
                    s = s * valid
                g0 = v.fade
                if v.dead:
                    v.fade = max(0.0, v.fade - fade_step)
                    ramp = np.linspace(g0, v.fade, n, dtype=np.float32)
                    s = s * ramp
                    alive = alive and v.fade > 0.0
                out += s * (v.vol * self.master)
                v.pos = (v.pos + n * v.speed) % total if v.loop else v.pos + n * v.speed
                if alive:
                    keep.append(v)
            self.voices = keep
        return out

    def to_json(self):
        return {"master": self.master, "overlap": self.overlap, "tiles": [t.to_json() for t in self.tiles.values()]}

    def from_json(self, d):
        self.master = float(d.get("master", 1.0)); self.overlap = bool(d.get("overlap", True))
        for td in d.get("tiles", []):
            import os
            t = Tile(td["id"], td["path"], td.get("name"), td.get("color", "#2b6cb0"))
            t.volume = float(td.get("volume", 1.0)); t.speed = float(td.get("speed", 1.0))
            t.loop = bool(td.get("loop", False)); t.hotkey = td.get("hotkey", "")
            if os.path.exists(t.path): t.load()
            else: t.error = "file not found"
            self.tiles[t.id] = t


class Looper:
    """Keeps the last few seconds of your processed voice; 'Say That Again' replays or loops them into the mic."""

    def __init__(self, seconds=12):
        self.cap = seconds * SR
        self.ring = np.zeros((2, self.cap), dtype=np.float32)
        self.w = 0
        self.clip = None; self.pos = 0; self.loop = False; self.playing = False; self.vol = 1.0
        self.lock = threading.Lock()

    def feed(self, st):
        n = st.shape[1]
        idx = (self.w + np.arange(n)) % self.cap
        self.ring[:, idx] = st
        self.w = (self.w + n) % self.cap

    def capture(self, seconds):
        n = int(min(max(seconds, 1), self.cap / SR) * SR)
        idx = (self.w - n + np.arange(n)) % self.cap
        with self.lock:
            self.clip = self.ring[:, idx].copy(); self.pos = 0

    def replay(self, seconds, loop=False):
        self.capture(seconds)
        with self.lock:
            self.loop = loop; self.playing = True

    def stop(self):
        with self.lock:
            self.playing = False

    def mix(self, n):
        out = np.zeros((2, n), dtype=np.float32)
        with self.lock:
            if not self.playing or self.clip is None:
                return out
            total = self.clip.shape[1]
            idx = self.pos + np.arange(n)
            if self.loop:
                idx = idx % total
            ok = idx < total
            out = self.clip[:, np.minimum(idx, total - 1)] * ok * self.vol
            self.pos = (self.pos + n) % total if self.loop else self.pos + n
            if not self.loop and self.pos >= total:
                self.playing = False
        return out
