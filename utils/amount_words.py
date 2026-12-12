"""Сумма прописью для товарного чека: 151000 → «Сто пятьдесят одна тысяча тенге 00 тиын»."""

_ONES = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_ONES_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать",
          "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]
_SCALES = [(("", "", ""), 'm'), (("тысяча", "тысячи", "тысяч"), 'f'), (("миллион", "миллиона", "миллионов"), 'm'),
           (("миллиард", "миллиарда", "миллиардов"), 'm')]


def _plural(n, forms):
    n = n % 100
    if 11 <= n <= 19:
        return forms[2]
    return forms[0] if n % 10 == 1 else forms[1] if 2 <= n % 10 <= 4 else forms[2]


def _triad(n, gender):
    words = [_HUNDREDS[n // 100]]
    rest = n % 100
    if 10 <= rest <= 19:
        words.append(_TEENS[rest - 10])
    else:
        words += [_TENS[rest // 10], (_ONES_F if gender == 'f' else _ONES)[rest % 10]]
    return [w for w in words if w]


def number_words(n):
    n = int(n)
    if n == 0:
        return "ноль"
    if n < 0:
        return "минус " + number_words(-n)
    words, i = [], 0
    while n and i < len(_SCALES):
        n, triad = divmod(n, 1000)
        if triad:
            forms, gender = _SCALES[i]
            part = _triad(triad, gender) + ([_plural(triad, forms)] if forms[0] else [])
            words = part + words
        i += 1
    return " ".join(words)


def amount_words(amount, currency="тенге"):
    """Сумма прописью с заглавной буквы; копейки (тиыны) — цифрами."""
    from decimal import Decimal, ROUND_HALF_UP
    value = Decimal(str(amount or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    whole, frac = divmod(abs(value), 1)
    text = number_words(int(whole))
    text = ("минус " if value < 0 else "") + text
    return f"{text[0].upper()}{text[1:]} {currency} {int(frac * 100):02d} тиын"
