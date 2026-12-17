"""Breath engine v2: hears your real breathing and replaces it with your Inhale / Exhale sounds.

Smart Sync (mode A) decides like this:
  * a room-noise tracker learns how quiet your room is, so the trigger is "X dB above the room", not a fixed number
  * a pitch (voicing) detector tells talking apart from airflow, so a breath right after a sentence still triggers
  * an optional 20-second calibration learns what YOUR inhale, exhale and S/F sounds look like on YOUR mic
  * playback follows how hard you breathe, loops the middle of a clip for long breaths and can hide your real breath
"""
import math
import os
import random
import numpy as np

from dsp import SOSChain, bq_highpass
from soundboard import load_audio, waveform_bins

SR = 48000
WIN = 2048            # 42 ms analysis window
NFFT = 4096
_F = np.fft.rfftfreq(NFFT, 1.0 / SR)
BANDS = [(100, 250), (250, 500), (500, 1000), (1000, 2000), (2000, 3500), (3500, 5500), (5500, 8000), (8000, 12000)]
_BI = [(int(np.searchsorted(_F, lo)), int(np.searchsorted(_F, hi))) for lo, hi in BANDS]
_FL0, _FL1 = int(np.searchsorted(_F, 300)), int(np.searchsorted(_F, 6000))
_VMASK = ((_F >= 70) & (_F <= 1500)).astype(float)
_VN = float(_VMASK.sum())
_BOX = np.ones(17) / 17.0      # ~200 Hz smoothing used to whiten the spectrum before the pitch check
_WIN = np.hanning(WIN)
LAG0, LAG1 = int(SR / 400), int(SR / 70)

CALIB_STEPS = [
    ("silence", "1 / 4   Stay quiet", "Don't move or breathe loudly for 3 seconds. This measures your room noise.", 3.0),
    ("inhale", "2 / 4   Breathe IN", "Take 3-4 normal inhales, the way you would in game. Let the air back out quietly between them.", 10.0),
    ("exhale", "3 / 4   Breathe OUT", "Now 3-4 normal exhales. Breathe in quietly between them.", 10.0),
    ("speech", "4 / 4   Talk", "Talk normally: count to ten, or say what you're doing. Include some S and F sounds.", 7.0),
]

SETTINGS = ["mode", "decide", "margin", "v_thr", "loud_thr", "confirm_ms", "join_ms", "release_ms", "max_s",
            "dynamics", "hide_real", "loop_long", "match_len", "master", "t_inhale", "t_pause", "t_exhale", "t_pause2"]


def analyse(frame):
    """frame = last WIN high-passed samples -> (level dB, 8-band spectral shape, flatness 0..1, voicing 0..1)."""
    lvl = 10.0 * math.log10(float(np.mean(frame * frame)) + 1e-12)
    P = np.abs(np.fft.rfft(frame * _WIN, NFFT)) ** 2 + 1e-14
    bands = np.array([10.0 * math.log10(float(P[a:b].sum())) for a, b in _BI])
    seg = P[_FL0:_FL1]
    flat = float(np.exp(np.mean(np.log(seg))) / np.mean(seg))
    # voicing: whiten the 70-1500 Hz spectrum, then look for a pitch period. Noise of any colour (breath, fans, wind)
    # becomes flat and scores low; a voice keeps its harmonic comb and scores high.
    X = np.sqrt(P)
    Pw = (X / (np.convolve(X, _BOX, mode="same") + 1e-12)) ** 2 * _VMASK
    n0 = float(Pw.sum())
    voicing = 0.0
    if n0 > 0:
        r = np.fft.irfft(Pw - (n0 / _VN) * _VMASK, NFFT)
        r0 = np.fft.irfft(Pw, NFFT)[0]
        voicing = float(np.clip((r[LAG0:LAG1] / (r0 + 1e-12)).max(), 0.0, 1.0))
    return lvl, bands - bands.mean(), flat, voicing


def _trim(d):
    """Cut leading/trailing silence so the clip starts the moment you start breathing."""
    m = np.abs(d).max(axis=0)
    if m.size < 480:
        return d
    pk = float(m.max())
    if pk <= 0:
        return d
    env = np.convolve(m, np.ones(240) / 240.0, mode="same")
    on = np.nonzero(env > pk * 0.02)[0]
    if len(on) == 0:
        return d
    a = max(0, int(on[0]) - 240); b = min(len(m), int(on[-1]) + 480)
    return np.ascontiguousarray(d[:, a:b])


