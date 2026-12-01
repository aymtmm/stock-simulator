from datetime import datetime, timezone
import sqlite3

from .models import (
    VirtualRun,
    VirtualRunSettings,
    VirtualRunStatus,
    calculate_run_config_hash,
)


class VirtualRunNotFoundError(ValueError):
    pass


class VirtualRunStateError(ValueError):
    pass


class VirtualRunDataIntegrityError(RuntimeError):
    pass


class VirtualRunRepository:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection

    def create(
        self,
        *,
        account_id: int,
        settings: VirtualRunSettings,
        created_at_utc: datetime,
    ) -> VirtualRun:
        _positive_id(account_id, "account_id")
        if not isinstance(settings, VirtualRunSettings):
            raise TypeError("settings must be VirtualRunSettings")
        created_at = _timestamp(created_at_utc, "created_at_utc")
        config_hash = calculate_run_config_hash(
            account_id=account_id,
            strategy_version=settings.strategy_version,
            source=settings.source,
            timeframe=settings.timeframe,
            price_basis=settings.price_basis,
            calendar_version=settings.calendar_version,
            fee_slippage_tick_config_json=settings.fee_slippage_tick_config_json,
        )
        cursor = self._connection.execute(
            """INSERT INTO virtual_runs
               (account_id, run_status, strategy_version, source, timeframe,
                price_basis, calendar_version, fee_slippage_tick_config_json,
                config_hash, created_at_utc, started_at_utc, completed_at_utc)
               VALUES (?, 'CREATED', ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)""",
            (
                account_id,
                settings.strategy_version,
                settings.source,
                settings.timeframe,
                settings.price_basis,
                settings.calendar_version,
                settings.fee_slippage_tick_config_json,
                config_hash,
                created_at,
            ),
        )
        run_id = cursor.lastrowid
        if run_id is None:
            raise VirtualRunDataIntegrityError("Created run has no database ID")
        run = self.get_by_id(run_id)
        if run is None:
            raise VirtualRunDataIntegrityError(
                f"Created run {run_id} could not be loaded"
            )
        return run

    def get_by_id(self, run_id: int) -> VirtualRun | None:
        _positive_id(run_id, "run_id")
        row = self._connection.execute(
            "SELECT * FROM virtual_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return None if row is None else self._to_run(row)

    def start(self, run_id: int, started_at_utc: datetime) -> VirtualRun:
        _positive_id(run_id, "run_id")
        started_at = _timestamp(started_at_utc, "started_at_utc")
        cursor = self._connection.execute(
            """UPDATE virtual_runs
               SET run_status = 'RUNNING', started_at_utc = ?
               WHERE run_id = ? AND run_status = 'CREATED'
                 AND started_at_utc IS NULL AND completed_at_utc IS NULL""",
            (started_at, run_id),
        )
        return self._get_after_transition(
            cursor.rowcount, run_id, "Only CREATED runs can be started"
        )

    def complete(self, run_id: int, completed_at_utc: datetime) -> VirtualRun:
        _positive_id(run_id, "run_id")
        completed_at = _timestamp(completed_at_utc, "completed_at_utc")
        cursor = self._connection.execute(
            """UPDATE virtual_runs
               SET run_status = 'COMPLETED', completed_at_utc = ?
               WHERE run_id = ? AND run_status = 'RUNNING'
                 AND started_at_utc IS NOT NULL AND completed_at_utc IS NULL""",
            (completed_at, run_id),
        )
        return self._get_after_transition(
            cursor.rowcount,
            run_id,
            "Only RUNNING runs with a start time can be completed",
        )

    def fail(self, run_id: int, completed_at_utc: datetime) -> VirtualRun:
        _positive_id(run_id, "run_id")
        completed_at = _timestamp(completed_at_utc, "completed_at_utc")
        cursor = self._connection.execute(
            """UPDATE virtual_runs
               SET run_status = 'FAILED', completed_at_utc = ?
               WHERE run_id = ? AND run_status IN ('CREATED', 'RUNNING')
                 AND completed_at_utc IS NULL""",
            (completed_at, run_id),
        )
        return self._get_after_transition(
            cursor.rowcount,
            run_id,
            "Only CREATED or RUNNING runs can be failed",
        )

    def count_pending_orders(self, run_id: int) -> int:
        _positive_id(run_id, "run_id")
        row = self._connection.execute(
            """SELECT COUNT(*) FROM virtual_orders
               WHERE run_id = ? AND status = 'PENDING'""",
            (run_id,),
        ).fetchone()
        return row[0]

    def _get_after_transition(
        self, updated_rows: int, run_id: int, error_message: str
    ) -> VirtualRun:
        if updated_rows != 1:
            if self.get_by_id(run_id) is None:
                raise VirtualRunNotFoundError(f"Run not found: {run_id}")
            raise VirtualRunStateError(f"{error_message}: {run_id}")
        run = self.get_by_id(run_id)
        if run is None:
            raise VirtualRunDataIntegrityError(
                f"Updated run {run_id} could not be loaded"
            )
        return run

    @staticmethod
    def _to_run(row: sqlite3.Row) -> VirtualRun:
        return VirtualRun(
            run_id=row["run_id"],
            account_id=row["account_id"],
            run_status=VirtualRunStatus(row["run_status"]),
            strategy_version=row["strategy_version"],
            source=row["source"],
            timeframe=row["timeframe"],
            price_basis=row["price_basis"],
            calendar_version=row["calendar_version"],
            fee_slippage_tick_config_json=row[
                "fee_slippage_tick_config_json"
            ],
            config_hash=row["config_hash"],
            created_at_utc=datetime.fromisoformat(row["created_at_utc"]),
            started_at_utc=(
                None
                if row["started_at_utc"] is None
                else datetime.fromisoformat(row["started_at_utc"])
            ),
            completed_at_utc=(
                None
                if row["completed_at_utc"] is None
                else datetime.fromisoformat(row["completed_at_utc"])
            ),
        )


def _positive_id(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _timestamp(value: datetime, field_name: str) -> str:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc).isoformat()
