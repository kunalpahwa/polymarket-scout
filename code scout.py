#!/usr/bin/env python3
"""
Polymarket Political Futures Scout - CLI

Scans Polymarket political prediction markets, identifies top holders (whales),
and builds a local database of accounts, positions, and win/loss records.

Usage:
    python scout.py scan [--full] [--top N] [--max-events N]
    python scout.py new-accounts [--days N]
    python scout.py whales [--min-positions N] [--sort pnl|size|positions]
    python scout.py account <wallet>
    python scout.py markets [--min-volume N]
    python scout.py market <condition_id>
    python scout.py export [--format csv|json]
    python scout.py stats
"""

import click
import json
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.text import Text

from database import init_db, get_connection, DEFAULT_DB

console = Console()


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%f+00:00", "%Y-%m-%dT%H:%M:%S+00:00"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _fmt_usd(val: float | None) -> str:
    if val is None:
        return "-"
    if abs(val) >= 1_000_000:
        return f"${val/1_000_000:,.1f}M"
    if abs(val) >= 1_000:
        return f"${val/1_000:,.1f}K"
    return f"${val:,.2f}"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "-"
    return f"{val:+.1f}%"


def _fmt_date(s: str | None) -> str:
    dt = _parse_dt(s)
    if not dt:
        return "unknown"
    return dt.strftime("%Y-%m-%d")


def _days_ago(s: str | None) -> str:
    dt = _parse_dt(s)
    if not dt:
        return "?"
    delta = datetime.now(timezone.utc) - dt
    days = delta.days
    if days == 0:
        return "today"
    if days == 1:
        return "1 day ago"
    return f"{days}d ago"


@click.group()
@click.option("--db", default=str(DEFAULT_DB), help="Path to SQLite database")
@click.pass_context
def cli(ctx, db):
    """Polymarket Political Futures Scout"""
    ctx.ensure_object(dict)
    ctx.obj["db"] = db


@cli.command()
@click.option("--full", is_flag=True, help="Full scan (all events + positions). Slower but complete.")
@click.option("--top", default=10, help="Number of top holders per market to track")
@click.option("--max-events", default=None, type=int, help="Limit number of events to scan (default: all)")
@click.option("--include-closed", is_flag=True, help="Include closed/resolved markets")
@click.pass_context
def scan(ctx, full, top, max_events, include_closed):
    """Scan Polymarket political markets and build the database."""
    from scanner import scan_political_markets, quick_scan

    db_path = ctx.obj["db"]

    def progress(msg):
        console.print(f"  [dim]{msg}[/dim]")

    if full:
        console.print(Panel("[bold]Full Scan[/bold] - Fetching all political markets, top holders, profiles, and positions.\nThis will take a while due to API rate limits.", title="Polymarket Scout"))
        run_id = scan_political_markets(
            db_path=db_path,
            top_n=top,
            include_closed=include_closed,
            fetch_positions=True,
            max_events=max_events,
            progress_callback=progress,
        )
    else:
        if not max_events:
            max_events = 50
        console.print(Panel(f"[bold]Quick Scan[/bold] - Top {max_events} political events, {top} holders each, no full positions.\nUse --full for complete data.", title="Polymarket Scout"))
        run_id = quick_scan(
            db_path=db_path,
            top_n=top,
            max_events=max_events,
            progress_callback=progress,
        )

    console.print(f"\n[green bold]Scan complete![/green bold] Run ID: {run_id}")
    console.print(f"Database: {db_path}")
    console.print("Run [bold]python scout.py stats[/bold] to see a summary.")


