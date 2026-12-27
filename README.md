# paper-trading-lab

> **Work in progress.** This is an early, basic experiment, not a finished product. Expect rough edges, missing features and breaking changes.
>
> **Paper trading only.** Nothing here places real orders, holds keys or touches real money. It is **not financial advice** and the strategies are **not proven profitable**. Do not use it to trade real funds.

A small research lab for crypto perpetual-futures **paper trading** on [Hyperliquid](https://hyperliquid.xyz) market data (public, read-only API, no account or API key needed). It started as a way to see how a local LLM agent would do in a "€100 → €1,000" paper challenge, and grew into:

| Piece | File | What it does |
|---|---|---|
| Rules engine | `paper_engine.py` | Deterministic scan / entry / exit loop for one paper account. Run it every 5 minutes. No LLM needed. |
| Discretionary desk | `claude_trader.py` | CLI for a *second* paper account where a human (or an AI assistant) enters trades with a written thesis. Exits are still managed by the engine tick. The dashboard no longer shows this account: it is built for the Qwen engine only. |
| Scanner | `fast_scanner.py` | Optional: pulls public Hyperliquid leaderboard / fills to flag "elite wallet" confluence (a small score bonus). |
| Backtest | `backtest.py` | Replays the engine's exact rules on historical candles and compares variants. |
| Dashboard | `dashboard/` | Local, dark-mode web control panel: both accounts side by side, open positions with a live chart and a plain-language "why taken / why held", decision feed, equity curve, logs. Phone-friendly. |

### Newer experiments (December 2026)

| Piece | File | What it does |
|---|---|---|
| Patient account | `patient_account.py` | The engine's signals, but it waits for a better price and only trades with Bitcoin's 50-day trend. |
| Sprint account | `sprint_account.py` | The same with far more risk, up to 10x leverage, in a 14-day race. One trade per direction, because several coins shorted together are one bet. It is built to show how often that goes broke. |
| Fast account | `fast_account.py` | The engine's entries with exits that read the chart. |
| Slow Bitcoin accounts | `btc50_account.py`, `btc50s_account.py` | Hold Bitcoin only above its 50-day average. |
| Learning loop | `learn_loop.py` | Once a day, tests at most one stricter rule on unseen candles before the engine may use it. |
| Day trader | `stocks/day.py` | Many short paper trades with leverage on 140 US stocks, or on 40 coins with `--crypto`. Eight traders share one memory and the weakest gets replaced. Every idea is followed on paper for free; real (pretend) money goes only to kinds of trades that were still positive after costs on at least three separate days (before that: tiny test trades), and only the explorer tries unknown ones. |
| Slow stock trader | `stocks/engine.py` | Daily plan for shares, no leverage. |
| Ideas, news and charts | `stocks/skills.py`, `news.py`, `charts.py`, `coach.py`, `brain.py` | Optional: a local model on `localhost:8080` judges headlines and reads charts. |
| Watchdog | `watch.py` | Reads every account, changes nothing, and reports numbers that can't be right. |

None of these has shown that it makes money. Put a file called `STOP` in `stocks/` to pause new trades there. `charts.py` also needs `pillow`.
Tests: run `test_patient.py`, `test_sprint.py`, `test_watch.py`, `stocks/test_day.py` and `stocks/test_stocks.py`.

## Quick start

Requirements: Python 3.10+ and `pip install -r requirements.txt` (only `requests`). Tested on Windows 11 only.

```bash
# 1. one engine tick (prints events only; prints nothing when idle). State files are created next to the code.
python paper_engine.py
python paper_engine.py --dry        # evaluate everything, write nothing
python paper_engine.py --report     # account summary

# 2. run it on a schedule (every 5 minutes) with cron / Windows Task Scheduler. Example wrapper for the Hermes agent scheduler: examples/

# 3. the dashboard (http://localhost:8765)
python dashboard/server.py          # or: powershell -File dashboard/start_dashboard.ps1

# 4. backtest the live rules on the last 50 days of the 20 most liquid perps (takes ~1 minute)
python backtest.py 50 20

# 5. optional second account
python claude_trader.py scan
python claude_trader.py open SOL SHORT --sl 58.75 --tp1 55.3 --tp2 53.3 --thesis "why" --setup fade --counter "evidence if against the 4H trend"
python claude_trader.py status
```

Set `TRADING_LAB_DIR` to keep state files somewhere else.

## How the rules engine decides

Hyperliquid perps, paper fills with fees (0.045%/side), slippage (0.03%/side) and funding.

1. **Universe:** liquid perps (>= $5M 24h volume, >= $8M open interest): the top 6 plus the 10 biggest movers.
2. **Trend filters:** 1H EMA20/50 trend sets the direction, the **4H trend must agree**, BTC's 1H trend and **BTC's 4H trend must not oppose**.
3. **Trigger (15m):** a pullback to the EMA20 with RSI in range, or a 20-bar breakout on volume.
4. **Stop and targets:** ATR/swing stop (0.8-4%), TP1 1.5R sells half and moves the stop to breakeven, TP2 3R. A net R:R gate (after costs) and a points score gate the entry.
5. **Risk:** 2% of equity per trade (1.5% above a 600 balance), max 3x leverage per position, max 3 open and max 2 in the same direction, 12h time stop, cooldown after 2 losses, 24h / week / month loss limits, hard stop at 60% of starting equity.

Every evaluation (including every "no") is logged with a reason code and the numbers behind it (`decisions.jsonl`), and shown in the dashboard.

## Honest results so far

- **There are no live results worth quoting.** The accounts have run for days, not months, and all of it is pretend money.
- **Backtest (50 days, 20 coins, 15m candles, fees included):**
  - the original rules had **no edge** (about -0.02R per trade, profit factor 0.96);
  - adding the 4H-trend and BTC-4H filters gave about **+0.10R per trade, profit factor ~1.2**, positive in both halves of the period;
  - widening the trade limits made results *worse*, so they were not changed;
  - an equity simulation at 2-3% risk per trade still showed **30-45% drawdowns** for a small gain. Do not expect anything like 10x.
- **Backtest caveats:** one market regime (mostly falling), no whale/open-interest bonuses (not available historically), funding assumed neutral, today's top-volume coins (survivorship), stops assumed to hit before targets inside the same candle, and the filters were chosen after looking at this same data (the half-by-half check reduces, but does not remove, that risk).
- In that sample **long signals lost money** (about -0.5R) while shorts made it. That is probably the regime, not a rule, but it is unresolved.

## Dashboard notes

- Only this computer (`localhost`) can open it by default, and it has **no login**. Do not expose it to the internet.
- `PANEL_REMOTE=1` also accepts connections from the **Tailscale network only**, strictly **read-only** (control buttons hidden, `POST` refused). You still need a firewall rule allowing your Tailscale devices on the port.
- The "Qwen / model health" panel reads a local Ollama and Hermes agent if you have them and **degrades gracefully if you don't**; the trading sections work on their own.
- Control buttons: *force scan* and *emergency close* act on this project's paper accounts only. *Pause/resume* control the Hermes scheduler job and do nothing useful without Hermes.

## Panel highlights

- **The Centipede**: an ASCII centipede that lives in a full-width hero whose edges fade into the page. It wanders or hunts your cursor/finger, leaves trails, throws embers and fires a ring on every scan; open trades are marked segments with live P&L. The rest of the console: a left navigation rail on desktop (floating bar on phones), open hairline-topped panels instead of boxes, big-number account stats that flash on change, a live ticker of positions and decisions, animated gradient accents. Canvas about 30 fps, paused when hidden, still frame under reduced motion.
- **Plain-English trade story**: every open trade card shows who owns it, when it entered and how long it has been open, entry vs now, profit locked in vs still floating, each exit target with HIT/PENDING and its euro result, the exit rules as a checklist, and why it was bought as a green/grey checklist with a short summary. Raw JSON is behind a debug button.
- **System graphs**: memory (GPU and RAM) over 1/6/24 h, the last 50 model calls (seconds or tokens/s, with the 60 s limit), a context-window gauge, hourly timeouts/slow calls/loops for 24 h, the gap between scans, and data-freshness meters. Plain SVG, no chart library; a tiny 24 h history is kept in a local file that is not published.
- **Home graphs**: side-by-side VS cards with a lead bar, head-to-head rows that highlight the winner, a dual equity curve (tap to inspect) with a drawdown strip, a scan-selectivity bar per agent, a milestone gauge for the challenge and a capital/leverage bar. All plain SVG; equity history is sampled once a minute into the same local file.
- True-black and burgundy theme (Bahnschrift UI font, scanline and vignette overlay, corner brackets) with an **Agents live** strip: a countdown ring to the engine's next scan, a scanning sweep, a ticker of the latest decisions, and what the discretionary desk is holding.
- Every open position has a **Trade plan** ladder: stop, entry, now, TP1 and TP2 sorted by price, with the money at stake, the R multiple and the distance from the current price, plus what happens at each level (sell half, move stop to entry, time stop).
- Animations are CSS-only and switch off when the OS asks for reduced motion.

## Security and privacy

- The server sends `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a strict Content-Security-Policy (no outside connections from the page).
- `python -I scripts/security_check.py` is the pre-publish gate: it fails on state files, API keys/tokens, e-mail addresses, Tailscale device IPs, absolute user paths, the local user name, invisible characters and risky constructs (`eval`, `exec`, `os.system`, `shell=True`, `pickle`). Run it before every push.
- Never commit your own `*.jsonl`, portfolio, journal or notes files (they are git-ignored).

## Known limitations / TODO

- Windows-centric helpers (`nvidia-smi`, `tasklist`, PowerShell) in the dashboard's health panel; Linux/macOS untested.
- Paper-fill model is simple (mid price + fixed slippage, no order book, no partial fills, no liquidation engine).
- No automated tests beyond an informal accounting check; no CI.
- The discretionary desk's CLI is rough, and it's the part most likely to change.
- Strategy parameters live in `CFG` at the top of `paper_engine.py`; there is no config file yet.
- Ideas not done: trailing stops, per-regime rules, proper walk-forward testing, longer backtests.

## Disclaimer

Educational / research code, provided as is, with no warranty. Trading leveraged derivatives is risky and most people lose money. Nothing here is investment advice.

## License

MIT, see `LICENSE`.

## Design layer

The panel follows a short set of craft rules: semantic colour tokens, 150 ms ease-out feedback, loading / empty / error / populated states, visible keyboard focus, 40 px touch targets on phones, gains and losses always shown with a sign and an arrow (never colour alone), and a **Pause motion** button for the animated background. Still a work in progress, paper money only.

### v15 console layout

The panel shows one view at a time (Home, Open, Scans, Trades, System) on every screen size. Home is a stage plus live agent on top, then performance (numbers, equity, drawdown) and the account gauges. Open trades are plain-English story cards in a grid, with the raw table tucked behind a toggle.

## v16 blackout terminal

The dashboard was rewritten from scratch as one vanilla HTML/CSS/JS file: pure black void, hairline borders, one wine accent, and glow only on live alerts, armed kill switches and scan sweeps. Views: Home, Open (cards, sortable table, slide-over inspector), Scans (summary pills, click for the raw payload), Trades, and System (Health, Logs, Controls with a separate Danger Zone). Every network widget has an error state with a Retry button, and charts say so when data is sparse. Paper trading only.

## v17 starfield scan map

Home now opens on a scan map: the Qwen scanner sits on the left as a glowing node and fans out to every coin it checked, with coins grouped and colour-coded by what it decided (open, traded, or the reason it passed). A replay band at the bottom plays the last decisions back with pause, 1x/2x/4x and live modes. Hover a dot for details, click it for the full payload. Chrome is amber on a star field, with a version badge in the top bar.

## v18 kinetic motion

- Motion switch in the top bar: Auto follows the system reduce-motion setting, Force always animates, Off freezes everything. The choice is remembered.
- Scan map: three-layer parallax starfield, a pulsing scanner core with rotating reticle and radar sweep, light packets travelling to every coin (faster for more volatile coins or stronger open trades), drifting coin swarms, shockwaves when a coin gets a fresh decision, and a label solver that keeps tags from overlapping each other or the coins.
- The ASCII centipede is back, crawling the replay rail and rippling with every replay pulse. Open trades ride on it as $ segments.
- Springs on equity, the €1,000 gauge, margin bars and the replay scrubber; a shimmer on the header during scans; flashes on cards and rows for new trades, TP1 hits, closed trades and engine errors.
- Performance guard: fewer stars and packets on screens 768px and narrower, automatic quality drop if frames get slow, and frame time shown under System, Health.

## v19 blackout tri-tone

- Three colours only: black background with near-black panels and white strokes, green for longs, passes and profit, red for shorts, rejects, alerts and loss. The amber and blue accents are gone.
- Radar lens on the scan map (Lens button or the L key): drag it over the map to magnify a cluster, ring the coins under it, and read their 24h change, volume, funding and decision.
- Starred coins, kept in this browser: star from any table, the inspector, or by right-clicking a coin on the map. The starred bar shows each one with its live P&L or last decision, jumps to it on click, and can filter the tables and the map to starred coins only.
- Keys 1 to 5 switch views.

## v20 constellation glass

- Home is now a full-height star map. The account and agent panels float over its right side as glass panels, and the replay controls sit in a floating dock at the bottom.
- Coins are glowing spheres, every decision group has a hub, the brightest stars have diffraction spikes, and map labels are rounded pills.
- Phone: the map runs edge to edge, every table turns into stacked cards with the column names inline (no sideways scrolling), the inspector slides up from the bottom, and the starred bar hides until you star something.


## v21 loss explainer + no streak pause

- **Losing streaks no longer pause paper trading.** The engine used to stop opening trades for 12 h after 2 losses in a row. For the paper account that cooldown is now off (`cooldown_enabled=False`). The streak is still counted and shown. The 24 h / week / month loss limits and the -40% drawdown stop still apply.
- **Why trades lose.** Each closed trade now records its best and worst point in R and what BTC did while it was open. The Trades view has a *Why trades lose* card that counts the reasons across all losses and explains the latest one. Each losing row gets a *Why it lost* tag, and the trade inspector lists the reasons with the best point, worst point and BTC move. Reasons include near miss, never worked, faded, fast stop, market against it, coin-specific weakness, correlated losses, stretched entry, thin confirmation, and fees.
- Fixed: two trades closing in the same engine tick opened the same record in the inspector. Rows are now keyed by time plus coin.


## v22 liquid-glass menu + living sky

- **Menu.** The side rail is gone. A 3-line button at the top left morphs into an X and opens a frosted liquid-glass panel with the five views. A glass pill springs to the active view. Escape, tapping outside or picking a view closes it, arrow keys move focus, and keys 1-5 still switch views. Same on phone and PC.
- **Living sky.** A full-page canvas behind every view draws twinkling stars with glints, soft bloom, drifting light, a slow light sweep, shooting stars and a glow that follows the pointer. Motion Off or reduced-motion shows one still frame.
- **Smoother UI.** Views fade in, and cards get a soft highlight that follows the pointer.
- **Phone.** The header was tightened at narrow widths (the version badge and next-scan time are hidden under 480 px).


## v23 observatory upgrade

- **Qwen scanner.** The scan-map core is now a plasma nucleus with a corona, lens streaks, three counter-rotating rings, orbiting satellites and a glass HUD plate showing the coin count and time since the last tick. A radar beam sweeps the decision fan and makes the rays and coins flare as it passes. The core pulses on every engine tick. Quality scales down automatically on weak devices.
- **Sky.** The full-page sky has three parallax star layers, a milky-way band, drifting nebula, constellation lines near the pointer or finger, comets, shooting stars, occasional supernova flashes and a tap burst. Motion Off draws one still frame.
- **Polish.** Refined type scale, layered glass cards, one control style, sticky table headers, KPI bars and an equity sparkline, side-tinted position cards, redesigned Scans tiles and System health tiles.
- **Mobile fixes.** Safe-area insets, scroll lock behind menus and sheets, back-gesture closing, swipe-down to close the inspector, no stacked overlays, no page zoom on inputs, no sideways scrolling down to 320 px, bigger tap targets, and no blur on large always-on panels on phones. Next scan and the version now live in the menu panel on small screens.


## v24 pitch-black void

- **Open canvas.** The boxes, cards and frames are gone. Content sits directly on pure #000000: big type, whitespace and hairline dividers only. Home is a full-bleed scan map with a huge floating wallet balance.
- **Star-warp wallet.** When the balance changes the digits compress into a white star, the star ignites with a ring and warp streaks, and the new balance flies out and locks in. It animates only transform and opacity plus one small canvas, with no layout shift. Streaks are green when it rose and red when it fell. Motion Off swaps instantly.
- **Removed.** The replay walker and the lens magnifier are deleted from the markup, scripts and styles.
- **Void theme.** Every surface is #000000 or transparent. No blur, no elevation shadows, no grey or blue tints. Glow hierarchy: white for active, green for positive, red for negative.
- **Faster and safer.** The server reads only the tail of the big decisions log and caches it. The page rejects incomplete or older updates, guards each section's render, stops timers in hidden tabs and avoids NaN and invalid-date displays.


## v24b centred map

- The Qwen scanner now sits in the exact centre of the scan map and the decision groups orbit around it, with a gap at the bottom for the scanner readout. The radar beam sweeps the full circle.
- Coin and group labels are plain text with a soft halo. The pill frames and the scanner plate frame are gone.


## v25 hyperspace

- Scan map 2.0: pseudo-3D camera with slow orbit and pointer parallax, constellation lines, comets with ion tails, fly-to camera when a coin is clicked, glowing aura and PnL ring on open positions, accretion ring on the scanner core.
- Sky: a warp-speed boot intro (first load per tab), a hyperspace pulse on every view change, green/red/white novas on trade events, four depth layers and a faint white aurora.
- UI: heading scan-line reveal, number decode on change, list stagger, pointer light on rows, magnetic buttons, star cursor with trail on desktop. Everything is skipped under Motion Off or reduced motion.


## v26 warp flight

- The sky is now a permanent hyperspace star-field with periodic speed surges; the boot intro is a four-act ~3 s sequence (ignition, punch-in tunnel, QWEN wordmark, drop-out) that any tap or Escape skips.
- The Auto/Force/Off motion buttons are removed. Motion follows the OS reduce-motion setting only.
- Scan map speed lines, flight-deck HUD marks, holographic position cards, plain-text hover readouts and a warp-speed readout in the header.
