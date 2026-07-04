"""Synthetic care-note corpus generator.

``notes.corpus(scenario, seed=42)`` produces ~50 realistic, messy, free-text
home-care notes tied to a scenario's patients and nurse roster. Each note
hides 0-3 ground-truth routing constraints (the ``truth`` field) that mirror
the shape ``ai/extract.py`` is expected to recover:

    {'kind': ..., 'params': {...}, 'confidence': float, 'quote': str, 'source': str}

``truth`` is ONLY used by tests/evaluation to score the extractor — it is
never fed into the solver directly. Everything is driven by a seeded
``random.Random`` instance so a given ``(scenario, seed)`` always yields byte
for byte identical output.

Constraint kinds covered (matching ``ai/extract.py``'s contract):
    time_window, skill, two_person, same_nurse, nurse_pref, priority

Deliberately included for realism / to stress-test the extractor:
    * negations ("no longer needs two-person assistance") that must NOT
      produce a truth constraint even though trigger words are present.
    * pure distractor notes with zero hidden constraints.
    * messy punctuation/casing and filler small-talk sentences mixed in.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Optional, Tuple

Constraint = Dict[str, Any]
Note = Dict[str, Any]

TARGET_NOTE_COUNT = 50

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

SKILL_SENTENCES: Dict[str, List[Tuple[str, str]]] = {
    "wound_care": [
        ("Wound care dressing needs changing every visit, please don't skip it.", "Wound care dressing"),
        ("Chronic ulcer on the ankle, wound care required each time.", "wound care required"),
        ("Please redo the wound dressing, it's been leaking since Tuesday.", "wound dressing"),
    ],
    "insulin": [
        ("Patient is diabetic, insulin injection needed at every visit.", "insulin injection needed"),
        ("Don't forget the insulin shot before breakfast.", "insulin shot"),
        ("Blood sugar check plus insulin dose each morning visit.", "plus insulin dose"),
    ],
    "lift_certified": [
        ("Uses a hoyer lift for transfers, nurse must be lift-certified.", "must be lift-certified"),
        ("Needs a lift-certified aide, cannot stand unassisted anymore.", "lift-certified aide"),
        ("Hoyer lift transfer only, please send lift-certified staff.", "lift-certified staff"),
    ],
    "palliative": [
        ("Palliative care patient, comfort measures only please.", "Palliative care"),
        ("End-of-life care in place, palliative protocol, keep it gentle.", "palliative protocol"),
        ("Hospice/palliative patient, focus on comfort over routine.", "Hospice/palliative"),
    ],
}

TWO_PERSON_POSITIVE = [
    ("Two-person transfer required, patient cannot bear weight at all.", "Two-person transfer required"),
    ("Needs two staff for all transfers, please schedule accordingly.", "two staff for all transfers"),
    ("Two-person assist for bathing and transfers, non-negotiable.", "Two-person assist"),
]

# These mention "two-person" (or a synonym) but explicitly negate it — the
# extractor must recognise the negation and emit NOTHING for these.
TWO_PERSON_NEGATED = [
    "No longer needs two-person assistance, has regained mobility after therapy.",
    "Two-person transfer is no longer required after physical therapy finished.",
    "Doesn't need two people for transfers anymore, just an old note left in the chart.",
]

SAME_NURSE_TEMPLATES = [
    ("Dog is aggressive, only {name} handles this house.", "only {name}"),
    ("Patient gets anxious with new faces, insists on {name} only.", "{name} only"),
    ("Must be seen by {name} only, per family request.", "{name} only"),
]

NURSE_PREF_GENDER = [
    ("Patient prefers a female nurse for personal care.", "female", "prefers a female nurse"),
    ("Family requests a male aide if possible, cultural preference.", "male", "requests a male aide"),
    ("Would rather have a female caregiver, not a strict requirement.", "female", "rather have a female caregiver"),
]

NURSE_PREF_NAME_TEMPLATES = [
    "Would prefer {name} if available, but any nurse is fine.",
    "Patient likes {name} best, though not essential.",
]

PRIORITY_SENTENCES = [
    ("High priority — please do not skip this visit.", "High priority"),
    ("Family is anxious, treat as urgent.", "treat as urgent"),
    ("Condition worsening quickly, please prioritize.", "please prioritize"),
]

TIME_MUST_TEMPLATE = "Insulin must be given at {clock} (±{pad} min), please don't be late."
TIME_AFTER_TEMPLATE = "Please try to visit after {clock}, patient sleeps late most mornings."
TIME_BEFORE_TEMPLATE = "Needs to be seen before {clock} due to a work commitment."
TIME_AVOID_MORNING_TEMPLATE = (
    "Dialysis days leave the patient groggy before noon — avoid early morning visits."
)

DISTRACTOR_SENTENCES = [
    "Patient enjoys chatting about her grandchildren during visits.",
    "Lives in a quiet cul-de-sac, easy parking on the street.",
    "Daughter usually visits on weekends and leaves snacks out.",
    "General wellness check, patient in good spirits today.",
    "Patient has a friendly cat that likes to greet visitors.",
    "Enjoys crossword puzzles, keeps the radio on during visits.",
    "No particular concerns noted this week.",
    "Patient mentioned the garden is doing well this summer.",
    "Neighbour sometimes drops by to say hello during the visit.",
    "Patient recently repainted the front porch, looks nice.",
]


def _clock_str(total_min: int) -> str:
    """Format minutes-from-midnight as e.g. '8am' / '2:30pm'."""
    total_min = int(total_min) % (24 * 60)
    h = total_min // 60
    m = total_min % 60
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12
    if h12 == 0:
        h12 = 12
    if m == 0:
        return f"{h12}{suffix}"
    return f"{h12}:{m:02d}{suffix}"


def _mk_time_window(rng: random.Random, base_window: List[int]) -> Optional[dict]:
    """Pick a random time-window flavour that genuinely fits inside
    ``base_window`` and return {'sentence','truths':[...]} or None if
    nothing sensible fits.

    The "must" variant's sentence literally reads "Insulin must be given at
    ...", which — realistically — also implies an insulin-administration
    skill requirement, not just a timing one. Its ``truths`` therefore
    carries BOTH the time_window and the skill constraint so the ground
    truth matches what a careful reader (or extractor) would infer.
    """
    s, e = base_window[0], base_window[1]
    variants = ["must", "after", "before", "avoid_morning"]
    rng.shuffle(variants)
    for variant in variants:
        if variant == "must":
            pad = rng.choice([15, 20, 30])
            lo, hi = s + pad, e - pad
            if lo >= hi:
                continue
            t = rng.randint(lo, hi)
            clock = _clock_str(t)
            sentence = TIME_MUST_TEMPLATE.format(clock=clock, pad=pad)
            quote = f"{clock} (±{pad} min)"
            params = {"start_min": t - pad, "end_min": t + pad, "hard": True}
            truths = [
                {"kind": "time_window", "params": params, "quote": quote},
                {"kind": "skill", "params": {"skill": "insulin"}, "quote": "Insulin"},
            ]
            return {"sentence": sentence, "truths": truths}
        if variant == "after":
            lo, hi = s, e - 30
            if lo >= hi:
                continue
            t = rng.randint(lo, hi)
            clock = _clock_str(t)
            sentence = TIME_AFTER_TEMPLATE.format(clock=clock)
            quote = f"after {clock}"
            params = {"start_min": t, "hard": False}
            return {"sentence": sentence, "truths": [{"kind": "time_window", "params": params, "quote": quote}]}
        if variant == "before":
            lo, hi = s + 30, e
            if lo >= hi:
                continue
            t = rng.randint(lo, hi)
            clock = _clock_str(t)
            sentence = TIME_BEFORE_TEMPLATE.format(clock=clock)
            quote = f"before {clock}"
            params = {"end_min": t, "hard": False}
            return {"sentence": sentence, "truths": [{"kind": "time_window", "params": params, "quote": quote}]}
        if variant == "avoid_morning":
            if e <= 720 + 30:
                continue
            sentence = TIME_AVOID_MORNING_TEMPLATE
            quote = "groggy before noon — avoid early morning visits"
            params = {"start_min": 720, "hard": False}
            return {"sentence": sentence, "truths": [{"kind": "time_window", "params": params, "quote": quote}]}
    return None


def _first_name(full_name: str) -> str:
    return full_name.split()[0] if full_name.split() else full_name


def _build_candidates(rng: random.Random, patient: dict, roster: List[str]) -> List[dict]:
    """Return one candidate dict per constraint "family" for this patient.

    Each candidate: {'sentence': str, 'truths': list[{'kind','params','quote'}]}
    ``truths`` may be empty (e.g. a two-person negation still contributes a
    sentence but no ground-truth constraint) or hold more than one entry
    (the insulin "must" timing sentence also implies a skill requirement).
    """
    candidates: List[dict] = []

    tw = _mk_time_window(rng, patient.get("base_window", [0, 1440]))
    if tw is not None:
        candidates.append(tw)

    skill = rng.choice(list(SKILL_SENTENCES.keys()))
    sentence, quote = rng.choice(SKILL_SENTENCES[skill])
    candidates.append(
        {"sentence": sentence, "truths": [{"kind": "skill", "params": {"skill": skill}, "quote": quote}]}
    )

    if rng.random() < 0.35:
        sentence, quote = rng.choice(TWO_PERSON_POSITIVE)
        candidates.append(
            {"sentence": sentence, "truths": [{"kind": "two_person", "params": {}, "quote": quote}]}
        )
    else:
        sentence = rng.choice(TWO_PERSON_NEGATED)
        candidates.append({"sentence": sentence, "truths": []})

    if roster:
        name = rng.choice(roster)
        template, quote_template = rng.choice(SAME_NURSE_TEMPLATES)
        first = _first_name(name)
        sentence = template.format(name=first)
        quote = quote_template.format(name=first)
        candidates.append(
            {
                "sentence": sentence,
                "truths": [{"kind": "same_nurse", "params": {"nurse_name": name}, "quote": quote}],
            }
        )

    if roster and rng.random() < 0.4:
        name = rng.choice(roster)
        first = _first_name(name)
        template = rng.choice(NURSE_PREF_NAME_TEMPLATES)
        sentence = template.format(name=first)
        candidates.append(
            {
                "sentence": sentence,
                "truths": [{"kind": "nurse_pref", "params": {"nurse_name": name}, "quote": sentence}],
            }
        )
    else:
        sentence, gender, quote = rng.choice(NURSE_PREF_GENDER)
        candidates.append(
            {
                "sentence": sentence,
                "truths": [{"kind": "nurse_pref", "params": {"gender": gender}, "quote": quote}],
            }
        )

    sentence, quote = rng.choice(PRIORITY_SENTENCES)
    candidates.append(
        {"sentence": sentence, "truths": [{"kind": "priority", "params": {"level": "high"}, "quote": quote}]}
    )

    return candidates


def _join_messy(rng: random.Random, sentences: List[str]) -> str:
    """Join sentences into one messy free-text note."""
    seps = [" ", "  ", " - "]
    parts = []
    for i, sent in enumerate(sentences):
        if i > 0:
            parts.append(rng.choice(seps))
        parts.append(sent)
    text = "".join(parts)
    if rng.random() < 0.15:
        text = text[0].lower() + text[1:]
    return text


def _make_note(rng: random.Random, patient: dict, roster: List[str]) -> Note:
    candidates = _build_candidates(rng, patient, roster)
    rng.shuffle(candidates)

    weights = [0.20, 0.35, 0.30, 0.15]
    count = rng.choices([0, 1, 2, 3], weights=weights, k=1)[0]
    count = min(count, len(candidates))
    chosen = candidates[:count]

    sentences = [c["sentence"] for c in chosen]

    truth: List[Constraint] = []
    seen = set()
    for c in chosen:
        for t in c["truths"]:
            key = (t["kind"], tuple(sorted(t["params"].items())))
            if key in seen:
                continue
            seen.add(key)
            truth.append(
                {
                    "kind": t["kind"],
                    "params": t["params"],
                    "confidence": 1.0,
                    "quote": t["quote"],
                    "source": "rules",
                }
            )

    if not sentences:
        sentences.append(rng.choice(DISTRACTOR_SENTENCES))
    elif rng.random() < 0.5:
        pos = rng.randint(0, len(sentences))
        sentences.insert(pos, rng.choice(DISTRACTOR_SENTENCES))

    text = _join_messy(rng, sentences)
    return {"patient_id": patient["id"], "text": text, "truth": truth}


def corpus(scenario: dict, seed: int = 42) -> List[Note]:
    """Generate ~``TARGET_NOTE_COUNT`` synthetic care notes for ``scenario``.

    Deterministic: identical ``(scenario, seed)`` always yields an identical
    (in order and content) list of notes.
    """
    rng = random.Random(seed)
    patients = list(scenario.get("patients", []))
    nurses = scenario.get("nurses", [])
    roster = [n["name"] for n in nurses]

    if not patients:
        return []

    order = list(patients)
    rng.shuffle(order)

    total_target = max(TARGET_NOTE_COUNT, len(order))
    notes: List[Note] = []
    idx = 0
    while len(notes) < total_target:
        patient = order[idx % len(order)]
        idx += 1
        notes.append(_make_note(rng, patient, roster))

    return notes


__all__ = ["corpus", "TARGET_NOTE_COUNT"]
