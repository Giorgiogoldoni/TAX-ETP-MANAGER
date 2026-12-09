#!/usr/bin/env python3
"""Three-year monthly rotation audit with integer ETF units and no look-ahead."""
import bisect
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "data" / "history.json"
INSTRUMENTS = ROOT / "data" / "instruments.json"
TARGETS = ROOT / "data" / "targets.json"
OUT = ROOT / "data" / "dynamic_rotation.json"
AUDIT_START = "2023-12-07"
MAX_HOLDINGS = 5
COST_BPS = 10

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def price(row):
    x = row.get("adjclose")
    if not isinstance(x, (int, float)) or x <= 0:
        x = row.get("close")
    return float(x) if isinstance(x, (int, float)) and x > 0 else None

def metric(dates, values):
    if len(values) < 2:
        return {}
    rets = [values[i] / values[i-1] - 1 for i in range(1, len(values))]
    mean = sum(rets) / len(rets)
    var = sum((x-mean)**2 for x in rets) / max(1, len(rets)-1)
    vol_d = math.sqrt(max(0, var))
    peak, mdd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    days = max(1, (datetime.fromisoformat(dates[-1]).date()-datetime.fromisoformat(dates[0]).date()).days)
    total = values[-1] / values[0] - 1
    sharpe = mean / vol_d * math.sqrt(252) if vol_d else None
    return {
        "start_date": dates[0], "end_date": dates[-1], "sessions": len(dates),
        "total_return_pct": round(total*100, 3),
        "cagr_pct": round(((values[-1]/values[0])**(365.25/days)-1)*100, 3),
        "annualized_volatility_pct": round(vol_d*math.sqrt(252)*100, 3),
        "max_drawdown_pct": round(mdd*100, 3),
        "sharpe_rf0": round(sharpe, 3) if sharpe is not None else None,
        "final_index": round(values[-1]/values[0]*100, 3)
    }

def build_maps(history):
    prices, returns, date_lists = {}, {}, {}
    for ticker, item in history.get("instruments", {}).items():
        rows = []
        for row in sorted(item.get("prices", []), key=lambda x:x.get("date","")):
            p = price(row)
            if p is not None:
                rows.append((row["date"], p))
        if len(rows) < 2:
            continue
        prices[ticker] = rows
        date_lists[ticker] = [x[0] for x in rows]
        rmap = {}
        for i in range(1, len(rows)):
            rmap[rows[i][0]] = rows[i][1] / rows[i-1][1] - 1
        returns[ticker] = rmap
    return prices, date_lists, returns

def signal(ticker, day, prices, date_lists):
    rows = prices[ticker]
    ds = date_lists[ticker]
    idx = bisect.bisect_right(ds, day) - 1
    if idx < 252:
        return None
    vals = [x[1] for x in rows]
    close = vals[idx]
    ma20 = sum(vals[idx-19:idx+1]) / 20
    ma38 = sum(vals[idx-37:idx+1]) / 38
    ma200 = sum(vals[idx-199:idx+1]) / 200
    roc20 = close / vals[idx-20] - 1
    roc38 = close / vals[idx-38] - 1
    roc63 = close / vals[idx-63] - 1
    roc126 = close / vals[idx-126] - 1
    roc252 = close / vals[idx-252] - 1
    if ma200 <= 0:
        return None
    rets20 = [vals[k]/vals[k-1]-1 for k in range(idx-19, idx+1)]
    mean20 = sum(rets20)/len(rets20)
    vol20 = math.sqrt(sum((x-mean20)**2 for x in rets20)/max(1,len(rets20)-1))*math.sqrt(252)
    peak63 = max(vals[idx-62:idx+1])
    dd63 = close/peak63-1
    momentum = 0.40*roc63 + 0.35*roc126 + 0.25*roc252
    return {
        "close": close, "ma20": ma20, "ma38": ma38, "ma200": ma200,
        "roc20": roc20, "roc38": roc38,
        "roc63": roc63, "roc126": roc126, "roc252": roc252,
        "vol20": vol20, "dd63": dd63, "momentum": momentum
    }

