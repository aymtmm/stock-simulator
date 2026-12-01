from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from stock_simulator.virtual.models import (
    VirtualRun,
    VirtualRunStatus,
    calculate_run_config_hash,
)
from stock_simulator.virtual.pricing import (
    JPX_TICK_SIZE_EFFECTIVE_UNTIL,
    JPX_TICK_SIZE_SUPPORTED_FROM,
    JPX_TSE_CASH_STOCKS_RULE_ID,
    JPX_TSE_CASH_STOCKS_RULE_VERSION,
    ROUNDING_RULE_ID,
    ExecutionPriceCalculator,
    JpxTickSizeProvider,
    PricingError,
    SlippageSettings,
    TSEStockClass,
    TickSizeCalculator,
    TradeSide,
    TradingCostSettings,
    UnsupportedTickRuleError,
    calculate_fee_yen,
    calculate_gross_amount_yen,
    calculate_trade,
)


APPLICABLE_ON = date(2026, 11, 28)


def make_settings(
    *,
    buy_slippage=None,
    sell_slippage=None,
    buy_fee_rate="0",
    sell_fee_rate="0",
    buy_minimum_fee_yen=0,
    sell_minimum_fee_yen=0,
    tick_rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
    tick_rule_version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
    rounding_rule_id=ROUNDING_RULE_ID,
):
    return TradingCostSettings(
        buy_slippage=buy_slippage or SlippageSettings(rate="0", fixed_amount_yen_per_share=None),
        sell_slippage=sell_slippage or SlippageSettings(rate="0", fixed_amount_yen_per_share=None),
        buy_fee_rate=buy_fee_rate,
        sell_fee_rate=sell_fee_rate,
        buy_minimum_fee_yen=buy_minimum_fee_yen,
        sell_minimum_fee_yen=sell_minimum_fee_yen,
        tick_rule_id=tick_rule_id,
        tick_rule_version=tick_rule_version,
        rounding_rule_id=rounding_rule_id,
    )


def make_price_calculator():
    return ExecutionPriceCalculator(TickSizeCalculator(JpxTickSizeProvider()))


@pytest.mark.parametrize(
    ("stock_class", "price", "expected_tick"),
    [
        (TSEStockClass.TOPIX500, "1000", "0.1"),
        (TSEStockClass.TOPIX500, "1000.01", "0.5"),
        (TSEStockClass.TOPIX500, "3000.01", "1"),
        (TSEStockClass.TOPIX500, "30000.01", "10"),
        (TSEStockClass.TOPIX500, "300000.01", "100"),
        (TSEStockClass.TOPIX500, "3000000.01", "1000"),
        (TSEStockClass.TOPIX500, "30000000.01", "10000"),
        (TSEStockClass.OTHER_STOCK, "3000", "1"),
        (TSEStockClass.OTHER_STOCK, "3000.01", "5"),
        (TSEStockClass.OTHER_STOCK, "5000.01", "10"),
        (TSEStockClass.OTHER_STOCK, "30000.01", "50"),
        (TSEStockClass.OTHER_STOCK, "300000.01", "500"),
        (TSEStockClass.OTHER_STOCK, "3000000.01", "5000"),
        (TSEStockClass.OTHER_STOCK, "30000000.01", "50000"),
        (TSEStockClass.OTHER_STOCK, "50000000.01", "100000"),
    ],
)
def test_official_jpx_tick_bands(stock_class, price, expected_tick):
    result = TickSizeCalculator(JpxTickSizeProvider()).round_price(
        price,
        side=TradeSide.BUY,
        stock_class=stock_class,
        applicable_on=APPLICABLE_ON,
        rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
        version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
    )

    assert result.tick_size == Decimal(expected_tick)
    assert result.rule_id == JPX_TSE_CASH_STOCKS_RULE_ID
    assert result.rule_version == JPX_TSE_CASH_STOCKS_RULE_VERSION


