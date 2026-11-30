from app.slug import slugify
from app.words import count, words


def test_slugify_ascii():
    assert slugify("Hello, World!") == "hello-world"


def test_words_and_count():
    assert words("Det er en god dag") == ["Det", "er", "en", "god", "dag"]
    assert count("one two") == 2
