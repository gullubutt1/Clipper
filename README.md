# Reel Studio

Paste links to your reels, press **Make reels**, and get upload-ready vertical videos with word-by-word captions, saved straight into a folder.

## What v1 does

For each link (Instagram, YouTube Shorts, TikTok, Facebook):

1. Downloads the reel
2. Transcribes it on your PC (Whisper), with exact word timings
3. Burns in animated captions, with the spoken word highlighted
4. Renders a 1080×1920 H.264 MP4 (landscape videos get a blurred background fill)
5. Saves it to your reels folder, plus a `.txt` with the transcript

**Long videos are cut into clips.** If a video is longer than your clip length, Reel Studio listens to the whole thing and picks the strongest moments (default: 10 clips of 30–60 seconds). Each clip starts and ends on a full sentence, favouring lines that open with a hook (a question, a number, "why", "mistake", "secret" and so on) and skipping dead air. The clips go into their own folder, `clip_01.mp4 … clip_10.mp4`, with a `clips.txt` listing where each one came from and what's said in it.

Everything runs locally and is free: no API keys and no accounts.

## First launch

The app installs its own engine the first time it opens (Python, the downloader, speech recognition, FFmpeg and the caption model). It takes a few minutes and needs about 1.5 GB of disk space. Nothing else needs installing, and you never open a terminal.

## Getting the installer (no terminal needed)

1. Create a new repository on GitHub, for example `reel-studio`.
2. Open the unzipped `reel-studio` folder, select **everything inside it**, including the hidden `.github` folder, and drag it onto the repo page (**Add file → Upload files**). Commit.
   - On Windows, turn on *View → Show → Hidden items* in File Explorer so you can see `.github`.
3. Go to **Actions → Build installers → Run workflow**. After about 10 minutes, open the finished run and download **ReelStudio-Windows** (or the Mac or Linux build).
4. To share a version publicly, go to **Releases → Draft a new release**, create a tag like `v0.1.0` and press **Publish**. The installers attach to the release automatically.

> Windows shows an "unknown publisher" SmartScreen warning because the app isn't code-signed yet. Click **More info → Run anyway**. On a Mac, right-click the app → **Open** the first time.

## Settings

| Setting | What it does |
|---|---|
| When a video is long | Cut into short clips (default) or keep it as one video |
| Clips per video | How many clips to cut from each long video (1–30) |
| Clip length | 15–30s, 30–60s (default) or 45–90s |
| Words on screen | 1 = punchy single words, 3 = default |
| Highlight colour | Colour of the word being spoken |
| Spoken language | Auto-detect, or force English, Urdu, Hindi or Punjabi. Urdu and Hindi switch to a font that has those letters |
| Caption accuracy | base = fast, small = balanced, medium = best but slower (it downloads on first use) |
| Use login from | Uses your browser's login for reels that need you signed in (mainly Instagram). Firefox is the most reliable |

## Project layout

```
engine/engine.py         Python engine: download → transcribe → captions → render
src/main.js              Desktop shell, first-run installer, job queue
src/preload.js           Safe bridge between the window and the shell
src/renderer/            The UI (HTML/CSS/JS)
.github/workflows/       Builds Windows/Mac/Linux installers in the cloud
```

## Roadmap

- **v2:** cut silences and "umm"s automatically; add a hook headline in the first 2 seconds
- **v3:** punch-in zooms, background music under the voice, auto title/description/hashtags file
