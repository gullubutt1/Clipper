"""
Reel Studio - 3D Stories engine

Makes minimalist 3D crime-mystery Shorts with Blender, using Claude through free
copy-paste for the writing.

Commands (all print one JSON object per line on stdout, like engine.py):
  ideas-prompt   history -> prompt asking Claude for 5 story ideas
  parse-ideas    Claude's reply -> list of ideas
  record         remember an idea as accepted / rejected (so ideas don't repeat)
  script-prompt  chosen idea -> prompt asking Claude for the full shot-by-shot script
  parse-script   Claude's reply -> checked script + report (shots, length, assets)
  make           script -> voiceover -> Blender -> captions -> 1080x1920 MP4
                 (--mode preview renders one still per shot instead, in about a minute)
  voice-setup    download the local voice model (first-run setup)
"""

import argparse
import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
import urllib.request
import wave

from engine import (FPS, H, W, ass_time, build_ass, clean_word, emit, get_ffmpeg, hex_to_ass, log, progress,
                    safe_name, unique_path)

HERE = os.path.dirname(os.path.abspath(__file__))
BLENDER_SCRIPT = os.path.join(HERE, "blender", "build_story.py")

# Building blocks the Blender script knows how to make. Keep in sync with blender/build_story.py.
LOCATION_TYPES = ["apartment", "office", "museum", "alley", "study", "vault", "kitchen",
                  "hallway", "bedroom", "hotel", "street", "stairwell", "exterior"]
MOODS = ["night", "day", "noir", "alarm"]
WEATHER = ["clear", "rain", "storm"]
TRANSITIONS = ["cut", "dip", "flash", "glitch", "zoom"]
LIGHTS = ["normal", "flicker", "blackout"]
# Kokoro voices for characters' own lines (never the narrator's voice)
CHAR_VOICES = {
    ("woman", "young"): ["af_bella", "af_nicole", "af_sky", "af_sarah"],
    ("woman", "old"): ["bf_isabella", "bf_alice", "af_sarah"],
    ("man", "young"): ["am_adam", "am_puck", "am_echo", "am_liam"],
    ("man", "old"): ["bm_george", "bm_daniel", "am_onyx", "am_eric"],
}
PROP_TYPES = ["key", "keycard", "phone", "letter", "receipt", "photo", "glass", "wine_glass", "cup", "bottle", "vase",
              "watch", "ring", "necklace", "jewel", "painting", "bag", "briefcase", "safe", "candlestick",
              "laptop", "book", "glove", "umbrella", "flashlight", "clock", "footprints", "chalk_outline"]
PROP_PLACES = ["table", "floor", "wall", "shelf", "pedestal", "counter"]
SHOT_TYPES = ["establishing", "wide", "closeup", "character", "reveal", "overhead", "dolly", "lineup", "low"]
ACTIONS = ["idle", "nervous", "walk", "run", "point", "look", "talk", "sit", "turn", "fall", "lying",
           "crouch", "hands_up", "drink", "open_door", "lock_door", "knock", "pickup", "phone", "type", "sneak",
           "cry", "angry", "think"]
# Parts of each set the camera can focus on (in addition to props and characters).
FEATURES = {
    "apartment": ["door", "window", "sofa", "table", "lamp"],
    "office": ["door", "desk", "window", "cabinet", "lamp"],
    "museum": ["door", "pedestal", "painting", "bench"],
    "alley": ["dumpster", "streetlamp", "puddle"],
    "study": ["door", "bookshelf", "fireplace", "desk", "armchair", "lamp"],
    "vault": ["door", "vault_door", "table"],
    "kitchen": ["door", "fridge", "counter", "table"],
    "hallway": ["door", "neighbor_door", "doormat", "wall_light"],
    "bedroom": ["door", "window", "bed", "nightstand", "wardrobe", "lamp"],
    "hotel": ["door", "window", "bed", "desk", "luggage"],
    "street": ["streetlamp", "car", "building_door", "window"],
    "stairwell": ["door", "stairs", "railing", "wall_light"],
    "exterior": ["building", "window", "building_door", "streetlamp"],
}
CAMERA_MOVES = ["push_in", "pull_out", "orbit", "pan", "tilt", "crane_down", "crane_up", "truck", "spin", "follow",
                "static"]
MAX_WORDS_PER_SHOT = 9   # longer lines are split into several shots so the picture keeps changing
PLACES = ["left", "center", "right", "back", "front", "door", "back_left", "back_right"]
ACCESSORIES = ["none", "hat", "cap", "glasses", "mask", "hair", "long_hair", "tie", "apron"]
COLORS = ["red", "maroon", "pink", "orange", "mustard", "yellow", "olive", "green", "teal", "blue", "navy",
          "purple", "brown", "tan", "beige", "white", "grey", "charcoal", "black"]
SKINS = ["light", "medium", "dark", "clay"]

KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
WORDS_PER_SECOND = 2.6

