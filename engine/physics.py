"""
Reel Studio - Satisfying Physics engine

Makes original "satisfying" Shorts: Blender simulates real physics (dominoes, plinko, marbles pouring,
a wrecking ball, things tumbling down stairs), and the sound is made from the simulation itself: every
click, clack and clink is placed where something actually hit, panned to where it is on screen.

No Claude needed: the app invents the ideas itself (and learns from the ones you accept or reject).

Commands (all print one JSON object per line on stdout, like engine.py):
  ideas    -> a few new video ideas
  record   remember an idea as accepted / rejected (so ideas vary and lean to what you like)
  make     idea -> Blender simulation -> frames -> collision sounds + music -> 1080x1920 MP4
           (--mode preview renders 4 stills instead)
"""

import argparse
import datetime as dt
import json
import math
import os
import random
import shutil
import subprocess
import sys
import traceback
import wave

from engine import FPS, H, W, emit, get_ffmpeg, hex_to_ass, log, progress, safe_name, unique_path
from story import first_frame, frame_pattern, run_blender

HERE = os.path.dirname(os.path.abspath(__file__))
BLENDER_SCRIPT = os.path.join(HERE, "blender", "build_physics.py")
SR = 48000

PALETTES = ["candy", "rainbow", "ocean", "sunset", "mint", "noir", "gold", "neon"]
PALETTE_NAMES = {"candy": "Pastel", "rainbow": "Rainbow", "ocean": "Ocean blue", "sunset": "Sunset",
                 "mint": "Mint", "noir": "Black and white", "gold": "Gold", "neon": "Neon"}

# ================================================================= ideas

RECIPES = {
    "dominoes": {"variants": ["spiral", "snake", "heart", "wave"], "label": "Domino run"},
    "plinko": {"variants": ["board"], "label": "Plinko board"},
    "pour": {"variants": ["bowl", "glass"], "label": "Marble pour"},
    "smash": {"variants": ["tower", "wall", "pyramid"], "label": "Wrecking ball"},
    "stairs": {"variants": ["balls", "mixed"], "label": "Down the stairs"},
}


