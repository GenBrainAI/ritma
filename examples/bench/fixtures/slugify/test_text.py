from text import slugify, words


def test_words_still_work():
    assert words("a b") == ["a", "b"]


def test_slugify_lowercases_and_joins_with_hyphens():
    assert slugify("Hello, World!") == "hello-world"


def test_slugify_collapses_separators_and_trims():
    assert slugify("  Ritma -- bench  2 ") == "ritma-bench-2"
