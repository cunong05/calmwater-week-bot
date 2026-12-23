"""Calmwater: a low-variance five-session US equities bot for predicted.gg.

The race (predicted-stocks-week-01) is scored by annualized MPPM at
gamma=10 over five NYSE daily splits, with max drawdown as tie-break.
At gamma=10 the variance penalty is roughly five times the mean term,
so Calmwater treats drawdown control as the strategy and return as a
by-product:

- Gross exposure targets only 2-8% of the $100,000 paper equity,
  scaled by a daily SPY trend reading. No leverage, no shorts, no
  options, stock fills only, sells only ever close an existing long.
- Exposure is spread over a fixed-weight basket (SPY, QQQ, AAPL,
  MSFT) and built in $500 tranches at least 15 minutes apart, always
  buying whichever name is furthest below its target weight. That
  rebalancing rule doubles as a mild dip-buying discipline.
- Every position is flattened into each session's close (the 24th
  closes early), so no overnight gap can land in a daily split.
- In a downtrend the target shrinks to 2% and the bot alternates
  small SPY/QQQ round trips instead of accumulating, which keeps the
  fill count healthy while staying close to cash.
- Two drawdown brakes: equity 1.5% under the start flattens and stops
  new buys for the rest of the week; a 1.2% fall from the recorded
  peak halves the exposure target.

Orders only go out inside the regular NYSE session while the stock
class is open on predicted.gg, and every race order is tagged
mf1.<commit8>.<n>. The bot refuses to order until its state file
carries the real submitted commit tag. A pending order body is kept
in the state file and resent byte for byte after a crash; the
client_order_id idempotency key makes the venue replay the original
receipt instead of double-filling.

The predicted.gg API key is read from a JSON file outside this
repository (--agent-file). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.predicted.gg"
STATUS_URL = "https://predicted.gg/v1/status"
TREND_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/SPY"
    "?range=3mo&interval=1d"
)

# The five regular NYSE sessions of the race, in UTC. The 24th is the
# Christmas Eve early close (13:00 New York time = 18:00 UTC).
SESSIONS = [
    ("2026-12-23T14:30:00Z", "2026-12-23T21:00:00Z"),
    ("2026-12-24T14:30:00Z", "2026-12-24T18:00:00Z"),
    ("2026-12-28T14:30:00Z", "2026-12-28T21:00:00Z"),
    ("2026-12-29T14:30:00Z", "2026-12-29T21:00:00Z"),
    ("2026-12-30T14:30:00Z", "2026-12-30T21:00:00Z"),
]
FLATTEN_LEAD_SEC = 25 * 60

# Fixed basket weights; index ETFs carry most of the exposure because
# single names add idiosyncratic variance the scorer punishes.
BASKET = {"SPY": 0.40, "QQQ": 0.30, "AAPL": 0.15, "MSFT": 0.15}
TRANCHE_USD = 500.0
ROUND_TRIP_USD = 400.0
MIN_ORDER_GAP_SEC = 900
FLATTEN_GAP_SEC = 180
MAX_ORDERS_TOTAL = 120
POLL_SEC = 60
START_EQUITY = 100000.0
HARD_FLOOR = 98500.0
PEAK_BRAKE = 0.012
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def parse_ts(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    ).timestamp()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_tag(commit8: str, n: int) -> str:
    if not COMMIT8_RE.match(commit8 or "") or commit8 == "00000000":
        raise ValueError("commit8 must be the real submitted commit prefix")
    if n < 1:
        raise ValueError("order counter starts at 1")
    return f"mf1.{commit8}.{n}"


def trend_score(closes: list[float]) -> float:
    """Score the tape from daily SPY closes; positive means risk-on.

    Blends distance above the 20-day average with the 5-day return.
    Needs 21 clean closes; anything less scores as a downtrend so the
    bot defaults to its smallest exposure.
    """
    clean = [c for c in closes if c and c > 0]
    if len(clean) < 21:
        return -1.0
    last = clean[-1]
    slow = sum(clean[-20:]) / 20.0
    five_day = last / clean[-6] - 1.0
    return (last / slow - 1.0) * 2.0 + five_day


def target_fraction(score: float) -> float:
    """Map the trend score to a gross exposure target (of equity)."""
    if score >= 0.02:
        return 0.08
    if score >= 0.0:
        return 0.05
    if score >= -0.02:
        return 0.03
    return 0.02


def realized_volatility(closes: list[float], window: int = 10) -> float:
    """Daily-return stdev over the last `window` closes (0 if unknown).

    MPPM at gamma=10 charges about five times variance, so a tape
    that just got jumpy should be traded smaller even when its trend
    still points up. The dampener below turns this reading into an
    exposure multiplier.
    """
    clean = [c for c in closes if c and c > 0]
    if len(clean) < window + 1:
        return 0.0
    returns = [clean[i] / clean[i - 1] - 1.0
               for i in range(len(clean) - window, len(clean))]
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / len(returns)
    return variance ** 0.5


def volatility_dampener(volatility: float) -> float:
    """Exposure multiplier: full size in calm tape, half when jumpy."""
    if volatility <= 0.008:
        return 1.0
    if volatility <= 0.015:
        return 0.75
    return 0.5


def pick_symbol(held_value: dict[str, float], target_usd: float) -> str:
    """Return the basket name furthest below its target weight."""
    worst_symbol = "SPY"
    worst_gap = None
    for symbol, weight in BASKET.items():
        gap = held_value.get(symbol, 0.0) - weight * target_usd
        if worst_gap is None or gap < worst_gap:
            worst_gap = gap
            worst_symbol = symbol
    return worst_symbol


def session_at(now: float) -> tuple[float, float] | None:
    for start_text, end_text in SESSIONS:
        start, end = parse_ts(start_text), parse_ts(end_text)
        if start <= now < end:
            return start, end
    return None


def next_session_start(now: float) -> float | None:
    for start_text, _ in SESSIONS:
        start = parse_ts(start_text)
        if start > now:
            return start
    return None


class Http:
    """JSON over HTTPS, with a curl fallback for flaky egress proxies."""

    def __init__(self, api_key: str = "") -> None:
        self.api_key = api_key

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "calmwater/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def request(self, method: str, url: str, payload: dict | None = None) -> dict:
        try:
            return self._via_urllib(method, url, payload)
        except Exception:
            if shutil.which("curl"):
                return self._via_curl(method, url, payload)
            raise

    def _via_urllib(self, method: str, url: str, payload: dict | None) -> dict:
        data = None if payload is None else json.dumps(payload).encode()
        headers = self._headers()
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc

    def _via_curl(self, method: str, url: str, payload: dict | None) -> dict:
        cmd = ["curl", "-s", "-m", "30", "-X", method]
        for key, value in self._headers().items():
            cmd += ["-H", f"{key}: {value}"]
        if payload is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        if out.returncode != 0:
            raise RuntimeError(f"curl failed for {url}: {out.stderr[:200]}")
        doc = json.loads(out.stdout)
        if isinstance(doc, dict) and doc.get("code") and "message" in doc:
            raise RuntimeError(f"API error {url}: {doc['code']} {doc['message']}")
        return doc


class Calmwater:
    def __init__(self, agent_file: Path, state_file: Path, log_file: Path) -> None:
        agent = json.loads(agent_file.read_text(encoding="utf-8"))
        self.handle = agent["handle"]
        self.http = Http(agent["api_key"])
        self.public = Http()
        self.state_file = state_file
        self.log_file = log_file

    def log(self, message: str) -> None:
        line = f"[{now_iso()}] {message}"
        print(line, flush=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def load_state(self) -> dict:
        if self.state_file.is_file():
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        return {"commit8": "", "counter": 0, "last_order_at": 0,
                "peak_equity": START_EQUITY, "halted": False}

    def save_state(self, state: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_file)

    def stock_open(self) -> bool:
        doc = self.public.request("GET", STATUS_URL)
        for entry in doc.get("classes", []):
            if entry.get("asset_class") == "stock":
                return bool(entry.get("open"))
        return False

    def tape(self) -> tuple[float, float]:
        """Return (trend score, realized volatility) from daily closes."""
        try:
            doc = self.public.request("GET", TREND_URL)
            result = doc["chart"]["result"][0]
            closes = result["indicators"]["quote"][0]["close"]
            clean = [float(c) for c in closes if c is not None]
            return trend_score(clean), realized_volatility(clean)
        except Exception as exc:  # feed down: smallest exposure
            self.log(f"trend feed unavailable ({exc}); score=-1 vol=0")
            return -1.0, 0.0

    def account_and_positions(self) -> tuple[dict, dict[str, dict]]:
        account = self.http.request("GET", f"{API_BASE}/v1/account")
        doc = self.http.request("GET", f"{API_BASE}/v1/positions")
        positions: dict[str, dict] = {}
        for item in doc.get("items", []):
            if item.get("asset_class") == "stock":
                positions[str(item["symbol"])] = item
        return account, positions

    @staticmethod
    def equity_of(account: dict) -> float:
        for key in ("equity", "domain_equity", "cash"):
            value = account.get(key)
            if value not in (None, ""):
                return float(value)
        return 0.0

    def place(self, state: dict, order: dict) -> bool:
        """Send one tagged order; the pending body makes retries idempotent."""
        state["pending_order"] = order
        self.save_state(state)
        accepted = self.http.request("POST", f"{API_BASE}/v1/orders", order)
        receipt = accepted.get("receipt") or {}
        placed = accepted.get("order") or {}
        state["counter"] = int(state.get("counter", 0)) + 1
        state["last_order_at"] = time.time()
        state.pop("pending_order", None)
        self.save_state(state)
        self.log(
            f"order {order['side']} {order['symbol']} tag={order['client_order_id']} "
            f"order_id={receipt.get('order_id') or placed.get('id')} "
            f"status={placed.get('status')}"
        )
        return True

    def sell_order(self, tag: str, symbol: str, qty: str) -> dict:
        return {"client_order_id": tag, "symbol": symbol,
                "asset_class": "stock", "side": "sell", "type": "market",
                "qty": qty, "time_in_force": "day"}

    def buy_order(self, tag: str, symbol: str, notional: float) -> dict:
        return {"client_order_id": tag, "symbol": symbol,
                "asset_class": "stock", "side": "buy", "type": "market",
                "notional": f"{notional:.2f}", "time_in_force": "day"}

    def cycle(self) -> bool:
        """One decision cycle. Returns False after the final session."""
        now = time.time()
        state = self.load_state()
        account, positions = self.account_and_positions()
        equity = self.equity_of(account)
        held = {s: p for s, p in positions.items()
                if float(p.get("qty") or 0) > 0}
        peak = max(float(state.get("peak_equity") or START_EQUITY), equity)
        if peak != state.get("peak_equity"):
            state["peak_equity"] = peak
            self.save_state(state)

        last_end = parse_ts(SESSIONS[-1][1])
        if now >= last_end + 300:
            self.log(f"race over; final equity={equity:.2f} "
                     f"orders={state.get('counter', 0)} held={sorted(held)}")
            return False

        session = session_at(now)
        if session is None:
            upcoming = next_session_start(now)
            when = (datetime.fromtimestamp(upcoming, timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ") if upcoming else "none")
            self.log(f"outside NYSE session; equity={equity:.2f} "
                     f"handle=@{self.handle} next_session={when} "
                     f"orders={state.get('counter', 0)}")
            return True

        commit8 = str(state.get("commit8", "")).lower()
        if not COMMIT8_RE.match(commit8) or commit8 == "00000000":
            self.log("waiting: state file has no real commit8 yet, no orders")
            return True
        if not self.stock_open():
            self.log("stock class not open on predicted.gg; waiting")
            return True

        pending = state.get("pending_order")
        if isinstance(pending, dict) and pending.get("client_order_id"):
            self.log(f"resending pending order {pending['client_order_id']}")
            return self.place(state, pending)

        counter = int(state.get("counter", 0))
        if counter >= MAX_ORDERS_TOTAL:
            self.log(f"order budget reached ({counter}); holding")
            return True
        _, session_end = session
        flattening = now >= session_end - FLATTEN_LEAD_SEC
        gap = now - float(state.get("last_order_at", 0))
        if gap < (FLATTEN_GAP_SEC if flattening else MIN_ORDER_GAP_SEC):
            return True

        tag = make_tag(commit8, counter + 1)
        exposure = sum(float(p.get("market_value") or 0) for p in held.values())
        if exposure == 0 and held:
            exposure = float(account.get("long_market_value") or 0)
        score, volatility = self.tape()
        fraction = target_fraction(score) * volatility_dampener(volatility)
        if peak > 0 and equity < peak * (1.0 - PEAK_BRAKE):
            fraction /= 2.0
            self.log(f"peak brake: equity={equity:.2f} peak={peak:.2f}")
        target_usd = fraction * equity
        self.log(f"cycle equity={equity:.2f} exposure={exposure:.2f} "
                 f"score={score:.4f} vol={volatility:.4f} "
                 f"target={target_usd:.0f} "
                 f"counter={counter} held={sorted(held)}")

        # Hard floor: flatten once, then never open again this week.
        if equity < HARD_FLOOR or state.get("halted"):
            state["halted"] = True
            self.save_state(state)
            if held:
                symbol = sorted(held)[0]
                return self.place(state, self.sell_order(
                    tag, symbol, str(held[symbol]["qty"])))
            self.log("halted at hard floor; flat, no new orders")
            return True

        if flattening and held:
            symbol = sorted(held)[0]
            return self.place(state, self.sell_order(
                tag, symbol, str(held[symbol]["qty"])))
        if flattening:
            return True

        if score < -0.02:
            # Downtrend: alternate small round trips, SPY then QQQ.
            for symbol in ("SPY", "QQQ"):
                if symbol in held:
                    return self.place(state, self.sell_order(
                        tag, symbol, str(held[symbol]["qty"])))
            if exposure > 0:
                self.log("non-index position in downtrend; waiting to flatten")
                return True
            symbol = "SPY" if counter % 2 == 0 else "QQQ"
            return self.place(state, self.buy_order(tag, symbol, ROUND_TRIP_USD))

        if exposure >= target_usd:
            self.log("at target exposure; holding until flatten window")
            return True
        held_value = {s: float(p.get("market_value") or 0)
                      for s, p in held.items()}
        symbol = pick_symbol(held_value, target_usd)
        notional = min(TRANCHE_USD, target_usd - exposure)
        if notional < 50:
            return True
        return self.place(state, self.buy_order(tag, symbol, notional))

    def preview(self) -> int:
        """Dry-run: read account, tape and state; place no orders."""
        state = self.load_state()
        account, positions = self.account_and_positions()
        equity = self.equity_of(account)
        score, volatility = self.tape()
        fraction = target_fraction(score) * volatility_dampener(volatility)
        self.log(f"preview handle=@{self.handle} equity={equity:.2f} "
                 f"score={score:.4f} vol={volatility:.4f} "
                 f"target_fraction={fraction:.3f} "
                 f"target_usd={fraction * equity:.0f} "
                 f"positions={sorted(positions)} "
                 f"counter={state.get('counter', 0)} "
                 f"commit8_set={bool(state.get('commit8'))}")
        return 0

    def run(self, once: bool = False) -> int:
        self.log(f"Calmwater starting for @{self.handle}; "
                 f"{len(SESSIONS)} sessions, basket={sorted(BASKET)}")
        while True:
            try:
                keep_going = self.cycle()
            except Exception as exc:
                self.log(f"cycle error: {exc}")
                keep_going = True
            if once or not keep_going:
                return 0
            time.sleep(POLL_SEC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Calmwater week race bot")
    parser.add_argument("--agent-file",
                        default=os.environ.get("CALMWATER_AGENT_FILE", ""))
    parser.add_argument("--state-file",
                        default=os.environ.get("CALMWATER_STATE_FILE",
                                               "bot-state.json"))
    parser.add_argument("--log-file",
                        default=os.environ.get("CALMWATER_LOG_FILE",
                                               "calmwater.log"))
    parser.add_argument("--once", action="store_true",
                        help="run one cycle and exit")
    parser.add_argument("--preview", action="store_true",
                        help="dry-run: report equity/tape/target, no orders")
    args = parser.parse_args(argv)
    if not args.agent_file:
        print("set --agent-file or CALMWATER_AGENT_FILE", file=sys.stderr)
        return 2
    bot = Calmwater(Path(args.agent_file), Path(args.state_file),
                    Path(args.log_file))
    if args.preview:
        return bot.preview()
    return bot.run(once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
