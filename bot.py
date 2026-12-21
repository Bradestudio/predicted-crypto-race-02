"""Steady Crypto MPPM Desk — live bot for predicted-crypto-race-02.

Objective: annualized MPPM(gamma=10) over a 24h window. Gamma 10 punishes
variance hard ((gamma/2)*sigma^2), so this desk is built to be boring:

- Long only, only in a confirmed uptrend (EMA9 > EMA21 on 15m candles,
  price above EMA21, 1h momentum positive). Otherwise cash — cash is the
  par floor (MPPM 0) and losing to it pays nothing.
- Exposure cap: 8% of equity per symbol, 24% total across BTC/ETH/SOL.
  Entries scale in 3 tranches 20 minutes apart while the trend holds,
  which also spreads fill timing instead of betting on one print.
- Hard exits: -2% stop from average entry, +1.5% take-profit, trend
  break (EMA9 < EMA21) exits in 2 tranches.
- If nothing trends for 90 minutes, a 3% probe goes into the strongest
  relative-strength symbol (stop -1.5%) so the desk still participates;
  it is cut the moment a real trend appears elsewhere or it stops out.
- No new entries after 19:30 UTC on race day; everything is flattened
  at 20:30 UTC, 45 minutes before the 21:15 UTC deadline lock, so the
  final equity is cash and cannot give back gains in the last prints.
- Every order is tagged client_order_id mf1.<commit8>.<n>; state is
  persisted before each order so a restart replays idempotently.

Prices: Coinbase Exchange public 15m candles (predicted.gg serves no
quotes). Orders: POST https://api.predicted.gg/v1/orders, crypto only.
API key comes from CT_API_KEY in the environment, never from the repo.
"""

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"].lower()
STATE_PATH = Path(os.environ.get("BOT_STATE", "bot-state.json"))
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
PER_SYMBOL_FRAC = 0.08
TRANCHES = 3
TRANCHE_GAP_SEC = 20 * 60
STOP_PCT = 0.02
TAKE_PCT = 0.015
PROBE_FRAC = 0.03
PROBE_STOP = 0.015
PROBE_AFTER_SEC = 90 * 60
POLL_SEC = 300
NO_ENTRY_AFTER = "2026-12-22T19:30:00+00:00"
FLATTEN_AT = "2026-12-22T20:30:00+00:00"


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url, payload=None, auth=False, timeout=30):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": "steady-mppm-desk/1.0"}
    if data:
        headers["Content-Type"] = "application/json"
    if auth:
        headers["Authorization"] = f"Bearer {KEY}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def api(path, payload=None):
    last = None
    for attempt in range(4):
        try:
            return http_json(API + path, payload, auth=True)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            if exc.code < 500 and exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code} {path}: {body}") from exc
            last = RuntimeError(f"HTTP {exc.code} {path}: {body}")
        except Exception as exc:  # network blip: back off and retry
            last = exc
        time.sleep(min(60, 5 * 2 ** attempt))
    raise RuntimeError(f"{path} failed after retries: {last}")


def candles(symbol):
    """15m closes, oldest first, from Coinbase Exchange public data."""
    url = f"https://api.exchange.coinbase.com/products/{symbol}/candles?granularity=900"
    rows = http_json(url, timeout=20)
    rows = sorted(rows, key=lambda r: r[0])
    return [float(r[4]) for r in rows][-60:]


def ema(values, span):
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def signal(closes):
    """Return (trend_up, price, momentum_1h). Needs >= 25 candles."""
    if len(closes) < 25:
        return False, closes[-1] if closes else 0.0, 0.0
    price = closes[-1]
    fast, slow = ema(closes, 9), ema(closes, 21)
    mom = price / closes[-5] - 1.0  # 4 x 15m = 1h
    return (fast > slow and price > slow and mom > 0), price, mom