def new_idea(rng, recipe=None, variant=None, palette=None):
    recipe = recipe or rng.choice(list(RECIPES))
    variant = variant or rng.choice(RECIPES[recipe]["variants"])
    palette = palette or rng.choice(PALETTES)
    pn = PALETTE_NAMES[palette]
    idea = {"recipe": recipe, "variant": variant, "palette": palette, "seed": rng.randrange(1, 10 ** 6)}
    if recipe == "dominoes":
        n = rng.randrange(260, 420, 10) if variant == "heart" else rng.randrange(170, 300, 10)
        idea.update(count=n, est=n * (0.05 if variant == "heart" else 0.09) + 5)
        shape = {"spiral": "a perfect spiral", "snake": "a snake pattern", "heart": "a heart",
                 "wave": "a wave"}[variant]
        idea["title"] = rng.choice([f"{n} dominoes in {shape}", f"{pn} domino {variant} ({n} dominoes)",
                                    f"Watch {n} dominoes fall in {shape}"])
        idea["hook"] = rng.choice([f"{n} DOMINOES", "WAIT FOR THE END", f"{n} DOMINOES. ONE PUSH."])
        idea["counter"] = "dominoes"
    elif recipe == "plinko":
        n = rng.randrange(80, 125, 5)
        every = rng.choice([3, 4])
        idea.update(count=n, every=every, rows=rng.choice([11, 12, 13, 14]), est=n * every / 30 + 4)
        idea["title"] = rng.choice([f"{n} balls through {idea['rows']} rows of pegs",
                                    f"{pn} plinko: where will {n} balls land?", "The bell curve, made of marbles"])
        idea["hook"] = rng.choice(["WHERE WILL THEY LAND?", f"{n} BALLS", "PERFECT BELL CURVE?"])
        idea["counter"] = "balls"
    elif recipe == "pour":
        n = rng.randrange(320, 520, 20)
        idea.update(count=n, per_frame=1, est=n / 30 + 5)
        cont = "a glass" if variant == "glass" else "a bowl"
        idea["title"] = rng.choice([f"Filling {cont} with {n} {pn.lower()} marbles",
                                    f"{n} marbles vs {cont}", f"Pouring {n} marbles, so satisfying"])
        idea["hook"] = rng.choice([f"{n} MARBLES", "WILL IT OVERFLOW?", "SO SATISFYING"])
        idea["counter"] = "marbles"
    elif recipe == "smash":
        if variant == "tower":
            n = rng.randrange(14, 23)
            idea["title"] = f"Wrecking ball vs a {n}-layer tower"
            idea["hook"] = rng.choice([f"{n} LAYERS VS ONE BALL", "WAIT FOR IT…", "SLOW MOTION"])
        elif variant == "wall":
            n = rng.randrange(9, 14)
            idea["title"] = f"Wrecking ball vs a {pn.lower()} brick wall"
            idea["hook"] = rng.choice(["WAIT FOR IT…", "BRICK WALL VS WRECKING BALL", "SLOW MOTION"])
        else:
            n = rng.randrange(6, 9)
            idea["title"] = f"Wrecking ball vs a {n}-level pyramid"
            idea["hook"] = rng.choice(["WAIT FOR IT…", "PYRAMID VS WRECKING BALL", "SLOW MOTION"])
        idea.update(count=n, swing=rng.randrange(52, 72), est=11)
        idea["counter"] = None
    else:
        n = rng.randrange(40, 75, 5)
        idea.update(count=n, steps=rng.randrange(10, 15), every=rng.choice([4, 5, 6]), est=n * 5 / 30 + 6)
        things = "balls" if variant == "balls" else "toys"
        idea["title"] = rng.choice([f"{n} {pn.lower()} {things} vs the stairs", f"{n} {things} bouncing down stairs"])
        idea["hook"] = rng.choice(["SO SATISFYING", f"{n} {things.upper()} VS STAIRS", "LISTEN TO THIS"])
        idea["counter"] = None
    idea["est"] = round(min(55, max(10, idea["est"])))
    idea["id"] = f"{recipe}-{variant}-{palette}-{idea['seed']}"
    idea["label"] = RECIPES[recipe]["label"]
    return idea


def load_history(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"accepted": [], "rejected": []}


def ideas(history, count, only=None):
    """New ideas: every kind shows up, but kinds and colours you accept come up more and rejected ones less."""
    rng = random.Random()
    score = {r: 1.0 for r in RECIPES}
    pscore = {p: 1.0 for p in PALETTES}
    for d, w in (("accepted", 0.6), ("rejected", -0.25)):
        for it in history.get(d, [])[-60:]:
            if it.get("recipe") in score:
                score[it["recipe"]] = max(0.25, score[it["recipe"]] + w)
            if it.get("palette") in pscore:
                pscore[it["palette"]] = max(0.25, pscore[it["palette"]] + w * 0.6)
    recent = {(i.get("recipe"), i.get("variant"), i.get("palette")) for i in history.get("accepted", [])[-8:]}
    out, used = [], set()
    kinds = [only] if only in RECIPES else list(RECIPES)
    for i in range(count * 4):
        if len(out) >= count:
            break
        # first pass: one of each kind, then by score
        pool = [k for k in kinds if k not in {o["recipe"] for o in out}] or kinds
        r = rng.choices(pool, weights=[score[k] for k in pool])[0]
        pal = rng.choices(PALETTES, weights=[pscore[p] for p in PALETTES])[0]
        idea = new_idea(rng, r, None, pal)
        key = (idea["recipe"], idea["variant"], idea["palette"])
        if key in used or key in recent:
            continue
        used.add(key)
        out.append(idea)
    return out


