"""Standalone Bybit limit-order guard.

Monitors pending LIMIT entry orders and cancels them only when the market
price has traveled too far — specifically when price reached the TP zone
first and then returned back near the entry price.

Logic:
    1. For each pending LIMIT order, track the highest/lowest mark price
       seen since monitoring began (best_mark).
    2. Detect "TP touched": mark price reached or passed the order's TP.
    3. Once TP is touched, if the price then retraces back to within a
       configurable distance of the entry price → cancel the order.
       (Default: within 0.2× the |TP − entry| distance from entry.)

This prevents stale limit orders from filling after the market has
already shown that the TP level was reachable and rejected.

Usage:
    python -m src.manager_order.limit_order_guard
    python -m src.manager_order.limit_order_guard --once --dry-run
    python -m src.manager_order.limit_order_guard --poll-seconds 30
"""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from src.live.bybit.exchange import get_exchange


# ── defaults ────────────────────────────────────────────────────────────
DEFAULT_POLL_SECONDS = 30
DEFAULT_RETRACE_RATIO = 0.20
LOG_DIR = Path("res/logs")


# ── data classes ────────────────────────────────────────────────────────
@dataclass
class TrackedOrder:
    order_id: str
    symbol: str
    side: str  # "BUY" or "SELL"
    entry_price: float
    take_profit: float
    tp_distance: float
    best_mark: float
    mark_price: float
    tp_touched: bool = False
    first_seen: str = ""
    tp_touched_at: Optional[str] = None


@dataclass
class OrderView:
    order_id: str
    symbol: str
    side: str
    entry_price: float
    take_profit: float
    tp_distance: float
    mark_price: float
    best_mark: float
    tp_touched: bool
    decision: str = "MONITORING"
    note: str = ""


@dataclass
class RuntimeViewState:
    dry_run: bool
    poll_seconds: int = DEFAULT_POLL_SECONDS
    retrace_ratio: float = DEFAULT_RETRACE_RATIO
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    current_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    next_run_at: Optional[datetime] = None
    status: str = "Starting"
    last_cycle_time: Optional[str] = None
    cycle_summary: dict[str, Any] = field(
        default_factory=lambda: {
            "tracked": 0,
            "tp_touched": 0,
            "cancelled": 0,
            "skipped": 0,
        }
    )
    orders: dict[str, OrderView] = field(default_factory=dict)
    recent_events: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=14))
    run_count: int = 0
    error_count: int = 0


# ── parsing helpers (mirror conventions from live_manager_order_bybit) ──
def _parse_optional_float(value: Any) -> Optional[float]:
    if value in (None, "", "0", "0.0"):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or abs(parsed) <= 1e-12:
        return None
    return parsed


def _parse_float_allow_zero(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed):
        return None
    return parsed


def _extract_order_id(order: dict[str, Any]) -> Optional[str]:
    info = order.get("info", {}) or {}
    order_id = order.get("id") or info.get("orderId")
    return str(order_id) if order_id else None


def _parse_order_side(order: dict[str, Any]) -> Optional[str]:
    info = order.get("info", {}) or {}
    for candidate in [order.get("side"), info.get("side"), info.get("orderSide")]:
        side = str(candidate or "").strip().upper()
        if side in {"BUY", "SELL"}:
            return side
    return None


def _parse_order_type(order: dict[str, Any]) -> Optional[str]:
    info = order.get("info", {}) or {}
    for candidate in [order.get("type"), order.get("orderType"), info.get("orderType")]:
        order_type = str(candidate or "").strip().lower()
        if order_type:
            return order_type
    return None


def _parse_order_price(order: dict[str, Any]) -> Optional[float]:
    info = order.get("info", {}) or {}
    for candidate in [order.get("price"), info.get("price"), info.get("orderPrice")]:
        parsed = _parse_optional_float(candidate)
        if parsed is not None:
            return parsed
    return None


def _parse_order_take_profit(order: dict[str, Any]) -> Optional[float]:
    info = order.get("info", {}) or {}
    candidates = [
        order.get("takeProfit"),
        order.get("take_profit"),
        order.get("tpPrice"),
        info.get("takeProfit"),
        info.get("take_profit"),
        info.get("tpPrice"),
        info.get("tpTriggerPrice"),
        info.get("tpLimitPrice"),
    ]
    for candidate in candidates:
        if isinstance(candidate, dict):
            for nested in [candidate.get("triggerPrice"), candidate.get("price"), candidate.get("tpLimitPrice")]:
                parsed = _parse_optional_float(nested)
                if parsed is not None:
                    return parsed
            continue
        parsed = _parse_optional_float(candidate)
        if parsed is not None:
            return parsed
    return None