# ----------------------------------------------------------------- Poly Haven (free CC0 textures + HDRIs)
PH_API = "https://api.polyhaven.com"
PH_UA = {"User-Agent": "ReelStudio/0.5 (desktop app; github.com/gullubutt1/Clipper)"}
# Hand-picked Poly Haven textures (asset id lists) and how many metres one tile covers.
SURFACE_PICKS = {
    "wood_floor": (["herringbone_parquet", "laminate_floor", "laminate_floor_02", "rectangular_parquet",
                    "diagonal_parquet", "plank_flooring", "plank_flooring_02", "oak_wood_planks"], 2.5),
    "marble_floor": (["marble_tiles", "marble_01", "large_grey_tiles"], 2.5),
    "tile_floor": (["floor_tiles_02", "floor_tiles_06", "interior_tiles", "long_white_tiles", "grey_tiles",
                    "large_floor_tiles_02"], 2.0),
    "concrete_floor": (["concrete_floor_02", "brushed_concrete", "painted_concrete", "hangar_concrete_floor",
                        "concrete_floor_painted"], 3.0),
    "office_floor": (["linoleum_brown", "laminate_floor_03", "painted_concrete", "large_grey_tiles"], 2.5),
    "street": (["asphalt_02", "clean_asphalt", "cobblestone_floor_01", "pavement_02"], 4.0),
    "plaster": (["beige_wall_001", "beige_wall_002", "grey_plaster", "grey_plaster_02", "grey_plaster_03",
                 "clay_plaster"], 3.0),
    "panel": (["dark_paneled_wood"], 2.0),
    "brick": (["brick_wall_001", "brick_wall_02", "dark_brick_wall", "large_red_bricks", "brick_wall_04"], 3.0),
    "wood": (["walnut_veneer", "oak_veneer_01", "dark_wood", "cherry_veneer", "black_walnut_veneer_01",
              "fine_grained_wood", "kitchen_wood"], 1.2),
    "metal": (["metal_plate", "metal_plate_02", "blue_metal_plate"], 1.5),
}
LOCATION_SURFACES = {
    "apartment": {"floor": ["wood_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "office": {"floor": ["office_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "museum": {"floor": ["marble_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "alley": {"floor": ["street"], "wall": ["brick"], "furniture": ["wood"]},
    "study": {"floor": ["wood_floor"], "wall": ["panel", "plaster"], "furniture": ["wood"]},
    "vault": {"floor": ["concrete_floor"], "wall": ["metal"], "furniture": ["metal"]},
    "kitchen": {"floor": ["tile_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "lineup": {"floor": ["concrete_floor"], "wall": ["plaster"]},
    "hallway": {"floor": ["office_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "bedroom": {"floor": ["wood_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "hotel": {"floor": ["office_floor"], "wall": ["plaster"], "furniture": ["wood"]},
    "street": {"floor": ["street"], "wall": ["brick"], "furniture": ["metal"]},
    "stairwell": {"floor": ["concrete_floor"], "wall": ["plaster"], "furniture": ["metal"]},
    "exterior": {"floor": ["street"], "wall": ["brick"], "furniture": ["metal"]},
}
GRADES = {   # FFmpeg colour grade per mood (applied per shot)
    "night": ["colorbalance=rs=-0.03:bs=0.07:bm=0.03:rh=0.03"],
    "noir": ["colorbalance=rs=0.05:rm=0.03:bh=-0.05:rh=0.06", "eq=saturation=0.8"],
    "alarm": ["colorbalance=rs=0.04:rm=0.05"],
    "day": ["eq=saturation=1.08"],
}


# ================================================================= Poly Haven

def _ph_json(url, cache_path, max_age_days=30):
    import time
    if os.path.exists(cache_path) and time.time() - os.path.getmtime(cache_path) < max_age_days * 86400:
        with open(cache_path, encoding="utf-8") as f:
            return json.load(f)
    req = urllib.request.Request(url, headers=PH_UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def _ph_download(url, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 1000:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers=PH_UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest + ".part", "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(dest + ".part", dest)
    return dest


def _pick(candidates, seed):
    if not candidates:
        return None
    candidates = sorted(candidates)
    return candidates[sum(map(ord, seed)) % len(candidates)]


def ph_candidates(index, kind):
    return [k for k in SURFACE_PICKS[kind][0] if k in index]


def ph_texture(root, asset_id, res="1k"):
    files = _ph_json(f"{PH_API}/files/{asset_id}", os.path.join(root, asset_id, "files.json"), 365)
    out = {}
    for key, name in (("Diffuse", "diff"), ("nor_gl", "nor"), ("Rough", "rough")):
        try:
            url = files[key][res]["jpg"]["url"]
        except (KeyError, TypeError):
            continue
        out[name] = _ph_download(url, os.path.join(root, asset_id, os.path.basename(url)))
    return out if "diff" in out else None


def fetch_looks(script, models_dir, seed, res="1k"):
    """Download (once, then cached) CC0 textures for every set and one HDRI for lighting."""
    root = os.path.join(models_dir, "polyhaven")
    surfaces, hdri, used = {}, None, []
    try:
        progress("voice", None, "Getting textures from Poly Haven (first time takes a minute)")
        index = _ph_json(f"{PH_API}/assets?t=textures", os.path.join(root, "index_textures.json"))
        locs = list(script["locations"])
        if any(s["shot"] == "lineup" for s in script["shots"]):
            locs.append({"id": "__lineup", "type": "lineup", "mood": "day"})
        for loc in locs:
            want = LOCATION_SURFACES.get(loc["type"], {})
            surf = {}
            for part, kinds in want.items():
                for kind in kinds[sum(map(ord, seed + loc["id"])) % len(kinds):] + kinds:
                    asset = _pick(ph_candidates(index, kind), seed + loc["id"] + part)
                    if not asset:
                        continue
                    tex = ph_texture(root, asset, res)
                    if tex:
                        tex["scale"] = SURFACE_PICKS[kind][1]
                        tex["asset"] = asset
                        surf[part] = tex
                        used.append(asset)
                        break
            surfaces[loc["id"]] = surf
        mood = script["locations"][0]["mood"] if script["locations"] else "night"
        hindex = _ph_json(f"{PH_API}/assets?t=hdris", os.path.join(root, "index_hdris.json"))
        cat = "night" if (script["locations"] and script["locations"][0]["type"] == "alley") else "indoor"
        cands = [k for k, v in hindex.items() if cat in [c.lower() for c in v.get("categories", [])]]
        h = _pick(cands, seed + mood)
        if h:
            files = _ph_json(f"{PH_API}/files/{h}", os.path.join(root, "hdri_" + h, "files.json"), 365)
            url = files["hdri"]["1k"]["hdr"]["url"]
            hdri = _ph_download(url, os.path.join(root, "hdri_" + h, os.path.basename(url)))
            used.append(h)
    except Exception as e:
        log(f"Poly Haven textures skipped: {e}")
    return surfaces, hdri, used


# ================================================================= Claude replies

def extract_json(reply):
    """Pull the JSON object out of whatever Claude replied (code fences, text around it...)."""
    text = (reply or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidates = [m.group(1)] if m else []
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        candidates.append(text[a:b + 1])
    for c in candidates:
        for attempt in (c, re.sub(r",\s*([}\]])", r"\1", c)):  # tolerate trailing commas
            try:
                return json.loads(attempt)
            except json.JSONDecodeError:
                continue
    raise ValueError("Couldn't read Claude's reply. Copy Claude's whole answer (it should contain one block of "
                     "JSON) and paste it again.")


def slug(text, fallback="x"):
    s = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    return s[:24] or fallback


def pick(value, allowed, default):
    v = str(value or "").lower().strip().replace(" ", "_").replace("-", "_")
    return v if v in allowed else default


# ================================================================= history

def load_history(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"ideas": []}


def save_history(path, hist):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=1)


# ================================================================= prompts

def ideas_prompt(history, niche, count=5):
    past = history.get("ideas", [])[-40:]
    made = [i for i in past if i.get("decision") == "accepted"]
    rejected = [i for i in past if i.get("decision") == "rejected"]

    def lines(items):
        return "\n".join(f"- {i.get('title')}: {i.get('logline')}" for i in items) or "- (none yet)"

    return f"""You are the head writer of a YouTube Shorts channel: {niche}

Each Short is a 45–60 second minimalist 3D animation, told by a narrator, that ends with a twist revealing the robber or murderer — someone viewers did NOT expect, but the twist is FAIR: the deciding clue was visible on screen earlier.

Pitch {count} new story ideas.

How the videos are made (your ideas must fit this):
- Characters are faceless clay mannequins. No facial expressions and no lip-sync, so nobody speaks on camera; the narrator tells everything.
- Characters can only: {", ".join(ACTIONS)}.
- Sets (pick 1 or 2 per story): {", ".join(LOCATION_TYPES)}. Moods: {", ".join(MOODS)}.
- Clue props available: {", ".join(PROP_TYPES)}.
- 2 to 4 characters per story.
- So the twist must be VISUAL: a prop, where something is placed, footprints, clothing, who stood where, a time on a clock or watch, something on a table.

Rules:
- Entirely fictional. No real people, real cases, real brands or real places.
- Violence only implied (a fallen body, a chalk outline, an empty pedestal). No blood or gore.
- The culprit must be one of the characters we meet, and the least suspicious one.
- Mix crimes: thefts, heists, poisonings, disappearances, murders, frauds.
- The hook (first line of narration) must grab attention in under 3 seconds.

Ideas already made (don't repeat these or close variations):
{lines(made)}

Ideas I rejected (avoid anything similar):
{lines(rejected)}

Reply with ONLY this JSON in one code block:
{{"ideas": [
  {{"title": "short catchy title",
    "logline": "one-sentence summary without the answer",
    "hook": "the first line the narrator says",
    "suspects": ["role 1", "role 2", "role 3"],
    "culprit": "which suspect did it",
    "key_clue": "the visual clue shown early",
    "twist": "how the clue reveals the culprit, in one or two sentences",
    "locations": ["museum"]}}
]}}"""


LOOP_RULE = ("\n8b. Make it loop: the final line should lead straight back into the first line, so when the Short "
             "replays it sounds continuous (e.g. last line \"...and nobody noticed\" -> first line \"the door was "
             "locked at nine\").")


def script_prompt(idea, assets, loop=True):
    asset_lines = []
    for folder, names in assets.items():
        if names:
            asset_lines.append(f"- {folder}: {', '.join(names)}")
    asset_text = "\n".join(asset_lines) or "- (none — everything is built from simple shapes, that's fine)"
    anims = set(assets.get("animations") or [])
    acts = available_actions({k: 1 for k in anims}) if "idle" in anims else list(ACTIONS)
    if assets.get("characters"):
        asset_text += (
            "\n\nCASTING: give every character a \"model\": the name of the character model above (without the part"
            "\nin brackets) that plays them. A woman's part only to a woman's model, a man's only to a man's, and"
            "\neach model plays ONE person only. Pick the one whose name fits best (old/young, police, maid...)."
            "\nIf no model fits a character, leave \"model\" out: they become a plain mannequin."
            "\nGive the most important people (the culprit, the victim, the main suspect) the models first.")
    if "idle" in anims:
        asset_text += (
            f"\n\nANIMATIONS: real characters can only do these actions: {', '.join(acts)}."
            "\nPick the action that matches what the narration says that person does in that shot. Someone who is"
            "\nonly being talked about stands (idle) or looks nervous; someone who speaks a line uses talk.")
    LOOP_RULE_TXT = LOOP_RULE if loop else ""
    return f"""Write the full shot-by-shot script for this minimalist 3D crime-mystery YouTube Short.

THE IDEA
{json.dumps(idea, ensure_ascii=False, indent=1)}

THE BUILDING BLOCKS (use only these exact words)
- Location types: {", ".join(LOCATION_TYPES)}  (hallway = corridor between flats, exterior = the building
  outside at night, street = a street with a parked car)
- Moods: {", ".join(MOODS)}  (alarm = pulsing red light, noir = one hard light and deep shadows)
- Location weather: {", ".join(WEATHER)}  (rain/storm show through windows; storm adds thunder flashes)
- Per-shot extras (all optional): "lights": {"/".join(LIGHTS)} (flicker = lights stutter, blackout = power
  cuts out mid-shot); "police": true (red-blue lights through the window); "transition": into this shot,
  one of {", ".join(TRANSITIONS)} (dip = through black for a new place, glitch = time jump, flash = shock);
  "card": a short full-screen time card shown at the start of the shot, like "NEXT MORNING" or "2 HOURS LATER";
  "tag": true shows a name tag on the focused person (use it at most once or twice, only where it helps)
- Character lines (optional "lines" per shot): [{{"by": "hale", "text": "I heard nothing."}}] — spoken in that
  character's own voice after the narration. Use 2–4 lines in the whole story (alibis, lies, a slip of the
  tongue). Max 12 words each.
- Prop types: {", ".join(PROP_TYPES)}
- Prop places: {", ".join(PROP_PLACES)}  (wall = hung on the back wall; pedestal only in museum)
- Shot types: establishing (high slow move into the set), wide (whole set), closeup (macro on a prop),
  character (medium shot of one person), reveal (slow push-in on one person, red rim light),
  overhead (top-down on a prop or person), dolly (sideways track), lineup (suspects against a height wall,
  their names shown), low (low angle on a person)
- Set features the camera can focus on (use as "focus"):
{chr(10).join(f"  {k}: {', '.join(v)}" for k, v in FEATURES.items())}
- Camera moves (optional "move" per shot; leave it out and the app picks a fitting one):
  push_in (slowly closer), pull_out (reveal the surroundings), orbit (circle around), pan (swing over to the
  subject), tilt (from the floor up to the subject), crane_down / crane_up (rise or descend), truck (slide
  sideways), spin (overhead rotation), follow (track someone walking), static
- Character actions: {", ".join(ACTIONS)}
  walk = enters from the door to their place; run = leaves through the door; sneak = creeps in quietly;
  turn = starts with their back to us and turns around; lying = lies on the floor (a victim); fall = collapses
  during the shot; drink = drinks from a glass; open_door / lock_door / knock = the character goes to the door
  and the door swings open or shut; pickup = picks something up (place them at the prop); phone = on a phone
  call; type = typing at a desk; sit = sits on a chair or sofa; cry, angry, think = shows that feeling;
  point/look/talk aim at "target"
- Character places: {", ".join(PLACES)}, or the id of a prop in that location (they stand next to it)
- Character look: color and pants from [{", ".join(COLORS)}], skin from [{", ".join(SKINS)}],
  accessory from [{", ".join(ACCESSORIES)}], build slim/average/broad, height 1.55–1.95.
  gender man/woman, age young/old (used to cast the right 3D character).
  Give every character a different color so viewers can tell them apart.

MY OWN 3D MODELS (use these ids for characters or props when they fit; anything else is built from shapes)
{asset_text}

RULES
1. 14–20 shots. All narration together 110–150 words, so the video is 45–60 seconds.
2. One beat per shot: 4–14 words of narration each, so the picture changes every 2–3 seconds. Short,
   punchy sentences, written to be heard. Vary shot types; don't use the same shot type twice in a row.
3. Shot 1 is the hook: a closeup or character shot (never a wide), and the first sentence must make people
   stop scrolling.
3b. SHOW exactly what each line says. If the line mentions an object or a place (a door, a window, a key,
   a ribbon), that shot's "focus" is that thing. If it describes an action (locks the door, drinks,
   collapses, walks in, runs), that shot uses that action. Never show a lamp while talking about a door.
3c. Don't repeat yourself: never use the same shot type on the same focus twice in a row, and show each
   prop up close at most twice (plant it once, return to it once in the flashback).
4. Introduce the suspects early (a lineup shot works well).
5. PLANT the key clue in an early closeup WITHOUT highlight, so it's there but easy to miss.
6. Near the end, return to that clue: same prop, "highlight": its id, "flashback": true.
7. The last or second-to-last shot is a reveal of the culprit with "highlight": the culprit's id.
8. End with a short, satisfying final line.{LOOP_RULE_TXT}
9. "text" is optional big on-screen text, max 4 words (like "2:14 AM" or "3 SUSPECTS"). Use it 1–3 times.
10. Fictional only; no real people, places or brands. Violence implied only, no gore.
11. Give every prop a short "label" (1–3 words, e.g. "Red ribbon", "Spare key"): it is shown on screen
    next to the object in close-ups.
12. Every prop used in a shot must be listed in "props" with its location. Every character in a shot must be in "characters".

Reply with ONLY this JSON in one code block:
{{
 "title": "Story title",
 "youtube_title": "Upload title, max 60 characters, no spoilers",
 "description": "2–3 line YouTube description, no spoilers",
 "hashtags": ["#mystery", "#crime", "#shorts", "#3danimation", "#whodunit"],
 "culprit": "character id",
 "twist_explained": "one or two sentences",
 "characters": [
  {{"id": "guard", "name": "The night guard", "gender": "man", "age": "old", "model": "(a model name, or leave out)", "color": "navy",
    "pants": "charcoal", "skin": "medium", "accessory": "cap", "build": "broad", "height": 1.85}}
 ],
 "locations": [{{"id": "gallery", "type": "museum", "mood": "alarm", "weather": "rain"}}],
 "props": [{{"id": "keycard", "type": "keycard", "label": "Spare keycard", "location": "gallery", "place": "table"}}],
 "shots": [
  {{"shot": "establishing", "location": "gallery", "narration": "At 2:14 a.m., the alarm went silent.", "text": "2:14 AM"}},
  {{"shot": "closeup", "location": "gallery", "focus": "keycard", "narration": "..."}},
  {{"shot": "lineup", "location": "gallery", "characters": [{{"id": "guard", "action": "nervous"}}], "narration": "...",
     "lines": [{{"by": "guard", "text": "I was on my rounds all night."}}]}},
  {{"shot": "wide", "location": "gallery", "characters": [{{"id": "guard", "action": "walk", "place": "left"}},
     {{"id": "curator", "action": "point", "place": "right", "target": "guard"}}], "narration": "..."}},
  {{"shot": "closeup", "location": "gallery", "focus": "keycard", "highlight": "keycard", "flashback": true, "narration": "..."}},
  {{"shot": "reveal", "location": "gallery", "focus": "guard", "highlight": "guard",
     "characters": [{{"id": "guard", "action": "turn", "place": "center"}}], "narration": "..."}}
 ]
}}"""


# ================================================================= checking Claude's script

def normalize_ideas(data):
    ideas = data.get("ideas") if isinstance(data, dict) else data
    if not isinstance(ideas, list) or not ideas:
        raise ValueError("Claude's reply has no ideas in it. Paste the whole reply, or ask Claude again.")
    out = []
    for i, idea in enumerate(ideas[:10]):
        if not isinstance(idea, dict) or not idea.get("title"):
            continue
        idea = {k: idea.get(k) for k in ("title", "logline", "hook", "suspects", "culprit", "key_clue", "twist",
                                          "locations")}
        idea["id"] = i + 1
        out.append(idea)
    if not out:
        raise ValueError("Claude's reply has no usable ideas. Paste the whole reply, or ask Claude again.")
    return out


def normalize_script(data):
    """Clean up Claude's script so Blender never gets anything it can't build. Returns (script, warnings)."""
    if not isinstance(data, dict):
        raise ValueError("That reply isn't a script. Paste Claude's whole answer.")
    warnings = []
    script = {
        "title": str(data.get("title") or "Untitled mystery")[:80],
        "youtube_title": str(data.get("youtube_title") or data.get("title") or "")[:100],
        "description": str(data.get("description") or ""),
        "hashtags": [h if str(h).startswith("#") else "#" + str(h) for h in (data.get("hashtags") or [])][:8],
        "culprit": data.get("culprit"),
        "twist_explained": data.get("twist_explained", ""),
    }

    chars, seen = [], set()
    for c in (data.get("characters") or [])[:5]:
        if not isinstance(c, dict):
            continue
        cid = slug(c.get("id") or c.get("name"), f"c{len(chars) + 1}")
        if cid in seen:
            continue
        seen.add(cid)
        try:
            height = max(1.5, min(2.0, float(c.get("height", 1.75))))
        except (TypeError, ValueError):
            height = 1.75
        chars.append({
            "id": cid, "name": str(c.get("name") or cid.replace("_", " ").title())[:28],
            "color": pick(c.get("color"), COLORS, COLORS[(len(chars) * 5) % len(COLORS)]),
            "pants": pick(c.get("pants"), COLORS, "charcoal"),
            "skin": pick(c.get("skin"), SKINS, "clay"),
            "accessory": pick(c.get("accessory"), ACCESSORIES, "none"),
            "build": pick(c.get("build"), ["slim", "average", "broad"], "average"),
            "height": height, "asset": c.get("asset"),
            "model": str(c.get("model") or "").strip()[:80] or None,
            "gender": guess_gender(c), "age": guess_age(c),
        })
    char_ids = {c["id"] for c in chars}

    locs, seen = [], set()
    for l in (data.get("locations") or [])[:3]:
        if not isinstance(l, dict):
            continue
        lid = slug(l.get("id") or l.get("type"), f"loc{len(locs) + 1}")
        if lid in seen:
            continue
        seen.add(lid)
        ltype = pick(l.get("type"), LOCATION_TYPES, "apartment")
        if ltype != str(l.get("type", "")).lower():
            warnings.append(f"Location type '{l.get('type')}' isn't available; using {ltype}.")
        locs.append({"id": lid, "type": ltype, "mood": pick(l.get("mood"), MOODS, "night"),
                     "weather": pick(l.get("weather"), WEATHER, "clear")})
    if not locs:
        locs = [{"id": "set", "type": "apartment", "mood": "night"}]
        warnings.append("No location given; using an apartment at night.")
    loc_ids = {l["id"] for l in locs}

    props, seen = [], set()
    for p in (data.get("props") or [])[:10]:
        if not isinstance(p, dict):
            continue
        pid = slug(p.get("id") or p.get("type"), f"p{len(props) + 1}")
        if pid in seen:
            continue
        seen.add(pid)
        ptype = str(p.get("type") or pid).lower().strip().replace(" ", "_")
        if ptype not in PROP_TYPES:
            warnings.append(f"Prop type '{ptype}' has no built-in model: it shows as an evidence box unless you "
                            f"add props/{pid}.glb to your assets folder.")
        lid = slug(p.get("location")) if slug(p.get("location")) in loc_ids else locs[0]["id"]
        label = re.sub(r"\s+", " ", str(p.get("label") or ptype.replace("_", " "))).strip()[:24]
        props.append({"id": pid, "type": ptype, "location": lid, "label": label,
                      "place": pick(p.get("place"), PROP_PLACES, "table"), "asset": p.get("asset")})
    prop_ids = {p["id"] for p in props}

    shots = []
    for i, s in enumerate((data.get("shots") or [])[:24]):
        if not isinstance(s, dict):
            continue
        lid = slug(s.get("location"))
        if lid not in loc_ids:
            lid = shots[-1]["location"] if shots else locs[0]["id"]
        apps = []
        for a in (s.get("characters") or []):
            if isinstance(a, str):
                a = {"id": a}
            if not isinstance(a, dict):
                continue
            cid = slug(a.get("id"))
            if cid not in char_ids:
                warnings.append(f"Shot {i + 1}: character '{a.get('id')}' isn't in the character list; skipped.")
                continue
            if any(x["id"] == cid for x in apps):
                continue
            place = slug(a.get("place")) if a.get("place") else "center"
            if place not in PLACES and place not in prop_ids:
                place = PLACES[len(apps) % 3] if len(apps) < 3 else "back"
            target = slug(a.get("target")) if a.get("target") else None
            apps.append({"id": cid, "action": pick(a.get("action"), ACTIONS, "idle"), "place": place,
                         "target": target if target in char_ids | prop_ids else None})
        # spread people who were given the same spot
        used = set()
        for a in apps:
            if a["place"] in used and a["place"] in PLACES:
                a["place"] = next((p for p in ("left", "right", "center", "back_left", "back_right", "back")
                                   if p not in used), a["place"])
            used.add(a["place"])
        focus = slug(s.get("focus")) if s.get("focus") else None
        loc_type = next((l["type"] for l in locs if l["id"] == lid), "apartment")
        if focus and focus not in prop_ids | char_ids and focus not in FEATURES.get(loc_type, []):
            focus = None
        if not focus and any(a["action"] in ("open_door", "lock_door", "knock") for a in apps) \
                and "door" in FEATURES.get(loc_type, []):
            focus = "door"
        stype = pick(s.get("shot"), SHOT_TYPES, "wide")
        highlight = s.get("highlight")
        highlight = [slug(h) for h in (highlight if isinstance(highlight, list) else [highlight]) if h]
        # Highlights only where they make sense: a clue when the camera is on it (or in the flashback),
        # a person only in the reveal.
        highlight = [h for h in highlight
                     if (h in prop_ids and (h == focus or s.get("flashback")))
                     or (h in char_ids and stype == "reveal")]
        if stype == "closeup" and not focus:
            stype = "wide"
        narration = re.sub(r"\s+", " ", str(s.get("narration") or "")).strip()
        shots.append({
            "shot": stype, "location": lid, "characters": apps, "focus": focus, "highlight": highlight,
            "narration": narration, "text": str(s.get("text") or "").strip()[:32],
            "flashback": bool(s.get("flashback")),
            "move": pick(s.get("move"), CAMERA_MOVES, ""),
            "lights": pick(s.get("lights"), LIGHTS, "normal"),
            "police": bool(s.get("police")),
            "transition": pick(s.get("transition"), TRANSITIONS, ""),
            "card": re.sub(r"\s+", " ", str(s.get("card") or "")).strip()[:28],
            "tag": bool(s.get("tag")),
            "lines": clean_lines(s.get("lines"), char_ids),
        })
    for sh in shots:   # do what the narration says they do
        infer_actions(sh, chars, props)
        lt = next((l["type"] for l in locs if l["id"] == sh["location"]), "apartment")
        if not sh["focus"] and sh["shot"] != "lineup" and "door" in FEATURES.get(lt, []) \
                and any(a["action"] in ("open_door", "lock_door", "knock") for a in sh["characters"]):
            sh["focus"] = "door"
    for sh in shots:   # whoever speaks in a shot talks on screen
        speakers = {ln["by"] for ln in sh["lines"]}
        for a in sh["characters"]:
            if a["id"] in speakers and a["action"] in ("idle", "nervous", "look"):
                a["action"] = "talk"
    shots = split_long_shots(shots, prop_ids)
    if len(shots) < 3:
        raise ValueError("The script needs at least 3 shots. Ask Claude to write the full script and paste it again.")
    script.update(characters=chars, locations=locs, props=props, shots=shots)

    words = sum(len(s["narration"].split()) + sum(len(l["text"].split()) for l in s.get("lines", []))
                for s in shots)
    script["words"] = words
    if words < 80:
        warnings.append(f"Only {words} words of narration: the video will be short (about {round(words / WORDS_PER_SECOND)} s).")
    if words > 175:
        warnings.append(f"{words} words of narration: the video will run past 60 seconds.")
    return script, warnings


# What the narration says someone does -> the action that shows it. Checked in order.
VERB_ACTIONS = [
    ("lock_door", r"\block(?:s|ed|ing)?\b"),
    ("open_door", r"\bopen(?:s|ed|ing)? (?:the |her |his |a )?(?:front |back )?door\b|\bunlock(?:s|ed|ing)?\b"),
    ("knock", r"\bknock(?:s|ed|ing)?\b"),
    ("fall", r"\b(?:collaps(?:e|es|ed|ing)|fell|falls|faint(?:s|ed)?|dropped dead|slumped)\b"),
    ("drink", r"\b(?:dr[ai]nk(?:s|ing)?|drunk|sip(?:s|ped|ping)?|toast(?:s|ed)?)\b"),
    ("phone", r"\b(?:call(?:s|ed|ing)?|phon(?:e|es|ed|ing)|dial(?:s|ed|led)?)\b"),
    ("type", r"\b(?:typ(?:e|es|ed|ing)|emailed|texted)\b"),
    ("pickup", r"\b(?:pick(?:s|ed)? up|grab(?:s|bed)?|took the|takes the|picked)\b"),
    ("sneak", r"\b(?:sneak(?:s|ed)?|snuck|crept|creeps|tiptoe(?:s|d)?)\b"),
    ("run", r"\b(?:ran|runs|fled|flees|rushed|rushes|escaped|bolted|raced)\b"),
    ("walk", r"\b(?:walk(?:s|ed)? in|entered|enters|came in|comes in|arrived|arrives|stepped in|walked)\b"),
    ("sit", r"\b(?:sat|sits|sitting|seated)\b"),
    ("point", r"\b(?:point(?:s|ed|ing)?|accus(?:e|es|ed))\b"),
    ("cry", r"\b(?:cri(?:es|ed)|crying|sobb(?:ed|ing)|wept|weeps|tears)\b"),
    ("angry", r"\b(?:shout(?:s|ed)?|yell(?:s|ed)?|scream(?:s|ed)?|furious|argu(?:e|es|ed)|slammed)\b"),
    ("hands_up", r"\b(?:arrested|surrender(?:s|ed)?|hands up|cuffed)\b"),
    ("talk", r"\b(?:said|says|told|tells|claimed|claims|insisted|insists|swore|swears|explained|admitted|lied)\b"),
    ("nervous", r"\b(?:nervous(?:ly)?|sweat(?:ing|ed)?|shaking|trembl(?:ed|ing)|fidget(?:ed|ing)?)\b"),
    ("look", r"\b(?:look(?:s|ed)? (?:at|around|for)|stared|stares|search(?:es|ed)|watched|noticed)\b"),
    ("think", r"\b(?:thought|wondered|realised|realized|remembered)\b"),
]
GENERIC_ACTIONS = {"idle", "nervous", "look", "talk"}
PRONOUNS = {"woman": r"\b(?:she|her)\b", "man": r"\b(?:he|him|his)\b"}


def infer_actions(shot, chars, props):
    """When the script gave someone a generic action (idle, look...) but the narration says what that person
    does ("Mrs. Hale locked her door"), use the action that shows it. Only the person the sentence is about."""
    text = shot["narration"].lower()
    if not text or not shot["characters"]:
        return
    byid = {c["id"]: c for c in chars}
    people = [a for a in shot["characters"] if a["action"] != "lying"]
    if not people:
        return

    def mention(a):
        c = byid.get(a["id"], {})
        names = {a["id"].replace("_", " ")} | {w for w in re.findall(r"[a-z]+", c.get("name", "").lower())
                                               if len(w) > 2 and w not in ("the", "mrs", "miss", "and")}
        hits = [m.start() for n in names for m in re.finditer(r"\b" + re.escape(n) + r"\b", text)]
        return min(hits) if hits else None

    for act, rx in VERB_ACTIONS:
        m = re.search(rx, text)
        if not m:
            continue
        # who does it: the named person closest before the verb; else the only person whose pronoun fits
        before = [(mention(a), a) for a in people]
        before = [(pos, a) for pos, a in before if pos is not None and pos < m.start()]
        if before:
            who = max(before, key=lambda x: x[0])[1]
        elif len(people) == 1 and not any(mention({"id": c["id"]}) is not None and mention({"id": c["id"]}) < m.start()
                                          for c in chars if c["id"] != people[0]["id"]):
            who = people[0]   # the only person on screen, and the sentence names nobody else before the verb
        else:
            continue
        if who["action"] not in GENERIC_ACTIONS or who["action"] == act:
            return
        if act == "talk" and who["action"] != "idle":
            return
        if act == "pickup":
            here = [p["id"] for p in props if p["location"] == shot["location"]]
            if shot.get("focus") in here:
                who["place"] = shot["focus"]
        who["action"] = act
        return


WOMAN_WORDS = ("woman", "wife", "mother", "daughter", "maid", "lady", "girl", "sister", "aunt", "actress",
               "widow", "queen", "mrs", "miss", "she", "her", "niece", "grandmother", "bride", "waitress", "heiress")
OLD_WORDS = ("old", "elderly", "grand", "retired", "senior", "aged", "widow", "uncle", "aunt", "father", "mother",
             "professor", "butler", "judge", "colonel", "lord", "baron")


def guess_gender(c):
    title = re.findall(r"[a-z]+", str(c.get("name") or "").lower())[:2]
    if any(w in ("mrs", "miss", "ms", "madam", "lady", "mother", "grandma", "aunt") for w in title):
        return "woman"
    if any(w in ("mr", "sir", "lord", "father", "grandpa", "uncle") for w in title):
        return "man"
    g = str(c.get("gender") or "").lower()
    if g in ("man", "male", "m"):
        return "man"
    if g in ("woman", "female", "f"):
        return "woman"
    words = re.findall(r"[a-z]+", f"{c.get('name', '')} {c.get('id', '')}".lower())
    return "woman" if any(w in WOMAN_WORDS for w in words) else "man"


def guess_age(c):
    a = str(c.get("age") or "").lower()
    if a in ("young", "old"):
        return a
    words = re.findall(r"[a-z]+", f"{c.get('name', '')} {c.get('id', '')}".lower())
    return "old" if any(w in OLD_WORDS for w in words) else "young"


def clean_lines(lines, char_ids):
    out = []
    for ln in (lines or [])[:2]:
        if not isinstance(ln, dict):
            continue
        by = slug(ln.get("by") or ln.get("character"))
        text = re.sub(r"\s+", " ", str(ln.get("text") or ln.get("line") or "")).strip().strip('"')
        if by in char_ids and text:
            out.append({"by": by, "text": " ".join(text.split()[:16])})
    return out


def _chunks(text, limit=MAX_WORDS_PER_SHOT):
    """Split narration into pieces of about `limit` words, at sentence ends, then commas, then the middle."""
    # split at sentence ends, but not after Mr. / Mrs. / Dr. / St. / a.m. and similar
    sentences = [x.strip() for x in re.split(
        r"(?<!\bMr\.)(?<!\bMrs\.)(?<!\bMs\.)(?<!\bDr\.)(?<!\bSt\.)(?<!\bJr\.)(?<!\bSr\.)(?<!\bvs\.)"
        r"(?<!\b[ap]\.m\.)(?<!\bNo\.)(?<=[.!?])\s+", text) if x.strip()]
    pieces = []
    for sen in sentences:
        words = sen.split()
        if len(words) <= limit + 2:
            pieces.append(sen)
            continue
        parts = [p.strip() for p in re.split(r"(?<=[,;:—])\s+", sen) if p.strip()]
        buf = ""
        for part in parts:
            if buf and len((buf + " " + part).split()) > limit + 2:
                pieces.append(buf)
                buf = part
            else:
                buf = (buf + " " + part).strip()
        if buf:
            pieces.append(buf)
    out = []   # anything still too long: cut in the middle
    for p in pieces:
        w = p.split()
        while len(w) > limit + 4:
            cut = max(4, len(w) // 2)
            out.append(" ".join(w[:cut]))
            w = w[cut:]
        out.append(" ".join(w))
    merged = []   # glue tiny leftovers (1-2 words) to the piece before (or after, at the start)
    for p in out:
        if merged and len(p.split()) <= 2 and len((merged[-1] + " " + p).split()) <= limit + 3:
            merged[-1] += " " + p
        elif merged and len(merged[-1].split()) <= 2:
            merged[-1] += " " + p
        else:
            merged.append(p)
    return merged or [text]


CONTINUE_ACTION = {"walk": "idle", "enter": "idle", "turn": "idle", "fall": "lying", "sit": "sit",
                   "run": "run", "drink": "idle", "point": "point", "hands_up": "hands_up"}


def split_long_shots(shots, prop_ids):
    """One line per beat: long narration becomes several shots with different cameras."""
    out = []
    for s in shots:
        pieces = _chunks(s["narration"]) if s["narration"] else [""]
        if len(pieces) == 1:
            out.append(s)
            continue
        people = [a["id"] for a in s["characters"] if a["action"] not in ("lying",)] or \
                 [a["id"] for a in s["characters"]]
        for k, text in enumerate(pieces):
            sub = dict(s, narration=text)
            if k < len(pieces) - 1:
                sub["lines"] = []          # characters speak after the narration's last piece
            if k > 0:
                sub["text"] = ""
                sub["move"] = ""
                sub["card"] = ""
                sub["transition"] = ""
                sub["tag"] = False
                sub["characters"] = [dict(a, action=CONTINUE_ACTION.get(a["action"], a["action"]))
                                     for a in s["characters"]]
                if s["shot"] in ("reveal", "lineup"):
                    pass  # keep the same framing for the climax / line-up
                elif k % 2 == 1:
                    if s.get("focus") in prop_ids:
                        sub["shot"] = "overhead" if s["shot"] == "closeup" else "closeup"
                    elif people:
                        sub["shot"] = "character"
                        sub["focus"] = people[(k // 2) % len(people)]
                    else:
                        sub["shot"] = "dolly"
                else:
                    sub["shot"] = "low" if people else "overhead"
                    if people:
                        sub["focus"] = people[(k // 2 + 1) % len(people)]
            out.append(sub)
    # avoid the same camera twice in a row on the same subject
    for i in range(1, len(out)):
        if out[i]["shot"] == out[i - 1]["shot"] == "wide":
            out[i] = dict(out[i], shot="dolly")
    return out


# ================================================================= casting (Mixamo characters + animations)

ANIM_FILES = ["idle", "walk", "run", "sit", "talk", "point", "drink", "collapse", "nervous", "look", "hands_up",
              "turn", "open_door", "knock", "pickup", "phone", "type", "sneak", "cry", "angry", "think"]

# Mixamo's own file names (e.g. "Standing Idle.fbx", "Talking On Phone.fbx") -> the animation they play.
# Checked in order, so the more specific names come first.
ANIM_SYNONYMS = [
    ("phone", ("phone", "cell", "calling")),
    ("open_door", ("opening", "open door", "door open", "opendoor", "open_door")),
    ("knock", ("knock",)),
    ("type", ("typing", "type", "keyboard", "computer")),
    ("pickup", ("picking up", "pick up", "pickup", "pick_up", "grab", "picking")),
    ("drink", ("drink", "sip")),
    ("sit", ("sitting", "sit", "seated", "chair")),
    ("collapse", ("dying", "death", "die", "collapse", "falling", "fall", "knocked out", "faint", "shot")),
    ("hands_up", ("surrender", "hands up", "hands_up", "arrest")),
    ("nervous", ("nervously", "nervous", "anxious", "worried", "scared", "afraid")),
    ("cry", ("crying", "cry", "sad", "sobbing", "upset")),
    ("angry", ("angry", "furious", "mad", "yelling", "shouting", "arguing")),
    ("think", ("thinking", "think", "ponder", "thoughtful")),
    ("point", ("pointing", "point", "gesture")),
    ("talk", ("talking", "talk", "speaking", "conversation", "explain")),
    ("look", ("looking", "look", "searching", "search")),
    ("turn", ("turn",)),
    ("sneak", ("sneak", "creep", "tiptoe", "crouched walk", "crouch walk")),
    ("run", ("running", "run", "jog", "sprint")),
    ("walk", ("walking", "walk")),
    ("idle", ("idle", "standing", "stand", "breathing", "waiting")),
]


def anim_key(stem):
    """Which animation a file is, from its name: exact names first, then Mixamo's own wording."""
    m = re.match(r"\s*([a-z_]+)\s+-\s+", stem.lower())   # "open_door - Opening" (saved by the Mixamo panel)
    if m and m.group(1) in ANIM_FILES:
        return m.group(1)
    n = re.sub(r"[_\-]+", " ", stem.lower()).strip()
    n = re.sub(r"\s*\(\d+\)$", "", n)          # "Walking (1)"
    exact = n.replace(" ", "_")
    if exact in ANIM_FILES:
        return exact
    for key, words in ANIM_SYNONYMS:
        if any(re.search(r"(^|\s)" + re.escape(w) + r"($|\s|ing|s)", n) or w.replace(" ", "") == n.replace(" ", "")
               for w in words):
            return key
    return None


def find_animations(assets_dir):
    """animations/*.fbx -> {key: path}. Files with Mixamo's own names are recognised too; the first file
    for each key wins (exact names like walk.fbx before others)."""
    d = os.path.join(assets_dir or "", "animations")
    found = {}
    if assets_dir and os.path.isdir(d):
        files = sorted(f for f in os.listdir(d) if os.path.splitext(f)[1].lower() == ".fbx")
        def rank(f):
            stem = os.path.splitext(f)[0].lower()
            return 0 if stem.replace(" ", "_") in ANIM_FILES or re.match(r"[a-z_]+ - ", stem) else 1
        files.sort(key=rank)
        for f in files:
            key = anim_key(os.path.splitext(f)[0])
            if key and key not in found:
                found[key] = os.path.join(d, f)
    return found


MIXAMO_NAMES = {"idle": "Standing Idle", "walk": "Walking", "run": "Running", "sit": "Sitting Idle",
                "talk": "Talking", "point": "Pointing", "drink": "Drinking", "collapse": "Dying",
                "nervous": "Nervous Look Around", "look": "Looking Around", "hands_up": "Surrender",
                "turn": "Turn", "open_door": "Opening", "knock": "Knocking", "pickup": "Picking Up",
                "phone": "Talking On Phone", "type": "Typing", "sneak": "Sneak Walk", "cry": "Crying",
                "angry": "Angry", "think": "Thinking"}


# The animation each script action plays, best first. The first one the user has is used.
ACTION_ANIMS = {
    "idle": ["idle"], "nervous": ["nervous", "look", "idle"], "walk": ["walk"], "run": ["run", "walk"],
    "point": ["point", "talk", "idle"], "look": ["look", "idle"], "talk": ["talk", "point", "idle"],
    "sit": ["sit"], "turn": ["turn", "idle"], "fall": ["collapse"], "lying": ["collapse"],
    "crouch": ["sneak", "nervous", "idle"], "hands_up": ["hands_up", "nervous", "idle"],
    "drink": ["drink", "idle"], "open_door": ["open_door", "pickup", "point", "idle"],
    "lock_door": ["open_door", "pickup", "point", "idle"], "knock": ["knock", "point", "idle"],
    "pickup": ["pickup", "point", "idle"], "phone": ["phone", "talk", "idle"], "type": ["type", "sit", "idle"],
    "sneak": ["sneak", "walk"], "cry": ["cry", "nervous", "idle"], "angry": ["angry", "talk", "point", "idle"],
    "think": ["think", "look", "idle"],
}


def available_actions(anims):
    """Actions that have a real animation for them (not just the standing fallback)."""
    if "idle" not in anims:
        return list(ACTIONS)
    out = []
    for a in ACTIONS:
        chain = ACTION_ANIMS.get(a, ["idle"])
        if any(k in anims for k in chain if k != "idle" or a == "idle"):
            out.append(a)
    return out


# ---- who is who: tags read from a character file's name
MODEL_WOMAN = {"woman", "women", "female", "girl", "lady", "mrs", "miss", "ms", "wife", "mother", "mom", "maid",
               "waitress", "actress", "queen", "she", "her", "gal", "grandma", "granny", "aunt", "sister", "bride"}
MODEL_MAN = {"man", "men", "male", "boy", "guy", "mr", "husband", "father", "dad", "butler", "waiter", "king",
             "he", "him", "grandpa", "uncle", "brother", "groom", "gentleman", "sir"}
MODEL_OLD = {"old", "elderly", "senior", "aged", "grandma", "granny", "grandpa", "grandfather", "grandmother",
             "retired", "grey", "gray"}
MODEL_YOUNG = {"young", "teen", "teenager", "kid", "student", "girl", "boy", "youth"}


def model_tags(stem):
    words = set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", stem).lower()))
    gender = "woman" if words & MODEL_WOMAN and not words & MODEL_MAN else \
        "man" if words & MODEL_MAN and not words & MODEL_WOMAN else None
    age = "old" if words & MODEL_OLD else "young" if words & MODEL_YOUNG else None
    return {"gender": gender, "age": age, "words": words}


def character_models(assets_dir):
    d = os.path.join(assets_dir or "", "characters")
    if not assets_dir or not os.path.isdir(d):
        return []
    return sorted(f for f in os.listdir(d) if os.path.splitext(f)[1].lower() in (".fbx", ".glb", ".gltf", ".blend"))


def describe_models(assets_dir):
    """'man_Bold (man)', 'Detective_Woman (woman)', 'Grandpa (man, old)' for the script prompt."""
    out = []
    for f in character_models(assets_dir):
        stem = os.path.splitext(f)[0]
        t = model_tags(stem)
        info = ", ".join(x for x in (t["gender"] or "man or woman: not in the name", t["age"]) if x)
        out.append(f"{stem} ({info})")
    return out


def cast_characters(script, assets_dir, notes=None):
    """Give every story character one of the user's rigged models.
    1. A file named exactly like the character id (hale.fbx) is always that character.
    2. The model the script chose for them ("model": "Detective_Woman"), if it exists and isn't the wrong sex.
    3. The best match by man/woman, young/old and the other words in the file name (police, maid, suit...).
    Never a man's model for a woman (or the other way round), and never one model for two characters:
    then that character stays a plain mannequin and `notes` says which model to add."""
    files = character_models(assets_dir)
    if not files:
        return {}
    d = os.path.join(assets_dir, "characters")
    stems = {os.path.splitext(f)[0].lower(): f for f in files}
    tags = {f: model_tags(os.path.splitext(f)[0]) for f in files}
    anims = find_animations(assets_dir)
    cast, used = {}, set()
    notes = notes if notes is not None else []

    def fits(f, c):
        g = tags[f]["gender"]
        return g is None or g == c["gender"]

    for c in script["characters"]:            # 1. exact id
        f = stems.get(c["id"])
        if f and f not in used:
            cast[c["id"]] = os.path.join(d, f)
            used.add(f)
    if "idle" not in anims:
        if files and script["characters"]:
            notes.append("Real characters need at least a standing-idle animation in animations/ "
                         "(e.g. Mixamo 'Standing Idle'); using mannequins.")
        return cast   # without animations, rigged models would stand in a T-pose: keep mannequins

    for c in script["characters"]:            # 2. the script's choice
        if c["id"] in cast or not c.get("model"):
            continue
        f = stems.get(str(c["model"]).lower()) or stems.get(os.path.splitext(str(c["model"]))[0].lower())
        if f and f not in used and fits(f, c):
            cast[c["id"]] = os.path.join(d, f)
            used.add(f)

    def score(f, c):
        t = tags[f]
        sc = 0
        if t["gender"] == c["gender"]:
            sc += 6
        if t["age"] == c.get("age"):
            sc += 3
        elif t["age"] and c.get("age") and t["age"] != c["age"]:
            sc -= 2
        role = set(re.findall(r"[a-z]+", f"{c.get('name', '')} {c['id']}".lower())) - {"the", "a", "mr", "mrs",
                                                                                       "miss", "ms", "dr"}
        sc += 2 * len(role & t["words"])
        return sc

    # people who are on screen the most get first pick
    screen = {}
    for sh in script.get("shots", []):
        for a in sh.get("characters", []):
            screen[a["id"]] = screen.get(a["id"], 0) + 1
    order = sorted(script["characters"], key=lambda c: (-(c["id"] == script.get("culprit")), -screen.get(c["id"], 0)))
    for c in order:                           # 3. best match
        if c["id"] in cast:
            continue
        options = [f for f in files if f not in used and fits(f, c)]
        if not options:
            want = f"{c['gender']}" + (f" ({c['age']})" if c.get("age") else "")
            notes.append(f"{c['name']}: no free {want} model, so a mannequin plays them. Add one to characters/ "
                         f"with '{c['gender']}' in the file name.")
            continue
        pick_ = max(options, key=lambda f: (score(f, c), -files.index(f)))
        cast[c["id"]] = os.path.join(d, pick_)
        used.add(pick_)
    return cast


def scan_assets(assets_dir):
    out = {}
    for folder in ("characters", "props", "music", "animations"):
        d = os.path.join(assets_dir or "", folder)
        names = []
        if assets_dir and os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                stem, ext = os.path.splitext(f)
                if ext.lower() in (".glb", ".gltf", ".fbx", ".obj", ".blend", ".mp3", ".wav", ".m4a", ".ogg"):
                    names.append(stem if folder != "music" else f)
        out[folder] = names
    return out


def ensure_assets_folder(assets_dir):
    if not assets_dir:
        return
    for sub in ("characters", "props", "music", "sets", "animations"):
        os.makedirs(os.path.join(assets_dir, sub), exist_ok=True)
    readme = os.path.join(assets_dir, "README.txt")
    if not os.path.exists(readme) or "Standing Idle" not in open(readme, encoding="utf-8", errors="ignore").read():
        with open(readme, "w", encoding="utf-8") as f:
            f.write(
                "Reel Studio 3D assets\n=====================\n\n"
                "Everything here is optional. Anything missing is built from simple shapes.\n\n"
                "characters/  Rigged characters (Mixamo FBX, T-pose, with skin). Say who each can play in\n"
                "             its name: man or woman, old/young, a role (Detective_Woman.fbx, OldMan_Butler.fbx).\n"
                "             A woman is never played by a man's model, and each model plays one person.\n"
                "             A file named exactly like a character id (guard.fbx) is always used for it.\n"
                "animations/  Mixamo animations (FBX, without skin, 30 fps; walking/running 'In Place').\n"
                "             Mixamo's own names work: Standing Idle, Walking, Running, Talking, Sitting Idle,\n"
                "             Pointing, Drinking, Dying, Nervous Look Around, Opening, Knocking, Picking Up,\n"
                "             Talking On Phone, Typing, Sneak Walk, Crying, Angry, Thinking, Surrender.\n"
                "props/       Prop models named by prop id or prop type, e.g. keycard.glb, painting.glb.\n"
                "music/       Background music (mp3/wav/m4a/ogg). Put a mood word in the file name\n"
                "             (tense, dark, mystery, sad, upbeat) and the best match is used.\n\n"
                "sets/        Your own dressed sets (e.g. made with BlenderKit), named by set type or\n"
                "             location id: office.blend, museum.blend ... Start from the files in\n"
                "             sets/_templates (press 'Make set templates' in the app), keep the named\n"
                "             empties (place_*, slot_*, chair, lamp, door) and save into sets/.\n"
                "materials.blend  Optional. Materials named floor_*, wall_*, wood_*, metal_* are used\n"
                "             on the built-in sets in place of the downloaded textures.\n\n"
                "Formats: .glb / .gltf / .fbx / .obj / .blend\n"
                "Only use models and music you're allowed to use (e.g. CC0 from Poly Haven, or your own).\n")


def asset_report(script, assets_dir):
    have = scan_assets(assets_dir)
    found, missing = [], []
    notes = []
    cast = cast_characters(script, assets_dir, notes)
    for c in script["characters"]:
        hit = os.path.basename(cast[c["id"]]) if c["id"] in cast else None
        (found if hit else missing).append(f"{c['name']} -> {hit}" if hit else f"{c['name']} (mannequin)")
    anims = find_animations(assets_dir)
    if cast:
        need = {}
        for sh in script["shots"]:
            for a in sh["characters"]:
                if a["id"] in cast:
                    chain = ACTION_ANIMS.get(a["action"], ["idle"])
                    if chain[0] not in anims:
                        need.setdefault(chain[0], a["action"])
        for k, act in need.items():
            got = next((x for x in ACTION_ANIMS.get(act, []) if x in anims), "idle")
            notes.append(f"No '{k}' animation: '{act}' plays {got} instead. Add a Mixamo '{MIXAMO_NAMES.get(k, k)}'.")
        missing_anims = list(need)
    else:
        missing_anims = []
    if script["characters"] and "idle" not in anims:
        missing_anims = ["idle"] + [k for k in missing_anims if k != "idle"]
    for p in script["props"]:
        keys = {p["id"], p["type"], str(p.get("asset") or "").lower()}
        hit = next((n for n in have["props"] if n.lower() in keys), None)
        (found if hit else missing).append(f"prop '{p['id']}'" + (f" -> {hit}" if hit else f" (built-in {p['type']})"))
    return {"found": found, "builtin": missing, "music": have["music"], "notes": notes,
            "animations": sorted(anims), "missing_anims": missing_anims}


# ================================================================= voice (Kokoro, local)

def download(url, dest, label):
    tmp = dest + ".part"
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            progress("model", done / total * 100 if total else None, label)
    os.replace(tmp, dest)


def ensure_voice_model(models_dir):
    d = os.path.join(models_dir, "kokoro")
    os.makedirs(d, exist_ok=True)
    for name, url in KOKORO_FILES.items():
        path = os.path.join(d, name)
        if not os.path.exists(path) or os.path.getsize(path) < 1_000_000:
            download(url, path, f"Downloading the narrator voice ({name})")
    return os.path.join(d, "kokoro-v1.0.onnx"), os.path.join(d, "voices-v1.0.bin")


def load_voice(models_dir):
    onnx, voices = ensure_voice_model(models_dir)
    from kokoro_onnx import Kokoro
    return Kokoro(onnx, voices)


def speak(kokoro, text, voice, speed):
    import numpy as np
    lang = "en-gb" if voice.startswith("b") else "en-us"
    samples, sr = kokoro.create(text, voice=voice, speed=speed, lang=lang)
    samples = np.asarray(samples, dtype="float32")
    # trim leading/trailing near-silence so shots cut tight
    loud = np.where(np.abs(samples) > 0.01)[0]
    if len(loud):
        a = max(0, loud[0] - int(0.03 * sr))
        b = min(len(samples), loud[-1] + int(0.08 * sr))
        samples = samples[a:b]
    return samples, sr


def cast_voices(script, narrator):
    """Give each character a voice of their own: matching man/woman and young/old, never the narrator's."""
    used, out = {narrator}, {}
    for c in script["characters"]:
        pool = CHAR_VOICES.get((c.get("gender", "man"), c.get("age", "young")), CHAR_VOICES[("man", "young")])
        pick_ = next((v for v in pool if v not in used), pool[sum(map(ord, c["id"])) % len(pool)])
        used.add(pick_)
        out[c["id"]] = pick_
    return out


def write_wav(path, samples, sr):
    import numpy as np
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


# ================================================================= word timings for captions

def proportional_words(text, start, end):
    words = text.split()
    if not words:
        return []
    weights = [len(re.sub(r"\W", "", w)) + 2 for w in words]
    total = sum(weights)
    out, t = [], start
    for w, wt in zip(words, weights):
        d = (end - start) * wt / total
        out.append({"text": w, "start": t, "end": t + d * 0.92})
        t += d
    return out


def norm_word(w):
    return re.sub(r"[^a-z0-9']", "", w.lower())


def align_with_whisper(wav_path, script_words, models_dir, model_name):
    """Use Whisper's word timings, but keep the script's exact words (so names are spelled right)."""
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel(model_name, device="cpu", compute_type="int8", download_root=models_dir)
        segs, _ = model.transcribe(wav_path, word_timestamps=True, language="en", vad_filter=False)
        heard = [{"text": w.word.strip(), "start": float(w.start), "end": float(w.end)}
                 for s in segs for w in (s.words or [])]
    except Exception as e:
        log(f"Whisper alignment skipped: {e}")
        return script_words
    if not heard:
        return script_words
    a = [norm_word(w["text"]) for w in script_words]
    b = [norm_word(w["text"]) for w in heard]
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    out = [dict(w) for w in script_words]
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            out[block.a + k]["start"] = heard[block.b + k]["start"]
            out[block.a + k]["end"] = heard[block.b + k]["end"]
    # keep times increasing
    for i in range(1, len(out)):
        if out[i]["start"] < out[i - 1]["start"]:
            out[i]["start"] = out[i - 1]["end"]
            out[i]["end"] = max(out[i]["end"], out[i]["start"] + 0.08)
    return out


# ================================================================= timeline

LEAD = 0.15        # silence before each shot's line
TAIL = 0.35        # breath after each line
MIN_SHOT = 1.5
LAST_HOLD = 1.4


def build_timeline(script, durations):
    """durations[i] = seconds of narration audio for shot i. Returns shots with frame ranges."""
    t = 0.0
    timed = []
    for i, shot in enumerate(script["shots"]):
        d = durations[i]
        length = max(MIN_SHOT, LEAD + d + TAIL) if d > 0 else MIN_SHOT
        if i == len(script["shots"]) - 1:
            length += LAST_HOLD
        start_f = int(round(t * FPS)) + 1
        end_f = int(round((t + length) * FPS))
        timed.append(dict(shot, start=t, audio_at=t + LEAD, duration=length, start_frame=start_f, end_frame=end_f))
        t += length
    return timed, t


# ================================================================= Blender

FRAME_MB = 1.3   # a 1080x1920 JPEG frame at quality 95 is usually 0.4-1.2 MB


def check_space(folder, frames):
    os.makedirs(folder, exist_ok=True)
    need = frames * FRAME_MB * 1024 * 1024 + 600 * 1024 * 1024
    free = shutil.disk_usage(folder).free
    if free < need:
        raise RuntimeError(
            f"Not enough free disk space to render: about {need / 1024 ** 3:.1f} GB is needed while rendering, "
            f"but the drive with your reels folder has {free / 1024 ** 3:.1f} GB free. Free up space, or pick a "
            f"reels folder on another drive (Clips tab, 'Save finished reels to').")


def run_blender(blender, plan_path, out_dir, mode, assets_dir, extra=None, frames=0, script=None):
    """Runs Blender; renders that fail part-way are resumed (up to 3 times) from the last good frame."""
    renders = mode != "preview" and "--build-only" not in (extra or [])
    if renders and frames:
        check_space(out_dir, frames)
    last_err = None
    for attempt in range(4 if renders else 1):
        args = list(extra or []) + (["--resume"] if attempt else [])
        if attempt:
            # the frame being written when it failed may be half-written: remove it and redo it
            done = sorted(f for f in os.listdir(out_dir) if f.startswith("f_")) if os.path.isdir(out_dir) else []
            if done:
                try:
                    os.remove(os.path.join(out_dir, done[-1]))
                except OSError:
                    pass
            progress("blender", None, f"Saving a frame failed; trying again from frame {max(1, len(done))} "
                                      f"(attempt {attempt + 1} of 4)")
            import time
            time.sleep(3)
        try:
            return _run_blender_once(blender, plan_path, out_dir, mode, assets_dir, args, script)
        except RuntimeError as e:
            last_err = e
            if not renders or "cannot save" not in str(e).lower() and "can't save" not in str(e).lower():
                raise
    raise RuntimeError(
        str(last_err) + "\n\nBlender couldn't write video frames to your reels folder. Usual causes: the drive "
        "is full, or antivirus is blocking the folder (Windows Security > Ransomware protection > Controlled "
        "folder access: allow Blender, or pick a reels folder outside protected folders).")


def _run_blender_once(blender, plan_path, out_dir, mode, assets_dir, extra=None, script=None):
    if not blender or not os.path.exists(blender):
        raise RuntimeError("Blender wasn't found. In 3D Stories settings, press 'Find Blender' or choose "
                           "blender.exe (Blender 4.2 or newer).")
    cmd = [blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", script or BLENDER_SCRIPT, "--",
           "--plan", plan_path, "--out", out_dir, "--mode", mode, "--assets", assets_dir or ""] + (extra or [])
    log("Running: " + " ".join(cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", bufsize=1)
    result, error, tail = None, None, []

    import threading

    def read_err():
        for line in p.stderr:
            line = line.rstrip()
            if line:
                tail.append(line)
                del tail[:-40]
                log(line)

    th = threading.Thread(target=read_err, daemon=True)
    th.start()
    for line in p.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if msg.get("type") == "progress":
            pct = msg.get("pct") if msg.get("step") in ("render", "preview") else None
            progress("blender", pct, msg.get("message", ""))
        elif msg.get("type") == "done":
            result = msg
        elif msg.get("type") == "error":
            error = msg.get("message")
    code = p.wait()
    th.join(timeout=2)
    if result is None or code != 0:
        detail = error or "\n".join(tail[-12:])
        raise RuntimeError("Blender couldn't render the video.\n" + detail)
    return result


# ================================================================= sound design (synthesised)

SFX_SR = 48000


def _noise(n, rng):
    import numpy as np
    return rng.standard_normal(n).astype("float32")


def _lowpass(x, cutoff_hz):
    """One-pole low-pass; cutoff can be a number or an array (a sweep)."""
    import numpy as np
    c = np.broadcast_to(np.asarray(cutoff_hz, dtype="float32"), x.shape)
    a = 1 - np.exp(-2 * np.pi * c / SFX_SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc += a[i] * (x[i] - acc)
        y[i] = acc
    return y


def _db(v):
    return 10 ** (v / 20)


def sfx_whoosh(rng, length=0.38):
    import numpy as np
    n = int(length * SFX_SR)
    t = np.linspace(0, 1, n, dtype="float32")
    env = np.sin(np.pi * t) ** 2
    sweep = 400 + 5000 * np.sin(np.pi * t)
    x = _lowpass(_noise(n, rng), sweep) * env
    return x / (np.abs(x).max() + 1e-9)


def sfx_boom(rng, length=1.6):
    import numpy as np
    n = int(length * SFX_SR)
    t = np.arange(n, dtype="float32") / SFX_SR
    freq = 35 + 70 * np.exp(-t * 6)
    phase = 2 * np.pi * np.cumsum(freq) / SFX_SR
    body = np.sin(phase) * np.exp(-t * 2.2)
    hit = _lowpass(_noise(n, rng), 1800) * np.exp(-t * 30) * 0.8
    x = np.tanh((body + hit) * 2.2)
    return x / (np.abs(x).max() + 1e-9)


def sfx_riser(rng, length=2.0):
    import numpy as np
    n = int(length * SFX_SR)
    t = np.linspace(0, 1, n, dtype="float32")
    freq = 180 + 700 * t ** 2
    tone = np.sin(2 * np.pi * np.cumsum(freq) / SFX_SR) * 0.4
    air = _lowpass(_noise(n, rng), 300 + 6000 * t ** 2) * 0.8
    x = (tone + air) * t ** 2.2
    return x / (np.abs(x).max() + 1e-9)


def sfx_heartbeat(length):
    import numpy as np
    n = int(length * SFX_SR)
    out = np.zeros(n, dtype="float32")

    def thump(strength):
        m = int(0.16 * SFX_SR)
        t = np.arange(m, dtype="float32") / SFX_SR
        return np.sin(2 * np.pi * (55 + 25 * np.exp(-t * 30)) * t) * np.exp(-t * 26) * strength

    beat = 0.82
    t0 = 0.0
    while t0 < length:
        for off, st in ((0.0, 1.0), (0.24, 0.7)):
            i = int((t0 + off) * SFX_SR)
            th = thump(st)
            out[i:i + len(th)] += th[:max(0, n - i)]
        t0 += beat
        beat = max(0.55, beat * 0.95)   # speeds up toward the reveal
    return out / (np.abs(out).max() + 1e-9)


def sfx_thunder(rng, length=3.0):
    import numpy as np
    n = int(length * SFX_SR)
    t = np.arange(n, dtype="float32") / SFX_SR
    crack = _lowpass(_noise(n, rng), 3000) * np.exp(-t * 9)
    rumble = _lowpass(_noise(n, rng), 120) * np.exp(-t * 0.9) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))
    x = crack * 0.8 + rumble * 3.0
    return x / (np.abs(x).max() + 1e-9)


def sfx_rain(rng, length):
    import numpy as np
    n = int(length * SFX_SR)
    x = _lowpass(_noise(n, rng), 5000) - _lowpass(_noise(n, rng), 400) * 0.5
    return x / (np.abs(x).max() + 1e-9)


def sfx_click(rng):
    import numpy as np
    n = int(0.16 * SFX_SR)
    x = np.zeros(n, dtype="float32")
    for at in (0.0, 0.07):
        i = int(at * SFX_SR)
        m = int(0.025 * SFX_SR)
        x[i:i + m] += _lowpass(_noise(m, rng), 6000) * np.exp(-np.arange(m) / (0.004 * SFX_SR))
    return x / (np.abs(x).max() + 1e-9)


def build_music(timed, total, script, path):
    """A generated suspense bed: low drone, a ticking pulse that speeds up, an eerie high tone,
    and a dark chord after the reveal. Original, so it's always safe to use."""
    import numpy as np
    sr = SFX_SR
    n = int((total + 1) * sr)
    t = np.arange(n, dtype="float32") / sr
    r = reveal_shot(timed, script)
    rv = timed[r]["start"] if r is not None else total * 0.85
    swell = 0.55 + 0.45 * np.clip(t / max(1.0, rv), 0, 1)             # tension rises toward the reveal
    lfo = 0.75 + 0.25 * np.sin(2 * np.pi * 0.11 * t)
    drone = (np.sin(2 * np.pi * 55 * t) + 0.6 * np.sin(2 * np.pi * 82.41 * t + 0.3)
             + 0.35 * np.sin(2 * np.pi * 110.3 * t + 1.1)) * lfo * swell * 0.33
    eerie = np.sin(2 * np.pi * (880 + 6 * np.sin(2 * np.pi * 4.5 * t)) * t) * 0.035 * np.clip((t - rv * 0.5) / max(1, rv * 0.5), 0, 1)
    out = drone + eerie * (t < rv)
    # ticking pulse, faster as the reveal nears
    beat, at = 0.8, 0.4
    tick_len = int(0.09 * sr)
    tt = np.arange(tick_len, dtype="float32") / sr
    tick = (np.sin(2 * np.pi * 70 * tt) * np.exp(-tt * 40)).astype("float32") * 0.5
    while at < rv - 0.2:
        i = int(at * sr)
        out[i:i + tick_len] += tick[:max(0, n - i)]
        prog = at / max(1.0, rv)
        at += beat * (1 - 0.45 * prog)
    # after the reveal: a dark minor chord that fades away
    if r is not None:
        tail = t >= rv
        d = (t - rv) * tail
        chord = (np.sin(2 * np.pi * 73.42 * t) + 0.7 * np.sin(2 * np.pi * 87.31 * t) + 0.5 * np.sin(2 * np.pi * 110 * t))
        out = out * (1 - tail) + tail * chord * np.exp(-d * 0.6) * 0.38
    fade = np.clip((total - t) / 1.2, 0, 1) * np.clip(t / 0.8, 0, 1)
    out = out * fade
    write_wav(path, np.clip(out / (np.abs(out).max() + 1e-9) * 0.8, -1, 1).astype("float32"), sr)
    return path


def first_frame(frames_dir):
    for ext in ("jpg", "png"):
        p = os.path.join(frames_dir, f"f_0001.{ext}")
        if os.path.exists(p):
            return p
    return None


def transition_plan(timed, script):
    """Which cut gets which transition: the script's choice, otherwise new place -> dip through black,
    time card or time words -> glitch, and every few cuts a zoom-through."""
    locs = {l["id"]: l for l in script.get("locations", [])}
    out = []
    for i in range(1, len(timed)):
        s, prev = timed[i], timed[i - 1]
        kind = s.get("transition") or ""
        if not kind:
            txt = f"{s.get('card', '')} {s.get('text', '')} {s.get('narration', '')[:40]}".lower()
            if s.get("card") or re.search(r"\b(next|later|morning|hours?|days?|weeks?|earlier|that night)\b", txt):
                kind = "glitch"
            elif s["location"] != prev["location"]:
                kind = "dip"
            elif s["shot"] == "reveal":
                kind = "cut"      # the reveal has its own white flash
            elif i % 4 == 2:
                kind = "zoom"
            else:
                kind = "cut"
        out.append((s["start"], kind))
    return out


def reveal_shot(timed, script):
    """The climax: the last 'reveal' shot, or the last shot that highlights the culprit."""
    culprit = slug(script.get("culprit")) if script.get("culprit") else None
    idx = None
    for i, s in enumerate(timed):
        if s["shot"] == "reveal" or (culprit and culprit in s.get("highlight", [])):
            idx = i
    return idx


def build_sfx(timed, total, script, path):
    import numpy as np
    rng = np.random.default_rng(7)
    n = int((total + 1) * SFX_SR)
    mix = np.zeros(n, dtype="float32")

    def put(sig, at, gain_db):
        i = max(0, int(at * SFX_SR))
        seg = sig[:max(0, n - i)] * _db(gain_db)
        mix[i:i + len(seg)] += seg

    # room tone under everything
    tone = _lowpass(_noise(n, rng), 180)
    put(tone / (np.abs(tone).max() + 1e-9), 0, -40)
    whoosh = [sfx_whoosh(rng) for _ in range(3)]
    for i, s in enumerate(timed[1:], 1):
        put(whoosh[i % 3], s["start"] - 0.2, -24)
        if s.get("highlight") and s["shot"] in ("closeup", "overhead"):
            put(sfx_click(rng), s["start"] + 0.15, -20)
    weather = {l["id"]: l.get("weather", "clear") for l in script.get("locations", [])}
    for s in timed:   # rain under every shot in a rainy or stormy place
        if weather.get(s["location"]) in ("rain", "storm"):
            put(sfx_rain(rng, s["duration"]), s["start"], -30)
    for tsec in script.get("_thunder", []):
        put(sfx_thunder(rng), tsec, -10)
    r = reveal_shot(timed, script)
    if r is not None:
        at = timed[r]["start"]
        build = max(1.5, min(6.0, at - timed[max(0, r - 3)]["start"]))
        put(sfx_heartbeat(build), at - build, -16)
        put(sfx_riser(rng, min(2.0, at)), max(0, at - min(2.0, at)), -20)
        put(sfx_boom(rng), at, -7)
    write_wav(path, np.clip(mix, -1, 1), SFX_SR)
    return path


# ================================================================= captions + final video

def fit_title(text, width=940, max_size=190, max_lines=3):
    """Wrap and size a title so it always fits inside the 1080 px frame."""
    words, lines, cur = text.split(), [], ""
    limit = 12
    for w in words:
        if cur and len(cur) + 1 + len(w) > limit:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    lines = lines[:max_lines]
    longest = max((len(l) for l in lines), default=1)
    size = int(min(max_size, width / (0.66 * longest)))
    return "\\N".join(lines), size


def label_lines(labels, timed):
    """Callout tags next to the object the camera is studying: a ring on the object, a line, a tag.
    Positions come from Blender at several moments in the shot, so the tag follows a moving camera."""
    out = []
    for lb in labels:
        s = timed[lb["shot"]]
        a = s["start"] + (1.5 if s.get("card") else 0.25)   # wait for a time card to clear
        b = s["start"] + s["duration"] - 0.1
        if b - a < 0.6:
            continue
        pts = lb.get("pts") or [lb["p0"], lb["p1"]]
        if not all(0.06 < x < 0.94 and 0.08 < y < 0.92 for x, y in pts):
            continue
        P = [(x * W, (1 - y) * H) for x, y in pts]
        up = sum(p[1] for p in P) / len(P) > H * 0.42   # tag above the object if it sits low
        dy = -230 if up else 230
        text = lb["text"].upper().replace("{", "(").replace("}", ")")
        seg = (b - a) / (len(P) - 1)
        for i in range(len(P) - 1):
            ta, tb = a + seg * i, a + seg * (i + 1)
            fad = f"\\fad({150 if i == 0 else 0},{150 if i == len(P) - 2 else 0})"
            (X0, Y0), (X1, Y1) = P[i], P[i + 1]
            tx0, tx1 = min(max(X0, 260), W - 260), min(max(X1, 260), W - 260)
            mv = f"\\move({X0:.0f},{Y0:.0f},{X1:.0f},{Y1:.0f})"
            out.append(f"Dialogue: 3,{ass_time(ta)},{ass_time(tb)},LabelDot,,0,0,0,,"
                       f"{{{mv}{fad}\\p1}}m -22 0 b -22 -29 22 -29 22 0 b 22 29 -22 29 -22 0 "
                       f"m -14 0 b -14 18 14 18 14 0 b 14 -18 -14 -18 -14 0{{\\p0}}")
            lx, ly = tx0 - X0, dy + (40 if up else -40)
            length = max(1.0, (lx ** 2 + ly ** 2) ** 0.5)
            nx, ny = -ly / length * 3, lx / length * 3
            out.append(f"Dialogue: 3,{ass_time(ta)},{ass_time(tb)},LabelDot,,0,0,0,,"
                       f"{{{mv}{fad}\\p1}}m {nx:.0f} {ny:.0f} l {lx + nx:.0f} {ly + ny:.0f} "
                       f"l {lx - nx:.0f} {ly - ny:.0f} l {-nx:.0f} {-ny:.0f}{{\\p0}}")
            out.append(f"Dialogue: 4,{ass_time(ta)},{ass_time(tb)},Label,,0,0,0,,"
                       f"{{\\move({tx0:.0f},{Y0 + dy:.0f},{tx1:.0f},{Y1 + dy:.0f}){fad}}}{text}")
    return out


CLUE_COLOR = "&H003C9AFF&"     # orange (ASS colours are &HBBGGRR&)
NAME_COLOR = "&H004DD8FF&"     # warm yellow


def _keyword_sets(script):
    clue, names = set(), set()
    stop = {"the", "a", "an", "of", "her", "his", "mrs", "mr", "ms", "dr", "on", "in"}
    for p in script.get("props", []):
        for w in re.findall(r"[a-z]+", f"{p.get('label', '')} {p.get('type', '').replace('_', ' ')}".lower()):
            if w not in stop and len(w) > 2:
                clue.add(w)
                clue.add(w + "s")
    for c in script.get("characters", []):
        for w in re.findall(r"[a-z]+", f"{c.get('name', '')}".lower()):
            if w not in stop and len(w) > 2 and w not in ("neighbor", "neighbour", "the"):
                names.add(w)
    return clue, names


def story_captions(words, timed, settings):
    """Word-by-word captions: clue words in red, names in yellow, the spoken word pops;
    character lines get the speaker's name above; captions move to the top when the subject is low."""
    script = settings.get("_script") or {}
    focus = settings.get("_focus") or {}
    per_line = max(1, min(5, int(settings.get("wordsPerLine", 3))))
    upper = bool(settings.get("uppercase", True))
    hi = hex_to_ass(settings.get("highlight", "#FFE14D"))
    font = (settings.get("font") or "Arial Black").replace(",", " ")
    size = int(settings.get("fontSize", 86))
    clue, names = _keyword_sets(script)
    smart = settings.get("storySmartCaptions", True)
    char_names = {c["id"]: re.sub(r"^(the)\s+", "", c.get("name", c["id"]), flags=re.I) for c in script.get("characters", [])}
    reveal = settings.get("_reveal")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,70,70,520,1
Style: Speaker,{font},48,&H004DD8FF,&H004DD8FF,&H00000000,&H96000000,-1,0,0,0,100,100,1,0,1,5,2,2,70,70,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    out = []
    ws = [dict(w, text=clean_word(w["text"], upper)) for w in words if w["text"].strip()]
    # group per shot + speaker so a line never mixes narrator and character
    chunks, cur = [], []
    for w in ws:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            if (len(cur) >= per_line or gap > 0.5 or cur[-1]["text"].endswith((".", "?", "!"))
                    or w.get("by") != cur[-1].get("by") or w.get("shot") != cur[-1].get("shot")):
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)

    def color_of(t):
        k = re.sub(r"[^a-z]", "", t.lower())
        if not smart or not k:
            return None
        if k in names:
            return NAME_COLOR
        if k in clue:
            return CLUE_COLOR
        return None

    for ci, chunk in enumerate(chunks):
        si = chunk[0].get("shot")
        pos = ""
        fy = focus.get(str(si)) if si is not None else None
        top = smart and fy is not None and fy[1] < 0.42      # subject sits low in frame: captions go up top
        in_reveal = reveal and reveal[0] <= chunk[0]["start"] < reveal[1]
        if in_reveal:
            pos = "{\\an2\\pos(540,1700)}"
        elif top:
            pos = "{\\an8\\pos(540,330)}"
        nxt = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else None
        for i, w in enumerate(chunk):
            a = w["start"]
            b = chunk[i + 1]["start"] if i + 1 < len(chunk) else min(w["end"] + 0.35, nxt) if nxt else w["end"] + 0.35
            b = max(b, a + 0.05)
            parts = []
            for j, o in enumerate(chunk):
                col = color_of(o["text"])
                if j == i:
                    parts.append(f"{{\\c{col or hi}\\fscx114\\fscy114}}{o['text']}{{\\r}}")
                elif col:
                    parts.append(f"{{\\c{col}}}{o['text']}{{\\r}}")
                else:
                    parts.append(o["text"])
            out.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Caption,,0,0,0,,{pos}{' '.join(parts)}")
        if chunk[0].get("by"):
            a, b = chunk[0]["start"], chunk[-1]["end"] + 0.35
            name = char_names.get(chunk[0]["by"], chunk[0]["by"]).upper()
            spos = pos.replace("pos(540,330)", "pos(540,250)").replace("pos(540,1700)", "pos(540,1600)") if pos else \
                "{\\an2\\pos(540,1290)}"
            out.append(f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Speaker,,0,0,0,,{spos}{name}:")
    return header + "\n".join(out) + "\n"


def card_lines(timed):
    """Full-width time cards ("NEXT MORNING") at the start of a shot."""
    out = []
    for s in timed:
        if s.get("card"):
            a, b = s["start"], s["start"] + min(1.4, s["duration"] - 0.1)
            txt = s["card"].upper().replace("{", "(").replace("}", ")")
            out.append(f"Dialogue: 5,{ass_time(a)},{ass_time(b)},Card,,0,0,0,,{{\\fad(120,220)}}{txt}")
    return out


def story_ass(words, timed, settings):
    ass = story_captions(words, timed, settings)
    title_font = settings.get("storyTitleFont") or "Georgia"
    styles = (f"Style: Title,{title_font},104,&H00F2EDE3,&H00F2EDE3,&H00000000,&H64000000,-1,0,0,0,100,100,2,0,1,"
              f"5,2,8,80,80,300,1\n"
              f"Style: Label,Arial Black,66,&H00FFFFFF,&H00FFFFFF,&H00101010,&HB4101010,-1,0,0,0,100,100,2,0,3,"
              f"14,0,5,40,40,0,1\n"
              f"Style: LabelDot,Arial,20,&H002A2AF0,&H002A2AF0,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,"
              f"0,0,7,0,0,0,1\n"
              f"Style: Card,Arial Black,96,&H00FFFFFF,&H00FFFFFF,&H00000000,&HC8000000,-1,0,0,0,100,100,4,0,3,"
              f"60,0,5,0,0,0,1\n"
              f"Style: Reveal,{title_font},230,&H002A2AF0,&H002A2AF0,&H00000000,&H96000000,-1,0,0,0,100,100,4,0,1,"
              f"9,5,8,60,60,330,1\n")
    if "Style: Title" not in ass:
        ass = ass.replace("\n[Events]", styles + "\n[Events]", 1)
    lines = []
    rv = settings.get("_reveal")
    if rv:
        a, b, name = rv
        text, size = fit_title(name.upper())
        lines.append(f"Dialogue: 2,{ass_time(a + 0.35)},{ass_time(b)},Reveal,,0,0,0,,"
                     f"{{\\fs{size}\\fad(120,200)\\fscx118\\fscy118\\t(0,250,\\fscx100\\fscy100)}}{text}")
    for s in timed:
        if s.get("text"):
            a, b = s["start"] + 0.1, s["start"] + s["duration"] - 0.1
            txt = s["text"].upper().replace("{", "(").replace("}", ")")
            lines.append(f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Title,,0,0,0,,{{\\fad(180,180)}}{txt}")
    return ass + "\n".join(lines) + ("\n" if lines else "")


def choose_music(assets_dir, script):
    folder = os.path.join(assets_dir or "", "music")
    if not assets_dir or not os.path.isdir(folder):
        return None
    files = [f for f in sorted(os.listdir(folder)) if f.lower().endswith((".mp3", ".wav", ".m4a", ".ogg", ".flac"))]
    if not files:
        return None
    moods = {l["mood"] for l in script["locations"]}
    prefs = ["mystery", "tense", "dark", "suspense", "noir", "crime"] + list(moods)
    for p in prefs:
        for f in files:
            if p in f.lower():
                return os.path.join(folder, f)
    return os.path.join(folder, files[0])


def compose(ffmpeg, work, frames_pattern, narration_wav, music, ass_name, timed, total, out_path, settings):
    vf = [f"scale={W}:{H}:flags=lanczos"]
    if settings.get("storyGrade", True):
        vf.append("curves=all='0/0 0.22/0.18 0.78/0.82 1/1'")   # gentle filmic contrast
        moods = {l["id"]: l["mood"] for l in settings.get("_locations", [])}
        for s in timed:
            a, b = s["start"], s["start"] + s["duration"]
            for f in GRADES.get(moods.get(s["location"], "night"), []):
                vf.append(f"{f}:enable='between(t,{a:.2f},{b:.2f})'")
    for s in timed:
        if s.get("flashback"):
            a, b = s["start"], s["start"] + s["duration"]
            vf.append(f"hue=s=0:enable='between(t,{a:.2f},{b:.2f})'")
            vf.append(f"curves=preset=lighter:enable='between(t,{a:.2f},{b:.2f})'")
    rv = settings.get("_reveal")
    if rv:   # the culprit: red tint over the reveal (after the flash)
        a, b = rv[0] + 0.3, rv[1]
        vf.append(f"colorbalance=rs=0.22:rm=0.12:bs=-0.06:bm=-0.04:enable='between(t,{a:.2f},{b:.2f})'")
        vf.append(f"eq=saturation=0.75:contrast=1.08:enable='between(t,{a:.2f},{b:.2f})'")
    if settings.get("storyTransitions", True):
        tp = transition_plan(timed, {"locations": settings.get("_locations", [])})
        zooms = [c for c, k in tp if k == "zoom"]
        if zooms:
            z = "+".join(f"0.22*max(0,1-abs(t-{c:.2f})/0.2)" for c in zooms)
            vf.append(f"scale=w='trunc(iw*(1+{z})/2)*2':h='trunc(ih*(1+{z})/2)*2':eval=frame")
            vf.append(f"crop={W}:{H}")
        bright = [f"-0.92*max(0,1-abs(t-{c:.2f})/0.24)" for c, k in tp if k == "dip"] + \
                 [f"0.75*max(0,1-abs(t-{c:.2f})/0.12)" for c, k in tp if k == "flash"]
        if bright:
            vf.append(f"eq=brightness='{'+'.join(bright)}':eval=frame")
        for c, k in tp:
            if k == "glitch":
                vf.append(f"rgbashift=rh=-16:bh=16:gv=6:enable='between(t,{c - 0.05:.2f},{c + 0.22:.2f})'")
                vf.append(f"noise=alls=28:allf=t:enable='between(t,{c - 0.05:.2f},{c + 0.18:.2f})'")
    vf.append("vignette=angle=PI/5")
    if settings.get("storyGrain", False):  # off by default: grain makes files huge
        vf.append("noise=alls=5:allf=t")
    if settings.get("storyProgress", True):
        vf.append(f"drawbox=x=0:y=0:w='iw*t/{total:.3f}':h=12:color=0xE0262D@0.95:t=fill")
    post = ([f"subtitles={ass_name}"] if ass_name else []) + ["format=yuv420p"]
    ff = settings.get("_first_frame")
    if ff:
        post = [p for p in post if p != "format=yuv420p"] or ["null"]
        post_after = f"[vlp];[{{FF}}:v]scale={W}:{H},format=rgba,fade=t=in:st={total - 0.5:.2f}:d=0.5:alpha=1[ffa];" \
                     f"[vlp][ffa]overlay=enable='gte(t,{total - 0.5:.2f})',format=yuv420p"
    else:
        post_after = ""
    if rv:   # white flash on the reveal cut
        a = rv[0]
        graph = (f"[0:v]{','.join(vf)}[vp];"
                 f"color=c=white:s={W}x{H}:r={FPS}:d={total + 1:.2f},format=rgba,"
                 f"fade=t=out:st={a:.2f}:d=0.35:alpha=1[wf];"
                 f"[vp][wf]overlay=enable='between(t,{max(0, a - 0.01):.2f},{a + 0.36:.2f})'[vf2];"
                 f"[vf2]{','.join(post)}{post_after}[v];")
    else:
        graph = f"[0:v]{','.join(vf + post)}{post_after}[v];"
    cmd = [get_ffmpeg() if not ffmpeg else ffmpeg, "-hide_banner", "-y",
           "-framerate", str(FPS), "-i", frames_pattern, "-i", narration_wav]
    mixes = []
    if ff:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", ff]
        graph = graph.replace("{FF}", str(len([c for c in cmd if c == "-i"]) - 1))
    a_base = len([c for c in cmd if c == "-i"])   # index of the next audio input
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
        vol = float(settings.get("musicVolume", 0.22))
        fade_at = max(0.0, total - 1.5)
        graph += (f"[1:a]aresample=48000,asplit=2[n1][n2];"
                  f"[{a_base}:a]aresample=48000,volume={vol},afade=t=in:d=0.8,afade=t=out:st={fade_at:.2f}:d=1.5[m];"
                  f"[m][n1]sidechaincompress=threshold=0.02:ratio=8:attack=15:release=400[md];")
        mixes = ["[n2]", "[md]"]
    else:
        graph += "[1:a]aresample=48000[n2];"
        mixes = ["[n2]"]
    sfx = settings.get("_sfx")
    if sfx and os.path.exists(sfx):
        cmd += ["-i", sfx]
        graph += f"[{a_base + (1 if music else 0)}:a]aresample=48000[fx];"
        mixes.append("[fx]")
    # amix keeps the balance between voice, music and effects; loudnorm brings it to YouTube's level
    graph += (f"{''.join(mixes)}amix=inputs={len(mixes)}:duration=first:dropout_transition=0,"
              f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    cmd += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", os.path.abspath(out_path)]
    err_path = os.path.join(work, "ffmpeg_errors.txt")
    with open(err_path, "w", encoding="utf-8", errors="replace") as err:
        p = subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE, stderr=err, text=True,
                             encoding="utf-8", errors="replace")
        for line in p.stdout:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line.strip())
            if m and total:
                progress("finish", int(m.group(1)) / 1e6 / total * 100, "Adding voice, music and captions")
        code = p.wait()
    if code != 0:
        with open(err_path, encoding="utf-8", errors="replace") as f:
            raise RuntimeError("FFmpeg couldn't finish the video.\n" + f.read()[-1500:])


# ================================================================= commands

def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def cmd_ideas_prompt(a):
    hist = load_history(a.history)
    emit("done", prompt=ideas_prompt(hist, a.niche or DEFAULT_NICHE))


DEFAULT_NICHE = ("short 3D-animated crime mysteries where the narrator walks viewers through a robbery or "
                 "murder and the last seconds reveal a culprit nobody expected.")


def cmd_parse_ideas(a):
    try:
        ideas = normalize_ideas(extract_json(read_text(a.reply_file)))
    except ValueError as e:
        emit("error", message=str(e), retry=True)
        sys.exit(2)
    emit("done", ideas=ideas)


def cmd_record(a):
    hist = load_history(a.history)
    idea = json.loads(a.idea)
    hist.setdefault("ideas", []).append({"title": idea.get("title"), "logline": idea.get("logline"),
                                         "decision": a.decision, "at": dt.datetime.now().isoformat(timespec="seconds")})
    save_history(a.history, hist)
    emit("done", count=len(hist["ideas"]))


def batch_script_prompt(ideas, assets, loop=True):
    """One prompt that asks Claude for several full scripts at once (batch mode)."""
    one = script_prompt(ideas[0], assets, loop)
    head, _, rest = one.partition("THE BUILDING BLOCKS")
    rules, _, schema = rest.partition("Reply with ONLY this JSON in one code block:")
    return (f"Write the full shot-by-shot scripts for these {len(ideas)} minimalist 3D crime-mystery YouTube Shorts.\n"
            f"Each story is separate: its own characters, sets and props.\n\n"
            f"THE IDEAS\n{json.dumps(ideas, ensure_ascii=False, indent=1)}\n\n"
            f"THE BUILDING BLOCKS{rules}"
            f"Reply with ONLY this JSON in one code block: {{\"stories\": [ script 1, script 2, ... ]}}, "
            f"where each script has exactly this shape:{schema}")


def prompt_assets(assets_dir):
    """What the script prompt is told about the user's files: models with who they can play,
    and the animations that were recognised (by their app name, whatever the file is called)."""
    have = scan_assets(assets_dir)
    have["characters"] = describe_models(assets_dir)
    have["animations"] = sorted(find_animations(assets_dir))
    return have


def cmd_script_prompt(a):
    ensure_assets_folder(a.assets_dir)
    idea = json.loads(read_text(a.idea_file))
    loop = not a.no_loop
    if isinstance(idea, list):
        if len(idea) == 1:
            idea = idea[0]
        else:
            emit("done", prompt=batch_script_prompt(idea, prompt_assets(a.assets_dir), loop), batch=len(idea))
            return
    emit("done", prompt=script_prompt(idea, prompt_assets(a.assets_dir), loop))


def _report(script, assets_dir):
    secs = sum(max(MIN_SHOT, LEAD + (len(s["narration"].split()) + sum(len(l["text"].split()) for l in s.get("lines", [])))
                   / WORDS_PER_SECOND + TAIL) for s in script["shots"])
    return {"shots": len(script["shots"]), "words": script["words"], "seconds": round(secs + LAST_HOLD),
            "assets": asset_report(script, assets_dir)}


def cmd_parse_script(a):
    try:
        data = extract_json(read_text(a.reply_file))
    except ValueError as e:
        emit("error", message=str(e), retry=True)
        sys.exit(2)
    if isinstance(data, dict) and isinstance(data.get("stories"), list):
        out = []
        base, ext = os.path.splitext(a.out_file)
        for i, raw in enumerate(data["stories"]):
            try:
                script, warnings = normalize_script(raw)
            except ValueError as e:
                out.append({"error": f"Story {i + 1}: {e}"})
                continue
            f = f"{base}-{i + 1}{ext}"
            with open(f, "w", encoding="utf-8") as fh:
                json.dump(script, fh, ensure_ascii=False, indent=1)
            out.append({"scriptFile": f, "script": script, "warnings": warnings, "report": _report(script, a.assets_dir)})
        if not any("scriptFile" in o for o in out):
            emit("error", message="None of the stories in Claude's reply could be read. Paste the whole reply again.",
                 retry=True)
            sys.exit(2)
        emit("done", batch=out)
        return
    try:
        script, warnings = normalize_script(data)
    except ValueError as e:
        emit("error", message=str(e), retry=True)
        sys.exit(2)
    with open(a.out_file, "w", encoding="utf-8") as f:
        json.dump(script, f, ensure_ascii=False, indent=1)
    emit("done", script=script, warnings=warnings, scriptFile=a.out_file, report=_report(script, a.assets_dir))


def cmd_voice_setup(a):
    ensure_voice_model(a.models_dir)
    emit("done", message="Voice ready")


def cmd_templates(a):
    out = os.path.join(a.assets_dir, "sets", "_templates")
    if not a.blender or not os.path.exists(a.blender):
        raise RuntimeError("Blender wasn't found. Press 'Find' next to Blender first.")
    cmd = [a.blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", BLENDER_SCRIPT, "--",
           "--template", out]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0 or not os.path.isdir(out):
        raise RuntimeError("Blender couldn't make the templates.\n" + p.stderr[-1500:])
    emit("done", folder=out)


def _story_folder(out_dir, title):
    date = dt.date.today().isoformat()
    base = os.path.join(out_dir, "3D Stories")
    folder = unique_path(base, f"{date}_{safe_name(title)}", "")
    os.makedirs(folder, exist_ok=True)
    return folder


def prepare(a, settings, script, work, mode):
    """Voice, timing, looks, Blender plan and captions. Everything is saved in `work`
    (state.json) so a saved Blender project can be rendered later."""
    import numpy as np
    os.makedirs(work, exist_ok=True)
    shots = script["shots"]
    sr = 24000
    if mode == "preview":
        durations = [len(s["narration"].split()) / WORDS_PER_SECOND for s in shots]
        clips = None
    else:
        progress("voice", 0, "Loading the narrator voice")
        kokoro = load_voice(a.models_dir)
        voice = settings.get("storyVoice") or "am_michael"
        speed = float(settings.get("storySpeed") or 1.05)
        voices = cast_voices(script, voice) if settings.get("storyCharVoices", True) else {}
        gap = np.zeros(int(0.18 * sr), "float32")
        clips, durations, segs = [], [], []
        for i, s in enumerate(shots):
            parts, seg, t = [], [], 0.0
            if s["narration"]:
                n = speak(kokoro, s["narration"], voice, speed)[0]
                parts.append(n)
                seg.append({"text": s["narration"], "start": 0.0, "end": len(n) / sr, "by": None})
                t = len(n) / sr
            for ln in s.get("lines", []):
                if ln["by"] not in voices and not settings.get("storyCharVoices", True):
                    continue
                v = voices.get(ln["by"], voice)
                c = speak(kokoro, ln["text"], v, speed)[0]
                if parts:
                    parts.append(gap)
                    t += len(gap) / sr
                parts.append(c)
                seg.append({"text": ln["text"], "start": t, "end": t + len(c) / sr, "by": ln["by"]})
                t += len(c) / sr
            samples = np.concatenate(parts) if parts else np.zeros(0, "float32")
            clips.append(samples)
            durations.append(len(samples) / sr)
            segs.append(seg)
            progress("voice", (i + 1) / len(shots) * 100, f"Recording line {i + 1} of {len(shots)}")
    timed, total = build_timeline(script, durations)

    fx = {"fog": settings.get("storyFog", True), "glow": settings.get("storyGlow", True),
          "motion_blur": settings.get("storyMotionBlur", True),
          "handheld": 1.0 if settings.get("storyHandheld", False) else 0.0,
          "camera_motion": {"calm": 0.6, "normal": 1.0, "dynamic": 1.45}.get(settings.get("storyCameraMotion", "normal"), 1.0),
          "name_tags": bool(settings.get("storyNameTags", False))}
    surfaces, hdri, used = ({}, None, [])
    if settings.get("storyTextures", True):
        surfaces, hdri, used = fetch_looks(script, a.models_dir, script["title"], settings.get("storyTextureRes", "1k"))
    cast = cast_characters(script, a.assets_dir)
    anims = find_animations(a.assets_dir) if cast else {}
    storm = {l["id"] for l in script["locations"] if l.get("weather") == "storm"}
    thunder, last = [], -99.0
    for s_ in timed:
        if s_["location"] in storm and s_["start"] - last > 5.5 and s_["duration"] > 1.2:
            last = s_["start"] + 0.5
            thunder.append(round(last, 2))
    plan = dict(script, shots=timed, total_frames=int(round(total * FPS)), fx=fx, surfaces=surfaces, hdri=hdri,
                cast=cast, animations=anims, action_anims=ACTION_ANIMS, thunder=thunder,
                samples=int(settings.get("storySamples", 48)),
                resolution_percent=settings.get("storyTestPercent"), samples_override=settings.get("storyTestSamples"))
    plan_path = os.path.join(work, "plan.json")
    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    r = reveal_shot(timed, script)
    reveal = None
    if r is not None:
        culprit = next((c for c in script["characters"] if c["id"] == slug(script.get("culprit"))), None)
        name = re.sub(r"^(the)\s+", "", (culprit or {}).get("name", ""), flags=re.I) if culprit else ""
        reveal = [timed[r]["start"], timed[r]["start"] + timed[r]["duration"], name]
    segs = locals().get("segs") or [[] for _ in timed]
    state = {"script": script, "timed": timed, "total": total, "durations": durations, "used": used,
             "plan": plan_path, "wav": None, "ass": None, "reveal": reveal, "thunder": thunder}
    if mode == "preview":
        return state

    track = np.zeros(int((total + 0.5) * sr), dtype="float32")
    for s, samples in zip(timed, clips):
        at = int(s["audio_at"] * sr)
        track[at:at + len(samples)] += samples[:max(0, len(track) - at)]
    wav = os.path.join(work, "narration.wav")
    write_wav(wav, track, sr)
    state["wav"] = wav

    progress("voice", None, "Timing the captions")
    words = []
    for si, (s, seg) in enumerate(zip(timed, segs)):
        for g in seg:
            for w in proportional_words(g["text"], s["audio_at"] + g["start"], s["audio_at"] + g["end"]):
                words.append(dict(w, shot=si, by=g["by"]))
    if words and settings.get("storyAlign", True):
        aligned = align_with_whisper(wav, [dict(w) for w in words], a.models_dir, settings.get("model", "small"))
        for w, al in zip(words, aligned):
            w["start"], w["end"] = al["start"], al["end"]
    state["words"] = words
    state["ass"] = "story.ass" if settings.get("captions", True) and words else None
    with open(os.path.join(work, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    return state


def frame_pattern(frames_dir):
    """f_%04d.jpg for new renders; f_%04d.png for anything rendered by older versions."""
    try:
        names = os.listdir(frames_dir)
    except OSError:
        names = []
    return "f_%04d.png" if any(n.endswith(".png") for n in names) and not any(
        n.endswith(".jpg") for n in names) else "f_%04d.jpg"


def finish_video(state, work, frames_dir, folder, settings, assets_dir):
    script, timed, total = state["script"], state["timed"], state["total"]
    out_path = unique_path(folder, safe_name(script["title"]), ".mp4")
    music = choose_music(assets_dir, script) if settings.get("storyMusic", True) else None
    gen = settings.get("storyGenMusic", "auto")
    if gen == "always" or (gen == "auto" and not music):
        progress("finish", None, "Composing suspense music")
        music = build_music(timed, total, script, os.path.join(work, "music.wav"))
    extra = {"_locations": script["locations"], "_reveal": state.get("reveal") if settings.get("storyReveal", True) else None,
             "_first_frame": first_frame(frames_dir) if settings.get("storyLoop", True) else None}
    lab_path = os.path.join(os.path.dirname(state["plan"]), "labels.json")
    labels, focus = [], {}
    if os.path.exists(lab_path):
        with open(lab_path, encoding="utf-8") as f:
            lab = json.load(f)
        labels = lab.get("labels", []) if isinstance(lab, dict) else lab
        focus = lab.get("focus", {}) if isinstance(lab, dict) else {}
    if state.get("ass"):
        rv = state.get("reveal") if settings.get("storyReveal", True) and state.get("reveal") and state["reveal"][2] else None
        ass = story_ass(state.get("words", []), timed, dict(settings, _reveal=rv, _focus=focus, _script=script))
        extra_lines = label_lines(labels, timed) if settings.get("storyLabels", True) else []
        extra_lines += card_lines(timed)
        with open(os.path.join(work, state["ass"]), "w", encoding="utf-8") as f:
            f.write(ass + "\n".join(extra_lines) + ("\n" if extra_lines else ""))
    if settings.get("storySfx", True):
        progress("finish", None, "Adding sound effects")
        extra["_sfx"] = build_sfx(timed, total, dict(script, _thunder=state.get("thunder", [])),
                                  os.path.join(work, "sfx.wav"))
    compose(None, work, os.path.join(frames_dir, frame_pattern(frames_dir)), state["wav"], music, state.get("ass"),
            timed, total, out_path, dict(settings, **extra))
    used = state.get("used") or []
    with open(os.path.join(folder, "upload_info.txt"), "w", encoding="utf-8") as f:
        f.write(f"TITLE\n{script['youtube_title'] or script['title']}\n\n"
                f"DESCRIPTION\n{script['description']}\n\n{' '.join(script['hashtags'])}\n\n"
                f"----\nStory: {script['title']}\nCulprit: {script.get('culprit')}\n"
                f"Twist: {script.get('twist_explained')}\nLength: {round(total)} s"
                + (f"\nMusic: {os.path.basename(music)}" if music else "")
                + (f"\nTextures/HDRI (CC0, Poly Haven): {', '.join(used)}" if used else "") + "\n\nNARRATION\n"
                + "\n".join(f"{i + 1:02d}. [{s['shot']}] {s['narration']}" for i, s in enumerate(timed)) + "\n")
    with open(os.path.join(folder, "script.json"), "w", encoding="utf-8") as f:
        json.dump(script, f, ensure_ascii=False, indent=1)
    progress("finish", 100, "Saved")
    return out_path


def cmd_make(a):
    settings = json.loads(a.settings or "{}")
    with open(a.script_file, encoding="utf-8") as f:
        script, _ = normalize_script(json.load(f))
    mode = a.mode

    if mode == "preview":
        state = prepare(a, settings, script, a.work_dir, mode)
        out = os.path.join(a.work_dir, "stills")
        shutil.rmtree(out, ignore_errors=True)
        progress("blender", None, "Building the 3D scene")
        res = run_blender(a.blender, state["plan"], out, "preview", a.assets_dir)
        emit("done", preview=True, stills=res.get("stills", []), title=script["title"],
             shots=[s["narration"] for s in state["timed"]], seconds=round(state["total"]))
        return

    if mode == "project":
        # Build and save an editable Blender project; render later with render-project.
        folder = _story_folder(a.out_dir, script["title"])
        work = os.path.join(folder, "project")
        state = prepare(a, settings, script, work, mode)
        blend = os.path.join(work, safe_name(script["title"]) + ".blend")
        progress("blender", None, "Building the Blender project")
        run_blender(a.blender, state["plan"], os.path.join(work, "frames"), "final", a.assets_dir,
                    extra=["--save-blend", blend, "--build-only", "--sound", state["wav"] or ""])
        state["blend"] = blend
        with open(os.path.join(work, "state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        progress("blender", 100, "Project saved")
        emit("done", project=True, blend=blend, projectDir=work, folder=folder, title=script["title"],
             seconds=round(state["total"]))
        return

    state = prepare(a, settings, script, a.work_dir, mode)
    frames_dir = os.path.join(a.work_dir, "frames")
    shutil.rmtree(frames_dir, ignore_errors=True)
    progress("blender", None, "Building the 3D scene")
    run_blender(a.blender, state["plan"], frames_dir, "draft" if mode == "draft" else "final", a.assets_dir,
                frames=int(round(state["total"] * FPS)))
    folder = _story_folder(a.out_dir, script["title"])
    out_path = finish_video(state, a.work_dir, frames_dir, folder, settings, a.assets_dir)
    if not settings.get("keepWorkFiles"):
        shutil.rmtree(a.work_dir, ignore_errors=True)
    emit("done", file=out_path, files=[out_path], folder=folder, count=1, title=script["title"])


def cmd_render_project(a):
    """Render a saved (and maybe edited) Blender project, then add voice, captions and music."""
    settings = json.loads(a.settings or "{}")
    work = a.project_dir
    state_path = os.path.join(work, "state.json")
    if not os.path.exists(state_path):
        # they may have picked the story folder instead of its project folder
        if os.path.exists(os.path.join(work, "project", "state.json")):
            work = os.path.join(work, "project")
            state_path = os.path.join(work, "state.json")
        else:
            raise RuntimeError("That folder isn't a Reel Studio Blender project (no state.json). Pick the story's "
                               "folder from '3D Stories'.")
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    blend = state.get("blend")
    if not blend or not os.path.exists(blend):
        raise RuntimeError("The .blend file in this project is missing. Keep it in the project folder with its "
                           "original name.")
    frames_dir = os.path.join(work, "frames")
    shutil.rmtree(frames_dir, ignore_errors=True)
    progress("blender", None, "Opening your Blender project")
    run_blender(a.blender, state["plan"], frames_dir, "final", a.assets_dir,
                extra=["--render-existing", "--blend", blend], frames=int(round(state["total"] * FPS)))
    folder = os.path.dirname(work)
    out_path = finish_video(state, work, frames_dir, folder, settings, a.assets_dir)
    shutil.rmtree(frames_dir, ignore_errors=True)
    emit("done", file=out_path, files=[out_path], folder=folder, count=1, title=state["script"]["title"])


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("ideas-prompt")
    s.add_argument("--history", required=True)
    s.add_argument("--niche", default="")
    s = sub.add_parser("parse-ideas")
    s.add_argument("--reply-file", required=True)
    s = sub.add_parser("record")
    s.add_argument("--history", required=True)
    s.add_argument("--idea", required=True)
    s.add_argument("--decision", choices=["accepted", "rejected"], required=True)
    s = sub.add_parser("script-prompt")
    s.add_argument("--idea-file", required=True)
    s.add_argument("--assets-dir", default="")
    s.add_argument("--no-loop", action="store_true")
    s = sub.add_parser("parse-script")
    s.add_argument("--reply-file", required=True)
    s.add_argument("--out-file", required=True)
    s.add_argument("--assets-dir", default="")
    s = sub.add_parser("voice-setup")
    s.add_argument("--models-dir", required=True)
    s = sub.add_parser("templates")
    s.add_argument("--assets-dir", required=True)
    s.add_argument("--blender", default="")
    s = sub.add_parser("make")
    s.add_argument("--script-file", required=True)
    s.add_argument("--work-dir", required=True)
    s.add_argument("--out-dir", required=True)
    s.add_argument("--models-dir", required=True)
    s.add_argument("--assets-dir", default="")
    s.add_argument("--blender", default="")
    s.add_argument("--settings", default="{}")
    s.add_argument("--mode", choices=["preview", "draft", "final", "project"], default="final")
    s = sub.add_parser("render-project")
    s.add_argument("--project-dir", required=True)
    s.add_argument("--models-dir", default="")
    s.add_argument("--assets-dir", default="")
    s.add_argument("--blender", default="")
    s.add_argument("--settings", default="{}")
    a = ap.parse_args()
    handlers = {"ideas-prompt": cmd_ideas_prompt, "parse-ideas": cmd_parse_ideas, "record": cmd_record,
                "script-prompt": cmd_script_prompt, "parse-script": cmd_parse_script,
                "voice-setup": cmd_voice_setup, "make": cmd_make,
                "templates": cmd_templates, "render-project": cmd_render_project}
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