def cmd_ideas(a):
    hist = load_history(a.history)
    emit("done", ideas=ideas(hist, a.count, a.only or None))


def cmd_record(a):
    hist = load_history(a.history)
    idea = json.loads(a.idea)
    hist.setdefault(a.decision, []).append({k: idea.get(k) for k in ("recipe", "variant", "palette", "title")})
    hist[a.decision] = hist[a.decision][-200:]
    os.makedirs(os.path.dirname(os.path.abspath(a.history)), exist_ok=True)
    with open(a.history, "w", encoding="utf-8") as f:
        json.dump(hist, f, indent=1)
    emit("done", ok=True)


# ================================================================= sound design

def _np():
    import numpy as np
    return np


def tone_bank(kind, rng, n=10):
    """Short one-shot hit sounds made with maths, a few variants per material."""
    np = _np()
    bank = []
    for i in range(n):
        if kind == "wood":       # domino / block clack: bright knock + short body
            L = int(SR * 0.09)
            t = np.arange(L) / SR
            f1 = rng.uniform(1700, 2600)
            f2 = rng.uniform(480, 760)
            body = 0.55 * np.sin(2 * np.pi * f2 * t) * np.exp(-t * 70)
            knock = np.sin(2 * np.pi * f1 * t + 0.6 * np.sin(2 * np.pi * f1 * 2.3 * t)) * np.exp(-t * 160)
            click = rng_noise(L, rng) * np.exp(-t * 900) * 0.5
            x = body + knock * 0.8 + click
        elif kind == "marble":   # glass marble clink: high, ringing, inharmonic
            L = int(SR * 0.22)
            t = np.arange(L) / SR
            base = rng.uniform(2600, 4200)
            x = sum(a * np.sin(2 * np.pi * base * r * t) * np.exp(-t * d)
                    for a, r, d in ((1.0, 1.0, 28), (0.5, 2.76, 42), (0.25, 5.4, 60)))
            x = x + rng_noise(L, rng) * np.exp(-t * 1500) * 0.35
        elif kind == "plastic":  # toy bounce: hollow tock
            L = int(SR * 0.12)
            t = np.arange(L) / SR
            f = rng.uniform(700, 1300)
            x = np.sin(2 * np.pi * f * t) * np.exp(-t * 55) + 0.4 * np.sin(2 * np.pi * f * 1.5 * t) * np.exp(-t * 80)
            x = x + rng_noise(L, rng) * np.exp(-t * 700) * 0.3
        elif kind == "stone":    # brick: duller, lower thud with grit
            L = int(SR * 0.14)
            t = np.arange(L) / SR
            f = rng.uniform(180, 320)
            x = np.sin(2 * np.pi * f * t) * np.exp(-t * 38) + lowpass(rng_noise(L, rng), 2400) * np.exp(-t * 60) * 1.2
        else:                    # heavy: the wrecking ball hit
            L = int(SR * 1.2)
            t = np.arange(L) / SR
            f = 52 * np.exp(-t * 1.2)
            x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 3.2) * 1.2
            x = x + lowpass(rng_noise(L, rng), 1800) * np.exp(-t * 7) * 0.9
        x = x.astype("float32")
        x /= (np.max(np.abs(x)) + 1e-9)
        fade = min(len(x), 240)
        x[-fade:] *= np.linspace(1, 0, fade)
        bank.append(x)
    return bank


def rng_noise(n, rng):
    np = _np()
    return np.random.default_rng(rng.randrange(1 << 30)).standard_normal(n).astype("float32")


def lowpass(x, hz):
    np = _np()
    a = 1 - math.exp(-2 * math.pi * hz / SR)
    try:
        from scipy.signal import lfilter
        return lfilter([a], [1, a - 1], x).astype("float32")
    except Exception:
        y = np.empty_like(x)
        acc = 0.0
        for i in range(len(x)):
            acc += a * (x[i] - acc)
            y[i] = acc
        return y


