# THE VOICE CHANGER                                                                                            # dont ask about the name i didnt know what to name it

Free real-time voice changer + breath-sync engine + meme soundboard for Windows. No paywalls, no locked slots.

## Install
1. Install Python 3.10+ from python.org (tick "Add python.exe to PATH").
2. Install the free **VB-Audio Virtual Cable** (vb-audio.com/Cable), then reboot.
3. Put this folder on your Desktop as `THEvoicechanger` (anywhere works) and double-click `install_and_run.bat`.
   First run builds a private venv and installs the packages. Later runs just launch.

## Hook it up
- Top bar: **Mic** = your real mic, **Output** = `CABLE Input (VB-Audio Virtual Cable)`.
- In the game / Discord / SteamVR set the microphone to `CABLE Output (VB-Audio Virtual Cable)`.
- **Hear Myself** = your headphones, plus the Monitor switch.
- Start with driver WASAPI and buffer 256; use 128 if your PC copes, 512 if it crackles.

## Folders
- `sounds/breathing/` inhale/exhale files, `sounds/soundboard/` meme sounds (anything dropped in becomes a tile on next launch)
- `presets/` your saved voice presets (JSON), `config.json` autosaved settings

## Notes
- Pitch/formant use a lightweight real-time algorithm (no paid plugins). Big shifts sound great; tiny shifts can sound slightly "phasey".
- Effects that add delay (pitch 32 ms, formant ~21 ms) show up in the latency readout.
- Global hotkeys use the `keyboard` package; some games with anti-cheat may ignore synthetic hooks, but regular global hotkeys work.

## Breath Sync v2 (Smart Sync)
- Press **CALIBRATE** once (about 30 s: quiet, inhales, exhales, talking). It learns your room, your voice and what your own inhale and exhale sound like on your mic.
- "Inhale or exhale is decided by": **Hybrid** (default) mixes what it hears with the normal in-out order. **Order** just alternates. **Sound only** trusts the calibration.
- Load several files per side with **+ Add variation** and you get a different one each breath. Silence at the start of a file is trimmed automatically.
- **Hide my real breath** mutes your mic's own breath noise while the sound plays, so you don't hear both.
- Long breaths loop the middle of the sound. In-to-out with no pause switches sounds mid-breath (needs calibration).

## Updater
- One-time: double-click `build_updater.bat` and it builds `updater.exe` into this folder. Or skip the exe and just use `update.bat`.
- Later: download the new THEvoicechanger.zip from the chat into Downloads, open updater.exe, click UPDATE.
- It only replaces files that changed, and backs each one up in `_backup` first. It never touches config.json, presets, sounds or venv, and never deletes your files. **Undo last update** puts things back.
- Optional: put a GitHub repo in `updater.json` (`{"github": "yourname/THEvoicechanger"}`) and it pulls the zip attached to the latest release instead.
