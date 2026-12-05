"""
Free text search for the lists of the services (PostgreSQL).

A search term is split into words, and every word has to be found in at least one of
the given columns, so "maria papadopoulou" finds the first and the last name even
though they are two columns. Case, the Greek accents and the final sigma are ignored.
No extension and no migration is needed: the columns are folded in the query, so an
index on them is not used.
"""

import re
import unicodedata
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, true

# A term longer than this is cut: every word adds a condition for every column
MAX_SEARCH_WORDS = 10

_ACCENTED = "άέήίόύώϊϋΐΰς"
_PLAIN = "αεηιουωιυιυσ"
_FOLD_TABLE = str.maketrans(_ACCENTED, _PLAIN)


def fold_text(text: str) -> str:
    """`text` as it is compared: lower case, without Greek accents."""
    return unicodedata.normalize("NFC", text).lower().translate(_FOLD_TABLE)


def fold(column: Any) -> ColumnElement[str]:
    """The same folding as `fold_text`, for a text column or expression."""
    return func.translate(func.lower(column), _ACCENTED, _PLAIN)


def search_words(text: str, *, ignore: Collection[str] = ()) -> list[str]:
    """
    The folded words of a search term, at most `MAX_SEARCH_WORDS`. The words of
    `ignore` are left out, unless nothing else would remain. A term of blanks only is
    one word, so that it keeps matching as it is written.
    """
    folded = fold_text(text)
    words = folded.split()
    ignored = {fold_text(word) for word in ignore}
    kept = [word for word in words if word not in ignored]
    return (kept or words or [folded])[:MAX_SEARCH_WORDS]


def word_in(word: str, *columns: Any, word_start: bool = False) -> ColumnElement[bool]:
    """
    `word` is in one of the columns: anywhere, or with `word_start` only where a word
    begins ("art" finds "Arts", not "Smart"). The word is text, never a pattern.
    """
    word = fold_text(word)
    if word_start:
        # `\m` is the start of a word in PostgreSQL; a word that begins with a sign
        # ("+30", "(msc)") has no such start to ask for
        anchor = r"\m" if word[:1].isalnum() else ""
        pattern = anchor + re.escape(word)
        return or_(*(fold(column).regexp_match(pattern) for column in columns))
    return or_(*(fold(column).contains(word, autoescape=True) for column in columns))


def words_search(
    words: Sequence[str], *columns: Any, word_start: bool = False
) -> ColumnElement[bool]:
    """
    Every word of `words` (see `search_words`) is in one of the columns::

        query.where(words_search(search_words(q), User.first_name, User.last_name))
    """
    return and_(
        true(), *(word_in(word, *columns, word_start=word_start) for word in words)
    )