def build_sfx(impacts, seconds, path, seed=1):
    """Every impact from the simulation becomes a click / clack / clink at that moment, its loudness
    from how hard it hit, its stereo side from where it is on screen."""
    np = _np()
    rng = random.Random(seed)
    n = int(seconds * SR) + SR
    out = np.zeros((n, 2), dtype="float32")
    ev = impacts.get("events", [])
    if not ev:
        write_wav(path, out[: int(seconds * SR)])
        return path
    banks = {}
    by_kind = {}
    for e in ev:
        by_kind.setdefault(e["k"], []).append(e["s"])
    ref = {k: sorted(v)[int(len(v) * 0.85)] if v else 1.0 for k, v in by_kind.items()}
    # thin out dense moments: at most 6 hits per 25 ms, the strongest ones
    ev = sorted(ev, key=lambda e: (round(e["t"] / 0.025), -e["s"]))
    kept, last_bin, in_bin = [], None, 0
    for e in ev:
        b = round(e["t"] / 0.025)
        in_bin = in_bin + 1 if b == last_bin else 1
        last_bin = b
        if in_bin <= 6:
            kept.append(e)
    base_gain = {"wood": 0.55, "marble": 0.32, "plastic": 0.5, "stone": 0.6, "heavy": 1.0}
    for e in kept:
        k = e["k"]
        if k not in banks:
            banks[k] = tone_bank(k, rng)
        x = rng.choice(banks[k])
        g = base_gain.get(k, 0.5) * min(1.0, max(0.06, (e["s"] / max(ref.get(k, 1.0), 1e-6)) ** 0.75))
        if not e.get("on", True):
            g *= 0.35
        d = e.get("d", 6.0) or 6.0
        g *= max(0.45, min(1.25, 6.0 / max(d, 0.5)))
        pan = float(e.get("x", 0.0))
        lg, rg = math.cos((pan + 1) * math.pi / 4), math.sin((pan + 1) * math.pi / 4)
        i0 = int(e["t"] * SR)
        i1 = min(n, i0 + len(x))
        if i0 >= n:
            continue
        seg = x[: i1 - i0] * g
        out[i0:i1, 0] += seg * lg * 1.41
        out[i0:i1, 1] += seg * rg * 1.41
    out = out[: int(seconds * SR)]
    peak = float(np.max(np.abs(out))) or 1.0
    out = np.tanh(out / peak * 1.4) * 0.9   # soft limit: many hits at once stay smooth
    write_wav(path, out)
    return path


def write_wav(path, stereo):
    np = _np()
    data = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


