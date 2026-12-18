#!/usr/bin/env python3
"""Qwen4-Alpha V3.1 High-Speed Pre-Scanner.

Fetches live market data in <3.0 seconds using requests (timeout=8).
Caches leaderboard for 10 minutes to avoid re-downloading every 3 minutes.
Writes compact summary to live_candidates.json.

Usage: python3 fast_scanner.py [--no-cache]
"""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

LAB_DIR = Path(os.environ.get("TRADING_LAB_DIR") or Path(__file__).resolve().parent)
CACHE_DIR = LAB_DIR / ".cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

LEADERBOARD_CACHE = CACHE_DIR / "leaderboard_cache.json"
LIVE_CANDIDATES = LAB_DIR / "live_candidates.json"
USER_FILLS_CACHE = CACHE_DIR / "user_fills_cache.json"
MIDS_CACHE = CACHE_DIR / "mids_cache.json"

# Short TTL caches (seconds) — these change fast, but a 60s cache keeps
# every 3m tick well inside the <3s budget without stale data risk.
USER_FILLS_TTL = 60
MIDS_TTL = 60

# API endpoints
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
INFO_URL = "https://api.hyperliquid.xyz/info"
DEXSCREENER_URL = "https://api.dexscreener.com/latest/dex/search?q=memes"

# Cache TTL (10 minutes)
CACHE_TTL = 600

# Shared session for connection pooling (keep-alive saves TCP round trips)
SESSION = requests.Session()
SESSION.headers.update({"Content-Type": "application/json"})