def _parse_order_filled_amount(order: dict[str, Any]) -> Optional[float]:
    info = order.get("info", {}) or {}
    for candidate in [order.get("filled"), info.get("cumExecQty"), info.get("filledQty")]:
        parsed = _parse_float_allow_zero(candidate)
        if parsed is not None:
            return parsed
    return None


def _order_is_reduce_only(order: dict[str, Any]) -> bool:
    info = order.get("info", {}) or {}
    for candidate in [order.get("reduceOnly"), info.get("reduceOnly"), info.get("reduce_only")]:
        if isinstance(candidate, bool):
            return candidate
        if isinstance(candidate, (int, float)):
            return bool(candidate)
        if isinstance(candidate, str):
            lowered = candidate.strip().lower()
            if lowered in {"true", "1", "yes"}:
                return True
            if lowered in {"false", "0", "no", ""}:
                return False
    return False


def is_pending_entry_limit(order: dict[str, Any]) -> bool:
    if _parse_order_type(order) != "limit":
        return False
    if _order_is_reduce_only(order):
        return False
    info = order.get("info", {}) or {}
    stop_type = str(info.get("stopOrderType", "")).strip()
    if stop_type in {"TakeProfit", "StopLoss"}:
        return False
    order_filter = str(info.get("orderFilter", "")).strip().lower()
    if order_filter and order_filter != "order":
        return False
    filled = _parse_order_filled_amount(order)
    if filled is not None and filled > 1e-12:
        return False
    return _parse_order_side(order) in {"BUY", "SELL"}


# ── core price helpers ──────────────────────────────────────────────────
def fetch_mark_price(exchange, symbol: str, cache: dict[str, Optional[float]]) -> Optional[float]:
    cached = cache.get(symbol)
    if cached is not None:
        return cached
    try:
        ticker = exchange.fetch_ticker(symbol)
    except Exception:
        return None
    if not isinstance(ticker, dict):
        return None
    info = ticker.get("info", {}) or {}
    for candidate in [ticker.get("mark"), ticker.get("markPrice"), info.get("markPrice"),
                      ticker.get("last"), ticker.get("close"), info.get("lastPrice")]:
        parsed = _parse_optional_float(candidate)
        if parsed is not None:
            cache[symbol] = parsed
            return parsed
    return None


def is_tp_touched(side: str, take_profit: float, mark_price: float) -> bool:
    if side == "BUY":
        return mark_price >= take_profit - 1e-12
    return mark_price <= take_profit + 1e-12


def is_retraced_to_entry(
    side: str,
    entry_price: float,
    mark_price: float,
    tp_distance: float,
    retrace_ratio: float,
) -> bool:
    threshold = tp_distance * retrace_ratio
    if side == "BUY":
        return mark_price <= entry_price + threshold
    return mark_price >= entry_price - threshold


def update_best_mark(side: str, current_best: float, mark_price: float) -> float:
    if side == "BUY":
        return max(current_best, mark_price)
    return min(current_best, mark_price)


# ── formatting helpers ──────────────────────────────────────────────────
def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_str() -> str:
    return _utc_now().strftime("%Y-%m-%d %H:%M:%S")


def format_number(value: Optional[float]) -> str:
    if value is None:
        return "-"
    magnitude = abs(float(value))
    if magnitude >= 100:
        precision = 2
    elif magnitude >= 1:
        precision = 4
    else:
        precision = 6
    return f"{float(value):,.{precision}f}"


def format_runtime(value: Optional[datetime]) -> str:
    if value is None:
        return "-"
    return value.strftime("%Y-%m-%d %H:%M:%S UTC")


def format_countdown(value: Optional[datetime], now: datetime) -> str:
    if value is None:
        return "-"
    remaining = int(max(0, (value - now).total_seconds()))
    minutes, seconds = divmod(remaining, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_percent(value: float) -> str:
    return f"{float(value) * 100:.0f}%"


def decision_style(decision: str) -> str:
    if decision == "CANCELLED":
        return "bold green"
    if decision == "DRY_CANCEL":
        return "bold cyan"
    if decision == "CANCEL_FAILED":
        return "bold red"
    if decision == "TP_TOUCHED":
        return "bold yellow"
    if decision == "MONITORING":
        return "dim"
    return "white"


# ── logging ─────────────────────────────────────────────────────────────
def _append_jsonl(log_path: Path, event: Dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {**event, "logged_at": _utc_now_str()}
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=True) + "\n")