@pytest.mark.parametrize(
    ("stock_class", "price", "expected_tick"),
    [
        (TSEStockClass.TOPIX500, "1000", "0.1"),
        (TSEStockClass.TOPIX500, "3000", "0.5"),
        (TSEStockClass.TOPIX500, "5000", "1"),
        (TSEStockClass.TOPIX500, "10000", "1"),
        (TSEStockClass.TOPIX500, "30000", "5"),
        (TSEStockClass.TOPIX500, "50000", "10"),
        (TSEStockClass.TOPIX500, "100000", "10"),
        (TSEStockClass.TOPIX500, "300000", "50"),
        (TSEStockClass.TOPIX500, "500000", "100"),
        (TSEStockClass.TOPIX500, "1000000", "100"),
        (TSEStockClass.TOPIX500, "3000000", "500"),
        (TSEStockClass.TOPIX500, "5000000", "1000"),
        (TSEStockClass.TOPIX500, "10000000", "1000"),
        (TSEStockClass.TOPIX500, "30000000", "5000"),
        (TSEStockClass.TOPIX500, "50000000", "10000"),
        (TSEStockClass.OTHER_STOCK, "3000", "1"),
        (TSEStockClass.OTHER_STOCK, "5000", "5"),
        (TSEStockClass.OTHER_STOCK, "30000", "10"),
        (TSEStockClass.OTHER_STOCK, "50000", "50"),
        (TSEStockClass.OTHER_STOCK, "100000", "100"),
        (TSEStockClass.OTHER_STOCK, "300000", "100"),
        (TSEStockClass.OTHER_STOCK, "500000", "500"),
        (TSEStockClass.OTHER_STOCK, "3000000", "1000"),
        (TSEStockClass.OTHER_STOCK, "5000000", "5000"),
        (TSEStockClass.OTHER_STOCK, "30000000", "10000"),
        (TSEStockClass.OTHER_STOCK, "50000000", "50000"),
    ],
)
def test_tick_size_at_each_price_band_boundary(stock_class, price, expected_tick):
    result = TickSizeCalculator(JpxTickSizeProvider()).round_price(
        price,
        side=TradeSide.BUY,
        stock_class=stock_class,
        applicable_on=APPLICABLE_ON,
        rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
        version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
    )

    assert result.tick_size == Decimal(expected_tick)


@pytest.mark.parametrize(
    ("side", "price", "expected"),
    [
        (TradeSide.BUY, "3000.01", "3005"),
        (TradeSide.SELL, "3000.01", "3000"),
        (TradeSide.BUY, "1000.01", "1000.5"),
        (TradeSide.SELL, "1000.01", "1000"),
    ],
)
def test_rounding_across_price_band_boundary(side, price, expected):
    stock_class = (
        TSEStockClass.OTHER_STOCK
        if price.startswith("3000")
        else TSEStockClass.TOPIX500
    )
    result = TickSizeCalculator(JpxTickSizeProvider()).round_price(
        price,
        side=side,
        stock_class=stock_class,
        applicable_on=APPLICABLE_ON,
        rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
        version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
    )

    assert result.rounded_price == Decimal(expected)
    assert (result.rounded_price / result.tick_size) == (
        result.rounded_price / result.tick_size
    ).to_integral_value()


@pytest.mark.parametrize(
    "applicable_on",
    [
        date(2026, 8, 5),
        JPX_TICK_SIZE_EFFECTIVE_UNTIL,
        date(2027, 3, 2),
    ],
)
def test_tick_rules_reject_dates_outside_verified_window(applicable_on):
    with pytest.raises(UnsupportedTickRuleError):
        TickSizeCalculator(JpxTickSizeProvider()).round_price(
            "100",
            side="BUY",
            stock_class=TSEStockClass.TOPIX500,
            applicable_on=applicable_on,
            rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
            version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
        )


def test_tick_rules_accept_first_verified_date():
    result = TickSizeCalculator(JpxTickSizeProvider()).round_price(
        "100",
        side=TradeSide.BUY,
        stock_class=TSEStockClass.TOPIX500,
        applicable_on=JPX_TICK_SIZE_SUPPORTED_FROM,
        rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
        version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
    )

    assert result.applicable_on == JPX_TICK_SIZE_SUPPORTED_FROM


def test_tick_rules_reject_unknown_class_or_rule_version():
    calculator = TickSizeCalculator(JpxTickSizeProvider())
    with pytest.raises(UnsupportedTickRuleError, match="classification"):
        calculator.round_price(
            "100",
            side="BUY",
            stock_class="ETF_UNIT_ONE",
            applicable_on=APPLICABLE_ON,
            rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
            version=JPX_TSE_CASH_STOCKS_RULE_VERSION,
        )
    with pytest.raises(UnsupportedTickRuleError, match="Unsupported tick rule"):
        calculator.round_price(
            "100",
            side="BUY",
            stock_class=TSEStockClass.TOPIX500,
            applicable_on=APPLICABLE_ON,
            rule_id=JPX_TSE_CASH_STOCKS_RULE_ID,
            version="unknown",
        )


