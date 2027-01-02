from string import Formatter

from premura.texts import Text


def placeholders(text):
    return {name for _, name, _, _ in Formatter().parse(text) if name is not None}


def test_both_languages_have_the_same_placeholders():
    assert [text.name for text in Text if placeholders(text.english) != placeholders(text.chinese)] == []
