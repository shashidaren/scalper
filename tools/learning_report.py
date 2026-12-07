#!/usr/bin/env python3
"""Build a read-only, report-only review of the Gold and Bitcoin paper books.

The report is designed for unattended publication by ``tools/autosync.sh``.
It reads only the committed paper accounts, compact lifecycle ledgers, published
heartbeat and execution plans. It never imports either trading config, market
data, strategy code, the MT5 bridge, or an order API. It does not fit/select a
strategy, change a parameter, promote a book, or claim that a paper result is a
validated edge.

Usage::

    python3 tools/learning_report.py                 # print a Markdown snapshot
    python3 tools/learning_report.py --json          # print machine-readable JSON
    python3 tools/learning_report.py --write         # atomically refresh logs/learning_report.{json,md}

The report is stable between source changes and UTC date rollover. Autosync
runs this tool before staging its normal ``data collection N`` commit.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BOOKS = {
    "gold": {
        "label": "Gold (GOLD)",
        "logs": Path("logs"),
        "plan": Path("plans/gold.json"),
    },
    "btc": {
        "label": "Bitcoin (BTCUSD)",
        "logs": Path("btc/logs"),
        "plan": Path("plans/btc.json"),
    },
}
HEARTBEAT_PATH = Path("logs/heartbeat.json")
REPORT_JSON = Path("logs/learning_report.json")
REPORT_MARKDOWN = Path("logs/learning_report.md")
REPORT_SCHEMA = 1


def _reject_constant(name: str):
    raise ValueError(f"non-finite JSON constant {name}")


def _read_json(path: Path, label: str | None = None) -> tuple[Any | None, str | None]:
    display = label or path.name
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream, parse_constant=_reject_constant), None
    except FileNotFoundError:
        return None, f"missing {display}"
    except Exception as exc:
        return None, f"unreadable {display}: {type(exc).__name__}: {exc}"


def _number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        result = datetime.fromisoformat(text)
    except ValueError:
        return None
    if result.tzinfo is None:
        # Engine timestamps in the durable logs are written as UTC-naive strings.
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _read_jsonl(path: Path, label: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    display = label or path.name
    rows: list[dict[str, Any]] = []
    issues: list[str] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line, parse_constant=_reject_constant)
                except Exception as exc:
                    issues.append(f"{display} line {line_no}: invalid JSON ({exc})")
                    continue
                if not isinstance(row, dict):
                    issues.append(f"{display} line {line_no}: row is not an object")
                    continue
                rows.append(row)
    except FileNotFoundError:
        issues.append(f"missing {display}")
    except Exception as exc:
        issues.append(f"unreadable {display}: {type(exc).__name__}: {exc}")
    return rows, issues


def _money(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    rounded = round(value, 2)
    return 0.0 if rounded == 0 else rounded


def _stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    profits = [float(row["profit"]) for row in trades]
    gross_profit = sum(pnl for pnl in profits if pnl > 0)
    gross_loss = sum(-pnl for pnl in profits if pnl < 0)
    equity = peak = drawdown = 0.0
    for pnl in profits:
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    reasons = Counter(str(row.get("reason") or "UNKNOWN") for row in trades)
    count = len(profits)
    return {
        "closed": count,
        "wins": sum(pnl > 0 for pnl in profits),
        "losses": sum(pnl < 0 for pnl in profits),
        "flat": sum(pnl == 0 for pnl in profits),
        "win_rate_pct": round(100.0 * sum(pnl > 0 for pnl in profits) / count, 2)
        if count else None,
        "net_pnl": _money(sum(profits)),
        "gross_profit": _money(gross_profit),
        "gross_loss": _money(gross_loss),
        # JSON has no portable representation for infinity. null plus the
        # explicit flag means no losing trades were observed in this sample.
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "profit_factor_unbounded": bool(count and gross_profit > 0 and gross_loss == 0),
        "mean_pnl": _money(sum(profits) / count) if count else None,
        "max_drawdown": _money(drawdown) if count else None,
        "exit_reasons": dict(sorted(reasons.items())),
    }


def _plan_summary(root: Path, name: str, relpath: Path) -> dict[str, Any]:
    raw, error = _read_json(root / relpath, relpath.as_posix())
    if error or not isinstance(raw, dict):
        return {
            "status": "unknown",
            "verdict": None,
            "mode_expected": None,
            "next_phase": None,
            "next_phase_status": None,
            "next_phase_title": None,
            "error": error or f"{relpath.as_posix()} is not an object",
        }
    phase_id = raw.get("next")
    phases = raw.get("phases", [])
    if not isinstance(phases, list):
        phases = []
    phase = next((p for p in phases
                  if isinstance(p, dict) and p.get("id") == phase_id), None)
    if phase is None:
        return {
            "status": "review",
            "verdict": raw.get("verdict"),
            "mode_expected": raw.get("mode_expected"),
            "next_phase": phase_id,
            "next_phase_status": None,
            "next_phase_title": None,
            "error": f"plan {name} does not resolve its next phase",
        }
    return {
        "status": "ok",
        "verdict": raw.get("verdict"),
        "mode_expected": raw.get("mode_expected"),
        "next_phase": phase_id,
        "next_phase_status": phase.get("status"),
        "next_phase_title": phase.get("title"),
        "summary": raw.get("summary"),
        "error": None,
    }


def _health_summary(name: str, heartbeat: Any,
                    heartbeat_error: str | None) -> dict[str, Any]:
    if heartbeat_error or not isinstance(heartbeat, dict):
        return {
            "verdict": "unknown",
            "as_of_utc": None,
            "engine_status_age_min": None,
            "engine_connected": None,
            "mode": None,
            "spread_gate_state": None,
            "open_positions": None,
            "error": heartbeat_error or "heartbeat is not an object",
        }
    books = heartbeat.get("books")
    row = books.get(name) if isinstance(books, dict) else None
    if not isinstance(row, dict):
        return {
            "verdict": "unknown",
            "as_of_utc": heartbeat.get("as_of_utc"),
            "engine_status_age_min": None,
            "engine_connected": None,
            "mode": None,
            "spread_gate_state": None,
            "open_positions": None,
            "error": f"heartbeat has no {name} entry",
        }
    age = _number(row.get("engine_status_age_min"))
    positions = row.get("open_positions")
    if type(positions) is not int or positions < 0:
        positions = None
    return {
        "verdict": row.get("verdict") if row.get("verdict") in ("ok", "stale", "unknown")
        else "unknown",
        "as_of_utc": heartbeat.get("as_of_utc"),
        "engine_status_age_min": age,
        "engine_connected": row.get("engine_connected")
        if type(row.get("engine_connected")) is bool else None,
        "mode": row.get("mode") if isinstance(row.get("mode"), str) else None,
        "spread_gate_state": row.get("spread_gate_state")
        if isinstance(row.get("spread_gate_state"), str) else None,
        "open_positions": positions,
        "error": None,
    }


def _book_report(root: Path, name: str, spec: dict[str, Any],
                 heartbeat: Any, heartbeat_error: str | None,
                 now: datetime) -> dict[str, Any]:
    log_dir = root / spec["logs"]
    account_path = log_dir / "paper_account.json"
    ledger_path = log_dir / "ledger.jsonl"
    account, account_error = _read_json(account_path, (spec["logs"] / "paper_account.json").as_posix())
    rows, ledger_issues = _read_jsonl(ledger_path, (spec["logs"] / "ledger.jsonl").as_posix())
    plan = _plan_summary(root, name, spec["plan"])
    health = _health_summary(name, heartbeat, heartbeat_error)
    issues = list(ledger_issues)

    if account_error:
        issues.append(account_error)
        account = None
    elif not isinstance(account, dict):
        issues.append(f"{(spec['logs'] / 'paper_account.json').as_posix()} is not an object")
        account = None

    exits = [row for row in rows if row.get("event") == "SIM_EXIT"]
    parsed_exits: list[dict[str, Any]] = []
    for index, row in enumerate(exits, 1):
        pnl = _number(row.get("profit"))
        balance_after = _number(row.get("balance_after"))
        when = _utc_datetime(row.get("time"))
        if pnl is None:
            issues.append(f"SIM_EXIT #{index} has invalid/non-finite profit")
        if balance_after is None:
            issues.append(f"SIM_EXIT #{index} has invalid/non-finite balance_after")
        if when is None:
            issues.append(f"SIM_EXIT #{index} has an invalid UTC timestamp")
        if pnl is not None and balance_after is not None and when is not None:
            parsed_exits.append({
                **row,
                "profit": pnl,
                "balance_after": balance_after,
                "_time": when,
            })

    current_trades: list[dict[str, Any]] = []
    account_summary: dict[str, Any] = {
        "status": "unknown",
        "balance": None,
        "closed": None,
        "wins": None,
        "losses": None,
        "position_open": None,
        "updated_at": None,
        "age_hours": None,
    }
    current_closed: int | None = None
    if account is not None:
        closed_value = account.get("closed")
        balance = _number(account.get("balance"))
        if type(closed_value) is not int or closed_value < 0:
            issues.append("paper_account.closed is not a non-negative integer")
        else:
            current_closed = closed_value
        if balance is None:
            issues.append("paper_account.balance is invalid/non-finite")
        updated_at = account.get("updated_at")
        updated_dt = _utc_datetime(updated_at)
        if updated_dt is None:
            issues.append("paper_account.updated_at is missing or invalid")
        age_hours = None
        if updated_dt is not None:
            # Whole hours, floored: precise enough to spot a stuck book, and
            # stable for 60 minutes instead of churning every tick.
            age_hours = _quantise((now - updated_dt).total_seconds() / 3600.0,
                                  1.0, floor_to=True)
            if age_hours < -0.01:
                issues.append("paper_account.updated_at is in the future")
        account_summary = {
            "status": "ok",
            "balance": _money(balance),
            "closed": current_closed,
            "wins": account.get("wins") if type(account.get("wins")) is int else None,
            "losses": account.get("losses") if type(account.get("losses")) is int else None,
            "position_open": account.get("position") is not None,
            "updated_at": updated_at if isinstance(updated_at, str) else None,
            "age_hours": age_hours,
        }
        if current_closed is not None:
            if current_closed > len(parsed_exits):
                issues.append(
                    f"paper state says {current_closed} closed trades but the ledger has "
                    f"only {len(parsed_exits)} valid SIM_EXIT rows"
                )
            else:
                current_trades = parsed_exits[-current_closed:] if current_closed else []
                if current_closed and balance is not None:
                    last_balance = current_trades[-1]["balance_after"]
                    if abs(float(balance) - last_balance) > 0.01:
                        issues.append(
                            f"paper balance {balance:.2f} disagrees with last ledger balance "
                            f"{last_balance:.2f}"
                        )
                if current_trades:
                    wins = sum(t["profit"] > 0 and t.get("reason") != "TIME"
                               for t in current_trades)
                    losses = sum(t["profit"] <= 0 and t.get("reason") != "TIME"
                                 for t in current_trades)
                    time_exits = sum(t.get("reason") == "TIME" for t in current_trades)
                    for key, computed in (("wins", wins), ("losses", losses),
                                          ("time_exits", time_exits)):
                        if key in account and type(account[key]) is int \
                                and account[key] != computed:
                            issues.append(
                                f"paper_account.{key}={account[key]} disagrees with ledger "
                                f"({computed})"
                            )

    if account is None:
        account_summary["status"] = "unknown"
    elif not issues:
        account_summary["status"] = "ok"
    else:
        account_summary["status"] = "review"

    integrity = "unknown" if account is None and not rows else ("review" if issues else "ok")
    performance = None
    daily = None
    rolling = {"last_20": None, "last_50": None}
    last_exit = None
    if integrity == "ok" and current_closed is not None:
        performance = _stats(current_trades)
        rolling = {
            "last_20": _stats(current_trades[-20:]),
            "last_50": _stats(current_trades[-50:]),
        }
        today = [trade for trade in current_trades if trade["_time"].date() == now.date()]
        daily = _stats(today)
        last_exit = _iso_utc(current_trades[-1]["_time"]) if current_trades else None
        # Internal parsed timestamps are useful for computation only, not part
        # of the machine-readable public report.
        performance["last_exit_utc"] = last_exit
        for summary in (performance, *rolling.values(), daily):
            if summary is not None:
                summary.pop("_time", None)

    alerts: list[dict[str, str]] = []
    if health["verdict"] in ("stale", "unknown"):
        alerts.append({
            "severity": "warning",
            "message": f"{name}: engine health is {health['verdict']} in the published heartbeat; "
                       "verify on the MT5 host.",
        })
    if integrity != "ok":
        alerts.append({
            "severity": "warning",
            "message": f"{name}: paper performance is {integrity}; treat the metrics as unavailable "
                       "until account/ledger consistency is restored.",
        })
    if plan.get("status") != "ok":
        alerts.append({
            "severity": "warning",
            "message": f"{name}: execution plan could not be resolved ({plan.get('error') or 'unknown plan state'}).",
        })
    # Gated on "ok" until 2026-12-07, which is exactly backwards: `stale` means
    # the heartbeat is a frozen snapshot, so that is the one case where its
    # position count cannot be trusted against a live paper account. The
    # disagreement below (btc `open_positions: 1` from a 32-hour-old snapshot vs
    # `position: null`) was suppressed by the very staleness that caused it, and
    # an engine that is up but wedged never reached this check at all. Report it
    # regardless of verdict and say which snapshot the count came from.
    if (health.get("open_positions") is not None
            and account_summary.get("position_open") is not None
            and health["open_positions"] != int(account_summary["position_open"])):
        as_of = health.get("as_of_utc") or "unknown"
        age = health.get("engine_status_age_min")
        severity = "warning" if health["verdict"] == "ok" else "attention"
        alerts.append({
            "severity": severity,
            "message": f"{name}: published engine position count ({health['open_positions']}) "
                       f"differs from the paper account position flag "
                       f"({account_summary['position_open']}); the heartbeat is "
                       f"{health['verdict']} as of {as_of}"
                       f"{f' (engine status {age} min old)' if age is not None else ''}, "
                       f"so reconcile on the host before trusting either.",
        })
    if plan.get("verdict") == "NO-GO":
        alerts.append({
            "severity": "info",
            "message": f"{name}: plan verdict is NO-GO; this report cannot promote or approve it.",
        })
    for issue in issues:
        alerts.append({"severity": "warning", "message": f"{name}: {issue}"})

    return {
        "label": spec["label"],
        "health": health,
        "plan": plan,
        "paper_account": account_summary,
        "data_integrity": {"status": integrity, "issues": issues},
        "performance": performance,
        "rolling": rolling,
        "utc_day": daily,
        "alerts": alerts,
    }


# The broker-clock evidence expires (14 days after its newest observation, or at
# the next DST switch). When it does, BTC_CLOCK_SOURCE=xm makes the BTC pages
# refuse outright. That was only ever warned about by Telegram, so on a box with
# no bot token the date passed in silence. Mirror it here: the report is
# published to git, so the warning lands somewhere it cannot be missed.
CLOCK_WARN_DAYS = 7
CLOCK_EVIDENCE_REL = Path("docs") / "xm_clock_evidence_2026-12-06.json"


def _quantise(value: float | None, step: float, *, floor_to: bool) -> float | None:
    """Snap an age to its own reporting granularity.

    These two numbers are derived from the wall clock, so before 2026-12-07 the
    published report changed on every 15-minute tick purely because time had
    passed (`age_hours: 34.61 -> 35.11`, `days_left: 11.34 -> 11.32`), which made
    autosync commit on every run. That is both churn and a lie: the file exists
    to record *changes in the books*, not the passage of time.
    """
    if value is None:
        return None
    return (math.floor(value / step) if floor_to else round(value / step)) * step


def _clock_evidence_snapshot(root: Path, now: datetime) -> dict[str, Any]:
    """The deadline as the real builder computes it, or why it could not be read.

    Deliberately calls `xm_clock_deadline_telegram.deadline()` rather than
    re-deriving the age/DST rule: two implementations of an expiry are two
    chances to disagree about the date that darkens the BTC pages.
    """
    path = root / CLOCK_EVIDENCE_REL
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "xm_clock_deadline_telegram", ROOT / "tools" / "xm_clock_deadline_telegram.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        info = tool.deadline(path, now=now)
    except FileNotFoundError:
        return {"status": "unusable", "path": CLOCK_EVIDENCE_REL.as_posix(),
                "expires_at": None, "days_left": None, "problem": "missing"}
    except Exception:                                         # noqa: BLE001 - reported
        return {"status": "unusable", "path": CLOCK_EVIDENCE_REL.as_posix(),
                "expires_at": None, "days_left": None, "problem": "unreadable"}
    if not info.get("ok"):
        # A fixed classification, never the tool's text. Its reason embeds an
        # OSError string — and the absolute path on a missing file — so a report
        # committed from one checkout and read from another would differ, and the
        # file would go dirty on every run. It also gave ONE condition two names
        # ("missing" via the tool, "unreadable" via the import path above), which
        # alone made the committed report flip between runs.
        reason = str(info.get("reason") or "")
        missing = "No such file" in reason or "FileNotFoundError" in reason
        return {"status": "unusable", "path": CLOCK_EVIDENCE_REL.as_posix(),
                "expires_at": None, "days_left": None,
                "problem": "missing" if missing else "unreadable"}
    expires = info["expires_at"]
    # Whole days, floored: the warning is a day band (7/3/1/0 bands), so a
    # fraction of a day carries no information and only churns the file.
    days_left = _quantise((expires - now).total_seconds() / 86400.0,
                          1.0, floor_to=True)
    return {
        "status": "expiring" if days_left <= CLOCK_WARN_DAYS else "ok",
        "path": CLOCK_EVIDENCE_REL.as_posix(),
        "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "days_left": round(days_left, 2),
        "last_observation": (info["observed_to"].strftime("%Y-%m-%dT%H:%M:%SZ")
                             if info.get("observed_to") else None),
        "reason_after": info.get("reason_after") or None,
    }


def build_report(root: Path = ROOT, now: datetime | None = None) -> dict[str, Any]:
    """Build a deterministic report for a snapshot; never write or import config."""
    root = Path(root).resolve()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    heartbeat, heartbeat_error = _read_json(root / HEARTBEAT_PATH, HEARTBEAT_PATH.as_posix())

    books = {
        name: _book_report(root, name, spec, heartbeat, heartbeat_error, now)
        for name, spec in BOOKS.items()
    }
    alerts = [item for data in books.values() for item in data["alerts"]]
    clock = _clock_evidence_snapshot(root, now)
    if clock["status"] == "expiring":
        alerts.append({
            "severity": "attention" if (clock["days_left"] or 0) <= 3 else "warning",
            "message": f"xm clock evidence: expires {clock['expires_at']} "
                       f"({clock['days_left']} days left; last observation "
                       f"{clock['last_observation'] or 'unknown'}). With "
                       f"BTC_CLOCK_SOURCE=xm the BTC pages refuse after that - "
                       f"re-record the evidence. Telegram delivery is not "
                       f"guaranteed, so this report is the durable warning.",
        })
    elif clock["status"] == "unusable":
        alerts.append({
            "severity": "attention",
            "message": f"xm clock evidence is {clock.get('problem') or 'unusable'} "
                       f"({CLOCK_EVIDENCE_REL.as_posix()}); with BTC_CLOCK_SOURCE=xm "
                       f"the BTC pages are dark - re-record it, or unset the switch.",
        })
    return {
        "schema": REPORT_SCHEMA,
        "report_date_utc": now.date().isoformat(),
        "heartbeat_as_of_utc": heartbeat.get("as_of_utc")
        if isinstance(heartbeat, dict) and isinstance(heartbeat.get("as_of_utc"), str) else None,
        "sources": {
            "paper_accounts": ["logs/paper_account.json", "btc/logs/paper_account.json"],
            "ledgers": ["logs/ledger.jsonl", "btc/logs/ledger.jsonl"],
            "heartbeat": HEARTBEAT_PATH.as_posix(),
            "plans": ["plans/gold.json", "plans/btc.json"],
            "clock_evidence": CLOCK_EVIDENCE_REL.as_posix(),
        },
        "clock_evidence": clock,
        "automation_policy": {
            "mode": "report-only",
            "strategy_parameters_changed": False,
            "orders_placed": False,
            "automatic_promotion": False,
            "statement": "Descriptive paper-book monitoring only; no strategy is tuned, selected, "
                         "approved, promoted, or deployed by this report.",
        },
        "books": books,
        "alerts": alerts,
    }


def _fmt_money(value: Any) -> str:
    number = _number(value)
    if number is None:
        return "n/a"
    return f"-${abs(number):,.2f}" if number < 0 else f"${number:,.2f}"


def _fmt_pf(stats: dict[str, Any] | None) -> str:
    if not isinstance(stats, dict):
        return "n/a"
    if stats.get("profit_factor_unbounded"):
        return "∞ (no losses in sample)"
    value = stats.get("profit_factor")
    return f"{value:.2f}" if _number(value) is not None else "n/a"


def _fmt_stats(stats: dict[str, Any] | None) -> str:
    if not isinstance(stats, dict):
        return "metrics unavailable"
    return (
        f"n={stats['closed']}; net {_fmt_money(stats['net_pnl'])}; "
        f"PF {_fmt_pf(stats)}; wins/losses/flat "
        f"{stats['wins']}/{stats['losses']}/{stats['flat']}; "
        f"max drawdown {_fmt_money(stats['max_drawdown'])}"
    )


def render_markdown(report: dict[str, Any]) -> str:
    """Render a human-readable status. Does not infer strategy quality."""
    lines = [
        "# Automated paper-trading review",
        "",
        f"**Report date (UTC):** {report['report_date_utc']}  ",
        f"**Published heartbeat snapshot:** {report.get('heartbeat_as_of_utc') or 'unavailable'}",
        "",
        "> **Report-only.** This review reads published paper state; it does not",
        "> tune or select parameters, place orders, change a trading mode, or",
        "> promote a strategy. Metrics are descriptive, not proof of an edge or",
        "> permission to trade live.",
        "",
        "## Summary",
        "",
        "| Book | Plan | Engine | Mode | Closed | Balance | Net P&L | PF | Last 20 net | Data |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for name, book in report["books"].items():
        plan = book["plan"]
        plan_text = str(plan.get("verdict") or "unknown")
        if plan.get("next_phase"):
            plan_text += f" · {plan['next_phase']} ({plan.get('next_phase_status') or 'unknown'})"
        account = book["paper_account"]
        performance = book["performance"]
        rolling20 = book["rolling"].get("last_20")
        closed = account.get("closed") if account.get("closed") is not None else "n/a"
        balance = _fmt_money(account.get("balance"))
        net = _fmt_money(performance.get("net_pnl") if performance else None)
        recent_net = _fmt_money(rolling20.get("net_pnl") if rolling20 else None)
        mode = book["health"].get("mode") or plan.get("mode_expected") or "unknown"
        lines.append(
            f"| {book['label']} | {plan_text} | {book['health']['verdict']} | {mode} | "
            f"{closed} | {balance} | {net} | {_fmt_pf(performance)} | {recent_net} | "
            f"{book['data_integrity']['status']} |"
        )

    lines.extend(["", "## Book details", ""])
    for name, book in report["books"].items():
        plan = book["plan"]
        account = book["paper_account"]
        health = book["health"]
        lines.extend([
            f"### {book['label']}",
            "",
            f"- **Plan:** {plan.get('verdict') or 'unknown'}; next phase "
            f"`{plan.get('next_phase') or 'unknown'}` — "
            f"{plan.get('next_phase_title') or 'plan details unavailable'} "
            f"({plan.get('next_phase_status') or 'unknown'}).",
            f"- **Engine health:** {health['verdict']} (heartbeat as of "
            f"{health.get('as_of_utc') or 'unknown'}; age "
            f"{health.get('engine_status_age_min') if health.get('engine_status_age_min') is not None else 'unknown'} min; "
            f"last status said connected="
            f"{health.get('engine_connected') if health.get('engine_connected') is not None else 'unknown'}; "
            f"reported open positions {health.get('open_positions') if health.get('open_positions') is not None else 'unknown'}).",
            f"- **Paper state:** balance {_fmt_money(account.get('balance'))}; "
            f"{account.get('closed') if account.get('closed') is not None else 'unknown'} closed; "
            f"position {'open' if account.get('position_open') else 'flat' if account.get('position_open') is False else 'unknown'}; "
            f"updated {account.get('updated_at') or 'unknown'} UTC "
            f"({account.get('age_hours') if account.get('age_hours') is not None else 'unknown'} h ago).",
            f"- **Current-book performance:** {_fmt_stats(book['performance'])}.",
            f"- **Last 20 exits:** {_fmt_stats(book['rolling'].get('last_20'))}.",
            f"- **Last 50 exits:** {_fmt_stats(book['rolling'].get('last_50'))}.",
            f"- **UTC-day performance:** {_fmt_stats(book['utc_day'])}.",
            f"- **Data integrity:** {book['data_integrity']['status']}.",
        ])
        if book["data_integrity"]["issues"]:
            lines.append("- **Integrity notes:** " + "; ".join(book["data_integrity"]["issues"]) + ".")
        if health.get("error"):
            lines.append(f"- **Health note:** {health['error']}.")
        lines.append("")

    lines.extend([
        "## Interpretation boundary",
        "",
        "- A winning window or profit-factor reading is not a validated strategy edge;",
        "  the execution plan's preregistered train/cold-OOS gates remain authoritative.",
        "- This automation does not start sweeps on inspected data and does not",
        "  advance a plan, edit a config, or authorize LIVE. Strategy changes require",
        "  a separately reviewed, preregistered result and explicit approval.",
        "- The engine health is copied from `logs/heartbeat.json`; for a stale or",
        "  unknown book, verify the service on the MT5 host before relying on it.",
        "",
        "---",
        "Generated by `tools/learning_report.py`; source records are listed in the JSON report.",
        "",
    ])
    return "\n".join(lines)


def _json_text(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"


def _atomic_write(path: Path, text: str) -> bool:
    """Atomically replace ``path`` only when its content differs."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def write_report(root: Path, report: dict[str, Any]) -> tuple[bool, bool]:
    """Write the JSON and Markdown views, returning which files changed."""
    root = Path(root).resolve()
    json_changed = _atomic_write(root / REPORT_JSON, _json_text(report))
    markdown_changed = _atomic_write(root / REPORT_MARKDOWN, render_markdown(report))
    return json_changed, markdown_changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=str(ROOT), help="repo root (default: this checkout)")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    parser.add_argument("--write", action="store_true",
                        help=f"refresh {REPORT_JSON.as_posix()} and {REPORT_MARKDOWN.as_posix()}")
    args = parser.parse_args(argv)

    root = Path(args.repo).resolve()
    report = build_report(root)
    if args.write:
        changed_json, changed_md = write_report(root, report)
        print("learning report: " + ("updated" if changed_json or changed_md else "unchanged")
              + f" (health: gold={report['books']['gold']['health']['verdict']}, "
              f"btc={report['books']['btc']['health']['verdict']}; "
              f"report date UTC: {report['report_date_utc']})")
    if args.json:
        print(_json_text(report), end="")
    elif not args.write:
        print(render_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