def build_music(seconds, path, seed=1):
    """Calm generated music: soft pad chords and gentle plucks, so the clicks stay the star."""
    np = _np()
    rng = random.Random(seed)
    n = int(seconds * SR) + SR
    out = np.zeros(n, dtype="float32")
    keys = [57, 60, 62, 55, 53]   # A, C, D, G, F roots (MIDI)
    root = rng.choice(keys)
    progs = [[0, 9, 5, 7], [0, 5, 9, 7], [9, 5, 0, 7], [0, 7, 9, 5]]
    prog = rng.choice(progs)
    bpm = rng.choice([70, 76, 82, 90])
    beat = 60 / bpm
    bar = beat * 4

    def hz(m):
        return 440 * 2 ** ((m - 69) / 12)

    def chord(deg):
        third = 3 if deg in (9, 2, 4) else 4
        return [root + deg - 12, root + deg, root + deg + third, root + deg + 7, root + deg + 11]

    t_all = np.arange(n) / SR
    k = 0
    t = 0.0
    while t < seconds + bar:
        notes = chord(prog[k % len(prog)])
        i0, i1 = int(t * SR), min(n, int((t + bar * 1.15) * SR))
        if i0 >= n:
            break
        tt = t_all[i0:i1] - t
        env = np.minimum(1, tt / 0.9) * np.minimum(1, np.maximum(0, (bar * 1.15 - tt) / 0.7))
        pad = sum(np.sin(2 * np.pi * hz(m) * tt + 0.3 * np.sin(2 * np.pi * 0.2 * tt)) for m in notes[1:4])
        out[i0:i1] += (pad * env * 0.06).astype("float32")
        out[i0:i1] += (np.sin(2 * np.pi * hz(notes[0]) * tt) * env * 0.08).astype("float32")
        # plucks: a gentle arpeggio
        pent = [0, 2, 4, 7, 9]
        for b in range(8):
            if rng.random() < 0.72:
                st = t + b * beat / 2
                m = root + 12 + prog[k % len(prog)] + rng.choice(pent)
                j0, j1 = int(st * SR), min(n, int((st + 1.2) * SR))
                if j0 >= n:
                    continue
                pt = t_all[j0:j1] - st
                pl = (np.sin(2 * np.pi * hz(m) * pt) + 0.3 * np.sin(4 * np.pi * hz(m) * pt)) * np.exp(-pt * 4.5)
                out[j0:j1] += (pl * 0.05 * rng.uniform(0.6, 1.0)).astype("float32")
        t += bar
        k += 1
    out = lowpass(out, 5200)
    out = out[: int(seconds * SR)]
    fade = int(SR * 1.2)
    out[:fade] *= np.linspace(0, 1, fade)
    out[-fade:] *= np.linspace(1, 0, fade)
    out /= (np.max(np.abs(out)) + 1e-9)
    st = np.stack([out, np.roll(out, int(SR * 0.012))], axis=1) * 0.8
    write_wav(path, st)
    return path


def choose_music(assets_dir, recipe):
    folder = os.path.join(assets_dir or "", "music")
    if not assets_dir or not os.path.isdir(folder):
        return None
    files = [f for f in sorted(os.listdir(folder)) if f.lower().endswith((".mp3", ".wav", ".m4a", ".ogg", ".flac"))]
    calm = [f for f in files if any(w in f.lower() for w in ("calm", "chill", "lofi", "lo-fi", "relax", "ambient",
                                                               "satisf", "soft", "piano"))]
    pool = calm or []
    return os.path.join(folder, random.choice(pool)) if pool else None


# ================================================================= text on screen

def ass_file(path, idea, impacts, seconds, settings):
    font = settings.get("font") or "Arial Black"
    hl = hex_to_ass(settings.get("highlight") or "#FFE14D")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Hook,{font},86,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,1,0,1,7,3,8,80,80,250,1",
        f"Style: Count,{font},120,{hl},&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,8,3,2,80,80,260,1",
        f"Style: CountLabel,{font},50,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,3,0,1,5,2,2,80,80,210,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    def ts(t):
        t = max(0.0, t)
        return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"

    mode = settings.get("physicsText", "start")
    hook = (idea.get("hook") or "").strip()
    if hook and mode != "off":
        end = seconds if mode == "always" else min(seconds, 3.2)
        fade = r"{\fad(250,400)}" if mode != "always" else r"{\fad(250,0)}"
        lines.append(f"Dialogue: 0,{ts(0.15)},{ts(end)},Hook,,0,0,0,,{fade}{hook}")
    counts = impacts.get("counter") or []
    label = idea.get("counter")
    if label and counts and settings.get("physicsCounter", True):
        times = sorted(c / FPS for c in counts)
        for i, t in enumerate(times):
            t2 = times[i + 1] if i + 1 < len(times) else seconds
            if t2 - t < 0.001:
                continue
            pop = r"{\t(0,90,\fscx112\fscy112)\t(90,200,\fscx100\fscy100)}" if i % 1 == 0 else ""
            lines.append(f"Dialogue: 1,{ts(t)},{ts(t2)},Count,,0,0,0,,{pop}{i + 1}")
        lines.append(f"Dialogue: 1,{ts(times[0])},{ts(seconds)},CountLabel,,0,0,0,,{label.upper()}")
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines) + "\n")
    return path


