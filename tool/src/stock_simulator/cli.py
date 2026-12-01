from __future__ import annotations

import argparse
from pathlib import Path

from .db import connect
from .csv_import import import_csv
from .candles import build_candles
from .virtual.accounts import (
    DEFAULT_INITIAL_CASH_YEN,
    VirtualAccountRepository,
)
from .virtual.order_service import VirtualOrderService
from .virtual.orders import VirtualOrder

DEFAULT_DB = Path("data/database/market.sqlite3")

def main():
    parser = argparse.ArgumentParser(prog="stock-sim", description="Stock market data foundation")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="Import normalized CSV into SQLite")
    p_ingest.add_argument("csv_file")
    p_ingest.add_argument("--db", default=str(DEFAULT_DB))
    p_ingest.add_argument("--source", default="csv")

    p_candles = sub.add_parser("candles", help="Build OHLC candles")
    p_candles.add_argument("--db", default=str(DEFAULT_DB))
    p_candles.add_argument("--interval", type=int, default=5)
    p_candles.add_argument("--volume-mode", choices=["incremental", "cumulative", "none"],
                            default="incremental")

    p_status = sub.add_parser("status", help="Show database row counts")
    p_status.add_argument("--db", default=str(DEFAULT_DB))

    p_virtual = sub.add_parser("virtual", help="Manage virtual trading accounts")
    virtual_commands = p_virtual.add_subparsers(
        dest="virtual_command", required=True
    )
    p_account = virtual_commands.add_parser("account", help="Manage virtual accounts")
    account_commands = p_account.add_subparsers(
        dest="account_command", required=True
    )
    p_account_init = account_commands.add_parser("init", help="Create or load an account")
    p_account_init.add_argument("--account-key", default="default")
    p_account_init.add_argument(
        "--initial-cash",
        help=(
            "Initial cash in whole JPY for a new account "
            f"(default: {DEFAULT_INITIAL_CASH_YEN})"
        ),
    )
    p_account_init.add_argument("--db", default=str(DEFAULT_DB))

    p_account_status = account_commands.add_parser(
        "status", help="Show account cash balance"
    )
    p_account_status.add_argument("--account-key", default="default")
    p_account_status.add_argument("--db", default=str(DEFAULT_DB))

    p_order = virtual_commands.add_parser("order", help="Submit or manage an order")
    order_commands = p_order.add_subparsers(dest="order_command", required=True)
    for side in ("buy", "sell"):
        p_place = order_commands.add_parser(side, help=f"Submit a virtual {side} order")
        p_place.add_argument("--account-key", default="default")
        p_place.add_argument("--symbol", required=True)
        p_place.add_argument("--quantity", type=int, required=True)
        p_place.add_argument("--reference-price")
        p_place.add_argument("--decision-id")
        p_place.add_argument("--client-order-key")
        p_place.add_argument("--db", default=str(DEFAULT_DB))

    p_cancel = order_commands.add_parser("cancel", help="Cancel a pending order")
    p_cancel.add_argument("--order-id", type=int, required=True)
    p_cancel.add_argument("--db", default=str(DEFAULT_DB))

    p_order_show = order_commands.add_parser("show", help="Show an order")
    p_order_show.add_argument("--order-id", type=int, required=True)
    p_order_show.add_argument("--db", default=str(DEFAULT_DB))

    p_orders = virtual_commands.add_parser("orders", help="List virtual orders")
    p_orders.add_argument("--account-key", default="default")
    p_orders.add_argument("--limit", type=int, default=100)
    p_orders.add_argument("--db", default=str(DEFAULT_DB))

    p_symbol_lot = virtual_commands.add_parser(
        "symbol-lot", help="Manage per-symbol trading lot sizes"
    )
    lot_commands = p_symbol_lot.add_subparsers(dest="lot_command", required=True)
    p_lot_set = lot_commands.add_parser("set", help="Set a symbol's lot size")
    p_lot_set.add_argument("--symbol", required=True)
    p_lot_set.add_argument("--lot-size", type=int, required=True)
    p_lot_set.add_argument("--db", default=str(DEFAULT_DB))
    p_lot_show = lot_commands.add_parser("show", help="Show a symbol's lot size")
    p_lot_show.add_argument("--symbol", required=True)
    p_lot_show.add_argument("--db", default=str(DEFAULT_DB))

    args = parser.parse_args()
    conn = connect(args.db)
    try:
        if args.command == "ingest":
            result = import_csv(args.csv_file, conn, args.source)
            print(f"Read: {result.read_rows}")
            print(f"Inserted: {result.inserted_rows}")
            print(f"Duplicates: {result.duplicate_rows}")
            print(f"Rejected: {result.rejected_rows}")
            for error in result.errors[:20]:
                print(f"ERROR: {error}")
            if len(result.errors) > 20:
                print(f"... and {len(result.errors) - 20} more errors")
        elif args.command == "candles":
            count = build_candles(conn, args.interval, args.volume_mode)
            print(f"Generated/updated candles: {count}")
        elif args.command == "status":
            obs = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            candles = conn.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
            print(f"Observations: {obs}")
            print(f"Candles: {candles}")
            print(f"Database: {Path(args.db).resolve()}")
        elif args.command == "virtual":
            repository = VirtualAccountRepository(conn)
            if (
                args.virtual_command == "account"
                and args.account_command == "init"
            ):
                try:
                    account, created = repository.initialize(
                        args.account_key, args.initial_cash
                    )
                except ValueError as exc:
                    parser.error(str(exc))
                state = "Created" if created else "Existing"
                print(f"Account: {account.account_key} ({state})")
                print(f"Initial cash: {account.initial_cash_yen} JPY")
                print(f"Cash balance: {account.cash_balance_yen} JPY")
            elif (
                args.virtual_command == "account"
                and args.account_command == "status"
            ):
                account = repository.get_by_key(args.account_key)
                if account is None:
                    parser.error(f"Virtual account not found: {args.account_key}")
                print(f"Account: {account.account_key}")
                print(f"Initial cash: {account.initial_cash_yen} JPY")
                print(f"Cash balance: {account.cash_balance_yen} JPY")
            elif args.virtual_command == "order":
                service = VirtualOrderService(conn)
                try:
                    if args.order_command in ("buy", "sell"):
                        order, created = service.place_order(
                            account_key=args.account_key,
                            symbol=args.symbol,
                            side=args.order_command.upper(),
                            quantity=args.quantity,
                            reference_price=args.reference_price,
                            decision_id=args.decision_id,
                            client_order_key=args.client_order_key,
                        )
                        print_order(order, created=created)
                    elif args.order_command == "cancel":
                        print_order(service.cancel_order(args.order_id))
                    elif args.order_command == "show":
                        print_order(service.get_order(args.order_id))
                except ValueError as exc:
                    parser.error(str(exc))
            elif args.virtual_command == "orders":
                service = VirtualOrderService(conn)
                try:
                    orders = service.list_orders(args.account_key, args.limit)
                except ValueError as exc:
                    parser.error(str(exc))
                if not orders:
                    print("No orders.")
                for order in orders:
                    print_order(order)
            elif args.virtual_command == "symbol-lot":
                service = VirtualOrderService(conn)
                try:
                    if args.lot_command == "set":
                        service.set_symbol_lot_size(args.symbol, args.lot_size)
                    lot_size = service.get_symbol_lot_size(args.symbol)
                except ValueError as exc:
                    parser.error(str(exc))
                print(f"Symbol: {args.symbol.strip()}")
                print(f"Lot size: {lot_size} shares")
    finally:
        conn.close()


def print_order(order: VirtualOrder, created: bool | None = None) -> None:
    print(f"Order ID: {order.order_id}")
    if created is not None:
        print(f"Result: {'Created' if created else 'Existing'}")
    print(f"Status: {order.status.value}")
    print(f"Side: {order.side}")
    print(f"Symbol: {order.symbol}")
    print(f"Quantity: {order.quantity}")
    if order.reference_price is not None:
        print(f"Reference price: {order.reference_price} JPY")
    if order.estimated_cash_yen is not None:
        print(f"Estimated cash: {order.estimated_cash_yen} JPY")
    print(f"Reserved cash: {order.reserved_cash_yen} JPY")
    print(f"Reserved shares: {order.reserved_quantity}")
    if order.rejection_reason is not None:
        print(f"Rejection reason: {order.rejection_reason}")


if __name__ == "__main__":
    main()
