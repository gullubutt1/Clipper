"""
Reel Studio engine (v1)

Commands:
  selfcheck  - fetch FFmpeg, verify caption support, pre-download the speech model
  process    - link -> download -> transcribe -> captions -> 1080x1920 MP4 in the output folder

Every progress message is printed to stdout as one JSON object per line, so the
desktop app can show it. Anything else (warnings, logs) goes to stderr.
"""

import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import traceback

W, H = 1080, 1920
FPS = 30


# ----------------------------------------------------------------- messaging

def emit(kind, **data):
    data["type"] = kind
    sys.stdout.write(json.dumps(data, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def progress(step, pct=None, message=""):
    emit("progress", step=step, pct=None if pct is None else round(max(0, min(100, pct)), 1), message=message)


def log(msg):
    sys.stderr.write(str(msg) + "\n")
    sys.stderr.flush()


# ----------------------------------------------------------------- ffmpeg

def get_ffmpeg():
    """Return the path to an ffmpeg binary, downloading it on first use."""
    try:
        from static_ffmpeg import run as sf_run
        ffmpeg, _ffprobe = sf_run.get_or_fetch_platform_executables_else_raise()
        if ffmpeg and os.path.exists(ffmpeg):
            return ffmpeg
    except Exception as e:  # fall back to PATH
        log(f"static_ffmpeg lookup failed: {e}")
    try:
        import static_ffmpeg
        static_ffmpeg.add_paths()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("FFmpeg could not be found or downloaded.")
    return found


def ffmpeg_has_captions(ffmpeg):
    out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    return re.search(r"\bsubtitles\b", out) is not None


def probe(ffmpeg, path):
    """Duration (s), width, height of a video, read from `ffmpeg -i` output."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    text = r.stderr
    duration = 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    width = height = 0
    for line in text.splitlines():
        if "Video:" in line:
            m = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if m:
                width, height = int(m.group(1)), int(m.group(2))
                break
    rot = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", text)
    if rot and abs(abs(float(rot.group(1))) - 90) < 1:
        width, height = height, width
    has_audio = "Audio:" in text
    return duration, width, height, has_audio


# ----------------------------------------------------------------- captions

def hex_to_ass(hex_color, default="&H004DE1FF&"):
    """'#FFE14D' -> '&H004DE1FF&' (ASS uses BGR)."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", (hex_color or "").strip())
    if not m:
        return default
    rgb = m.group(1)
    r, g, b = rgb[0:2], rgb[2:4], rgb[4:6]
    return f"&H00{b}{g}{r}&".upper()


def ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def clean_word(text, uppercase):
    t = text.strip().replace("\\", "").replace("{", "(").replace("}", ")")
    return t.upper() if uppercase else t


def font_for_language(lang, chosen):
    """Arial Black has no Urdu/Hindi letters, so pick a system font that does."""
    win = sys.platform.startswith("win")
    mac = sys.platform == "darwin"
    if lang in ("ur", "ar", "fa", "ps", "sd"):
        return "Segoe UI" if win else ("Geeza Pro" if mac else "Noto Sans Arabic")
    if lang in ("hi", "mr", "ne"):
        return "Nirmala UI" if win else ("Kohinoor Devanagari" if mac else "Noto Sans Devanagari")
    if lang == "pa":
        return "Nirmala UI" if win else ("Gurmukhi MN" if mac else "Noto Sans Gurmukhi")
    return chosen


def chunk_words(words, per_line):
    """Group words into short caption lines; break on pauses and sentence ends."""
    chunks, cur = [], []
    for w in words:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            ends_sentence = cur[-1]["text"].endswith((".", "?", "!", "۔", "؟"))
            if len(cur) >= per_line or gap > 0.5 or ends_sentence:
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words, settings):
    per_line = max(1, min(5, int(settings.get("wordsPerLine", 3))))
    uppercase = bool(settings.get("uppercase", True))
    highlight = hex_to_ass(settings.get("highlight", "#FFE14D"))
    font = (settings.get("font") or "Arial Black").replace(",", " ")
    size = int(settings.get("fontSize", 86))
    margin_v = int(settings.get("marginV", 560))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,70,70,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    words = [dict(w, text=clean_word(w["text"], uppercase)) for w in words if w["text"].strip()]
    chunks = chunk_words(words, per_line)
    for ci, chunk in enumerate(chunks):
        next_start = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else None
        for i, w in enumerate(chunk):
            start = w["start"]
            if i + 1 < len(chunk):
                end = chunk[i + 1]["start"]
            else:
                end = w["end"] + 0.35
                if next_start is not None:
                    end = min(end, next_start)
            if end - start < 0.05:
                end = start + 0.05
            parts = []
            for j, other in enumerate(chunk):
                if j == i:
                    parts.append(f"{{\\c{highlight}\\fscx112\\fscy112}}{other['text']}{{\\r}}")
                else:
                    parts.append(other["text"])
            lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Caption,,0,0,0,,{' '.join(parts)}")
    return header + "\n".join(lines) + "\n"


