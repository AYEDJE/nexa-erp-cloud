from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List

CENT = Decimal("0.01")


def to_decimal(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Valeur numérique invalide : {value}") from exc


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def calculate_invoice_line(
    quantity: Any,
    unit_price_ht: Any,
    tva_rate: Any = 0,
    discount: Any = 0,
) -> Dict[str, Decimal]:
    """Calcul unique et centralisé d'une ligne de facture/devis/commande."""
    qty = to_decimal(quantity)
    price = to_decimal(unit_price_ht)
    rate = to_decimal(tva_rate)
    disc = to_decimal(discount)

    if qty < 0 or price < 0 or rate < 0 or disc < 0:
        raise ValueError("Les quantités, prix, taux TVA et remises doivent être positifs.")

    raw_ht = (qty * price) - disc
    if raw_ht < 0:
        raw_ht = Decimal("0")

    line_ht = money(raw_ht)
    line_tva = money(line_ht * (rate / Decimal("100")))
    line_ttc = money(line_ht + line_tva)

    return {
        "total_ht": line_ht,
        "total_tva": line_tva,
        "total_ttc": line_ttc,
    }


def calculate_invoice_totals(items: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Calcule l'ensemble des lignes et les totaux globaux HT / TVA / TTC."""
    calculated_lines: List[Dict[str, Any]] = []
    total_ht = Decimal("0")
    total_tva = Decimal("0")

    for item in items:
        line = calculate_invoice_line(
            quantity=item.get("quantity", 0),
            unit_price_ht=item.get("unit_price_ht", 0),
            tva_rate=item.get("tva_rate", 0),
            discount=item.get("discount", 0),
        )
        total_ht += line["total_ht"]
        total_tva += line["total_tva"]
        calculated_lines.append({**item, **line})

    total_ht = money(total_ht)
    total_tva = money(total_tva)
    total_ttc = money(total_ht + total_tva)

    return {
        "lines": calculated_lines,
        "total_ht": total_ht,
        "tax_amount": total_tva,
        "total_ttc": total_ttc,
    }


def calculate_period_amount(
    principal: Decimal,
    periods: Iterable[dict],
) -> dict:
    """Calcule des intérêts simples par période."""
    if principal < 0:
        raise ValueError("Le principal ne peut pas être négatif.")

    total_interest = Decimal("0")
    details = []

    for period in periods:
        start = date.fromisoformat(period["start"])
        end = date.fromisoformat(period["end"])
        annual_rate = to_decimal(period["annual_rate"])

        if end <= start:
            raise ValueError("La fin de période doit être après le début.")
        if annual_rate < 0:
            raise ValueError("Le taux ne peut pas être négatif.")

        days = Decimal((end - start).days)
        interest = money(principal * (annual_rate / Decimal("100")) * days / Decimal("365"))
        total_interest += interest

        details.append({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": int(days),
            "annual_rate": str(annual_rate),
            "interest": str(interest),
        })

    total_interest = money(total_interest)
    return {
        "principal": str(money(principal)),
        "total_interest": str(total_interest),
        "total": str(money(principal + total_interest)),
        "periods": details,
    }