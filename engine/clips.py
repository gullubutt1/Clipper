"""
Clip picking that tries to make every clip make sense on its own.

Rules:
  * Work in whole sentences, never Whisper's arbitrary chunks.
  * Find where one story/topic ends and the next begins (pauses + a sharp change in
    vocabulary), and never let a clip cross that line.
  * A clip may not start on a word that needs earlier context ("and", "so", "this means"...)
    and must end on a finished sentence.
  * A clip that covers a whole story from its first sentence to its last scores highest.
"""

import math
import re

ENDS = (".", "?", "!", "۔", "؟")

STOPWORDS = set("""
a an the and or but so if then than that this these those there here is are was were be been being
am do does did doing have has had having i me my we our you your he him his she her it its they them
their what which who whom whose when where why how all any both each few more most other some such
no nor not only own same too very can will just don should now also into onto from with without about
above below over under again further once to of in on at by for up down out off as until while because
would could might must shall may get got gets like one two really even still well yeah okay going
""".split())

# Starting a clip on these words almost always means "you missed the previous sentence".
DANGLING_START = {
    "and", "but", "so", "because", "or", "then", "also", "which", "plus", "although", "though",
    "however", "therefore", "meaning", "leaving", "making", "causing", "while", "otherwise",
    "instead", "anyway", "besides", "afterwards", "after", "unless", "until", "since", "nor",
}
DANGLING_PHRASES = (
    "this means", "that means", "which means", "that's why", "this is why", "in other words",
    "on top of that", "not only", "as a result", "even so", "after that", "because of this",
    "because of that", "would it still", "would it", "well,", "but then",
)
# Pronouns pointing back at something said before. Fine at a story start, risky elsewhere.
BACK_REFERENCE = {"he", "she", "it", "they", "this", "that", "these", "those", "his", "her",
                  "their", "its", "him", "them"}

HOOK_WORDS = {
    "how", "why", "what", "imagine", "secret", "mistake", "never", "always", "stop", "best",
    "worst", "truth", "nobody", "everyone", "you", "your", "biggest", "if", "ever", "first",
    "weird", "strange", "craziest", "dangerous", "deadliest", "actually", "wrong", "world",
}


# ------------------------------------------------------------------ sentences

def build_sentences(segs):
    """Split the transcript into real sentences using Whisper's word timings."""
    words = [w for s in segs for w in s.get("words", [])]
    sentences = []
    if not words:  # no word timings: fall back to segments
        for s in segs:
            sentences.append({"start": s["start"], "end": s["end"], "text": s["text"].strip(), "words": []})
        return _number(sentences)

    cur = []
    for k, w in enumerate(words):
        cur.append(w)
        token = w["text"].strip()
        nxt = words[k + 1] if k + 1 < len(words) else None
        gap = (nxt["start"] - w["end"]) if nxt else 99
        if token.endswith(ENDS) or gap > 1.2 or len(cur) >= 60:
            sentences.append({
                "start": cur[0]["start"], "end": cur[-1]["end"],
                "text": "".join(x["text"] for x in cur).strip(), "words": cur,
            })
            cur = []
    if cur:
        sentences.append({"start": cur[0]["start"], "end": cur[-1]["end"],
                          "text": "".join(x["text"] for x in cur).strip(), "words": cur})
    return _number(sentences)


def _number(sentences):
    for i, s in enumerate(sentences):
        s["id"] = i
    return sentences


def _tokens(text):
    out = []
    for t in re.findall(r"[^\W\d_]+", text.lower()):
        if len(t) < 3 or t in STOPWORDS:
            continue
        if len(t) > 4 and t.endswith("s"):
            t = t[:-1]
        out.append(t)
    return out


def _cosine(a, b):
    if not a or not b:
        return 0.0
    ca, cb = {}, {}
    for t in a:
        ca[t] = ca.get(t, 0) + 1
    for t in b:
        cb[t] = cb.get(t, 0) + 1
    dot = sum(v * cb.get(k, 0) for k, v in ca.items())
    na = math.sqrt(sum(v * v for v in ca.values()))
    nb = math.sqrt(sum(v * v for v in cb.values()))
    return dot / (na * nb) if na and nb else 0.0


# ------------------------------------------------------------------ topics

EMBED_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # ~220 MB, 50+ languages


def embed_sentences(sentences, cache_dir):
    """Meaning vectors for each sentence via a small local model. None if unavailable."""
    try:
        from fastembed import TextEmbedding
        model = TextEmbedding(model_name=EMBED_MODEL, cache_dir=cache_dir)
        return [list(map(float, v)) for v in model.embed([s["text"] for s in sentences])]
    except Exception as e:  # missing package, download failure, etc.
        import sys
        sys.stderr.write(f"Meaning model unavailable, using word overlap instead: {e}\n")
        return None


