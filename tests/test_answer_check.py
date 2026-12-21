"""Tests for the number check. Pure: no Claude, no BigQuery, no network.

Most numbers here are chosen to be absent from the table and column
descriptions, so that a match can only come from the source under test.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from vehicle_data_agent import answer_check as module
from vehicle_data_agent.answer_check import (
    DESCRIPTIONS,
    HEDGES,
    QUESTION,
    ROWS,
    SQL,
    WORDS,
    check_numbers,
    find_hedges,
    normalize,
    read_numbers,
)
from vehicle_data_agent.load import POSTED_AT_FIRST_DATE, SCHEMA, TABLE_DESCRIPTION, TABLE_ID
from vehicle_data_agent.transform import MAX_PRICE_USD, MIN_PRICE_USD


def check(answer: str, *values, question: str = "", sql: str | None = None) -> dict:
    """{number as written: its sources}, for a result with one row per value."""
    rows = [{"v": value} for value in values]
    return {c.text: c.sources for c in check_numbers(answer, question, rows, sql)}


# ------------------------------------------------------------- the result

def test_numbers_come_in_order_and_repeats_are_kept():
    checks = check_numbers("7, 99 och 7", "", [{"n": 7}], None)
    assert [(c.text, c.sources) for c in checks] == [("7", (ROWS,)), ("99", ()), ("7", (ROWS,))]


def test_an_answer_without_numbers_has_nothing_to_check():
    assert check("Det finns en bil och ett släp.", 7) == {}


def test_every_matching_source_is_recorded():
    sql = f"SELECT COUNT(*) FROM `{TABLE_ID}` WHERE model_year = 2015 LIMIT 1"
    assert check("2015", 2015, question="Årsmodell 2015?", sql=sql) == {
        "2015": (ROWS, QUESTION, SQL, DESCRIPTIONS)
    }


# ---------------------------------------------------- values and positions

def test_numbers_are_read_with_their_value_and_place():
    text = "Priset är 17 500,50 USD, sju tusen färre, inte hundratals."
    numbers = list(read_numbers(text))
    assert [(n.text, n.value) for n in numbers] == [
        ("17 500,50", Decimal("17500.50")), ("sju tusen", Decimal(7_000)), ("hundratals", None),
    ]
    assert [text[n.start:n.end] for n in numbers] == [n.text for n in numbers]


def test_places_refer_to_the_normalized_text():
    text = "a\u030akte 37 mil"
    (number,) = read_numbers(text)
    assert normalize(text) == "åkte 37 mil"
    assert normalize(text)[number.start:number.end] == "37"
    assert normalize(text)[number.end:] == " mil"


def test_a_check_carries_the_value_and_place_of_its_number():
    answer = "Hundratals? Nej, 7,5 tusen."
    unread, found = check_numbers(answer, "", [{"n": 7_500}], None)
    assert (unread.number.value, unread.sources) == (None, ())
    assert (found.number.value, found.sources) == (Decimal(7_500), (ROWS,))
    assert answer[found.number.start:found.number.end] == found.text == "7,5 tusen"


# --------------------------------------------------------- Swedish formats

@pytest.mark.parametrize("text", [
    "12345", "12 345", "12\u00a0345", "12\u202f345", "12\u2009345", "12 345,0",
])
def test_thousand_separators(text):
    assert check(f"Det är {text} bilar.", 12_345) == {text: (ROWS,)}


@pytest.mark.parametrize("text", ["1 234 567,25", "1234567.25"])
def test_decimal_marks(text):
    assert check(text, 1_234_567.25) == {text: (ROWS,)}


def test_an_english_thousand_separator_is_not_accepted():
    assert check("12,345", 12_345) == {"12,345": ()}


def test_a_year_is_not_joined_with_the_number_after_it():
    assert check("År 2017 700 bilar", 2017, 700) == {"2017": (ROWS,), "700": (ROWS,)}


@pytest.mark.parametrize("dash", ["-", "−", "–"])
def test_a_minus_sign_must_match(dash):
    assert check(f"Skillnaden är {dash}7", -7) == {f"{dash}7": (ROWS,)}
    assert check(f"Skillnaden är {dash}7", 7) == {f"{dash}7": ()}


def test_a_number_without_a_minus_sign_may_come_from_a_negative_value():
    assert check("Det sjönk med 7", -7) == {"7": (ROWS,)}


@pytest.mark.parametrize("dash", ["-", "–"])
def test_a_dash_between_numbers_is_not_a_minus(dash):
    assert check(f"2016{dash}2018", 2016, 2018) == {"2016": (ROWS,), "2018": (ROWS,)}


# ---------------------------------------------------------------- rounding

@pytest.mark.parametrize("text", ["7,46", "7,5", "7", "7,456"])
def test_row_values_may_be_rounded_to_the_decimals_shown(text):
    assert check(text, 7.456) == {text: (ROWS,)}


@pytest.mark.parametrize("text", ["37,4", "37,45", "38", "37,4561"])
def test_wrong_rounding_is_untraceable(text):
    assert check(text, 37.456) == {text: ()}


@pytest.mark.parametrize("text", ["13 950", "13 951"])
def test_half_may_be_rounded_either_way(text):
    assert check(text, Decimal("13950.5")) == {text: (ROWS,)}


@pytest.mark.parametrize("text", ["13 960", "14 000", "14 tusen", "13,95 tusen", "0,01 miljoner"])
def test_rounding_to_tens_or_more_is_untraceable(text):
    assert check(text, 13_953) == {text: ()}


def test_question_and_sql_numbers_are_not_rounded():
    sql = f"SELECT 7.4 AS x FROM `{TABLE_ID}` LIMIT 1"
    assert check("7", question="Mer än 7,4?", sql=sql) == {"7": ()}


def test_a_share_turned_into_a_percentage_is_untraceable():
    assert check("23,4 %", 0.234) == {"23,4": ()}


# ------------------------------------------------------- words and scales

@pytest.mark.parametrize(("word", "value"), [
    ("noll", 0), ("två", 2), ("nio", 9), ("tio", 10), ("tolv", 12), ("nitton", 19),
    ("tjugo", 20), ("tjugoen", 21), ("tjugoett", 21), ("trettiosju", 37), ("nittionio", 99),
])
def test_number_words(word, value):
    assert WORDS[word] == value


def test_number_words_are_checked_in_any_case():
    assert check("Trettiosju bilar", 37) == {"Trettiosju": (ROWS,)}
    assert check("Trettiosju bilar", 38) == {"Trettiosju": ()}


def test_a_number_word_with_a_separate_ring_above_is_read():
    assert check("tva\u030a", 2) == {"två": (ROWS,)}


@pytest.mark.parametrize(("text", "value"), [
    ("7 tusen", 7_000), ("7k", 7_000), ("sju hundra", 700), ("7,25 miljoner", 7_250_000),
    ("7 mn", 7_000_000), ("7 miljarder", 7_000_000_000),
])
def test_scale_words_multiply(text, value):
    assert check(text, value) == {text: (ROWS,)}
    assert check(text, 7) == {text: ()}


@pytest.mark.parametrize("word", ["femtusen", "hundratals", "tusentals", "miljon"])
def test_large_numbers_in_words_are_never_passed(word):
    assert check(f"en {word} bilar", 1, 100, 1_000, 5_000, 1_000_000) == {word: ()}


# ------------------------------------------------------------ hedge words

def test_hedge_words_are_the_approved_ones():
    assert HEDGES == ("cirka", "ungefär", "drygt", "knappt", "nästan", "runt")


@pytest.mark.parametrize("word", HEDGES)
def test_every_hedge_word_is_found_in_any_case(word):
    for written in (word, word.capitalize(), word.upper()):
        assert find_hedges(f"Det är {written} 37 bilar.") == (written,)


def test_hedge_words_come_in_order_and_repeats_are_kept():
    assert find_hedges("Drygt 7, cirka 9 och drygt 7.") == ("Drygt", "cirka", "drygt")


def test_a_hedge_word_with_separate_dots_above_is_found():
    assert find_hedges("na\u0308stan 37") == ("nästan",)


@pytest.mark.parametrize("answer", [
    "Jag läste ca som delstaten CA: 37 bilar.", "En runtur på 37 mil.", "Det finns 37 bilar.",
], ids=["state_code", "inside_a_word", "none"])
def test_other_words_are_not_hedges(answer):
    assert find_hedges(answer) == ()


# -------------------------------------------------------------------- rows

@pytest.mark.parametrize("value", [
    7, 7.0, Decimal("7"), "ford 7", [1, 7], {"a": {"b": [7]}},
], ids=["int", "float", "decimal", "text", "array", "struct"])
def test_numbers_are_found_in_every_kind_of_row_value(value):
    assert check("7", value) == {"7": (ROWS,)}


@pytest.mark.parametrize("value", [date(2019, 7, 9), datetime(2019, 7, 9, 13, tzinfo=UTC)])
def test_parts_of_a_date_are_found(value):
    assert check("Den 9 juli 2019", value) == {"9": (ROWS,), "2019": (ROWS,)}
    assert check("2019-07-09", value) == {"2019": (ROWS,), "07": (ROWS,), "09": (ROWS,)}


def test_numbers_in_text_are_not_rounded():
    assert check("7", "motor 7.4") == {"7": ()}


@pytest.mark.parametrize("value", [None, True, float("nan"), float("inf")])
def test_values_that_are_not_numbers_match_nothing(value):
    assert check("1", value) == {"1": ()}


def test_column_names_in_the_rows_do_not_count():
    (found,) = check_numbers("37", "", [{"top37": 7}], None)
    assert (found.text, found.sources) == ("37", ())


# ---------------------------------------------------------------- question

@pytest.mark.parametrize("question", ["under 7 000 dollar", "under 7 tusen", "under sju tusen"])
def test_question_is_read_as_swedish(question):
    assert check("7 000", question=question) == {"7 000": (QUESTION,)}


def test_a_large_word_in_the_question_matches_nothing():
    assert check("7 och hundratals", question="hundratals?") == {"7": (), "hundratals": ()}


# --------------------------------------------------------------------- SQL

@pytest.mark.parametrize("literal", ["37", "37.0", "3.7e1", "'f-37'", "r'37$'", "'''37'''"])
def test_literals_in_the_sql_count(literal):
    sql = f"SELECT {literal} AS x FROM `{TABLE_ID}` LIMIT 1"
    assert check("37", sql=sql) == {"37": (SQL,)}


@pytest.mark.parametrize("sql", [
    f"SELECT id -- 37\nFROM `{TABLE_ID}` LIMIT 1",
    f"SELECT id /* 37 */ FROM `{TABLE_ID}` LIMIT 1",
    f"SELECT id AS top37 FROM `{TABLE_ID}` LIMIT 1",
    f"SELECT t.id AS `37` FROM `{TABLE_ID}` AS t LIMIT 1",
], ids=["line_comment", "block_comment", "alias", "quoted_alias"])
def test_other_parts_of_the_sql_do_not_count(sql):
    assert check("37", sql=sql) == {"37": ()}


# ------------------------------------------------------------ descriptions

def test_the_period_and_the_cutoffs_come_from_the_descriptions():
    low, high = (f"{n:,}".replace(",", " ") for n in (MIN_PRICE_USD, MAX_PRICE_USD))
    year = str(POSTED_AT_FIRST_DATE.year)
    assert check(f"Data täcker bara april till maj {year}, priser {low}–{high} USD.") == {
        year: (DESCRIPTIONS,), low: (DESCRIPTIONS,), high: (DESCRIPTIONS,),
    }


def test_descriptions_follow_a_change_in_load(monkeypatch):
    monkeypatch.setattr(module, "TABLE_DESCRIPTION", "At most 7,777 doors.")
    monkeypatch.setattr(module, "SCHEMA", ())
    assert check("7 777 och 2021") == {"7 777": (DESCRIPTIONS,), "2021": ()}


def test_a_type_name_in_a_description_is_not_a_number():
    descriptions = TABLE_DESCRIPTION + "".join(field.description for field in SCHEMA)
    assert "INT64" in descriptions
    assert check("64") == {"64": ()}


# ------------------------------------------------------ no successful query

def test_without_a_query_only_the_question_and_the_descriptions_count():
    answer = "Jag kan inte svara om 2037: data är från 2021. Det var nog 7 700 bilar."
    assert check(answer, question="Hur blir det 2037?") == {
        "2037": (QUESTION,), "2021": (DESCRIPTIONS,), "7 700": (),
    }
