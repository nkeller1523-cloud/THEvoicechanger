"""THE Voice Changer updater.

Click Update: it finds the newest THEvoicechanger*.zip (Downloads, Desktop, or a GitHub release if set), and
replaces ONLY files that actually changed. It never touches your settings, presets, sounds or the venv, and never
deletes anything. Every replaced file is backed up first, so "Undo last update" can put it back.
Standard library only, so it builds into a small updater.exe.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

APP = "THEvoicechanger"
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
BACKUPS = os.path.join(HERE, "_backup")
SETTINGS = os.path.join(HERE, "updater.json")

# never overwritten (your stuff), matched against the path inside the app folder, with / separators
KEEP_FILES = {"config.json", "config.json.tmp", "updater.json", "updater.exe"}
KEEP_DIRS = ("presets/", "sounds/", "venv/", "_backup/", "build/", "__pycache__/")


def is_protected(rel):
    rel = rel.replace("\\", "/")
    return rel in KEEP_FILES or rel.startswith(KEEP_DIRS) or rel.endswith(".pyc")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_settings():
    try:
        with open(SETTINGS, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def local_version():
    try:
        with open(os.path.join(HERE, "VERSION"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return "?"


def vkey(v):
    try:
        return tuple(int(x) for x in v.split("."))
    except Exception:
        return (0,)


# ------------------------------------------------------------------ finding the update
def search_folders():
    home = os.path.expanduser("~")
    out = []
    for p in (os.path.join(home, "Downloads"), os.path.join(home, "Desktop"),
              os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "OneDrive", "Downloads")):
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def zip_info(path):
    """(prefix inside zip, version string) or None if it isn't a THEvoicechanger zip."""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if not any(n.endswith("main.py") for n in names):
                return None
            main = min((n for n in names if n.endswith("main.py")), key=len)
            prefix = main[: -len("main.py")]
            ver = "?"
            if prefix + "VERSION" in names:
                ver = z.read(prefix + "VERSION").decode("utf-8", "replace").strip()
            return prefix, ver
    except Exception:
        return None


def find_local_zips():
    found = []
    for folder in search_folders():
        try:
            for fn in os.listdir(folder):
                if fn.lower().startswith(APP.lower()) and fn.lower().endswith(".zip"):
                    p = os.path.join(folder, fn); info = zip_info(p)
                    if info:
                        found.append({"path": p, "version": info[1], "mtime": os.path.getmtime(p)})
        except Exception:
            pass
    found.sort(key=lambda d: d["mtime"], reverse=True)       # newest download first
    return found


def download_github(repo, log):
    url = "https://api.github.com/repos/%s/releases/latest" % repo
    req = urllib.request.Request(url, headers={"User-Agent": "THEvoicechanger-updater"})
    with urllib.request.urlopen(req, timeout=20) as r:
        rel = json.loads(r.read().decode("utf-8"))
    assets = [a for a in rel.get("assets", []) if a["name"].lower().endswith(".zip")]
    if not assets:
        raise RuntimeError("latest GitHub release has no .zip attached")
    a = assets[0]; log("Downloading %s from GitHub (%s)…" % (a["name"], rel.get("tag_name", "")))
    dest = os.path.join(tempfile.gettempdir(), "THEvoicechanger_update.zip")
    req = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "THEvoicechanger-updater"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    return dest


# ------------------------------------------------------------------ applying it
def plan_update(zip_path):
    """Compare the zip with the folder. Returns dict with lists: changed, added, same, protected."""
    info = zip_info(zip_path)
    if not info:
        raise RuntimeError("That zip doesn't look like THE Voice Changer (no main.py inside).")
    prefix = info[0]
    plan = {"prefix": prefix, "version": info[1], "changed": [], "added": [], "same": [], "protected": []}
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            if m.is_dir() or not m.filename.startswith(prefix):
                continue
            rel = m.filename[len(prefix):].replace("\\", "/")
            if not rel or rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
                continue                                       # refuse anything that could escape the folder
            if is_protected(rel):
                plan["protected"].append(rel); continue
            dest = os.path.join(HERE, *rel.split("/"))
            if not os.path.exists(dest):
                plan["added"].append(rel)
            elif file_sha(dest) != sha(z.read(m)):
                plan["changed"].append(rel)
            else:
                plan["same"].append(rel)
    return plan


def apply_update(zip_path, plan, log):
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    bdir = os.path.join(BACKUPS, stamp)
    todo = plan["changed"] + plan["added"]
    if not todo:
        log("Already up to date: nothing changed."); return 0
    manifest = {"version_before": local_version(), "changed": plan["changed"], "added": plan["added"]}
    with zipfile.ZipFile(zip_path) as z:
        for rel in todo:
            dest = os.path.join(HERE, *rel.split("/"))
            if rel in plan["changed"]:
                bk = os.path.join(bdir, *rel.split("/"))
                os.makedirs(os.path.dirname(bk), exist_ok=True); shutil.copy2(dest, bk)
            os.makedirs(os.path.dirname(dest) or HERE, exist_ok=True)
            tmp = dest + ".updtmp"
            with open(tmp, "wb") as f:
                f.write(z.read(plan["prefix"] + rel))
            os.replace(tmp, dest)
            log(("  updated  " if rel in plan["changed"] else "  added    ") + rel)
    os.makedirs(bdir, exist_ok=True)
    with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    if "requirements.txt" in todo:                            # new packages needed: reinstall on next launch
        flag = os.path.join(HERE, "venv", ".installed")
        if os.path.exists(flag):
            os.remove(flag); log("  requirements changed: packages will reinstall on next launch")
    for d in ("sounds/breathing", "sounds/soundboard", "presets"):
        os.makedirs(os.path.join(HERE, *d.split("/")), exist_ok=True)
    return len(todo)