def rank_candidates(day, universe, prices, date_lists, strict=False, filter_mode="base"):
    candidates = []
    for ticker in universe:
        s = signal(ticker, day, prices, date_lists)
        if not s or s["close"] <= s["ma200"] or s["roc38"] <= 0:
            continue
        if filter_mode == "roc20" and s["roc20"] <= 0:
            continue
        if filter_mode == "ma20_38" and (s["close"] <= s["ma20"] or s["close"] <= s["ma38"]):
            continue
        if strict and (s["roc63"] <= 0 or s["vol20"] > 0.40 or s["dd63"] < -0.18):
            continue
        candidates.append({"ticker":ticker, **s})
    return sorted(candidates, key=lambda x:x["momentum"], reverse=True)

def assign_weights(ranked, mode):
    selected = ranked[:MAX_HOLDINGS]
    if mode in ("equal", "roc20", "ma20_38"):
        raw = [20.0] * len(selected)
    elif mode == "momentum_guard":
        raw = [20.0 if x["roc20"] > 0 else 10.0 for x in selected]
    else:
        raw = [30.0,25.0,20.0,15.0,10.0][:len(selected)]
    total = sum(raw)
    scale = min(1.0, 100.0/total) if total else 0.0
    return {x["ticker"]: int(round(w*scale)) for x,w in zip(selected,raw)}

def portfolio_path(dates, returns, weights_by_start, start_date):
    active = {}
    value = 100.0
    out_dates, values = [], []
    turnover = 0.0
    changes = []
    starts = set(weights_by_start)
    for day in dates:
        if day < start_date:
            continue
        if day in starts:
            new = weights_by_start[day]
            turnover += sum(abs(new.get(t,0)-active.get(t,0)) for t in set(new)|set(active))/2
            changes.append({"date":day,"weights":[{"ticker":t,"weight":w} for t,w in sorted(new.items(), key=lambda z:-z[1])]})
            active = new
        daily = sum(w/100.0 * returns.get(t,{}).get(day,0.0) for t,w in active.items())
        value *= (1.0 + daily)
        out_dates.append(day)
        values.append(value)
    return out_dates, values, turnover, changes

