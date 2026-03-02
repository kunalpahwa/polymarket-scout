"""SQLite database layer for Polymarket Scout."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).parent / "polymarket_scout.db"


def get_connection(db_path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: str | Path = DEFAULT_DB):
    conn = get_connection(db_path)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS scan_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT NOT NULL,
        completed_at TEXT,
        markets_scanned INTEGER DEFAULT 0,
        accounts_found INTEGER DEFAULT 0,
        status TEXT DEFAULT 'running'
    );

    CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY,
        title TEXT,
        slug TEXT,
        category TEXT,
        active INTEGER DEFAULT 1,
        volume REAL DEFAULT 0,
        liquidity REAL DEFAULT 0,
        start_date TEXT,
        end_date TEXT,
        first_seen_at TEXT,
        last_updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS markets (
        condition_id TEXT PRIMARY KEY,
        event_id TEXT REFERENCES events(event_id),
        question TEXT,
        slug TEXT,
        outcome_yes TEXT,
        outcome_no TEXT,
        active INTEGER DEFAULT 1,
        volume REAL DEFAULT 0,
        liquidity REAL DEFAULT 0,
        last_price_yes REAL,
        last_price_no REAL,
        first_seen_at TEXT,
        last_updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS accounts (
        proxy_wallet TEXT PRIMARY KEY,
        username TEXT,
        pseudonym TEXT,
        profile_image TEXT,
        bio TEXT,
        x_username TEXT,
        verified INTEGER DEFAULT 0,
        created_at TEXT,
        first_seen_at TEXT,
        last_updated_at TEXT
    );

    CREATE TABLE IF NOT EXISTS positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        proxy_wallet TEXT NOT NULL REFERENCES accounts(proxy_wallet),
        condition_id TEXT NOT NULL REFERENCES markets(condition_id),
        outcome TEXT,
        outcome_index INTEGER,
        size REAL DEFAULT 0,
        avg_price REAL DEFAULT 0,
        initial_value REAL DEFAULT 0,
        current_value REAL DEFAULT 0,
        cash_pnl REAL DEFAULT 0,
        percent_pnl REAL DEFAULT 0,
        realized_pnl REAL DEFAULT 0,
        cur_price REAL DEFAULT 0,
        redeemable INTEGER DEFAULT 0,
        market_title TEXT,
        market_slug TEXT,
        last_updated_at TEXT,
        UNIQUE(proxy_wallet, condition_id, outcome)
    );

    CREATE TABLE IF NOT EXISTS market_top_holders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        condition_id TEXT NOT NULL,
        proxy_wallet TEXT NOT NULL,
        position_size REAL DEFAULT 0,
        scan_run_id INTEGER REFERENCES scan_runs(id),
        recorded_at TEXT,
        UNIQUE(condition_id, proxy_wallet, scan_run_id)
    );

    CREATE INDEX IF NOT EXISTS idx_accounts_created_at ON accounts(created_at);
    CREATE INDEX IF NOT EXISTS idx_positions_wallet ON positions(proxy_wallet);
    CREATE INDEX IF NOT EXISTS idx_positions_market ON positions(condition_id);
    CREATE INDEX IF NOT EXISTS idx_market_top_holders_market ON market_top_holders(condition_id);
    CREATE INDEX IF NOT EXISTS idx_market_top_holders_wallet ON market_top_holders(proxy_wallet);
    CREATE INDEX IF NOT EXISTS idx_markets_event ON markets(event_id);
    """)
    conn.commit()
    conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Scan Runs ────────────────────────────────────────────────────────

def start_scan_run(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        "INSERT INTO scan_runs (started_at, status) VALUES (?, 'running')",
        (_now(),)
    )
    conn.commit()
    return cur.lastrowid


def finish_scan_run(conn: sqlite3.Connection, run_id: int, markets_scanned: int, accounts_found: int):
    conn.execute(
        "UPDATE scan_runs SET completed_at=?, markets_scanned=?, accounts_found=?, status='completed' WHERE id=?",
        (_now(), markets_scanned, accounts_found, run_id)
    )
    conn.commit()


# ── Events ───────────────────────────────────────────────────────────

def upsert_event(conn: sqlite3.Connection, event: dict):
    now = _now()
    conn.execute("""
        INSERT INTO events (event_id, title, slug, category, active, volume, liquidity, start_date, end_date, first_seen_at, last_updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(event_id) DO UPDATE SET
            title=excluded.title, slug=excluded.slug, active=excluded.active,
            volume=excluded.volume, liquidity=excluded.liquidity,
            start_date=excluded.start_date, end_date=excluded.end_date,
            last_updated_at=excluded.last_updated_at
    """, (
        event.get("id"), event.get("title"), event.get("slug"),
        event.get("category", "politics"), 1 if not event.get("closed") else 0,
        float(event.get("volume", 0) or 0), float(event.get("liquidity", 0) or 0),
        event.get("startDate"), event.get("endDate"), now, now
    ))


# ── Markets ──────────────────────────────────────────────────────────

