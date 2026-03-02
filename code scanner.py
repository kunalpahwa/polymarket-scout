"""Core scanning logic: fetch political markets, find top holders, enrich profiles."""

import sqlite3
from api_client import PolymarketAPI
from database import (
    init_db, get_connection, start_scan_run, finish_scan_run,
    upsert_event, upsert_market, upsert_account, upsert_position,
    insert_top_holder,
)


def scan_political_markets(
    db_path: str = None,
    top_n: int = 10,
    include_closed: bool = False,
    include_geopolitics: bool = True,
    fetch_positions: bool = True,
    max_events: int | None = None,
    progress_callback=None,
):
    """
    Main scan pipeline:
    1. Fetch all political events/markets from Gamma API
    2. For each market, get top holders (up to top_n)
    3. For each unique holder, fetch their profile (join date, etc.)
    4. Optionally fetch each holder's full position list
    5. Store everything in SQLite
    """
    from database import DEFAULT_DB
    db_path = db_path or DEFAULT_DB

    init_db(db_path)
    conn = get_connection(db_path)
    api = PolymarketAPI()
    run_id = start_scan_run(conn)

    def log(msg):
        if progress_callback:
            progress_callback(msg)

    try:
        # Step 1: Fetch political events
        log("Fetching political events from Polymarket...")
        events = api.get_all_political_events(
            include_closed=include_closed,
            include_geopolitics=include_geopolitics
        )
        if max_events:
            events = events[:max_events]
        log(f"Found {len(events)} political events")

        # Step 2: Extract markets from events and store
        all_markets = []
        for event in events:
            upsert_event(conn, event)
            markets = event.get("markets", [])
            if not markets:
                continue
            for mkt in markets:
                cid = mkt.get("conditionId") or mkt.get("condition_id")
                if cid:
                    upsert_market(conn, mkt, event.get("id"))
                    all_markets.append(mkt)
        conn.commit()
        log(f"Indexed {len(all_markets)} markets across {len(events)} events")

        # Step 3: For each market, get top holders
        unique_wallets = set()
        markets_scanned = 0

        for i, mkt in enumerate(all_markets):
            cid = mkt.get("conditionId") or mkt.get("condition_id")
            question = mkt.get("question", "?")[:60]
            log(f"[{i+1}/{len(all_markets)}] Scanning holders for: {question}...")

            holders = api.get_market_holders(cid, max_holders=top_n)
            if not holders:
                markets_scanned += 1
                continue

            # holders can be a flat list or nested by outcome token
            wallet_sizes = {}
            for h in holders:
                wallet = h.get("proxyWallet") or h.get("proxy_wallet") or h.get("address") or h.get("wallet")
                if not wallet:
                    continue
                size = float(h.get("size", 0) or h.get("amount", 0) or h.get("position", 0) or 0)
                # Accumulate if same wallet appears for both outcomes
                wallet_sizes[wallet] = wallet_sizes.get(wallet, 0) + size

            # Sort by size, take top N
            top_holders = sorted(wallet_sizes.items(), key=lambda x: x[1], reverse=True)[:top_n]

            for wallet, size in top_holders:
                insert_top_holder(conn, cid, wallet, size, run_id)
                unique_wallets.add(wallet)

            markets_scanned += 1
            if markets_scanned % 10 == 0:
                conn.commit()

        conn.commit()
        log(f"Found {len(unique_wallets)} unique whale accounts across {markets_scanned} markets")

        # Step 4: Fetch profiles for all unique wallets
        log("Fetching account profiles (join dates, usernames, etc.)...")
        profiles_fetched = 0
        for i, wallet in enumerate(unique_wallets):
            if (i + 1) % 25 == 0:
                log(f"  Profiles: {i+1}/{len(unique_wallets)}")

            profile = api.get_profile(wallet)
            if profile:
                upsert_account(conn, profile, wallet)
            else:
                # Create minimal record
                upsert_account(conn, {}, wallet)
            profiles_fetched += 1

            if profiles_fetched % 20 == 0:
                conn.commit()

        conn.commit()
        log(f"Fetched {profiles_fetched} profiles")

        # Step 5: Optionally fetch positions for each wallet
        if fetch_positions:
            log("Fetching positions for whale accounts...")
            for i, wallet in enumerate(unique_wallets):
                if (i + 1) % 25 == 0:
                    log(f"  Positions: {i+1}/{len(unique_wallets)}")

                positions = api.get_all_user_positions(wallet)
                for pos in positions:
                    upsert_position(conn, pos, wallet)

                if (i + 1) % 10 == 0:
                    conn.commit()

            conn.commit()
            log(f"Fetched positions for {len(unique_wallets)} accounts")

        finish_scan_run(conn, run_id, markets_scanned, len(unique_wallets))
        log(f"Scan complete! Run ID: {run_id}")
        return run_id

    except Exception as e:
        conn.execute(
            "UPDATE scan_runs SET status='failed', completed_at=? WHERE id=?",
            (str(e), run_id)
        )
        conn.commit()
        raise
    finally:
        api.close()
        conn.close()


def quick_scan(db_path: str = None, top_n: int = 10, max_events: int = 20, progress_callback=None):
    """Quick scan - limited to top N events by volume, no position fetching."""
    return scan_political_markets(
        db_path=db_path,
        top_n=top_n,
        max_events=max_events,
        fetch_positions=False,
        progress_callback=progress_callback,
    )
