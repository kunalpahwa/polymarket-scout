"""Polymarket API client for Gamma (markets/profiles) and Data (positions/holders) APIs."""

import time
import httpx

GAMMA_BASE = "https://gamma-api.polymarket.com"
DATA_BASE = "https://data-api.polymarket.com"

# Category tag IDs
TAG_POLITICS = 2
TAG_GEOPOLITICS = 100265

# Rate limiting: public endpoints allow ~60 req/min
REQUEST_DELAY = 1.1  # seconds between requests (safe default)


class PolymarketAPI:
    def __init__(self, delay: float = REQUEST_DELAY):
        self.delay = delay
        self._last_request = 0.0
        self.client = httpx.Client(timeout=30.0, follow_redirects=True)

    def _throttle(self):
        elapsed = time.time() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request = time.time()

    def _get(self, base: str, path: str, params: dict | None = None) -> dict | list:
        self._throttle()
        url = f"{base}{path}"
        resp = self.client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    # ── Gamma API: Markets & Events ──────────────────────────────────

    def get_political_events(self, closed: bool = False, limit: int = 100, offset: int = 0) -> list[dict]:
        """Fetch political events (tag_id=2), sorted by 24h volume descending."""
        params = {
            "tag_id": TAG_POLITICS,
            "closed": str(closed).lower(),
            "order": "volume24hr",
            "ascending": "false",
            "limit": limit,
            "offset": offset,
        }
        return self._get(GAMMA_BASE, "/events", params)

    def get_geopolitical_events(self, closed: bool = False, limit: int = 100, offset: int = 0) -> list[dict]:
        """Fetch geopolitical events (tag_id=100265)."""
        params = {
            "tag_id": TAG_GEOPOLITICS,
            "closed": str(closed).lower(),
            "order": "volume24hr",
            "ascending": "false",
            "limit": limit,
            "offset": offset,
        }
        return self._get(GAMMA_BASE, "/events", params)

    def get_all_political_events(self, include_closed: bool = False, include_geopolitics: bool = True) -> list[dict]:
        """Paginate through all political (and optionally geopolitical) events."""
        all_events = []
        for fetch_fn in [self.get_political_events] + ([self.get_geopolitical_events] if include_geopolitics else []):
            offset = 0
            while True:
                batch = fetch_fn(closed=include_closed, limit=100, offset=offset)
                if not batch:
                    break
                all_events.extend(batch)
                if len(batch) < 100:
                    break
                offset += 100
        # Deduplicate by event id
        seen = set()
        deduped = []
        for e in all_events:
            eid = e.get("id")
            if eid not in seen:
                seen.add(eid)
                deduped.append(e)
        return deduped

    def get_markets_for_event(self, event_id: str) -> list[dict]:
        """Get all markets under a specific event."""
        params = {"event_id": event_id, "closed": "false"}
        return self._get(GAMMA_BASE, "/markets", params)

    def get_market(self, condition_id: str) -> dict | None:
        """Get a single market by condition ID."""
        results = self._get(GAMMA_BASE, "/markets", {"condition_id": condition_id})
        if results:
            return results[0] if isinstance(results, list) else results
        return None

    # ── Gamma API: Profiles ──────────────────────────────────────────

    def get_profile(self, wallet_address: str) -> dict | None:
        """Get public profile by wallet address. Returns createdAt, username, etc."""
        try:
            return self._get(GAMMA_BASE, f"/profiles/{wallet_address}")
        except httpx.HTTPStatusError:
            return None

    # ── Data API: Holders & Positions ────────────────────────────────

    def get_market_holders(self, condition_id: str, max_holders: int = 20) -> list[dict]:
        """Get top holders for a market by condition ID. Max 20 per token."""
        try:
            params = {"market": condition_id, "max": max_holders}
            result = self._get(DATA_BASE, "/holders", params)
            if isinstance(result, list):
                return result
            # Sometimes returns a dict with condition_id keys
            if isinstance(result, dict):
                holders = []
                for token_holders in result.values():
                    if isinstance(token_holders, list):
                        holders.extend(token_holders)
                return holders
            return []
        except httpx.HTTPStatusError:
            return []

    def get_user_positions(self, proxy_wallet: str, market: str | None = None,
                           event_id: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        """Get current positions for a user."""
        params = {"user": proxy_wallet, "limit": limit, "offset": offset, "sizeThreshold": 0}
        if market:
            params["market"] = market
        elif event_id:
            params["eventId"] = event_id
        try:
            return self._get(DATA_BASE, "/positions", params)
        except httpx.HTTPStatusError:
            return []

    def get_all_user_positions(self, proxy_wallet: str) -> list[dict]:
        """Paginate through all positions for a user."""
        all_positions = []
        offset = 0
        while True:
            batch = self.get_user_positions(proxy_wallet, limit=100, offset=offset)
            if not batch:
                break
            all_positions.extend(batch)
            if len(batch) < 100:
                break
            offset += 100
        return all_positions

    def get_user_activity(self, proxy_wallet: str, market: str | None = None,
                          activity_type: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        """Get on-chain activity for a user (trades, splits, merges, redemptions)."""
        params = {"user": proxy_wallet, "limit": limit, "offset": offset}
        if market:
            params["market"] = market
        if activity_type:
            params["type"] = activity_type
        try:
            return self._get(DATA_BASE, "/activity", params)
        except httpx.HTTPStatusError:
            return []

    def get_user_trades(self, proxy_wallet: str, limit: int = 100, offset: int = 0) -> list[dict]:
        """Get trades for a user."""
        return self.get_user_activity(proxy_wallet, activity_type="TRADE", limit=limit, offset=offset)

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