def upsert_market(conn: sqlite3.Connection, market: dict, event_id: str | None = None):
    now = _now()
    cid = market.get("conditionId") or market.get("condition_id")
    eid = event_id or market.get("eventId") or market.get("event_id")
    outcomes = market.get("outcomes", "")
    if isinstance(outcomes, list):
        outcome_yes = outcomes[0] if len(outcomes) > 0 else "Yes"
        outcome_no = outcomes[1] if len(outcomes) > 1 else "No"
    elif isinstance(outcomes, str):
        parts = outcomes.strip("[]").replace('"', '').split(",")
        outcome_yes = parts[0].strip() if len(parts) > 0 else "Yes"
        outcome_no = parts[1].strip() if len(parts) > 1 else "No"
    else:
        outcome_yes, outcome_no = "Yes", "No"

    prices = market.get("outcomePrices", "")
    if isinstance(prices, list):
        price_yes = float(prices[0]) if len(prices) > 0 else None
        price_no = float(prices[1]) if len(prices) > 1 else None
    elif isinstance(prices, str) and prices:
        parts = prices.strip("[]").replace('"', '').split(",")
        price_yes = float(parts[0].strip()) if len(parts) > 0 and parts[0].strip() else None
        price_no = float(parts[1].strip()) if len(parts) > 1 and parts[1].strip() else None
    else:
        price_yes, price_no = None, None

    conn.execute("""
        INSERT INTO markets (condition_id, event_id, question, slug, outcome_yes, outcome_no, active,
                             volume, liquidity, last_price_yes, last_price_no, first_seen_at, last_updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(condition_id) DO UPDATE SET
            question=excluded.question, slug=excluded.slug,
            active=excluded.active, volume=excluded.volume, liquidity=excluded.liquidity,
            last_price_yes=excluded.last_price_yes, last_price_no=excluded.last_price_no,
            last_updated_at=excluded.last_updated_at
    """, (
        cid, eid,
        market.get("question") or market.get("title"),
        market.get("slug"),
        outcome_yes, outcome_no,
        1 if not market.get("closed") else 0,
        float(market.get("volume", 0) or 0),
        float(market.get("liquidity", 0) or 0),
        price_yes, price_no, now, now
    ))


# ── Accounts ─────────────────────────────────────────────────────────

def upsert_account(conn: sqlite3.Connection, profile: dict, proxy_wallet: str):
    now = _now()
    created_at = profile.get("createdAt") or profile.get("created_at")
    conn.execute("""
        INSERT INTO accounts (proxy_wallet, username, pseudonym, profile_image, bio, x_username, verified, created_at, first_seen_at, last_updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(proxy_wallet) DO UPDATE SET
            username=COALESCE(excluded.username, accounts.username),
            pseudonym=COALESCE(excluded.pseudonym, accounts.pseudonym),
            profile_image=COALESCE(excluded.profile_image, accounts.profile_image),
            bio=COALESCE(excluded.bio, accounts.bio),
            x_username=COALESCE(excluded.x_username, accounts.x_username),
            verified=excluded.verified,
            created_at=COALESCE(excluded.created_at, accounts.created_at),
            last_updated_at=excluded.last_updated_at
    """, (
        proxy_wallet,
        profile.get("name") or profile.get("username"),
        profile.get("pseudonym"),
        profile.get("profileImage") or profile.get("profile_image"),
        profile.get("bio"),
        profile.get("xUsername") or profile.get("x_username"),
        1 if profile.get("verifiedBadge") else 0,
        created_at, now, now
    ))


# ── Positions ────────────────────────────────────────────────────────

def upsert_position(conn: sqlite3.Connection, pos: dict, proxy_wallet: str):
    now = _now()
    condition_id = pos.get("conditionId") or pos.get("condition_id") or pos.get("market")
    conn.execute("""
        INSERT INTO positions (proxy_wallet, condition_id, outcome, outcome_index, size, avg_price,
                               initial_value, current_value, cash_pnl, percent_pnl, realized_pnl,
                               cur_price, redeemable, market_title, market_slug, last_updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(proxy_wallet, condition_id, outcome) DO UPDATE SET
            size=excluded.size, avg_price=excluded.avg_price,
            initial_value=excluded.initial_value, current_value=excluded.current_value,
            cash_pnl=excluded.cash_pnl, percent_pnl=excluded.percent_pnl,
            realized_pnl=excluded.realized_pnl, cur_price=excluded.cur_price,
            redeemable=excluded.redeemable, last_updated_at=excluded.last_updated_at
    """, (
        proxy_wallet, condition_id,
        pos.get("outcome"), pos.get("outcomeIndex"),
        float(pos.get("size", 0) or 0),
        float(pos.get("avgPrice", 0) or 0),
        float(pos.get("initialValue", 0) or 0),
        float(pos.get("currentValue", 0) or 0),
        float(pos.get("cashPnl", 0) or 0),
        float(pos.get("percentPnl", 0) or 0),
        float(pos.get("realizedPnl", 0) or 0),
        float(pos.get("curPrice", 0) or 0),
        1 if pos.get("redeemable") else 0,
        pos.get("title"), pos.get("slug"), now
    ))


# ── Top Holders ──────────────────────────────────────────────────────

def insert_top_holder(conn: sqlite3.Connection, condition_id: str, proxy_wallet: str,
                      position_size: float, scan_run_id: int):
    now = _now()
    conn.execute("""
        INSERT OR IGNORE INTO market_top_holders (condition_id, proxy_wallet, position_size, scan_run_id, recorded_at)
        VALUES (?, ?, ?, ?, ?)
    """, (condition_id, proxy_wallet, position_size, scan_run_id, now))
