"""Tests for careroute.notes (corpus generator) and careroute.ai.extract
(offline rule-based constraint extractor).

These tests are fully offline/deterministic: every call to
``extract.constraints`` passes ``use_llm=False`` so nothing here depends on
network access or the DeepSeek key. This is "the offline fallback" the
project brief calls out as what the test suite scores.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Self-contained import bootstrap: make ``src/`` importable regardless of
# whether the project has been ``pip install -e``'d yet (it may not have been,
# since several agents are landing files in parallel).
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest

from careroute import notes
from careroute.ai import extract

NURSE_NAMES = ["Maria Alvarez", "James Chen", "Priya Nair", "Devon Brooks", "Elena Petrova"]


def _make_scenario(n_patients: int = 40) -> dict:
    nurses = [
        {
            "id": f"n{i}",
            "name": name,
            "skills": ["wound_care", "insulin", "lift_certified", "palliative"],
            "shift_start_min": 420,
            "shift_end_min": 1080,
        }
        for i, name in enumerate(NURSE_NAMES)
    ]
    patients = []
    for i in range(n_patients):
        patients.append(
            {
                "id": f"p{i}",
                "name": f"Patient {i}",
                "x_km": float(i % 12),
                "y_km": float((i * 3) % 12),
                "care_type": "general",
                "duration_min": 30,
                "base_window": [420, 1080],
                "history_nurse_id": "n0",
                "required_skills": [],
                "flags": [],
            }
        )
    size = n_patients + 1
    travel_min = [[0 if a == b else 10 for b in range(size)] for a in range(size)]
    return {"nurses": nurses, "patients": patients, "travel_min": travel_min}


def _match_key(c: dict) -> tuple:
    return (c["kind"], tuple(sorted(c["params"].items())))


def _score(notes_list, roster):
    tp = fp = fn = 0
    for note in notes_list:
        extracted = extract.constraints(note["text"], note["patient_id"], roster, use_llm=False)
        truth_remaining = [_match_key(c) for c in note["truth"]]
        for c in extracted:
            k = _match_key(c)
            if k in truth_remaining:
                truth_remaining.remove(k)
                tp += 1
            else:
                fp += 1
        fn += len(truth_remaining)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    return precision, recall, tp, fp, fn


# ---------------------------------------------------------------------------
# Corpus generation sanity
# ---------------------------------------------------------------------------


def test_corpus_shape_and_size():
    scenario = _make_scenario(40)
    corpus = notes.corpus(scenario, seed=42)
    assert len(corpus) >= len(scenario["patients"])
    assert len(corpus) >= 45  # "~50 notes per scenario"
    valid_ids = {p["id"] for p in scenario["patients"]}
    for note in corpus:
        assert note["patient_id"] in valid_ids
        assert isinstance(note["text"], str) and note["text"].strip()
        assert isinstance(note["truth"], list)
        for c in note["truth"]:
            assert c["kind"] in extract.VALID_KINDS
            assert isinstance(c["params"], dict)


def test_corpus_is_deterministic():
    scenario = _make_scenario(40)
    a = notes.corpus(scenario, seed=42)
    b = notes.corpus(scenario, seed=42)
    assert a == b


def test_corpus_varies_with_larger_scenario():
    # n_patients above target -> one note per patient, no padding needed.
    scenario = _make_scenario(60)
    corpus = notes.corpus(scenario, seed=42)
    assert len(corpus) == 60


# ---------------------------------------------------------------------------
# Precision / recall on the seed-42 corpus (the actual bar from the brief)
# ---------------------------------------------------------------------------


def test_precision_recall_on_seed42_corpus():
    scenario = _make_scenario(40)
    roster = [n["name"] for n in scenario["nurses"]]
    corpus = notes.corpus(scenario, seed=42)
    precision, recall, tp, fp, fn = _score(corpus, roster)
    assert precision >= 0.85, f"precision={precision:.3f} tp={tp} fp={fp} fn={fn}"
    assert recall >= 0.75, f"recall={recall:.3f} tp={tp} fp={fp} fn={fn}"


def test_precision_recall_on_alternate_seed():
    # Robustness check: thresholds should hold beyond the pinned seed too.
    scenario = _make_scenario(40)
    roster = [n["name"] for n in scenario["nurses"]]
    corpus = notes.corpus(scenario, seed=123)
    precision, recall, tp, fp, fn = _score(corpus, roster)
    assert precision >= 0.85, f"precision={precision:.3f} tp={tp} fp={fp} fn={fn}"
    assert recall >= 0.75, f"recall={recall:.3f} tp={tp} fp={fp} fn={fn}"


# ---------------------------------------------------------------------------
# Negation — the tricky case called out in the project's Definition of Done
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", notes.TWO_PERSON_NEGATED)
def test_two_person_negation_suppressed(text):
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    kinds = [c["kind"] for c in result]
    assert "two_person" not in kinds, f"false positive two_person from negated text: {text!r} -> {result}"


@pytest.mark.parametrize("text,quote", notes.TWO_PERSON_POSITIVE)
def test_two_person_positive_detected(text, quote):
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "two_person"]
    assert len(matches) == 1, f"expected exactly one two_person constraint for {text!r}, got {result}"
    assert matches[0]["params"] == {}
    assert 0.0 <= matches[0]["confidence"] <= 1.0
    assert matches[0]["source"] == "rules"


# ---------------------------------------------------------------------------
# same_nurse — the spec's own demo example
# ---------------------------------------------------------------------------


def test_same_nurse_spec_example_dog_aggressive():
    text = "Dog is aggressive, only Maria handles this house."
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "same_nurse"]
    assert len(matches) == 1
    assert matches[0]["params"]["nurse_name"] == "Maria Alvarez"
    assert matches[0]["confidence"] >= 0.9
    assert "Maria" in matches[0]["quote"]


def test_same_nurse_sentence_initial_only_audit_example():
    # Audit MINOR: a sentence-initial, capitalised "Only <Name> handles..."
    # used to be missed because the rule literal was lower-case "only".
    text = "Only Maria handles this house."
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "same_nurse"]
    assert len(matches) == 1, f"{text!r} -> {result}"
    assert matches[0]["params"]["nurse_name"] == "Maria Alvarez"
    assert matches[0]["quote"].startswith("Only")


@pytest.mark.parametrize("full_name", NURSE_NAMES)
def test_same_nurse_sentence_initial_only_every_roster_name(full_name):
    first = full_name.split()[0]
    # capitalised, at the very start of the note, and after a preceding sentence
    for text in (f"Only {first} handles this house.",
                 f"Front door sticks. Only {first} handles the dog."):
        result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
        matches = [c for c in result if c["kind"] == "same_nurse"]
        assert len(matches) == 1, f"{text!r} -> {result}"
        assert matches[0]["params"]["nurse_name"] == full_name


def test_same_nurse_only_non_name_is_not_a_false_bind():
    # "Only" followed by a common lower-case word must NOT bind a nurse.
    text = "Only visiting nurses are allowed inside the gate."
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    assert [c for c in result if c["kind"] == "same_nurse"] == []


@pytest.mark.parametrize("template,quote_template", notes.SAME_NURSE_TEMPLATES)
def test_same_nurse_all_templates_resolve_every_roster_name(template, quote_template):
    for full_name in NURSE_NAMES:
        first = full_name.split()[0]
        text = template.format(name=first)
        result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
        matches = [c for c in result if c["kind"] == "same_nurse"]
        assert len(matches) == 1, f"{text!r} -> {result}"
        assert matches[0]["params"]["nurse_name"] == full_name


# ---------------------------------------------------------------------------
# time_window
# ---------------------------------------------------------------------------


def test_time_window_hard_must_pattern():
    text = notes.TIME_MUST_TEMPLATE.format(clock="8am", pad=30)
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "time_window"]
    assert len(matches) == 1
    assert matches[0]["params"] == {"start_min": 450, "end_min": 510, "hard": True}
    assert matches[0]["confidence"] >= 0.9


def test_time_window_after_pattern():
    text = notes.TIME_AFTER_TEMPLATE.format(clock="2pm")
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "time_window"]
    assert len(matches) == 1
    assert matches[0]["params"] == {"start_min": 14 * 60, "hard": False}


def test_time_window_before_pattern():
    text = notes.TIME_BEFORE_TEMPLATE.format(clock="10am")
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "time_window"]
    assert len(matches) == 1
    assert matches[0]["params"] == {"end_min": 10 * 60, "hard": False}


def test_time_window_avoid_morning_pattern():
    text = notes.TIME_AVOID_MORNING_TEMPLATE
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "time_window"]
    assert len(matches) == 1
    assert matches[0]["params"] == {"start_min": 720, "hard": False}


# ---------------------------------------------------------------------------
# skill
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "skill,sentence,quote",
    [(skill, s, q) for skill, examples in notes.SKILL_SENTENCES.items() for s, q in examples],
)
def test_skill_detection(skill, sentence, quote):
    result = extract.constraints(sentence, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "skill"]
    assert len(matches) == 1, f"{sentence!r} -> {result}"
    assert matches[0]["params"] == {"skill": skill}


# ---------------------------------------------------------------------------
# nurse_pref
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sentence,gender,quote", notes.NURSE_PREF_GENDER)
def test_nurse_pref_gender_detection(sentence, gender, quote):
    result = extract.constraints(sentence, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "nurse_pref"]
    assert len(matches) == 1, f"{sentence!r} -> {result}"
    assert matches[0]["params"] == {"gender": gender}


@pytest.mark.parametrize("template", notes.NURSE_PREF_NAME_TEMPLATES)
def test_nurse_pref_name_detection(template):
    full_name = NURSE_NAMES[2]
    first = full_name.split()[0]
    text = template.format(name=first)
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "nurse_pref"]
    assert len(matches) == 1, f"{text!r} -> {result}"
    assert matches[0]["params"] == {"nurse_name": full_name}


# ---------------------------------------------------------------------------
# priority
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sentence,quote", notes.PRIORITY_SENTENCES)
def test_priority_detection(sentence, quote):
    result = extract.constraints(sentence, "p0", NURSE_NAMES, use_llm=False)
    matches = [c for c in result if c["kind"] == "priority"]
    assert len(matches) == 1
    assert matches[0]["params"] == {"level": "high"}


# ---------------------------------------------------------------------------
# distractors -> no constraints at all
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sentence", notes.DISTRACTOR_SENTENCES)
def test_distractor_yields_no_constraints(sentence):
    result = extract.constraints(sentence, "p0", NURSE_NAMES, use_llm=False)
    assert result == []


# ---------------------------------------------------------------------------
# Contract shape
# ---------------------------------------------------------------------------


def test_output_contract_shape():
    text = (
        "Dog is aggressive, only Maria handles this house. "
        "Insulin must be given at 8am (±30 min), please don't be late. "
        "High priority — please do not skip this visit."
    )
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    assert len(result) >= 2
    for c in result:
        assert set(c.keys()) == {"kind", "params", "confidence", "quote", "source"}
        assert c["kind"] in extract.VALID_KINDS
        assert isinstance(c["params"], dict)
        assert isinstance(c["confidence"], float)
        assert 0.0 <= c["confidence"] <= 1.0
        assert isinstance(c["quote"], str) and c["quote"]
        assert c["source"] in ("ai", "rules")


def test_empty_note_text_yields_no_constraints():
    assert extract.constraints("", "p0", NURSE_NAMES, use_llm=False) == []


def test_use_llm_false_never_touches_network(monkeypatch):
    # Even if a key were configured, use_llm=False must short-circuit before
    # ai.llm is ever consulted.
    from careroute.ai import llm as llm_mod

    def _boom(*a, **kw):
        raise AssertionError("llm.call_json should not be called when use_llm=False")

    monkeypatch.setattr(llm_mod, "call_json", _boom)
    monkeypatch.setattr(llm_mod, "is_available", lambda: True)
    text = "Dog is aggressive, only Maria handles this house."
    result = extract.constraints(text, "p0", NURSE_NAMES, use_llm=False)
    assert any(c["kind"] == "same_nurse" for c in result)
