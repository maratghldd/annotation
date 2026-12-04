"""Тесты определения языка."""
from core.language import detect_language

RUSSIAN = (
    "Документ представляет собой методические рекомендации по защите терминалов "
    "спутниковой связи от радиоэлектронного воздействия. Рабочая группа офицеров "
    "разработала практические методы, включая углубление терминалов в землю и "
    "использование клетки Фарадея. Необходимо также учитывать влияние РЭБ на "
    "скорость передачи данных и обеспечивать работоспособность оборудования."
)

UKRAINIAN = (
    "Документ містить методичні рекомендації щодо захисту терміналів супутникового "
    "зв'язку від радіоелектронного впливу. Робоча група офіцерів розробила практичні "
    "методи, які включають заглиблення терміналів у землю та використання клітки "
    "Фарадея. Також треба враховувати вплив РЕБ на швидкість передавання даних."
)

ENGLISH = (
    "This document provides methodological recommendations for protecting satellite "
    "communication terminals from electronic warfare. The working group developed "
    "practical methods including burying terminals and using a Faraday cage."
)


def test_detects_russian():
    assert detect_language(RUSSIAN) == "ru"


def test_detects_ukrainian():
    assert detect_language(UKRAINIAN) == "uk"


def test_detects_english_as_other():
    assert detect_language(ENGLISH) == "other"


def test_short_text_is_unknown():
    assert detect_language("Привет") == "unknown"
    assert detect_language("") == "unknown"


def test_russian_without_specific_letters_is_russian():
    text = " ".join(["Договор поставки оборудования и оказания услуг"] * 10)
    assert detect_language(text) == "ru"


def test_mixed_latin_and_cyrillic():
    text = "Starlink терминал защита документа " * 20 + "GPS antenna " * 10
    assert detect_language(text) in ("ru", "other")
