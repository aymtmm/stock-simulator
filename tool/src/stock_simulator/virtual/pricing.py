from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import (
    Decimal,
    InvalidOperation,
    ROUND_CEILING,
    ROUND_FLOOR,
    localcontext,
)
from enum import Enum
import hashlib
import json
from typing import Protocol


DECIMAL_PRECISION = 34
MAX_SQLITE_INTEGER = 2**63 - 1

JPX_TSE_CASH_STOCKS_RULE_ID = "JPX_TSE_CASH_STOCKS"
JPX_TSE_CASH_STOCKS_RULE_VERSION = "2026-08-06"
JPX_TICK_SIZE_SOURCE_URL = "https://www.jpx.co.jp/equities/trading/domestic/07.html"
JPX_TICK_SIZE_SOURCE_UPDATED_ON = date(2026, 8, 6)
JPX_TICK_SIZE_SUPPORTED_FROM = date(2026, 8, 6)
JPX_TICK_SIZE_EFFECTIVE_UNTIL = date(2027, 3, 1)

ROUNDING_RULE_ID = "JPY_CONSERVATIVE_V1"
RAW_PRICE_BASIS = "raw"


class TradeSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class TSEStockClass(str, Enum):
    TOPIX500 = "TOPIX500"
    OTHER_STOCK = "OTHER_STOCK"


class PricingError(ValueError):
    pass


class UnsupportedTickRuleError(PricingError):
    pass


def _decimal(value: Decimal | int | float | str, field_name: str) -> Decimal:
    if isinstance(value, bool):
        raise PricingError(f"{field_name} must be a finite decimal")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PricingError(f"{field_name} must be a finite decimal") from exc
    if not result.is_finite():
        raise PricingError(f"{field_name} must be a finite decimal")
    return result


def _positive_decimal(
    value: Decimal | int | float | str, field_name: str
) -> Decimal:
    result = _decimal(value, field_name)
    if result <= 0:
        raise PricingError(f"{field_name} must be greater than zero")
    return result


def _nonnegative_decimal(
    value: Decimal | int | float | str, field_name: str
) -> Decimal:
    result = _decimal(value, field_name)
    if result < 0:
        raise PricingError(f"{field_name} must not be negative")
    return result


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _side(value: TradeSide | str) -> TradeSide:
    try:
        return TradeSide(value)
    except (TypeError, ValueError) as exc:
        raise PricingError("side must be BUY or SELL") from exc


def _stock_class(value: TSEStockClass | str) -> TSEStockClass:
    try:
        return TSEStockClass(value)
    except (TypeError, ValueError) as exc:
        raise UnsupportedTickRuleError(
            f"Unsupported TSE stock classification: {value!r}"
        ) from exc


def _price_basis(value: str) -> str:
    if value != RAW_PRICE_BASIS:
        raise PricingError("only raw price_basis is supported")
    return value


