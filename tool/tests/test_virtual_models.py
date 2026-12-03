from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stock_simulator.virtual.models import (
    VirtualFill,
    VirtualOrderBarSnapshot,
    VirtualPosition,
    VirtualRun,
    VirtualRunStatus,
    calculate_run_config_hash,
)


UTC = timezone.utc
CREATED_AT = datetime(2024, 1, 2, 0, 0, tzinfo=UTC)
RUN_CONFIG = '{"buy_fee_rate":"0","sell_fee_rate":"0"}'


def make_run(**overrides):
    values = {
        "run_id": 1,
        "account_id": 1,
        "run_status": VirtualRunStatus.CREATED,
        "strategy_version": "test-v1",
        "source": "yfinance",
        "timeframe": "5m",
        "price_basis": "raw",
        "calendar_version": "test-calendar-v1",
        "fee_slippage_tick_config_json": RUN_CONFIG,
        "created_at_utc": CREATED_AT,
    }
    values.update(overrides)
    values["config_hash"] = calculate_run_config_hash(
        account_id=values["account_id"],
        strategy_version=values["strategy_version"],
        source=values["source"],
        timeframe=values["timeframe"],
        price_basis=values["price_basis"],
        calendar_version=values["calendar_version"],
        fee_slippage_tick_config_json=values["fee_slippage_tick_config_json"],
    )
    return VirtualRun(**values)


def test_virtual_run_canonicalizes_settings_and_hashes_configuration():
    run = make_run(
        fee_slippage_tick_config_json=' { "sell_fee_rate": "0", "buy_fee_rate": "0" } '
    )

    assert run.fee_slippage_tick_config_json == (
        '{"buy_fee_rate":"0","sell_fee_rate":"0"}'
    )
    assert len(run.config_hash) == 64
    assert run.run_status is VirtualRunStatus.CREATED


@pytest.mark.parametrize(
    "changes",
    [
        {"fee_slippage_tick_config_json": "[]"},
        {"fee_slippage_tick_config_json": '{"rate": NaN}'},
        {"timeframe": "unknown"},
    ],
)
def test_virtual_run_rejects_invalid_settings(changes):
    with pytest.raises(ValueError):
        make_run(**changes)


def test_virtual_run_rejects_naive_datetime_and_mismatched_hash():
    with pytest.raises(ValueError, match="timezone"):
        make_run(created_at_utc=datetime(2024, 1, 2))
    with pytest.raises(ValueError, match="config_hash"):
        VirtualRun(
            run_id=1,
            account_id=1,
            run_status=VirtualRunStatus.CREATED,
            strategy_version="test-v1",
            source="yfinance",
            timeframe="5m",
            price_basis="raw",
            calendar_version="test-calendar-v1",
            fee_slippage_tick_config_json=RUN_CONFIG,
            config_hash="0" * 64,
            created_at_utc=CREATED_AT,
        )


def test_virtual_run_validates_and_normalizes_started_at():
    started = datetime(2024, 1, 2, 9, 1, tzinfo=timezone(timedelta(hours=9)))
    run = make_run(
        run_status=VirtualRunStatus.RUNNING,
        started_at_utc=started,
    )
    assert run.started_at_utc == datetime(2024, 1, 2, 0, 1, tzinfo=UTC)

    with pytest.raises(ValueError, match="timezone"):
        make_run(
            run_status=VirtualRunStatus.RUNNING,
            started_at_utc=datetime(2024, 1, 2, 0, 1),
        )
    with pytest.raises(ValueError, match="precede"):
        make_run(
            run_status=VirtualRunStatus.RUNNING,
            started_at_utc=datetime(2024, 1, 1, 23, 59, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="created runs"):
        make_run(started_at_utc=started)


def test_decision_snapshot_requires_complete_ohlcv_and_utc_normalizes():
    snapshot = VirtualOrderBarSnapshot(
        order_id=3,
        symbol="7203",
        source="yfinance",
        timeframe="5m",
        price_basis="raw",
        bar_start_utc=datetime(2024, 1, 2, 9, 0, tzinfo=timezone(timedelta(hours=9))),
        open="100",
        high="105",
        low="99",
        close="103",
        volume=1000,
        fetched_at_utc=CREATED_AT,
        is_complete=True,
    )
    assert snapshot.bar_start_utc == datetime(2024, 1, 2, 0, 0, tzinfo=UTC)
    assert snapshot.open == Decimal("100")

    with pytest.raises(ValueError, match="complete"):
        VirtualOrderBarSnapshot(
            order_id=3,
            symbol="7203",
            source="yfinance",
            timeframe="5m",
            price_basis="raw",
            bar_start_utc=CREATED_AT,
            open=100,
            high=105,
            low=99,
            close=103,
            volume=None,
            fetched_at_utc=CREATED_AT,
            is_complete=False,
        )


def test_fill_validates_price_volume_and_cost_fields():
    fill = VirtualFill(
        fill_id=1,
        order_id=2,
        run_id=3,
        account_id=4,
        symbol="7203",
        execution_bar_start_utc=CREATED_AT,
        execution_bar_fetched_at_utc=CREATED_AT,
        execution_bar_is_complete=False,
        source="yfinance",
        timeframe="1m",
        price_basis="raw",
        execution_open=100,
        execution_high=102,
        execution_low=99,
        execution_close=101,
        execution_volume=50,
        quantity=100,
        reference_price="100",
        execution_price="100.1",
        fee_yen=0,
        slippage_amount_yen=0,
        tick_size="0.1",
        gross_amount_yen=10010,
        created_at_utc=CREATED_AT,
        tick_rule_id="JPX_TSE_CASH_STOCKS",
        tick_rule_version="2026-08-06",
        stock_class="TOPIX500",
        applicable_on="2026-11-27",
    )
    assert fill.execution_price == Decimal("100.1")
    assert fill.stock_class == "TOPIX500"
    assert fill.applicable_on.isoformat() == "2026-11-27"

    with pytest.raises(ValueError, match="execution_volume"):
        VirtualFill(
            **{
                **fill.__dict__,
                "fill_id": 2,
                "execution_volume": 0,
            }
        )


def test_position_requires_zero_cost_when_quantity_is_zero():
    position = VirtualPosition(
        account_id=1,
        symbol="7203",
        quantity=0,
        total_cost_basis_yen=0,
        updated_at_utc=CREATED_AT,
    )
    assert position.quantity == 0

    with pytest.raises(ValueError, match="zero-quantity"):
        VirtualPosition(
            account_id=1,
            symbol="7203",
            quantity=0,
            total_cost_basis_yen=1,
            updated_at_utc=CREATED_AT,
        )