@cli.command("new-accounts")
@click.option("--days", default=30, help="Show accounts created in the last N days")
@click.option("--min-positions", default=1, type=int, help="Minimum number of tracked positions")
@click.option("--limit", default=50, help="Max accounts to show")
@click.pass_context
def new_accounts(ctx, days, min_positions, limit):
    """Show recently created accounts with political market activity."""
    conn = get_connection(ctx.obj["db"])
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    rows = conn.execute("""
        SELECT
            a.proxy_wallet,
            a.username,
            a.pseudonym,
            a.created_at,
            a.x_username,
            a.verified,
            COUNT(DISTINCT p.condition_id) as num_markets,
            SUM(p.current_value) as total_value,
            SUM(p.cash_pnl) as total_pnl,
            COUNT(DISTINCT mh.condition_id) as whale_markets
        FROM accounts a
        LEFT JOIN positions p ON p.proxy_wallet = a.proxy_wallet
        LEFT JOIN market_top_holders mh ON mh.proxy_wallet = a.proxy_wallet
        WHERE a.created_at >= ?
        GROUP BY a.proxy_wallet
        HAVING whale_markets >= ?
        ORDER BY a.created_at DESC
        LIMIT ?
    """, (cutoff, min_positions, limit)).fetchall()

    if not rows:
        console.print(f"[yellow]No accounts found created in the last {days} days with >= {min_positions} whale positions.[/yellow]")
        console.print("Try running [bold]python scout.py scan[/bold] first, or increase --days.")
        conn.close()
        return

    table = Table(title=f"New Accounts (last {days} days) with Political Market Activity")
    table.add_column("Created", style="cyan", no_wrap=True)
    table.add_column("Age", style="dim")
    table.add_column("Username", style="bold")
    table.add_column("Wallet", style="dim", max_width=14)
    table.add_column("Whale Mkts", justify="right")
    table.add_column("Total Mkts", justify="right")
    table.add_column("Portfolio", justify="right")
    table.add_column("PnL", justify="right")
    table.add_column("Verified", justify="center")
    table.add_column("X/Twitter", style="dim")

    for r in rows:
        pnl_style = "green" if (r["total_pnl"] or 0) >= 0 else "red"
        table.add_row(
            _fmt_date(r["created_at"]),
            _days_ago(r["created_at"]),
            r["username"] or r["pseudonym"] or "anon",
            r["proxy_wallet"][:12] + "...",
            str(r["whale_markets"]),
            str(r["num_markets"]),
            _fmt_usd(r["total_value"]),
            Text(_fmt_usd(r["total_pnl"]), style=pnl_style),
            "Y" if r["verified"] else "",
            r["x_username"] or "",
        )

    console.print(table)
    console.print(f"\n[dim]Showing {len(rows)} accounts. Use --days and --min-positions to filter.[/dim]")
    conn.close()


@cli.command()
@click.option("--min-positions", default=2, type=int, help="Minimum whale market appearances")
@click.option("--sort", type=click.Choice(["pnl", "size", "positions", "created"]), default="positions")
@click.option("--limit", default=30, help="Max accounts to show")
@click.pass_context
def whales(ctx, min_positions, sort, limit):
    """Show top whale accounts across political markets."""
    conn = get_connection(ctx.obj["db"])

    sort_col = {
        "pnl": "total_pnl DESC",
        "size": "total_value DESC",
        "positions": "whale_markets DESC",
        "created": "a.created_at DESC",
    }[sort]

    rows = conn.execute(f"""
        SELECT
            a.proxy_wallet,
            a.username,
            a.pseudonym,
            a.created_at,
            a.x_username,
            a.verified,
            COUNT(DISTINCT mh.condition_id) as whale_markets,
            COALESCE(SUM(p.current_value), 0) as total_value,
            COALESCE(SUM(p.cash_pnl), 0) as total_pnl,
            COALESCE(SUM(p.initial_value), 0) as total_invested,
            COUNT(DISTINCT p.condition_id) as total_positions,
            SUM(CASE WHEN p.cash_pnl > 0 THEN 1 ELSE 0 END) as wins,
            SUM(CASE WHEN p.cash_pnl < 0 THEN 1 ELSE 0 END) as losses
        FROM accounts a
        INNER JOIN market_top_holders mh ON mh.proxy_wallet = a.proxy_wallet
        LEFT JOIN positions p ON p.proxy_wallet = a.proxy_wallet
        GROUP BY a.proxy_wallet
        HAVING whale_markets >= ?
        ORDER BY {sort_col}
        LIMIT ?
    """, (min_positions, limit)).fetchall()

    if not rows:
        console.print("[yellow]No whale accounts found. Run a scan first.[/yellow]")
        conn.close()
        return

    table = Table(title="Political Market Whales")
    table.add_column("#", style="dim", justify="right")
    table.add_column("Username", style="bold")
    table.add_column("Created", style="cyan")
    table.add_column("Age", style="dim")
    table.add_column("Whale Mkts", justify="right", style="magenta")
    table.add_column("Total Pos", justify="right")
    table.add_column("Invested", justify="right")
    table.add_column("Value", justify="right")
    table.add_column("PnL", justify="right")
    table.add_column("W/L", justify="right")
    table.add_column("Wallet", style="dim", max_width=14)

    for i, r in enumerate(rows, 1):
        pnl_style = "green" if r["total_pnl"] >= 0 else "red"
        wins = r["wins"] or 0
        losses = r["losses"] or 0
        table.add_row(
            str(i),
            r["username"] or r["pseudonym"] or "anon",
            _fmt_date(r["created_at"]),
            _days_ago(r["created_at"]),
            str(r["whale_markets"]),
            str(r["total_positions"]),
            _fmt_usd(r["total_invested"]),
            _fmt_usd(r["total_value"]),
            Text(_fmt_usd(r["total_pnl"]), style=pnl_style),
            f"{wins}W/{losses}L",
            r["proxy_wallet"][:12] + "...",
        )

    console.print(table)
    conn.close()


