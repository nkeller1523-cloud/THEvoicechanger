"""Real-time voice DSP rack: every effect is plain numpy/scipy, stateful per block, with no paywall and no locked slots."""
import math
import numpy as np
from scipy.signal import sosfilt

SR = 48000
SUB = 32  # sub-block size for the gate, compressor and limiter level detectors


# ============================================================ parameter definitions (shared with the UI)
def P(key, label, lo, hi, default, step, unit=""):
    return {"key": key, "label": label, "min": lo, "max": hi, "default": default, "step": step, "unit": unit}


CHAMBER_MODES = ["Closed Plastic Helmet", "Metal Respirator", "Walkie-Talkie Box", "Small Room", "Giant Cathedral"]

# (block id, title, on-by-default, [params])
BLOCKS = [
    ("gate", "Noise Gate", True, [
        P("gate.thr", "Threshold", -60, 0, -45, 1, "dB"),
        P("gate.att", "Attack", 1, 50, 5, 1, "ms"),
        P("gate.rel", "Release", 10, 500, 120, 5, "ms")]),
    ("hpf", "Rumble Filter (High-Pass)", True, [
        P("hpf.freq", "Cutoff", 20, 300, 80, 1, "Hz")]),
    ("pitch", "Pitch Shift", True, [
        P("pitch.st", "Pitch", -12, 12, 0, 0.1, "st")]),
    ("formant", "Formant / Vocal Tract", True, [
        P("formant.st", "Formant", -6, 6, 0, 0.1, "st")]),
    ("sub", "Sub-Octave Bass Layer", True, [
        P("sub.mix", "Sub Mix", 0, 100, 0, 1, "%")]),
    ("eq1", "EQ 1: Chest Bass Low-Shelf", True, [
        P("eq1.freq", "Frequency", 60, 200, 120, 1, "Hz"), P("eq1.gain", "Gain", -12, 15, 0, 0.5, "dB")]),
    ("eq2", "EQ 2: Low-Mid Mud Cut", True, [
        P("eq2.freq", "Frequency", 250, 600, 400, 5, "Hz"), P("eq2.gain", "Gain", -15, 12, 0, 0.5, "dB")]),
    ("eq3", "EQ 3: Mid Body", True, [
        P("eq3.freq", "Frequency", 700, 1800, 1200, 10, "Hz"), P("eq3.gain", "Gain", -12, 12, 0, 0.5, "dB")]),
    ("eq4", "EQ 4: Mask / Helmet Presence", True, [
        P("eq4.freq", "Frequency", 2000, 4500, 3000, 50, "Hz"), P("eq4.gain", "Gain", -12, 15, 0, 0.5, "dB")]),
    ("eq5", "EQ 5: Air High-Shelf", True, [
        P("eq5.freq", "Frequency", 5000, 12000, 8000, 100, "Hz"), P("eq5.gain", "Gain", -12, 12, 0, 0.5, "dB")]),
    ("chamber", "Helmet / Mask / Space Chamber", True, [
        P("chamber.mix", "Chamber Mix", 0, 100, 0, 1, "%"),
        P("chamber.size", "Room Size / Delay", 5, 250, 30, 1, "ms"),
        P("chamber.decay", "Decay Time", 0.05, 6.0, 0.5, 0.05, "s"),
        P("chamber.damp", "Damping", 0, 100, 40, 1, "%")]),
    ("ring", "Ring Modulator / Robotizer", True, [
        P("ring.freq", "Frequency", 20, 500, 120, 1, "Hz"), P("ring.mix", "Wet / Dry", 0, 100, 0, 1, "%")]),
    ("crush", "Bitcrusher / Lo-Fi Radio", True, [
        P("crush.bits", "Bit Depth", 4, 16, 16, 1, "bit"),
        P("crush.rate", "Sample-Rate Reduction", 1, 32, 1, 1, "x"),
        P("crush.mix", "Wet / Dry", 0, 100, 100, 1, "%")]),
    ("drive", "Overdrive / Grit", True, [
        P("drive.db", "Drive", 0, 24, 0, 0.5, "dB")]),
    ("chorus", "Chorus / Doubler", True, [
        P("chorus.mix", "Mix", 0, 100, 0, 1, "%")]),
    ("pan", "Stereo Auto-Pan Wobble", True, [
        P("pan.speed", "Speed", 0.1, 10, 1.5, 0.1, "Hz"), P("pan.depth", "Depth", 0, 100, 0, 1, "%")]),
    ("comp", "Studio Compressor", True, [
        P("comp.thr", "Threshold", -60, 0, -18, 1, "dB"),
        P("comp.ratio", "Ratio", 1, 20, 3, 0.5, ":1"),
        P("comp.att", "Attack", 1, 100, 10, 1, "ms"),
        P("comp.rel", "Release", 10, 500, 120, 5, "ms"),
        P("comp.gain", "Makeup Gain", 0, 24, 0, 0.5, "dB")]),
    ("limit", "Brickwall Limiter", True, [
        P("limit.ceil", "Output Ceiling", -12, 0, -0.5, 0.1, "dB")]),
]