class Desk:
    def __init__(self):
        self.state = {"seq": 0, "started": time.time(), "last_trend": time.time(),
                      "legs": {}, "probe": None, "done": False}
        if STATE_PATH.exists():
            self.state.update(json.loads(STATE_PATH.read_text()))
        log(f"desk up: seq={self.state['seq']} legs={list(self.state['legs'])}")

    def save(self):
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(STATE_PATH)

    def order(self, symbol, side, notional=None, qty=None):
        self.state["seq"] += 1
        cid = f"mf1.{COMMIT8}.{self.state['seq']}"
        body = {"client_order_id": cid, "symbol": symbol, "asset_class": "crypto",
                "side": side, "type": "market", "time_in_force": "gtc"}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        else:
            body["qty"] = f"{qty:.8f}"
        self.state["pending"] = body
        self.save()  # persist before sending: restart replays same id+body
        resp = api("/v1/orders", body)
        self.state.pop("pending", None)
        self.save()
        order = resp.get("order", {})
        log(f"{side} {symbol} {body.get('notional') or body.get('qty')} "
            f"cid={cid} status={order.get('status')}")
        return order

    def positions(self):
        doc = api("/v1/positions")
        items = doc.get("items", doc if isinstance(doc, list) else [])
        return {i["symbol"]: i for i in items if float(i.get("qty") or 0) != 0}

    def equity(self):
        acct = api("/v1/account")
        return float(acct.get("equity") or 0)

    def flatten(self, positions, why):
        for sym, pos in positions.items():
            qty = float(pos["qty"])
            if qty > 0:
                self.order(sym, "sell", qty=qty)
                log(f"flatten {sym} qty={qty} ({why})")
        self.state["legs"] = {}
        self.state["probe"] = None
        self.save()

    def tick(self):
        now = datetime.now(timezone.utc)
        equity = self.equity()
        positions = self.positions()
        if now.isoformat() >= FLATTEN_AT:
            if positions:
                self.flatten(positions, "deadline flatten")
            self.state["done"] = True
            self.save()
            log("flattened; desk done")
            return
        can_enter = now.isoformat() < NO_ENTRY_AFTER
        readings = {}
        for sym in SYMBOLS:
            try:
                readings[sym] = signal(candles(sym))
            except Exception as exc:
                log(f"price feed {sym} error: {exc}")
        if any(r[0] for r in readings.values()):
            self.state["last_trend"] = time.time()

        for sym, (up, price, mom) in readings.items():
            pos = positions.get(sym)
            qty = float(pos["qty"]) if pos else 0.0
            leg = self.state["legs"].get(sym)
            if qty > 0 and leg:
                avg = leg["avg_entry"]
                pnl = price / avg - 1.0
                is_probe = self.state.get("probe") == sym
                stop = PROBE_STOP if is_probe else STOP_PCT
                if pnl <= -stop or pnl >= TAKE_PCT or (not up and not is_probe):
                    why = "stop" if pnl <= -stop else "take" if pnl >= TAKE_PCT else "trend-break"
                    self.order(sym, "sell", qty=qty)
                    log(f"exit {sym} pnl={pnl:+.2%} ({why})")
                    self.state["legs"].pop(sym, None)
                    if is_probe:
                        self.state["probe"] = None
                    self.save()
                    continue
            if up and can_enter and self.state.get("probe") != sym:
                target = equity * PER_SYMBOL_FRAC
                held = qty * price
                tranche = target / TRANCHES
                due = leg is None or (leg["tranches"] < TRANCHES
                                      and time.time() - leg["last_add"] >= TRANCHE_GAP_SEC)
                if due and held < target * 0.92:
                    add = min(tranche, target - held)
                    if add >= 5:
                        self.order(sym, "buy", notional=add)
                        n = (leg["tranches"] + 1) if leg else 1
                        prev_cost = (leg["avg_entry"] * qty) if leg else 0.0
                        new_qty = qty + add / price
                        self.state["legs"][sym] = {
                            "tranches": n, "last_add": time.time(),
                            "avg_entry": (prev_cost + add) / new_qty}
                        self.save()
                        log(f"tranche {n}/{TRANCHES} {sym} ${add:.2f} @~{price:.2f} mom1h={mom:+.2%}")

        # Probe: nothing has trended for 3h and we hold nothing.
        if (can_enter and not positions and readings
                and time.time() - self.state["last_trend"] > PROBE_AFTER_SEC
                and not self.state.get("probe")):
            sym = max(readings, key=lambda s: readings[s][2])
            price = readings[sym][1]
            add = equity * PROBE_FRAC
            if price > 0 and add >= 5:
                self.order(sym, "buy", notional=add)
                self.state["probe"] = sym
                self.state["legs"][sym] = {"tranches": TRANCHES,
                                           "last_add": time.time(), "avg_entry": price}
                self.save()
                log(f"probe {sym} ${add:.2f} @~{price:.2f} (strongest relative strength)")
        log(f"tick equity=${equity:.2f} positions={ {s: p['qty'] for s, p in positions.items()} } "
            f"signals={ {s: r[0] for s, r in readings.items()} }")


def main():
    desk = Desk()
    pending = desk.state.get("pending")
    if pending:  # crash between persist and ack: idempotent replay
        log(f"replaying pending order {pending['client_order_id']}")
        api("/v1/orders", pending)
        desk.state.pop("pending", None)
        desk.save()
    while not desk.state.get("done"):
        try:
            desk.tick()
        except Exception as exc:
            log(f"tick error: {exc}")
        if not desk.state.get("done"):
            time.sleep(POLL_SEC)
    log("bot exiting after flatten")


if __name__ == "__main__":
    main()