def _vec_cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _mean_vec(vs):
    n = len(vs)
    return [sum(col) / n for col in zip(*vs)] if vs else []


def find_topic_breaks(sentences, vectors=None, window=3):
    """
    Return the set of sentence indexes that START a new story/topic.
    Compares the few sentences before each gap with the few after it (by meaning when a
    vector model is available, otherwise by shared words) and adds long pauses.
    """
    n = len(sentences)
    if n < 4:
        return {0}
    sims = []
    if vectors:
        for g in range(n - 1):
            left = _mean_vec(vectors[max(0, g - window + 1): g + 1])
            right = _mean_vec(vectors[g + 1: g + 1 + window])
            sims.append(_vec_cos(left, right))
    else:
        toks = [_tokens(s["text"]) for s in sentences]
        for g in range(n - 1):
            left = [t for s in toks[max(0, g - window + 1): g + 1] for t in s]
            right = [t for s in toks[g + 1: g + 1 + window] for t in s]
            sims.append(_cosine(left, right))

    depths = []
    for g in range(len(sims)):
        lp = max(sims[max(0, g - 2): g + 1])
        rp = max(sims[g: g + 3])
        depths.append(lp + rp - 2 * sims[g])
    mean = sum(depths) / len(depths)
    std = math.sqrt(sum((d - mean) ** 2 for d in depths) / len(depths))
    low_sim = (sorted(sims)[len(sims) // 4]) if sims else 0  # bottom quarter

    breaks = {0}
    shifts = []
    for g in range(len(sims)):
        pause = sentences[g + 1]["start"] - sentences[g]["end"]
        if pause > 2.0:
            breaks.add(g + 1)            # a long silence always separates stories
            continue
        is_valley = sims[g] <= min(sims[max(0, g - 1): g + 2])
        if is_valley and sims[g] <= low_sim and depths[g] > mean + 0.3 * std:
            shifts.append((depths[g], g + 1))
    # topic shifts: strongest first, stories at least 3 sentences long
    for _, idx in sorted(shifts, reverse=True):
        if idx > 2 and all(abs(idx - b) > 2 for b in breaks):
            breaks.add(idx)
    return breaks


# ------------------------------------------------------------------ checks

def first_words(text, n=3):
    return re.findall(r"[\w']+", text.lower())[:n]


def dangling_start(text):
    low = text.lower().strip().lstrip("\"'“‘-–— ")
    fw = first_words(low, 1)
    if not fw:
        return True
    if fw[0] in DANGLING_START:
        return True
    return any(low.startswith(p) for p in DANGLING_PHRASES)


def finished(text):
    t = text.strip().rstrip("\"'”’)")
    return t.endswith(ENDS)


def explain_problems(clip_sentences, breaks):
    """Human-readable reasons a clip may not make sense (used in clips.txt)."""
    issues = []
    first, last = clip_sentences[0], clip_sentences[-1]
    if dangling_start(first["text"]):
        issues.append("starts mid-thought")
    elif first_words(first["text"], 1) and first_words(first["text"], 1)[0] in BACK_REFERENCE \
            and first["id"] not in breaks:
        issues.append("opens with a pronoun that may need earlier context")
    if not finished(last["text"]):
        issues.append("ends mid-sentence")
    if any(s["id"] in breaks for s in clip_sentences[1:]):
        issues.append("covers two different stories")
    return issues


# ------------------------------------------------------------------ picking

def _score(group, breaks, topic_end_ids):
    start, end = group[0]["start"], group[-1]["end"]
    dur = max(0.1, end - start)
    n_words = sum(len(s["words"]) or len(s["text"].split()) for s in group)
    density = min(3.5, n_words / dur)
    silence = sum(max(0.0, b["start"] - a["end"] - 0.8) for a, b in zip(group, group[1:]))

    first = group[0]["text"]
    fw = first_words(first, 12)
    hook = 0.0
    if "?" in first or "؟" in first:
        hook += 0.5
    hook += min(0.6, 0.2 * sum(1 for w in fw if w in HOOK_WORDS))

    story = 0.0
    if group[0]["id"] in breaks:
        story += 1.2                      # starts where a story starts
    elif fw and fw[0] in BACK_REFERENCE:
        story -= 0.8                      # "He was..." with no idea who "he" is
    if group[-1]["id"] in topic_end_ids:
        story += 0.9                      # ends where the story ends (the payoff)

    return density * 0.5 + hook + story - 0.4 * silence


def pick_clips(sentences, count, min_len, max_len, total, vectors=None):
    if not sentences:
        return [], set()
    breaks = find_topic_breaks(sentences, vectors)
    topic_end_ids = {b - 1 for b in breaks if b > 0} | {len(sentences) - 1}

    def candidates(strict):
        out = []
        n = len(sentences)
        for i in range(n):
            if strict and dangling_start(sentences[i]["text"]):
                continue
            for j in range(i, n):
                if strict and j > i and sentences[j]["id"] in breaks:
                    break                  # never run into the next story
                dur = sentences[j]["end"] - sentences[i]["start"]
                whole_story = sentences[i]["id"] in breaks and sentences[j]["id"] in topic_end_ids
                lo = min_len * 0.6 if whole_story else min_len
                hi = max_len * 1.25 if whole_story else max_len
                if dur > hi:
                    break
                if dur < lo:
                    continue
                if strict and not finished(sentences[j]["text"]) and j not in topic_end_ids:
                    continue
                group = sentences[i:j + 1]
                out.append((_score(group, breaks, topic_end_ids), i, j))
        return out

    # Only clips that pass every check. Fewer clips that make sense beat filler.
    cands = candidates(strict=True)

    def greedy(key):
        picked = []
        for s, i, j in sorted(cands, key=key, reverse=True):
            a, b = sentences[i]["start"], sentences[j]["end"]
            if all(b <= p["start"] or a >= p["end"] for p in picked):
                picked.append({"start": a, "end": b, "i": i, "j": j, "score": s})
                if len(picked) >= count:
                    break
        return picked

    chosen = greedy(lambda c: c[0])
    if len(chosen) < count:
        span = max(1, max_len - min_len)
        tighter = greedy(lambda c: c[0] - 1.5 * (sentences[c[2]]["end"] - sentences[c[1]]["start"] - min_len) / span)
        if len(tighter) > len(chosen):
            chosen = tighter
    chosen.sort(key=lambda c: c["start"])
    return finalize(chosen, sentences, breaks, total), breaks


def finalize(chosen, sentences, breaks, total):
    out = []
    for c in chosen:
        group = sentences[c["i"]:c["j"] + 1]
        out.append({
            "start": max(0.0, group[0]["start"] - 0.15),
            "end": min(total or group[-1]["end"] + 0.35, group[-1]["end"] + 0.35),
            "text": " ".join(s["text"] for s in group),
            "issues": explain_problems(group, breaks),
            "title": c.get("title", ""),
            "hook": c.get("hook", ""),
        })
    return out


# ------------------------------------------------------------------ Claude review

def claude_prompt(sentences, count, min_len, max_len, title):
    lines = []
    for s in sentences:
        m, sec = divmod(int(s["start"]), 60)
        lines.append(f"S{s['id']} [{m}:{sec:02d}, {s['end'] - s['start']:.1f}s] {s['text']}")
    return f"""You are a short-form video editor. Below is the transcript of a long video ("{title}"), split into numbered sentences with their start time and length.

Pick the {count} best clips for YouTube Shorts / Reels. Every clip MUST make complete sense to a viewer who has seen nothing else:
- It starts where a story or idea starts (a hook, question or setup), never mid-thought and never with "and", "so", "this means", or a "he/she/it" whose meaning was set up earlier.
- It ends on the payoff or a finished thought, never mid-sentence or on a cliffhanger that's answered outside the clip.
- It never joins two different stories or topics.
- It lasts roughly {min_len}-{max_len} seconds (a complete story slightly outside that range is fine). Clips must not overlap.
- Prefer the most surprising, emotional or curiosity-driving moments. Fewer great clips beats {count} weak ones.

Reply with ONLY this JSON, nothing else:
{{"clips": [{{"from": "S12", "to": "S19", "title": "short YouTube title", "hook": "3-6 word on-screen hook", "why": "one line on why it works"}}]}}

TRANSCRIPT:
""" + "\n".join(lines)


def parse_claude_reply(text, sentences, total):
    """Turn Claude's pasted JSON into clips, snapped to real sentence boundaries."""
    import json
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("Couldn't find the JSON in the pasted reply. Paste Claude's whole answer.")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise ValueError(f"The pasted reply isn't valid JSON ({e.msg}). Ask Claude to reply with only the JSON.")
    picks = data.get("clips") if isinstance(data, dict) else data
    if not picks:
        raise ValueError("The reply has no clips in it.")
    n = len(sentences)
    chosen = []
    for p in picks:
        try:
            i = int(str(p.get("from", "")).strip().lstrip("Ss"))
            j = int(str(p.get("to", "")).strip().lstrip("Ss"))
        except ValueError:
            continue
        if not (0 <= i < n and 0 <= j < n):
            continue
        if j < i:
            i, j = j, i
        a, b = sentences[i]["start"], sentences[j]["end"]
        if any(not (b <= c["start"] or a >= c["end"]) for c in chosen):
            continue  # skip overlaps
        chosen.append({"start": a, "end": b, "i": i, "j": j,
                       "title": str(p.get("title", ""))[:120], "hook": str(p.get("hook", ""))[:60]})
    if not chosen:
        raise ValueError("None of the clips in the reply matched sentence numbers in this video.")
    chosen.sort(key=lambda c: c["start"])
    return chosen
