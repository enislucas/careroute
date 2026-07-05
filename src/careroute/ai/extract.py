"""note text -> routing constraints.

    ai.extract.constraints(note_text, patient_id, roster) -> list[{
        'kind': 'time_window'|'skill'|'two_person'|'same_nurse'|'nurse_pref'|'priority',
        'params': dict,
        'confidence': float,
        'quote': str,
        'source': 'ai'|'rules',
    }]

``roster`` is the list of nurse *names* (not ids) for the scenario — names
mentioned in the text ("only Maria handles this house") are resolved against
it so the caller can look the nurse back up by name.

Two extraction paths:
  * ``source='rules'`` — deterministic regex/keyword engine, always available,
    zero network dependency. This is what the test suite scores for
    precision/recall against ``notes.corpus``'s ground truth, and it is what
    keeps the app "fully functional offline" per SPEC.
  * ``source='ai'`` — a DeepSeek JSON-mode call (``ai/llm.py``), attempted
    first when ``use_llm=True`` (the default, matching the real app's
    "signature move"). ANY failure (no key, no network, malformed JSON, an
    unparsable/empty response) falls straight back to the rule engine — the
    caller never has to know which path ran; the ``source`` field on each
    returned constraint says so.

The rule engine is intentionally careful about negation: a note that says
"no longer needs two-person assistance" must NOT produce a ``two_person``
constraint even though the trigger phrase is present.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from . import llm

Constraint = Dict[str, Any]

VALID_KINDS = {"time_window", "skill", "two_person", "same_nurse", "nurse_pref", "priority"}

# ---------------------------------------------------------------------------
# Skill
# ---------------------------------------------------------------------------
_SKILL_RULES = [
    ("wound_care", re.compile(r"\bwound\s+(?:care|dressing)\b", re.I), 0.9),
    ("insulin", re.compile(r"\binsulin\b", re.I), 0.9),
    ("lift_certified", re.compile(r"\b(?:lift[- ]certified|hoyer\s+lift)\b", re.I), 0.9),
    ("palliative", re.compile(r"\b(?:palliative|hospice)\b", re.I), 0.88),
]

# ---------------------------------------------------------------------------
# Two-person transfer (with negation awareness)
# ---------------------------------------------------------------------------
_TWO_PERSON_NEG = re.compile(
    r"no longer (?:needs?|requires?)[^.]*?two[- ](?:person|people)"
    r"|two[- ](?:person|people)[^.]*?(?:no longer|not (?:needed|required)|isn'?t (?:needed|required))"
    r"|doesn'?t need two (?:people|person)"
    r"|two[- ](?:person|people)[^.]*?anymore",
    re.I,
)
_TWO_PERSON_POS = re.compile(r"two[- ]person|two staff|two (?:carers|aides|people)", re.I)

# ---------------------------------------------------------------------------
# Time windows
# ---------------------------------------------------------------------------
_CLOCK = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)"
_TW_MUST = re.compile(_CLOCK + r"\s*\(\s*±\s*(\d+)\s*min\)", re.I)
_TW_AVOID_MORNING = re.compile(
    r"(?:groggy|avoid).{0,40}(?:before noon|early morning|early visits)"
    r"|(?:before noon|early morning).{0,40}(?:avoid|groggy)",
    re.I,
)
_TW_AFTER = re.compile(r"\bafter\s+" + _CLOCK, re.I)
_TW_BEFORE = re.compile(r"\bbefore\s+" + _CLOCK, re.I)

# ---------------------------------------------------------------------------
# Same-nurse (hard, name mentioned with "only")
# ---------------------------------------------------------------------------
# NB: the leading "only" keyword is matched case-insensitively ([Oo]) so a
# sentence-initial "Only <Name> handles..." is caught, but the captured name
# group stays capital-anchored ([A-Z][a-zA-Z]+) so it only ever binds a proper
# name, never a following lower-case word.
_SAME_NURSE_PATTERNS = [
    re.compile(r"\b[Oo]nly\s+([A-Z][a-zA-Z]+)\b"),
    re.compile(r"\b([A-Z][a-zA-Z]+)\s+only\b"),
    re.compile(r"\bmust be seen by\s+([A-Z][a-zA-Z]+)\b", re.I),
]

# ---------------------------------------------------------------------------
# Nurse preference: gender (soft) or a named-but-not-exclusive preference
# ---------------------------------------------------------------------------
_GENDER_PREF = re.compile(
    r"\b(?:prefer(?:s|red)?|would rather have|requests?)\s+(?:a\s+)?(female|male|woman|man)\b", re.I
)
_GENDER_ALT = re.compile(r"\b(female|male)\s+(?:nurse|aide|caregiver|carer)\b", re.I)
_NAME_PREF_PATTERNS = [
    re.compile(r"\bprefer(?:s|red)?\s+([A-Z][a-zA-Z]+)\b"),
    re.compile(r"\blikes?\s+([A-Z][a-zA-Z]+)\s+best\b"),
    re.compile(r"\brather have\s+([A-Z][a-zA-Z]+)\b"),
]

# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------
_PRIORITY = re.compile(r"high priority|treat as urgent|please prioriti[sz]e|\burgent(?:ly)?\b", re.I)


def _parse_clock(h: str, m: Optional[str], ampm: str) -> int:
    hour = int(h) % 12
    if ampm.lower() == "pm":
        hour += 12
    return hour * 60 + (int(m) if m else 0)


def _resolve_name(token: str, roster: List[str]) -> Optional[str]:
    token_l = token.lower()
    for full in roster:
        parts = full.split()
        if parts and parts[0].lower() == token_l:
            return full
    return None


def _extract_skill(text: str) -> List[Constraint]:
    out: List[Constraint] = []
    for skill, pattern, conf in _SKILL_RULES:
        m = pattern.search(text)
        if m:
            out.append(
                {
                    "kind": "skill",
                    "params": {"skill": skill},
                    "confidence": conf,
                    "quote": m.group(0),
                    "source": "rules",
                }
            )
    return out


def _extract_two_person(text: str) -> List[Constraint]:
    if _TWO_PERSON_NEG.search(text):
        return []
    m = _TWO_PERSON_POS.search(text)
    if not m:
        return []
    return [
        {
            "kind": "two_person",
            "params": {},
            "confidence": 0.85,
            "quote": m.group(0),
            "source": "rules",
        }
    ]


def _extract_time_window(text: str) -> List[Constraint]:
    m = _TW_MUST.search(text)
    if m:
        h, mnt, ampm, pad = m.group(1), m.group(2), m.group(3), int(m.group(4))
        t = _parse_clock(h, mnt, ampm)
        return [
            {
                "kind": "time_window",
                "params": {"start_min": t - pad, "end_min": t + pad, "hard": True},
                "confidence": 0.95,
                "quote": m.group(0),
                "source": "rules",
            }
        ]

    m = _TW_AVOID_MORNING.search(text)
    if m:
        return [
            {
                "kind": "time_window",
                "params": {"start_min": 720, "hard": False},
                "confidence": 0.75,
                "quote": m.group(0),
                "source": "rules",
            }
        ]

    m = _TW_AFTER.search(text)
    if m:
        t = _parse_clock(m.group(1), m.group(2), m.group(3))
        return [
            {
                "kind": "time_window",
                "params": {"start_min": t, "hard": False},
                "confidence": 0.8,
                "quote": m.group(0),
                "source": "rules",
            }
        ]

    m = _TW_BEFORE.search(text)
    if m:
        t = _parse_clock(m.group(1), m.group(2), m.group(3))
        return [
            {
                "kind": "time_window",
                "params": {"end_min": t, "hard": False},
                "confidence": 0.8,
                "quote": m.group(0),
                "source": "rules",
            }
        ]

    return []


def _extract_same_nurse(text: str, roster: List[str]) -> List[Constraint]:
    if not roster:
        return []
    for pattern in _SAME_NURSE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        full = _resolve_name(m.group(1), roster)
        if full is None:
            continue
        conf = 0.93 if pattern is _SAME_NURSE_PATTERNS[0] else 0.9
        return [
            {
                "kind": "same_nurse",
                "params": {"nurse_name": full},
                "confidence": conf,
                "quote": m.group(0),
                "source": "rules",
            }
        ]
    return []


def _extract_nurse_pref(text: str, roster: List[str], claimed_names: set) -> List[Constraint]:
    m = _GENDER_PREF.search(text) or _GENDER_ALT.search(text)
    if m:
        gender = m.group(1).lower()
        if gender in ("woman",):
            gender = "female"
        elif gender in ("man",):
            gender = "male"
        return [
            {
                "kind": "nurse_pref",
                "params": {"gender": gender},
                "confidence": 0.8,
                "quote": m.group(0),
                "source": "rules",
            }
        ]

    if roster:
        for pattern in _NAME_PREF_PATTERNS:
            m = pattern.search(text)
            if not m:
                continue
            full = _resolve_name(m.group(1), roster)
            if full is None or full in claimed_names:
                continue
            return [
                {
                    "kind": "nurse_pref",
                    "params": {"nurse_name": full},
                    "confidence": 0.7,
                    "quote": m.group(0),
                    "source": "rules",
                }
            ]
    return []


def _extract_priority(text: str) -> List[Constraint]:
    m = _PRIORITY.search(text)
    if not m:
        return []
    return [
        {
            "kind": "priority",
            "params": {"level": "high"},
            "confidence": 0.8,
            "quote": m.group(0),
            "source": "rules",
        }
    ]


def _rule_based(text: str, roster: List[str]) -> List[Constraint]:
    out: List[Constraint] = []
    out.extend(_extract_skill(text))
    out.extend(_extract_two_person(text))
    out.extend(_extract_time_window(text))

    same = _extract_same_nurse(text, roster)
    out.extend(same)
    claimed = {c["params"]["nurse_name"] for c in same}

    out.extend(_extract_nurse_pref(text, roster, claimed))
    out.extend(_extract_priority(text))
    return out


_SYSTEM_PROMPT = (
    "You are a clinical scheduling assistant. Read one home-care note and "
    "extract explicit routing constraints ONLY (ignore small talk). "
    'Respond with strict JSON: {"constraints": [{"kind": one of '
    '"time_window"|"skill"|"two_person"|"same_nurse"|"nurse_pref"|"priority", '
    '"params": {...}, "confidence": 0..1, "quote": "<verbatim short quote>"}]}. '
    "For time_window use minutes-from-midnight keys start_min/end_min (only "
    "the bound(s) actually stated) and a boolean hard flag. For skill use "
    'params {"skill": one of "wound_care"|"insulin"|"lift_certified"|"palliative"}. '
    'For two_person use params {}. same_nurse is a HARD requirement: use it '
    'whenever the note says a specific named nurse is the ONLY one who may '
    'see this patient (e.g. "only Maria handles this house", "must be seen '
    'by James only", "insists on Priya only") — resolve the mentioned name '
    "to an EXACT entry from the provided roster and use params "
    '{"nurse_name": "<exact roster name>"}. nurse_pref is a SOFT preference '
    "only — use it for a gender/person preference that is NOT phrased as "
    'exclusive (e.g. "prefers a female nurse", "would rather have Elena if '
    'available, but any nurse is fine"): params {"gender": "female"|"male"} '
    'or params {"nurse_name": "<exact roster name>"}. Do not emit both '
    "same_nurse and nurse_pref for the same named-nurse mention. For "
    'priority use params {"level": "high"}. IMPORTANT: if a note explicitly '
    'negates a constraint (e.g. "no longer needs two-person assistance"), '
    "do NOT emit it. If nothing is stated, return an empty list."
)


def _try_llm(text: str, patient_id: str, roster: List[str]) -> Optional[List[Constraint]]:
    user_prompt = (
        f"Patient id: {patient_id}\n"
        f"Nurse roster: {roster}\n"
        f"Note: {text}"
    )
    data = llm.call_json(_SYSTEM_PROMPT, user_prompt)
    if not isinstance(data, dict):
        return None
    raw = data.get("constraints")
    if not isinstance(raw, list):
        return None

    out: List[Constraint] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind not in VALID_KINDS:
            continue
        params = item.get("params")
        if not isinstance(params, dict):
            continue
        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        confidence = max(0.0, min(1.0, confidence))
        out.append(
            {
                "kind": kind,
                "params": params,
                "confidence": confidence,
                "quote": str(item.get("quote", "")),
                "source": "ai",
            }
        )
    return out


def constraints(
    note_text: str,
    patient_id: str,
    roster: List[str],
    use_llm: bool = True,
) -> List[Constraint]:
    """Extract routing constraints hidden in ``note_text``.

    ``use_llm=True`` (default) attempts a live DeepSeek call first and falls
    back to the deterministic rule engine on any failure or unavailability.
    The automated test suite passes ``use_llm=False`` explicitly so results
    stay fully offline and deterministic.
    """
    text = note_text or ""

    if use_llm and llm.is_available():
        result = _try_llm(text, patient_id, roster)
        if result is not None:
            return result

    return _rule_based(text, roster)


__all__ = ["constraints", "VALID_KINDS"]