ALL_PARAMS = {p["key"]: p for _, _, _, ps in BLOCKS for p in ps}


def default_params():
    d = {k: v["default"] for k, v in ALL_PARAMS.items()}
    for bid, _, on, _ in BLOCKS:
        d[bid + ".on"] = on
    d["chamber.mode"] = CHAMBER_MODES[0]
    return d


def _db(x):
    return 10.0 ** (x / 20.0)


# ============================================================ biquads (RBJ cookbook) as second-order sections
def _norm(b0, b1, b2, a0, a1, a2):
    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0])


def bq_highpass(f, q=0.7071, sr=SR):
    w = 2 * math.pi * min(f, sr * 0.45) / sr; c, s = math.cos(w), math.sin(w); al = s / (2 * q)
    return _norm((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al)


def bq_lowpass(f, q=0.7071, sr=SR):
    w = 2 * math.pi * min(f, sr * 0.45) / sr; c, s = math.cos(w), math.sin(w); al = s / (2 * q)
    return _norm((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al)


def bq_peak(f, gain_db, q=1.0, sr=SR):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * min(f, sr * 0.45) / sr; c, s = math.cos(w), math.sin(w); al = s / (2 * q)
    return _norm(1 + al * A, -2 * c, 1 - al * A, 1 + al / A, -2 * c, 1 - al / A)


def bq_lowshelf(f, gain_db, sr=SR):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * min(f, sr * 0.45) / sr; c, s = math.cos(w), math.sin(w)
    al = s / 2 * math.sqrt(2); t = 2 * math.sqrt(A) * al
    return _norm(A * ((A + 1) - (A - 1) * c + t), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - t),
                 (A + 1) + (A - 1) * c + t, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - t)


def bq_highshelf(f, gain_db, sr=SR):
    A = 10 ** (gain_db / 40); w = 2 * math.pi * min(f, sr * 0.45) / sr; c, s = math.cos(w), math.sin(w)
    al = s / 2 * math.sqrt(2); t = 2 * math.sqrt(A) * al
    return _norm(A * ((A + 1) + (A - 1) * c + t), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - t),
                 (A + 1) - (A - 1) * c + t, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - t)


class SOSChain:
    """One or more biquad sections with filter state carried across blocks."""

    def __init__(self, nsec=1):
        self.sos = np.tile(np.array([1.0, 0, 0, 1.0, 0, 0]), (nsec, 1))
        self.zi = np.zeros((nsec, 2))
        self.key = None

    def set(self, key, rows):
        if key != self.key:
            self.key = key
            self.sos = np.array(rows, dtype=float).reshape(-1, 6)
            if self.zi.shape[0] != self.sos.shape[0]:
                self.zi = np.zeros((self.sos.shape[0], 2))

    def process(self, x):
        y, self.zi = sosfilt(self.sos, x, zi=self.zi)
        return y


