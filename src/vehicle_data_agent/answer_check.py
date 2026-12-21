"""Trace every number in an answer to where it can have come from.

Pure: no network and no files. The model writes the answer text freely, so its
numbers are checked here, against four sources: the returned rows, the question,
the literals in the SQL that ran, and the table and column descriptions the
model was given. A number that matches none of them is untraceable.

A match shows that the number exists in a source, not that it is used correctly:
"5" also matches the day in a date. That is why the sources are recorded.

Also finds hedge words such as "cirka", because answers must give exact numbers.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

import sqlglot
from sqlglot.tokens import TokenType

from vehicle_data_agent.load import SCHEMA, TABLE_DESCRIPTION
from vehicle_data_agent.validate import DIALECT

ROWS, QUESTION, SQL, DESCRIPTIONS = "rows", "question", "sql", "descriptions"


@dataclass(frozen=True)
class Number:
    """One number in Swedish text. start and end are its place in normalize(text)."""

    text: str
    value: Decimal | None  # None when it cannot be read, such as "hundratals"
    start: int
    end: int
    decimals: int = 0
    signed: bool = False


@dataclass(frozen=True)
class NumberCheck:
    """One number in the answer and every source it matches."""

    number: Number
    sources: tuple[str, ...]  # empty when the number is untraceable

    @property
    def text(self) -> str:
        """The number as written."""
        return self.number.text


# -------------------------------------------------------- reading Swedish

SPACES = " \u00a0\u2009\u202f"  # ordinary, no-break, thin and narrow no-break
# Spaces group thousands; comma or point is the decimal mark. So an English
# "12,345" is 12.345, as a Swedish reader would take it. A dash is a minus only
# where a word or number does not come before it: not in "2015-2018" or "f-150".
TOKEN = re.compile(
    rf"(?P<digits>(?:(?<![\w)])[-−–])?"
    rf"(?:\d{{1,3}}(?:[{SPACES}]\d{{3}}(?!\d))+|\d+)(?:[.,]\d+)?)"
    r"|(?P<word>[^\W\d_]+)"
)

SCALES = {
    "hundra": 100, "tusen": 1_000, "k": 1_000,
    "miljon": 10**6, "miljoner": 10**6, "mn": 10**6,
    "miljard": 10**9, "miljarder": 10**9, "mdr": 10**9,
}
SCALE = re.compile(rf"[{SPACES}]?({'|'.join(SCALES)})\b", re.IGNORECASE)
# Not read as numbers, but never passed either: "femtusen", "hundratals", "en miljon".
LARGE_WORD = re.compile("hundra|tusen|miljon|miljard")

_ONES = ("två", "tre", "fyra", "fem", "sex", "sju", "åtta", "nio")  # 2 to 9
_TEENS = (
    "tio", "elva", "tolv", "tretton", "fjorton", "femton", "sexton", "sjutton", "arton", "nitton",
)
_TENS = ("tjugo", "trettio", "fyrtio", "femtio", "sextio", "sjuttio", "åttio", "nittio")
# "en" and "ett" alone are left out, because they are also articles.
WORDS = {
    "noll": 0,
    **{word: n for n, word in enumerate(_ONES, start=2)},
    **{word: n for n, word in enumerate(_TEENS, start=10)},
    **{
        tens + ones: 10 * t + n
        for t, tens in enumerate(_TENS, start=2)
        for ones, n in [("", 0), ("en", 1), ("ett", 1), *zip(_ONES, range(2, 10))]
    },
}


def normalize(text: str) -> str:
    """The text with letters such as "å" always written as one character."""
    return unicodedata.normalize("NFC", text)


def read_numbers(text: str) -> Iterator[Number]:
    """Every number in Swedish text, in digits or words, in order."""
    text = normalize(text)
    position = 0
    while match := TOKEN.search(text, position):
        position = match.end()
        signed, decimals = False, 0
        if digits := match["digits"]:
            plain = re.sub(rf"[{SPACES}]", "", digits).replace(",", ".")
            signed = not plain[0].isdigit()
            value = Decimal(plain.lstrip("-−–")) * (-1 if signed else 1)
            decimals = len(plain.partition(".")[2])
        else:
            word = match["word"].lower()
            if word not in WORDS:
                if LARGE_WORD.search(word):
                    yield Number(match[0], None, match.start(), match.end())
                continue
            value = Decimal(WORDS[word])

        if scale := SCALE.match(text, position):
            position = scale.end()
            factor = SCALES[scale[1].lower()]
            value *= factor
            decimals = max(0, decimals - (len(str(factor)) - 1))
        start = match.start()
        yield Number(text[start:position], value, start, position, decimals, signed)


# ----------------------------------------------------------- hedge words

# Not "ca": it is also the state code for California.
HEDGES = ("cirka", "ungefär", "drygt", "knappt", "nästan", "runt")
HEDGE = re.compile(rf"\b(?:{'|'.join(HEDGES)})\b", re.IGNORECASE)


def find_hedges(answer: str) -> tuple[str, ...]:
    """Every hedge word in the answer, in order and as written."""
    return tuple(HEDGE.findall(normalize(answer)))


# --------------------------------------------------------------- sources

# Text in the data, the SQL and the descriptions: "f-150", "2021-04-05", "200,000".
# INT64 in a description is a type name, not a number.
PLAIN = re.compile(r"(?<!INT)(?<!\d)(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?")
TEXT_LITERALS = {TokenType.STRING, TokenType.RAW_STRING}


def _read_plain(text: str) -> set[Decimal]:
    return {Decimal(number.replace(",", "")) for number in PLAIN.findall(text)}


def _row_numbers(value: object) -> tuple[set[Decimal], set[Decimal]]:
    """Numbers in a row value: those that may be rounded, and those that may not."""
    if value is None or isinstance(value, bool):
        return set(), set()
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        return ({number} if number.is_finite() else set()), set()
    if isinstance(value, (dict, list, tuple)):
        parts = value.values() if isinstance(value, dict) else value
        found = [_row_numbers(part) for part in parts]
        return set().union(*(f[0] for f in found)), set().union(*(f[1] for f in found))
    return set(), _read_plain(str(value))  # text, and dates as the model sees them


def _sql_numbers(sql: str) -> set[Decimal]:
    """Numbers in the literals. Comments, column names and table names do not count."""
    numbers = set()
    for token in sqlglot.tokenize(sql, dialect=DIALECT):
        if token.token_type is TokenType.NUMBER:
            numbers.add(Decimal(token.text))
        elif token.token_type in TEXT_LITERALS:
            numbers |= _read_plain(token.text)
    return numbers


def _description_numbers() -> set[Decimal]:
    texts = [TABLE_DESCRIPTION, *(field.description for field in SCHEMA)]
    return set().union(*map(_read_plain, texts))


# ----------------------------------------------------------------- check

def _matches(number: Number, value: Decimal, *, rounded: bool = False) -> bool:
    """Equal, or equal after rounding to the decimals shown; never to tens or more.

    Without a minus sign only the size is compared: "sjönk med 5" may come from -5.
    """
    if not number.signed:
        value = abs(value)
    tolerance = Decimal(5).scaleb(-number.decimals - 1) if rounded else 0
    return abs(number.value - value) <= tolerance


def check_numbers(
    answer: str, question: str, rows: list[dict], sql: str | None
) -> tuple[NumberCheck, ...]:
    """Every number in the answer, in order, with the sources it matches.

    Without a successful query, rows is empty and sql is None, so only the
    question and the descriptions are left as sources.
    """
    roundable, fixed = _row_numbers(rows)
    exact = {
        ROWS: fixed,
        QUESTION: {n.value for n in read_numbers(question) if n.value is not None},
        SQL: _sql_numbers(sql) if sql is not None else set(),
        DESCRIPTIONS: _description_numbers(),
    }
    checks = []
    for number in read_numbers(answer):
        sources = []
        if number.value is not None:
            sources = [
                source for source, values in exact.items()
                if any(_matches(number, value) for value in values)
                or (source == ROWS and any(_matches(number, v, rounded=True) for v in roundable))
            ]
        checks.append(NumberCheck(number, tuple(sources)))
    return tuple(checks)