class ClipSet:
    """One or more sounds for Inhale (or Exhale). Several files = a random different one each breath."""

    def __init__(self):
        self.items = []; self.vol = 1.0; self.speed = 1.0; self.error = ""; self._last = -1
        self.bins = waveform_bins(None)

    @property
    def paths(self):
        return [p for p, _ in self.items]

    def load(self, paths, append=False):
        if not append:
            self.items = []
        errs = []
        for p in paths:
            try:
                self.items.append((p, _trim(load_audio(p))))
            except Exception as e:
                errs.append("%s: %s" % (os.path.basename(p), e))
        self.error = "; ".join(errs)
        self.bins = waveform_bins(self.items[0][1] if self.items else None)

    def pick(self):
        n = len(self.items)
        if n == 0:
            return None
        i = random.randrange(n)
        if n > 1 and i == self._last:
            i = (i + 1) % n
        self._last = i
        return self.items[i][1]


class Play:
    __slots__ = ("data", "cs", "pos", "speed", "g", "target", "fade_s", "looped", "done", "kind")

    def __init__(self, data, cs, speed, kind):
        self.data = data; self.cs = cs; self.pos = 0.0; self.speed = speed; self.g = 0.0; self.target = 1.0
        self.fade_s = 0.015; self.looped = False; self.done = False; self.kind = kind


def _read(data, idx):
    T = data.shape[1]
    if T < 2:
        return np.zeros((2, len(idx)), np.float32)
    ok = idx < T - 1
    i0 = np.minimum(idx.astype(np.int64), T - 2)
    fr = (idx - i0).astype(np.float32)
    return (data[:, i0] * (1 - fr) + data[:, i0 + 1] * fr) * ok


def _ll(v, m):
    mu, var = m
    return -0.5 * float(np.sum((v - mu) ** 2 / var + np.log(var)))


def _other(kind):
    return "exhale" if kind == "inhale" else "inhale"