# ============================================================ level helpers
def _subpeaks(x):
    n = len(x); k = -(-n // SUB)
    pad = np.zeros(k * SUB); pad[:n] = np.abs(x)
    return pad.reshape(k, SUB).max(axis=1)


def _subrms(x):
    n = len(x); k = -(-n // SUB)
    pad = np.zeros(k * SUB); pad[:n] = x
    return np.sqrt((pad.reshape(k, SUB) ** 2).mean(axis=1))


def _expand(prev, gains, n):
    """Per-sample gain: linear ramp between the end of each sub-block."""
    k = len(gains)
    knots = np.minimum((np.arange(k) + 1) * SUB, n).astype(float)
    xs = np.concatenate(([0.0], knots)); ys = np.concatenate(([prev], gains))
    return np.interp(np.arange(n) + 1.0, xs, ys)


def _coef(ms, sr=SR):
    return 1.0 - math.exp(-SUB / (max(ms, 0.05) * 0.001 * sr))


# ============================================================ noise gate
class NoiseGate:
    def __init__(self):
        self.g = 0.0; self.open = False; self.hold = 0

    def process(self, x, thr_db, att_ms, rel_ms):
        pk = _subrms(x); lev = 20 * np.log10(pk + 1e-9)
        ca, cr = _coef(att_ms), _coef(rel_ms); floor = 0.001
        out = np.empty(len(pk)); g = self.g
        for i, l in enumerate(lev):
            if l > thr_db:
                self.open = True; self.hold = int(0.05 * SR / SUB)
            elif self.open and l < thr_db - 4:
                if self.hold > 0: self.hold -= 1
                else: self.open = False
            tgt = 1.0 if self.open else floor
            g += (tgt - g) * (ca if tgt > g else cr)
            out[i] = g
        full = _expand(self.g, out, len(x)); self.g = g
        return x * full


# ============================================================ delay-line pitch shifter (two crossfading taps)
class PitchShifter:
    def __init__(self, win_ms=32.0):
        self.L = int(SR * win_ms / 1000.0)
        self.hist = np.zeros(self.L + 8)
        self.phase = 0.0

    @property
    def latency_ms(self):
        return 1000.0 * (self.L / 2 + 2) / SR

    def process(self, x, ratio):
        n = len(x); L = self.L; off = len(self.hist)
        xc = np.concatenate((self.hist, x)); i = np.arange(n)
        d1 = (self.phase + (1.0 - ratio) * i) % L
        d2 = (d1 + L / 2.0) % L
        out = np.zeros(n)
        for d in (d1, d2):
            pos = off + i - (d + 2.0)
            i0 = np.floor(pos).astype(np.int64); fr = pos - i0
            out += np.sin(math.pi * d / L) ** 2 * (xc[i0] * (1 - fr) + xc[i0 + 1] * fr)
        self.phase = (self.phase + (1.0 - ratio) * n) % L
        self.hist = xc[-(L + 8):]
        return out


# ============================================================ formant shifter (STFT spectral-envelope warp)
class FormantShifter:
    N = 1024; HOP = 256

    def __init__(self):
        self.win = np.hanning(self.N + 1)[:-1]
        self.inb = np.zeros(0); self.ola = np.zeros(self.N)
        self.outq = np.zeros(self.N)  # prefilled silence = latency
        self.nl = 56  # cepstral lifter length (envelope smoothness)
        self.K = self.N // 2 + 1; self.bins = np.arange(self.K, dtype=float)
        self.norm = 1.0 / 1.5

    @property
    def latency_ms(self):
        return 1000.0 * (self.N - self.HOP / 2) / SR

    def _frame(self, fr, ratio):
        X = np.fft.rfft(fr * self.win)
        logm = np.log(np.abs(X) + 1e-9)
        cep = np.fft.irfft(logm, self.N)
        lif = np.zeros(self.N); lif[:self.nl] = 1.0; lif[-(self.nl - 1):] = 1.0; lif[0] = 1.0
        env = np.fft.rfft(cep * lif).real
        warped = np.interp(self.bins / ratio, self.bins, env)
        gain = np.exp(np.clip(warped - env, -2.3, 2.3))
        return np.fft.irfft(X * gain, self.N) * self.win * self.norm

    def process(self, x, ratio):
        self.inb = np.concatenate((self.inb, x)); outs = []
        while len(self.inb) >= self.N:
            self.ola += self._frame(self.inb[:self.N], ratio)
            outs.append(self.ola[:self.HOP].copy())
            self.ola = np.concatenate((self.ola[self.HOP:], np.zeros(self.HOP)))
            self.inb = self.inb[self.HOP:]
        if outs: self.outq = np.concatenate([self.outq] + outs)
        y = self.outq[:len(x)]; self.outq = self.outq[len(x):]
        if len(y) < len(x): y = np.concatenate((y, np.zeros(len(x) - len(y))))
        return y


# ============================================================ feedback combs / allpasses with circular buffers
class Comb:
    def __init__(self, d):
        self.d = max(8, int(d)); self.buf = np.zeros(self.d); self.p = 0

    def process(self, x, g):
        out = np.empty_like(x); i = 0; n = len(x); d = self.d
        while i < n:
            m = min(d, n - i); idx = (self.p + np.arange(m)) % d
            y = x[i:i + m] + g * self.buf[idx]
            self.buf[idx] = y; out[i:i + m] = y; self.p = (self.p + m) % d; i += m
        return out


class Allpass:
    def __init__(self, d, g=0.5):
        self.d = max(8, int(d)); self.g = g
        self.xb = np.zeros(self.d); self.yb = np.zeros(self.d); self.p = 0

    def process(self, x):
        out = np.empty_like(x); i = 0; n = len(x); d = self.d; g = self.g
        while i < n:
            m = min(d, n - i); idx = (self.p + np.arange(m)) % d
            xi = x[i:i + m]
            y = -g * xi + self.xb[idx] + g * self.yb[idx]
            self.xb[idx] = xi; self.yb[idx] = y; out[i:i + m] = y; self.p = (self.p + m) % d; i += m
        return out


class Chamber:
    # delay ratios (x room size), wet band (hp, lp) per mode
    MODES = {
        "Closed Plastic Helmet": ([0.05, 0.075, 0.105, 0.14], 250, 5500),
        "Metal Respirator": ([0.04, 0.062, 0.088, 0.12], 500, 4500),
        "Walkie-Talkie Box": ([0.06, 0.085, 0.115, 0.15], 450, 3200),
        "Small Room": ([0.43, 0.57, 0.71, 0.85], 120, 9000),
        "Giant Cathedral": ([0.62, 0.77, 0.92, 1.0], 90, 7000),
    }

    def __init__(self):
        self.sig = None; self.combs = []; self.aps = []
        self.band = SOSChain(2); self.damp = SOSChain(1)

    def _build(self, mode, size_ms):
        ratios = self.MODES[mode][0]
        self.combs = [Comb(max(8, size_ms * r * 0.001 * SR)) for r in ratios]
        self.aps = [Allpass(int(0.0050 * SR)), Allpass(int(0.0017 * SR))]

    def process(self, x, mode, mix, size_ms, decay, damp):
        if mode not in self.MODES: mode = CHAMBER_MODES[0]
        sig = (mode, int(size_ms))
        if sig != self.sig: self.sig = sig; self._build(mode, size_ms)
        ratios, hp, lp = self.MODES[mode]
        wet = np.zeros(len(x))
        for c, r in zip(self.combs, ratios):
            g = 10 ** (-3.0 * (c.d / SR) / max(decay, 0.05))
            wet += c.process(x, min(g, 0.97))
        wet *= 0.4
        for a in self.aps: wet = a.process(wet)
        self.damp.set(("d", int(damp)), [bq_lowpass(300 + 17000 * (1 - damp / 100.0) ** 2, 0.6)])
        wet = self.damp.process(wet)
        self.band.set((mode,), [bq_highpass(hp), bq_lowpass(lp)])
        wet = self.band.process(wet)
        m = mix / 100.0
        return x * (1.0 - 0.8 * m) + wet * m * 1.6


# ============================================================ small effects
class RingMod:
    def __init__(self): self.ph = 0.0

    def process(self, x, freq, mix):
        n = len(x); inc = 2 * math.pi * freq / SR
        c = np.sin(self.ph + inc * np.arange(n)); self.ph = (self.ph + inc * n) % (2 * math.pi)
        m = mix / 100.0
        return x * (1 - m) + x * c * m * 1.4


class BitCrusher:
    def __init__(self): self.c = 0; self.hist = np.zeros(64)

    def process(self, x, bits, rate, mix):
        k = max(1, int(rate)); n = len(x); y = x
        if k > 1:
            xc = np.concatenate((self.hist, x)); off = len(self.hist)
            held = ((self.c + np.arange(n)) // k) * k - self.c  # index relative to block start
            y = xc[np.clip(off + held, 0, len(xc) - 1)]
            self.c = (self.c + n) % (k * 4096); self.hist = xc[-64:]
        if bits < 16:
            lv = 2.0 ** (int(bits) - 1); y = np.round(y * lv) / lv
        m = mix / 100.0
        return x * (1 - m) + y * m


def overdrive(x, db):
    if db <= 0.01: return x
    g = _db(db)
    return np.tanh(x * g) / np.tanh(min(g, 3.0) * 0.6 + 0.4)


class Chorus:
    def __init__(self):
        self.hist = np.zeros(4096); self.t = 0
        self.base = np.array([0.012, 0.018, 0.024]) * SR
        self.depth = np.array([0.003, 0.004, 0.005]) * SR
        self.rate = np.array([0.31, 0.43, 0.57])

    def process(self, x, mix):
        n = len(x); off = len(self.hist); xc = np.concatenate((self.hist, x)); i = np.arange(n)
        taps = []
        for b, d, r in zip(self.base, self.depth, self.rate):
            dl = b + d * np.sin(2 * math.pi * r * (self.t + i) / SR)
            pos = off + i - dl; i0 = np.floor(pos).astype(np.int64); fr = pos - i0
            taps.append(xc[i0] * (1 - fr) + xc[i0 + 1] * fr)
        self.t += n; self.hist = xc[-4096:]
        m = mix / 100.0
        wl = (taps[0] + taps[1]) * 0.7; wr = (taps[1] + taps[2]) * 0.7
        dry = x * (1 - 0.45 * m)
        return np.stack((dry + wl * m * 0.9, dry + wr * m * 0.9))


class AutoPan:
    def __init__(self): self.ph = 0.0

    def process(self, st, speed, depth):
        n = st.shape[1]; inc = 2 * math.pi * speed / SR
        s = np.sin(self.ph + inc * np.arange(n)); self.ph = (self.ph + inc * n) % (2 * math.pi)
        d = depth / 100.0
        return st * np.stack((1 - d * (0.5 + 0.5 * s), 1 - d * (0.5 - 0.5 * s)))


class Compressor:
    def __init__(self): self.gr = 0.0; self.g = 1.0

    def process(self, st, thr, ratio, att, rel, makeup):
        pk = np.maximum(_subpeaks(st[0]), _subpeaks(st[1])); lev = 20 * np.log10(pk + 1e-9)
        ca, cr = _coef(att), _coef(rel); out = np.empty(len(pk)); gr = self.gr
        slope = 1.0 - 1.0 / max(ratio, 1.0)
        for i, l in enumerate(lev):
            tgt = max(0.0, l - thr) * slope
            gr += (tgt - gr) * (ca if tgt > gr else cr)
            out[i] = _db(-gr + makeup)
        full = _expand(self.g, out, st.shape[1]); self.gr = gr; self.g = out[-1]
        return st * full


class Limiter:
    def __init__(self): self.g = 1.0

    def process(self, st, ceil_db):
        c = _db(ceil_db)
        pk = np.maximum(_subpeaks(st[0]), _subpeaks(st[1]))
        tgt = np.minimum(1.0, c / (pk + 1e-9)); out = np.empty(len(pk)); g = self.g; rc = _coef(80)
        for i, t in enumerate(tgt):
            g = t if t < g else g + (min(t, 1.0) - g) * rc
            out[i] = g
        self.g = g
        n = st.shape[1]; full = np.repeat(out, SUB)[:n]
        return np.clip(st * full, -c, c)


# ============================================================ the whole voice rack
class VoiceChain:
    def __init__(self):
        self.gate = NoiseGate(); self.hpf = SOSChain(2)
        self.pitch = PitchShifter(32); self.formant = FormantShifter()
        self.sublp = SOSChain(2); self.subps = PitchShifter(42)
        self.eq = [SOSChain(1) for _ in range(5)]
        self.chamber = Chamber(); self.ring = RingMod(); self.crush = BitCrusher()
        self.chorus = Chorus(); self.pan = AutoPan(); self.comp = Compressor(); self.limiter = Limiter()

    def latency_ms(self, p):
        ms = 0.0
        if p["pitch.on"] and abs(p["pitch.st"]) >= 0.04: ms += self.pitch.latency_ms
        if p["formant.on"] and abs(p["formant.st"]) >= 0.04: ms += self.formant.latency_ms
        return ms

    def process(self, x, p):
        y = np.asarray(x, dtype=np.float64)
        if p["gate.on"]: y = self.gate.process(y, p["gate.thr"], p["gate.att"], p["gate.rel"])
        if p["hpf.on"] and p["hpf.freq"] > 20.5:
            f = p["hpf.freq"]; self.hpf.set(("hp", int(f)), [bq_highpass(f), bq_highpass(f)])
            y = self.hpf.process(y)
        if p["pitch.on"] and abs(p["pitch.st"]) >= 0.04:
            y = self.pitch.process(y, 2.0 ** (p["pitch.st"] / 12.0))
        if p["formant.on"] and abs(p["formant.st"]) >= 0.04:
            y = self.formant.process(y, 2.0 ** (p["formant.st"] / 12.0))
        if p["sub.on"] and p["sub.mix"] > 0.5:
            self.sublp.set(("lp",), [bq_lowpass(260), bq_lowpass(260)])
            y = y + self.subps.process(self.sublp.process(y), 0.5) * (p["sub.mix"] / 100.0) * 1.8
        shapes = (bq_lowshelf, bq_peak, bq_peak, bq_peak, bq_highshelf)
        for i in range(5):
            b = "eq%d" % (i + 1)
            f, g = p[b + ".freq"], p[b + ".gain"]
            if p[b + ".on"] and abs(g) > 0.05:
                row = shapes[i](f, g) if i in (0, 4) else shapes[i](f, g, 1.0 if i < 3 else 1.2)
                self.eq[i].set((int(f * 10), int(g * 10)), [row]); y = self.eq[i].process(y)
        if p["chamber.on"] and p["chamber.mix"] > 0.5:
            y = self.chamber.process(y, p["chamber.mode"], p["chamber.mix"], p["chamber.size"], p["chamber.decay"], p["chamber.damp"])
        if p["ring.on"] and p["ring.mix"] > 0.5: y = self.ring.process(y, p["ring.freq"], p["ring.mix"])
        if p["crush.on"] and (p["crush.bits"] < 16 or p["crush.rate"] > 1):
            y = self.crush.process(y, p["crush.bits"], p["crush.rate"], p["crush.mix"])
        if p["drive.on"]: y = overdrive(y, p["drive.db"])
        st = self.chorus.process(y, p["chorus.mix"]) if (p["chorus.on"] and p["chorus.mix"] > 0.5) else np.stack((y, y))
        if p["pan.on"] and p["pan.depth"] > 0.5: st = self.pan.process(st, p["pan.speed"], p["pan.depth"])
        if p["comp.on"] and (p["comp.ratio"] > 1.0 or p["comp.gain"] > 0.01):
            st = self.comp.process(st, p["comp.thr"], p["comp.ratio"], p["comp.att"], p["comp.rel"], p["comp.gain"])
        if p["limit.on"]: st = self.limiter.process(st, p["limit.ceil"])
        return st.astype(np.float32)


# ============================================================ built-in presets (name -> only the values that differ from defaults)
BUILTIN_PRESETS = {
    "Clean Mic": {},
    "Armored Dark Lord": {"pitch.st": -4.0, "formant.st": -1.5, "sub.mix": 35, "eq1.gain": 6, "eq2.gain": -4, "eq4.gain": 5,
                          "chamber.mode": "Metal Respirator", "chamber.mix": 28, "chamber.size": 26, "chamber.decay": 0.35,
                          "drive.db": 4, "comp.ratio": 4, "comp.gain": 3},
    "Deep Titan": {"pitch.st": -6.0, "formant.st": -2.5, "sub.mix": 55, "eq1.gain": 8, "eq2.gain": -3, "eq4.gain": 3,
                   "chamber.mode": "Small Room", "chamber.mix": 12, "chamber.size": 28, "chamber.decay": 0.4, "comp.ratio": 4, "comp.gain": 3},
    "Radio Comms / Walkie-Talkie": {"hpf.freq": 300, "eq4.gain": 9, "eq4.freq": 2800, "eq5.gain": -12, "eq2.gain": -6,
                                    "chamber.mode": "Walkie-Talkie Box", "chamber.mix": 35, "chamber.size": 20, "chamber.decay": 0.15,
                                    "crush.bits": 8, "crush.rate": 3, "crush.mix": 70, "drive.db": 6, "comp.ratio": 8, "comp.gain": 4},
    "Glitch Cyber-Bot": {"ring.freq": 90, "ring.mix": 55, "crush.bits": 10, "crush.rate": 4, "crush.mix": 60, "chorus.mix": 35,
                         "pitch.st": -1.5, "eq4.gain": 6, "pan.depth": 25, "pan.speed": 3.5},
    "Helium Chaos": {"pitch.st": 8.0, "formant.st": 4.0, "eq4.gain": 4, "eq5.gain": 5, "chorus.mix": 20, "comp.ratio": 3},
    "Demon Bass": {"pitch.st": -9.0, "formant.st": -4.0, "sub.mix": 70, "drive.db": 9, "chorus.mix": 45, "chamber.mode": "Giant Cathedral",
                   "chamber.mix": 22, "chamber.size": 90, "chamber.decay": 1.6, "eq1.gain": 9, "eq2.gain": -5, "comp.ratio": 5, "comp.gain": 4},
}
