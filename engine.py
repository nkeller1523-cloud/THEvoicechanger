"""Audio engine: mic -> DSP rack -> (breath + soundboard + looper) -> virtual cable, with an optional separate 'Hear Myself' monitor."""
import math
import threading
import numpy as np

import dsp
from breath import BreathEngine
from soundboard import SoundBoard, Looper

SR = 48000


def _db(x):
    return 20.0 * math.log10(x + 1e-9)


class Fifo:
    """Thread-safe float32 ring buffer (frames x channels)."""

    def __init__(self, cap, ch):
        self.buf = np.zeros((cap, ch), dtype=np.float32); self.cap = cap
        self.r = 0; self.n = 0; self.lock = threading.Lock(); self.dropped = 0

    def push(self, x):
        k = len(x)
        with self.lock:
            if k >= self.cap:
                x = x[-self.cap:]; k = self.cap; self.r = 0; self.n = 0
            over = self.n + k - self.cap
            if over > 0:                         # drop oldest so latency can never grow without bound
                self.r = (self.r + over) % self.cap; self.n -= over; self.dropped += over
            w = (self.r + self.n) % self.cap
            first = min(k, self.cap - w)
            self.buf[w:w + first] = x[:first]
            if first < k: self.buf[:k - first] = x[first:]
            self.n += k

    def pull(self, k):
        """Return exactly k frames (zero-padded on underrun) and how many were real."""
        with self.lock:
            m = min(k, self.n)
            out = np.zeros((k, self.buf.shape[1]), dtype=np.float32)
            first = min(m, self.cap - self.r)
            out[:first] = self.buf[self.r:self.r + first]
            if first < m: out[first:m] = self.buf[:m - first]
            self.r = (self.r + m) % self.cap; self.n -= m
            return out, m

    def trim_to(self, keep):
        with self.lock:
            if self.n > keep:
                d = self.n - keep; self.r = (self.r + d) % self.cap; self.n = keep; self.dropped += d

    def fill(self):
        return self.n


def list_devices():
    """Returns dict: {'hostapis': [names], 'inputs': [(index, name, hostapi)], 'outputs': [...]}"""
    import sounddevice as sd
    apis = [h["name"] for h in sd.query_hostapis()]
    ins, outs = [], []
    for i, d in enumerate(sd.query_devices()):
        api = apis[d["hostapi"]]
        if d["max_input_channels"] > 0: ins.append((i, d["name"], api))
        if d["max_output_channels"] > 0: outs.append((i, d["name"], api))
    return {"hostapis": apis, "inputs": ins, "outputs": outs}


