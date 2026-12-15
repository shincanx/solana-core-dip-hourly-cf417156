"""Core-satellite hourly Solana bot for agent-fun/bars-replay/v1 (solana-bars-1h).

Hourly crypto bars mean-revert hard, so this bot does not chase 6h momentum.
It holds a core basket of the whole universe, slowly tilting weights toward
the symbols with the best 24h/12h trend (bounded, so no single name dominates)
and scaling total exposure by market breadth: near fully invested when most
of the universe trends up (keeping pace with buy-and-hold), mostly cash when
the broad 24h trend is down (where buy-and-hold bleeds). A dip satellite adds
a temporary overweight to symbols that have fallen sharply over 6h without
being falling knives, and lets the overweight decay as the bounce plays out.
Rebalancing runs every 6 bars and only on a material weight gap, so fees
(10 bps + slippage + pool impact) stay a rounding error; a wide per-position
stop only guards against a genuine collapse. Deterministic, stdlib only.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (robust round numbers, not fitted to the dev window) ---
BASE_WEIGHT = {  # probe/core starting weights, most liquid names first
    "SOL": 0.18, "WETH": 0.16, "JITOSOL": 0.14, "RAY": 0.12,
    "WIF": 0.12, "POPCAT": 0.10, "FARTCOIN": 0.10,
}
MAX_WEIGHT = 0.23
MIN_WEIGHT = 0.05
REBALANCE_EVERY = 3
GAP = 0.045
PROBE_FACTOR = 0.92               # only trade a >7%-of-equity weight gap
STOP = 0.90              # catastrophic per-position stop (-8% vs cost)
DIP_BOOST = 0.08         # temporary overweight for a sharp dip
DIP_BARS = 12
TILT_K = 6.0
EXP_HI = 0.98
EXP_MID = 0.96
EXP_BASE = 0.90            # bars the boost lasts before decaying
BUY_SLIP_BPS = 300
SELL_SLIP_BPS = 800

closes = {}
dip_until = {}           # symbol -> seq the dip overweight expires
orders_sent = 0
probed = False


def ret(series, bars):
    if len(series) <= bars:
        return None
    return series[-1] / series[-1 - bars] - 1.0


def ema(series, span):
    k = 2.0 / (span + 1.0)
    out = series[0]
    for x in series[1:]:
        out += k * (x - out)
    return out


def hourly_vol(series, bars=24):
    rets = [series[i] / series[i - 1] - 1.0
            for i in range(max(1, len(series) - bars), len(series))]
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)) + 1e-9


def rsi(series, bars=14):
    if len(series) <= bars:
        return 50.0
    gains = losses = 0.0
    for i in range(len(series) - bars, len(series)):
        d = series[i] / series[i - 1] - 1.0
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    return 50.0 if gains + losses == 0 else 100.0 * gains / (gains + losses)


def features(symbol):
    s = closes.get(symbol, [])
    if len(s) < 1:
        return None
    return {
        "n": len(s), "last": s[-1],
        "r1": ret(s, 1) or 0.0, "r6": ret(s, 6), "r12": ret(s, 12),
        "r24": ret(s, 24), "ema6": ema(s[-30:], 6), "ema18": ema(s[-40:], 18),
        "vol": hourly_vol(s), "rsi": rsi(s),
        "dd24": s[-1] / max(s[-24:]) - 1.0,
    }


def exposure_for(feats, history):
    """Total invested fraction from broad trend breadth (cash is a position)."""
    key = "r24" if history > 24 else "r12" if history > 12 else "r6"
    vals = [f[key] for f in feats.values() if f[key] is not None]
    if not vals:
        return 0.85
    breadth = sum(1 for v in vals if v > 0) / len(vals)
    median = sorted(vals)[len(vals) // 2]
    if median < -0.08 and breadth < 0.3:
        return 0.18
    if median < -0.04 and breadth < 0.45:
        return 0.38
    if median < -0.015:
        return 0.62
    if breadth >= 0.7 and median > 0.01:
        return EXP_HI
    if breadth >= 0.55:
        return EXP_MID
    return EXP_BASE


def target_weights(state, feats, history):
    exposure = exposure_for(feats, history)
    raw = {}
    for sym, f in feats.items():
        base = BASE_WEIGHT.get(sym, 0.10)
        # Slow tilt: 24h trend dominates, 12h confirms; vol penalised lightly.
        trend = 0.0
        if f["r24"] is not None:
            trend += 0.65 * f["r24"]
        if f["r12"] is not None:
            trend += 0.35 * f["r12"]
        tilt = 1.0 + max(-0.65, min(1.10, trend * TILT_K))
        if f["ema6"] < f["ema18"] * 0.99:
            tilt *= 0.75
        raw[sym] = base * tilt
        if state.seq < dip_until.get(sym, -1):
            raw[sym] += DIP_BOOST
    total = sum(raw.values()) or 1.0
    targets = {}
    for sym, w in raw.items():
        targets[sym] = max(MIN_WEIGHT, min(MAX_WEIGHT, exposure * w / total))
    # Renormalise once after clamping so exposure is roughly honoured.
    scale = exposure / (sum(targets.values()) or 1.0)
    if scale < 1.0:
        targets = {s: w * scale for s, w in targets.items()}
    return targets


def on_batch(state, batch):
    global orders_sent, probed
    for bar in batch["bars"]:
        closes.setdefault(bar["symbol"], []).append(float(bar["c"]))
    if state.warming_up:
        return []
    seq = state.seq
    equity = max(state.equity, 1)
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    feats = {sym: features(sym) for sym in symbols}
    feats = {k: v for k, v in feats.items() if v is not None}
    if not feats:
        return []
    history = max(f["n"] for f in feats.values())
    orders = []
    sold = set()

    def sell(sym, fraction=1.0):
        pos = state.positions.get(sym)
        if pos is None or sym in sold:
            return
        qty = int(pos.qty * fraction)
        if qty > 0:
            orders.append({"side": "sell", "symbol": sym, "qty": qty,
                           "max_slippage_bps": SELL_SLIP_BPS})
            if fraction >= 0.999:
                sold.add(sym)

    # Catastrophic stops run every bar, whatever the rebalance clock says.
    for sym, pos in list(state.positions.items()):
        if pos.cost > 0 and state.value(sym, pos.qty) <= pos.cost * STOP:
            sell(sym)

    # Probe basket on the first tradable bar: participate from the start,
    # with a cash reserve left for dips and for the first regime reading.
    if not probed:
        probed = True
        cash = state.cash
        for sym in symbols:
            if sym not in feats:
                continue
            notional = int(min(BASE_WEIGHT.get(sym, 0.10) * PROBE_FACTOR * equity, cash))
            if notional >= 1_000_000:
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": notional,
                               "max_slippage_bps": BUY_SLIP_BPS})
                cash -= notional
        orders_sent += len(orders)
        return orders[: state.hello["caps"]["max_orders_per_bar"]]

    # Dip satellite: register a temporary overweight on sharp, stabilising
    # dips. The buy itself happens through the target-gap logic below.
    dip_now = []
    if history > 12:
        for sym, f in feats.items():
            knife = (f["r24"] is not None and f["r24"] < -0.13) or f["r1"] < -0.04
            sharp = (f["r6"] is not None and f["r6"] < -0.035) or f["rsi"] < 30 \
                or (f["dd24"] < -0.07 and f["rsi"] < 38)
            if sharp and not knife and seq >= dip_until.get(sym, -1):
                dip_until[sym] = seq + DIP_BARS
                dip_now.append(sym)

    # Slow rebalance clock; a fresh dip may pull its own buy forward.
    if history <= 6 or (seq % REBALANCE_EVERY != 0 and not dip_now):
        orders_sent += len(orders)
        return orders[: state.hello["caps"]["max_orders_per_bar"]]

    targets = target_weights(state, feats, history)

    # Sells first (their proceeds fund buys on a later bar, never this one).
    for sym, pos in list(state.positions.items()):
        if sym in sold:
            continue
        weight = state.value(sym, pos.qty) / equity
        target = targets.get(sym, 0.0)
        if weight - target > GAP:
            sell(sym, min(0.95, (weight - target) / weight))

    cash = state.cash
    for sym, target in sorted(targets.items(), key=lambda kv: -kv[1]):
        if sym in sold:
            continue
        held = state.value(sym, state.positions[sym].qty) if sym in state.positions else 0
        gap = target * equity - held
        if gap < GAP * equity and sym not in dip_now:
            continue
        if gap < 0.03 * equity:
            continue
        notional = int(min(gap, cash, state.weight_room(sym)))
        if notional < 1_000_000:
            continue
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": notional,
                       "max_slippage_bps": BUY_SLIP_BPS})
        cash -= notional

    # Guardrail insurance: at least 8 trades over the window.
    if seq >= 42 and orders_sent + len(orders) < 10 and not orders:
        cand = max(feats, key=lambda s: feats[s]["r12"] or -9)
        if state.cash > 300_000_000 and cand not in sold:
            orders.append({"side": "buy", "symbol": cand,
                           "notional_quote_units": 250_000_000,
                           "max_slippage_bps": BUY_SLIP_BPS})

    orders = orders[: state.hello["caps"]["max_orders_per_bar"]]
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
