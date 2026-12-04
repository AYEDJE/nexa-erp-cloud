try:
    from num2words import num2words
except ImportError:
    num2words = None


def amount_to_words(amount: float, lang: str = "fr", currency: str = "FCFA") -> str:
    lang_normalized = str(lang or "fr").strip().lower()
    lang_code = lang_normalized if lang_normalized in {"fr", "en", "ar"} else "fr"
    display_currency = currency
    if currency.upper() == "FCFA":
        if lang_code == "fr":
            display_currency = "francs CFA"
        elif lang_code == "ar":
            display_currency = "فرنك افريقي"

    if num2words is None:
        return f"{amount} {display_currency}"

    try:
        units = int(amount)
        decimals = int(round((amount - units) * 100))
        words = num2words(units, lang=lang_code)

        if decimals > 0:
            decimals_words = num2words(decimals, lang=lang_code)
            if lang_code == "fr":
                return f"{words} {display_currency} et {decimals_words} centimes"
            elif lang_code == "en":
                return f"{words} {display_currency} and {decimals_words} cents"
            elif lang_code == "ar":
                return f"{words} {display_currency} و {decimals_words} سنتيم"
        else:
            return f"{words} {display_currency}"

    except Exception:
        return f"{amount} {display_currency}"