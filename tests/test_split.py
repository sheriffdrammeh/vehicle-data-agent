"""Tests for the evaluation split, including the lock on eval/questions.toml.

No failure may reveal which questions are held out. pytest prints both sides of
a failed comparison, so anything derived from the real split is compared first
and only the resulting bool is asserted. Synthetic questions are drawn with
other seeds than SEED, because the same positions would be chosen.
"""

from __future__ import annotations

import tomllib
from collections import Counter
from pathlib import Path

import pytest

from vehicle_data_agent.split import (
    ANSWERABLE_CATEGORIES,
    REFUSAL_CATEGORIES,
    SEED,
    Split,
    main,
    sha256_hex,
    split_questions,
)

EVAL_DIR = Path(__file__).resolve().parents[1] / "eval"
QUESTIONS_PATH = EVAL_DIR / "questions.toml"
SPLIT_PATH = EVAL_DIR / "split.toml"

OTHER_SEEDS = range(200)
assert SEED not in OTHER_SEEDS


def load_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def follows_rules(questions: dict, split: Split) -> dict[str, bool]:
    """Each split rule by name, and whether the split follows it. Never ids."""
    answerable = {q["id"]: q["category"] for q in questions["answerable"]}
    refusal = {q["id"]: q["category"] for q in questions["refusal"]}
    held_answerable, held_refusal = set(split.answerable), set(split.refusal)
    refusals_per_category = Counter(refusal.get(i) for i in held_refusal)
    return {
        "no id listed twice": len(held_answerable) == len(split.answerable)
        and len(held_refusal) == len(split.refusal),
        "every id exists": held_answerable <= set(answerable) and held_refusal <= set(refusal),
        "answerable 10 held out": len(held_answerable) == 10,
        "answerable 20 golden": len(set(answerable) - held_answerable) == 20,
        "every category 1-6 held out": {answerable.get(i) for i in held_answerable}
        == set(ANSWERABLE_CATEGORIES),
        "refusal 5 held out": len(held_refusal) == 5,
        "refusal 5 golden": len(set(refusal) - held_refusal) == 5,
        "exactly one refusal per category A-E": refusals_per_category
        == dict.fromkeys(REFUSAL_CATEGORIES, 1),
    }


def broken_rules(questions: dict, split: Split) -> list[str]:
    return [rule for rule, ok in follows_rules(questions, split).items() if not ok]


@pytest.fixture
def questions() -> dict:
    """Synthetic questions with the real shape: 5 per category 1-6, 2 per A-E."""
    return {
        "answerable": [
            {"id": f"synthetic-{c}-{n}", "category": c}
            for c in ANSWERABLE_CATEGORIES
            for n in range(5)
        ],
        "refusal": [
            {"id": f"synthetic-{c}-{n}", "category": c}
            for c in REFUSAL_CATEGORIES
            for n in range(2)
        ],
    }


# -------------------------------------------------------- committed split

def test_questions_have_not_changed_since_the_split():
    expected = load_toml(SPLIT_PATH)["questions_sha256"]
    assert sha256_hex(QUESTIONS_PATH.read_bytes()) == expected, (
        "eval/questions.toml was edited after the split was locked"
    )


def test_rerunning_the_split_gives_exactly_the_committed_file(tmp_path):
    rerun = tmp_path / "split.toml"
    main([str(QUESTIONS_PATH), str(rerun)])
    identical = rerun.read_bytes() == SPLIT_PATH.read_bytes()
    assert identical, "re-running the split does not reproduce eval/split.toml"


def test_committed_split_follows_the_rules():
    held_out = load_toml(SPLIT_PATH)["held_out"]
    split = Split(tuple(held_out["answerable"]), tuple(held_out["refusal"]))
    broken = broken_rules(load_toml(QUESTIONS_PATH), split)
    assert broken == []


# ------------------------------------------------------------------ rules

def test_rules_hold_for_many_seeds(questions):
    broken = {
        seed: rules
        for seed in OTHER_SEEDS
        if (rules := broken_rules(questions, split_questions(questions, seed)))
    }
    assert broken == {}


def test_same_seed_gives_same_split_and_seeds_differ(questions):
    splits = [split_questions(questions, seed) for seed in OTHER_SEEDS]
    assert splits == [split_questions(questions, seed) for seed in OTHER_SEEDS]
    assert len(set(splits)) > 1


def test_every_question_can_be_held_out(questions):
    """No question is out of reach of the draw, for example the last in a pool."""
    drawn = set()
    for seed in OTHER_SEEDS:
        split = split_questions(questions, seed)
        drawn.update(split.answerable, split.refusal)
    assert drawn == {q["id"] for q in questions["answerable"] + questions["refusal"]}


# ------------------------------------------------------------------ input

def test_rejects_wrong_number_of_questions(questions):
    questions["answerable"].pop()
    with pytest.raises(ValueError, match="expected 30 answerable questions, found 29"):
        split_questions(questions, seed=1)


def test_rejects_unknown_category(questions):
    questions["refusal"][0]["category"] = "F"
    with pytest.raises(ValueError, match="refusal categories must be exactly"):
        split_questions(questions, seed=1)


def test_rejects_duplicate_ids(questions):
    questions["answerable"][1]["id"] = questions["answerable"][0]["id"]
    with pytest.raises(ValueError, match="not unique"):
        split_questions(questions, seed=1)


# -------------------------------------------------------------------- CLI

def test_cli_never_overwrites_an_existing_split(tmp_path):
    existing = tmp_path / "split.toml"
    existing.write_text("locked")
    with pytest.raises(SystemExit) as error:
        main([str(QUESTIONS_PATH), str(existing)])
    assert error.value.code == 2
    untouched = existing.read_text() == "locked"
    assert untouched, "the existing split was overwritten"


def test_cli_prints_no_question_ids(tmp_path, capfd, caplog):
    caplog.set_level(0)
    main([str(QUESTIONS_PATH), str(tmp_path / "split.toml")])
    captured = capfd.readouterr()
    output = captured.out + captured.err + caplog.text
    questions = load_toml(QUESTIONS_PATH)
    ids = [q["id"] for q in questions["answerable"] + questions["refusal"]]
    # The hash cannot match an id by chance: it is hex, and ids start with q or r.
    leaks = any(i in output for i in ids)
    assert "10 held out, 20 golden" in captured.err
    assert not leaks, "the CLI printed question ids"
