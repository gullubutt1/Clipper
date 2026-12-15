# Reel Studio

Paste links to your reels, press **Make reels**, and get upload-ready vertical videos with word-by-word captions, saved straight into a folder.

## What v1 does

For each link (Instagram, YouTube Shorts, TikTok, Facebook):

1. Downloads the reel
2. Transcribes it on your PC (Whisper), with exact word timings
3. Burns in animated captions, with the spoken word highlighted
4. Renders a 1080×1920 H.264 MP4 (landscape videos get a blurred background fill)
5. Saves it to your reels folder, plus a `.txt` with the transcript

**Long videos are cut into clips that make sense on their own.** Reel Studio splits the transcript into real sentences, works out where each story or topic starts and ends (using pauses and a small local AI model that understands meaning), and only keeps clips that:
- start where a story starts, not on "and…", "so…", "this means…" or an unexplained "he/she/it"
- end on a finished sentence, never mid-thought
- never mix two different stories

A clip that covers a whole story from start to payoff scores highest. If fewer clips than you asked for pass these checks, you get fewer clips rather than broken ones, and `clips.txt` tells you so.

**Check with Claude (free).** Set *Who picks the clips* to *Check with Claude*. After transcribing, the job shows a review card: copy the prompt (it has the numbered transcript), paste it into Claude, then paste Claude's reply back and press **Make clips**. Claude picks the moments and writes a title idea and on-screen hook for each one, which go into `clips.txt`. You can also skip and use the automatic picks.

Everything runs locally and is free: no API keys and no accounts.

## 3D Stories (new)

Original 3D crime-mystery Shorts made in Blender, so there's no one else's footage in them. Open the **3D Stories** tab:

1. **Generate ideas.** Copy the prompt into Claude and paste the reply back. You get 5 crime mysteries, each with a hook, suspects and a hidden twist. **Accept** one, or **Reject** them all and generate again; rejected ideas aren't suggested again.
2. **Script.** The script prompt is copied for you. Paste Claude's reply and press **Check script**. You'll see every shot, its narration, the estimated length, and which of your own models will be used.
3. **Preview shots** renders one still per shot in a minute or two, so you can check the framing. **Make video** renders the whole Short.

What the app does for each video:
- **Voice:** a natural narrator voice made on your PC (Kokoro, free, no account). Choose the voice and speed in settings.
- **3D:** Blender builds minimalist sets (apartment, office, museum, alley, study, vault, kitchen) with faceless mannequin characters and clue props, then animates the cameras and renders with EEVEE. Clues and the culprit glow with a red outline at the reveal, flashbacks turn black-and-white, and "alarm" scenes pulse red.
- **Finish:** word-by-word captions (your caption settings), big on-screen text like "2:14 AM", background music from your folder (ducked under the voice), film grain and vignette.
- **Saved to** `<your reels folder>/3D Stories/<date>_<title>/`: the MP4, `upload_info.txt` (YouTube title, description, hashtags, the twist) and `script.json`.

