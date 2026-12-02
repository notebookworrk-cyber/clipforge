"""Heuristic highlight detection.

This is deliberately a transparent scoring function, not a black box and not a
"virality predictor". Every candidate carries the individual factor scores and
a plain-language reason, so a weak clip can be explained and tuned.

Signals: sentence structure, hook/payoff language, speaking rate, vocal energy
dynamics, silence at the edges, repetition, and nearby visual scene changes.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field

from . import util

logger = util.log("highlights")

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "than", "so", "because",
    "of", "to", "in", "on", "at", "for", "with", "from", "by", "as", "is", "are",
    "was", "were", "be", "been", "being", "it", "its", "this", "that", "these",
    "those", "i", "you", "we", "they", "he", "she", "them", "us", "my", "your",
    "our", "their", "me", "him", "her", "do", "does", "did", "have", "has", "had",
    "will", "would", "can", "could", "should", "may", "might", "not", "no", "yes",
    "just", "very", "really", "about", "there", "here", "what", "when", "where",
    "who", "why", "how", "all", "any", "some", "more", "most", "much", "many",
    "also", "into", "out", "up", "down", "off", "over", "under", "again", "get",
    "got", "go", "going", "went", "make", "made", "know", "think", "like", "one",
    "two", "thing", "things", "people", "way", "lot", "kind", "sort", "actually",
}

HOOK_MARKERS = {
    "why", "how", "never", "always", "secret", "mistake", "biggest", "worst",
    "best", "nobody", "everyone", "truth", "myth", "wrong", "actually", "imagine",
    "stop", "avoid", "hack", "trick", "problem", "nobody", "shocking", "weird",
    "first", "last", "only", "million", "billion", "thousand", "years",
}

PAYOFF_MARKERS = {
    "so", "therefore", "that's", "thats", "turns", "result", "learned", "lesson",
    "point", "bottom", "line", "conclusion", "finally", "ultimately", "means",
    "because", "reason", "answer", "takeaway", "advice", "remember",
}

QUESTION_RE = re.compile(r"\?")

TERMINAL = ".!?…"


@dataclass
class Unit:
    index: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def words(self) -> list[str]:
        return [w for w in re.findall(r"[\w'’\-]+", self.text.lower()) if w]


@dataclass
class Candidate:
    start: float
    end: float
    score: float
    title: str
    reason: str
    factors: dict = field(default_factory=dict)
    units: list[Unit] = field(default_factory=list)
    words: list[dict] = field(default_factory=list)
    flags: dict = field(default_factory=dict)

    def as_clip(self, clip_id: str) -> dict:
        return {
            "id": clip_id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "title": self.title,
            "reason": self.reason,
            "score": round(self.score, 1),
            "selected": 1,
            "payload": {
                "factors": {k: round(v, 3) for k, v in self.factors.items()},
                "flags": self.flags,
                "transcript": self.text,
                "units": [{"start": u.start, "end": u.end, "text": u.text} for u in self.units],
                "words": self.words,
            },
        }

    @property
    def text(self) -> str:
        return " ".join(u.text.strip() for u in self.units).strip()


def _content_words(words: list[str]) -> list[str]:
    return [w for w in words if w not in STOPWORDS and len(w) > 2]


def _sentence_units(segments: list[dict]) -> list[Unit]:
    units: list[Unit] = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if not text or seg.get("e", 0) <= seg.get("s", 0):
            continue
        units.append(Unit(len(units), float(seg["s"]), float(seg["e"]), text))
    return units


def _speech_units_from_audio(envelope: dict, silences: list[dict], duration: float) -> list[Unit]:
    """Fallback structure when no transcript exists: speech runs between pauses."""
    rms = envelope.get("rms") or []
    window = envelope.get("window") or 0.05
    if not rms:
        # No audio envelope at all: nothing measurable to cut on. Inventing
        # fixed windows here would produce a confident-looking clip with no
        # evidence behind it, so report "no candidates" instead.
        return []

    floor = 0.12
    voiced = [i for i, value in enumerate(rms) if value > floor]
    if not voiced:
        return []
    runs: list[list[int]] = [[voiced[0]]]
    gap_limit = int(0.7 / window)
    for idx in voiced[1:]:
        if idx - runs[-1][-1] <= gap_limit:
            runs[-1].append(idx)
        else:
            runs.append([idx])

    units: list[Unit] = []
    for run in runs:
        start, end = run[0] * window, run[-1] * window
        if end - start < 1.2:
            continue
        # Split long runs so candidates can start/end inside a monologue.
        cursor = start
        while cursor < end:
            piece_end = min(end, cursor + 7.0)
            units.append(Unit(len(units), cursor, piece_end, ""))
            cursor = piece_end
    return units


def _window_for(units: list[Unit], start_index: int, target: float, minimum: float,
                maximum: float, total_duration: float) -> tuple[int, int] | None:
    """Grow a window of whole units from start_index toward `target` seconds."""
    end_index = start_index
    while end_index < len(units):
        span = units[end_index].end - units[start_index].start
        if span >= target:
            break
        end_index += 1
    if end_index >= len(units):
        end_index = len(units) - 1
    while end_index > start_index and (units[end_index].end - units[start_index].start) > maximum:
        end_index -= 1
    span = units[end_index].end - units[start_index].start
    if span < minimum:
        return None
    if units[start_index].start >= total_duration - 1.0:
        return None
    return start_index, end_index


def _score(candidate_units: list[Unit], envelope: dict, silences: list[dict],
           scene_cuts: list[float], global_energy: float, total_duration: float) -> tuple[float, dict, str]:
    text = " ".join(u.text for u in candidate_units).lower()
    words = [w for u in candidate_units for w in u.words]
    content = _content_words(words)
    duration = max(0.05, candidate_units[-1].end - candidate_units[0].start)
    start, end = candidate_units[0].start, candidate_units[-1].end

    # 1. Hook: does the opening 6-8 s promise something?
    first = candidate_units[0]
    first_words = first.words
    hook_hits = len({w for w in first_words if w in HOOK_MARKERS})
    hook = 0.35
    hook += min(0.35, hook_hits * 0.18)
    if QUESTION_RE.search(first.text):
        hook += 0.20
    if re.search(r"\b\d[\d,.]*\b", first.text):
        hook += 0.10
    if len(first_words) <= 14:
        hook += 0.08
    hook = util.clamp(hook, 0.0, 1.0)

    # 2. Completeness: starts cleanly, ends on a sentence boundary.
    from .audio import energy_at
    lead_in = start - (candidate_units[0].start - 0.0)
    starts_clean = start <= 0.15 or any(abs(s["end"] - start) < 0.45 for s in silences)
    ends_terminal = bool(candidate_units[-1].text.strip()[-1:] in TERMINAL)
    trailing_gap = any(0 <= s["start"] - end <= 0.9 for s in silences)
    complete = 0.25 + (0.3 if starts_clean else 0.0) + (0.3 if ends_terminal else 0.0) + (0.15 if trailing_gap else 0.0)
    complete = util.clamp(complete, 0.0, 1.0)

    # 3. Speaking rate: too slow feels empty, too fast is unreadable.
    wps = len(words) / duration
    if 2.2 <= wps <= 4.6:
        density = 0.75 + 0.25 * (1.0 - abs(wps - 3.4) / 1.2)
    elif wps < 2.2:
        density = util.clamp(0.75 * (wps / 2.2), 0.0, 0.75)
    else:
        density = util.clamp(1.0 - (wps - 4.6) / 3.0, 0.15, 0.8)

    # 4. Energy dynamics inside the window relative to the whole file.
    rms = envelope.get("rms") or []
    window = envelope.get("window") or 0.05
    first_i = max(0, int(start / window))
    last_i = min(len(rms), max(first_i + 1, int(end / window)))
    segment = rms[first_i:last_i] or [0.0]
    mean = sum(segment) / len(segment)
    spread = statistics.pstdev(segment) if len(segment) > 2 else 0.0
    dynamics = util.clamp(0.5 + (spread * 1.6) + (mean - global_energy) * 0.8, 0.0, 1.0)

    # 5. Novelty / repetition: repeated content words cheapen a clip.
    unique_ratio = (len(set(content)) / len(content)) if content else 0.4
    trigrams = [" ".join(words[i:i + 3]) for i in range(max(0, len(words) - 2))]
    repetition = 1.0 - (len(set(trigrams)) / len(trigrams)) if trigrams else 0.0
    novelty = util.clamp(unique_ratio * 1.15 - repetition * 0.8, 0.0, 1.0)

    # 6. Payoff: a conclusion inside the last quarter.
    tail = " ".join(u.text for u in candidate_units[max(0, len(candidate_units) - 2):]).lower()
    payoff = 0.45 + (0.4 if any(m in tail for m in PAYOFF_MARKERS) else 0.0)
    payoff += 0.15 if QUESTION_RE.search(text) and any(m in tail for m in ("because", "answer", "reason")) else 0.0
    payoff = util.clamp(payoff, 0.0, 1.0)

    # 7. Clean edges: long dead air inside hurts, a pause at the cut helps.
    internal_gaps = [s for s in silences
                     if s.get("end") is not None and s["start"] > start + 0.6 and s["end"] < end - 0.6]
    dead_air = sum(max(0.0, s["end"] - s["start"] - 0.6) for s in internal_gaps)
    edge = util.clamp(1.0 - dead_air / max(6.0, duration * 0.25), 0.0, 1.0)

    # 8. Visual change near the opening is a small but real editing cue.
    visual = 0.5
    if scene_cuts:
        nearest = min(abs(c - start) for c in scene_cuts)
        visual = 0.9 if nearest < 1.5 else (0.65 if nearest < 4.0 else 0.5)

    factors = {
        "hook": hook,
        "completeness": complete,
        "density": density,
        "dynamics": dynamics,
        "novelty": novelty,
        "payoff": payoff,
        "clean_edges": edge,
        "visual_change": visual,
    }
    weights = {
        "hook": 0.20, "completeness": 0.16, "density": 0.12, "dynamics": 0.13,
        "novelty": 0.10, "payoff": 0.15, "clean_edges": 0.09, "visual_change": 0.05,
    }
    score = 100.0 * sum(factors[k] * weights[k] for k in factors)

    # Reason strings describe what actually fired, not an imagined audience.
    reasons: list[str] = []
    if factors["hook"] >= 0.7:
        reasons.append("opens with a question, number or curiosity phrase")
    if factors["completeness"] >= 0.75:
        reasons.append("starts and ends on clean sentence boundaries")
    if factors["payoff"] >= 0.7:
        reasons.append("lands a conclusion in the final lines")
    if factors["dynamics"] >= 0.65:
        reasons.append("vocal energy rises and falls")
    if factors["density"] >= 0.8:
        reasons.append("steady speaking pace with little filler")
    if factors["clean_edges"] < 0.6:
        reasons.append("contains a long pause that may need trimming")
    if factors["novelty"] < 0.5:
        reasons.append("repeats wording, may feel padded")
    if not reasons:
        reasons.append("balanced structure; no single strong signal")
    return score, factors, "; ".join(reasons[:4])


def _title_from(units: list[Unit]) -> str:
    best, best_score = "", -1.0
    for unit in units:
        words = unit.words
        if not words:
            continue
        content = _content_words(words)
        score = len(content) + (2.0 if QUESTION_RE.search(unit.text) else 0.0)
        score += sum(1 for w in content if w in HOOK_MARKERS) * 0.8
        if score > best_score:
            best, best_score = unit.text.strip(), score
    title = _clean_title(best)
    return title or "Untitled highlight"


_LEADING_FILLER = re.compile(
    r"^(and|but|so|now|then|you know|okay|well|right|look|see|actually|basically)\b[\s,]*",
    re.I,
)


def _clean_title(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    for _ in range(4):
        cleaned = _LEADING_FILLER.sub("", text).strip(" ,.;:-")
        if cleaned == text:
            break
        text = cleaned
    text = text.strip(" ,.;:-")
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    if len(text) > 64:
        cut = text[:61].rsplit(" ", 1)[0]
        text = (cut or text[:61]).rstrip(" ,.;:-") + "…"
    return text


def _iou(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    overlap = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    union = max(a_end, b_end) - min(a_start, b_start)
    return overlap / union if union > 0 else 0.0


def top_keywords(transcript: dict | None, limit: int = 8) -> list[dict]:
    """Frequent content words and bigrams.

    This is keyword frequency, not topic modelling: it gives the UI a readable
    summary of what the recording keeps talking about. Each item carries its
    count so nothing looks more authoritative than it is.
    """
    if not transcript:
        return []
    text = " ".join((seg.get("text") or "") for seg in transcript.get("segments") or [])
    tokens = [w for w in re.findall(r"[a-z'][a-z'-]+", text.lower())]
    content = [w for w in tokens if w not in STOPWORDS and len(w) > 3]
    if not content:
        return []

    counts: dict[str, int] = {}
    for word in content:
        counts[word] = counts.get(word, 0) + 1
    for first, second in zip(content, content[1:]):
        if first in STOPWORDS or second in STOPWORDS:
            continue
        phrase = f"{first} {second}"
        counts[phrase] = counts.get(phrase, 0) + 1
    # Only words that actually recur; single mentions are noise.
    ranked = [(term, count) for term, count in counts.items() if count >= 2]
    ranked.sort(key=lambda item: (item[1], len(item[0])), reverse=True)
    return [{"term": term, "count": count} for term, count in ranked[:limit]]


def _words_in_range(words: list[dict], start: float, end: float) -> list[dict]:
    return [w for w in words if w.get("e", 0) > start and w.get("s", 0) < end]


def generate_candidates(transcript: dict | None, envelope: dict, silences: list[dict],
                        scene_cuts: list[float], duration: float, settings: dict,
                        seed: str = "") -> list[dict]:
    minimum = float(settings.get("clip_min_seconds", 18))
    maximum = float(settings.get("clip_max_seconds", 60))
    target = float(settings.get("clip_target_seconds", 35))
    target = util.clamp(target, minimum, maximum)
    limit = int(settings.get("max_candidates", 8))

    has_transcript = bool(transcript and (transcript.get("segments") or transcript.get("words")))
    if has_transcript:
        units = _sentence_units(transcript.get("segments") or [])
        if not units and transcript.get("words"):
            # Rebuild pseudo-sentences from words when segments are missing.
            buffer: list[dict] = []
            segs = []
            for word in transcript["words"]:
                buffer.append(word)
                if word["w"][-1:] in TERMINAL or (word.get("e", 0) - buffer[0]["s"]) > 9:
                    segs.append({"s": buffer[0]["s"], "e": buffer[-1]["e"],
                                 "text": " ".join(w["w"] for w in buffer)})
                    buffer = []
            if buffer:
                segs.append({"s": buffer[0]["s"], "e": buffer[-1]["e"],
                             "text": " ".join(w["w"] for w in buffer)})
            units = _sentence_units(segs)
    else:
        units = _speech_units_from_audio(envelope, silences, duration)

    if not units:
        return []

    rms = envelope.get("rms") or [0.0]
    global_energy = sum(rms) / len(rms)

    candidates: list[Candidate] = []
    for start_index in range(len(units)):
        window = _window_for(units, start_index, target, minimum, maximum, duration)
        if not window:
            continue
        s_i, e_i = window
        chosen = units[s_i:e_i + 1]
        score, factors, reason = _score(chosen, envelope, silences, scene_cuts,
                                        global_energy, duration)
        start = max(0.0, chosen[0].start - 0.12)
        end = min(duration, chosen[-1].end + 0.25)
        words = _words_in_range((transcript or {}).get("words") or [], start, end)
        candidates.append(Candidate(start, end, score, _title_from(chosen), reason,
                                    factors, chosen, words,
                                    {"no_transcript": not has_transcript}))

    candidates.sort(key=lambda c: c.score, reverse=True)
    kept: list[Candidate] = []
    for cand in candidates:
        if all(_iou(cand.start, cand.end, k.start, k.end) <= 0.45 for k in kept):
            kept.append(cand)
        if len(kept) >= limit:
            break

    # Stable within a project so the UI can deep-link a clip, unique across
    # projects so clip ids never collide in the database.
    out = []
    for cand in kept:
        clip_id = "c" + util.stable_hash([seed, round(cand.start, 2), round(cand.end, 2)])[:10]
        out.append(cand.as_clip(clip_id))
    return out
