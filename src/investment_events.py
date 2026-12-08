"""Exact financial facts and calculations, independent of Position and Qt."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
from typing import Any

from src.currencies import SUPPORTED_CURRENCIES
from src.fundamentals import valid_isin

ZERO = Decimal(0)
KINDS = {"BUY", "SELL", "DIVIDEND", "INTEREST", "FX", "DEPOSIT", "WITHDRAWAL", "COST"}


def amount(value: Any, optional: bool = False) -> Decimal | None:
    if value is None or value == "":
        if optional:
            return None
        raise ValueError("Brak wymaganej kwoty.")
    if isinstance(value, (bool, float)):
        raise ValueError("Kwoty wymagają Decimal lub tekstu dziesiętnego, nie float.")
    if isinstance(value, str) and len(value) > 128:
        raise ValueError("Zapis liczby przekracza dozwoloną długość.")
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Niepoprawna liczba: {value!r}") from exc
    if not result.is_finite() or abs(result) > Decimal("1e18"):
        raise ValueError("Kwota jest nieskończona lub przekracza dozwolony zakres.")
    if result.as_tuple().exponent < -64:
        raise ValueError("Zapis liczby przekracza 64 miejsca dziesiętne.")
    return result


def decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def currency(value: str) -> str:
    if value not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Nieobsługiwana waluta: {value!r}")
    return value


@dataclass(frozen=True)
class Instrument:
    isin: str
    currency: str
    ticker: str = ""
    name: str | None = None

    def validate(self) -> None:
        valid_isin(self.isin)
        currency(self.currency)


@dataclass(frozen=True)
class InvestmentEvent:
    kind: str
    occurred_at: str
    reference: str | None = None
    isin: str | None = None
    currency: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    gross: Decimal | None = None  # security/income value BEFORE deductions
    fee: Decimal | None = None
    tax: Decimal | None = None
    cash: Decimal | None = None  # signed actual debit/credit, fee/tax already included
    reported_huf: dict = field(default_factory=dict)
    fx_rate: Decimal | None = None
    legs: tuple[dict, ...] = ()
    metadata: dict = field(default_factory=dict)
    voided: bool = False

    def validate(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"Nieznany rodzaj zdarzenia: {self.kind}")
        try:
            parsed = datetime.fromisoformat(self.occurred_at)
        except (TypeError, ValueError) as exc:
            raise ValueError("Zdarzenie wymaga daty i godziny ISO.") from exc
        if "T" not in self.occurred_at or parsed.year < 1900:
            raise ValueError("Niepoprawna data zdarzenia.")
        if self.isin:
            valid_isin(self.isin)
        if self.currency:
            currency(self.currency)
        for key in ("quantity", "price", "gross", "fee", "tax", "cash", "fx_rate"):
            value = getattr(self, key)
            if value is not None:
                amount(value)
        if self.fee is not None and self.fee < 0 or self.tax is not None and self.tax < 0:
            raise ValueError("Koszt i podatek muszą być nieujemne.")
        if self.kind in {"BUY", "SELL"}:
            if not self.isin or not self.currency or self.quantity is None or self.quantity <= 0 or self.price is None or self.price <= 0 or self.gross is None or self.gross <= 0:
                raise ValueError("Transakcja wymaga ISIN, waluty, dodatniej ilości, ceny i wartości akcji.")
            if abs(self.gross - self.quantity * self.price) > Decimal("0.01"):
                raise ValueError("Wartość akcji nie zgadza się z ilością i ceną.")
            if self.cash is not None and ((self.kind == "BUY" and self.cash >= 0) or (self.kind == "SELL" and self.cash <= 0)):
                raise ValueError("Niepoprawny znak przepływu transakcji.")
            if self.fee is not None and self.cash is not None:
                expected = -(self.gross + self.fee) if self.kind == "BUY" else self.gross - self.fee
                if self.cash != expected:
                    raise ValueError("Przepływ nie zgadza się z wartością i prowizją.")
        elif self.kind in {"DIVIDEND", "INTEREST"}:
            if not self.currency or self.gross is None or self.cash is None or self.tax is None:
                raise ValueError("Przychód wymaga waluty, brutto, podatku i netto.")
            if self.kind == "DIVIDEND" and not self.isin:
                raise ValueError("Dywidenda wymaga ISIN, także dla zamkniętej pozycji.")
            if self.gross < 0 or self.cash < 0 or self.tax > self.gross:
                raise ValueError("Ujemny lub odwrócony przychód wymaga jawnej korekty zdarzenia.")
            if self.gross - self.tax != self.cash:
                raise ValueError("Przychód: brutto minus podatek nie zgadza się z netto.")
        elif self.kind == "FX":
            if len(self.legs) != 2:
                raise ValueError("Wymiana wymaga dokładnie dwóch rozpoznanych stron.")
            signs, currencies = [], set()
            for leg in self.legs:
                currencies.add(currency(leg["currency"]))
                cash, exchanged = amount(leg["cash"]), amount(leg["exchanged"])
                fee = amount(leg.get("fee"), True)
                signs.append(cash > 0)
                if cash < 0 and (fee is None or cash != exchanged - fee):
                    raise ValueError("Wychodząca strona FX wymaga jawnego kosztu i zgodnego obciążenia.")
                if cash > 0 and cash != exchanged:
                    raise ValueError("Nierozpoznana opłata w przychodzącej stronie FX.")
                if cash > 0 and fee not in (None, ZERO):
                    raise ValueError("Nieobsługiwana opłata po przychodzącej stronie FX.")
                if amount(leg.get("fx_rate")) <= 0:
                    raise ValueError("Strona FX wymaga dodatniego kursu z raportu.")
            if len(currencies) != 2 or sorted(signs) != [False, True]:
                raise ValueError("Wymiana wymaga dwóch walut i przeciwnych znaków.")
        else:
            if not self.currency or self.cash is None:
                raise ValueError("Przepływ wymaga waluty i kwoty.")
            if self.kind == "DEPOSIT" and self.cash <= 0 or self.kind in {"COST", "WITHDRAWAL"} and self.cash >= 0:
                raise ValueError("Niepoprawny znak przepływu.")
        for value in self.reported_huf.values():
            amount(value, True)

    def to_data(self) -> dict:
        result = {key: getattr(self, key) for key in self.__dataclass_fields__}
        for key in ("quantity", "price", "gross", "fee", "tax", "cash", "fx_rate"):
            result[key] = decimal_text(result[key])
        result["legs"] = list(self.legs)
        return result

    @classmethod
    def from_data(cls, data: dict) -> InvestmentEvent:
        data = dict(data)
        for key in ("quantity", "price", "gross", "fee", "tax", "cash", "fx_rate"):
            data[key] = amount(data.get(key), True)
        data["legs"] = tuple(data.get("legs", ()))
        result = cls(**data)
        result.validate()
        return result


def project_instrument(events: list[InvestmentEvent], market_price: Decimal | None = None) -> dict:
    """Weighted average price AND cash cost. FX is deliberately not allocated."""
    events = sorted((e for e in events if not e.voided), key=lambda e: e.occurred_at)
    quantities = ZERO
    price_cost = ZERO
    cash_cost: Decimal | None = ZERO
    realized_price, realized_net = ZERO, ZERO
    dividends = ZERO
    fees: Decimal | None = ZERO
    standalone = ZERO
    currencies = {e.currency for e in events if e.currency}
    if len(currencies) > 1:
        raise ValueError("Nie można sumować wyniku instrumentu w różnych walutach.")
    last_average, last_close, first_buy = None, None, None
    with localcontext() as ctx:
        ctx.prec = 50
        for event in events:
            if event.kind == "BUY":
                first_buy = first_buy or event
                quantities += event.quantity
                price_cost += event.gross
                cash_cost = None if cash_cost is None or event.cash is None else cash_cost - event.cash
                fees = None if fees is None or event.fee is None else fees + event.fee
            elif event.kind == "SELL":
                if event.quantity > quantities:
                    raise ValueError("Brak pełnej historii nabycia: sprzedaż przekracza odtworzoną ilość.")
                average = price_cost / quantities
                sold_price = price_cost * event.quantity / quantities
                sold_cash = None if cash_cost is None else cash_cost * event.quantity / quantities
                realized_price += event.gross - sold_price
                realized_net = None if realized_net is None or sold_cash is None or event.cash is None else realized_net + event.cash - sold_cash
                price_cost -= sold_price
                cash_cost = None if cash_cost is None else cash_cost - sold_cash
                quantities -= event.quantity
                fees = None if fees is None or event.fee is None else fees + event.fee
                if quantities == 0:
                    price_cost = ZERO
                    cash_cost = ZERO
                    last_average = average
                    last_close = {"date": event.occurred_at[:10], "price": event.price,
                                  "price_return": (event.price - average) / average}
            elif event.kind == "DIVIDEND":
                dividends += event.cash
            elif event.kind == "COST":
                standalone -= event.cash
        average = price_cost / quantities if quantities else last_average
        market_value = ZERO if quantities == 0 else quantities * market_price if market_price is not None else None
        unrealized_price = None if market_value is None else market_value - price_cost
        unrealized_net = None if market_value is None or cash_cost is None else market_value - cash_cost
        total = None if realized_net is None or unrealized_net is None else realized_net + unrealized_net + dividends - standalone
        return dict(quantity=quantities, average_price=average, remaining_price_cost=price_cost,
                    remaining_cash_cost=cash_cost, realized_price=realized_price, realized_net=realized_net,
                    broker_fees=fees, dividends_net=dividends, standalone_costs=standalone,
                    market_value=market_value, unrealized_price=unrealized_price, unrealized_net=unrealized_net,
                    total=total, currency=next(iter(currencies), None), first_buy=first_buy,
                    last_close=last_close)
