from sqlalchemy import Column, MetaData, String, Table
from sqlalchemy.dialects import postgresql

from atsig_common.db.search import (
    MAX_SEARCH_WORDS,
    fold_text,
    search_words,
    word_in,
    words_search,
)

person = Table(
    "person",
    MetaData(),
    Column("first_name", String),
    Column("last_name", String),
)


def compile_pg(clause) -> tuple[str, list]:
    compiled = clause.compile(dialect=postgresql.dialect())
    return str(compiled), list(compiled.params.values())


def test_fold_ignores_case_greek_accents_and_final_sigma():
    assert fold_text("Πληροφορικής") == "πληροφορικησ"
    assert fold_text("ΠΛΗΡΟΦΟΡΙΚΗΣ") == "πληροφορικησ"
    assert fold_text("Μαΐου Ϊ") == "μαιου ι"


def test_fold_reads_a_decomposed_accent_as_the_composed_one():
    assert fold_text("ά") == "α"


def test_words_are_folded_and_split():
    assert search_words("  Μαρία   Παπαδοπούλου ") == ["μαρια", "παπαδοπουλου"]


def test_ignored_words_are_left_out_unless_nothing_remains():
    assert search_words("MSc in Law", ignore={"msc", "in"}) == ["law"]
    assert search_words("MSc in", ignore={"msc", "in"}) == ["msc", "in"]


def test_blanks_only_stay_one_word_and_long_terms_are_cut():
    assert search_words("   ") == ["   "]
    assert len(search_words("a " * 50)) == MAX_SEARCH_WORDS


def test_every_word_must_be_in_one_of_the_columns():
    sql, params = compile_pg(
        words_search(["maria", "pap"], person.c.first_name, person.c.last_name)
    )
    assert sql.count(" LIKE ") == 4
    assert sql.count(" OR ") == 2
    assert sql.count(" AND ") == 1
    assert "translate(lower(person.first_name)" in sql
    assert {"maria", "pap"} <= set(params)


def test_like_wildcards_of_the_word_are_text():
    sql, params = compile_pg(word_in("a_b%", person.c.first_name))
    assert "ESCAPE" in sql
    assert "a/_b/%" in params


def test_word_start_is_a_regex_with_the_word_escaped():
    sql, params = compile_pg(word_in("c++", person.c.first_name, word_start=True))
    assert " ~ " in sql
    assert r"\mc\+\+" in params


def test_word_that_begins_with_a_sign_has_no_start_anchor():
    _, params = compile_pg(word_in("(msc", person.c.first_name, word_start=True))
    assert r"\(msc" in params
