from datetime import datetime, timezone
import sqlite3

from .accounts import VirtualAccount, VirtualAccountRepository
from .models import VirtualRun, VirtualRunSettings, VirtualRunStatus
from .run_repository import (
    VirtualRunNotFoundError,
    VirtualRunRepository,
    VirtualRunStateError,
)


class VirtualRunAccountMismatchError(ValueError):
    pass


class PendingOrdersError(VirtualRunStateError):
    pass


class VirtualRunService:
    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection
        self._accounts = VirtualAccountRepository(connection)
        self._runs = VirtualRunRepository(connection)

    def create_run(
        self, *, account_key: str, settings: VirtualRunSettings
    ) -> VirtualRun:
        if not isinstance(settings, VirtualRunSettings):
            raise TypeError("settings must be VirtualRunSettings")
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._accounts.get_by_key(account_key)
            if account is None:
                raise ValueError(f"Virtual account not found: {account_key}")
            return self._runs.create(
                account_id=account.account_id,
                settings=settings,
                created_at_utc=datetime.now(timezone.utc),
            )

    def get_run(self, *, run_id: int, account_key: str) -> VirtualRun:
        account = self._require_account(account_key)
        run = self._runs.get_by_id(run_id)
        if run is None:
            raise VirtualRunNotFoundError(f"Run not found: {run_id}")
        self._require_owner(run, account.account_id)
        return run

    def start_run(self, *, run_id: int, account_key: str) -> VirtualRun:
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._require_account(account_key)
            run = self._require_run(run_id, account.account_id)
            if run.run_status is not VirtualRunStatus.CREATED:
                raise VirtualRunStateError(
                    f"Only CREATED runs can be started (current: "
                    f"{run.run_status.value})"
                )
            return self._runs.start(run_id, datetime.now(timezone.utc))

    def complete_run(self, *, run_id: int, account_key: str) -> VirtualRun:
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._require_account(account_key)
            run = self._require_run(run_id, account.account_id)
            if run.run_status is not VirtualRunStatus.RUNNING:
                raise VirtualRunStateError(
                    f"Only RUNNING runs can be completed (current: "
                    f"{run.run_status.value})"
                )
            if run.started_at_utc is None:
                raise VirtualRunStateError(
                    "Run has no recorded start time and cannot be completed"
                )
            if self._runs.count_pending_orders(run_id) > 0:
                raise PendingOrdersError(
                    f"Run {run_id} has pending orders and cannot be completed"
                )
            return self._runs.complete(run_id, datetime.now(timezone.utc))

    def fail_run(self, *, run_id: int, account_key: str) -> VirtualRun:
        with self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            account = self._require_account(account_key)
            run = self._require_run(run_id, account.account_id)
            if run.run_status not in (
                VirtualRunStatus.CREATED,
                VirtualRunStatus.RUNNING,
            ):
                raise VirtualRunStateError(
                    f"Only CREATED or RUNNING runs can be failed (current: "
                    f"{run.run_status.value})"
                )
            return self._runs.fail(run_id, datetime.now(timezone.utc))

    def _require_account(self, account_key: str) -> VirtualAccount:
        account = self._accounts.get_by_key(account_key)
        if account is None:
            raise ValueError(f"Virtual account not found: {account_key}")
        return account

    def _require_run(self, run_id: int, account_id: int) -> VirtualRun:
        run = self._runs.get_by_id(run_id)
        if run is None:
            raise VirtualRunNotFoundError(f"Run not found: {run_id}")
        self._require_owner(run, account_id)
        return run

    @staticmethod
    def _require_owner(run: VirtualRun, account_id: int) -> None:
        if run.account_id != account_id:
            raise VirtualRunAccountMismatchError(
                f"Run {run.run_id} does not belong to the requested account"
            )
