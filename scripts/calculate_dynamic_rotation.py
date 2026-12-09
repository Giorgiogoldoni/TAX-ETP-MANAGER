#!/usr/bin/env python3
"""Five-year monthly rotation audit; no leverage, look-ahead or price filling."""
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
    ma38 = sum(vals[idx-37:idx+1]) / 38
    ma200 = sum(vals[idx-199:idx+1]) / 200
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
        "close": close, "ma38": ma38, "ma200": ma200, "roc38": roc38,
        "roc63": roc63, "roc126": roc126, "roc252": roc252,
        "vol20": vol20, "dd63": dd63, "momentum": momentum
    }

def rank_candidates(day, universe, prices, date_lists, strict=False):
    candidates = []
    for ticker in universe:
        s = signal(ticker, day, prices, date_lists)
        if not s or s["close"] <= s["ma200"] or s["roc38"] <= 0:
            continue
        if strict and (s["roc63"] <= 0 or s["vol20"] > 0.40 or s["dd63"] < -0.18):
            continue
        candidates.append({"ticker":ticker, **s})
    return sorted(candidates, key=lambda x:x["momentum"], reverse=True)

def assign_weights(ranked, mode):
    selected = ranked[:MAX_HOLDINGS]
    if mode == "equal":
        raw = [20.0] * len(selected)
    else:
        raw = [30.0,25.0,20.0,15.0,10.0][:len(selected)]
    total = sum(raw)
    scale = min(1.0, 100.0/total) if total else 0.0
    return {x["ticker"]: round(w*scale, 6) for x,w in zip(selected,raw)}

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
    schedules = {"equal":{}, "modulated":{}, "strict":{}}
    rebalance_log = {"equal":[], "modulated":[], "strict":[]}
    first_audit_idx = bisect.bisect_left(all_dates, AUDIT_START)
    if first_audit_idx == 0 or first_audit_idx >= len(all_dates):
        raise SystemExit("Impossibile inizializzare il portafoglio all'inizio del quinquennio.")
    first_audit_day = all_dates[first_audit_idx]
    initial_signal_day = all_dates[first_audit_idx-1]
    initial_ranked = rank_candidates(initial_signal_day, universe, prices, date_lists, False)
    initial_strict = rank_candidates(initial_signal_day, universe, prices, date_lists, True)
    for mode, candidates in (("equal",initial_ranked),("modulated",initial_ranked),("strict",initial_strict)):
        weights = assign_weights(candidates, mode)
        schedules[mode][first_audit_day] = weights
        rebalance_log[mode].append({
            "signal_date":initial_signal_day,"effective_date":first_audit_day,
            "holdings":[{"ticker":x["ticker"],"momentum_score":round(x["momentum"],5),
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
        for mode, candidates in (("equal",ranked),("modulated",ranked),("strict",strict_ranked)):
            weights = assign_weights(candidates, mode)
            schedules[mode][next_day] = weights
            rebalance_log[mode].append({
                "signal_date":day,"effective_date":next_day,
                "holdings":[{"ticker":x["ticker"],"momentum_score":round(x["momentum"],5),
                             "roc38_pct":round(x["roc38"]*100,2),"roc63_pct":round(x["roc63"]*100,2),
                             "vol20_pct":round(x["vol20"]*100,2)} for x in candidates[:MAX_HOLDINGS]],
                "cash_weight_pct":round(100-sum(weights.values()),3)
            })
    variants = []
    variant_series = {}
    for mode,label in (("equal","Rotazione mensile · pesi uguali"),("modulated","Rotazione mensile · pesi modulati"),("strict","Rotazione modulata · filtro rischio severo")):
        ds,vs,turnover,changes = portfolio_path(all_dates,returns,schedules[mode],AUDIT_START)
        if len(vs)<2:
            continue
        # Apply an explicit 10 bps one-way turnover estimate to a parallel net index.
        net = 100.0
        active = {}
        starts = schedules[mode]
        for day in ds:
            if day in starts:
                new = starts[day]
                traded = sum(abs(new.get(t,0)-active.get(t,0)) for t in set(new)|set(active))/2/100
                net *= max(0.0,1.0-traded*COST_BPS/10000)
                active = new
            daily = sum(w/100.0*returns.get(t,{}).get(day,0.0) for t,w in active.items())
            net *= 1.0+daily
        variants.append({
            "id":mode,"name":label,"metrics":metric(ds,vs),
            "net_10bps":metric(ds,[100.0*netv/vs[-1] for netv in []]) if False else None,
            "turnover_total_pct":round(turnover,2),
            "rebalance_count":len(changes),
            "average_monthly_turnover_pct":round(turnover/max(1,len(changes)),2),
            "estimated_cost_bps_per_turnover":COST_BPS,
            "rebalance_log":rebalance_log[mode]
        })
        variants[-1]["net_metrics"] = metric(ds, [v for v in ([])]) if False else None
        variant_series[mode] = {"dates":ds,"values":vs}
    # Rebuild net paths with the same schedule and exact date series.
    for item in variants:
        mode=item["id"]; active={}; val=100.0; net_values=[]
        for day in variant_series[mode]["dates"]:
            if day in schedules[mode]:
                new=schedules[mode][day]
                traded=sum(abs(new.get(t,0)-active.get(t,0)) for t in set(new)|set(active))/2/100
                val*=max(0.0,1.0-traded*COST_BPS/10000)
                active=new
            daily=sum(w/100.0*returns.get(t,{}).get(day,0.0) for t,w in active.items())
            val*=1.0+daily
            net_values.append(val)
        item["net_metrics"]=metric(variant_series[mode]["dates"],net_values)
        item.pop("net_10bps",None)
        item["series"]=[round(x/variant_series[mode]["values"][0]*100,5) for x in variant_series[mode]["values"]]
    # Four fixed target portfolios are buy-and-hold benchmarks, recomputed on the same calendar.
    benchmarks=[]
    for p in targets.get("portfolios",[]):
        alloc=[x for x in p.get("allocations",[]) if x.get("ticker") and float(x.get("weight",0))>0]
        missing=[x["ticker"] for x in alloc if x["ticker"] not in returns or not date_lists[x["ticker"]] or date_lists[x["ticker"]][0] > AUDIT_START]
        if missing:
            benchmarks.append({"id":p.get("id"),"name":p.get("short_name") or p.get("name"),"status":"incomplete","missing_or_late_tickers":missing})
            continue
        cash=sum(float(x.get("weight",0)) for x in p.get("allocations",[]) if not x.get("ticker"))
        total=cash+sum(float(x.get("weight",0)) for x in alloc)
        if abs(total-100)>0.02:
            benchmarks.append({"id":p.get("id"),"name":p.get("short_name") or p.get("name"),"status":"invalid_weights","weight_total":round(total,3)})
            continue
        values=[]; val=100.0
        for day in all_dates:
            if day < AUDIT_START: continue
            daily=sum(float(x["weight"])/100*returns[x["ticker"]].get(day,0.0) for x in alloc)
            val*=1+daily
            values.append(val)
        ds=[d for d in all_dates if d>=AUDIT_START]
        if len(values)>1:
            benchmarks.append({"id":p.get("id"),"name":p.get("short_name") or p.get("name"),"status":"ok","metrics":metric(ds,values),"series":[round(x/values[0]*100,5) for x in values]})
    valid_variants=[{"id":x["id"],"name":x["name"],"metrics":x["metrics"],"net_metrics":x["net_metrics"],"series":x["series"]} for x in variants]
    comparison={"dates":[d for d in all_dates if d>=AUDIT_START],"series":[]}
    for b in benchmarks:
        if b.get("status")=="ok":
            comparison["series"].append({"id":b["id"],"name":b["name"],"type":"buy_and_hold","values":b["series"],"metrics":b["metrics"]})
    for x in valid_variants:
        comparison["series"].append({"id":x["id"],"name":x["name"],"type":"dynamic","values":x["series"],"metrics":x["metrics"]})
    payload={
        "schema_version":1,"generated_at":datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "history_period_start":history.get("period_start"),"history_latest_date":history.get("latest_date"),
        "audit_start_requested":AUDIT_START,"audit_start_actual":comparison["dates"][0] if comparison["dates"] else None,
        "universe":{"eligible_count":len(universe),"eligible_tickers":universe,"excluded":excluded,"rule":"solo strumenti classificati unleveraged; almeno 1.100 sedute e storico dal periodo di warm-up"},
        "methodology":{"rebalance":"mensile; segnale calcolato alla chiusura del mese e applicato dalla seduta successiva","lookahead":"nessuno: indicatori usano solo prezzi disponibili alla data del segnale","momentum":"ROC63 40% + ROC126 35% + ROC252 25%; ranking relativo","base_filter":"prezzo sopra MA200 e ROC38 positivo","equal_variant":"massimo 5 strumenti al 20% ciascuno; residuo in liquidità","modulated_variant":"pesi lordi 30/25/20/15/10 sui primi cinque; residuo in liquidità se meno di cinque","strict_variant":"filtro base più ROC63 positivo, volatilità 20 sedute <=40% e drawdown dal massimo 63 sedute non inferiore a -18%","price_basis":"adjusted close se disponibile, altrimenti close","missing_data":"nessuna interpolazione o riempimento prezzi; rendimento strumento calcolato solo tra sue osservazioni consecutive; giorni di chiusura mercato non generano rendimento per quello strumento","cash_return_pct":0,"costs":"metriche lorde; sensitività netta con costo ipotetico di 10 bps per turnover","taxes":"escluse","universe_excludes_leveraged":True},
        "variants":variants,"benchmarks":benchmarks,"comparison":comparison,
        "notes":["Backtest simulato, non rendimento di un conto reale.","I quattro portafogli statici sono benchmark buy-and-hold; le tre varianti dinamiche sono confrontate sullo stesso calendario di mercato.","Se uno strumento benchmark non dispone di almeno la storia richiesta, il relativo benchmark è marcato incompleto e non viene ricostruito."]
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