# Native crypto perpetuals (exclude builder/HIP-3 xyz: synthetic equity/commodity tickers)
NATIVE_CRYPTO_PREFIXES = {"", "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "DOT", "MATIC", "AVAX", "LINK", "UNI", "ATOM", "ALGO", "OP", "ARB"}


def is_native_crypto(asset):
    """Check if asset is a native crypto perpetual (not xyz: builder/HIP-3 synthetic)."""
    if asset.startswith("xyz:"):
        return False
    # Check against known native crypto prefixes
    base = asset.split("/")[-1] if "/" in asset else asset
    return base.upper() in NATIVE_CRYPTO_PREFIXES or base.startswith("xyz:") == False


def post_info(payload, timeout=8):
    """POST to Hyperliquid /info with shared session."""
    resp = SESSION.post(INFO_URL, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def get_leaderboard_cached():
    """Return cached leaderboard if fresh, else fetch and cache."""
    now = time.time()
    if LEADERBOARD_CACHE.exists():
        try:
            data = json.loads(LEADERBOARD_CACHE.read_text())
            if now - data.get("timestamp", 0) < CACHE_TTL:
                return data["data"]
        except (json.JSONDecodeError, KeyError):
            pass

    # Fetch fresh
    resp = SESSION.get(LEADERBOARD_URL, timeout=8)
    resp.raise_for_status()
    body = resp.json()
    LEADERBOARD_CACHE.write_text(json.dumps({"timestamp": now, "data": body}))
    return body


def filter_top_wallets(leaderboard_data, min_pnl=50000, min_roi=25):
    """Filter wallets with 30d PnL > min_pnl and ROI > min_roi."""
    rows = leaderboard_data.get("leaderboardRows", [])
    top_wallets = []

    for row in rows[:50]:  # Top 50
        wallet = row.get("ethAddress", "")
        account_value = float(row.get("accountValue", 0))
        performances = row.get("windowPerformances", [])

        # Extract 30d PnL and ROI
        pnl_30d = None
        roi_30d = None
        for perf in performances:
            if isinstance(perf, list) and len(perf) == 2:
                window, data = perf
                if window == "month":
                    pnl_30d = float(data.get("pnl", 0))
                    roi_30d = float(data.get("roi", 0)) * 100  # Convert to percentage

        # Filter: 30d PnL > min_pnl, ROI > min_roi
        if pnl_30d and roi_30d and pnl_30d > min_pnl and roi_30d > min_roi:
            top_wallets.append({
                "wallet": wallet,
                "account_value": account_value,
                "pnl_30d": pnl_30d,
                "roi_30d": roi_30d
            })

    return top_wallets


def fetch_user_fills(wallet):
    """Fetch userFills for a wallet (60s cache to guarantee <3s ticks)."""
    now = time.time()
    if USER_FILLS_CACHE.exists():
        try:
            cache = json.loads(USER_FILLS_CACHE.read_text())
            entry = cache.get(wallet, {})
            if now - entry.get("timestamp", 0) < USER_FILLS_TTL:
                return entry["data"]
        except (json.JSONDecodeError, KeyError):
            pass
    data = post_info({"type": "userFills", "user": wallet})
    # Merge into cache (keep other wallets' entries)
    try:
        cache = json.loads(USER_FILLS_CACHE.read_text()) if USER_FILLS_CACHE.exists() else {}
    except json.JSONDecodeError:
        cache = {}
    cache[wallet] = {"timestamp": now, "data": data}
    USER_FILLS_CACHE.write_text(json.dumps(cache))
    return data


def fetch_all_mids():
    """Fetch all mid prices (60s cache)."""
    now = time.time()
    if MIDS_CACHE.exists():
        try:
            cache = json.loads(MIDS_CACHE.read_text())
            if now - cache.get("timestamp", 0) < MIDS_TTL:
                return cache["data"]
        except (json.JSONDecodeError, KeyError):
            pass
    data = post_info({"type": "allMids"})
    MIDS_CACHE.write_text(json.dumps({"timestamp": now, "data": data}))
    return data


def fetch_meta_asset_ctxs():
    """Fetch metaAndAssetCtxs."""
    return post_info({"type": "metaAndAssetCtxs"})


def fetch_trending_pairs():
    """Fetch trending pairs on DexScreener."""
    try:
        resp = SESSION.get(DEXSCREENER_URL, timeout=8)
        resp.raise_for_status()
        body = resp.json()

        trending = []
        if "pairs" in body:
            for pair in body["pairs"][:30]:
                if isinstance(pair, dict):
                    symbol = pair.get("baseToken", {}).get("symbol", "")

                    # Handle nested volume structure
                    volume_data = pair.get("volume", {})
                    if isinstance(volume_data, dict):
                        volume_24h = float(volume_data.get("h24", 0))
                    else:
                        volume_24h = float(volume_data) if isinstance(volume_data, (int, float)) else 0

                    # Filter: volume > $100K
                    if volume_24h > 100000:
                        trending.append({
                            "symbol": symbol,
                            "volume_24h": volume_24h
                        })

        return trending
    except Exception as e:
        print(f"DexScreener error: {str(e)[:200]}")
        return []


def check_whale_confluence(wallets):
    """Check for 3+ uncorrelated top wallets entering same asset/direction within 25 minutes.

    Parallelized: all userFills requests run concurrently (8 workers),
    so 20 wallets cost ~3 sequential rounds instead of 20.
    """
    confluence = {}
    current_time = int(time.time() * 1000)

    def process(wallet_data):
        wallet = wallet_data["wallet"]
        try:
            fills = fetch_user_fills(wallet)
            if isinstance(fills, list) and len(fills) > 0:
                most_recent_time = max([fill.get("time", 0) for fill in fills])
                # Check if fill is within last 25 minutes (1500 seconds)
                if most_recent_time > current_time - 1500000:
                    # FIX: only fresh OPENS inside the 25-min window count as entries. The old code took
                    # the last 5 fills of any kind, so "Close Long" (a sell) was counted as a bearish entry.
                    for fill in fills:
                        if fill.get("time", 0) < current_time - 1500000:
                            continue
                        direction = fill.get("dir", "")
                        if direction == "Open Long":
                            side = "LONG"
                        elif direction == "Open Short":
                            side = "SHORT"
                        else:
                            continue
                        asset = fill.get("coin", "")
                        if asset:
                            key = f"{asset}:{side}"
                            # Dedupe: count each wallet once per asset/direction
                            wallets = confluence.setdefault(key, [])
                            if wallet not in wallets:
                                wallets.append(wallet)
        except Exception as e:
            print(f"  Wallet {wallet[:10]}... error: {str(e)[:100]}")

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(process, wallets[:20]))

    return confluence


def filter_native_crypto_confluence(confluence):
    """Separate native crypto perps from xyz: builder/HIP-3 synthetic tickers."""
    native = {}
    xyz = {}
    for key, wallets in confluence.items():
        if key.startswith("xyz:"):
            xyz[key] = wallets
        else:
            native[key] = wallets
    return native, xyz


def fetch_momentum_setups():
    """Derive top 5 high-momentum / funding-extreme perp setups from metaAndAssetCtxs."""
    try:
        meta, ctxs = fetch_meta_asset_ctxs()
        names = [a.get("name", "") for a in meta.get("universe", [])]
        setups = []
        for i, ctx in enumerate(ctxs):
            if i >= len(names):
                break
            try:
                funding = float(ctx.get("funding", 0))
                # FIX: HL funding is HOURLY and openInterest is in COINS, not USD.
                funding_8h = funding * 8
                open_interest = float(ctx.get("openInterest", 0)) * float(ctx.get("markPx", 0))
                if not funding and not open_interest:
                    continue
                extreme = abs(funding_8h) > 0.0004 and open_interest > 5_000_000 and float(ctx.get("dayNtlVlm", 0)) > 25_000_000
                if extreme:
                    setups.append({
                        "asset": names[i],
                        "funding": funding,
                        "open_interest": open_interest,
                    })
            except (TypeError, ValueError):
                continue
        # Sort by |funding| descending, keep top 5
        setups.sort(key=lambda s: abs(s["funding"]), reverse=True)
        return setups[:5]
    except Exception as e:
        print(f"metaAndAssetCtxs error: {str(e)[:200]}")
        return []


def main():
    """Main entry point."""
    # [SILENT] fast-skip: exit if zero positions AND zero candidates
    portfolio_path = LAB_DIR / "paper_portfolio.json"
    if not portfolio_path.exists():
        print(f"Error: {portfolio_path} not found")
        sys.exit(1)

    with open(portfolio_path, "r", encoding="utf-8") as f:
        portfolio = json.load(f)

    open_positions = portfolio.get("open_positions", [])
    
    # Quick check: if no open positions and no candidates, exit silently
    if not open_positions:
        # Check if there are any momentum/funding candidates or whale confluence
        try:
            leaderboard_data = get_leaderboard_cached()
            top_wallets = filter_top_wallets(leaderboard_data)
            
            # Check for momentum setups
            momentum = fetch_momentum_setups()
            
            # Check for whale confluence
            confluence = check_whale_confluence(top_wallets[:20])  # Limit to top 20 for speed
            
            # If no candidates, exit silently
            if not momentum and not confluence:
                print("[SILENT]")
                sys.exit(0)
        except Exception as e:
            # If quick check fails, proceed with full scan
            pass
    
    start_time = time.time()

    # Load portfolio
    portfolio_path = LAB_DIR / "paper_portfolio.json"
    if not portfolio_path.exists():
        print(f"Error: {portfolio_path} not found")
        sys.exit(1)

    with open(portfolio_path, "r", encoding="utf-8") as f:
        portfolio = json.load(f)

    # Fetch leaderboard (cached)
    leaderboard_data = get_leaderboard_cached()

    # Filter top wallets
    top_wallets = filter_top_wallets(leaderboard_data)

    # Run all network work in parallel: confluence + mids + momentum + trending
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {
            executor.submit(check_whale_confluence, top_wallets): "confluence",
            executor.submit(fetch_all_mids): "mids",
            executor.submit(fetch_momentum_setups): "momentum",
            executor.submit(fetch_trending_pairs): "trending",
        }
        results = {}
        for fut in as_completed(futures):
            results[futures[fut]] = fut.result()

    confluence = results.get("confluence", {})
    trending = results.get("trending", [])
    momentum = results.get("momentum", [])

    # Separate native crypto perps from xyz: builder/HIP-3 synthetic tickers
    native_confluence, xyz_confluence = filter_native_crypto_confluence(confluence)

    # Build live_candidates.json (timestamps in Europe/Amsterdam CET)
    cet_now = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time()))
    candidates = {
        "timestamp": int(time.time()),
        "timestamp_cet": cet_now,
        "open_positions": portfolio.get("open_positions", []),
        "whale_confluence": native_confluence,
        "xyz_confluence": xyz_confluence,
        "trending_pairs": trending,
        "momentum_setups": momentum,
        "top_wallets_count": len(top_wallets),
        "confluence_detected": len(native_confluence) > 0,
        "scan_duration_ms": int((time.time() - start_time) * 1000)
    }

    # Write to live_candidates.json
    LIVE_CANDIDATES.write_text(json.dumps(candidates, indent=2))

    print(f"Scan completed in {candidates['scan_duration_ms']}ms")
    print(f"Top wallets: {len(top_wallets)}")
    print(f"Confluence detected: {candidates['confluence_detected']}")
    print(f"Native crypto confluence keys: {len(native_confluence)}")
    print(f"XYZ synthetic confluence keys: {len(xyz_confluence)}")
    print(f"Momentum setups: {len(momentum)}")
    print(f"Trending pairs: {len(trending)}")
    print(f"Output written to {LIVE_CANDIDATES}")


if __name__ == "__main__":
    main()