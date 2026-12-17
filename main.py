"""THE Voice Changer: real-time voice changer, breath-sync engine and meme soundboard. Free. Nothing locked."""
import json
import os
import queue
import shutil
import sys
import threading

import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox

import dsp
import engine as eng
import breath as breath_mod
from soundboard import waveform_bins

BASE = os.path.dirname(os.path.abspath(__file__))
D_BREATH = os.path.join(BASE, "sounds", "breathing")
D_BOARD = os.path.join(BASE, "sounds", "soundboard")
D_PRESETS = os.path.join(BASE, "presets")
CONFIG = os.path.join(BASE, "config.json")
AUDIO_EXT = (".wav", ".mp3", ".ogg", ".flac")
for _d in (D_BREATH, D_BOARD, D_PRESETS):
    os.makedirs(_d, exist_ok=True)

BG, PANEL, PANEL2 = "#060a14", "#0c1322", "#111b30"
CYAN, MAGENTA, GREEN, RED, AMBER, DIM = "#00e5ff", "#ff2bd6", "#39ff88", "#ff3b5c", "#ffb020", "#6b7a99"
TILE_COLORS = {"Blue": "#2b6cb0", "Red": "#c53030", "Green": "#2f855a", "Purple": "#6b46c1", "Orange": "#dd6b20",
               "Teal": "#0d9488", "Pink": "#d53f8c", "Gray": "#4a5568"}

try:  # optional drag-and-drop
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAVE_DND = True

    class _Base(ctk.CTk, TkinterDnD.DnDWrapper):
        pass
except Exception:
    HAVE_DND = False
    _Base = ctk.CTk
SEL = "#0e7490"


def fmt_for(step):
    return "%d" if step >= 1 else ("%.1f" if step >= 0.1 else "%.2f")


def copy_into(path, folder):
    """Copy a user file into our sounds folder (so config paths keep working). Returns the new path."""
    try:
        if os.path.dirname(os.path.abspath(path)) == os.path.abspath(folder):
            return path
        name = os.path.basename(path); stem, ext = os.path.splitext(name); dest = os.path.join(folder, name); k = 1
        while os.path.exists(dest):
            dest = os.path.join(folder, "%s_%d%s" % (stem, k, ext)); k += 1
        shutil.copy2(path, dest)
        return dest
    except Exception:
        return path


class LabeledSlider(ctk.CTkFrame):
    """label | slider | live readout.  Double-click the slider to reset it."""

    def __init__(self, parent, label, lo, hi, default, step, unit, value, on_change, width=190, label_w=140):
        super().__init__(parent, fg_color="transparent")
        self.lo, self.hi, self.default, self.step, self.unit, self.cb = lo, hi, default, step, unit, on_change
        self.fmt = fmt_for(step)
        ctk.CTkLabel(self, text=label, width=label_w, anchor="w", text_color="#c7d2ea").grid(row=0, column=0, padx=(6, 4))
        n = max(1, int(round((hi - lo) / step)))
        self.slider = ctk.CTkSlider(self, from_=lo, to=hi, number_of_steps=n, width=width, command=self._moved,
                                    progress_color=CYAN, button_color=CYAN, button_hover_color=MAGENTA)
        self.slider.grid(row=0, column=1, padx=2)
        self.readout = ctk.CTkLabel(self, text="", width=78, anchor="e", text_color=CYAN)
        self.readout.grid(row=0, column=2, padx=(4, 6))
        self.slider.bind("<Double-Button-1>", self._reset, add="+")
        self.set(value)

    def _text(self, v):
        return (self.fmt % v) + (" " + self.unit if self.unit else "")

    def set(self, v):
        v = min(self.hi, max(self.lo, v))
        self.slider.set(v); self.readout.configure(text=self._text(v))

    def _moved(self, v):
        v = round(v / self.step) * self.step
        self.readout.configure(text=self._text(v)); self.cb(v)

    def _reset(self, _e=None):
        self.set(self.default); self.cb(self.default)


