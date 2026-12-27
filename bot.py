"""Calm Favorite Drift: live prediction-market bot for predicted-predictions-week-01.

Strategy (MPPM gamma=10 rewards calm, steady returns and punishes variance):
hold a small basket (~12 names, ~0.5% of equity each, ~6% gross) of strong
favorites priced 0.88-0.96 with tight spreads and high 24h volume, ending
8-16 days out so nothing resolves inside the race window. Rotate half the
basket every >=36 hours (selling the smallest gainers / near-certain names
and buying fresh favorites) to accumulate fills, stop out on a >=6 cent drop
from entry, take profit at >=0.985, and flatten everything after
2027-01-02T20:00Z ahead of the deadline.

Runs outside the make.fun sandbox on the entrant's machine against
https://api.predicted.gg (paper trading only). Prices come from Polymarket's
public gamma/clob APIs, which need no key. Every race order is tagged
client_order_id="mf1.<RACE_COMMIT8>.<n>" with a persistent monotonic counter.

Environment:
  CT_API_KEY         predicted.gg agent API key (required, never commit it)
  RACE_COMMIT8       first 8 hex chars of the submitted commit SHA (required)
  PREDICTED_API_URL  API base URL (default https://api.predicted.gg)
  ONCE=1             run one cycle and exit (cron mode); otherwise loop
  DRY_RUN=1          print intended orders, place none
  BOT_STATE          state file path (default bot_state.json next to bot.py)
  POLL_INTERVAL_SEC  loop interval when ONCE is unset (default 1800)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

USER_AGENT = "calm-favorite-drift/1.0 (predicted-predictions-week-01)"
ASSET_CLASS = "prediction"
BASKET_SIZE = 12
POSITION_FRAC = 0.005          # ~0.5% of equity per name
MAX_GROSS_FRAC = 0.09
MIN_PRICE = 0.88
MAX_PRICE = 0.96
MAX_SPREAD = 0.02
# The listed prediction universe is small (~50 markets), so picking is
# tiered: calm favorites ending after the race first, then favorites ending
# inside the window, then near-certain and softer favorites as filler.
MIN_DAYS_TO_END = 3
PREFERRED_MIN_DAYS = 8
MAX_PER_EVENT = 2
ROTATE_AFTER_SEC = 36 * 3600
STOP_DROP = 0.06
TAKE_PROFIT = 0.985
ROTATE_SELL_PRICE = 0.97
CLOSE_ALL_AT = datetime(2027, 1, 2, 20, 0, tzinfo=timezone.utc).timestamp()
GAMMA_URL = "https://gamma-api.polymarket.com/markets"
CLOB_BOOKS_URL = "https://clob.polymarket.com/books"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, *, method: str = "GET", payload: Any = None,
              api_key: str | None = None, timeout: int = 30) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {method} {url}: {body[:400]}") from exc


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key

    def get(self, path: str) -> Any:
        return http_json(f"{self.base}{path}", api_key=self.key)

    def post_order(self, order: dict[str, Any]) -> Any:
        return http_json(f"{self.base}/v1/orders", method="POST",
                         payload=order, api_key=self.key)


@dataclass
class Candidate:
    symbol: str
    token: str
    side: str
    event: str
    slug: str
    volume24hr: float
    ends_at: float
    gamma_price: float
    bid: float = 0.0
    ask: float = 0.0

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0 if self.bid and self.ask else self.gamma_price


def contract_symbol(slug: str, side: str, token: str) -> str:
    """predicted.gg symbol for one side of a Polymarket market, from its slug."""
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode("utf-8")).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{digest}"
    return name + suffix


def parse_json_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def fetch_gamma_markets(pages: int = 10) -> list[dict[str, Any]]:
    markets: list[dict[str, Any]] = []
    for page in range(pages):
        url = (f"{GAMMA_URL}?active=true&closed=false&order=volume24hr"
               f"&ascending=false&limit=100&offset={page * 100}")
        batch = http_json(url, timeout=20)
        if not isinstance(batch, list) or not batch:
            break
        markets.extend(m for m in batch if isinstance(m, dict))
        if len(batch) < 100:
            break
    return markets


def market_event_key(market: dict[str, Any]) -> str:
    events = market.get("events")
    if isinstance(events, list) and events and isinstance(events[0], dict):
        return str(events[0].get("slug") or events[0].get("id") or market.get("slug") or "")
    return str(market.get("slug") or "")


def candidates_from_markets(markets: list[dict[str, Any]], now: float) -> list[Candidate]:
    """Favorite side of each market, filtered to the calm-drift price band."""
    out: list[Candidate] = []
    for market in markets:
        slug = str(market.get("slug") or "")
        if not slug or market.get("closed"):
            continue
        tokens = parse_json_list(market.get("positionIds") if market.get("version") == "v2"
                                 else market.get("clobTokenIds"))
        prices = parse_json_list(market.get("outcomePrices"))
        if len(tokens) != 2 or len(prices) != 2:
            continue
        try:
            yes_price, no_price = float(prices[0]), float(prices[1])
            volume = float(market.get("volume24hr") or 0.0)
            ends_at = datetime.fromisoformat(
                str(market["endDate"]).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, KeyError):
            continue
        days = (ends_at - now) / 86400.0
        if days < MIN_DAYS_TO_END:
            continue
        side, token, price = (("YES", str(tokens[0]), yes_price) if yes_price >= no_price
                              else ("NO", str(tokens[1]), no_price))
        if not (0.82 <= price <= 0.985):
            continue
        out.append(Candidate(
            symbol=contract_symbol(slug, side, token), token=token, side=side,
            event=market_event_key(market), slug=slug, volume24hr=volume,
            ends_at=ends_at, gamma_price=price))

    def tier(cand: Candidate) -> int:
        days = (cand.ends_at - now) / 86400.0
        calm = MIN_PRICE <= cand.gamma_price <= MAX_PRICE
        if calm and days >= PREFERRED_MIN_DAYS:
            return 0
        if calm:
            return 1
        if cand.gamma_price > MAX_PRICE:
            return 2
        return 3

    out.sort(key=lambda c: (tier(c), -c.volume24hr))
    return out


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    books: dict[str, tuple[float, float]] = {}
    for i in range(0, len(tokens), 100):
        chunk = tokens[i:i + 100]
        if not chunk:
            continue
        for doc in http_json(CLOB_BOOKS_URL, method="POST",
                             payload=[{"token_id": t} for t in chunk], timeout=20):
            bids = [float(l["price"]) for l in doc.get("bids") or []]
            asks = [float(l["price"]) for l in doc.get("asks") or []]
            if bids and asks:
                books[str(doc["asset_id"])] = (max(bids), min(asks))
    return books


def list_open_symbols(api: Api) -> set[str]:
    symbols: set[str] = set()
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        if cursor:
            path += f"&cursor={quote(cursor, safe='')}"
        page = api.get(path)
        for item in page.get("items", []):
            if item.get("tradable") and not item.get("close_only"):
                symbols.add(str(item["symbol"]))
        cursor = page.get("next_cursor") if page.get("has_more") else ""
        if not cursor:
            return symbols


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = int(time.time())  # clock-seeded: restarts never reuse an id
        self.last_rotation = 0.0
        self.entries: dict[str, dict[str, Any]] = {}
        self.attempted: dict[str, float] = {}
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.seq = max(self.seq, int(raw.get("seq") or 0))
                self.last_rotation = float(raw.get("last_rotation") or 0.0)
                self.entries = dict(raw.get("entries") or {})
                self.attempted = {k: float(v) for k, v in (raw.get("attempted") or {}).items()}
            except (ValueError, TypeError, OSError) as exc:
                log(f"state unreadable ({exc}); starting fresh with clock seq")

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "seq": self.seq, "last_rotation": self.last_rotation,
            "entries": self.entries, "attempted": self.attempted,
        }, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def next_id(self, commit8: str) -> str:
        self.seq += 1
        self.save()  # persist before sending so a crash cannot reuse the id
        return f"mf1.{commit8}.{self.seq}"


@dataclass
class Position:
    symbol: str
    qty: float
    qty_text: str
    avg_price: float | None


def fetch_positions(api: Api) -> dict[str, Position]:
    out: dict[str, Position] = {}
    for item in api.get("/v1/positions").get("items", []):
        try:
            qty = float(item.get("qty") or 0.0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        avg = None
        for field in ("avg_price", "average_price", "entry_price", "avg_entry_price"):
            if item.get(field) is not None:
                try:
                    avg = float(item[field])
                except (TypeError, ValueError):
                    avg = None
                break
        symbol = str(item["symbol"])
        out[symbol] = Position(symbol, qty, str(item.get("qty")), avg)
    return out


class Bot:
    def __init__(self) -> None:
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not self.api_key:
            raise RuntimeError("CT_API_KEY is required")
        if not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex characters")
        base = (os.environ.get("PREDICTED_API_URL", "").strip()
                or os.environ.get("CT_API_URL", "").strip()
                or "https://api.predicted.gg")
        self.api = Api(base, self.api_key)
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        state_path = Path(os.environ.get(
            "BOT_STATE", str(Path(__file__).resolve().parent / "bot_state.json")))
        self.state = State(state_path)

    def place(self, order: dict[str, Any], why: str) -> bool:
        # Hard guard: the race bot only ever trades prediction contracts.
        # (The one crypto bind order lives in bind.py, never here.)
        symbol = str(order.get("symbol") or "")
        if not symbol.endswith(".POLYMARKET"):
            log(f"refusing non-prediction symbol {symbol!r} ({why})")
            return False
        if order.get("side") not in ("buy", "sell") or order.get("type") != "market":
            log(f"refusing malformed order {order!r} ({why})")
            return False
        for field in ("notional", "qty"):
            if field in order:
                try:
                    value = float(order[field])
                except (TypeError, ValueError):
                    log(f"refusing non-numeric {field}={order[field]!r} ({why})")
                    return False
                if not math.isfinite(value) or value <= 0:
                    log(f"refusing non-positive {field}={value} ({why})")
                    return False
        order = dict(order)
        order["client_order_id"] = self.state.next_id(self.commit8)
        order["asset_class"] = ASSET_CLASS
        order["time_in_force"] = "gtc"
        label = (f"{order['side']} {order.get('notional') or order.get('qty')} "
                 f"{order['symbol']} id={order['client_order_id']} ({why})")
        if self.dry_run:
            log(f"DRY_RUN would place {label}")
            return True
        try:
            accepted = self.api.post_order(order)
        except (RuntimeError, URLError, OSError) as exc:
            log(f"order refused {label}: {exc}")
            return False
        receipt = accepted.get("receipt") if isinstance(accepted, dict) else {}
        log(f"placed {label} order_id={(receipt or {}).get('order_id')}")
        return True

    def sell_all(self, pos: Position, why: str) -> bool:
        ok = self.place({"symbol": pos.symbol, "side": "sell", "type": "market",
                         "qty": pos.qty_text}, why)
        if ok and not self.dry_run:
            self.state.entries.pop(pos.symbol, None)
            self.state.save()
        return ok

    def held_prices(self, markets: list[dict[str, Any]],
                    positions: dict[str, Position]) -> dict[str, Candidate]:
        """Map held symbols back to Polymarket tokens and live books."""
        by_symbol: dict[str, Candidate] = {}
        for market in markets:
            slug = str(market.get("slug") or "")
            tokens = parse_json_list(market.get("positionIds") if market.get("version") == "v2"
                                     else market.get("clobTokenIds"))
            prices = parse_json_list(market.get("outcomePrices"))
            if not slug or len(tokens) != 2:
                continue
            for idx, side in enumerate(("YES", "NO")):
                symbol = contract_symbol(slug, side, str(tokens[idx]))
                if symbol in positions:
                    gamma = float(prices[idx]) if len(prices) == 2 else 0.0
                    by_symbol[symbol] = Candidate(
                        symbol=symbol, token=str(tokens[idx]), side=side,
                        event=market_event_key(market), slug=slug,
                        volume24hr=float(market.get("volume24hr") or 0.0),
                        ends_at=0.0, gamma_price=gamma)
        if by_symbol:
            books = fetch_books([c.token for c in by_symbol.values()])
            for cand in by_symbol.values():
                if cand.token in books:
                    cand.bid, cand.ask = books[cand.token]
        return by_symbol

    def cycle(self) -> None:
        now = time.time()
        account = self.api.get("/v1/account")
        equity = float(account.get("equity") or 0.0)
        if not math.isfinite(equity) or equity <= 0:
            raise RuntimeError(f"equity unavailable: {account.get('equity')!r}")
        positions = {s: p for s, p in fetch_positions(self.api).items()
                     if s.endswith(".POLYMARKET")}
        log(f"equity={equity:.2f} positions={len(positions)} dry_run={self.dry_run}")

        if now >= CLOSE_ALL_AT:
            for pos in list(positions.values()):
                self.sell_all(pos, "deadline flatten")
            log("past flatten time; no new positions")
            return

        markets = fetch_gamma_markets()
        held = self.held_prices(markets, positions)

        # Exits first: take profit near certainty, stop out on a sharp drop.
        remaining = dict(positions)
        for symbol, pos in list(positions.items()):
            cand = held.get(symbol)
            if cand is None or not cand.mid:
                continue
            entry = self.state.entries.get(symbol, {})
            entry_price = float(entry.get("entry_mid") or pos.avg_price or cand.mid)
            if cand.mid >= TAKE_PROFIT:
                if self.sell_all(pos, f"take-profit mid={cand.mid:.3f}"):
                    remaining.pop(symbol, None)
            elif entry_price - cand.mid >= STOP_DROP:
                if self.sell_all(pos, f"stop-loss entry={entry_price:.3f} mid={cand.mid:.3f}"):
                    remaining.pop(symbol, None)

        # Rotation: every >=36h sell half the basket (smallest gainers first,
        # near-certain names ahead of the queue) so fresh favorites can refill.
        rotated = False
        if (self.state.last_rotation and now - self.state.last_rotation >= ROTATE_AFTER_SEC
                and len(remaining) >= 4):
            def gain(symbol: str) -> float:
                cand = held.get(symbol)
                entry = self.state.entries.get(symbol, {})
                entry_price = float(entry.get("entry_mid") or remaining[symbol].avg_price or 0.0)
                mid = cand.mid if cand else entry_price
                bonus = -1.0 if mid >= ROTATE_SELL_PRICE else 0.0
                return bonus + (mid - entry_price)
            for symbol in sorted(remaining, key=gain)[: len(remaining) // 2]:
                if self.sell_all(remaining[symbol], "rotation"):
                    remaining.pop(symbol, None)
                    rotated = True
            if rotated and not self.dry_run:
                self.state.last_rotation = now
                self.state.save()

        # Refill toward the target basket with fresh favorites.
        need = BASKET_SIZE - len(remaining)
        if need <= 0:
            log(f"basket full ({len(remaining)}/{BASKET_SIZE}); holding")
            return
        open_symbols = list_open_symbols(self.api)
        event_counts: dict[str, int] = {}
        for symbol in remaining:
            event = (held[symbol].event if symbol in held
                     else str(self.state.entries.get(symbol, {}).get("event") or ""))
            if event:
                event_counts[event] = event_counts.get(event, 0) + 1
        pool = [c for c in candidates_from_markets(markets, now)
                if c.symbol in open_symbols and c.symbol not in remaining
                and event_counts.get(c.event, 0) < MAX_PER_EVENT
                and now - self.state.attempted.get(c.symbol, 0.0) > 7200]
        books = fetch_books([c.token for c in pool[:80]])
        picks: list[Candidate] = []
        for cand in pool:
            if cand.token not in books:
                continue
            cand.bid, cand.ask = books[cand.token]
            if cand.ask - cand.bid > MAX_SPREAD or not (0.82 <= cand.mid <= 0.985):
                continue
            if event_counts.get(cand.event, 0) >= MAX_PER_EVENT:
                continue
            event_counts[cand.event] = event_counts.get(cand.event, 0) + 1
            picks.append(cand)
            if len(picks) >= need:
                break
        if picks:
            log("picks: " + ", ".join(
                f"{c.symbol} mid={c.mid:.3f} spread={c.ask - c.bid:.3f} "
                f"vol24={c.volume24hr:.0f} ends_in={(c.ends_at - now) / 86400:.1f}d"
                for c in picks))
        else:
            log("picks: none")
        gross = sum(p.qty * (held[s].mid if s in held else 0.92)
                    for s, p in remaining.items())
        notional = equity * POSITION_FRAC
        bought = 0
        for cand in picks:
            if gross + notional > equity * MAX_GROSS_FRAC:
                log("gross cap reached; skipping further buys")
                break
            self.state.attempted[cand.symbol] = now
            ok = self.place({"symbol": cand.symbol, "side": "buy", "type": "market",
                             "notional": f"{notional:.2f}"},
                            f"favorite mid={cand.mid:.3f}")
            if ok:
                bought += 1
                gross += notional
                if not self.dry_run:
                    self.state.entries[cand.symbol] = {
                        "entry_mid": cand.mid, "event": cand.event, "ts": now}
            if not self.dry_run:
                self.state.save()
        if bought and not self.state.last_rotation and not self.dry_run:
            self.state.last_rotation = now  # seed time starts the rotation clock
            self.state.save()


def main() -> int:
    bot = Bot()
    run_once = os.environ.get("ONCE", "") == "1"
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "1800")))
    log(f"Calm Favorite Drift starting commit8={bot.commit8} once={run_once}")
    while True:
        try:
            bot.cycle()
        except Exception as exc:  # keep the loop alive across transient failures
            log(f"cycle error: {exc}")
            if run_once and os.environ.get("DRY_RUN", "") != "1":
                # A failed cron cycle should be visible, not silently green.
                print(f"cycle failed: {exc}", file=sys.stderr)
        if run_once:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