# ----------------------------------------------------------------- steps

def download(url, work_dir, ffmpeg, cookies_browser):
    import yt_dlp

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = (done / total * 100) if total else None
            progress("download", pct, "Downloading reel")

    opts = {
        "outtmpl": os.path.join(work_dir, "source.%(ext)s"),
        "format": "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b",
        "merge_output_format": "mp4",
        "ffmpeg_location": ffmpeg,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [hook],
    }
    if cookies_browser and cookies_browser != "none":
        opts["cookiesfrombrowser"] = (cookies_browser,)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    files = [f for f in glob.glob(os.path.join(work_dir, "source.*"))
             if not f.endswith((".part", ".ytdl"))
             and not re.match(r"source\.f\d+", os.path.basename(f))]
    if not files:
        files = [f for f in glob.glob(os.path.join(work_dir, "source*")) if not f.endswith(".part")]
    if not files:
        raise RuntimeError("The video downloaded but its file could not be found.")
    title = (info or {}).get("title") or "reel"
    return max(files, key=os.path.getsize), title


def load_model(model_name, models_dir):
    from faster_whisper import WhisperModel
    return WhisperModel(model_name, device="cpu", compute_type="int8", download_root=models_dir)


def transcribe(video, model_name, models_dir, language):
    progress("transcribe", None, f"Loading speech model ({model_name})")
    model = load_model(model_name, models_dir)
    lang = None if language in (None, "", "auto") else language
    segments, info = model.transcribe(video, word_timestamps=True, language=lang, vad_filter=True)
    total = info.duration or 0
    words, text_lines = [], []
    for seg in segments:
        text_lines.append(seg.text.strip())
        for w in (seg.words or []):
            words.append({"start": float(w.start), "end": float(w.end), "text": w.word})
        if total:
            progress("transcribe", seg.end / total * 100, "Writing captions")
    return words, "\n".join(text_lines), info.language


def render(ffmpeg, src, work_dir, out_path, has_captions):
    duration, w, h, has_audio = probe(ffmpeg, src)
    vertical = (w and h and w / h <= 0.65)
    subs = ",subtitles=captions.ass" if has_captions else ""

    if vertical or not (w and h):
        graph = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H},setsar=1{subs}[v]")
    else:
        # Landscape or square: sharp video in the middle, blurred copy filling the background.
        graph = (f"[0:v]split=2[a][b];"
                 f"[a]scale={W//4}:{H//4}:force_original_aspect_ratio=increase,crop={W//4}:{H//4},"
                 f"boxblur=10:2,scale={W}:{H}[bg];"
                 f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1{subs}[v]")

    cmd = [ffmpeg, "-hide_banner", "-y", "-i", os.path.abspath(src),
           "-filter_complex", graph, "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "19",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", os.path.abspath(out_path)]

    err_path = os.path.join(work_dir, "ffmpeg_errors.txt")
    with open(err_path, "w", encoding="utf-8", errors="replace") as err:
        # cwd=work_dir so the captions file can be named without a full path
        # (Windows drive letters break FFmpeg's subtitles filter).
        p = subprocess.Popen(cmd, cwd=work_dir, stdout=subprocess.PIPE, stderr=err,
                             text=True, encoding="utf-8", errors="replace")
        for line in p.stdout:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
            if m and duration:
                progress("render", int(m.group(1)) / 1e6 / duration * 100, "Rendering MP4")
        code = p.wait()
    if code != 0:
        with open(err_path, encoding="utf-8", errors="replace") as f:
            tail = f.read()[-1500:]
        raise RuntimeError("FFmpeg could not render the video.\n" + tail)


def safe_name(text, limit=50):
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    text = re.sub(r"[\s_]+", " ", text).strip()
    return (text[:limit].strip() or "reel").replace(" ", "_")


def unique_path(folder, base, ext):
    path = os.path.join(folder, base + ext)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base}_{n}{ext}")
        n += 1
    return path