def undo_last(log):
    if not os.path.isdir(BACKUPS):
        log("No backups yet."); return False
    stamps = sorted(d for d in os.listdir(BACKUPS) if os.path.isfile(os.path.join(BACKUPS, d, "manifest.json")))
    if not stamps:
        log("No backups yet."); return False
    bdir = os.path.join(BACKUPS, stamps[-1])
    with open(os.path.join(bdir, "manifest.json"), "r", encoding="utf-8") as f:
        man = json.load(f)
    for rel in man.get("changed", []):
        shutil.copy2(os.path.join(bdir, *rel.split("/")), os.path.join(HERE, *rel.split("/"))); log("  restored " + rel)
    for rel in man.get("added", []):
        p = os.path.join(HERE, *rel.split("/"))
        if os.path.exists(p):
            os.remove(p); log("  removed  " + rel + " (it was new in that update)")
    shutil.rmtree(bdir)
    log("Undone. Back to version %s." % man.get("version_before", "?"))
    return True


# ------------------------------------------------------------------ window
def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from tkinter.scrolledtext import ScrolledText
    BG, FG, CY, MG = "#060a14", "#c7d2ea", "#00e5ff", "#ff2bd6"
    root = tk.Tk(); root.title("THE Voice Changer - Updater"); root.geometry("640x460"); root.configure(bg=BG)
    tk.Label(root, text="THE VOICE CHANGER  //  UPDATER", bg=BG, fg=CY, font=("Segoe UI", 15, "bold")).pack(pady=(14, 2))
    ver = tk.Label(root, text="Installed version: %s" % local_version(), bg=BG, fg=FG, font=("Segoe UI", 10)); ver.pack()
    box = ScrolledText(root, height=16, bg="#0c1322", fg=FG, insertbackground=FG, relief="flat", font=("Consolas", 9))
    box.pack(fill="both", expand=True, padx=14, pady=10)

    def log(s):
        box.insert("end", s + "\n"); box.see("end"); root.update_idletasks()

    def run(zip_path):
        try:
            plan = plan_update(zip_path)
            log("\nUpdate file: %s" % zip_path)
            log("Version %s  ->  %s" % (local_version(), plan["version"]))
            log("%d changed, %d new, %d already up to date, %d of your own files left alone"
                % (len(plan["changed"]), len(plan["added"]), len(plan["same"]), len(plan["protected"])))
            if vkey(plan["version"]) < vkey(local_version()):
                if not messagebox.askyesno("Older version", "That zip (%s) is OLDER than what you have (%s). Install it anyway?"
                                           % (plan["version"], local_version())):
                    log("Cancelled."); return
            n = apply_update(zip_path, plan, log)
            ver.configure(text="Installed version: %s" % local_version())
            if n: log("Done ✓  %d file(s) replaced. Restart the voice changer if it's open." % n)
        except Exception as e:
            log("ERROR: %s" % e)

    def auto():
        box.delete("1.0", "end")
        repo = load_settings().get("github", "").strip()
        if repo:
            try:
                run(download_github(repo, log)); return
            except Exception as e:
                log("GitHub check failed (%s), looking in Downloads instead…" % e)
        log("Looking for THEvoicechanger*.zip in: " + ", ".join(search_folders()))
        zs = find_local_zips()
        if not zs:
            log("No update zip found. Download the newest THEvoicechanger.zip from your Claude chat, then click Update again "
                "(or use 'Pick zip…')."); return
        z = zs[0]
        log("Newest: %s  (version %s, downloaded %s)" % (os.path.basename(z["path"]), z["version"],
                                                       time.strftime("%Y-%m-%d %H:%M", time.localtime(z["mtime"]))))
        run(z["path"])

    def pick():
        p = filedialog.askopenfilename(title="Pick THEvoicechanger zip", filetypes=[("Zip", "*.zip")])
        if p: box.delete("1.0", "end"); run(p)

    def launch():
        bat = os.path.join(HERE, "install_and_run.bat")
        if os.path.exists(bat):
            subprocess.Popen(["cmd", "/c", "start", "", bat], cwd=HERE, shell=False); root.destroy()

    row = tk.Frame(root, bg=BG); row.pack(pady=(0, 14))
    btn = dict(bg="#111b30", fg=FG, activebackground="#1d2a45", activeforeground=FG, relief="flat", padx=12, pady=6, font=("Segoe UI", 10))
    tk.Button(row, text="⟳  UPDATE", command=auto, **dict(btn, bg=CY, fg="#000", font=("Segoe UI", 11, "bold"))).pack(side="left", padx=5)
    tk.Button(row, text="Pick zip…", command=pick, **btn).pack(side="left", padx=5)
    tk.Button(row, text="Undo last update", command=lambda: (box.delete("1.0", "end"), undo_last(log), ver.configure(text="Installed version: %s" % local_version())), **btn).pack(side="left", padx=5)
    tk.Button(row, text="▶ Launch", command=launch, **dict(btn, bg=MG, fg="#000")).pack(side="left", padx=5)
    log("Your settings, presets, sounds and venv are never touched. Replaced files are backed up in _backup.")
    root.mainloop()


if __name__ == "__main__":
    if "--auto" in sys.argv:                                 # command-line mode: update from the newest zip and exit
        zs = find_local_zips()
        if zs:
            p = plan_update(zs[0]["path"]); apply_update(zs[0]["path"], p, print)
        else:
            print("no update zip found")
    else:
        gui()
