#!/usr/bin/env python3
"""Build comparable model-portfolio performance and track target allocation changes.

Method: buy-and-hold from the first common available close, no rebalancing.
Use adjusted close when supplied by Yahoo Finance, otherwise close. Cash earns 0%.
No missing prices are interpolated; each portfolio uses common observations.
"""
import calendar
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "data" / "history.json"
TARGETS = ROOT / "data" / "targets.json"
PERFORMANCE = ROOT / "data" / "portfolio_performance.json"
TARGET_CHANGES = ROOT / "data" / "target_changes.json"


def read_json(path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def price_value(row):
    value = row.get("adjclose")
    if value is None or not isinstance(value, (int, float)) or value <= 0:
        value = row.get("close")
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def allocation_signature(targets):
    normalized = []
    for portfolio in targets.get("portfolios", []):
        rows = []
        for item in portfolio.get("allocations", []):
            rows.append({
                "ticker": item.get("ticker") or "CASH",
                "name": item.get("name") or item.get("ticker") or "Liquidità",
                "type": item.get("type") or "",
                "weight": round(float(item.get("weight", 0)), 6),
            })
        normalized.append({
            "id": portfolio.get("id"),
            "name": portfolio.get("name"),
            "allocations": sorted(rows, key=lambda x: (x["ticker"], x["name"])),
        })
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), normalized


def track_target_changes(targets):
    state = read_json(TARGET_CHANGES, {
        "schema_version": 1,
        "baseline": None,
        "last_snapshot": None,
        "changes": [],
    })
    signature, normalized = allocation_signature(targets)
    previous = state.get("last_snapshot")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    current = {
        "signature": signature,
        "targets_as_of": targets.get("as_of"),
        "captured_at": now,
        "portfolios": normalized,
    }

    if previous is None:
        state["baseline"] = current
        state["last_snapshot"] = current
        state["note"] = "Baseline iniziale: le variazioni sono tracciate da questa versione in avanti."
        print("TARGET TRACKING: baseline iniziale registrata.")
    elif previous.get("signature") != signature:
        old_by_id = {p.get("id"): p for p in previous.get("portfolios", [])}
        new_by_id = {p.get("id"): p for p in normalized}
        changes = []
        for pid in sorted(set(old_by_id) | set(new_by_id)):
            old = old_by_id.get(pid)
            new = new_by_id.get(pid)
            if old is None:
                changes.append({"portfolio_id": pid, "portfolio": new.get("name"), "kind": "portfolio_added"})
                continue
            if new is None:
                changes.append({"portfolio_id": pid, "portfolio": old.get("name"), "kind": "portfolio_removed"})
                continue
            old_alloc = {x["ticker"]: x for x in old.get("allocations", [])}
            new_alloc = {x["ticker"]: x for x in new.get("allocations", [])}
            added = [new_alloc[k] for k in sorted(set(new_alloc) - set(old_alloc))]
            removed = [old_alloc[k] for k in sorted(set(old_alloc) - set(new_alloc))]
            changed = []
            for ticker in sorted(set(old_alloc) & set(new_alloc)):
                before, after = old_alloc[ticker], new_alloc[ticker]
                if before.get("weight") != after.get("weight"):
                    changed.append({
                        "ticker": ticker,
                        "old_weight": before.get("weight"),
                        "new_weight": after.get("weight"),
                        "delta_pp": round(after.get("weight", 0) - before.get("weight", 0), 6),
                    })
            if added or removed or changed:
                changes.append({
                    "portfolio_id": pid,
                    "portfolio": new.get("name"),
                    "kind": "allocation_changed",
                    "added": added,
                    "removed": removed,
                    "weight_changes": changed,
                })
        event = {
            "detected_at": now,
            "old_targets_as_of": previous.get("targets_as_of"),
            "new_targets_as_of": targets.get("as_of"),
            "old_signature": previous.get("signature"),
            "new_signature": signature,
            "changes": changes,
        }
        state.setdefault("changes", []).append(event)
        state["last_snapshot"] = current
        print("TARGET TRACKING: variazione allocazioni registrata.")
    else:
        # Keep the original capture time so routine runs do not create noisy commits.
        print("TARGET TRACKING: nessuna variazione dei pesi.")
    TARGET_CHANGES.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