class App(_Base):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("THE VOICE CHANGER  //  free • unlocked • no limits")
        self.geometry("1320x900"); self.minsize(1100, 760); self.configure(fg_color=BG)
        self.dnd = False
        if HAVE_DND:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
                self.drop_target_register(DND_FILES); self.dnd_bind("<<Drop>>", self.on_drop); self.dnd = True
            except Exception:
                self.dnd = False
        self.cfg = self.load_cfg()
        self.q = queue.Queue()
        self.eng = eng.Engine()
        self.sliders = {}; self.switches = {}; self.hotkey_btns = {}; self.action_fns = {}
        self.save_job = None; self.devs = None; self.maps = {"in": {}, "out": {}, "mon": {}}
        self.hk_active = {}; self.capturing = False
        self.preset_name = self.cfg.get("preset", "Clean Mic")
        self.apply_loaded_state()
        self.build_ui()
        self.setup_hotkeys()
        self.refresh_devices(initial=True)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(50, self.tick)
        if self.cfg.get("autostart", True):
            self.after(300, self.start_audio)

    # ======================================================== config
    def load_cfg(self):
        try:
            with open(CONFIG, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_soon(self):
        if self.save_job is not None:
            try: self.after_cancel(self.save_job)
            except Exception: pass
        self.save_job = self.after(700, self.save_now)

    def save_now(self):
        self.save_job = None
        e = self.eng; b = e.breath
        self.cfg.update({
            "params": e.params, "preset": self.preset_name, "duck": e.duck, "monitor_on": e.monitor_on,
            "monitor_vol": e.monitor_vol, "block": e.block, "master_out": e.master_out,
            "breath": b.to_json(),
            "board": e.board.to_json(), "looper_secs": self.looper_secs,
        })
        try:
            tmp = CONFIG + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
            os.replace(tmp, CONFIG)
        except Exception as ex:
            self.status("Could not save config: %s" % ex)

    def apply_loaded_state(self):
        c = self.cfg; e = self.eng
        e.params = dsp.default_params(); e.params.update({k: v for k, v in c.get("params", {}).items() if k in e.params})
        e.duck = float(c.get("duck", 0.5)); e.monitor_on = bool(c.get("monitor_on", False))
        e.monitor_vol = float(c.get("monitor_vol", 0.8)); e.block = int(c.get("block", 256))
        e.master_out = float(c.get("master_out", 1.0))
        self.looper_secs = int(c.get("looper_secs", 8))
        e.breath.from_json(c.get("breath", {}))
        e.board.from_json(c.get("board", {}))
        known = {t.path for t in e.board.tiles.values()}
        for fn in sorted(os.listdir(D_BOARD)):                       # anything dropped in the folder becomes a tile
            p = os.path.join(D_BOARD, fn)
            if fn.lower().endswith(AUDIO_EXT) and p not in known:
                e.board.add(p)

    # ======================================================== UI skeleton
    def build_ui(self):
        self.build_topbar()
        self.tabs = ctk.CTkTabview(self, fg_color=PANEL, segmented_button_selected_color=SEL,
                                   segmented_button_selected_hover_color=SEL, segmented_button_unselected_color=PANEL2)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.t_voice = self.tabs.add("Voice Lab"); self.t_breath = self.tabs.add("Breath Sync")
        self.t_board = self.tabs.add("Soundboard"); self.t_route = self.tabs.add("Audio Routing & VR")
        self.build_voice(); self.build_breath(); self.build_board(); self.build_routing()
        self.status_lbl = ctk.CTkLabel(self, text="Ready.", anchor="w", text_color=DIM)
        self.status_lbl.pack(fill="x", padx=14, pady=(0, 6))

    def status(self, msg):
        self.status_lbl.configure(text=msg)

    # ---------------------------------------------------------- top device bar
    def build_topbar(self):
        bar = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=10); bar.pack(fill="x", padx=10, pady=(10, 4))
        r1 = ctk.CTkFrame(bar, fg_color="transparent"); r1.pack(fill="x", padx=8, pady=(8, 2))
        ctk.CTkLabel(r1, text="🎤 Mic", text_color=CYAN, width=50).pack(side="left")
        self.m_in = ctk.CTkOptionMenu(r1, values=["(loading)"], width=300, command=lambda v: self.on_dev("in", v)); self.m_in.pack(side="left", padx=4)
        ctk.CTkLabel(r1, text="🔊 Output → virtual cable", text_color=MAGENTA).pack(side="left", padx=(14, 0))
        self.m_out = ctk.CTkOptionMenu(r1, values=["(loading)"], width=300, command=lambda v: self.on_dev("out", v)); self.m_out.pack(side="left", padx=4)
        self.btn_start = ctk.CTkButton(r1, text="▶ START", width=100, fg_color=GREEN, text_color="#000", hover_color="#27c96b", command=self.toggle_audio)
        self.btn_start.pack(side="right", padx=4)
        self.btn_mute = ctk.CTkButton(r1, text="Mic Mute: OFF", width=110, fg_color=PANEL2, command=self.toggle_mute); self.btn_mute.pack(side="right", padx=4)
        r2 = ctk.CTkFrame(bar, fg_color="transparent"); r2.pack(fill="x", padx=8, pady=(2, 8))
        ctk.CTkLabel(r2, text="🎧 Hear Myself", text_color=GREEN, width=50).pack(side="left")
        self.m_mon = ctk.CTkOptionMenu(r2, values=["(none)"], width=300, command=lambda v: self.on_dev("mon", v)); self.m_mon.pack(side="left", padx=4)
        self.sw_mon = ctk.CTkSwitch(r2, text="Monitor", command=self.on_monitor, progress_color=GREEN); self.sw_mon.pack(side="left", padx=8)
        if self.eng.monitor_on: self.sw_mon.select()
        self.sl_mon = ctk.CTkSlider(r2, from_=0, to=1.5, number_of_steps=60, width=110, command=self.on_monvol, progress_color=GREEN, button_color=GREEN)
        self.sl_mon.set(self.eng.monitor_vol); self.sl_mon.pack(side="left")
        # meters
        mf = ctk.CTkFrame(r2, fg_color="transparent"); mf.pack(side="right")
        self.lbl_lat = ctk.CTkLabel(mf, text="Latency —", width=170, text_color=DIM); self.lbl_lat.pack(side="right", padx=6)
        self.bar_out = ctk.CTkProgressBar(mf, width=130, progress_color=MAGENTA); self.bar_out.set(0); self.bar_out.pack(side="right", padx=4)
        ctk.CTkLabel(mf, text="OUT", width=30, text_color=MAGENTA).pack(side="right")
        self.bar_in = ctk.CTkProgressBar(mf, width=130, progress_color=CYAN); self.bar_in.set(0); self.bar_in.pack(side="right", padx=4)
        ctk.CTkLabel(mf, text="IN", width=24, text_color=CYAN).pack(side="right")

    # ---------------------------------------------------------- Voice Lab
    def build_voice(self):
        t = self.t_voice
        top = ctk.CTkFrame(t, fg_color=PANEL2); top.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(top, text="Preset", text_color=CYAN).pack(side="left", padx=(10, 4))
        self.m_preset = ctk.CTkOptionMenu(top, values=self.preset_names(), width=260, command=self.on_preset); self.m_preset.pack(side="left", padx=4)
        self.m_preset.set(self.preset_name if self.preset_name in self.preset_names() else "Clean Mic")
        ctk.CTkButton(top, text="💾 Save As…", width=100, command=self.save_preset).pack(side="left", padx=4)
        ctk.CTkButton(top, text="🗑 Delete", width=80, fg_color=PANEL, command=self.delete_preset).pack(side="left", padx=4)
        ctk.CTkButton(top, text="↺ Reset All", width=90, fg_color=PANEL, command=lambda: self.apply_params({})).pack(side="left", padx=4)
        self.btn_panic = ctk.CTkButton(top, text="⚠ VOICE PANIC (effects OFF)", width=210, fg_color=RED, hover_color="#c42a46", command=self.toggle_panic)
        self.btn_panic.pack(side="right", padx=8, pady=6)
        self.hotkey_button(top, "panic", self.toggle_panic, "Panic key").pack(side="right", padx=4)
        ctk.CTkLabel(t, text="Double-click any slider to reset it • each effect has its own bypass switch • unlimited presets", text_color=DIM).pack(anchor="w", padx=12)
        sf = ctk.CTkScrollableFrame(t, fg_color=PANEL); sf.pack(fill="both", expand=True, padx=6, pady=6)
        sf.grid_columnconfigure((0, 1), weight=1)
        for n, (bid, title, _on, params) in enumerate(dsp.BLOCKS):
            fr = ctk.CTkFrame(sf, fg_color=PANEL2, corner_radius=10)
            fr.grid(row=n // 2, column=n % 2, sticky="nsew", padx=6, pady=6)
            head = ctk.CTkFrame(fr, fg_color="transparent"); head.pack(fill="x", padx=6, pady=(6, 0))
            sw = ctk.CTkSwitch(head, text=title, text_color=CYAN, progress_color=CYAN, command=lambda b=bid: self.on_bypass(b)); sw.pack(side="left")
            if self.eng.params[bid + ".on"]: sw.select()
            self.switches[bid] = sw
            ctk.CTkButton(head, text="↺", width=28, fg_color=PANEL, command=lambda b=bid: self.reset_block(b)).pack(side="right")
            if bid == "chamber":
                om = ctk.CTkOptionMenu(fr, values=dsp.CHAMBER_MODES, width=270, command=self.on_chamber_mode); om.pack(padx=8, pady=4)
                om.set(self.eng.params["chamber.mode"]); self.chamber_menu = om
            for p in params:
                s = LabeledSlider(fr, p["label"], p["min"], p["max"], p["default"], p["step"], p["unit"], self.eng.params[p["key"]],
                                  lambda v, k=p["key"]: self.on_param(k, v))
                s.pack(fill="x", pady=1); self.sliders[p["key"]] = s
            ctk.CTkFrame(fr, height=6, fg_color="transparent").pack()

    def on_param(self, key, v):
        self.eng.set_param(key, v); self.save_soon()

    def on_bypass(self, bid):
        self.eng.set_param(bid + ".on", bool(self.switches[bid].get())); self.save_soon()

    def on_chamber_mode(self, v):
        self.eng.set_param("chamber.mode", v); self.save_soon()

    def reset_block(self, bid):
        d = dsp.default_params()
        for key, s in self.sliders.items():
            if key.startswith(bid + "."):
                self.eng.set_param(key, d[key]); s.set(d[key])
        if bid == "chamber":
            self.eng.set_param("chamber.mode", d["chamber.mode"]); self.chamber_menu.set(d["chamber.mode"])
        self.save_soon()

    def apply_params(self, overrides, name=None):
        d = dsp.default_params(); d.update(overrides)
        self.eng.params.update({k: v for k, v in d.items() if k in self.eng.params})
        for k, s in self.sliders.items(): s.set(self.eng.params[k])
        for bid, sw in self.switches.items():
            (sw.select if self.eng.params[bid + ".on"] else sw.deselect)()
        self.chamber_menu.set(self.eng.params["chamber.mode"])
        if name:
            self.preset_name = name
        self.save_soon()

    # ---------------------------------------------------------- presets
    def user_presets(self):
        out = {}
        for fn in sorted(os.listdir(D_PRESETS)):
            if fn.lower().endswith(".json"):
                try:
                    with open(os.path.join(D_PRESETS, fn), "r", encoding="utf-8") as f:
                        out[fn[:-5]] = json.load(f)
                except Exception:
                    pass
        return out

    def preset_names(self):
        return list(dsp.BUILTIN_PRESETS.keys()) + [n for n in self.user_presets() if n not in dsp.BUILTIN_PRESETS]

    def on_preset(self, name):
        data = self.user_presets().get(name) or dsp.BUILTIN_PRESETS.get(name, {})
        self.apply_params(data, name)
        self.status("Preset loaded: %s" % name)

    def save_preset(self):
        dlg = ctk.CTkInputDialog(text="Name for this preset:", title="Save preset")
        name = (dlg.get_input() or "").strip()
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|')
        if not name: return
        try:
            with open(os.path.join(D_PRESETS, name + ".json"), "w", encoding="utf-8") as f:
                json.dump(self.eng.params, f, indent=2)
        except Exception as ex:
            self.status("Could not save preset: %s" % ex); return
        self.preset_name = name; self.m_preset.configure(values=self.preset_names()); self.m_preset.set(name)
        self.status("Saved preset '%s' to presets/" % name); self.save_soon()

    def delete_preset(self):
        name = self.m_preset.get(); path = os.path.join(D_PRESETS, name + ".json")
        if os.path.exists(path):
            os.remove(path); self.m_preset.configure(values=self.preset_names()); self.m_preset.set("Clean Mic")
            self.on_preset("Clean Mic"); self.status("Deleted preset '%s'" % name)
        else:
            self.status("Built-in presets cannot be deleted (but you can overwrite them by saving under the same name).")

    def toggle_panic(self):
        self.eng.panic = not self.eng.panic
        self.btn_panic.configure(text="⚠ PANIC ACTIVE – CLEAN VOICE" if self.eng.panic else "⚠ VOICE PANIC (effects OFF)",
                                 fg_color="#ff8a00" if self.eng.panic else RED)

    # ---------------------------------------------------------- Breath Sync
    BREATH_MODES = {"Off": "off", "A: Smart Breath-Sync": "sync", "B: Auto-Cadence": "loop"}
    DECIDE_MODES = {"Order (in, out, in…)": "alternate", "Hybrid (sound + order)": "hybrid", "Sound only": "detect"}

    def build_breath(self):
        t = self.t_breath; b = self.eng.breath; self.bsliders = {}; self.bswitch = {}
        sf = ctk.CTkScrollableFrame(t, fg_color=PANEL); sf.pack(fill="both", expand=True, padx=4, pady=4)
        top = ctk.CTkFrame(sf, fg_color=PANEL2); top.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(top, text="Mode", text_color=CYAN).pack(side="left", padx=10)
        self.seg_breath = ctk.CTkSegmentedButton(top, values=list(self.BREATH_MODES), command=self.on_breath_mode,
                                                 selected_color=SEL, selected_hover_color=SEL, unselected_color=PANEL)
        self.seg_breath.pack(side="left", padx=6, pady=8)
        self.seg_breath.set(next((k for k, v in self.BREATH_MODES.items() if v == b.mode), "Off"))
        ctk.CTkButton(top, text="🎯 CALIBRATE (30 s)", width=170, fg_color=MAGENTA, hover_color="#cc20ab", command=self.calibrate).pack(side="left", padx=10)
        ctk.CTkButton(top, text="⇄ Swap next", width=100, fg_color=PANEL, command=b.swap).pack(side="left", padx=4)
        self.lbl_bstate = ctk.CTkLabel(top, text="", text_color=AMBER, width=280, anchor="e"); self.lbl_bstate.pack(side="right", padx=10)

        dec = ctk.CTkFrame(sf, fg_color=PANEL2); dec.pack(fill="x", padx=6, pady=(0, 6))
        ctk.CTkLabel(dec, text="Inhale or exhale is decided by", text_color=CYAN).pack(side="left", padx=10)
        self.seg_decide = ctk.CTkSegmentedButton(dec, values=list(self.DECIDE_MODES), command=self.on_decide,
                                                 selected_color=SEL, selected_hover_color=SEL, unselected_color=PANEL)
        self.seg_decide.pack(side="left", padx=6, pady=8)
        self.seg_decide.set(next((k for k, v in self.DECIDE_MODES.items() if v == b.decide), "Hybrid (sound + order)"))
        self.lbl_calib = ctk.CTkLabel(dec, text=self.calib_text(), text_color=DIM); self.lbl_calib.pack(side="left", padx=10)
        ctk.CTkLabel(sf, text="Smart Sync hears YOUR breathing and swaps it for these sounds. It learns your room noise by itself, can tell talking "
                              "from breathing, and after Calibrate it knows what your own inhale and exhale sound like.",
                     text_color=DIM, wraplength=1150, justify="left").pack(anchor="w", padx=12)

        row = ctk.CTkFrame(sf, fg_color="transparent"); row.pack(fill="x", padx=6, pady=6)
        self.clip_panels = {}
        for i, (nm, title) in enumerate((("inhale", "INHALE sounds"), ("exhale", "EXHALE sounds"))):
            self.clip_panels[nm] = self.build_clip_panel(row, nm, title); self.clip_panels[nm]["frame"].grid(row=0, column=i, padx=6, sticky="nsew")
        row.grid_columnconfigure((0, 1), weight=1)

        lv = ctk.CTkFrame(sf, fg_color=PANEL2); lv.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(lv, text="Live mic  (grey = room noise, amber = breath trigger, pink = always counts as talking)", text_color=CYAN).pack(anchor="w", padx=10, pady=(8, 0))
        self.live = tk.Canvas(lv, width=760, height=30, bg="#050810", highlightthickness=0); self.live.pack(anchor="w", padx=12, pady=4)
        self.lbl_bfeat = ctk.CTkLabel(lv, text="", text_color=DIM, anchor="w"); self.lbl_bfeat.pack(anchor="w", padx=12, pady=(0, 8))

        cols = ctk.CTkFrame(sf, fg_color="transparent"); cols.pack(fill="x", padx=6, pady=0)
        cols.grid_columnconfigure((0, 1), weight=1)
        det = ctk.CTkFrame(cols, fg_color=PANEL2); det.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=6)
        ctk.CTkLabel(det, text="Detection (Calibrate sets these for you)", text_color=CYAN).pack(anchor="w", padx=10, pady=(8, 2))
        for lbl, attr, lo, hi, d, st, u in (("Breath trigger above room noise", "margin", 2, 24, 8, 0.5, "dB"),
                                            ("Talk detector (lower = stricter)", "v_thr", 0.25, 0.9, 0.52, 0.01, ""),
                                            ("Louder than this = talking", "loud_thr", -50, 0, -14, 1, "dB"),
                                            ("Confirm a breath after", "confirm_ms", 30, 250, 80, 5, "ms"),
                                            ("Join gaps shorter than", "join_ms", 40, 600, 180, 10, "ms"),
                                            ("Longest breath (then it's a fan)", "max_s", 2, 12, 5, 0.5, "s")):
            self.bsliders[attr] = LabeledSlider(det, lbl, lo, hi, d, st, u, getattr(b, attr), lambda v, a=attr: self.set_b(a, v), width=220, label_w=220)
            self.bsliders[attr].pack(anchor="w")
        pb = ctk.CTkFrame(cols, fg_color=PANEL2); pb.grid(row=0, column=1, sticky="nsew", pady=6)
        ctk.CTkLabel(pb, text="Playback", text_color=CYAN).pack(anchor="w", padx=10, pady=(8, 2))
        for lbl, attr, lo, hi, d, st, u in (("Release fade when you stop", "release_ms", 15, 400, 70, 5, "ms"),
                                            ("Follow how hard I breathe", "dynamics", 0, 100, 60, 1, "%"),
                                            ("Hide my real breath", "hide_real", 0, 100, 100, 1, "%"),
                                            ("Breath master volume", "master", 0, 1.5, 1.0, 0.01, "")):
            self.bsliders[attr] = LabeledSlider(pb, lbl, lo, hi, d, st, u, getattr(b, attr), lambda v, a=attr: self.set_b(a, v), width=220, label_w=220)
            self.bsliders[attr].pack(anchor="w")
        for lbl, attr in (("Loop the middle of a sound for long breaths", "loop_long"), ("Stretch sounds toward my breath length", "match_len")):
            sw = ctk.CTkSwitch(pb, text=lbl, progress_color=CYAN, command=lambda a=attr: self.set_b(a, bool(self.bswitch[a].get())))
            sw.pack(anchor="w", padx=12, pady=3)
            if getattr(b, attr): sw.select()
            self.bswitch[attr] = sw

        lp = ctk.CTkFrame(sf, fg_color=PANEL2); lp.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(lp, text="Mode B: auto-cadence loop  (Inhale → Pause → Exhale → Pause, stops while you talk)", text_color=CYAN).pack(anchor="w", padx=10, pady=(8, 0))
        for lbl, attr, lo, hi, d in (("Inhale length", "t_inhale", 0.3, 6, 1.6), ("Pause after inhale", "t_pause", 0, 4, 0.4),
                                      ("Exhale length", "t_exhale", 0.3, 6, 1.8), ("Pause after exhale", "t_pause2", 0, 6, 0.6)):
            LabeledSlider(lp, lbl, lo, hi, d, 0.05, "s", getattr(b, attr), lambda v, a=attr: self.set_b(a, v), width=300, label_w=150).pack(anchor="w")

    def set_b(self, attr, v):
        setattr(self.eng.breath, attr, v); self.save_soon()

    def calib_text(self):
        b = self.eng.breath
        if not b.model: return "Not calibrated yet: press CALIBRATE for best accuracy."
        return "Calibrated ✓  (inhale/exhale told apart %d%% in the test)" % round((b.calib_score or 0) * 100)

    def build_clip_panel(self, parent, nm, title):
        clip = getattr(self.eng.breath, nm)
        fr = ctk.CTkFrame(parent, fg_color=PANEL2, corner_radius=10)
        ctk.CTkLabel(fr, text=title, text_color=MAGENTA, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=10, pady=(8, 0))
        lbl = ctk.CTkLabel(fr, text="", text_color=DIM, anchor="w", wraplength=440, justify="left"); lbl.pack(fill="x", padx=10)
        br = ctk.CTkFrame(fr, fg_color="transparent"); br.pack(anchor="w", padx=10, pady=4)
        ctk.CTkButton(br, text="📂 Load…", width=100, command=lambda: self.pick_clip(nm, False)).pack(side="left")
        ctk.CTkButton(br, text="＋ Add variation", width=120, fg_color=PANEL, command=lambda: self.pick_clip(nm, True)).pack(side="left", padx=6)
        ctk.CTkButton(br, text="Clear", width=60, fg_color=PANEL, command=lambda: self.clear_clip(nm)).pack(side="left")
        cv = tk.Canvas(fr, width=420, height=64, bg="#050810", highlightthickness=0); cv.pack(padx=10, pady=4)
        LabeledSlider(fr, "Volume", 0, 1.5, 1.0, 0.01, "", clip.vol, lambda v: (setattr(clip, "vol", v), self.save_soon()), width=200).pack(anchor="w")
        LabeledSlider(fr, "Pitch / speed", 0.5, 2.0, 1.0, 0.01, "x", clip.speed, lambda v: (setattr(clip, "speed", v), self.save_soon()), width=200).pack(anchor="w", pady=(0, 8))
        panel = {"frame": fr, "label": lbl, "canvas": cv}
        self.update_clip_panel(nm, panel)
        return panel

    def update_clip_panel(self, nm, panel=None):
        clip = getattr(self.eng.breath, nm); panel = panel or self.clip_panels[nm]
        names = [os.path.basename(p) for p in clip.paths]
        if names:
            txt = names[0] if len(names) == 1 else "%d sounds (random each breath): %s" % (len(names), ", ".join(names[:4]) + ("…" if len(names) > 4 else ""))
        else:
            txt = "drop files here or press Load" if self.dnd else "no sound loaded"
        if clip.error: txt += "   ⚠ " + clip.error[:80]
        panel["label"].configure(text=txt)
        cv = panel["canvas"]; cv.delete("all"); bins = clip.bins; w, h = 420, 64
        cv.create_line(0, h / 2, w, h / 2, fill="#1d2a45")
        n = len(bins)
        for i, v in enumerate(bins):
            x = i * w / n; hh = max(1, v * (h / 2 - 2))
            cv.create_line(x, h / 2 - hh, x, h / 2 + hh, fill=CYAN)

    def pick_clip(self, nm, append):
        ps = filedialog.askopenfilenames(title="Choose %s sound(s) - pick several for variety" % nm,
                                         filetypes=[("Audio", "*.wav *.mp3 *.ogg *.flac"), ("All files", "*.*")])
        if ps: self.load_clip(nm, list(ps), append)

    def load_clip(self, nm, paths, append=False):
        clip = getattr(self.eng.breath, nm)
        clip.load([copy_into(p, D_BREATH) for p in paths], append=append)
        self.update_clip_panel(nm); self.save_soon()

    def clear_clip(self, nm):
        getattr(self.eng.breath, nm).load([]); self.update_clip_panel(nm); self.save_soon()

    def on_breath_mode(self, v):
        self.eng.breath.mode = self.BREATH_MODES[v]; self.eng.breath.reset(); self.save_soon()

    def on_decide(self, v):
        b = self.eng.breath; b.decide = self.DECIDE_MODES[v]
        if b.decide != "alternate" and not b.model:
            self.status("Without calibration Hybrid / Sound only fall back to the in-out order. Press CALIBRATE.")
        self.save_soon()

    def calibrate(self):
        if not self.eng.running:
            self.start_audio()
            if not self.eng.running:
                self.status("Start the audio first (pick your mic): calibration listens to it."); return
        b = self.eng.breath
        win = ctk.CTkToplevel(self); win.title("Breath calibration"); win.geometry("600x330"); win.configure(fg_color=PANEL)
        try: win.attributes("-topmost", True)
        except Exception: pass
        title = ctk.CTkLabel(win, text="", font=ctk.CTkFont(size=22, weight="bold"), text_color=CYAN, wraplength=560); title.pack(pady=(24, 8))
        info = ctk.CTkLabel(win, text="", wraplength=560, text_color="#c7d2ea", justify="center"); info.pack(pady=4)
        bar = ctk.CTkProgressBar(win, width=500, progress_color=MAGENTA); bar.set(0); bar.pack(pady=14)
        meter = ctk.CTkProgressBar(win, width=500, height=8, progress_color=CYAN); meter.set(0); meter.pack(pady=(0, 10))
        st = {"i": 0, "t": 0.0, "done": False}

        def finish(cancel=False):
            if st["done"]: return
            st["done"] = True; b.calib = None
            if cancel:
                try: win.destroy()
                except Exception: pass
                self.status("Calibration cancelled."); return
            ok, report = b.finish_calibration()
            title.configure(text="Calibrated ✓" if ok else "Calibration didn't work", text_color=GREEN if ok else RED)
            info.configure(text=report); bar.set(1); btn.configure(text="Close", command=win.destroy)
            if ok: self.after_calibration()

        btn = ctk.CTkButton(win, text="Cancel", fg_color=PANEL2, command=lambda: finish(True)); btn.pack(pady=6)
        steps = [("prep", "Get ready…", "Wear your headset / sit at your mic like you normally play. Starting in 2 seconds.", 2.0)] + list(breath_mod.CALIB_STEPS)
        b.begin_calibration()

        def step():
            if st["done"]: return
            if st["i"] >= len(steps): finish(); return
            key, ttl, txt, dur = steps[st["i"]]
            if st["t"] == 0.0:
                title.configure(text=ttl); info.configure(text=txt); b.calib = None if key == "prep" else key
            st["t"] += 0.1; bar.set(min(1.0, st["t"] / dur))
            meter.set(max(0.0, min(1.0, (b.level_db + 80.0) / 70.0)))
            if st["t"] >= dur:
                st["i"] += 1; st["t"] = 0.0; b.calib = None
            self.after(100, step)
        step()

    def after_calibration(self):
        b = self.eng.breath
        for k in ("margin", "v_thr", "loud_thr"): self.bsliders[k].set(getattr(b, k))
        self.seg_decide.set(next((k for k, v in self.DECIDE_MODES.items() if v == b.decide), "Hybrid (sound + order)"))
        self.lbl_calib.configure(text=self.calib_text())
        if b.mode != "sync":
            b.mode = "sync"; b.reset(); self.seg_breath.set("A: Smart Breath-Sync")
        self.save_soon()

    def draw_live(self):
        b = self.eng.breath; cv = self.live; w, h = 760, 30; cv.delete("all")
        x = lambda db: max(0, min(w, (db + 90) / 90.0 * w))
        col = GREEN if b.state == "breath" else (RED if b.speech_hang > 0 else CYAN)
        cv.create_rectangle(0, 6, x(b.level_db), h - 4, fill=col, outline="")
        fl = b.floor if b.floor is not None else -90
        cv.create_line(x(fl), 0, x(fl), h, fill=DIM, width=2)
        cv.create_line(x(fl + b.margin), 0, x(fl + b.margin), h, fill=AMBER, width=2)
        cv.create_line(x(b.loud_thr), 0, x(b.loud_thr), h, fill=MAGENTA, width=2)

    def breath_status(self):
        b = self.eng.breath
        if b.mode == "off": return "Breathing off"
        if b.state == "calibrating": return "calibrating…"
        if b.mode == "loop": return "cadence: " + b.state
        if b.state == "breath":
            return "▶ %s  (%s, %d%% sure)" % (b.kind.upper(), "by sound" if b.guess == "sound" else "by order", round(b.conf * 100))
        if b.speech_hang > 0: return "talking: breath muted"
        if b.noise_mode: return "steady noise: learning it…"
        return "listening… next: %s" % b._prior()[0]

    # ---------------------------------------------------------- Soundboard
    def build_board(self):
        t = self.t_board; e = self.eng; bd = e.board
        bar = ctk.CTkFrame(t, fg_color=PANEL2); bar.pack(fill="x", padx=6, pady=6)
        ctk.CTkButton(bar, text="＋ Add Sounds", width=120, fg_color=GREEN, text_color="#000", hover_color="#27c96b", command=self.add_sounds).pack(side="left", padx=8, pady=8)
        ctk.CTkButton(bar, text="🎲 Random", width=90, command=bd.play_random).pack(side="left", padx=4)
        self.hotkey_button(bar, "random", bd.play_random, "Random key").pack(side="left", padx=2)
        ctk.CTkButton(bar, text="■ STOP ALL", width=110, fg_color=RED, hover_color="#c42a46", command=self.stop_all).pack(side="left", padx=(14, 4))
        self.hotkey_button(bar, "stopall", self.stop_all, "Stop-all key").pack(side="left", padx=2)
        self.sw_overlap = ctk.CTkSwitch(bar, text="Overlap sounds", command=self.on_overlap, progress_color=CYAN); self.sw_overlap.pack(side="left", padx=14)
        if bd.overlap: self.sw_overlap.select()
        row2 = ctk.CTkFrame(t, fg_color=PANEL2); row2.pack(fill="x", padx=6, pady=(0, 6))
        LabeledSlider(row2, "Master volume", 0, 1.5, 1.0, 0.01, "", bd.master, lambda v: (setattr(bd, "master", v), self.save_soon()), width=170, label_w=110).pack(side="left", pady=6)
        LabeledSlider(row2, "Mic ducking", 0, 1, 0.5, 0.01, "", e.duck, lambda v: (setattr(e, "duck", v), self.save_soon()), width=170, label_w=90).pack(side="left", pady=6)
        lf = ctk.CTkFrame(t, fg_color=PANEL2); lf.pack(fill="x", padx=6, pady=(0, 6))
        ctk.CTkLabel(lf, text="🔁 SAY THAT AGAIN", text_color=MAGENTA, font=ctk.CTkFont(weight="bold")).pack(side="left", padx=10)
        LabeledSlider(lf, "Last", 5, 10, 8, 1, "s", self.looper_secs, lambda v: (setattr(self, "looper_secs", int(v)), self.save_soon()), width=120, label_w=36).pack(side="left")
        ctk.CTkButton(lf, text="▶ Replay", width=80, command=self.say_again).pack(side="left", padx=4)
        ctk.CTkButton(lf, text="∞ Loop", width=70, command=lambda: e.looper.replay(self.looper_secs, True)).pack(side="left", padx=4)
        ctk.CTkButton(lf, text="■ Stop", width=70, fg_color=PANEL, command=e.looper.stop).pack(side="left", padx=4)
        self.hotkey_button(lf, "sayagain", self.say_again, "Say-again key").pack(side="left", padx=6)
        self.tile_area = ctk.CTkScrollableFrame(t, fg_color=PANEL); self.tile_area.pack(fill="both", expand=True, padx=6, pady=6)
        for c in range(3): self.tile_area.grid_columnconfigure(c, weight=1)
        self.refresh_tiles()

    def say_again(self):
        self.eng.looper.replay(self.looper_secs, False)

    def stop_all(self):
        self.eng.board.stop_all(); self.eng.looper.stop()

    def on_overlap(self):
        self.eng.board.overlap = bool(self.sw_overlap.get()); self.save_soon()

    def add_sounds(self):
        ps = filedialog.askopenfilenames(title="Add sounds", filetypes=[("Audio", "*.wav *.mp3 *.ogg *.flac"), ("All files", "*.*")])
        self.add_paths(ps)

    def add_paths(self, paths):
        n = 0; bad = []
        for p in paths:
            if not p.lower().endswith(AUDIO_EXT): continue
            t = self.eng.board.add(copy_into(p, D_BOARD))
            if t.data is None: bad.append("%s (%s)" % (os.path.basename(p), t.error[:50]))
            n += 1
        self.refresh_tiles(); self.save_soon()
        self.status("Added %d sound(s)." % n + ("  Could not decode: " + "; ".join(bad) if bad else ""))

    def refresh_tiles(self):
        for w in self.tile_area.winfo_children(): w.destroy()
        for i, tile in enumerate(self.eng.board.tiles.values()):
            self.make_tile(self.tile_area, tile).grid(row=i // 3, column=i % 3, sticky="nsew", padx=6, pady=6)
            if tile.hotkey: self.register_hotkey("tile:" + tile.id, tile.hotkey, lambda tid=tile.id: self.eng.board.play(tid))

    def make_tile(self, parent, tile):
        bd = self.eng.board
        fr = ctk.CTkFrame(parent, fg_color=PANEL2, border_color=tile.color, border_width=3, corner_radius=12)
        top = ctk.CTkFrame(fr, fg_color="transparent"); top.pack(fill="x", padx=6, pady=(6, 0))
        var = tk.StringVar(value=tile.name)
        ent = ctk.CTkEntry(top, textvariable=var, width=170); ent.pack(side="left")
        def rename(_e=None):
            tile.name = var.get(); self.save_soon()
        ent.bind("<Return>", rename); ent.bind("<FocusOut>", rename)
        ctk.CTkButton(top, text="✕", width=28, fg_color=PANEL, command=lambda: self.remove_tile(tile.id)).pack(side="right")
        cm = ctk.CTkOptionMenu(top, values=list(TILE_COLORS), width=80, command=lambda v: self.set_tile_color(tile, fr, v))
        cm.set(next((k for k, v in TILE_COLORS.items() if v == tile.color), "Blue")); cm.pack(side="right", padx=4)
        if tile.data is None:
            ctk.CTkLabel(fr, text="⚠ " + (tile.error or "not loaded")[:44], text_color=RED).pack(anchor="w", padx=8)
        btns = ctk.CTkFrame(fr, fg_color="transparent"); btns.pack(fill="x", padx=6, pady=4)
        ctk.CTkButton(btns, text="▶ Play", width=70, fg_color=tile.color, command=lambda: bd.play(tile.id)).pack(side="left")
        ctk.CTkButton(btns, text="■", width=34, fg_color=PANEL, command=lambda: bd.stop(tile.id)).pack(side="left", padx=4)
        lp = ctk.CTkSwitch(btns, text="Loop", width=60, command=lambda: self.set_tile_loop(tile, lp)); lp.pack(side="left", padx=6)
        if tile.loop: lp.select()
        LabeledSlider(fr, "Vol", 0, 1.5, 1.0, 0.01, "", tile.volume, lambda v: self.set_tile(tile, "volume", v), width=130, label_w=40).pack(anchor="w")
        LabeledSlider(fr, "Speed", 0.5, 2.0, 1.0, 0.01, "x", tile.speed, lambda v: self.set_tile(tile, "speed", v), width=130, label_w=40).pack(anchor="w")
        self.hotkey_button(fr, "tile:" + tile.id, lambda tid=tile.id: bd.play(tid), "Bind Global Hotkey", tile=tile).pack(anchor="w", padx=8, pady=(2, 8))
        return fr

    def set_tile(self, tile, attr, v):
        setattr(tile, attr, v); self.eng.board.live_update(tile.id); self.save_soon()

    def set_tile_loop(self, tile, sw):
        tile.loop = bool(sw.get()); self.eng.board.live_update(tile.id); self.save_soon()

    def set_tile_color(self, tile, frame, name):
        tile.color = TILE_COLORS[name]; frame.configure(border_color=tile.color); self.save_soon()

    def remove_tile(self, tid):
        self.unregister_hotkey("tile:" + tid); self.eng.board.remove(tid); self.refresh_tiles(); self.save_soon()

    # ---------------------------------------------------------- Routing & VR
    def build_routing(self):
        t = self.t_route; e = self.eng
        sf = ctk.CTkScrollableFrame(t, fg_color=PANEL); sf.pack(fill="both", expand=True, padx=6, pady=6)
        box = ctk.CTkFrame(sf, fg_color=PANEL2); box.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(box, text="Audio engine", text_color=CYAN, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=10, pady=(8, 2))
        r = ctk.CTkFrame(box, fg_color="transparent"); r.pack(fill="x", padx=10, pady=4)
        ctk.CTkLabel(r, text="Driver (host API)", width=140, anchor="w").pack(side="left")
        self.m_api = ctk.CTkOptionMenu(r, values=["(loading)"], width=200, command=self.on_api); self.m_api.pack(side="left")
        ctk.CTkButton(r, text="⟳ Rescan devices", width=130, fg_color=PANEL, command=lambda: self.refresh_devices()).pack(side="left", padx=10)
        r = ctk.CTkFrame(box, fg_color="transparent"); r.pack(fill="x", padx=10, pady=4)
        ctk.CTkLabel(r, text="Buffer size (48 000 Hz)", width=140, anchor="w").pack(side="left")
        self.seg_block = ctk.CTkSegmentedButton(r, values=["128", "256", "512"], command=self.on_block, selected_color=SEL, selected_hover_color=SEL)
        self.seg_block.set(str(e.block)); self.seg_block.pack(side="left")
        ctk.CTkLabel(r, text="  128 = lowest latency (needs a fast PC), 512 = safest", text_color=DIM).pack(side="left")
        self.lbl_under = ctk.CTkLabel(box, text="", text_color=DIM); self.lbl_under.pack(anchor="w", padx=10, pady=(0, 8))
        vr = ctk.CTkFrame(sf, fg_color=PANEL2); vr.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(vr, text="One-click VR mic switcher", text_color=MAGENTA, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=10, pady=(8, 2))
        ctk.CTkLabel(vr, text="Pick your headset mic in the top bar and your CABLE Input as output, then press Save. After that one click flips everything over (and back).",
                     text_color=DIM, wraplength=1050, justify="left").pack(anchor="w", padx=10)
        r = ctk.CTkFrame(vr, fg_color="transparent"); r.pack(fill="x", padx=10, pady=8)
        ctk.CTkButton(r, text="💾 Save current as VR favourite", width=230, command=self.save_vr).pack(side="left", padx=4)
        ctk.CTkButton(r, text="🥽 SWITCH TO VR MIC", width=190, fg_color=MAGENTA, hover_color="#cc20ab", command=self.use_vr).pack(side="left", padx=4)
        ctk.CTkButton(r, text="🖥 Back to desktop mic", width=170, fg_color=PANEL, command=self.use_desk).pack(side="left", padx=4)
        self.lbl_vr = ctk.CTkLabel(vr, text=self.vr_text(), text_color=DIM); self.lbl_vr.pack(anchor="w", padx=10, pady=(0, 8))
        hp = ctk.CTkFrame(sf, fg_color=PANEL2); hp.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(hp, text="Global hotkeys (work while the game is focused)", text_color=CYAN, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=10, pady=(8, 2))
        r = ctk.CTkFrame(hp, fg_color="transparent"); r.pack(fill="x", padx=10, pady=(0, 8))
        for act, lbl, fn in (("panic", "Voice Panic", self.toggle_panic), ("stopall", "Stop all sounds", self.stop_all), ("random", "Random meme", e.board.play_random),
                             ("sayagain", "Say That Again", self.say_again), ("mute", "Mic mute", self.toggle_mute)):
            c = ctk.CTkFrame(r, fg_color="transparent"); c.pack(side="left", padx=6)
            ctk.CTkLabel(c, text=lbl, text_color="#c7d2ea").pack()
            self.hotkey_button(c, act, fn, lbl).pack()
        help_ = ctk.CTkFrame(sf, fg_color=PANEL2); help_.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(help_, text="How to use it in VR / games / Discord", text_color=GREEN, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=10, pady=(8, 2))
        txt = ("1. Install the free VB-Audio Virtual Cable (vb-audio.com/Cable) and reboot once.\n"
               "2. Here: Mic = your real microphone (or headset mic).  Output = 'CABLE Input (VB-Audio Virtual Cable)'.\n"
               "3. In the game / Discord / Steam VR settings, pick 'CABLE Output (VB-Audio Virtual Cable)' as the microphone.\n"
               "4. Want to hear yourself? Pick headphones in 'Hear Myself' and flip the Monitor switch.\n"
               "5. Steam VR / Oculus: set the headset's own mic as the Mic here, and CABLE Output as the game mic. Use 'WASAPI' as driver first; if it crackles, try 'MME' or a bigger buffer.")
        ctk.CTkLabel(help_, text=txt, justify="left", anchor="w", text_color="#c7d2ea", wraplength=1050).pack(anchor="w", padx=10, pady=(0, 10))

    def vr_text(self):
        v = self.cfg.get("vr")
        return "VR favourite: mic = %s   →   out = %s" % (v["in"], v["out"]) if v else "No VR favourite saved yet."

    # ======================================================== devices
    def refresh_devices(self, initial=False):
        try:
            self.devs = eng.list_devices()
        except Exception as ex:
            self.devs = None; self.status("Audio devices unavailable: %s" % ex); return
        apis = self.devs["hostapis"]
        want = self.cfg.get("api")
        self.api = want if want in apis else next((a for a in apis if "WASAPI" in a), apis[0] if apis else "")
        self.m_api.configure(values=apis or ["(none)"]); self.m_api.set(self.api)
        self.populate_menus()

    def on_api(self, v):
        self.api = v; self.cfg["api"] = v; self.populate_menus(); self.save_soon()
        if self.eng.running: self.restart_audio()

    def _labels(self, kind):
        items = [(i, n) for i, n, a in self.devs[kind] if a == self.api]
        names = [n for _, n in items]; out = []
        for i, n in items: out.append(n if names.count(n) == 1 else "%s #%d" % (n, i))
        return list(zip(out, [i for i, _ in items])), [n for _, n in items]

    def populate_menus(self):
        import sounddevice as sd
        if not self.devs: return
        try: d_in, d_out = sd.default.device
        except Exception: d_in = d_out = None
        ins, in_names = self._labels("inputs"); outs, out_names = self._labels("outputs")
        self.maps["in"] = dict(ins); self.maps["out"] = dict(outs)
        mons = [("(none)", None)] + outs; self.maps["mon"] = dict(mons)
        saved = self.cfg.get("dev", {})
        def pick(pairs, names, saved_name, default_idx, prefer=None):
            labels = [l for l, _ in pairs]
            if saved_name in labels: return saved_name
            if prefer:
                for l in labels:
                    if prefer.lower() in l.lower(): return l
            for l, i in pairs:
                if i == default_idx: return l
            return labels[0] if labels else "(none)"
        cur_in = pick(ins, in_names, saved.get("in"), d_in)
        cur_out = pick(outs, out_names, saved.get("out"), d_out, prefer="CABLE Input")
        sm = saved.get("mon")
        cur_mon = sm if sm in self.maps["mon"] else next((l for l, i in outs if i == d_out and "cable" not in l.lower()), "(none)")
        self.m_in.configure(values=[l for l, _ in ins] or ["(none)"]); self.m_in.set(cur_in)
        self.m_out.configure(values=[l for l, _ in outs] or ["(none)"]); self.m_out.set(cur_out)
        self.m_mon.configure(values=[l for l, _ in mons]); self.m_mon.set(cur_mon)
        self.apply_dev_selection()

    def apply_dev_selection(self):
        e = self.eng
        e.in_dev = self.maps["in"].get(self.m_in.get()); e.out_dev = self.maps["out"].get(self.m_out.get())
        e.mon_dev = self.maps["mon"].get(self.m_mon.get())

    def on_dev(self, kind, v):
        self.apply_dev_selection()
        self.cfg.setdefault("dev", {}).update({"in": self.m_in.get(), "out": self.m_out.get(), "mon": self.m_mon.get()})
        self.save_soon()
        if self.eng.running: self.restart_audio()

    def on_monitor(self):
        self.eng.monitor_on = bool(self.sw_mon.get()); self.save_soon()
        if self.eng.monitor_on and self.eng.mon_dev is None:
            self.status("Pick a headphone output in 'Hear Myself' first.")

    def on_monvol(self, v):
        self.eng.monitor_vol = float(v); self.save_soon()

    def on_block(self, v):
        self.eng.block = int(v); self.save_soon()
        if self.eng.running: self.restart_audio()

    def save_vr(self):
        self.cfg["vr"] = {"in": self.m_in.get(), "out": self.m_out.get(), "api": self.api}
        self.lbl_vr.configure(text=self.vr_text()); self.save_soon(); self.status("VR favourite saved.")

    def use_vr(self):
        v = self.cfg.get("vr")
        if not v: self.status("Save a VR favourite first (pick headset mic + CABLE Input, then press Save)."); return
        self.cfg["desk"] = {"in": self.m_in.get(), "out": self.m_out.get(), "api": self.api}
        self.select_pair(v)

    def use_desk(self):
        d = self.cfg.get("desk")
        if not d: self.status("No desktop mic remembered yet (it is stored when you switch to VR)."); return
        self.select_pair(d)

    def select_pair(self, v):
        if v.get("api") and v["api"] != self.api and self.devs and v["api"] in self.devs["hostapis"]:
            self.api = v["api"]; self.m_api.set(self.api); self.populate_menus()
        if v["in"] in self.maps["in"]: self.m_in.set(v["in"])
        else: self.status("Saved mic '%s' not found - is the headset plugged in / on?" % v["in"])
        if v["out"] in self.maps["out"]: self.m_out.set(v["out"])
        self.on_dev("in", v["in"]); self.status("Switched mic to: %s" % self.m_in.get())

    # ======================================================== audio control
    def start_audio(self):
        self.apply_dev_selection()
        if self.eng.in_dev is None or self.eng.out_dev is None:
            self.status("Choose a mic and an output first."); return
        ok = self.eng.start()
        self.btn_start.configure(text="■ STOP" if ok else "▶ START", fg_color=RED if ok else GREEN)
        self.status("Running." if ok else "Could not start audio: %s" % self.eng.error)

    def stop_audio(self):
        self.eng.stop(); self.btn_start.configure(text="▶ START", fg_color=GREEN); self.status("Stopped.")

    def restart_audio(self):
        self.stop_audio(); self.after(150, self.start_audio)

    def toggle_audio(self):
        (self.stop_audio if self.eng.running else self.start_audio)()

    def toggle_mute(self):
        self.eng.mic_mute = not self.eng.mic_mute
        self.btn_mute.configure(text="Mic Mute: ON" if self.eng.mic_mute else "Mic Mute: OFF", fg_color=RED if self.eng.mic_mute else PANEL2)

    # ======================================================== global hotkeys
    def setup_hotkeys(self):
        self.action_fns = {"panic": self.toggle_panic, "stopall": self.stop_all, "random": self.eng.board.play_random,
                           "sayagain": self.say_again, "mute": self.toggle_mute}
        for act, combo in self.cfg.get("keys", {}).items():
            fn = self.action_fns.get(act)
            if fn and combo: self.register_hotkey(act, combo, fn)

    def register_hotkey(self, action, combo, fn):
        self.unregister_hotkey(action)
        if not combo: return
        try:
            import keyboard
            h = keyboard.add_hotkey(combo, lambda: self.q.put(fn))
            self.hk_active[action] = h
        except Exception as ex:
            self.status("Hotkey '%s' failed: %s" % (combo, ex))

    def unregister_hotkey(self, action):
        h = self.hk_active.pop(action, None)
        if h is not None:
            try:
                import keyboard; keyboard.remove_hotkey(h)
            except Exception: pass

    def hotkey_button(self, parent, action, fn, label, tile=None):
        self.action_fns[action] = fn
        cur = tile.hotkey if tile else self.cfg.get("keys", {}).get(action, "")
        btn = ctk.CTkButton(parent, text=("⌨ " + cur) if cur else ("⌨ " + label), width=130, fg_color=PANEL, command=lambda: self.capture(action, btn, label, tile))
        self.hotkey_btns.setdefault(action, []).append(btn)
        return btn

    def capture(self, action, btn, label, tile):
        if self.capturing: return
        self.capturing = True; btn.configure(text="press keys… (Esc = clear)", fg_color=AMBER, text_color="#000")
        def work():
            try:
                import keyboard
                combo = keyboard.read_hotkey(suppress=False)
            except Exception as ex:
                combo = None; self.q.put(lambda: self.status("Hotkeys need the 'keyboard' package: %s" % ex))
            self.q.put(lambda: self.finish_capture(action, btn, label, tile, combo))
        threading.Thread(target=work, daemon=True).start()

    def finish_capture(self, action, btn, label, tile, combo):
        self.capturing = False
        if combo is None: btn.configure(text="⌨ " + label, fg_color=PANEL, text_color="#ffffff"); return
        if combo.lower() == "esc": combo = ""
        if tile is not None: tile.hotkey = combo
        else: self.cfg.setdefault("keys", {})[action] = combo
        fn = self.action_fns.get(action)
        if fn: self.register_hotkey(action, combo, fn)
        for b in self.hotkey_btns.get(action, []):
            try: b.configure(text=("⌨ " + combo) if combo else ("⌨ " + label), fg_color=PANEL, text_color="#ffffff")
            except Exception: pass
        self.save_soon()

    # ======================================================== drag and drop
    def on_drop(self, event):
        try: files = list(self.tk.splitlist(event.data))
        except Exception: files = [event.data]
        files = [f for f in files if f.lower().endswith(AUDIO_EXT)]
        if not files: return
        tab = self.tabs.get()
        if tab == "Soundboard": self.add_paths(files)
        elif tab == "Breath Sync":
            ex = self.clip_panels["exhale"]["frame"]; x = getattr(event, "x_root", 0)
            nm = "exhale" if x >= ex.winfo_rootx() else "inhale"
            self.load_clip(nm, files, append=bool(getattr(self.eng.breath, nm).paths))

    # ======================================================== periodic UI refresh
    def tick(self):
        try:
            while True: self.q.get_nowait()()
        except queue.Empty:
            pass
        except Exception as ex:
            self.status("Error: %s" % ex)
        e = self.eng
        norm = lambda db: max(0.0, min(1.0, (db + 60.0) / 60.0))
        self.bar_in.set(norm(e.in_peak)); self.bar_out.set(norm(e.out_peak))
        if e.running:
            ms = e.latency_ms()
            self.lbl_lat.configure(text="Latency ≈ %d ms" % ms, text_color=GREEN if ms < 45 else (AMBER if ms < 90 else RED))
            self.lbl_under.configure(text="Buffer underruns: %d   (if this keeps climbing, raise the buffer size)" % e.underruns)
        else:
            self.lbl_lat.configure(text="Latency —", text_color=DIM)
        if e.error and e.running: self.status(e.error)
        if self.tabs.get() == "Breath Sync":
            b = e.breath; self.draw_live(); self.lbl_bstate.configure(text=self.breath_status())
            self.lbl_bfeat.configure(text="mic %.0f dB   room %.0f dB   voice %.2f   airflow %.2f" % (b.level_db, b.floor if b.floor is not None else -90, b.voicing, b.flat))
        self.after(50, self.tick)

    def on_close(self):
        try: self.save_now()
        except Exception: pass
        self.eng.stop()
        try:
            import keyboard; keyboard.unhook_all()
        except Exception: pass
        self.destroy()


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