**The look (v0.5).** Every story now gets:
- **Real textures and lighting:** free CC0 wood, marble, plaster, brick, concrete and asphalt textures plus an HDRI from [Poly Haven](https://polyhaven.com), downloaded automatically and cached. Each story picks different ones, so videos don't all look the same.
- **Atmosphere:** volumetric fog with light beams, glow on lamps, screens, the alarm and clue outlines, and motion blur.
- **Camera feel:** an ease-out push on every shot, subtle handheld drift, rack focus on close-ups, and faster cutting (a new shot every 2–3 seconds).
- **Colour grade:** a gentle filmic curve with a grade for each mood (cold blue for night, warm and desaturated for noir, red for alarm).

Every effect can be switched off in 3D Stories settings.

**Your own sets (BlenderKit and so on).** Press **Make set templates**. Blender writes one starter `.blend` per set type into `sets/_templates`. Open one, dress it with BlenderKit furniture and materials, and keep the named empties: `place_left`/`place_center`/… are where characters stand, `slot_table`/`slot_wall`/`slot_shelf` are where clue props go, plus `chair`, `lamp` and `door`. Save it as `sets/office.blend` (or `museum.blend` and so on) in your assets folder. From then on, every story set in an office uses your set, with your lights. Optionally, put a `materials.blend` in the assets folder with materials named `floor_*`, `wall_*`, `wood_*` or `metal_*`, and they replace the downloaded textures on the built-in sets.

**Edit in Blender before rendering.** After **Check script**, press **Make Blender project**. The app records the voiceover, times every shot, writes the captions and saves the whole scene as a `.blend` file in `3D Stories/<date>_<title>/project/`, with textures packed and the narration on Blender's timeline so you can hear it while you work. Press **Open in Blender**, change any materials, textures, lights, models or camera details, save, and close Blender. Then press **Render final video**. The app renders your edited file and adds the voice, captions, title text, music and colour grade. For projects made in an earlier session, use **Render a saved project…** in settings and pick the story's folder.
Change what you like, but keep the frame count: the app always renders frames 1 to the end at 30 fps so the picture stays in sync with the voice.

**Real characters (Mixamo).** In place of mannequins, put rigged characters from [mixamo.com](https://www.mixamo.com) in `characters/` (FBX Binary, T-pose, with skin). Name each file so it says who it can play: `man` or `woman`, and optionally `old`/`young` and a role (`Detective_Woman.fbx`, `OldMan_Butler.fbx`, `police_man.fbx`). The script prompt lists your models, Claude picks one for each character (`"model"` in the script), and the app checks it: a woman's part is never played by a man's model or the other way round, and one model never plays two people. When there's no fitting model left, that person becomes a mannequin and the script check tells you which model to add. A file named exactly like a character id (`hale.fbx`) is always used for that character.

**Mixamo inside the app.** In 3D Stories, press **Connect Mixamo** and sign in with your free Adobe account in the window that opens (Reel Studio never sees your password, and the sign-in is remembered). Then:
- **Get the starter set** downloads one animation for every action the tool knows (21), skipping the ones you already have.
- **Search** finds any Mixamo animation; set **Use for** to the action it should play and press **Add**.
- When a checked script needs animations you don't have, **Get these animations from Mixamo** fetches just those.

Everything is saved into `animations/` already set up for the tool (without skin, 30 fps, In Place where Mixamo offers it), made for the character you last picked on Mixamo (Y Bot is a good choice). Mixamo has no official API: this uses the same private API as the website, so if Adobe changes the site, this panel may stop working until it's updated; downloading by hand always works.

Put animations downloaded on Y Bot in `animations/` (FBX Binary, without skin, 30 fps; tick In Place for walking and running). Mixamo's own file names work as they are: Standing Idle, Walking, Running, Sneak Walk, Talking, Pointing, Sitting Idle, Drinking, Dying, Nervous Look Around, Looking Around, Surrender, Opening, Knocking, Picking Up, Talking On Phone, Typing, Crying, Angry, Thinking. Each action uses the closest animation you have (a phone call falls back to talking, sneaking to walking), and a character only sits where the set has a chair or sofa. When the script says "someone idle" but the narration says what they do ("Mrs. Hale locked her door", "Danny crept in"), the app gives that person the matching action. The script check lists the animations that would make a story look better. Without a standing-idle animation, the app keeps using mannequins.

**Pacing and sound (v0.6).** Long lines are split into several 2–3 second shots with different cameras, and the first shot is a close-up hook. Every video gets generated sound effects (whooshes on cuts, a camera click on clues, a heartbeat and riser before the reveal, and a bass hit on it), loudness matched to YouTube (−14 LUFS), and a reveal with a white flash, red tint and the culprit's name. Clue close-ups show numbered evidence markers. Interiors have a ceiling, and the cameras are framed for vertical video.

**Story accuracy and clarity (v0.7).**
- **Set features.** The camera can focus on parts of the set, not only props: `door`, `window`, `sofa`, `table`, `lamp`, `desk`, `bookshelf`, `fireplace` and more. Doors are hinged, and the actions `open_door`, `lock_door` and `knock` send a character to the door, which swings open or shut on screen.
- **Different angles.** Each time a subject comes back, it's filmed from a different side, angle, height and lens. The camera is steady by default; "Slight camera drift" is optional.
- **Highlights where they belong.** A clue glows only while the camera is on it (or in the flashback), and the culprit only in the reveal. Real characters get a red rim light instead of an outline, so faces stay clean.
- **On-screen labels.** The first close-up of a clue, a part of the set or a person gets a tag that points at it ("SPARE KEY", "MRS. HALE"). Props take their label from the script.
- **Camera moves.** Every shot gets a smooth, eased move that suits it: push in, pull out, orbit, pan, tilt (from the feet up), crane up or down, sideways slide, overhead rotation, or follow (tracking someone who walks in). Consecutive shots never repeat a move, moves shrink for close-ups so the subject stays in frame, and the shot before the reveal ends on a whip-pan. Claude can choose a `move` per shot; otherwise the app picks one. "Camera movement" in settings can be Calm, Normal or Dynamic.
- **Readable reveal.** The culprit's name wraps and resizes to always fit the screen.

**More story tools (v0.8).**
- **More sets:** hallway (doors 4A and 4B), bedroom, hotel room, street with a parked car, stairwell, and the building outside at night, on top of the original seven.
- **Weather and the outside world:** apartments, bedrooms, hotels, studies and kitchens have a window onto a night skyline. A location can be `rain` (streaks on the window or across the street, plus rain sound) or `storm` (also lightning flashes timed with thunder).
- **Dramatic lights:** per shot, `"lights": "flicker"` makes the lights stutter, and `"blackout"` cuts the power a third of the way in (lamps, ceiling panel and sconces). `"police": true` flashes red and blue light through the window.
- **Transitions:** dip through black when the story changes place, an RGB-split glitch for time jumps, zoom-throughs, and full-screen time cards such as "NEXT MORNING" (`"card"`). The script can choose a transition per shot.
- **Character voices:** a shot's `"lines"` are spoken by that character in their own voice (matched to man/woman and young/old, never the narrator's), the character talks on screen, and their name appears above the caption.
- **Generated suspense music:** a drone, a ticking pulse that speeds up toward the reveal, and a dark chord after it. It's used when your music folder is empty, or always if you choose.
- **Smart captions:** clue words in orange and names in yellow, and captions move to the top when the subject is low in the frame.
- **Progress bar and loop:** a thin red bar fills across the top, and the last half-second fades into the first frame so replays feel continuous. The prompt asks Claude to make the last line lead back into the first.
- **Batch mode:** tick "Pick for batch" on several ideas, get all their scripts from Claude in one paste, then use "Make all videos". The queue renders them one after another, and the computer is kept awake while it does.
- **Name tags on people** are off by default; the script can ask for one with `"tag": true`, or you can switch them on in settings.

**You need:** Blender 4.2 or newer (5.x recommended) installed normally. The app finds it in `C:\Program Files\Blender Foundation`, or you can choose `blender.exe` yourself. An NVIDIA GPU makes rendering much faster.

**Your own models and music (optional).** Press **Open** next to *Your 3D models and music*:
- `characters/guard.glb`: replaces the mannequin for the character with id `guard` (`.glb`, `.gltf`, `.fbx`, `.obj` or `.blend`; Mixamo FBX animations play automatically)
- `props/keycard.glb`: replaces a prop, named by its id or type
- `music/dark_mystery.mp3`: background music; put a mood word in the file name (mystery, tense, dark, noir)

Only use models and music you're allowed to use, for example CC0 assets from Poly Haven, or your own.

**Keep it original.** YouTube doesn't monetise mass-produced, template-looking videos. Reject weak ideas, vary sets and characters, and don't post too many a day.

## Satisfying physics (new in v0.9)

Original "oddly satisfying" Shorts with no characters and no writing: Blender simulates real physics, and the sound is made from the simulation itself.

- **Five kinds**, each with variations:
  - **Domino runs** in a spiral, snake, heart or wave. The camera follows the falling front, then rises to show the whole pattern from above.
  - **Plinko board:** balls drop through rows of pegs and stack into a bell curve.
  - **Marble pour:** hundreds of marbles stream into a bowl or a glass.
  - **Wrecking ball** vs a block tower, a brick wall or a pyramid, with slow motion at the impact.
  - **Down the stairs:** balls or toys bounce down a staircase.
- **Colour themes:** pastel, rainbow, ocean, sunset, mint, black and white, gold and neon, on a clean studio backdrop.
- **Sound from the physics:** every collision is found in the simulation and becomes a click, clack or clink at that exact moment. Its loudness comes from how hard it hit, and its stereo side from where it is on screen. Dominoes clack like wood, marbles clink like glass and bricks thud.
- **Music:** calm music from your assets' `music/` folder (tracks with calm, chill, lofi, relax, ambient or piano in the name), otherwise calm music made by the app, kept under the collision sounds.
- **On screen:** a short hook ("WAIT FOR THE END", "312 DOMINOES") and a live counter of dominoes fallen or balls in. Optional seamless loop ending and progress bar.
- **Ideas:** press **New ideas** for 6 ideas. **Preview** renders 4 stills in a minute or two. **Make video**, or pick several and **Make all picked**. Rejecting an idea means fewer like it; accepting means more.

Videos go to `Satisfying Physics/` in your reels folder, each with an `_upload_info.txt` (title, description, hashtags). Simulating takes from a few seconds to about a minute, then EEVEE renders the frames on your graphics card.

## First launch

The app installs its own engine the first time it opens (Python, the downloader, speech recognition, FFmpeg and the caption model). It takes a few minutes and needs about 2 GB of disk space (including the 3D Stories narrator voice). Nothing else needs installing, and you never open a terminal.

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
| Who picks the clips | Automatic, or Check with Claude (copy-paste, free) |
| Clip length | 15–30s, 30–60s (default) or 45–90s |
| Words on screen | 1 = punchy single words, 3 = default |
| Highlight colour | Colour of the word being spoken |
| Spoken language | Auto-detect, or force English, Urdu, Hindi or Punjabi. Urdu and Hindi switch to a font that has those letters |
| Caption accuracy | base = fast, small = balanced, medium = best but slower (it downloads on first use) |
| Use login from | Uses your browser's login for reels that need you signed in (mainly Instagram). Firefox is the most reliable |

## Project layout

```
engine/engine.py         Python engine: download → transcribe → captions → render
engine/clips.py          Finds clips that make sense on their own
engine/story.py          3D Stories: prompts, script checks, voice, timing, final video
engine/blender/build_story.py   Runs inside Blender: sets, characters, props, cameras, render
src/main.js              Desktop shell, first-run installer, job queue
src/preload.js           Safe bridge between the window and the shell
src/renderer/            The UI (HTML/CSS/JS)
.github/workflows/       Builds Windows/Mac/Linux installers in the cloud
```

## Roadmap

- **v2:** cut silences and "umm"s automatically; add a hook headline in the first 2 seconds
- **v3:** punch-in zooms, background music under the voice, auto title/description/hashtags file