def portfolio_series(portfolio, instruments):
    allocations = [x for x in portfolio.get("allocations", []) if float(x.get("weight", 0)) > 0]
    cash_weight = sum(float(x.get("weight", 0)) for x in allocations if not x.get("ticker"))
    assets = [x for x in allocations if x.get("ticker")]
    missing = [x.get("ticker") for x in assets if x.get("ticker") not in instruments]
    if missing:
        return None, {"status": "incomplete", "missing_tickers": missing}

    maps = []
    fields = {}
    for asset in assets:
        ticker = asset["ticker"]
        rows = instruments[ticker].get("prices", [])
        values = {}
        selected_field = "adjclose"
        for row in rows:
            value = price_value(row)
            if value is not None:
                values[row["date"]] = value
                if row.get("adjclose") is None:
                    selected_field = "close"
        maps.append(values)
        fields[ticker] = selected_field

    if not maps:
        return None, {"status": "incomplete", "reason": "no priced assets"}
    dates = sorted(set.intersection(*(set(m.keys()) for m in maps)))
    if len(dates) < 2:
        return None, {"status": "incomplete", "reason": "fewer than two common dates"}

    weights_total = cash_weight + sum(float(x.get("weight", 0)) for x in assets)
    if abs(weights_total - 100.0) > 0.02:
        return None, {
            "status": "invalid_weights",
            "weight_total": round(weights_total, 6),
            "reason": "allocation weights must sum to 100%",
        }

    series = []
    for asset, price_map in zip(assets, maps):
        base = price_map[dates[0]]
        values = [price_map[d] / base for d in dates]
        series.append({
            "ticker": asset["ticker"],
            "name": asset.get("name") or asset["ticker"],
            "weight": float(asset["weight"]),
            "price_field": fields[asset["ticker"]],
            "values": values,
            "return_pct": (values[-1] - 1) * 100,
            "contribution_pp": float(asset["weight"]) * (values[-1] - 1),
        })

    values = [
        cash_weight / 100.0 + sum(x["weight"] / 100.0 * x["values"][i] for x in series)
        for i in range(len(dates))
    ]
    return {
        "dates": dates,
        "values": values,
        "assets": series,
        "cash_weight": cash_weight,
        "weight_total": weights_total,
    }, {"status": "ok"}


def metrics(dates, values):
    daily = [values[i] / values[i - 1] - 1 for i in range(1, len(values))]
    mean = sum(daily) / len(daily) if daily else 0.0
    variance = sum((x - mean) ** 2 for x in daily) / (len(daily) - 1) if len(daily) > 1 else 0.0
    daily_vol = math.sqrt(max(0.0, variance))
    peak = values[0]
    drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1)
    elapsed = (datetime.fromisoformat(dates[-1]).date() - datetime.fromisoformat(dates[0]).date()).days
    total = values[-1] / values[0] - 1
    cagr = (values[-1] / values[0]) ** (365.25 / elapsed) - 1 if elapsed > 0 else 0.0
    vol = daily_vol * math.sqrt(252)
    sharpe = mean / daily_vol * math.sqrt(252) if daily_vol > 0 else None
    return {
        "start_date": dates[0],
        "end_date": dates[-1],
        "sessions": len(dates),
        "total_return_pct": round(total * 100, 4),
        "cagr_pct": round(cagr * 100, 4),
        "annualized_volatility_pct": round(vol * 100, 4),
        "max_drawdown_pct": round(drawdown * 100, 4),
        "sharpe_rf0": round(sharpe, 4) if sharpe is not None else None,
        "final_index": round(values[-1] / values[0] * 100, 4),
    }