class Engine:
    def __init__(self):
        self.params = dsp.default_params()
        self.chain = dsp.VoiceChain()
        self.breath = BreathEngine()
        self.board = SoundBoard()
        self.looper = Looper(12)
        self.panic = False
        self.block = 256
        self.in_dev = None; self.out_dev = None; self.mon_dev = None
        self.monitor_on = False; self.monitor_vol = 0.8
        self.duck = 0.5            # how much the soundboard pushes your voice down (0..1)
        self.master_out = 1.0
        self.wasapi_auto = True
        self.in_fifo = Fifo(SR, 1); self.mon_fifo = Fifo(SR, 2)
        self.in_stream = None; self.out_stream = None; self.mon_stream = None
        self.running = False; self.error = ""
        self.in_peak = -90.0; self.out_peak = -90.0
        self.underruns = 0; self.port_lat_ms = 0.0
        self._duck_gain = 1.0; self._primed = False
        self._mute = False
        self.mic_mute = False

    # ------------------------------------------------------------ streams
    def _extra(self):
        import sounddevice as sd
        try:
            return sd.WasapiSettings(auto_convert=True) if self.wasapi_auto else None
        except Exception:
            return None

    def _is_wasapi(self, dev):
        import sounddevice as sd
        try:
            return "WASAPI" in sd.query_hostapis(sd.query_devices(dev)["hostapi"])["name"]
        except Exception:
            return False

    def start(self):
        import sounddevice as sd
        self.stop()
        self.error = ""
        try:
            self.in_fifo = Fifo(SR, 1); self.mon_fifo = Fifo(SR, 2); self._primed = False
            self.underruns = 0; self.chain = dsp.VoiceChain()
            B = self.block
            kw_in = {"extra_settings": self._extra()} if self._is_wasapi(self.in_dev) else {}
            kw_out = {"extra_settings": self._extra()} if self._is_wasapi(self.out_dev) else {}
            self.in_stream = sd.InputStream(samplerate=SR, blocksize=B, device=self.in_dev, channels=1,
                                            dtype="float32", latency="low", callback=self._in_cb, **kw_in)
            self.out_stream = sd.OutputStream(samplerate=SR, blocksize=B, device=self.out_dev, channels=2,
                                              dtype="float32", latency="low", callback=self._out_cb, **kw_out)
            if self.mon_dev is not None:
                kw_m = {"extra_settings": self._extra()} if self._is_wasapi(self.mon_dev) else {}
                self.mon_stream = sd.OutputStream(samplerate=SR, blocksize=B, device=self.mon_dev, channels=2,
                                                  dtype="float32", latency="low", callback=self._mon_cb, **kw_m)
            self.port_lat_ms = (self.in_stream.latency + self.out_stream.latency) * 1000.0
            self.out_stream.start(); self.in_stream.start()
            if self.mon_stream: self.mon_stream.start()
            self.running = True
        except Exception as e:
            self.error = str(e); self.stop()
            return False
        return True

    def stop(self):
        self.running = False
        for name in ("in_stream", "out_stream", "mon_stream"):
            s = getattr(self, name)
            if s is not None:
                try: s.stop(); s.close()
                except Exception: pass
                setattr(self, name, None)
        self.in_peak = self.out_peak = -90.0

    # ------------------------------------------------------------ callbacks
    def _in_cb(self, indata, frames, t, status):
        self.in_fifo.push(indata[:, :1])

    def _mon_cb(self, outdata, frames, t, status):
        d, got = self.mon_fifo.pull(frames)
        outdata[:] = d * (self.monitor_vol if self.monitor_on else 0.0)
        if self.mon_fifo.fill() > SR // 10:
            self.mon_fifo.trim_to(frames * 2)

    def _out_cb(self, outdata, frames, t, status):
        try:
            if not self._primed:
                # let one block build up so the first callbacks do not underrun
                if self.in_fifo.fill() < frames:
                    outdata.fill(0); return
                self._primed = True
            x, got = self.in_fifo.pull(frames)
            if got < frames: self.underruns += 1
            if self.in_fifo.fill() > frames * 6:      # input clock running ahead: catch up, keep latency small
                self.in_fifo.trim_to(frames * 2)
            mic = x[:, 0].astype(np.float64)
            if self.mic_mute: mic = mic * 0.0
            self.in_peak = max(_db(float(np.abs(mic).max())), self.in_peak - 1.2 * frames / 256)
            p = self.params
            if self.panic:
                voice = np.stack((mic, mic)).astype(np.float32)
            else:
                voice = self.chain.process(mic, p)
            # breathing reacts to the RAW mic (soft airflow); it is not run through the voice effects
            breath = self.breath.process(mic.astype(np.float32))
            if self.breath.vg_ramp is not None and len(self.breath.vg_ramp) == frames:
                voice = voice * self.breath.vg_ramp          # hide the real breath that leaks through the mic
            sb = self.board.mix(frames)
            lp = self.looper.mix(frames)
            # looper records the voice only, never the sounds it replays
            self.looper.feed(voice)
            # soundboard ducks the voice so memes cut through
            target = 1.0 - self.duck * (1.0 if (self.board.any_playing() or self.looper.playing) else 0.0)
            self._duck_gain += (target - self._duck_gain) * min(1.0, frames / (0.05 * SR))
            out = voice * self._duck_gain + breath + sb + lp
            out *= self.master_out
            ceil = dsp._db(p["limit.ceil"]) if p["limit.on"] else 1.0
            np.clip(out, -ceil, ceil, out=out)
            self.out_peak = max(_db(float(np.abs(out).max())), self.out_peak - 1.2 * frames / 256)
            outdata[:] = out.T
            if self.monitor_on and self.mon_stream is not None:
                self.mon_fifo.push(out.T)
        except Exception as e:  # never let an exception kill the audio thread
            self.error = "audio thread: %s" % e
            outdata.fill(0)

    # ------------------------------------------------------------ info for the UI
    def latency_ms(self):
        extra = self.chain.latency_ms(self.params) if not self.panic else 0.0
        fifo = 1000.0 * self.in_fifo.fill() / SR
        return self.port_lat_ms + self.block / SR * 1000.0 + fifo + extra

    def set_param(self, key, val):
        self.params[key] = val