def push_event(state: Optional[RuntimeViewState], event: str, message: str) -> None:
    if state is None:
        return
    state.recent_events.appendleft({
        "time": state.current_time.strftime("%H:%M:%S"),
        "event": event,
        "message": message,
    })


# ── TUI panels ──────────────────────────────────────────────────────────
def build_header_panel(rs: RuntimeViewState) -> Panel:
    table = Table(show_header=False, box=None, expand=True, padding=(0, 1))
    table.add_column("Label", style="bold cyan", width=14)
    table.add_column("Value", style="white")
    table.add_column("Label2", style="bold cyan", width=14)
    table.add_column("Value2", style="white")

    table.add_row("Status", rs.status, "Mode", "DRY RUN" if rs.dry_run else "LIVE")
    table.add_row("UTC Now", format_runtime(rs.current_time), "Next Run", format_runtime(rs.next_run_at))
    table.add_row(
        "Countdown",
        format_countdown(rs.next_run_at, rs.current_time),
        "Last Cycle",
        rs.last_cycle_time or "-",
    )
    table.add_row(
        "Runs / Errors",
        f"{rs.run_count} / {rs.error_count}",
        "Poll Interval",
        f"{rs.poll_seconds}s",
    )
    table.add_row(
        "Retrace Ratio",
        format_percent(rs.retrace_ratio),
        "Rule",
        f"Cancel when TP touched then price returns within {format_percent(rs.retrace_ratio)} of TP-distance from entry",
    )
    return Panel(table, title="[bold cyan]Limit Order Guard[/bold cyan]", border_style="cyan")


def build_summary_panel(rs: RuntimeViewState) -> Panel:
    summary = rs.cycle_summary
    table = Table(show_header=False, box=None, expand=True, padding=(0, 1))
    table.add_column("Metric", style="bold magenta")
    table.add_column("Value", justify="right", style="white")
    table.add_row("Tracked Orders", str(summary.get("tracked", 0)))
    table.add_row("TP Touched", str(summary.get("tp_touched", 0)))
    table.add_row("Cancelled", str(summary.get("cancelled", 0)))
    table.add_row("Skipped", str(summary.get("skipped", 0)))
    uptime_seconds = int((rs.current_time - rs.started_at).total_seconds())
    hours, remainder = divmod(max(0, uptime_seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    table.add_row("Uptime", f"{hours:02d}:{minutes:02d}:{seconds:02d}")
    return Panel(table, title="[bold magenta]Cycle Summary[/bold magenta]", border_style="magenta")


def build_orders_panel(rs: RuntimeViewState) -> Panel:
    table = Table(show_header=True, box=None, expand=True, padding=(0, 1))
    table.add_column("Symbol", style="cyan", width=14)
    table.add_column("Side", width=6)
    table.add_column("Entry", justify="right", width=12)
    table.add_column("TP", justify="right", width=12)
    table.add_column("Mark", justify="right", width=12)
    table.add_column("Best Mark", justify="right", width=12)
    table.add_column("TP Dist", justify="right", width=10)
    table.add_column("TP Hit", width=6)
    table.add_column("Decision", width=14)
    table.add_column("Note", overflow="fold")

    if not rs.orders:
        table.add_row("No pending limit orders", "", "", "", "", "", "", "", "", "")
    else:
        for view in sorted(rs.orders.values(), key=lambda v: v.symbol):
            side_style = "green" if view.side == "BUY" else "red"
            tp_status = Text("YES", style="bold yellow") if view.tp_touched else Text("NO", style="dim")
            table.add_row(
                view.symbol,
                Text(view.side, style=side_style),
                format_number(view.entry_price),
                format_number(view.take_profit),
                format_number(view.mark_price),
                format_number(view.best_mark),
                format_number(view.tp_distance),
                tp_status,
                Text(view.decision, style=decision_style(view.decision)),
                view.note or "-",
            )

    return Panel(table, title="[bold yellow]Pending Limit Orders[/bold yellow]", border_style="yellow")


def build_events_panel(rs: RuntimeViewState) -> Panel:
    table = Table(show_header=True, box=None, expand=True, padding=(0, 1))
    table.add_column("Time", style="dim", width=8)
    table.add_column("Event", style="bold green", width=18)
    table.add_column("Detail", overflow="fold")

    if not rs.recent_events:
        table.add_row("-", "WAITING", "No events yet")
    else:
        for event in list(rs.recent_events):
            table.add_row(event["time"], event["event"], event["message"])

    return Panel(table, title="[bold green]Recent Events[/bold green]", border_style="green")


def render_dashboard(rs: RuntimeViewState) -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(build_header_panel(rs), size=8),
        Layout(name="body"),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=2),
        Layout(name="right", ratio=3),
    )
    layout["left"].split_column(
        Layout(build_summary_panel(rs), size=9),
        Layout(build_events_panel(rs)),
    )
    layout["right"].update(build_orders_panel(rs))
    return layout