def main():
    history = read_json(HISTORY, {})
    targets = read_json(TARGETS, {})
    instruments = history.get("instruments", {})
    if not instruments or not targets.get("portfolios"):
        raise SystemExit("Missing history instruments or model portfolios.")

    target_state = track_target_changes(targets)
    output_portfolios = []
    valid_series = {}
    for portfolio in targets["portfolios"]:
        series, status = portfolio_series(portfolio, instruments)
        item = {
            "id": portfolio.get("id"),
            "name": portfolio.get("name"),
            "short_name": portfolio.get("short_name"),
            "targets_as_of": targets.get("as_of"),
            "status": status["status"],
        }
        if series is None:
            item["quality"] = status
        else:
            item.update(metrics(series["dates"], series["values"]))
            item["cash_weight"] = round(series["cash_weight"], 4)
            item["components"] = [{
                "ticker": x["ticker"],
                "name": x["name"],
                "weight": round(x["weight"], 4),
                "price_field": x["price_field"],
                "return_pct": round(x["return_pct"], 4),
                "contribution_pp": round(x["contribution_pp"], 4),
            } for x in series["assets"]]
            valid_series[portfolio["id"]] = (portfolio, series)
        output_portfolios.append(item)

    # Strictly common calendar for the cross-portfolio chart: no forward-fill.
    maps_by_ticker = {}
    for portfolio, _ in valid_series.values():
        for asset in portfolio.get("allocations", []):
            ticker = asset.get("ticker")
            if ticker and ticker not in maps_by_ticker:
                values = {}
                for row in instruments[ticker].get("prices", []):
                    value = price_value(row)
                    if value is not None:
                        values[row["date"]] = value
                maps_by_ticker[ticker] = values
    comparison = {"dates": [], "series": []}
    if maps_by_ticker and len(valid_series) == len(targets["portfolios"]):
        common_dates = sorted(set.intersection(*(set(m.keys()) for m in maps_by_ticker.values())))
        if len(common_dates) >= 2:
            for portfolio, _ in valid_series.values():
                assets = [x for x in portfolio.get("allocations", []) if x.get("ticker")]
                cash = sum(float(x.get("weight", 0)) for x in portfolio.get("allocations", []) if not x.get("ticker"))
                value_path = [cash / 100.0 for _ in common_dates]
                for asset in assets:
                    price_map = maps_by_ticker[asset["ticker"]]
                    base = price_map[common_dates[0]]
                    for i, day in enumerate(common_dates):
                        value_path[i] += float(asset["weight"]) / 100.0 * price_map[day] / base
                comparison["series"].append({
                    "id": portfolio.get("id"),
                    "name": portfolio.get("short_name") or portfolio.get("name"),
                    "values": [round(x / value_path[0] * 100, 6) for x in value_path],
                    "metrics": metrics(common_dates, value_path),
                })
            comparison["dates"] = common_dates

    monthly_comparison = {"periods": [], "series": []}
    if comparison.get("dates") and comparison.get("series"):
        month_indices = {}
        for i, day in enumerate(comparison["dates"]):
            month_indices.setdefault(day[:7], []).append(i)
        month_keys = sorted(month_indices)
        monthly_comparison["periods"] = [{
            "month": key,
            "end_date": comparison["dates"][month_indices[key][-1]],
            "partial_start": pos == 0,
            "partial_end": (
                pos == len(month_keys) - 1
                and int(comparison["dates"][month_indices[key][-1]][8:10])
                < calendar.monthrange(int(key[:4]), int(key[5:7]))[1]
            ),
        } for pos, key in enumerate(month_keys)]
        for item in comparison["series"]:
            month_values = []
            previous_value = item["values"][0]
            for key in month_keys:
                month_end_value = item["values"][month_indices[key][-1]]
                month_values.append(round((month_end_value / previous_value - 1) * 100, 4))
                previous_value = month_end_value
            monthly_comparison["series"].append({
                "id": item["id"],
                "name": item["name"],
                "returns_pct": month_values,
            })

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_history_fetched_at": history.get("fetched_at"),
        "source_history_latest_date": history.get("latest_date"),
        "source": history.get("source"),
        "methodology": {
            "portfolio_model": "buy_and_hold_initial_weights_no_rebalancing",
            "price_basis": "adjusted_close_when_available_otherwise_close",
            "cash_return_pct": 0,
            "currency": "EUR",
            "missing_data": "common_dates_only_no_interpolation_or_forward_fill",
            "costs_taxes": "excluded",
            "interpretation": "simulation_of_model_allocations_not_actual_account_performance",
        },
        "targets_as_of": targets.get("as_of"),
        "target_change_count": len(target_state.get("changes", [])),
        "portfolios": output_portfolios,
        "comparison": comparison,
        "monthly_comparison": monthly_comparison,
    }
    PERFORMANCE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PORTFOLIO PERFORMANCE: " + str(len(output_portfolios)) + " model portfolios processed.")
    for item in output_portfolios:
        if item["status"] == "ok":
            print(f"{item['name']}: {item['total_return_pct']:+.2f}% | "
                  f"CAGR {item['cagr_pct']:+.2f}% | MDD {item['max_drawdown_pct']:.2f}% "
                  f"({item['start_date']} — {item['end_date']})")
        else:
            print(f"{item['name']}: {item['status']} {item.get('quality')}")


if __name__ == "__main__":
    main()