@pytest.mark.parametrize(
    ("side", "settings", "base", "slipped", "rounded"),
    [
        (
            TradeSide.BUY,
            make_settings(buy_slippage=SlippageSettings("0.01", None)),
            "1000",
            "1010",
            "1010",
        ),
        (
            TradeSide.SELL,
            make_settings(sell_slippage=SlippageSettings("0.01", None)),
            "1000",
            "990",
            "990",
        ),
        (
            TradeSide.BUY,
            make_settings(buy_slippage=SlippageSettings(None, "0.17")),
            "1000",
            "1000.17",
            "1000.5",
        ),
        (
            TradeSide.SELL,
            make_settings(sell_slippage=SlippageSettings(None, "0.17")),
            "1000",
            "999.83",
            "999.8",
        ),
        (
            TradeSide.BUY,
            make_settings(),
            "1000",
            "1000",
            "1000",
        ),
    ],
)
def test_execution_price_slippage_and_tick_rounding(
    side, settings, base, slipped, rounded
):
    result = make_price_calculator().calculate(
        base,
        side=side,
        price_basis="raw",
        stock_class=TSEStockClass.TOPIX500,
        applicable_on=APPLICABLE_ON,
        settings=settings,
    )

    assert result.base_price == Decimal(base)
    assert result.slipped_price == Decimal(slipped)
    assert result.rounded_price == Decimal(rounded)
    assert result.slippage_per_share == abs(Decimal(slipped) - Decimal(base))


@pytest.mark.parametrize(
    "settings",
    [
        (None, None),
        ("-0.1", None),
        (None, "-0.1"),
        ("NaN", None),
        ("Infinity", None),
        ("invalid", None),
    ],
)
def test_slippage_settings_reject_invalid_values(settings):
    rate, fixed = settings
    with pytest.raises(PricingError):
        SlippageSettings(rate=rate, fixed_amount_yen_per_share=fixed)


@pytest.mark.parametrize(
    ("settings", "base"),
    [
        (SlippageSettings(None, "1"), "1"),
        (SlippageSettings("1", None), "1"),
    ],
)
def test_sell_slippage_cannot_produce_non_positive_price(settings, base):
    config = make_settings(sell_slippage=settings)
    with pytest.raises(PricingError):
        make_price_calculator().calculate(
            base,
            side=TradeSide.SELL,
            price_basis="raw",
            stock_class=TSEStockClass.TOPIX500,
            applicable_on=APPLICABLE_ON,
            settings=config,
        )


@pytest.mark.parametrize("price", [0, -1, "NaN", "Infinity", "invalid", True])
def test_execution_price_rejects_invalid_base_price(price):
    with pytest.raises(PricingError):
        make_price_calculator().calculate(
            price,
            side=TradeSide.BUY,
            price_basis="raw",
            stock_class=TSEStockClass.TOPIX500,
            applicable_on=APPLICABLE_ON,
            settings=make_settings(),
        )


def test_execution_price_rejects_adjusted_price_basis():
    with pytest.raises(PricingError, match="only raw"):
        make_price_calculator().calculate(
            "100",
            side=TradeSide.BUY,
            price_basis="adjusted",
            stock_class=TSEStockClass.TOPIX500,
            applicable_on=APPLICABLE_ON,
            settings=make_settings(),
        )


def test_amount_rounding_is_adverse_and_uses_integer_yen():
    assert calculate_gross_amount_yen(
        "12.345", 100, side=TradeSide.BUY
    ) == 1235
    assert calculate_gross_amount_yen(
        "12.345", 100, side=TradeSide.SELL
    ) == 1234


@pytest.mark.parametrize("quantity", [0, -1, 1.5, True])
def test_gross_amount_rejects_invalid_quantity(quantity):
    with pytest.raises(PricingError, match="quantity"):
        calculate_gross_amount_yen("100", quantity, side="BUY")


@pytest.mark.parametrize("price", [0, -1, "NaN", "Infinity", "bad"])
def test_gross_amount_rejects_invalid_price(price):
    with pytest.raises(PricingError, match="execution_price"):
        calculate_gross_amount_yen(price, 100, side="BUY")


