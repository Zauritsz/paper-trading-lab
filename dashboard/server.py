#!/usr/bin/env python3
"""Qwen4 paper-trading control panel - backend.

Zero third-party dependencies (stdlib only). Binds to 127.0.0.1 only.
Every number on the page is read live from:
  - Ollama            http://127.0.0.1:11434   (/api/version, /api/ps, /api/tags, /api/show)  -> read-only, never runs inference
  - llama-server      its own /slots endpoint  (is the model generating right now?)
  - nvidia-smi / tasklist / GlobalMemoryStatusEx   -> VRAM / RAM
  - Hermes logs       %LOCALAPPDATA%\\hermes\\logs\\{agent,errors}.log   (latency, tokens, timeouts)
  - Hermes cron       %LOCALAPPDATA%\\hermes\\cron\\jobs.json
  - Engine state      trading_lab\\{paper_portfolio.json, trade_journal.jsonl, decisions.jsonl, ...}
  - Hyperliquid       allMids (public) for live mark prices

Endpoints:
  GET  /                  the dashboard
  GET  /api/state         full snapshot (JSON)
  GET  /api/stream        Server-Sent Events, one snapshot every 2 s
  GET  /api/decisions     ?limit=50&status=&q=     scanner decision feed
  GET  /api/decision      ?ts=&coin=               one decision with full evaluation payload
  GET  /api/trade         ?ts=                     one closed trade (journal record)
  GET  /api/logs          ?src=agent|errors|engine&n=200&errors_only=0
  POST /api/action        {"action": ping|pause|resume|scan|close_all, "confirm": true}   (needs header X-Panel: 1)
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent
HH = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes"
LOGS = HH / "logs"
HERMES = HH / "bin" / "hermes.exe"
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
HL_INFO = "https://api.hyperliquid.xyz/info"
REMOTE = os.environ.get("PANEL_REMOTE") == "1"  # also listen for Tailscale clients (view only)
PORT = int(os.environ.get("PANEL_PORT", "8765"))
CUR = "\u20ac"  # paper balance is USDC-denominated; shown 1:1 as the EUR challenge figure
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

sys.path.insert(0, str(LAB))
try:
    import paper_engine as engine  # only for CFG; importing has no side effects
    CFG = engine.CFG
except Exception:
    engine, CFG = None, {}


# ----------------------------------------------------------------------------- utils
_cache, _clock = {}, threading.Lock()


def cached(key, ttl, fn):
    with _clock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        val = fn()
    except Exception as e:  # keep serving the last good value if we have one
        with _clock:
            hit = _cache.get(key)
        return hit[1] if hit else {"_error": str(e)[:120]}
    with _clock:
        _cache[key] = (time.time(), val)
    return val


def http_json(url, data=None, timeout=3):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def jload(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


_jcache, _jlock = {}, threading.Lock()


def _tail_lines(path, tail):
    """Last `tail` lines of a file, reading blocks from the end instead of the whole file."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        pos, buf = f.tell(), b""
        while pos > 0 and buf.count(b"\n") <= tail:
            step = min(262144, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
    lines = buf.decode("utf-8", errors="replace").splitlines()
    if pos > 0:
        lines = lines[1:]  # first line may be cut mid-record
    return lines[-tail:]


def jsonl(path, tail=None):
    """Parsed JSONL rows. Tail reads are cached per (file, tail) and invalidated by mtime+size, so repeated
    requests no longer re-read and re-parse the multi-MB decision log. Returned rows are shared: do not mutate."""
    try:
        if tail:
            stt = Path(path).stat()
            key = (str(path), tail)
            sig = (stt.st_mtime_ns, stt.st_size)
            with _jlock:
                hit = _jcache.get(key)
            if hit and hit[0] == sig:
                return hit[1]
            lines = _tail_lines(path, tail)
        else:
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    out = []
    for ln in lines:
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except Exception:
                pass
    if tail:
        with _jlock:
            _jcache[key] = (sig, out)
    return out


def tail_text(path, nbytes):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - nbytes))
            return f.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def run(cmd, timeout=5):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    return r.stdout


# ----------------------------------------------------------------------------- model / system health
def llama_port():
    def find():
        ps = run(["powershell", "-NoProfile", "-Command",
                  "(Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | Select -First 1).CommandLine"], 8)
        m = re.search(r"--port\s+(\d+)", ps)
        return {"port": int(m.group(1)) if m else None}
    return cached("llama_port", 60, find).get("port")


def gpu():
    def f():
        out = run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                   "--format=csv,noheader,nounits"], 4).strip().splitlines()
        n, used, total, util, temp = [x.strip() for x in out[0].split(",")]
        return {"name": n, "used_mb": float(used), "total_mb": float(total), "util": float(util), "temp": float(temp)}
    return cached("gpu", 3, f)


class _MS(ctypes.Structure):
    _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong),
                ("ae", ctypes.c_ulonglong)]


def ram():
    def f():
        ms = _MS()
        ms.l = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        out = run(["tasklist", "/FI", "IMAGENAME eq llama-server.exe", "/FO", "CSV", "/NH"], 4)
        m = re.search(r'"([\d,\.\s]+)\s*K"\s*$', out.strip().splitlines()[0]) if "llama-server" in out else None
        rss = int(re.sub(r"\D", "", m.group(1))) / 1024 / 1024 if m else None  # GB
        return {"total_gb": ms.tp / 2**30, "used_gb": (ms.tp - ms.ap) / 2**30, "llama_rss_gb": rss}
    return cached("ram", 5, f)