def _positive_integer(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PricingError(f"{field_name} must be a positive integer")
    return value


def _nonnegative_integer(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PricingError(f"{field_name} must be a non-negative integer")
    return value


@dataclass(frozen=True)
class SlippageSettings:
    rate: Decimal | int | float | str | None
    fixed_amount_yen_per_share: Decimal | int | float | str | None

    def __post_init__(self) -> None:
        has_rate = self.rate is not None
        has_fixed = self.fixed_amount_yen_per_share is not None
        if has_rate == has_fixed:
            raise PricingError(
                "specify exactly one of rate or fixed_amount_yen_per_share"
            )
        if has_rate:
            object.__setattr__(self, "rate", _nonnegative_decimal(self.rate, "rate"))
        else:
            object.__setattr__(
                self,
                "fixed_amount_yen_per_share",
                _nonnegative_decimal(
                    self.fixed_amount_yen_per_share,
                    "fixed_amount_yen_per_share",
                ),
            )

    def to_dict(self) -> dict[str, str | None]:
        return {
            "rate": None if self.rate is None else _decimal_text(self.rate),
            "fixed_amount_yen_per_share": (
                None
                if self.fixed_amount_yen_per_share is None
                else _decimal_text(self.fixed_amount_yen_per_share)
            ),
        }

    @classmethod
    def from_dict(cls, value: object) -> SlippageSettings:
        if not isinstance(value, dict) or set(value) != {
            "rate",
            "fixed_amount_yen_per_share",
        }:
            raise PricingError("slippage settings must contain rate and fixed amount")
        return cls(
            rate=value["rate"],
            fixed_amount_yen_per_share=value["fixed_amount_yen_per_share"],
        )


@dataclass(frozen=True)
class TradingCostSettings:
    buy_slippage: SlippageSettings
    sell_slippage: SlippageSettings
    buy_fee_rate: Decimal | int | float | str
    sell_fee_rate: Decimal | int | float | str
    buy_minimum_fee_yen: int
    sell_minimum_fee_yen: int
    tick_rule_id: str
    tick_rule_version: str
    rounding_rule_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.buy_slippage, SlippageSettings):
            raise PricingError("buy_slippage must be SlippageSettings")
        if not isinstance(self.sell_slippage, SlippageSettings):
            raise PricingError("sell_slippage must be SlippageSettings")
        buy_rate = _nonnegative_decimal(self.buy_fee_rate, "buy_fee_rate")
        sell_rate = _nonnegative_decimal(self.sell_fee_rate, "sell_fee_rate")
        object.__setattr__(self, "buy_fee_rate", buy_rate)
        object.__setattr__(self, "sell_fee_rate", sell_rate)
        _nonnegative_integer(self.buy_minimum_fee_yen, "buy_minimum_fee_yen")
        _nonnegative_integer(self.sell_minimum_fee_yen, "sell_minimum_fee_yen")
        for field_name in ("tick_rule_id", "tick_rule_version", "rounding_rule_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise PricingError(f"{field_name} must not be empty")
            object.__setattr__(self, field_name, value.strip())
        if self.rounding_rule_id != ROUNDING_RULE_ID:
            raise PricingError(
                f"unsupported rounding_rule_id: {self.rounding_rule_id}"
            )

    def to_dict(self) -> dict:
        return {
            "buy_slippage": self.buy_slippage.to_dict(),
            "sell_slippage": self.sell_slippage.to_dict(),
            "buy_fee_rate": _decimal_text(self.buy_fee_rate),
            "sell_fee_rate": _decimal_text(self.sell_fee_rate),
            "buy_minimum_fee_yen": self.buy_minimum_fee_yen,
            "sell_minimum_fee_yen": self.sell_minimum_fee_yen,
            "tick_rule_id": self.tick_rule_id,
            "tick_rule_version": self.tick_rule_version,
            "rounding_rule_id": self.rounding_rule_id,
        }

    def to_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )

    @property
    def config_hash(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_json(cls, value: str) -> TradingCostSettings:
        if not isinstance(value, str):
            raise PricingError("settings must be JSON text")

        def object_without_duplicate_keys(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise PricingError(f"duplicate JSON key: {key}")
                result[key] = item
            return result

        def reject_constant(constant: str):
            raise PricingError(f"invalid JSON numeric constant: {constant}")

        try:
            parsed = json.loads(
                value,
                object_pairs_hook=object_without_duplicate_keys,
                parse_float=Decimal,
                parse_constant=reject_constant,
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise PricingError("settings must be a valid JSON object") from exc
        expected = {
            "buy_slippage",
            "sell_slippage",
            "buy_fee_rate",
            "sell_fee_rate",
            "buy_minimum_fee_yen",
            "sell_minimum_fee_yen",
            "tick_rule_id",
            "tick_rule_version",
            "rounding_rule_id",
        }
        if not isinstance(parsed, dict) or set(parsed) != expected:
            raise PricingError("settings contain missing or unsupported fields")
        return cls(
            buy_slippage=SlippageSettings.from_dict(parsed["buy_slippage"]),
            sell_slippage=SlippageSettings.from_dict(parsed["sell_slippage"]),
            buy_fee_rate=parsed["buy_fee_rate"],
            sell_fee_rate=parsed["sell_fee_rate"],
            buy_minimum_fee_yen=parsed["buy_minimum_fee_yen"],
            sell_minimum_fee_yen=parsed["sell_minimum_fee_yen"],
            tick_rule_id=parsed["tick_rule_id"],
            tick_rule_version=parsed["tick_rule_version"],
            rounding_rule_id=parsed["rounding_rule_id"],
        )


@dataclass(frozen=True)
class TickSizeRule:
    max_price: Decimal | int | str | None
    tick_size: Decimal | int | str

    def __post_init__(self) -> None:
        if self.max_price is not None:
            object.__setattr__(
                self, "max_price", _positive_decimal(self.max_price, "max_price")
            )
        object.__setattr__(
            self, "tick_size", _positive_decimal(self.tick_size, "tick_size")
        )


@dataclass(frozen=True)
class TickSizeRuleSet:
    rule_id: str
    version: str
    stock_class: TSEStockClass
    rules: tuple[TickSizeRule, ...]
    source_url: str
    source_updated_on: date
    supported_from: date
    effective_from: date | None
    effective_until: date

    def __post_init__(self) -> None:
        if not self.rule_id.strip() or not self.version.strip():
            raise PricingError("tick rule ID and version must not be empty")
        object.__setattr__(self, "stock_class", _stock_class(self.stock_class))
        if not self.rules or self.rules[-1].max_price is not None:
            raise PricingError("tick rules must end with an open-ended price band")
        if any(rule.max_price is None for rule in self.rules[:-1]):
            raise PricingError("only the final tick price band may be open-ended")
        previous_max = Decimal("0")
        for rule in self.rules[:-1]:
            if rule.max_price <= previous_max:
                raise PricingError("tick price bands must be strictly increasing")
            previous_max = rule.max_price
        if self.supported_from >= self.effective_until:
            raise PricingError("tick rule support window is empty")
        if self.effective_from is not None and self.effective_from >= self.effective_until:
            raise PricingError("tick rule effective window is empty")


class TickSizeProvider(Protocol):
    def get_rule_set(
        self,
        *,
        stock_class: TSEStockClass | str,
        applicable_on: date,
        rule_id: str,
        version: str,
    ) -> TickSizeRuleSet:
        ...


def _make_rules(
    values: tuple[tuple[str | None, str], ...],
) -> tuple[TickSizeRule, ...]:
    return tuple(
        TickSizeRule(
            max_price=None if max_price is None else Decimal(max_price),
            tick_size=Decimal(tick_size),
        )
        for max_price, tick_size in values
    )


_TOPIX500_RULES = _make_rules(
    (
        ("1000", "0.1"),
        ("3000", "0.5"),
        ("5000", "1"),
        ("10000", "1"),
        ("30000", "5"),
        ("50000", "10"),
        ("100000", "10"),
        ("300000", "50"),
        ("500000", "100"),
        ("1000000", "100"),
        ("3000000", "500"),
        ("5000000", "1000"),
        ("10000000", "1000"),
        ("30000000", "5000"),
        ("50000000", "10000"),
        (None, "10000"),
    )
)

_OTHER_STOCK_RULES = _make_rules(
    (
        ("3000", "1"),
        ("5000", "5"),
        ("30000", "10"),
        ("50000", "50"),
        ("300000", "100"),
        ("500000", "500"),
        ("3000000", "1000"),
        ("5000000", "5000"),
        ("30000000", "10000"),
        ("50000000", "50000"),
        (None, "100000"),
    )
)


class JpxTickSizeProvider:
    def __init__(self) -> None:
        self._rule_sets = {
            TSEStockClass.TOPIX500: TickSizeRuleSet(
                rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
                version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
                stock_class=TSEStockClass.TOPIX500,
                rules=_TOPIX500_RULES,
                source_url=JPX_TICK_SIZE_SOURCE_URL,
                source_updated_on=JPX_TICK_SIZE_SOURCE_UPDATED_ON,
                supported_from=JPX_TICK_SIZE_SUPPORTED_FROM,
                effective_from=None,
                effective_until=JPX_TICK_SIZE_EFFECTIVE_UNTIL,
            ),
            TSEStockClass.OTHER_STOCK: TickSizeRuleSet(
                rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
                version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
                stock_class=TSEStockClass.OTHER_STOCK,
                rules=_OTHER_STOCK_RULES,
                source_url=JPX_TICK_SIZE_SOURCE_URL,
                source_updated_on=JPX_TICK_SIZE_SOURCE_UPDATED_ON,
                supported_from=JPX_TICK_SIZE_SUPPORTED_FROM,
                effective_from=None,
                effective_until=JPX_TICK_SIZE_EFFECTIVE_UNTIL,
            ),
        }

    def get_rule_set(
        self,
        *,
        stock_class: TSEStockClass | str,
        applicable_on: date,
        rule_id: str,
        version: str,
    ) -> TickSizeRuleSet:
        category = _stock_class(stock_class)
        if not isinstance(applicable_on, date):
            raise PricingError("applicable_on must be a date")
        try:
            rule_set = self._rule_sets[category]
        except KeyError as exc:
            raise UnsupportedTickRuleError(
                f"No JPX tick rules for stock class {category.value}"
            ) from exc
        if rule_id != rule_set.rule_id or version != rule_set.version:
            raise UnsupportedTickRuleError(
                f"Unsupported tick rule {rule_id!r} version {version!r}"
            )
        if applicable_on < rule_set.supported_from:
            raise UnsupportedTickRuleError(
                f"Tick rules are not verified for dates before "
                f"{rule_set.supported_from.isoformat()}"
            )
        if applicable_on >= rule_set.effective_until:
            raise UnsupportedTickRuleError(
                f"Tick rule {rule_set.version} is not valid on "
                f"{applicable_on.isoformat()}"
            )
        return rule_set


@dataclass(frozen=True)
class TickRoundingResult:
    rounded_price: Decimal
    tick_size: Decimal
    rule_id: str
    rule_version: str
    stock_class: TSEStockClass
    applicable_on: date


class TickSizeCalculator:
    def __init__(self, provider: TickSizeProvider):
        self._provider = provider

    def round_price(
        self,
        price: Decimal | int | float | str,
        *,
        side: TradeSide | str,
        stock_class: TSEStockClass | str,
        applicable_on: date,
        rule_id: str,
        version: str,
    ) -> TickRoundingResult:
        target = _positive_decimal(price, "price")
        trade_side = _side(side)
        rule_set = self._provider.get_rule_set(
            stock_class=stock_class,
            applicable_on=applicable_on,
            rule_id=rule_id,
            version=version,
        )

        with localcontext() as context:
            context.prec = DECIMAL_PRECISION
            candidates: list[tuple[Decimal, Decimal]] = []
            lower_exclusive: Decimal | None = None
            for rule in rule_set.rules:
                tick = rule.tick_size
                if trade_side is TradeSide.BUY:
                    lower_bound = target
                    if lower_exclusive is not None and lower_bound <= lower_exclusive:
                        lower_bound = lower_exclusive
                    candidate = (
                        (lower_bound / tick).to_integral_value(rounding=ROUND_CEILING)
                        * tick
                    )
                    if lower_exclusive is not None and candidate <= lower_exclusive:
                        candidate = (
                            (lower_exclusive / tick).to_integral_value(
                                rounding=ROUND_FLOOR
                            )
                            + 1
                        ) * tick
                    if rule.max_price is None or candidate <= rule.max_price:
                        candidates.append((candidate, tick))
                else:
                    upper_bound = target
                    if rule.max_price is not None:
                        upper_bound = min(upper_bound, rule.max_price)
                    candidate = (
                        (upper_bound / tick).to_integral_value(rounding=ROUND_FLOOR)
                        * tick
                    )
                    if (
                        candidate > 0
                        and (
                            lower_exclusive is None
                            or candidate > lower_exclusive
                        )
                    ):
                        candidates.append((candidate, tick))
                lower_exclusive = rule.max_price

        if not candidates:
            raise PricingError("No valid tick price found")
        selected = min(candidates, key=lambda item: item[0]) if trade_side is TradeSide.BUY else max(
            candidates, key=lambda item: item[0]
        )
        return TickRoundingResult(
            rounded_price=selected[0],
            tick_size=selected[1],
            rule_id=rule_set.rule_id,
            rule_version=rule_set.version,
            stock_class=rule_set.stock_class,
            applicable_on=applicable_on,
        )


@dataclass(frozen=True)
class ExecutionPrice:
    side: TradeSide
    price_basis: str
    base_price: Decimal
    slipped_price: Decimal
    slippage_per_share: Decimal
    rounded_price: Decimal
    tick_size: Decimal
    tick_rule_id: str
    tick_rule_version: str
    stock_class: TSEStockClass
    applicable_on: date


class ExecutionPriceCalculator:
    def __init__(self, tick_size_calculator: TickSizeCalculator):
        self._tick_size_calculator = tick_size_calculator

    def calculate(
        self,
        base_price: Decimal | int | float | str,
        *,
        side: TradeSide | str,
        price_basis: str,
        stock_class: TSEStockClass | str,
        applicable_on: date,
        settings: TradingCostSettings,
    ) -> ExecutionPrice:
        if not isinstance(settings, TradingCostSettings):
            raise PricingError("settings must be TradingCostSettings")
        trade_side = _side(side)
        basis = _price_basis(price_basis)
        base = _positive_decimal(base_price, "base_price")
        slip = (
            settings.buy_slippage
            if trade_side is TradeSide.BUY
            else settings.sell_slippage
        )

        with localcontext() as context:
            context.prec = DECIMAL_PRECISION
            if slip.rate is not None:
                if trade_side is TradeSide.SELL and slip.rate >= 1:
                    raise PricingError("sell slippage rate must be less than one")
                multiplier = (
                    Decimal("1") + slip.rate
                    if trade_side is TradeSide.BUY
                    else Decimal("1") - slip.rate
                )
                slipped = base * multiplier
            else:
                fixed_amount = slip.fixed_amount_yen_per_share
                slipped = (
                    base + fixed_amount
                    if trade_side is TradeSide.BUY
                    else base - fixed_amount
                )
        if slipped <= 0:
            raise PricingError("slippage must not produce a non-positive price")

        rounded = self._tick_size_calculator.round_price(
            slipped,
            side=trade_side,
            stock_class=stock_class,
            applicable_on=applicable_on,
            rule_id=settings.tick_rule_id,
            version=settings.tick_rule_version,
        )
        return ExecutionPrice(
            side=trade_side,
            price_basis=basis,
            base_price=base,
            slipped_price=slipped,
            slippage_per_share=abs(slipped - base),
            rounded_price=rounded.rounded_price,
            tick_size=rounded.tick_size,
            tick_rule_id=rounded.rule_id,
            tick_rule_version=rounded.rule_version,
            stock_class=rounded.stock_class,
            applicable_on=rounded.applicable_on,
        )


def calculate_gross_amount_yen(
    execution_price: Decimal | int | float | str,
    quantity: int,
    *,
    side: TradeSide | str,
) -> int:
    price = _positive_decimal(execution_price, "execution_price")
    shares = _positive_integer(quantity, "quantity")
    trade_side = _side(side)
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        notional = price * shares
        rounding = ROUND_CEILING if trade_side is TradeSide.BUY else ROUND_FLOOR
        amount = int(notional.to_integral_value(rounding=rounding))
    if amount <= 0 or amount > MAX_SQLITE_INTEGER:
        raise PricingError("gross amount is outside the supported yen range")
    return amount


def calculate_fee_yen(
    gross_amount_yen: int,
    fee_rate: Decimal | int | float | str,
    minimum_fee_yen: int,
) -> int:
    gross = _positive_integer(gross_amount_yen, "gross_amount_yen")
    rate = _nonnegative_decimal(fee_rate, "fee_rate")
    minimum = _nonnegative_integer(minimum_fee_yen, "minimum_fee_yen")
    with localcontext() as context:
        context.prec = DECIMAL_PRECISION
        variable_fee = int(
            (Decimal(gross) * rate).to_integral_value(rounding=ROUND_CEILING)
        )
    fee = max(minimum, variable_fee)
    if fee > MAX_SQLITE_INTEGER:
        raise PricingError("fee exceeds SQLite's integer range")
    return fee


@dataclass(frozen=True)
class TradeCalculation:
    price: ExecutionPrice
    quantity: int
    gross_amount_yen: int
    fee_yen: int


def calculate_trade(
    base_price: Decimal | int | float | str,
    quantity: int,
    *,
    side: TradeSide | str,
    price_basis: str,
    stock_class: TSEStockClass | str,
    applicable_on: date,
    settings: TradingCostSettings,
    price_calculator: ExecutionPriceCalculator,
) -> TradeCalculation:
    trade_side = _side(side)
    shares = _positive_integer(quantity, "quantity")
    price = price_calculator.calculate(
        base_price,
        side=trade_side,
        price_basis=price_basis,
        stock_class=stock_class,
        applicable_on=applicable_on,
        settings=settings,
    )
    gross = calculate_gross_amount_yen(
        price.rounded_price, shares, side=trade_side
    )
    fee_rate = (
        settings.buy_fee_rate
        if trade_side is TradeSide.BUY
        else settings.sell_fee_rate
    )
    minimum_fee = (
        settings.buy_minimum_fee_yen
        if trade_side is TradeSide.BUY
        else settings.sell_minimum_fee_yen
    )
    return TradeCalculation(
        price=price,
        quantity=shares,
        gross_amount_yen=gross,
        fee_yen=calculate_fee_yen(gross, fee_rate, minimum_fee),
    )