# ── main cycle ──────────────────────────────────────────────────────────
def run_cycle(
    exchange,
    tracked: Dict[str, TrackedOrder],
    *,
    dry_run: bool,
    retrace_ratio: float,
    log_path: Path,
    runtime_state: Optional[RuntimeViewState] = None,
) -> Dict[str, int]:
    now_str = _utc_now_str()
    price_cache: dict[str, Optional[float]] = {}
    stats = {"tracked": 0, "tp_touched": 0, "cancelled": 0, "skipped": 0}

    try:
        open_orders = exchange.fetch_open_orders()
    except Exception as exc:
        _append_jsonl(log_path, {"event": "OPEN_ORDERS_FETCH_FAILED", "error": str(exc)})
        push_event(runtime_state, "FETCH_FAIL", f"fetch_open_orders failed: {exc}")
        return stats

    current_ids: set[str] = set()
    order_views: dict[str, OrderView] = {}

    for order in open_orders:
        if not is_pending_entry_limit(order):
            continue

        order_id = _extract_order_id(order)
        symbol = str(order.get("symbol") or "").strip()
        side = _parse_order_side(order)
        entry_price = _parse_order_price(order)
        take_profit = _parse_order_take_profit(order)

        if not order_id or not symbol or not side or entry_price is None or take_profit is None:
            continue

        current_ids.add(order_id)
        tp_distance = abs(take_profit - entry_price)
        if tp_distance <= 1e-12:
            continue

        mark_price = fetch_mark_price(exchange, symbol, price_cache)
        if mark_price is None:
            continue

        # register or update tracked order
        if order_id not in tracked:
            tracked[order_id] = TrackedOrder(
                order_id=order_id,
                symbol=symbol,
                side=side,
                entry_price=entry_price,
                take_profit=take_profit,
                tp_distance=tp_distance,
                best_mark=mark_price,
                mark_price=mark_price,
                first_seen=now_str,
            )
            push_event(runtime_state, "TRACKING", f"{symbol} {side} entry={format_number(entry_price)} tp={format_number(take_profit)}")

        t = tracked[order_id]
        t.best_mark = update_best_mark(side, t.best_mark, mark_price)
        t.mark_price = mark_price

        view = OrderView(
            order_id=order_id,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            take_profit=take_profit,
            tp_distance=tp_distance,
            mark_price=mark_price,
            best_mark=t.best_mark,
            tp_touched=t.tp_touched,
            decision="MONITORING",
        )

        # step 1: detect TP touched
        if not t.tp_touched and is_tp_touched(side, take_profit, t.best_mark):
            t.tp_touched = True
            t.tp_touched_at = now_str
            view.tp_touched = True
            _append_jsonl(log_path, {
                "event": "TP_TOUCHED",
                "order_id": order_id,
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "take_profit": take_profit,
                "best_mark": t.best_mark,
                "mark_price": mark_price,
            })
            push_event(runtime_state, "TP_TOUCHED", f"{symbol} {side} best_mark={format_number(t.best_mark)}")

        if t.tp_touched:
            view.decision = "TP_TOUCHED"
            view.note = f"waiting retrace within {format_percent(retrace_ratio)} of entry"

        # step 2: if TP was touched, check for retrace back to entry
        if t.tp_touched and is_retraced_to_entry(side, entry_price, mark_price, tp_distance, retrace_ratio):
            event_payload: Dict[str, Any] = {
                "order_id": order_id,
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "take_profit": take_profit,
                "mark_price": mark_price,
                "best_mark": t.best_mark,
                "tp_distance": tp_distance,
                "retrace_ratio": retrace_ratio,
                "reason": "TP_TOUCHED_THEN_RETRACED",
                "dry_run": dry_run,
            }

            if dry_run:
                _append_jsonl(log_path, {"event": "DRY_CANCEL_RETRACE", **event_payload})
                push_event(
                    runtime_state,
                    "DRY_CANCEL",
                    f"{symbol} {side} TP touched -> retraced to {format_number(mark_price)} (would cancel)",
                )
                view.decision = "DRY_CANCEL"
                view.note = f"retraced to {format_number(mark_price)}"
                stats["cancelled"] += 1
            else:
                try:
                    exchange.cancel_order(order_id, symbol)
                    _append_jsonl(log_path, {"event": "CANCELLED_RETRACE", **event_payload})
                    push_event(
                        runtime_state,
                        "CANCELLED",
                        f"{symbol} {side} TP touched -> retraced -> cancelled",
                    )
                    view.decision = "CANCELLED"
                    view.note = f"retraced to {format_number(mark_price)}"
                    stats["cancelled"] += 1
                except Exception as exc:
                    _append_jsonl(log_path, {"event": "CANCEL_FAILED_RETRACE", **event_payload, "error": str(exc)})
                    push_event(runtime_state, "CANCEL_FAIL", f"{symbol} cancel failed: {exc}")
                    view.decision = "CANCEL_FAILED"
                    view.note = str(exc)

            tracked.pop(order_id, None)
            order_views[order_id] = view
            continue

        order_views[order_id] = view

    # prune orders that are no longer open
    stale = set(tracked.keys()) - current_ids
    for stale_id in stale:
        stale_order = tracked.pop(stale_id)
        push_event(runtime_state, "REMOVED", f"{stale_order.symbol} id={stale_id} (no longer open)")
        stats["skipped"] += 1

    stats["tracked"] = len(tracked)
    stats["tp_touched"] = sum(1 for t in tracked.values() if t.tp_touched)

    if runtime_state is not None:
        runtime_state.orders = order_views
        runtime_state.cycle_summary = stats
        runtime_state.last_cycle_time = now_str
        runtime_state.run_count += 1

    return stats