class BreathEngine:
    def __init__(self):
        self.inhale = ClipSet(); self.exhale = ClipSet()
        self.mode = "sync"          # off | sync | loop
        self.decide = "hybrid"      # alternate | hybrid | detect
        self.margin = 8.0           # trigger = room noise + margin dB
        self.v_thr = 0.52           # voicing above this = talking
        self.loud_thr = -14.0       # anything louder than this = talking
        self.confirm_ms = 80.0; self.join_ms = 180.0; self.release_ms = 70.0; self.max_s = 5.0
        self.dynamics = 60.0; self.hide_real = 100.0; self.loop_long = True; self.match_len = True; self.master = 1.0
        self.t_inhale = 1.6; self.t_pause = 0.4; self.t_exhale = 1.8; self.t_pause2 = 0.6
        self.model = None; self.calib_score = None
        self.hpf = SOSChain(2); self.hpf.set("hp", [bq_highpass(100), bq_highpass(100)])
        self.buf = np.zeros(WIN)
        self.calib = None; self.calib_data = {}
        self.floor = None; self.level_db = -90.0; self.voicing = 0.0; self.flat = 0.0
        self.vg = 1.0; self.vg_ramp = None; self.env = 0.0
        self.plays = []; self.cur = None
        self.avg = {"inhale": None, "exhale": None}
        self.now = 0.0; self.last_speech = -99.0; self.last_end = -99.0; self.last_kind = None
        self.speech_hang = 0.0; self.noise_mode = False
        self.reset()

    # ------------------------------------------------------------ control
    def reset(self):
        self._stop_all(0.03)
        self.state = "idle"; self.kind = "inhale"; self.cand_t = 0.0; self.acc = []; self.seg_t = 0.0; self.gap = 0.0
        self.sw_ema = 0.0; self.sw_t = 0.0; self.conf = 0.5; self.guess = ""
        self.phase = 0; self.phase_t = 0.0

    def swap(self):
        """Flip what the next breath will be."""
        nxt = self._prior()[0]
        self.last_kind = nxt; self.last_end = self.now; self.last_speech = -99.0

    def _clips(self, kind):
        return self.inhale if kind == "inhale" else self.exhale

    def _stop_all(self, fade):
        for pl in getattr(self, "plays", []):
            pl.done = True; pl.target = 0.0; pl.fade_s = fade
        self.cur = None

    def _release_cur(self, fade):
        if self.cur is not None:
            self.cur.done = True; self.cur.target = 0.0; self.cur.fade_s = fade
        self.cur = None

    def _new_play(self, kind):
        self._release_cur(0.04)
        cs = self._clips(kind); data = cs.pick()
        if data is None:
            return
        sp = cs.speed
        avg = self.avg.get(kind)
        if self.mode == "sync" and self.match_len and avg:
            sp *= min(1.18, max(0.85, (data.shape[1] / SR / cs.speed) / avg))
        self.cur = Play(data, cs, sp, kind); self.plays.append(self.cur)

    # ------------------------------------------------------------ audio thread
    def process(self, mic):
        """mic: raw mono block. Returns (2, n) breathing audio. Also sets self.vg_ramp (voice gain for hiding real breaths)."""
        n = len(mic); dt = n / SR; self.now += dt
        x = self.hpf.process(np.asarray(mic, dtype=np.float64))
        self.buf = x[-WIN:].copy() if n >= WIN else np.concatenate((self.buf[n:], x))
        lvl, shape, flat, voicing = analyse(self.buf)
        self.level_db, self.flat, self.voicing = lvl, flat, voicing
        if self.floor is None:
            self.floor = lvl
        voiced = voicing > self.v_thr and lvl > self.floor + 6.0
        if voiced or lvl > self.loud_thr:
            self.speech_hang = 0.16; self.last_speech = self.now
        else:
            self.speech_hang = max(0.0, self.speech_hang - dt)
        speaking = self.speech_hang > 0.0
        self._track_floor(lvl, speaking, dt)
        cand = (not speaking) and (not self.noise_mode) and lvl > max(self.floor + self.margin, -80.0)
        e0 = self.env

        if self.calib:
            self.calib_data.setdefault(self.calib, []).append((lvl, shape.copy(), flat, voicing))
            self._stop_all(0.03); self.state = "calibrating"
        elif self.mode == "sync":
            v = self._vec(lvl, shape, flat) if self.model else None
            self._sync(cand, speaking, v, dt)
            if self.state == "breath" and cand:
                s = min(1.0, max(0.0, (lvl - self.floor - self.margin) / 18.0))
                self.env += (s - self.env) * min(1.0, dt / (0.03 if s > self.env else 0.15))
        elif self.mode == "loop":
            self._cadence(speaking, dt)
        else:
            self._stop_all(0.03); self.state = "off"

        # hide the real breath that also leaks through your voice chain
        hiding = (not self.calib) and self.mode == "sync" and (
            (self.state == "breath" and self.gap == 0.0) or (self.state == "idle" and cand and self.cand_t >= 0.03))
        tgt = 1.0 - (self.hide_real / 100.0 if hiding else 0.0)
        v0 = self.vg
        self.vg += (tgt - self.vg) * min(1.0, dt / (0.012 if tgt < self.vg else 0.02))
        self.vg_ramp = np.linspace(v0, self.vg, n, dtype=np.float32)

        out = self._render(n)
        if self.mode == "sync":
            d = self.dynamics / 100.0
            out *= (1.0 - d) + d * (0.25 + 0.75 * np.linspace(e0, self.env, n, dtype=np.float32))
        return out * self.master

    def _track_floor(self, lvl, speaking, dt):
        f = self.floor
        if lvl < f:
            f += (lvl - f) * min(1.0, dt / 0.08)
        elif speaking:
            pass
        elif self.noise_mode:
            f += min(lvl - f, 8.0 * dt)
        elif lvl < f + self.margin:
            f += min(lvl - f, 2.0 * dt)
        else:
            f += min(lvl - f, 0.25 * dt)
        self.floor = max(-100.0, f)
        if self.noise_mode and lvl < self.floor + self.margin * 0.7:
            self.noise_mode = False

    # ------------------------------------------------------------ Mode A: smart sync
    def _vec(self, lvl, shape, flat):
        return np.concatenate((shape, [(lvl - self.floor) / 4.0, flat * 8.0]))

    def _llr(self, v):
        return float(np.clip(_ll(v, self.model["exhale"]) - _ll(v, self.model["inhale"]), -8.0, 8.0))

    def _prior(self):
        """(kind the in/out order suggests, how sure)."""
        if self.last_speech > self.last_end and self.now - self.last_speech < 4.0:
            return "inhale", 1.5          # after talking you are out of air: next breath is an inhale
        if self.last_kind and self.now - self.last_end < 6.0:
            return _other(self.last_kind), 1.1
        return "inhale", 0.4

    def _decide(self):
        toward, s = self._prior()
        lo = s if toward == "exhale" else -s
        vs = [v for v in self.acc if v is not None]
        if self.model is None or self.decide == "alternate" or not vs:
            total = lo; self.guess = "order"
        else:
            llr = float(np.mean([self._llr(v) for v in vs])) * min(len(vs), 6) * 0.6
            total = llr + lo * (1.0 if self.decide == "hybrid" else 0.25); self.guess = "sound"
        self.conf = 1.0 / (1.0 + math.exp(-abs(total)))
        self.sw_ema = max(-3.0, min(3.0, total))
        return "exhale" if total > 0 else "inhale"

    def _fric_likely(self):
        m = self.model; vs = [v for v in self.acc if v is not None]
        if not m or m.get("fric") is None or not vs:
            return False
        hits = sum(1 for v in vs if _ll(v, m["fric"]) > max(_ll(v, m["inhale"]), _ll(v, m["exhale"])) + 2.0)
        return hits > 0.6 * len(vs)

    def _start(self, kind):
        self.state = "breath"; self.kind = kind; self.gap = 0.0; self.seg_t = self.cand_t; self.sw_t = 0.0
        self._new_play(kind)
        if self.cur is not None:
            self.cur.fade_s = 0.015

    def _end(self, abort=False):
        if abort:
            self._release_cur(0.015)
        else:
            self._release_cur(self.release_ms / 1000.0)
            if self.seg_t > 0.25:
                a = self.avg.get(self.kind)
                self.avg[self.kind] = self.seg_t if a is None else a + (self.seg_t - a) * 0.3
                self.last_kind = self.kind; self.last_end = self.now
        self.state = "idle"; self.cand_t = 0.0; self.acc = []; self.seg_t = 0.0; self.gap = 0.0

    def _sync(self, cand, speaking, v, dt):
        if self.state == "breath":
            if speaking:
                self._end(abort=True); return
            if cand:
                self.gap = 0.0; self.seg_t += dt
                if self.cur is not None:
                    self.cur.target = 1.0; self.cur.fade_s = 0.02
                if self.seg_t > self.max_s:              # a steady noise (fan, wind), not a breath
                    self.noise_mode = True; self._end(abort=True); return
                if v is not None and self.decide != "alternate":
                    self._switch_check(v, dt)
            else:
                self.gap += dt
                if self.cur is not None:
                    self.cur.target = 0.0; self.cur.fade_s = self.release_ms / 1000.0
                if self.gap >= self.join_ms / 1000.0:
                    self._end()
            return
        self.state = "idle"
        if not cand:
            self.cand_t = 0.0; self.acc = []
            return
        self.cand_t += dt; self.acc.append(v)
        need = self.confirm_ms / 1000.0
        if self.cand_t >= need:
            if self.cand_t < need + 0.25 and self._fric_likely():
                return                                     # looks like an S / F sound: wait for proof
            self._start(self._decide())

    def _switch_check(self, v, dt):
        """In -> out without a pause: flip the sound when the breath clearly changes direction."""
        llr = self._llr(v)
        self.sw_ema += (llr - self.sw_ema) * min(1.0, dt / 0.12)
        opp = self.sw_ema < -1.5 if self.kind == "exhale" else self.sw_ema > 1.5
        self.sw_t = self.sw_t + dt if (opp and self.seg_t > 0.45) else 0.0
        if self.sw_t >= 0.15:
            a = self.avg.get(self.kind)
            self.avg[self.kind] = self.seg_t if a is None else a + (self.seg_t - a) * 0.3
            self.last_kind = self.kind; self.last_end = self.now
            self.cand_t = 0.0
            self._start(_other(self.kind)); self.seg_t = 0.0

    # ------------------------------------------------------------ Mode B: auto cadence
    def _cadence(self, speaking, dt):
        if speaking or self.now - self.last_speech < 0.3:
            self._release_cur(0.04); self.phase = 0; self.phase_t = 0.0; self.state = "speaking"
            return
        lens = (self.t_inhale, self.t_pause, self.t_exhale, self.t_pause2)
        if self.phase in (0, 2):
            remaining = lens[self.phase] - self.phase_t
            if self.cur is None and self.phase_t == 0.0 and remaining > 0.06:
                self._new_play("inhale" if self.phase == 0 else "exhale")
            if self.cur is not None and remaining <= 0.04:
                self._release_cur(0.04)
        self.phase_t += dt
        if self.phase_t >= lens[self.phase]:
            self._release_cur(0.04); self.phase = (self.phase + 1) % 4; self.phase_t = 0.0
        self.state = ("inhale", "pause", "exhale", "pause")[self.phase]

    # ------------------------------------------------------------ playback
    def _render(self, n):
        out = np.zeros((2, n), dtype=np.float32); keep = []
        for pl in self.plays:
            g0 = pl.g; step = n / (max(pl.fade_s, 0.005) * SR)
            g1 = min(pl.target, g0 + step) if pl.target > g0 else max(pl.target, g0 - step)
            if g0 <= 0.0 and g1 <= 0.0:
                if not pl.done:
                    keep.append(pl)                          # paused (gap inside a breath): keep its position
                continue
            s = self._advance(pl, n, pl is self.cur and not pl.done)
            out += s * np.linspace(g0, g1, n, dtype=np.float32) * pl.cs.vol
            pl.g = g1
            if pl.done and g1 <= 0.0:
                continue
            keep.append(pl)
        self.plays = keep
        return out

    def _advance(self, pl, n, active):
        data = pl.data; T = data.shape[1]
        idx = pl.pos + np.arange(n) * pl.speed
        newpos = pl.pos + n * pl.speed
        a = 0.25 * T; b = 0.75 * T; L = b - a
        if active and self.loop_long and T > 0.5 * SR:
            over = idx >= b
            if over.any():
                idx = np.where(over, idx - np.floor((idx - a) / L) * L, idx)
                pl.looped = True
            if newpos >= b:
                newpos -= math.floor((newpos - a) / L) * L
            wrapped = over | pl.looped
        else:
            wrapped = np.full(n, pl.looped)
        s = _read(data, idx)
        if pl.looped and L > 0:
            xf = min(0.08 * SR, 0.25 * L)
            m = wrapped & (idx >= a) & (idx < a + xf)
            if m.any():
                w = ((idx[m] - a) / xf).astype(np.float32)
                s[:, m] = s[:, m] * w + _read(data, idx[m] + L) * (1 - w)
        pl.pos = newpos
        return s

    # ------------------------------------------------------------ calibration
    def begin_calibration(self):
        self.calib_data = {}; self.calib = None

    def finish_calibration(self):
        self.calib = None
        D = self.calib_data
        sil = [t[0] for t in D.get("silence", [])]
        if len(sil) < 20:
            return False, "I didn't hear any audio. Is the engine running with the right mic picked?"
        floor0 = float(np.percentile(sil, 50)); spread = float(np.percentile(sil, 95)) - floor0
        sel = lambda k: [t for t in D.get(k, []) if t[0] > floor0 + max(4.0, spread + 2.0) and t[3] < 0.55]
        ins, exs = sel("inhale"), sel("exhale")
        if len(ins) < 15 or len(exs) < 15:
            return False, ("Your breaths were too quiet for this mic (room %.0f dB). Move the mic a little closer to your mouth "
                           "or breathe a bit stronger, then try again." % floor0)
        vec = lambda t: np.concatenate((t[1], [(t[0] - floor0) / 4.0, t[2] * 8.0]))
        Xi = np.array([vec(t) for t in ins]); Xe = np.array([vec(t) for t in exs])
        model = {"inhale": (Xi.mean(0), Xi.var(0) + 0.5), "exhale": (Xe.mean(0), Xe.var(0) + 0.5), "fric": None}
        # how well the two can be told apart, judged on ~0.1 s chunks
        def chunks(X):
            k = max(1, len(X) // 6); return [X[i * 6:(i + 1) * 6] for i in range(k) if len(X[i * 6:(i + 1) * 6])]
        right = tot = 0
        for X, want in ((Xi, -1), (Xe, 1)):
            for c in chunks(X):
                s = np.mean([_ll(v, model["exhale"]) - _ll(v, model["inhale"]) for v in c])
                right += int(np.sign(s) == want); tot += 1
        acc = right / max(tot, 1)
        lv_in = float(np.percentile([t[0] for t in ins], 90)) - floor0
        lv_ex = float(np.percentile([t[0] for t in exs], 90)) - floor0
        margin = min(18.0, max(3.0, spread + 2.0, 0.35 * min(lv_in, lv_ex)))
        bv = np.array([t[3] for t in ins + exs])
        lines = ["Room noise: %.0f dB.   Breath trigger: %.1f dB above it." % (floor0, margin)]
        sp = [t for t in D.get("speech", []) if t[0] > floor0 + 6.0]
        v_thr = self.v_thr
        if len(sp) > 20:
            sv = np.array([t[3] for t in sp])
            b95 = float(np.percentile(bv, 95)); s50 = float(np.percentile(sv, 50))
            if s50 > b95 + 0.05:
                v_thr = min(0.8, max(0.25, b95 + 0.4 * (s50 - b95)))
                lines.append("Talk detector set to %.2f (your breaths peak at %.2f, your voice sits around %.2f)." % (v_thr, b95, s50))
            else:
                lines.append("Your breaths and voice look similar to the talk detector; kept it at %.2f." % v_thr)
            fr = np.array([vec(t) for t in sp if t[3] < v_thr and t[0] > floor0 + margin])
            if len(fr) >= 15:
                model["fric"] = (fr.mean(0), fr.var(0) + 0.5)
        else:
            lines.append("I didn't hear you talk, so the talk detector keeps its old setting.")
        loud = min(-3.0, max(-45.0, float(np.percentile([t[0] for t in ins + exs], 99)) + 4.0))
        lines.append("Inhale vs exhale: told apart %d%% of the time." % round(acc * 100))
        if acc < 0.7:
            lines.append("They sound alike on this mic, so Hybrid will lean on the in/out order. A mic a bit closer to your mouth helps.")
        self.model = model; self.calib_score = acc; self.margin = round(margin * 2) / 2.0
        self.v_thr = round(v_thr, 2); self.loud_thr = round(loud); self.floor = floor0
        if self.decide == "alternate" and acc >= 0.7:
            self.decide = "hybrid"
        return True, "\n".join(lines)

    # ------------------------------------------------------------ settings
    def to_json(self):
        d = {k: getattr(self, k) for k in SETTINGS}
        for nm in ("inhale", "exhale"):
            c = self._clips(nm); d[nm] = {"paths": c.paths, "vol": c.vol, "speed": c.speed}
        if self.model:
            d["model"] = {k: ([list(map(float, m[0])), list(map(float, m[1]))] if m is not None else None) for k, m in self.model.items()}
            d["calib_score"] = self.calib_score
        return d

    def from_json(self, d):
        for k in SETTINGS:
            if k in d:
                try: setattr(self, k, type(getattr(self, k))(d[k]))
                except Exception: pass
        if self.mode not in ("off", "sync", "loop"): self.mode = "sync"
        if self.decide not in ("alternate", "hybrid", "detect"): self.decide = "hybrid"
        for nm in ("inhale", "exhale"):
            c = self._clips(nm); cd = d.get(nm, {})
            c.vol = float(cd.get("vol", 1.0)); c.speed = float(cd.get("speed", 1.0))
            paths = cd.get("paths") or ([cd["path"]] if cd.get("path") else [])
            paths = [p for p in paths if os.path.exists(p)]
            if paths: c.load(paths)
        m = d.get("model")
        if m:
            try:
                self.model = {k: ((np.array(v[0]), np.array(v[1])) if v else None) for k, v in m.items()}
                self.calib_score = d.get("calib_score")
            except Exception:
                self.model = None