# ================================================================= video

def compose(work, frames_dir, sfx, music, ass, seconds, out_path, settings):
    ffmpeg = get_ffmpeg()
    pattern = os.path.join(frames_dir, frame_pattern(frames_dir))
    vf = [f"scale={W}:{H}:flags=lanczos", "vignette=angle=PI/6"]
    if settings.get("physicsProgress", False):
        vf.append(f"drawbox=x=0:y=0:w='iw*t/{seconds:.3f}':h=10:color=0xFFFFFF@0.85:t=fill")
    post = [f"subtitles={os.path.basename(ass)}"] if ass else []
    ff = first_frame(frames_dir) if settings.get("physicsLoop", True) else None
    cmd = [ffmpeg, "-hide_banner", "-y", "-framerate", str(FPS), "-i", pattern, "-i", sfx]
    if ff:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", ff]
        graph = (f"[0:v]{','.join(vf + post) or 'null'}[vb];"
                 f"[2:v]scale={W}:{H},format=rgba,fade=t=in:st={seconds - 0.6:.2f}:d=0.6:alpha=1[ffa];"
                 f"[vb][ffa]overlay=enable='gte(t,{seconds - 0.6:.2f})',format=yuv420p[v];")
        a_next = 3
    else:
        graph = f"[0:v]{','.join(vf + post + ['format=yuv420p'])}[v];"
        a_next = 2
    sfx_vol = float(settings.get("physicsSfxVolume", 1.0))
    graph += f"[1:a]aresample=48000,volume={sfx_vol}[fx];"
    mixes = ["[fx]"]
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
        vol = float(settings.get("physicsMusicVolume", 0.28))
        graph += (f"[{a_next}:a]aresample=48000,volume={vol},afade=t=in:d=1,"
                  f"afade=t=out:st={max(0.0, seconds - 1.2):.2f}:d=1.2[m];")
        mixes.append("[m]")
    graph += (f"{''.join(mixes)}amix=inputs={len(mixes)}:duration=first:dropout_transition=0:normalize=0,"
              f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    cmd += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-t", f"{seconds:.3f}", "-r", str(FPS),
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", os.path.abspath(out_path)]
    err_path = os.path.join(work, "ffmpeg_errors.txt")
    import re
    with open(err_path, "w", encoding="utf-8", errors="replace") as err:
        p = subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE, stderr=err, text=True,
                             encoding="utf-8", errors="replace")
        for line in p.stdout:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
            if m:
                progress("finish", int(m.group(1)) / 1e6 / seconds * 100, "Adding the sounds and music")
        code = p.wait()
    if code != 0:
        with open(err_path, encoding="utf-8", errors="replace") as f:
            raise RuntimeError("FFmpeg couldn't finish the video.\n" + f.read()[-1500:])


def upload_text(idea, seconds):
    tags = {"dominoes": "#dominoes #dominoeffect", "plinko": "#plinko #bellcurve", "pour": "#marbles #asmr",
            "smash": "#slowmotion #destruction", "stairs": "#bouncing #asmr"}.get(idea["recipe"], "")
    return (f"TITLE\n{idea['title']} #satisfying #shorts\n\n"
            f"DESCRIPTION\n{idea['title']}. Every bit of it is a real physics simulation, made in Blender, "
            f"and every sound comes from something actually hitting.\nTurn the sound on 🔊\n\n"
            f"#satisfying #oddlysatisfying #physics #3d #blender {tags}\n\n"
            f"Length: {seconds:.0f} s\n")