def log_stats():
    """Parse the Hermes logs: last inference latency / tok/s / context use + timeout counters."""
    def f():
        agent = tail_text(LOGS / "agent.log", 4_000_000)
        pat = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ .*API call #(\d+): model=(\S+) .*?in=(\d+) out=(\d+) total=\d+ latency=([\d.]+)s cache=(\d+)/(\d+)", re.M)
        calls = [dict(ts=m[1], n=int(m[2]), model=m[3], tin=int(m[4]), tout=int(m[5]), lat=float(m[6]), hit=int(m[7]), tot=int(m[8]))
                 for m in pat.finditer(agent)]
        last = calls[-1] if calls else None
        recent = [c for c in calls[-40:] if c["tout"] >= 20 and c["lat"] > 0]
        tps = (sum(c["tout"] for c in recent) / sum(c["lat"] for c in recent)) if recent else None
        ttfb = re.findall(r"TTFB watchdog raised from (\d+)s to (\d+)s", agent)
        errs = tail_text(LOGS / "errors.log", 6_000_000)
        ep = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (?:ERROR|WARNING|CRITICAL)\b.*?(timed out|timeout|Timeout|repetition loop|stale stream)", re.M)
        now = datetime.now()
        h1 = h24 = rep = 0
        last_to = None
        hb = {"timeouts": [0] * 24, "slow": [0] * 24, "loops": [0] * 24}

        def hidx(ts):
            try:
                a = (now - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds()
            except ValueError:
                return None
            return 23 - int(a // 3600) if 0 <= a < 86400 else None
        for m in ep.finditer(errs):
            try:
                age = (now - datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S")).total_seconds()
            except ValueError:
                continue
            hi = hidx(m[1])
            if hi is not None:
                hb["loops" if "repetition" in m[2] else "timeouts"][hi] += 1
            if age <= 86400:
                h24 += 1
                last_to = m[1]
                if "repetition" in m[2]:
                    rep += 1
            if age <= 3600:
                h1 += 1
        slow = [c for c in calls if c["lat"] > 60 and (now - datetime.strptime(c["ts"], "%Y-%m-%d %H:%M:%S")).total_seconds() <= 86400]
        for c in calls:
            if c["lat"] > 60:
                hi = hidx(c["ts"])
                if hi is not None:
                    hb["slow"][hi] += 1
        recent50 = [{"ts": c["ts"][11:], "lat": c["lat"], "tin": c["tin"], "tps": round(c["tout"] / c["lat"], 1) if c["tout"] >= 20 and c["lat"] > 0 else None} for c in calls[-50:]]
        return {"calls50": recent50, "hourly": hb, "last": last, "tok_s": tps, "ttfb_watchdog_s": int(ttfb[-1][1]) if ttfb else None,
                "timeouts_1h": h1, "timeouts_24h": h24, "repetition_loops_24h": rep, "last_timeout": last_to,
                "slow_calls_24h": len(slow), "calls_seen": len(calls),
                "avg_prompt_tokens": int(sum(c["tin"] for c in calls[-40:]) / max(1, len(calls[-40:]))) if calls else None}
    return cached("logstats", 5, f)


# ----------------------------------------------------------------------------- rolling history (tiny ring buffer, persisted)
HIST_FILE = LAB / "panel_history.jsonl"
HIST_MAX = 2880  # 24 h at one sample per 30 s
_hist, _ticks, _eq, _hlock = [], [], [], threading.Lock()


def _hist_load():
    for r in jsonl(HIST_FILE, tail=HIST_MAX + 3000):
        if "e" in r:
            _eq.append(r)
        elif "tick" in r:
            _ticks.append(int(r["tick"]))
        elif "t" in r:
            _hist.append(r)
    del _hist[:-HIST_MAX]
    del _ticks[:-400]
    del _eq[:-1440]
    if not _ticks:  # first run: rebuild recent scan ticks from the decision log (decisions of one tick are seconds apart)
        last = 0
        for r in jsonl(LAB / "decisions.jsonl", tail=3500):
            t = int(r.get("ts") or 0)
            if t and t - last > 120:
                _ticks.append(t)
            last = t or last
        del _ticks[:-400]


def _hist_append(rec):
    try:
        with open(HIST_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def sampler():
    n = 0
    last_tick = _ticks[-1] if _ticks else 0
    while True:
        try:
            now = int(time.time())
            g, r = gpu(), ram()
            rec = {"t": now, "v": round(g["used_mb"] / 1024, 2), "vt": round(g["total_mb"] / 1024, 1),
                   "r": round(r["used_gb"], 2), "rt": round(r["total_gb"], 1)}
            with _hlock:
                _hist.append(rec)
                del _hist[:-HIST_MAX]
            _hist_append(rec)
            lt = int((jload(LAB / "performance_metrics.json", {}) or {}).get("last_tick_ts") or 0)
            if lt and lt != last_tick:
                last_tick = lt
                with _hlock:
                    _ticks.append(lt)
                    del _ticks[:-400]
                _hist_append({"tick": lt})
            if n % 2 == 0:  # equity once a minute (same cached state the page already uses)
                st = build_state()
                er = {"e": now, "q": round(st["trading"]["equity"], 3)}
                with _hlock:
                    _eq.append(er)
                    del _eq[:-1440]
                _hist_append(er)
            n += 1
            if n % 400 == 0 and HIST_FILE.exists() and HIST_FILE.stat().st_size > 700_000:  # keep the file small
                with _hlock:
                    keep = list(_hist)
                    tk = list(_ticks)
                    eqs = list(_eq)
                with open(HIST_FILE, "w", encoding="utf-8") as f:
                    for x in keep:
                        f.write(json.dumps(x) + "\n")
                    for x in tk:
                        f.write(json.dumps({"tick": x}) + "\n")
                    for x in eqs:
                        f.write(json.dumps(x) + "\n")
        except Exception:
            pass
        time.sleep(30)


def history(hours):
    hours = max(1, min(int(hours), 24))
    cut = time.time() - hours * 3600
    with _hlock:
        s = [x for x in _hist if x["t"] >= cut]
        tk = [t for t in _ticks if t >= time.time() - 6 * 3600]
        eqs = list(_eq)
    stp = max(1, len(eqs) // 240)
    eqo = [[x["e"], x["q"]] for x in eqs[::stp]]
    if eqs and eqo[-1][0] != eqs[-1]["e"]:
        eqo.append([eqs[-1]["e"], eqs[-1]["q"]])
    step = max(1, len(s) // 160)
    pts = []
    for i in range(0, len(s), step):
        ch = s[i:i + step]
        pts.append([ch[-1]["t"], round(sum(c["v"] for c in ch) / len(ch), 2), round(sum(c["r"] for c in ch) / len(ch), 2)])
    last = s[-1] if s else {}
    return {"hours": hours, "pts": pts, "vt": last.get("vt"), "rt": last.get("rt"), "ticks": tk[-80:], "eq": eqo, "now": int(time.time())}


def show_model(name):
    def f():
        d = http_json(OLLAMA + "/api/show", {"model": name}, 4)
        det = d.get("details", {})
        nc = re.search(r"num_ctx\s+(\d+)", d.get("parameters", ""))
        return {"quant": det.get("quantization_level"), "params": det.get("parameter_size"), "family": det.get("family"),
                "num_ctx": int(nc.group(1)) if nc else None, "capabilities": d.get("capabilities")}
    return cached("show:" + name, 600, f)


def model_state():
    out = {"host": OLLAMA, "status": "OFFLINE", "checked": time.time()}
    t = time.time()
    try:
        out["version"] = http_json(OLLAMA + "/api/version", None, 2).get("version")
        out["rtt_ms"] = int((time.time() - t) * 1000)
    except Exception as e:
        out["error"] = str(e)[:120]
        return out
    try:
        ps = http_json(OLLAMA + "/api/ps", None, 3).get("models", [])
        tags = cached("tags", 30, lambda: http_json(OLLAMA + "/api/tags", None, 3).get("models", []))
        out["installed"] = [{"name": m["name"], "gb": round(m["size"] / 1e9, 1)} for m in tags] if isinstance(tags, list) else []
        out["status"] = "ONLINE"
        if ps:
            m = ps[0]
            info = show_model(m["name"])
            out["loaded"] = {"name": m["name"], "gb": round(m["size"] / 1e9, 1), "vram_gb": round(m.get("size_vram", 0) / 1e9, 1),
                             "expires_at": m.get("expires_at"), "context_length": m.get("context_length") or info.get("num_ctx"),
                             "quant": info.get("quant"), "params": info.get("params")}
            port = llama_port()
            if port:
                try:
                    slots = http_json(f"http://127.0.0.1:{port}/slots", None, 1.5)
                    out["generating"] = any(s.get("is_processing") for s in slots)
                    if out["generating"]:
                        out["status"] = "GENERATING"
                except Exception:
                    out["generating"] = None
        else:
            out["loaded"] = None
        # configured model's static details (quant / params / num_ctx) even while it is unloaded
        pref = os.environ.get("QWEN_MODEL", "qwen4-agent")
        names = [m["name"] for m in tags] if isinstance(tags, list) else []
        mname = ((out["loaded"] or {}).get("name") or next((x for x in names if x in (pref, pref + ":latest")), None)
                 or next((x for x in names if x.startswith(pref)), None))
        if mname:
            info = show_model(mname)
            out["configured"] = {"name": mname, "quant": info.get("quant"), "params": info.get("params"), "num_ctx": info.get("num_ctx")}
    except Exception as e:
        out["error"] = str(e)[:120]
    ls = log_stats()
    if out["status"] == "ONLINE" and ls.get("last_timeout"):
        try:
            if (datetime.now() - datetime.strptime(ls["last_timeout"], "%Y-%m-%d %H:%M:%S")).total_seconds() < 600:
                out["status"] = "TIMED OUT"  # a timeout was logged in the last 10 minutes and the model is idle
        except ValueError:
            pass
    out["gpu"], out["ram"], out["log"] = gpu(), ram(), ls
    return out


# ----------------------------------------------------------------------------- cron / pipeline
def cron_state():
    jobs = jload(HH / "cron" / "jobs.json", {}).get("jobs", [])
    res = []
    for j in jobs:
        if j.get("name", "").startswith("test"):
            continue
        res.append({k: j.get(k) for k in ("id", "name", "enabled", "state", "schedule_display", "last_run_at", "last_status",
                                         "last_error", "failure_streak", "next_run_at", "script", "no_agent")})
    return res


def engine_job():
    for j in cron_state():
        if j.get("script") == "paper_tick.py":
            return j
    return None


# ----------------------------------------------------------------------------- trading state
def mids():
    return cached("mids", 3, lambda: http_json(HL_INFO, {"type": "allMids"}, 5))


ACCT = {"qwen": ("paper_portfolio.json", "trade_journal.jsonl", "cooldown_tracker.json"),
        }


def closed_trades(acct="qwen"):
    rows = [r for r in jsonl(LAB / ACCT[acct][1]) if r.get("outcome") in ("WIN", "LOSS") and "r_multiple" in r]
    ctx = jload(LAB / "loss_context.json", {})
    for r in rows:
        extra = ctx.get(f"{r.get('timestamp')}|{r.get('token')}") or {}
        for k in ("mfe_r", "mae_r", "btc_move_pct"):
            if r.get(k) is None and extra.get(k) is not None:
                r[k] = extra[k]
    for r in rows:
        if r["outcome"] == "LOSS":
            try:
                r["why"] = why_lost(r, rows)
            except Exception as ex:  # the explainer must never break the trades feed
                r["why"] = [{"k": "unknown", "t": "No explanation available (%s)." % str(ex)[:50]}]
    return rows


PT_NAMES = {"btc_aligned": "BTC trend", "volume": "volume", "funding": "funding", "whales": "whale flow", "oi": "open interest"}


def why_lost(r, rows):
    """Plain-English reasons a losing trade lost, built only from what was recorded. Each item: {k: category, t: text}."""
    out, d = [], 1 if r.get("direction") == "LONG" else -1
    by, mfe, hold = str(r.get("closed_by") or "").upper(), r.get("mfe_r"), r.get("hold_mins") or 0
    tp1 = CFG.get("tp1_r", 1.5) if CFG else 1.5
    if by == "SL":
        if hold <= 20:
            out.append({"k": "fast_stop", "t": f"Stopped out after {hold} min, so the entry was poorly timed or caught in noise."})
        elif mfe is not None and mfe >= 0.8 * tp1:
            out.append({"k": "near_miss", "t": f"Got to +{mfe:.2f}R, close to target 1 at {tp1:g}R, then reversed all the way to the stop."})
        elif mfe is not None and mfe >= 0.5:
            out.append({"k": "faded", "t": f"Moved +{mfe:.2f}R in our favour first, then faded back to the stop."})
        elif mfe is not None:
            out.append({"k": "wrong_way", "t": f"Never really worked: best point was only +{mfe:.2f}R before it hit the stop."})
        else:
            out.append({"k": "stop", "t": "Hit the stop-loss."})
    elif by == "TIME_STOP":
        out.append({"k": "no_follow", "t": f"No follow-through: neither target nor stop was hit within {CFG.get('time_stop_h', 12) if CFG else 12:g} h."})
    elif by == "BE_STOP":
        out.append({"k": "be_fees", "t": "Hit target 1 and moved the stop to entry, but fees left the break-even exit slightly negative."})
    btc = r.get("btc_move_pct")
    if btc is not None and btc * d <= -1.0:
        out.append({"k": "market", "t": f"BTC moved {btc:+.1f}% while it was open, so the whole market went against this {r.get('direction', '').lower()}."})
    elif btc is not None and btc * d >= 1.0 and by == "SL":
        out.append({"k": "coin_weak", "t": f"BTC moved {btc:+.1f}% in our direction, but this coin still fell, so it was coin-specific weakness."})
    mates = [x for x in rows if x is not r and x.get("outcome") == "LOSS" and x.get("direction") == r.get("direction")
             and abs((x.get("timestamp") or 0) - (r.get("timestamp") or 0)) <= 600]
    if mates:
        out.append({"k": "cluster", "t": f"Stopped out in the same engine check as {', '.join(x['token'] for x in mates)} ({r.get('direction', '').lower()} too), so the positions moved together."})
    m = re.search(r"RSI15 (\d+)", r.get("why_it_worked_or_failed") or "")
    if m and r.get("setup_type") == "pullback":
        rsi = int(m.group(1))
        if (d == 1 and rsi >= 60) or (d == -1 and rsi <= 40):
            out.append({"k": "stretched", "t": f"Entered a pullback with RSI15 at {rsi}, which is already stretched, so it bought into strength instead of a dip."})
    pts = r.get("pts") or {}
    missing = [PT_NAMES[k] for k in PT_NAMES if k in pts and not pts.get(k)]
    if len(missing) >= 2:
        out.append({"k": "thin", "t": f"Thin confirmation (score {r.get('self_audit_score')}): no support from {', '.join(missing)}."})
    g, n = r.get("gross_usd"), r.get("pnl_usd")
    if g is not None and n is not None and g > 0 > n:
        out.append({"k": "fees", "t": "It was profitable before costs; fees and funding turned it into a loss."})
    return out


def analytics(closed, start, equity_now, first_ts=None):
    pnls = [r["pnl_usd"] for r in closed]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    curve, eq, peak, maxdd = [], start, start, 0.0
    t0 = (closed[0].get("entry_ts") or closed[0]["timestamp"]) if closed else int(first_ts or time.time())
    t0 = min(t0, int(time.time()) - 600)  # keep the baseline a little to the left so a flat start is visible
    curve.append({"t": t0, "eq": start, "dd": 0.0})
    for r in closed:
        eq += r["pnl_usd"]
        peak = max(peak, eq)
        dd = (eq / peak - 1) * 100
        maxdd = min(maxdd, dd)
        curve.append({"t": r["timestamp"], "eq": round(eq, 4), "dd": round(dd, 3)})
    peak = max(peak, equity_now)
    dd_now = (equity_now / peak - 1) * 100
    maxdd = min(maxdd, dd_now)
    curve.append({"t": int(time.time()), "eq": round(equity_now, 4), "dd": round(dd_now, 3)})

    def bucket(keyf):
        b = {}
        for r in closed:
            k = str(keyf(r))
            x = b.setdefault(k, {"n": 0, "wins": 0, "pnl": 0.0, "r": 0.0})
            x["n"] += 1
            x["wins"] += r["outcome"] == "WIN"
            x["pnl"] += r["pnl_usd"]
            x["r"] += r["r_multiple"]
        return [{"key": k, "n": v["n"], "win_rate": round(100 * v["wins"] / v["n"], 1), "pnl": round(v["pnl"], 2),
                 "avg_r": round(v["r"] / v["n"], 2)} for k, v in sorted(b.items(), key=lambda kv: -kv[1]["pnl"])]

    return {
        "n": len(closed), "win_rate": round(100 * len(wins) / len(pnls), 1) if pnls else None,
        "profit_factor": round(gp / gl, 2) if gl > 0 else None, "pf_infinite": bool(wins) and gl == 0,
        "avg_win": round(gp / len(wins), 2) if wins else None, "avg_loss": round(-gl / len(losses), 2) if losses else None,
        "avg_rr": round((gp / len(wins)) / (gl / len(losses)), 2) if wins and losses and gl > 0 else None,
        "expectancy": round(sum(pnls) / len(pnls), 3) if pnls else None,
        "expectancy_r": round(sum(r["r_multiple"] for r in closed) / len(closed), 3) if closed else None,
        "max_dd_pct": round(maxdd, 2), "curve": curve,
        "by_token": bucket(lambda r: r["token"]), "by_setup": bucket(lambda r: r.get("setup_type", "?")),
        "by_hour": bucket(lambda r: "%02d:00" % datetime.fromtimestamp(r.get("entry_ts") or r["timestamp"]).hour),
        "by_exit": bucket(lambda r: r.get("closed_by", "?")),
    }


def position_view(p, mk, equity):
    mark = float(mk.get(p["coin"], p["entry"]))
    d = 1 if p["side"] == "LONG" else -1
    unreal = d * (mark - p["entry"]) * p["qty_open"]
    exit_fee = mark * p["qty_open"] * 0.00045
    net = p["realized"] + unreal - exit_fee  # realized already contains entry fee + booked partials
    # Paper model: isolated margin at the max leverage setting (CFG max_leverage, 3x). Effective leverage on equity is p["leverage"].
    iso = float(CFG.get("max_leverage", 3) or 3)
    margin = p["notional"] / iso
    liq = p["entry"] * (1 - d * (1 / iso - 0.0125))  # isolated-margin estimate, ~1.25% maintenance
    return {**{k: p.get(k) for k in ("coin", "side", "setup", "entry", "sl", "sl_orig", "tp1", "tp2", "tp1_hit", "qty", "qty_open",
                                    "notional", "risk_usd", "leverage", "entry_ts", "score", "pts", "rationale", "realized", "legs")},
            "mark": mark, "unreal": round(net, 4), "unreal_pct_equity": round(100 * net / equity, 3) if equity else 0,
            "roi_pct": round(100 * net / margin, 2) if margin else 0, "liq_est": liq,
            "dist_sl_pct": round(100 * abs(mark - p["sl"]) / mark * (1 if (mark - p["sl"]) * d > 0 else -1), 2),
            "dist_tp_pct": round(100 * abs((p["tp1"] if not p.get("tp1_hit") else p["tp2"]) - mark) / mark, 2),
            "open_notional_now": round(mark * p["qty_open"], 2), "margin": round(margin, 2),
            "age_s": int(time.time() - p["entry_ts"])}



# ----------------------------------------------------------------------------- "why" explainer + charts (read-only)
LBL = {"1h_trend": "1H trend aligned", "trigger": "15m entry trigger", "btc_aligned": "BTC trend agrees", "volume": "volume profile fits",
       "funding": "funding not against us", "net_rr": "net R:R after costs", "whales": "elite wallets same side", "oi": "open interest rising",
       "conviction": "conviction (1-10)"}
COIN_RE = re.compile(r"^[A-Za-z0-9]{1,12}$")


def fmt(v):
    return "%.6g" % v


def hl_candles(coin, iv, bars):
    """Closed candles from Hyperliquid, cached so any number of viewers cost one request per TTL."""
    if engine is None:
        return None
    v = cached("cd:%s:%s:%d" % (coin, iv, bars), 20 if iv == "15m" else 60, lambda: engine.candles(coin, iv, bars))
    return v if isinstance(v, list) else None


def entry_ctx(coin, entry_ts):
    """Indicator snapshot the engine logged when it opened the trade (Qwen account only)."""
    def find():
        for r in reversed(jsonl(LAB / "decisions.jsonl", tail=3500)):
            if r.get("coin") == coin and r.get("status") == "EXECUTED" and abs((r.get("ts") or 0) - entry_ts) <= 240:
                return r
        return {}
    return cached("ec:%s:%s" % (coin, entry_ts), 900, find)


def explain(p, acct, mark, equity):
    """Plain-language 'why taken' and 'why still held' for one open position. Pure read-only."""
    d = 1 if p["side"] == "LONG" else -1
    sl0 = p.get("sl_orig") or p["sl"]
    R0 = abs(p["entry"] - sl0) or 1e-12
    cur_r = d * (mark - p["entry"]) / R0
    want = "up" if d == 1 else "down"
    r1, r2 = abs(p["tp1"] - p["entry"]) / R0, abs(p["tp2"] - p["entry"]) / R0
    stop_pct = R0 / p["entry"] * 100
    chips = [{"k": LBL.get(k, k), "v": v} for k, v in (p.get("pts") or {}).items() if v]
    taken, hold = [], []
    T = lambda tone, k, v: {"t": tone, "k": k, "v": v}
    # ---- why it was taken
    taken.append(T("info", "Setup", "%s %s, score %s" % (p["side"].lower(), p["setup"], p.get("score"))))
    if p.get("rationale"):
        taken.append(T("info", "Reason logged at entry", p["rationale"]))
    ctx = (entry_ctx(p["coin"], p["entry_ts"]) or {}) if acct == "qwen" else {}
    det = ctx.get("detail") or {}
    if det:
        bits = []
        if det.get("trend_1h"): bits.append("1H trend " + det["trend_1h"])
        if det.get("trend_4h"): bits.append("4H trend " + det["trend_4h"])
        if det.get("btc_1h"): bits.append("BTC 1H " + det["btc_1h"])
        if det.get("rsi_15m") is not None: bits.append("15m RSI %s" % det["rsi_15m"])
        if det.get("stretch_atr") is not None: bits.append("%.1f ATR from EMA20" % det["stretch_atr"])
        if det.get("vol_ratio") is not None: bits.append("volume %.1fx avg" % det["vol_ratio"])
        if det.get("funding_8h") is not None: bits.append("funding %.4f%%/8h" % (det["funding_8h"] * 100))
        if det.get("oi_change") is not None: bits.append("OI %+.1f%%" % (det["oi_change"] * 100))
        wl, ws = ctx.get("whales_long", 0), ctx.get("whales_short", 0)
        bits.append("elite wallets L/S %s/%s" % (wl, ws))
        taken.append(T("info", "Market at entry", ", ".join(bits)))
    taken.append(T("info", "Risk", "€%.2f at risk (%.1f%% of equity), stop %.2f%% away, size €%.0f at %.1fx" % (
        p["risk_usd"], 100 * p["risk_usd"] / equity if equity else 0, stop_pct, p["notional"], p["leverage"])))
    taken.append(T("info", "Plan", "TP1 %s (+%.1fR) sells half and moves the stop to breakeven; TP2 %s (+%.1fR) closes the rest; stop %s (-1R)" % (
        fmt(p["tp1"]), r1, fmt(p["tp2"]), r2, fmt(sl0))))
    # ---- why still held (live)
    tone = "ok" if cur_r > 0.05 else "bad" if cur_r < -0.05 else "info"
    hold.append(T(tone, "Right now", "%+.2fR (%s). Price %s, entry %s" % (cur_r, "in profit" if cur_r > 0 else "under water" if cur_r < 0 else "flat", fmt(mark), fmt(p["entry"]))))
    sl_dist = d * (mark - p["sl"]) / mark * 100
    t_next = p["tp2"] if p.get("tp1_hit") else p["tp1"]
    tp_dist = d * (t_next - mark) / mark * 100
    hold.append(T("info", "Distance to exits", "stop %s is %.2f%% away; %s %s is %.2f%% away" % (
        fmt(p["sl"]), sl_dist, "TP2" if p.get("tp1_hit") else "TP1", fmt(t_next), tp_dist)))
    if p.get("tp1_hit"):
        hold.append(T("ok", "Half already banked", "TP1 hit; stop is at breakeven so the rest cannot lose money (fees aside)"))
    h1 = hl_candles(p["coin"], "1h", 240)
    warn = False
    if h1 and len(h1) >= 220:
        t1, t4 = engine.trend_state(h1[-80:]), engine.trend_4h(h1)
        hold.append(T("ok" if t1 == want else "warn", "1H trend now", "%s (needs %s for a %s)" % (t1, want, p["side"].lower())))
        hold.append(T("ok" if t4 == want else "warn", "4H trend now", "%s (needs %s)" % (t4, want)))
        if t1 != want or t4 != want:
            warn = True
            hold.append(T("warn", "Heads-up", "the trend does not (or no longer does) fully agree with this trade. The entry filter would reject it today, but exits are mechanical (stop / target / time), so it is held until one of them triggers."))
    ts_h = ((engine.ACCOUNTS.get(acct, {}).get("cfg") or {}).get("time_stop_h")) or CFG.get("time_stop_h", 12)
    left = ts_h * 3600 - (time.time() - p["entry_ts"])
    hold.append(T("info" if left > 3600 else "warn", "Time stop", ("closes at market in %dh %dm if nothing else triggers" % (left // 3600, left % 3600 // 60)) if left > 0 else "due now"))
    near = "stop" if abs(sl_dist) < abs(tp_dist) else ("TP2" if p.get("tp1_hit") else "TP1")
    verdict = "HOLD: no exit rule has triggered. Nearest event: %s. %s" % (near, "Watch the trend warning above." if warn else "Trend still supports the trade.")
    cx = dict(det)
    cx["whales_long"], cx["whales_short"] = ctx.get("whales_long"), ctx.get("whales_short")
    return {"chips": chips, "taken": taken, "hold": hold, "verdict": verdict, "r": round(cur_r, 2), "ctx": cx}


def chart_payload(acct, coin):
    st = jload(LAB / ACCT[acct][0], {})
    pos = next((x for x in st.get("open_positions", []) if x.get("coin") == coin), None)
    if not pos:
        return None
    c = hl_candles(coin, "15m", 96)
    if not c:
        return {"error": "candles unavailable"}
    mk = mids()
    mark = float(mk.get(coin, pos["entry"])) if isinstance(mk, dict) else pos["entry"]
    return {"candles": [[x["t"], x["o"], x["h"], x["l"], x["c"]] for x in c[-96:]], "mark": mark,
            "levels": {"entry": pos["entry"], "sl": pos["sl"], "sl_orig": pos.get("sl_orig", pos["sl"]), "tp1": pos["tp1"], "tp2": pos["tp2"],
                       "tp1_hit": bool(pos.get("tp1_hit")), "side": pos["side"], "entry_ts": pos["entry_ts"]}}


def trading_state(acct="qwen"):
    st = jload(LAB / ACCT[acct][0], {})
    mt = jload(LAB / "performance_metrics.json", {}) if acct == "qwen" else {}
    cd = jload(LAB / ACCT[acct][2], {})
    if acct != "qwen" and not st:
        st = {"starting_balance": 100.0, "current_balance": 100.0, "target_balance": 1000.0, "open_positions": [], "total_pnl_usd": 0}
    start = float(st.get("starting_balance", 100))
    bal = float(st.get("current_balance", start))
    mk = mids() if st.get("open_positions") else {}
    if isinstance(mk, dict) and mk.get("_error"):
        mk = {}
    equity_pre = bal
    positions = [position_view(p, mk, equity_pre) for p in st.get("open_positions", [])]
    for pv in positions:
        try:
            pv["explain"] = explain(pv, acct, pv["mark"], equity_pre)
        except Exception as ex:  # never let the explainer break the main feed
            pv["explain"] = {"chips": [], "taken": [], "hold": [], "verdict": "explanation unavailable: %s" % str(ex)[:60], "r": None}
    unreal = sum(p["unreal"] for p in positions)
    equity = bal + unreal
    closed = closed_trades(acct)
    an = analytics(closed, start, equity, min([p["entry_ts"] for p in positions], default=None))
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    today_real = sum(r["pnl_usd"] for r in closed if r["timestamp"] >= midnight)
    exposure = sum(p["open_notional_now"] for p in positions)
    margin_used = sum(p["margin"] * (p["qty_open"] / p["qty"]) for p in positions)
    return {"cur": CUR, "margin_used": round(margin_used, 2),
            "margin_pct": round(100 * margin_used / equity, 1) if equity else 0, "start": start, "target": float(st.get("target_balance", 1000)), "balance": bal, "equity": round(equity, 4),
            "unrealized": round(unreal, 4), "realized": round(float(st.get("total_pnl_usd", 0)), 4),
            "realized_pct": round(100 * float(st.get("total_pnl_usd", 0)) / start, 2),
            "unrealized_pct": round(100 * unreal / start, 2), "today_realized": round(today_real, 4),
            "today_total": round(today_real + unreal, 4),
            "exposure_usd": round(exposure, 2), "exposure_pct": round(100 * exposure / equity, 1) if equity else 0,
            "tier": st.get("tier"), "positions": positions, "analytics": an,
            "recent_closed": list(reversed(closed[-300:])), "metrics": mt, "cooldown": cd,
            "last_updated": st.get("last_updated")}


def decisions(limit=50, status="", q=""):
    rows = jsonl(LAB / "decisions.jsonl", tail=3500)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r.get("coin", "").lower() or ql in r.get("code", "").lower() or ql in r.get("result", "").lower()]
    slim = []
    for r in reversed(rows[-limit:]):
        slim.append({k: r.get(k) for k in ("ts", "coin", "status", "code", "result", "metrics", "whales_long", "whales_short")})
    return slim


def pipeline_state():
    mt = jload(LAB / "performance_metrics.json", {})
    ev = jload(LAB / "last_eval.json", {})
    live = jload(LAB / "live_candidates.json", {})
    job = engine_job()
    last = mt.get("last_tick_ts") or 0
    return {"engine_last_tick_ts": last, "engine_age_s": int(time.time() - last) if last else None,
            "last_tick_result": mt.get("last_tick_result"), "total_ticks": mt.get("total_ticks"), "tick_note": mt.get("notes"),
            "blockers": ev.get("blockers", []), "eval_ts": ev.get("ts"), "scanner_ts": live.get("timestamp"),
            "scanner_age_s": int(time.time() - live["timestamp"]) if live.get("timestamp") else None,
            "job": job, "jobs": cron_state(), "lock_present": (LAB / ".engine.lock").exists()}


def config_state():
    ttfb = (log_stats() or {}).get("ttfb_watchdog_s")
    c = CFG or {}
    tier_risk = c.get("risk_pct", {})
    return {"risk_pct_by_tier": tier_risk, "max_leverage": c.get("max_leverage"), "max_total_leverage": c.get("max_total_lev"),
            "max_open": c.get("max_open"), "max_same_dir": c.get("max_same_dir"), "min_day_volume_usd": c.get("min_day_vol"),
            "min_oi_usd": c.get("min_oi_usd"), "min_score": c.get("min_score"), "min_net_rr": c.get("min_net_rr"),
            "stop_range_pct": [c.get("min_stop_pct"), c.get("max_stop_pct")], "tp1_r": c.get("tp1_r"), "tp2_r": c.get("tp2_r"),
            "funding8h_block": c.get("funding8h_block"), "time_stop_h": c.get("time_stop_h"),
            "cooldown": (f"{c.get('cooldown_losses')} losses -> {c.get('cooldown_h')}h" if c.get("cooldown_enabled", True) else "off (paper)"),"rolling_loss_limit_pct": f"{(c.get('rolling_loss_pct') or 0) * 100:.0f} / {(c.get('weekly_loss_pct') or 0) * 100:.0f} / {(c.get('monthly_loss_pct') or 0) * 100:.0f}",
            "fees_per_side_pct": (c.get("fee_side") or 0) * 100, "slippage_per_side_pct": (c.get("slip_side") or 0) * 100,
            "engine_http_timeout_s": 8, "engine_lock_s": 120, "hermes_stream_watchdog_s": ttfb}


def build_state():
    return cached("state", 1.5, lambda: {
        "ts": time.time(), "ui_v": int((HERE / "index.html").stat().st_mtime), "model": cached("model", 15, model_state), "trading": trading_state(), "pipeline": pipeline_state(),
        "config": config_state(), "feed": decisions(50)})


# ----------------------------------------------------------------------------- logs
def get_logs(src, n, errors_only):
    n = max(20, min(int(n), 600))
    if src == "engine":
        rows = jsonl(LAB / "decisions.jsonl", tail=n)
        lines = [f"{datetime.fromtimestamp(r['ts']).strftime('%H:%M:%S')} [{r['status']}] {r['coin']} {r['code']}: {r['result']}" for r in rows]
        if errors_only:
            lines = [l for l in lines if "[ERROR]" in l]
        return lines[-n:]
    path = LOGS / ("errors.log" if src == "errors" else "agent.log")
    raw = tail_text(path, 400_000).splitlines()
    ts = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ ")
    if src == "errors" or errors_only:
        keep = []
        for ln in raw:
            if ts.match(ln):
                keep.append(ln if len(ln) < 400 else ln[:400] + " ...")
        if errors_only:
            keep = [l for l in keep if re.search(r" (ERROR|WARNING|CRITICAL) |Traceback|timed out|timeout|Timeout", l)]
        return keep[-n:]
    return [(l if len(l) < 400 else l[:400] + " ...") for l in raw if ts.match(l)][-n:]


# ----------------------------------------------------------------------------- actions
def do_action(name, acct="qwen"):
    job = engine_job()
    jid = job["id"] if job else None
    if name == "ping":
        res = {}
        for label, url in (("ollama /api/version", OLLAMA + "/api/version"), ("ollama /api/ps", OLLAMA + "/api/ps"), ("ollama /api/tags", OLLAMA + "/api/tags")):
            t = time.time()
            try:
                http_json(url, None, 4)
                res[label] = f"{int((time.time() - t) * 1000)} ms"
            except Exception as e:
                res[label] = "FAILED: " + str(e)[:60]
        port = llama_port()
        if port:
            t = time.time()
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3).read()
                res["llama-server /health"] = f"{int((time.time() - t) * 1000)} ms"
            except Exception as e:
                res["llama-server /health"] = "busy/err: " + str(e)[:50]
        t = time.time()
        try:
            http_json(HL_INFO, {"type": "allMids"}, 5)
            res["hyperliquid allMids"] = f"{int((time.time() - t) * 1000)} ms"
        except Exception as e:
            res["hyperliquid allMids"] = "FAILED: " + str(e)[:60]
        return {"ok": True, "detail": res, "note": "Ping uses lightweight metadata endpoints only; it never starts an inference."}
    if name in ("pause", "resume"):
        if not jid:
            return {"ok": False, "error": "engine cron job not found"}
        out = run([str(HERMES), "cron", name, jid], 20)
        return {"ok": True, "detail": out.strip()[-300:]}
    if name == "scan":
        out = subprocess.run([sys.executable, str(LAB / "paper_engine.py")], capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW)
        _cache.pop("state", None)
        return {"ok": out.returncode == 0, "detail": (out.stdout or "(no events - nothing to report)").strip()[-600:] + (out.stderr[-300:] if out.returncode else "")}
    if name == "close_all":
        out = subprocess.run([sys.executable, str(LAB / "paper_engine.py"), "--close-all", "--account", acct if acct in ACCT else "qwen"], capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        _cache.pop("state", None)
        return {"ok": out.returncode == 0, "detail": out.stdout.strip()[-600:] or out.stderr[-300:]}
    return {"ok": False, "error": "unknown action"}


# ----------------------------------------------------------------------------- http
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        b = body if isinstance(body, bytes) else json.dumps(body, allow_nan=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        # defence in depth: no sniffing, no framing, no referrer leaks, no outside connections from the page
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def _is_loopback(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _local_only(self):
        """Loopback clients (this PC): Host header must be local (DNS-rebinding guard).
        Remote clients: only Tailscale addresses (100.64.0.0/10), and only when PANEL_REMOTE=1. Read-only (see do_POST)."""
        if self._is_loopback():
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost", "[::1]")
        if not REMOTE:
            return False
        try:
            import ipaddress
            return ipaddress.ip_address(self.client_address[0]) in ipaddress.ip_network("100.64.0.0/10")
        except Exception:
            return False

    def do_GET(self):
        if not self._local_only():
            return self._send(403, {"error": "local only"})
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path in ("/overview", "/overview.html"):  # read-only all-in-one view (overview.html)
                return self._send(200, (HERE / "overview.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/state":
                return self._send(200, build_state())
            if u.path == "/api/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                while True:
                    try:
                        frame = b"data: " + json.dumps(build_state(), allow_nan=False, default=str).encode() + b"\n\n"
                    except Exception:  # one bad frame (e.g. a NaN) must not kill the stream or send a 500 mid-stream
                        frame = b": skipped\n\n"
                    self.wfile.write(frame)
                    self.wfile.flush()
                    time.sleep(2)
            if u.path == "/api/decisions":
                return self._send(200, decisions(int(q.get("limit", 50)), q.get("status", ""), q.get("q", "")))
            if u.path == "/api/decision":
                for r in reversed(jsonl(LAB / "decisions.jsonl", tail=3500)):
                    if str(r.get("ts")) == q.get("ts") and r.get("coin") == q.get("coin"):
                        return self._send(200, r)
                return self._send(404, {"error": "not found (rotated out of history)"})
            if u.path == "/api/trade":
                ac = q.get("acct", "qwen") if q.get("acct") in ACCT else "qwen"
                for r in closed_trades(ac):  # two trades can close in the same tick: match the coin too when given
                    if str(r.get("timestamp")) == q.get("ts") and (not q.get("coin") or r.get("token") == q.get("coin")):
                        return self._send(200, r)
                st = jload(LAB / ACCT[ac][0], {})
                for p in st.get("open_positions", []):
                    if str(p.get("entry_ts")) == q.get("ts"):
                        return self._send(200, p)
                return self._send(404, {"error": "not found"})
            if u.path == "/api/chart":
                ac, coin = q.get("acct", "qwen"), q.get("coin", "")
                if ac not in ACCT or not COIN_RE.match(coin):
                    return self._send(400, {"error": "bad request"})
                pl = chart_payload(ac, coin)  # only coins with an OPEN position in that account are served
                return self._send(200 if pl else 404, pl or {"error": "no open position"})
            if u.path == "/api/history":
                return self._send(200, history(q.get("h", 6)))
            if u.path == "/api/logs":
                return self._send(200, {"lines": get_logs(q.get("src", "agent"), q.get("n", 200), q.get("errors_only") == "1")})
            return self._send(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as e:
            try:
                return self._send(500, {"error": str(e)[:200]})
            except Exception:
                return

    def do_POST(self):
        if not self._is_loopback() or not self._local_only() or self.headers.get("X-Panel") != "1":  # remote = view only
            return self._send(403, {"error": "forbidden"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            name = body.get("action")
            if name in ("pause", "resume", "scan", "close_all") and body.get("confirm") is not True:
                return self._send(400, {"error": "confirmation required"})
            return self._send(200, do_action(name, body.get("account", "qwen")))
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)[:200]})


def main():
    try:
        _hist_load()
    except Exception:
        pass
    threading.Thread(target=sampler, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0" if REMOTE else "127.0.0.1", PORT), H)
    srv.daemon_threads = True
    print(f"Control panel: http://127.0.0.1:{PORT}   (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