# ── CLI ─────────────────────────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cancel pending LIMIT orders only when price hit TP first then retraced back to entry",
    )
    parser.add_argument("--once", action="store_true", help="Run one check cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="Detect but do not cancel orders")
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=DEFAULT_POLL_SECONDS,
        help=f"Polling interval in seconds (default: {DEFAULT_POLL_SECONDS})",
    )
    parser.add_argument(
        "--retrace-ratio",
        type=float,
        default=DEFAULT_RETRACE_RATIO,
        help=(
            "Cancel when price returns within this fraction of TP-distance from entry "
            f"(default: {DEFAULT_RETRACE_RATIO}). E.g. 0.2 means within 20%% of |TP-entry| from entry."
        ),
    )
    parser.add_argument(
        "--log-file",
        default=str(LOG_DIR / "limit_order_guard.jsonl"),
        help="JSONL event log file",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    exchange = get_exchange()
    log_path = Path(args.log_file)
    tracked: Dict[str, TrackedOrder] = {}

    print("=" * 60)
    print("LIMIT ORDER GUARD")
    print("=" * 60)
    print(f"Dry run       : {bool(args.dry_run)}")
    print(f"Poll interval : {int(args.poll_seconds)}s")
    print(f"Retrace ratio : {format_percent(float(args.retrace_ratio))}")
    print(f"Log file      : {log_path}")
    print(f"Rule          : Cancel when TP touched then price returns within {format_percent(float(args.retrace_ratio))} of TP-dist from entry")

    if args.once:
        run_cycle(
            exchange,
            tracked,
            dry_run=bool(args.dry_run),
            retrace_ratio=float(args.retrace_ratio),
            log_path=log_path,
        )
        return

    runtime_state = RuntimeViewState(
        dry_run=bool(args.dry_run),
        poll_seconds=int(args.poll_seconds),
        retrace_ratio=float(args.retrace_ratio),
    )
    runtime_state.status = "Waiting for next cycle"
    push_event(runtime_state, "STARTED", f"Guard started (poll {args.poll_seconds}s)")

    with Live(render_dashboard(runtime_state), refresh_per_second=4, screen=True) as live:
        while True:
            target = _utc_now() + timedelta(seconds=int(args.poll_seconds))
            runtime_state.next_run_at = target
            runtime_state.status = "Waiting for next cycle"

            while True:
                runtime_state.current_time = _utc_now()
                live.update(render_dashboard(runtime_state))
                remaining = (target - runtime_state.current_time).total_seconds()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.25))

            runtime_state.current_time = _utc_now()
            runtime_state.status = "Running cycle"
            live.update(render_dashboard(runtime_state))

            try:
                run_cycle(
                    exchange,
                    tracked,
                    dry_run=bool(args.dry_run),
                    retrace_ratio=float(args.retrace_ratio),
                    log_path=log_path,
                    runtime_state=runtime_state,
                )
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                runtime_state.current_time = _utc_now()
                runtime_state.error_count += 1
                runtime_state.status = "Cycle failed"
                _append_jsonl(log_path, {"event": "CYCLE_FAILED", "error": str(exc)})
                push_event(runtime_state, "CYCLE_FAILED", str(exc))

            runtime_state.current_time = _utc_now()
            live.update(render_dashboard(runtime_state))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped by user")