def test_fee_rounding_minimum_and_zero_fee_cases():
    assert calculate_fee_yen(1235, "0.01", 0) == 13
    assert calculate_fee_yen(1235, "0.01", 20) == 20
    assert calculate_fee_yen(1235, "0", 0) == 0
    assert calculate_fee_yen(1235, "0", 17) == 17


@pytest.mark.parametrize(
    ("gross", "rate", "minimum"),
    [
        (0, "0.1", 0),
        (-1, "0.1", 0),
        (100, "-0.1", 0),
        (100, "NaN", 0),
        (100, "Infinity", 0),
        (100, "bad", 0),
        (100, "0", -1),
        (100, "0", True),
    ],
)
def test_fee_rejects_invalid_inputs(gross, rate, minimum):
    with pytest.raises(PricingError):
        calculate_fee_yen(gross, rate, minimum)


def test_trade_calculation_returns_price_amount_and_fee():
    settings = make_settings(
        buy_slippage=SlippageSettings("0.01", None),
        buy_fee_rate="0.001",
        buy_minimum_fee_yen=10,
    )
    result = calculate_trade(
        "1000",
        100,
        side="BUY",
        price_basis="raw",
        stock_class=TSEStockClass.TOPIX500,
        applicable_on=APPLICABLE_ON,
        settings=settings,
        price_calculator=make_price_calculator(),
    )

    assert result.price.slipped_price == Decimal("1010")
    assert result.price.rounded_price == Decimal("1010")
    assert result.price.tick_size == Decimal("0.5")
    assert result.gross_amount_yen == 101_000
    assert result.fee_yen == 101


def test_settings_json_is_normalized_and_compatible_with_virtual_run():
    settings = make_settings(
        buy_slippage=SlippageSettings("0.0100", None),
        sell_slippage=SlippageSettings(None, "0.100"),
        buy_fee_rate="0.000",
    )
    serialized = settings.to_json()
    restored = TradingCostSettings.from_json(serialized)

    assert restored == settings
    assert restored.to_json() == serialized
    assert restored.config_hash == settings.config_hash
    assert restored.buy_slippage.rate == Decimal("0.01")
    assert restored.sell_slippage.fixed_amount_yen_per_share == Decimal("0.1")

    config_hash = calculate_run_config_hash(
        account_id=1,
        strategy_version="strategy-v1",
        source="yfinance",
        timeframe="5m",
        price_basis="raw",
        calendar_version="calendar-v1",
        fee_slippage_tick_config_json=serialized,
    )
    run = VirtualRun(
        run_id=1,
        account_id=1,
        run_status=VirtualRunStatus.CREATED,
        strategy_version="strategy-v1",
        source="yfinance",
        timeframe="5m",
        price_basis="raw",
        calendar_version="calendar-v1",
        fee_slippage_tick_config_json=serialized,
        config_hash=config_hash,
        created_at_utc=datetime(2026, 11, 28, tzinfo=timezone.utc),
    )
    assert run.fee_slippage_tick_config_json == serialized


@pytest.mark.parametrize(
    "payload",
    [
        '{"missing":"fields"}',
        '{"bad":NaN}',
        '{"buy_slippage":{"rate":"0","fixed_amount_yen_per_share":"0"}}',
        '{"buy_slippage":{"rate":"0","rate":"1"}}',
    ],
)
def test_settings_json_rejects_invalid_or_ambiguous_values(payload):
    with pytest.raises(PricingError):
        TradingCostSettings.from_json(payload)


def test_settings_json_preserves_decimal_numeric_tokens():
    payload = make_settings().to_json().replace(
        '"buy_fee_rate":"0"', '"buy_fee_rate":0.1000000000000000001'
    )

    restored = TradingCostSettings.from_json(payload)

    assert restored.buy_fee_rate == Decimal("0.1000000000000000001")


def test_settings_reject_unknown_rounding_policy():
    with pytest.raises(PricingError, match="rounding_rule_id"):
        make_settings(rounding_rule_id="UNSUPPORTED")


def test_decimal_price_calculation_retains_precision_until_tick_rounding():
    base = Decimal("123.4567890123456789012345678901234")
    result = make_price_calculator().calculate(
        base,
        side=TradeSide.BUY,
        price_basis="raw",
        stock_class=TSEStockClass.TOPIX500,
        applicable_on=APPLICABLE_ON,
        settings=make_settings(),
    )

    assert result.base_price == base
    assert result.price_basis == "raw"
    assert result.slipped_price == base
    assert result.rounded_price == Decimal("123.5")