def make_plan(idea, settings, work):
    plan = dict(idea)
    plan["max_seconds"] = float(settings.get("physicsMaxSeconds", 55))
    if settings.get("physicsTestPercent"):          # developer/testing: tiny fast renders
        plan["resolution_percent"] = int(settings["physicsTestPercent"])
    if settings.get("physicsTestSamples"):
        plan["samples_override"] = int(settings["physicsTestSamples"])
    path = os.path.join(work, "plan.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=1)
    return path


def cmd_make(a):
    settings = json.loads(a.settings or "{}")
    idea = json.loads(open(a.idea_file, encoding="utf-8").read()) if a.idea_file else json.loads(a.idea)
    os.makedirs(a.work_dir, exist_ok=True)
    plan = make_plan(idea, settings, a.work_dir)
    if a.mode == "preview":
        out = os.path.join(a.work_dir, "stills")
        shutil.rmtree(out, ignore_errors=True)
        progress("blender", None, "Simulating and building the scene")
        res = run_blender(a.blender, plan, out, "preview", a.assets_dir, script=BLENDER_SCRIPT)
        emit("done", preview=True, stills=res.get("stills", []), title=idea["title"],
             seconds=res.get("seconds"))
        return
    frames_dir = os.path.join(a.work_dir, "frames")
    shutil.rmtree(frames_dir, ignore_errors=True)
    progress("blender", None, "Simulating the physics")
    est_frames = int(float(idea.get("est", 30)) * FPS)
    run_blender(a.blender, plan, frames_dir, "draft" if a.mode == "draft" else "final", a.assets_dir,
                frames=est_frames, script=BLENDER_SCRIPT)
    with open(os.path.join(a.work_dir, "impacts.json"), encoding="utf-8") as f:
        impacts = json.load(f)
    seconds = impacts["frames"] / FPS
    progress("finish", 2, "Making the sounds from the collisions")
    sfx = build_sfx(impacts, seconds, os.path.join(a.work_dir, "sfx.wav"), idea.get("seed", 1))
    music = None
    mm = settings.get("physicsMusic", "auto")
    if mm != "off":
        music = None if mm == "generated" else choose_music(a.assets_dir, idea["recipe"])
        if music is None:
            music = build_music(seconds, os.path.join(a.work_dir, "music.wav"), idea.get("seed", 1))
    ass = ass_file(os.path.join(a.work_dir, "text.ass"), idea, impacts, seconds, settings)
    folder = os.path.join(a.out_dir, "Satisfying Physics")
    os.makedirs(folder, exist_ok=True)
    base = f"{dt.date.today().isoformat()}_{safe_name(idea['title'])}"
    out_path = unique_path(folder, base, ".mp4")
    compose(a.work_dir, frames_dir, sfx, music, ass, seconds, out_path, settings)
    info = os.path.splitext(out_path)[0] + "_upload_info.txt"
    with open(info, "w", encoding="utf-8") as f:
        f.write(upload_text(idea, seconds))
    if not settings.get("keepWorkFiles"):
        shutil.rmtree(a.work_dir, ignore_errors=True)
    emit("done", file=out_path, files=[out_path], folder=folder, count=1, title=idea["title"],
         seconds=round(seconds, 1))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("ideas")
    s.add_argument("--history", required=True)
    s.add_argument("--count", type=int, default=6)
    s.add_argument("--only", default="")
    s = sub.add_parser("record")
    s.add_argument("--history", required=True)
    s.add_argument("--idea", required=True)
    s.add_argument("--decision", choices=["accepted", "rejected"], required=True)
    s = sub.add_parser("make")
    s.add_argument("--idea", default="")
    s.add_argument("--idea-file", default="")
    s.add_argument("--work-dir", required=True)
    s.add_argument("--out-dir", required=True)
    s.add_argument("--assets-dir", default="")
    s.add_argument("--blender", default="")
    s.add_argument("--settings", default="{}")
    s.add_argument("--mode", choices=["preview", "draft", "final"], default="final")
    a = ap.parse_args()
    handlers = {"ideas": cmd_ideas, "record": cmd_record, "make": cmd_make}
    try:
        handlers[a.command](a)
    except SystemExit:
        raise
    except Exception as e:
        log(traceback.format_exc())
        emit("error", message=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