def main():
    history, master, targets = read(HISTORY), read(INSTRUMENTS), read(TARGETS)
    prices, date_lists, returns = build_maps(history)
    meta = {x.get("ticker"):x for x in master.get("instruments",[])}
    universe_all = sorted(t for t,x in meta.items() if x.get("leverage") == "unleveraged" and t in prices)
    # Require a full pre-audit warm-up and a genuinely long history; recent listings are excluded.
    universe = [t for t in universe_all if len(prices[t]) >= 1100 and date_lists[t][0] <= "2020-12-31" and date_lists[t][-1] >= AUDIT_START]
    excluded = [{"ticker":t,"reason":"storico inferiore a 1.100 sedute o avvio dopo il periodo di warm-up"} for t in universe_all if t not in universe]
    if len(universe) < 5:
        raise SystemExit("Storico quinquennale insufficiente: meno di cinque strumenti non a leva con almeno 1.100 sedute.")
    benchmark_tickers = {x.get("ticker") for p in targets.get("portfolios",[]) for x in p.get("allocations",[]) if x.get("ticker") and x.get("ticker") in returns}
    calendar_tickers = sorted(set(universe) | benchmark_tickers)
    all_dates = sorted(set().union(*(set(returns[t]) for t in calendar_tickers)))
    month_ends = {}
    for i,day in enumerate(all_dates):
        if day >= "2020-12-01":
            month_ends[day[:7]] = (i,day)
    modes = ("equal", "modulated", "strict", "roc20", "ma20_38", "momentum_guard")
    schedules = {mode:{} for mode in modes}
    rebalance_log = {mode:[] for mode in modes}
    first_audit_idx = bisect.bisect_left(all_dates, AUDIT_START)
    if first_audit_idx == 0 or first_audit_idx >= len(all_dates):
        raise SystemExit("Impossibile inizializzare il portafoglio all'inizio del quinquennio.")
    first_audit_day = all_dates[first_audit_idx]
    initial_signal_day = all_dates[first_audit_idx-1]
    initial_ranked = rank_candidates(initial_signal_day, universe, prices, date_lists, False)
    initial_strict = rank_candidates(initial_signal_day, universe, prices, date_lists, True)
    initial_candidates = {
        "equal": initial_ranked, "modulated": initial_ranked, "strict": initial_strict,
        "roc20": rank_candidates(initial_signal_day, universe, prices, date_lists, filter_mode="roc20"),
        "ma20_38": rank_candidates(initial_signal_day, universe, prices, date_lists, filter_mode="ma20_38"),
        "momentum_guard": initial_ranked
    }
    for mode, candidates in initial_candidates.items():
        weights = assign_weights(candidates, mode)
        schedules[mode][first_audit_day] = weights
        rebalance_log[mode].append({
            "signal_date":initial_signal_day,"effective_date":first_audit_day,
            "holdings":[{"ticker":x["ticker"],"target_weight_pct":weights.get(x["ticker"],0),"momentum_score":round(x["momentum"],5),
                         "roc38_pct":round(x["roc38"]*100,2),"roc63_pct":round(x["roc63"]*100,2),
                         "vol20_pct":round(x["vol20"]*100,2)} for x in candidates[:MAX_HOLDINGS]],
            "cash_weight_pct":round(100-sum(weights.values()),3)
        })
    for _,(idx,day) in sorted(month_ends.items()):
        next_idx = idx+1
        if next_idx >= len(all_dates):
            continue
        next_day = all_dates[next_idx]
        if next_day <= first_audit_day:
            continue
        ranked = rank_candidates(day, universe, prices, date_lists, False)
        strict_ranked = rank_candidates(day, universe, prices, date_lists, True)
        candidates_by_mode = {
            "equal": ranked, "modulated": ranked, "strict": strict_ranked,
            "roc20": rank_candidates(day, universe, prices, date_lists, filter_mode="roc20"),
            "ma20_38": rank_candidates(day, universe, prices, date_lists, filter_mode="ma20_38"),
            "momentum_guard": ranked
        }
        for mode, candidates in candidates_by_mode.items():
            weights = assign_weights(candidates, mode)
            schedules[mode][next_day] = weights
            rebalance_log[mode].append({
                "signal_date":day,"effective_date":next_day,
                "holdings":[{"ticker":x["ticker"],"target_weight_pct":weights.get(x["ticker"],0),"momentum_score":round(x["momentum"],5),
                             "roc38_pct":round(x["roc38"]*100,2),"roc63_pct":round(x["roc63"]*100,2),
                             "vol20_pct":round(x["vol20"]*100,2)} for x in candidates[:MAX_HOLDINGS]],
                "cash_weight_pct":round(100-sum(weights.values()),3)
            })
    # Integer-share execution: target weights are whole percentages and are traded
    # only at monthly effective dates. Positions drift naturally between rebalances.
    REFERENCE_CAPITAL_EUR = 100000.0

    def simulate_integer_portfolio(mode, cost_bps):
        log_by_date = {x["effective_date"]: x for x in rebalance_log[mode]}
        shares = {}
        cash = REFERENCE_CAPITAL_EUR
        previous_prices = {}
        out_dates, values = [], []
        monthly = {}
        turnover_total = 0.0
        rebalance_count = 0
        for day in all_dates:
            if day < AUDIT_START:
                continue
            current_prices = {}
            for ticker in universe:
                rows = prices.get(ticker, [])
                ds = date_lists.get(ticker, [])
                idx = bisect.bisect_right(ds, day) - 1
                if idx >= 0:
                    current_prices[ticker] = rows[idx][1]
            month = day[:7]
            nav_before_move = cash + sum(q * previous_prices.get(t, current_prices.get(t, 0.0)) for t,q in shares.items())
            if month not in monthly:
                monthly[month] = {
                    "month": month,
                    "start_date": previous_day if out_dates else day,
                    "start_value_eur": nav_before_move,
                    "end_date": day,
                    "end_value_eur": nav_before_move,
                    "contributions_eur": defaultdict(float),
                    "held_tickers": set(),
                    "transaction_cost_eur": 0.0
                }
            stats = monthly[month]
            # Mark existing integer units to the latest adjusted close; no daily rebalance.
            for ticker, quantity in shares.items():
                old_price = previous_prices.get(ticker)
                new_price = current_prices.get(ticker, old_price)
                if old_price is not None and new_price is not None:
                    stats["contributions_eur"][ticker] += quantity * (new_price - old_price)
                if quantity:
                    stats["held_tickers"].add(ticker)
            nav_marked = cash + sum(q * current_prices.get(t, previous_prices.get(t, 0.0)) for t,q in shares.items())

            if day in schedules[mode]:
                target_weights = schedules[mode][day]
                desired = {}
                for ticker, weight in target_weights.items():
                    px = current_prices.get(ticker)
                    if px is None or px <= 0:
                        continue
                    desired[ticker] = int(math.floor((nav_marked * weight / 100.0) / px))
                buys = 0.0
                sells = 0.0
                for ticker in set(shares) | set(desired):
                    px = current_prices.get(ticker, previous_prices.get(ticker))
                    if px is None or px <= 0:
                        continue
                    delta = desired.get(ticker, 0) - shares.get(ticker, 0)
                    if delta > 0:
                        buys += delta * px
                    elif delta < 0:
                        sells += (-delta) * px
                one_way_notional = buys if rebalance_count == 0 else (buys + sells) / 2.0
                transaction_cost = one_way_notional * cost_bps / 10000.0
                cash += sells - buys - transaction_cost
                shares = {t:q for t,q in desired.items() if q > 0}
                turnover_total += (one_way_notional / nav_marked * 100.0) if nav_marked > 0 else 0.0
                rebalance_count += 1
                nav_after_trade = cash + sum(q * current_prices.get(t, 0.0) for t,q in shares.items())
                stats["transaction_cost_eur"] += transaction_cost
                log = log_by_date.get(day)
                if log is not None:
                    enriched = []
                    for item in log.get("holdings", []):
                        ticker = item["ticker"]
                        px = current_prices.get(ticker)
                        q = shares.get(ticker, 0)
                        value = q * px if px is not None else 0.0
                        enriched.append({
                            **item,
                            "shares": q,
                            "execution_price_proxy_eur": round(px, 4) if px is not None else None,
                            "actual_weight_pct": round(value / nav_after_trade * 100.0, 2) if nav_after_trade > 0 else 0.0
                        })
                    log["holdings"] = enriched
                    log["cash_weight_pct"] = round(cash / nav_after_trade * 100.0, 2) if nav_after_trade > 0 else 100.0
                    log["cash_eur"] = round(cash, 2)
                    log["portfolio_value_eur"] = round(nav_after_trade, 2)
                    log["transaction_cost_eur"] = round(transaction_cost, 2)
                for ticker,q in shares.items():
                    if q:
                        stats["held_tickers"].add(ticker)
                nav_marked = nav_after_trade

            stats["end_date"] = day
            stats["end_value_eur"] = nav_marked
            out_dates.append(day)
            values.append(nav_marked)
            previous_prices = current_prices
            previous_day = day

        monthly_rows = []
        for month, item in sorted(monthly.items()):
            start_value = item["start_value_eur"] or REFERENCE_CAPITAL_EUR
            contribs = [
                {"ticker": t, "contribution_pct": round(v / start_value * 100.0, 3)}
                for t,v in item["contributions_eur"].items() if abs(v) > 0.005
            ]
            contribs.sort(key=lambda x: abs(x["contribution_pct"]), reverse=True)
            cost_pct = -(item["transaction_cost_eur"] / start_value * 100.0) if start_value else 0.0
            return_pct = ((item["end_value_eur"] / start_value) - 1.0) * 100.0 if start_value else 0.0
            monthly_rows.append({
                "month": month,
                "start_date": item["start_date"],
                "end_date": item["end_date"],
                "return_pct": round(return_pct, 3),
                "start_value_eur": round(start_value, 2),
                "end_value_eur": round(item["end_value_eur"], 2),
                "transaction_cost_pct": round(cost_pct, 3),
                "contributions": contribs,
                "held_tickers": sorted(item["held_tickers"])
            })
        return out_dates, values, turnover_total, rebalance_count, monthly_rows

    variants = []
    variant_series = {}
    labels = {
        "equal":"Rotazione mensile · pesi uguali",
        "modulated":"Rotazione mensile · pesi modulati",
        "strict":"Rotazione modulata · filtro rischio severo",
        "roc20":"SPERIMENTALE · filtro ROC20 positivo",
        "ma20_38":"SPERIMENTALE · prezzo sopra MA20 e MA38",
        "momentum_guard":"SPERIMENTALE · dimezza peso con ROC20 negativo"
    }
    for mode,label in labels.items():
        ds, gross_values, turnover, count, _ = simulate_integer_portfolio(mode, 0)
        nds, net_values, net_turnover, _, monthly_rows = simulate_integer_portfolio(mode, COST_BPS)
        if len(gross_values) < 2 or len(net_values) != len(gross_values):
            continue
        variants.append({
            "id": mode,
            "name": label,
            "metrics": metric(ds, gross_values),
            "net_metrics": metric(nds, [REFERENCE_CAPITAL_EUR] + net_values[1:]),
            "turnover_total_pct": round(turnover, 2),
            "rebalance_count": count,
            "average_monthly_turnover_pct": round(turnover / max(1, count), 2),
            "estimated_cost_bps_per_turnover": COST_BPS,
            "monthly_audit": monthly_rows,
            "rebalance_log": rebalance_log[mode],
            "series": [round(x / gross_values[0] * 100, 5) for x in gross_values],
            "net_series": [round(x / REFERENCE_CAPITAL_EUR * 100, 5) for x in net_values]
        })
        variant_series[mode] = {"dates": ds, "values": gross_values}
    # Static model portfolios are true buy-and-hold: integer units bought once,
    # then held without daily reweighting. Residual capital remains in cash.
    benchmarks=[]
    for p in targets.get("portfolios",[]):
        alloc=[x for x in p.get("allocations",[]) if x.get("ticker") and float(x.get("weight",0))>0]
        missing=[x["ticker"] for x in alloc if x["ticker"] not in prices or not date_lists.get(x["ticker"]) or date_lists[x["ticker"]][0] > AUDIT_START]
        if missing:
            benchmarks.append({"id":p.get("id"),"name":p.get("short_name") or p.get("name"),"status":"incomplete","missing_or_late_tickers":missing})
            continue
        cash_weight=sum(float(x.get("weight",0)) for x in p.get("allocations",[]) if not x.get("ticker"))
        total=cash_weight+sum(float(x.get("weight",0)) for x in alloc)
        if abs(total-100)>0.02:
            benchmarks.append({"id":p.get("id"),"name":p.get("short_name") or p.get("name"),"status":"invalid_weights","weight_total":round(total,3)})
            continue
        shares={}
        cash=REFERENCE_CAPITAL_EUR
        initial_holdings=[]
        for item in alloc:
            ticker=item["ticker"]
            idx=bisect.bisect_right(date_lists[ticker],AUDIT_START)-1
            if idx<0:
                continue
            px=prices[ticker][idx][1]
            quantity=int(math.floor((REFERENCE_CAPITAL_EUR*float(item["weight"])/100.0)/px))
            shares[ticker]=quantity
            cash-=quantity*px
            initial_holdings.append({"ticker":ticker,"target_weight_pct":float(item["weight"]),"shares":quantity,"execution_price_proxy_eur":round(px,4)})
        values=[]
        ds=[d for d in all_dates if d>=AUDIT_START]
        for day in ds:
            value=cash
            for ticker,quantity in shares.items():
                idx=bisect.bisect_right(date_lists[ticker],day)-1
                if idx>=0:
                    value+=quantity*prices[ticker][idx][1]
            values.append(value)
        if len(values)>1:
            benchmarks.append({
                "id":p.get("id"),
                "name":p.get("short_name") or p.get("name"),
                "status":"ok",
                "metrics":metric(ds,values),
                "series":[round(x/values[0]*100,5) for x in values],
                "reference_capital_eur":REFERENCE_CAPITAL_EUR,
                "cash_eur":round(cash,2),
                "initial_holdings":initial_holdings
            })
    # Broad global-equity reference benchmark: SWDA.MI (iShares Core MSCI World UCITS ETF).
    # Fund launched in 2009; local EUR price history is available from 2020.
    # Kept outside the rotation universe: it is a passive buy-and-hold yardstick.
    global_ticker = "SWDA"
    if global_ticker in prices and date_lists.get(global_ticker):
        first_idx = bisect.bisect_right(date_lists[global_ticker], AUDIT_START) - 1
        if first_idx >= 0:
            first_day = date_lists[global_ticker][first_idx]
            first_price = prices[global_ticker][first_idx][1]
            quantity = int(math.floor(REFERENCE_CAPITAL_EUR / first_price))
            cash = REFERENCE_CAPITAL_EUR - quantity * first_price
            ds = [d for d in all_dates if d >= first_day]
            values = []
            for day in ds:
                idx = bisect.bisect_right(date_lists[global_ticker], day) - 1
                px = prices[global_ticker][idx][1] if idx >= 0 else first_price
                values.append(cash + quantity * px)
            if len(values) > 1:
                benchmarks.append({
                    "id": "global-equity-swda",
                    "name": "Azionario globale · iShares Core MSCI World (SWDA)",
                    "ticker": global_ticker,
                    "isin": "IE00B4L5Y983",
                    "index": "MSCI World (mercati sviluppati)",
                    "status": "ok",
                    "start_date": first_day,
                    "metrics": metric(ds, values),
                    "series": [round(x / values[0] * 100, 5) for x in values],
                    "reference_capital_eur": REFERENCE_CAPITAL_EUR,
                    "cash_eur": round(cash, 2),
                    "initial_holdings": [{"ticker": global_ticker, "shares": quantity,
                        "execution_price_proxy_eur": round(first_price, 4)}],
                    "method": "buy-and-hold; quote intere; liquidità residua; nessun ribilanciamento"
                })
        valid_variants=[{"id":x["id"],"name":x["name"],"metrics":x["metrics"],"net_metrics":x["net_metrics"],"series":x["series"]} for x in variants]
    # Hybrid core-satellite portfolios: permanent SWDA core plus the existing
    # strict monthly rotation sleeve. Target weights are rounded to whole
    # percentage points with largest-remainder allocation; execution uses
    # integer ETF units and the same 10 bps one-way turnover cost assumption.
    hybrid_variants=[]
    if "SWDA" in prices and date_lists.get("SWDA"):
        for core_pct in (70,50,30):
            def simulate_hybrid(cost_bps):
                shares={}
                cash=REFERENCE_CAPITAL_EUR
                previous_prices={}
                out_dates=[]
                values=[]
                turnover_total=0.0
                rebalance_count=0
                hybrid_log=[]
                for day in all_dates:
                    if day < AUDIT_START:
                        continue
                    current_prices={}
                    for ticker in set(universe)|{"SWDA"}:
                        rows=prices.get(ticker,[])
                        ds=date_lists.get(ticker,[])
                        idx=bisect.bisect_right(ds,day)-1
                        if idx>=0:
                            current_prices[ticker]=rows[idx][1]
                    nav_marked=cash+sum(q*current_prices.get(t,previous_prices.get(t,0.0)) for t,q in shares.items())
                    if day in schedules["strict"]:
                        satellite=schedules["strict"][day]
                        raw={t:(100-core_pct)*w/100.0 for t,w in satellite.items()}
                        rounded={t:int(math.floor(w)) for t,w in raw.items()}
                        target_total=int(round(sum(raw.values())))
                        remainder=max(0,target_total-sum(rounded.values()))
                        for ticker,_ in sorted(raw.items(),key=lambda z:(z[1]-math.floor(z[1]),z[0]),reverse=True)[:remainder]:
                            rounded[ticker]+=1
                        target_weights={"SWDA":core_pct,**rounded}
                        desired={}
                        for ticker,weight in target_weights.items():
                            px=current_prices.get(ticker)
                            if px is not None and px>0 and weight>0:
                                desired[ticker]=int(math.floor((nav_marked*weight/100.0)/px))
                        buys=sells=0.0
                        for ticker in set(shares)|set(desired):
                            px=current_prices.get(ticker,previous_prices.get(ticker))
                            if px is None or px<=0:
                                continue
                            delta=desired.get(ticker,0)-shares.get(ticker,0)
                            if delta>0: buys+=delta*px
                            elif delta<0: sells+=(-delta)*px
                        one_way=buys if rebalance_count==0 else (buys+sells)/2.0
                        fee=one_way*cost_bps/10000.0
                        cash+=sells-buys-fee
                        shares={t:q for t,q in desired.items() if q>0}
                        turnover_total+=(one_way/nav_marked*100.0) if nav_marked>0 else 0.0
                        rebalance_count+=1
                        nav_after=cash+sum(q*current_prices.get(t,0.0) for t,q in shares.items())
                        hybrid_log.append({
                            "effective_date":day,
                            "holdings":[{"ticker":t,"weight_pct":target_weights.get(t,0),"shares":q,
                                "price_eur":round(current_prices.get(t,0.0),4),
                                "actual_weight_pct":round(q*current_prices.get(t,0.0)/nav_after*100.0,2) if nav_after>0 else 0.0}
                                for t,q in sorted(shares.items())],
                            "cash_eur":round(cash,2),
                            "cash_weight_pct":round(cash/nav_after*100.0,2) if nav_after>0 else 100.0,
                            "transaction_cost_eur":round(fee,2),
                            "portfolio_value_eur":round(nav_after,2)
                        })
                        nav_marked=nav_after
                    out_dates.append(day)
                    values.append(nav_marked)
                    previous_prices=current_prices
                return out_dates,values,turnover_total,rebalance_count,hybrid_log
            ds,gross_values,turnover,count,hybrid_log=simulate_hybrid(0)
            nds,net_values,_,_,_=simulate_hybrid(COST_BPS)
            if len(gross_values)>1 and len(net_values)==len(gross_values):
                hybrid_variants.append({
                    "id":"hybrid-"+str(core_pct)+"-"+str(100-core_pct),
                    "name":"Core SWDA "+str(core_pct)+"% + rotazione tattica "+str(100-core_pct)+"%",
                    "core_weight_pct":core_pct,
                    "satellite_weight_pct":100-core_pct,
                    "metrics":metric(ds,gross_values),
                    "net_metrics":metric(nds,[REFERENCE_CAPITAL_EUR]+net_values[1:]),
                    "turnover_total_pct":round(turnover,2),
                    "rebalance_count":count,
                    "estimated_cost_bps_per_turnover":COST_BPS,
                    "rebalance_log":hybrid_log,
                    "series":[round(x/gross_values[0]*100,5) for x in gross_values],
                    "net_series":[round(x/REFERENCE_CAPITAL_EUR*100,5) for x in net_values]
                })
    comparison={"dates":[d for d in all_dates if d>=AUDIT_START],"series":[]}
    for b in benchmarks:
        if b.get("status")=="ok":
            comparison["series"].append({"id":b["id"],"name":b["name"],"type":"buy_and_hold","values":b["series"],"metrics":b["metrics"]})
    for x in valid_variants:
        comparison["series"].append({"id":x["id"],"name":x["name"],"type":"dynamic","values":x["series"],"metrics":x["metrics"]})
    for x in hybrid_variants:
        comparison["series"].append({"id":x["id"],"name":x["name"],"type":"hybrid","values":x["series"],"metrics":x["metrics"]})
    payload={
        "schema_version":1,"generated_at":datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "history_period_start":history.get("period_start"),"history_latest_date":history.get("latest_date"),
        "audit_start_requested":AUDIT_START,"audit_start_actual":comparison["dates"][0] if comparison["dates"] else None,
        "universe":{"eligible_count":len(universe),"eligible_tickers":universe,"excluded":excluded,"rule":"solo strumenti classificati unleveraged; almeno 1.100 sedute e storico dal periodo di warm-up"},
        "methodology":{"rebalance":"mensile; segnale calcolato alla chiusura del mese e applicato dalla seduta successiva","lookahead":"nessuno: indicatori usano solo prezzi disponibili alla data del segnale","momentum":"ROC63 40% + ROC126 35% + ROC252 25%; ranking relativo","base_filter":"prezzo sopra MA200 e ROC38 positivo","equal_variant":"massimo 5 strumenti al 20% ciascuno; residuo in liquidità; pesi in percentuali intere","modulated_variant":"pesi lordi 30/25/20/15/10 sui primi cinque; residuo in liquidità se meno di cinque; pesi in percentuali intere","strict_variant":"filtro base più ROC63 positivo, volatilità 20 sedute <=40% e drawdown dal massimo 63 sedute non inferiore a -18%","price_basis":"adjusted close se disponibile, altrimenti close","missing_data":"nessuna interpolazione o riempimento prezzi; rendimento strumento calcolato solo tra sue osservazioni consecutive; giorni di chiusura mercato non generano rendimento per quello strumento","cash_return_pct":0,"integer_shares":True,"whole_percentage_weights":True,"reference_capital_eur":100000,"execution":"capitale di riferimento EUR 100.000; acquisto di sole quote intere (arrotondamento sempre per difetto); prezzi adjusted close usati come proxy esecutiva e di valorizzazione; liquidità residua non investita; pesi obiettivo in percentuali intere; ribilanciamento solo alla seduta mensile prevista; pesi effettivi liberi di derivare tra i ribilanciamenti","benchmark_execution":"portafogli statici acquistati una sola volta con quote intere e poi mantenuti; nessun ribilanciamento quotidiano o mensile",
        "costs":"metriche lorde; sensitività netta con costo ipotetico di 10 bps sul turnover one-way; commissioni, spread e imposte reali esclusi","taxes":"escluse","universe_excludes_leveraged":True},
        "variants":variants,"hybrid_variants":hybrid_variants,"benchmarks":benchmarks,"comparison":comparison,
        "notes":["Backtest simulato, non rendimento di un conto reale.","I portafogli statici sono benchmark buy-and-hold con quote intere; SWDA è il benchmark azionario globale passivo (MSCI World, sviluppati) e le varianti dinamiche sono ribilanciate solo mensilmente.","Se uno strumento benchmark non dispone di almeno la storia richiesta, il relativo benchmark è marcato incompleto e non viene ricostruito."]
    }
    OUT.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("DYNAMIC ROTATION: universo "+str(len(universe))+" strumenti; audit "+str(payload["audit_start_actual"])+" — "+str(history.get("latest_date")))
    for x in variants:
        m=x["metrics"]; n=x["net_metrics"]
        print(f"{x['name']}: {m['total_return_pct']:+.2f}% CAGR {m['cagr_pct']:+.2f}% MDD {m['max_drawdown_pct']:.2f}% | netto 10bps {n['total_return_pct']:+.2f}%")
    for x in benchmarks:
        print("BENCHMARK "+x["name"]+": "+(x.get("status") if x.get("status")!="ok" else f"{x['metrics']['total_return_pct']:+.2f}%"))

if __name__=="__main__":
    main()