@cli.command()
@click.argument("wallet")
@click.pass_context
def account(ctx, wallet):
    """Show detailed info for a specific account (by wallet address or partial match)."""
    conn = get_connection(ctx.obj["db"])

    # Support partial wallet match
    if len(wallet) < 42:
        row = conn.execute(
            "SELECT * FROM accounts WHERE proxy_wallet LIKE ? LIMIT 1",
            (f"%{wallet}%",)
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM accounts WHERE proxy_wallet = ?", (wallet,)).fetchone()

    if not row:
        console.print(f"[red]Account not found: {wallet}[/red]")
        conn.close()
        return

    # Profile info
    console.print(Panel(
        f"[bold]{row['username'] or row['pseudonym'] or 'Anonymous'}[/bold]\n"
        f"Wallet: {row['proxy_wallet']}\n"
        f"Created: {_fmt_date(row['created_at'])} ({_days_ago(row['created_at'])})\n"
        f"X/Twitter: {row['x_username'] or 'N/A'}\n"
        f"Verified: {'Yes' if row['verified'] else 'No'}\n"
        f"Bio: {row['bio'] or 'N/A'}",
        title="Account Profile"
    ))

    # Positions
    positions = conn.execute("""
        SELECT p.*, m.question, m.event_id
        FROM positions p
        LEFT JOIN markets m ON m.condition_id = p.condition_id
        WHERE p.proxy_wallet = ?
        ORDER BY p.current_value DESC
    """, (row["proxy_wallet"],)).fetchall()

    if positions:
        table = Table(title=f"Positions ({len(positions)} total)")
        table.add_column("Market", max_width=50)
        table.add_column("Side", style="bold")
        table.add_column("Size", justify="right")
        table.add_column("Avg Price", justify="right")
        table.add_column("Cur Price", justify="right")
        table.add_column("Value", justify="right")
        table.add_column("PnL", justify="right")
        table.add_column("PnL %", justify="right")

        total_value = 0
        total_pnl = 0
        for p in positions:
            pnl_style = "green" if (p["cash_pnl"] or 0) >= 0 else "red"
            title = p["question"] or p["market_title"] or p["condition_id"][:20]
            table.add_row(
                title[:50],
                p["outcome"] or "?",
                f"{p['size']:.1f}",
                f"${p['avg_price']:.3f}" if p['avg_price'] else "-",
                f"${p['cur_price']:.3f}" if p['cur_price'] else "-",
                _fmt_usd(p["current_value"]),
                Text(_fmt_usd(p["cash_pnl"]), style=pnl_style),
                Text(_fmt_pct(p["percent_pnl"]), style=pnl_style),
            )
            total_value += p["current_value"] or 0
            total_pnl += p["cash_pnl"] or 0

        console.print(table)
        pnl_style = "green" if total_pnl >= 0 else "red"
        console.print(f"  Total Value: [bold]{_fmt_usd(total_value)}[/bold]  |  Total PnL: [{pnl_style}]{_fmt_usd(total_pnl)}[/{pnl_style}]")
    else:
        console.print("[dim]No positions stored. Run a full scan (--full) to fetch positions.[/dim]")

    # Whale appearances
    appearances = conn.execute("""
        SELECT mh.condition_id, mh.position_size, m.question
        FROM market_top_holders mh
        LEFT JOIN markets m ON m.condition_id = mh.condition_id
        WHERE mh.proxy_wallet = ?
        ORDER BY mh.position_size DESC
    """, (row["proxy_wallet"],)).fetchall()

    if appearances:
        console.print()
        table = Table(title="Top Holder Appearances")
        table.add_column("Market", max_width=60)
        table.add_column("Position Size", justify="right")

        for a in appearances:
            table.add_row(
                (a["question"] or a["condition_id"])[:60],
                f"{a['position_size']:.1f}",
            )
        console.print(table)

    conn.close()


@cli.command()
@click.option("--min-volume", default=0, type=float, help="Minimum volume in USD")
@click.option("--limit", default=50, help="Max markets to show")
@click.pass_context
def markets(ctx, min_volume, limit):
    """List tracked political markets."""
    conn = get_connection(ctx.obj["db"])
    rows = conn.execute("""
        SELECT m.*, e.title as event_title,
               COUNT(DISTINCT mh.proxy_wallet) as tracked_whales
        FROM markets m
        LEFT JOIN events e ON e.event_id = m.event_id
        LEFT JOIN market_top_holders mh ON mh.condition_id = m.condition_id
        WHERE m.volume >= ?
        GROUP BY m.condition_id
        ORDER BY m.volume DESC
        LIMIT ?
    """, (min_volume, limit)).fetchall()

    if not rows:
        console.print("[yellow]No markets in database. Run a scan first.[/yellow]")
        conn.close()
        return

    table = Table(title="Political Markets")
    table.add_column("#", style="dim", justify="right")
    table.add_column("Market", max_width=55)
    table.add_column("Yes", justify="right", style="green")
    table.add_column("No", justify="right", style="red")
    table.add_column("Volume", justify="right")
    table.add_column("Whales", justify="right", style="magenta")
    table.add_column("Active", justify="center")

    for i, r in enumerate(rows, 1):
        table.add_row(
            str(i),
            (r["question"] or "?")[:55],
            f"{r['last_price_yes']:.0%}" if r["last_price_yes"] else "-",
            f"{r['last_price_no']:.0%}" if r["last_price_no"] else "-",
            _fmt_usd(r["volume"]),
            str(r["tracked_whales"]),
            "Y" if r["active"] else "N",
        )

    console.print(table)
    conn.close()


@cli.command()
@click.argument("condition_id")
@click.pass_context
def market(ctx, condition_id):
    """Show details and top holders for a specific market."""
    conn = get_connection(ctx.obj["db"])

    # Support partial match
    if len(condition_id) < 66:
        row = conn.execute(
            "SELECT * FROM markets WHERE condition_id LIKE ? LIMIT 1",
            (f"%{condition_id}%",)
        ).fetchone()
    else:
        row = conn.execute("SELECT * FROM markets WHERE condition_id = ?", (condition_id,)).fetchone()

    if not row:
        console.print(f"[red]Market not found: {condition_id}[/red]")
        conn.close()
        return

    console.print(Panel(
        f"[bold]{row['question']}[/bold]\n"
        f"Condition ID: {row['condition_id']}\n"
        f"Yes: {row['last_price_yes']:.0%}  |  No: {row['last_price_no']:.0%}\n"
        f"Volume: {_fmt_usd(row['volume'])}  |  Liquidity: {_fmt_usd(row['liquidity'])}\n"
        f"Active: {'Yes' if row['active'] else 'No'}" if row['last_price_yes'] else
        f"[bold]{row['question']}[/bold]\n"
        f"Condition ID: {row['condition_id']}\n"
        f"Volume: {_fmt_usd(row['volume'])}  |  Active: {'Yes' if row['active'] else 'No'}",
        title="Market Details"
    ))

    holders = conn.execute("""
        SELECT mh.proxy_wallet, mh.position_size,
               a.username, a.pseudonym, a.created_at, a.verified
        FROM market_top_holders mh
        LEFT JOIN accounts a ON a.proxy_wallet = mh.proxy_wallet
        WHERE mh.condition_id = ?
        ORDER BY mh.position_size DESC
    """, (row["condition_id"],)).fetchall()

    if holders:
        table = Table(title="Top Holders")
        table.add_column("#", style="dim", justify="right")
        table.add_column("Username", style="bold")
        table.add_column("Acct Created", style="cyan")
        table.add_column("Age", style="dim")
        table.add_column("Position Size", justify="right")
        table.add_column("Verified", justify="center")
        table.add_column("Wallet", style="dim", max_width=14)

        for i, h in enumerate(holders, 1):
            table.add_row(
                str(i),
                h["username"] or h["pseudonym"] or "anon",
                _fmt_date(h["created_at"]),
                _days_ago(h["created_at"]),
                f"{h['position_size']:.1f}",
                "Y" if h["verified"] else "",
                h["proxy_wallet"][:12] + "...",
            )
        console.print(table)

    conn.close()


@cli.command()
@click.pass_context
def stats(ctx):
    """Show database statistics."""
    conn = get_connection(ctx.obj["db"])

    try:
        events_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        markets_count = conn.execute("SELECT COUNT(*) FROM markets").fetchone()[0]
        accounts_count = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        positions_count = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
        holder_entries = conn.execute("SELECT COUNT(*) FROM market_top_holders").fetchone()[0]
        last_scan = conn.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        console.print("[yellow]Database appears empty. Run a scan first:[/yellow]")
        console.print("  python scout.py scan")
        conn.close()
        return

    # Account age distribution
    now_iso = datetime.now(timezone.utc).isoformat()
    age_buckets = {}
    for label, days in [("<7d", 7), ("7-30d", 30), ("30-90d", 90), ("90-180d", 180), ("180d-1y", 365), (">1y", 9999)]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        if label == "<7d":
            count = conn.execute("SELECT COUNT(*) FROM accounts WHERE created_at >= ?", (cutoff,)).fetchone()[0]
        elif label == ">1y":
            cutoff_1y = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
            count = conn.execute("SELECT COUNT(*) FROM accounts WHERE created_at < ?", (cutoff_1y,)).fetchone()[0]
        else:
            prev_days = {"7-30d": 7, "30-90d": 30, "90-180d": 90, "180d-1y": 180}[label]
            prev_cutoff = (datetime.now(timezone.utc) - timedelta(days=prev_days)).isoformat()
            count = conn.execute(
                "SELECT COUNT(*) FROM accounts WHERE created_at < ? AND created_at >= ?",
                (prev_cutoff, cutoff)
            ).fetchone()[0]
        age_buckets[label] = count

    console.print(Panel(
        f"Events:           {events_count}\n"
        f"Markets:          {markets_count}\n"
        f"Accounts tracked: {accounts_count}\n"
        f"Positions:        {positions_count}\n"
        f"Holder entries:   {holder_entries}\n"
        f"\n"
        f"Last scan: {last_scan['started_at'] if last_scan else 'never'} ({last_scan['status'] if last_scan else 'n/a'})",
        title="Database Stats"
    ))

    if accounts_count > 0:
        table = Table(title="Account Age Distribution")
        table.add_column("Age Bucket")
        table.add_column("Count", justify="right")
        table.add_column("Bar")
        max_count = max(age_buckets.values()) if age_buckets.values() else 1
        for label, count in age_buckets.items():
            bar_len = int((count / max_count) * 30) if max_count > 0 else 0
            table.add_row(label, str(count), "#" * bar_len)
        console.print(table)

    conn.close()


@cli.command()
@click.option("--format", "fmt", type=click.Choice(["csv", "json"]), default="csv")
@click.option("--output", "-o", default=None, help="Output file (default: stdout)")
@click.pass_context
def export(ctx, fmt, output):
    """Export whale account data to CSV or JSON."""
    conn = get_connection(ctx.obj["db"])

    rows = conn.execute("""
        SELECT
            a.proxy_wallet,
            a.username,
            a.pseudonym,
            a.created_at,
            a.x_username,
            a.verified,
            COUNT(DISTINCT mh.condition_id) as whale_market_count,
            COALESCE(SUM(p.current_value), 0) as total_value,
            COALESCE(SUM(p.cash_pnl), 0) as total_pnl,
            COALESCE(SUM(p.initial_value), 0) as total_invested,
            COUNT(DISTINCT p.condition_id) as total_positions
        FROM accounts a
        INNER JOIN market_top_holders mh ON mh.proxy_wallet = a.proxy_wallet
        LEFT JOIN positions p ON p.proxy_wallet = a.proxy_wallet
        GROUP BY a.proxy_wallet
        ORDER BY whale_market_count DESC
    """).fetchall()

    if not rows:
        console.print("[yellow]No data to export.[/yellow]")
        conn.close()
        return

    columns = ["proxy_wallet", "username", "pseudonym", "created_at", "x_username",
               "verified", "whale_market_count", "total_value", "total_pnl",
               "total_invested", "total_positions"]

    data = [dict(r) for r in rows]

    out = open(output, "w", newline="") if output else sys.stdout

    if fmt == "csv":
        writer = csv.DictWriter(out, fieldnames=columns)
        writer.writeheader()
        writer.writerows(data)
    else:
        json.dump(data, out, indent=2, default=str)
        out.write("\n")

    if output:
        out.close()
        console.print(f"[green]Exported {len(data)} accounts to {output}[/green]")
    conn.close()


if __name__ == "__main__":
    init_db()
    cli()