# ----------------------------------------------------------------- commands

def cmd_selfcheck(args):
    progress("ffmpeg", None, "Downloading FFmpeg (first time only)")
    ffmpeg = get_ffmpeg()
    if not ffmpeg_has_captions(ffmpeg):
        raise RuntimeError("This FFmpeg build cannot draw captions (no libass).")
    progress("ffmpeg", 100, "FFmpeg ready")
    progress("model", None, f"Downloading speech model '{args.model}' (first time only)")
    load_model(args.model, args.models_dir)
    progress("model", 100, "Speech model ready")
    emit("done", message="Engine ready")


def cmd_process(args):
    settings = json.loads(args.settings or "{}")
    os.makedirs(args.work_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)

    progress("download", None, "Preparing")
    ffmpeg = get_ffmpeg()

    try:
        src, title = download(args.url, args.work_dir, ffmpeg, settings.get("cookiesBrowser", "none"))
    except Exception as e:
        msg = str(e)
        if re.search(r"login|log in|cookies|private|rate.?limit", msg, re.I):
            msg += ("\n\nTip: this site may need you to be logged in. In Settings, set "
                    "'Use login from' to the browser where you're signed in (Firefox works best).")
        raise RuntimeError(msg)
    progress("download", 100, "Downloaded")

    words, transcript, lang = [], "", None
    if settings.get("captions", True):
        words, transcript, lang = transcribe(src, settings.get("model", "small"), args.models_dir,
                                             settings.get("language", "auto"))
        cap_settings = dict(settings)
        cap_settings["font"] = font_for_language(lang, settings.get("font") or "Arial Black")
        with open(os.path.join(args.work_dir, "captions.ass"), "w", encoding="utf-8") as f:
            f.write(build_ass(words, cap_settings))
    progress("transcribe", 100, f"Captions ready ({len(words)} words)")

    base = f"{dt.date.today().isoformat()}_{safe_name(title)}"
    out_path = unique_path(args.out_dir, base, ".mp4")
    render(ffmpeg, src, args.work_dir, out_path, has_captions=bool(words))
    progress("render", 100, "Rendered")

    if transcript:
        with open(os.path.splitext(out_path)[0] + ".txt", "w", encoding="utf-8") as f:
            f.write(f"Source: {args.url}\nTitle: {title}\nLanguage: {lang}\n\nTranscript:\n{transcript}\n")

    if not settings.get("keepWorkFiles"):
        shutil.rmtree(args.work_dir, ignore_errors=True)
    emit("done", file=out_path, title=title)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("selfcheck")
    s.add_argument("--model", default="small")
    s.add_argument("--models-dir", required=True)

    p = sub.add_parser("process")
    p.add_argument("--url", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--work-dir", required=True)
    p.add_argument("--models-dir", required=True)
    p.add_argument("--settings", default="{}")

    b = sub.add_parser("captions-test")  # developer helper: words JSON -> ASS file
    b.add_argument("--words", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--settings", default="{}")

    args = parser.parse_args()
    try:
        if args.command == "selfcheck":
            cmd_selfcheck(args)
        elif args.command == "process":
            cmd_process(args)
        elif args.command == "captions-test":
            with open(args.words, encoding="utf-8") as f:
                words = json.load(f)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(build_ass(words, json.loads(args.settings)))
            emit("done", file=args.out)
    except Exception as e:
        log(traceback.format_exc())
        emit("error", message=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
