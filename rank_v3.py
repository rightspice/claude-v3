#!/usr/bin/env python3
"""Temarankning v3: skriver docs/v3.html (version 2 ligger kvar i docs/index.html).
Kor:  python rank_v3.py          (riktig data via Yahoo Finance)
      python rank_v3.py --demo   (slumpdata, for att testa layouten)
"""
import datetime as dt
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
DEMO = "--demo" in sys.argv
PERIODS = {"1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252}  # handelsdagar
KEYS = ("1M", "3M", "6M")
MODE_NAMES = ["BULL", "BEAR"]


def load_json(name, default):
    p = os.path.join(ROOT, name)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def save_json(name, data):
    with open(os.path.join(ROOT, name), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


CFG = load_json("themes.json", None)
if CFG is None:
    sys.exit("themes.json saknas eller ar trasig")
W = CFG["weights"]
BENCH = CFG["benchmarks"]
THEMES = CFG["themes"]
SECTORS = CFG["sectors"]
RADAR = CFG["radar"]
MODES = {k: CFG["modes"][k] for k in MODE_NAMES}
MIN_PASS = CFG.get("min_pass", 2)
MIN_MEM = CFG.get("min_theme_members", 3)
TRAPS = {
    "TE": "T1 Energy (solar/batteri), inte TE Connectivity (TEL)",
    "VG": "Venture Global (LNG), inte Vonage",
    "QMCO": "Quantum Corp: datalagring, inte quantum computing",
    "QSI": "Quantum-Si: protein-sekvensering, inte quantum computing",
    "SPCX": "Behöver verifieras (SpaceX?)",
    "ARXS": "Arxis, Inc.: aerospace/defense, IPO apr 2026",
    "KRMN": "Karman Space & Defense",
    "NIQ": "NIQ Global Intelligence (NielsenIQ)",
    "DD": "DuPont, inte DDD (3D Systems)",
}
TRAPS.update(CFG.get("name_traps", {}))


# ---------- data ----------
def fetch_prices(tickers):
    if DEMO:
        idx = pd.bdate_range(end=dt.date.today(), periods=300)
        rng = np.random.default_rng(23)
        close, vol = {}, {}
        for t in tickers:
            mu = rng.normal(0.0012, 0.0030)
            close[t] = 100 * np.cumprod(1 + rng.normal(mu, 0.024, len(idx)))
            vol[t] = rng.integers(800_000, 3_000_000, len(idx)).astype(float)
        c = pd.DataFrame(close, index=idx)
        v = pd.DataFrame(vol, index=idx)
        if "ARXS" in c.columns:
            c["ARXS"] = c["ARXS"].where(c.index > idx[-90])
        return c, v
    import yfinance as yf
    df = yf.download(tickers, period="15mo", auto_adjust=True, progress=False, threads=True)
    return df["Close"].dropna(how="all"), df["Volume"]


def get_names(tickers):
    names = load_json("names.json", {})
    missing = [t for t in tickers if not names.get(t)]
    if DEMO:
        for t in missing:
            names[t] = t + " Inc."
        return names
    import yfinance as yf

    def one(t):
        try:
            i = yf.Ticker(t).get_info()
            return t, i.get("shortName") or i.get("longName") or ""
        except Exception:
            return t, ""

    with ThreadPoolExecutor(6) as ex:
        for t, n in ex.map(one, missing):
            names[t] = n
    save_json("names.json", names)
    return names


def get_fundamentals(tickers, today):
    """Grov indikation fran Yahoo (C och I). Visas som ej verifierad."""
    fund = load_json("fundamentals.json", {})
    limit = (dt.date.fromisoformat(today) - dt.timedelta(days=7)).isoformat()
    need = [t for t in tickers if t not in fund or fund[t].get("date", "") < limit]
    if DEMO:
        rng = np.random.default_rng(5)
        return {t: {"eps": float(rng.normal(30, 40)), "rev": float(rng.normal(25, 20)), "inst": float(rng.uniform(30, 95))} for t in tickers}
    import yfinance as yf

    def one(t):
        try:
            i = yf.Ticker(t).get_info()
            f = lambda k: (round(i[k] * 100, 1) if i.get(k) is not None else None)
            return t, {"date": today, "eps": f("earningsQuarterlyGrowth"), "rev": f("revenueGrowth"), "inst": f("heldPercentInstitutions")}
        except Exception:
            return t, {"date": today, "eps": None, "rev": None, "inst": None}

    with ThreadPoolExecutor(4) as ex:
        for t, d in ex.map(one, need):
            fund[t] = d
    save_json("fundamentals.json", fund)
    return {t: fund.get(t, {}) for t in tickers}


# ---------- berakningar ----------
MONTHS = {"1M": 1, "3M": 3, "6M": 6, "1Y": 12}


def perfs(s):
    s = s.dropna()
    out = {}
    for k in PERIODS:
        if k == "1W":
            out[k] = float((s.iloc[-1] / s.iloc[-6] - 1) * 100) if len(s) > 5 else None
            continue
        pos = s.index.searchsorted(s.index[-1] - pd.DateOffset(months=MONTHS[k]), side="right") - 1
        out[k] = float((s.iloc[-1] / s.iloc[pos] - 1) * 100) if pos >= 0 else None
    return out


def score(p):
    if any(p.get(k) is None for k in W):
        return None
    return sum(p[k] * w for k, w in W.items())


def above(s, n):
    s = s.dropna()
    if len(s) < n:
        return None
    return bool(s.iloc[-1] > s.tail(n).mean())


def sample(v, step=3):
    v = list(v)
    idx = list(range(0, len(v), step))
    if idx[-1] != len(v) - 1:
        idx.append(len(v) - 1)
    return [round(float(v[i]), 1) for i in idx]


def norm_series(s, n=126):
    s = s.dropna().tail(n + 1)
    if len(s) < n + 1:
        return None
    return sample(s / s.iloc[0] * 100)


def updown(c, v, n=20):
    d = c.diff().tail(n)
    vv = v.reindex(c.index).tail(n)
    up = float(vv[d > 0].sum())
    dn = float(vv[d < 0].sum())
    return round(up / dn, 2) if dn > 0 else None


def passn(per, th):
    return sum(1 for k in KEYS if per.get(k) is not None and per[k] >= th[k])


def fmt(v):
    if v is None:
        return "–"
    return f"{v:+.1f}".replace(".", ",").replace("-", "−") + " %"


def arrow(c):
    return "" if c in (None, 0) else (f" ▲{c}" if c > 0 else f" ▼{-c}")


def main():
    now = dt.datetime.now(ZoneInfo("Europe/Stockholm"))
    today = now.strftime("%Y-%m-%d")
    ny = now.astimezone(ZoneInfo("America/New_York"))
    prelim = ny.weekday() < 5 and (9, 30) <= (ny.hour, ny.minute) < (16, 0)

    all_theme_t = sorted({t for ts in THEMES.values() for t in ts})
    tickers = sorted(set(all_theme_t) | set(BENCH) | set(SECTORS) | set(RADAR))
    close, vol = fetch_prices(tickers)
    tp = {t: perfs(close[t]) for t in tickers if t in close.columns and close[t].notna().sum() > 1}
    missing = [t for t in all_theme_t if t not in tp]

    # ----- datakontroll: publicera inte en trasig sida -----
    if not DEMO:
        bad_bench = [b for b in ("SPY", "QQQ") if b not in tp]
        if bad_bench or len(missing) > 0.3 * len(all_theme_t):
            print("DATAFEL: saknar", bad_bench, "och", len(missing), "av", len(all_theme_t), "tickers. Sidan uppdateras inte.")
            sys.exit(1)

    names = get_names(all_theme_t)
    bscore = {b: score(tp[b]) for b in BENCH if b in tp}

    # ----- per aktie -----
    sc_all = {t: score(tp[t]) for t in all_theme_t if t in tp and score(tp[t]) is not None}
    ordered = sorted(sc_all, key=lambda t: sc_all[t])
    rs = {t: int(round(i / max(len(ordered) - 1, 1) * 99)) for i, t in enumerate(ordered)}
    spy3 = tp.get("SPY", {}).get("3M")
    met = {}
    n50 = n200 = c50 = c200 = hi = 0
    for t in all_theme_t:
        if t not in tp:
            continue
        s = close[t].dropna()
        near = float((s.iloc[-1] / s.tail(252).max() - 1) * 100)
        v = vol[t].dropna() if t in vol.columns else pd.Series(dtype=float)
        volx = float(v.tail(10).mean() / v.tail(50).mean()) if len(v) >= 50 and v.tail(50).mean() > 0 else None
        a50, a200 = above(s, 50), above(s, 200)
        if a50 is not None:
            n50 += 1
            c50 += int(a50)
        if a200 is not None:
            n200 += 1
            c200 += int(a200)
        if near >= -3:
            hi += 1
        met[t] = {"near": round(near, 1), "volx": None if volx is None else round(volx, 2),
                  "ud": updown(s, v) if len(v) else None, "spark": sample(s.tail(61) / s.tail(61).iloc[0] * 100, 2)}
    b50 = round(c50 / n50 * 100) if n50 else None
    b200 = round(c200 / n200 * 100) if n200 else None

    # ----- marknad och foreslaget lage -----
    market = []
    for b in BENCH:
        if b in tp:
            market.append({"t": b, "per": tp[b], "up50": above(close[b], 50), "up200": above(close[b], 200)})
    idx = [m for m in market if m["t"] in ("SPY", "QQQ")]
    reasons = []
    both50 = bool(idx) and all(m["up50"] for m in idx)
    both200 = bool(idx) and all(m["up200"] for m in idx)
    any_u200 = any(m["up200"] is False for m in idx)
    reasons.append("SPY och QQQ " + ("båda över" if both50 else "inte båda över") + " 50d")
    reasons.append("SPY och QQQ " + ("båda över" if both200 else "inte båda över") + " 200d")
    if b50 is not None:
        reasons.append(f"{b50} % av dina bolag över 50d, {b200} % över 200d, {hi} nära 52v-high")
    weak = any_u200 or (not both50 and (b50 if b50 is not None else 50) < 40)
    suggest = 1 if weak else 0
    m_text = "🟡 Svag marknad" if weak else ("🟢 Stark marknad" if both50 and (b50 or 0) >= 60 else "🟢 Uppåttrend, men blandad bredd")

    # ----- teman -----
    rows, small = [], []
    for name, ts in THEMES.items():
        have = [t for t in ts if t in tp]
        per = {}
        for k in PERIODS:
            vals = [tp[t][k] for t in have if tp[t][k] is not None]
            per[k] = float(np.median(vals)) if vals else None
        members = [{"t": t, "name": names.get(t, ""), "per": tp[t], "score": score(tp[t])} for t in have]
        members.sort(key=lambda m: (m["score"] is None, -(m["score"] or 0)))
        if len(have) < MIN_MEM:
            small.append({"name": name, "members": members})
            continue
        cols = []
        for t in have:
            s = close[t].dropna().tail(127)
            if len(s) == 127:
                cols.append((s / s.iloc[0] * 100).reset_index(drop=True))
        series = sample(pd.concat(cols, axis=1).median(axis=1)) if cols else None
        rows.append({"name": name, "n": len(ts), "per": per, "score": score(per), "members": members, "series": series})
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))

    srows = []
    for e, label in SECTORS.items():
        if e in tp:
            srows.append({"etf": e, "label": label, "per": tp[e], "score": score(tp[e]), "series": norm_series(close[e])})
    srows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))

    # ----- rankforandring (egen historikfil) -----
    history = load_json("history_v3.json", [])
    ranks = {r["name"]: i + 1 for i, r in enumerate(rows)}
    sranks = {r["etf"]: i + 1 for i, r in enumerate(srows)}
    prev = None
    for h in history:
        if h["date"] < today:
            prev = h
    for r in rows:
        r["rank"] = ranks[r["name"]]
        r["chg"] = (prev["ranks"].get(r["name"]) - r["rank"]) if prev and r["name"] in prev.get("ranks", {}) else None
    for r in srows:
        r["rank"] = sranks[r["etf"]]
        r["chg"] = (prev["sectors"].get(r["etf"]) - r["rank"]) if prev and r["etf"] in prev.get("sectors", {}) else None
    if not DEMO:
        history = [h for h in history if h["date"] != today] + [{"date": today, "ranks": ranks, "sectors": sranks}]
        save_json("history_v3.json", history[-120:])

    # ----- aktier: ALLA skickas till sidan, webblasaren filtrerar med dina granser -----
    themes_of, rank_in_theme = {}, {}
    for r in rows:
        for i, m in enumerate(r["members"]):
            themes_of.setdefault(m["t"], []).append(r["name"])
            rank_in_theme.setdefault(m["t"], i + 1)
    for sm in small:
        for m in sm["members"]:
            themes_of.setdefault(m["t"], []).append(sm["name"] + " (litet tema)")
    top_by_score = sorted(sc_all, key=lambda t: -sc_all[t])[:40]
    fund = get_fundamentals(top_by_score, today)
    stocks = []
    for t in sc_all:
        mt = met[t]
        f = fund.get(t, {})
        stocks.append({
            "t": t, "name": names.get(t, ""), "themes": themes_of.get(t, []), "per": tp[t], "score": sc_all[t],
            "near": mt["near"], "volx": mt["volx"], "ud": mt["ud"], "rs": rs[t], "spark": mt["spark"],
            "N": "g" if mt["near"] >= -10 else "y",
            "S": "g" if (mt["ud"] is not None and mt["ud"] >= 1.2) else "y",
            "L": "g" if (rs[t] >= 80 and spy3 is not None and tp[t]["3M"] is not None and tp[t]["3M"] > spy3) else "y",
            "eps": f.get("eps"), "rev": f.get("rev"), "inst": f.get("inst"),
            "trap": TRAPS.get(t, ""), "short": tp[t]["6M"] is None,
        })
    stocks.sort(key=lambda s: -s["score"])

    # ----- Comeback Alert -----
    cb_t = [r for r in rows if r["per"]["1W"] is not None and r["per"]["1M"] is not None and r["per"]["1W"] > 0 and r["per"]["1M"] > 5
            and ((r["per"]["3M"] or 0) < 0 or (r["per"]["6M"] or 0) < 0)]
    cb_t.sort(key=lambda r: -r["per"]["1M"])
    cb_s = [s for s in stocks if s["per"]["1W"] is not None and s["per"]["1M"] is not None and s["per"]["1W"] > 0 and s["per"]["1M"] >= 10
            and ((s["per"]["3M"] or 0) < 0 or (s["per"]["6M"] or 0) < 0)]
    cb_s.sort(key=lambda s: -s["per"]["1M"])
    comeback = {
        "themes": [{"name": r["name"], "per": r["per"]} for r in cb_t[:5]],
        "stocks": [{"t": s["t"], "name": s["name"], "per": s["per"]} for s in cb_s[:8]],
    }

    # ----- radar -----
    radar = []
    for e, label in RADAR.items():
        if e in tp and score(tp[e]) is not None:
            s = score(tp[e])
            beats_all = all(s > v for v in bscore.values() if v is not None)
            beats_q = "QQQ" in bscore and s > bscore["QQQ"]
            flag = "🟢 SCREEN THIS" if beats_all and tp[e]["1M"] > 0 and tp[e]["3M"] > 0 else ("🟡 WATCH" if beats_q else "")
            radar.append({"etf": e, "label": label, "per": tp[e], "score": s, "flag": flag})
    radar.sort(key=lambda r: -r["score"])

    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    save_json(os.path.join("docs", "groups.json"), {"date": today, "suggest": suggest, "m_text": m_text,
              "top_themes": [{"name": r["name"], "members": [m["t"] for m in r["members"]]} for r in rows[: CFG.get("top_themes", 5)]]})
    short_hist = [s["t"] for s in stocks if s["short"]]
    top_t = rows[: CFG.get("top_themes", 5)]
    top_s = srows[: CFG.get("top_sectors", 5)]
    data = {
        "date": now.strftime("%Y-%m-%d %H:%M"), "prelim": prelim, "weights": W, "modes": MODES, "min_pass": MIN_PASS,
        "top_stocks": CFG.get("top_stocks", 10), "min_members": MIN_MEM, "suggest": suggest, "m_text": m_text, "reasons": reasons,
        "breadth": {"b50": b50, "b200": b200, "hi": hi, "n": n50}, "market": market,
        "spy_series": norm_series(close["SPY"]) if "SPY" in close.columns else None,
        "qqq_series": norm_series(close["QQQ"]) if "QQQ" in close.columns else None,
        "sectors": top_s, "themes": top_t, "small": [{"name": s["name"], "members": s["members"]} for s in small],
        "stocks": stocks, "comeback": comeback, "radar": radar[:3], "missing": missing, "short_hist": short_hist,
    }
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.replace("__CSS__", CSS).replace("__DATA__", blob)
    out = os.path.join(ROOT, "docs")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "v3.html"), "w", encoding="utf-8") as f:
        f.write(page)

    # ----- sammanfattning -----
    th = MODES[MODE_NAMES[suggest]]
    L = [f"📊 Temarankning v3 {today}", f"{m_text} · föreslaget läge: {MODE_NAMES[suggest]}", ""]
    L.append("Sektorer: " + ", ".join(f"{r['label']}{arrow(r['chg'])}" for r in top_s))
    L.append("Teman: " + ", ".join(f"{r['name']}{arrow(r['chg'])}" for r in top_t))
    pick = sorted([s for s in stocks if passn(s["per"], th) >= MIN_PASS], key=lambda s: (-passn(s["per"], th), -s["score"]))[:5]
    if pick:
        L.append(f"Aktier ({MODE_NAMES[suggest]}): " + ", ".join(s["t"] for s in pick))
    if comeback["themes"] or comeback["stocks"]:
        L.append("Comeback: " + ", ".join([c["name"] for c in comeback["themes"][:2]] + [c["t"] for c in comeback["stocks"][:4]]))
    if prelim:
        L.append("(Preliminärt: USA-börsen är öppen)")
    if missing:
        L.append("Ingen data: " + ", ".join(missing))
    summary = "\n".join(L)
    with open(os.path.join(out, "summary_v3.txt"), "w", encoding="utf-8") as f:
        f.write(summary)
    print(summary)


CSS = r"""
:root{--bg:#000000;--card:#0d0d0d;--line:#333333;--txt:#cfcfcf;--mut:#8a8a8a;--g:#2ecc8c;--r:#f06262;--y:#f5c542;--b:#6e6e6e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 system-ui,sans-serif;padding:0 16px 40px}
a{color:inherit}.sm{color:var(--mut);font-size:11px}.pos{color:var(--g)}.neg{color:var(--r)}
header{padding:16px 0 8px}h1{font-size:26px;margin:2px 0}h2{font-size:13px;margin:26px 0 10px;color:var(--mut);text-transform:uppercase;letter-spacing:.07em}
.pre{display:inline-block;margin-top:6px;background:rgba(245,197,66,.18);color:var(--y);border-radius:8px;padding:3px 10px;font-size:12px}
.pager{position:sticky;top:0;z-index:5;background:var(--bg);padding:10px 0;border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:12px;align-items:center}
.nav{background:var(--card);border:1px solid var(--line);color:var(--txt);border-radius:10px;width:44px;height:44px;font-size:18px;cursor:pointer}
.nav:hover{border-color:var(--b)}.mid{min-width:180px;text-align:center}.mn{font-size:22px;font-weight:700;letter-spacing:.08em}.ms{font-size:11px;color:var(--mut)}
.dots3{display:flex;gap:6px;justify-content:center;margin-top:4px}.dots3 i{width:7px;height:7px;border-radius:50%;background:var(--line)}.dots3 i.on{background:var(--b)}
.sug{display:inline-block;margin-top:2px;background:rgba(160,160,160,.18);color:#bdbdbd;border-radius:8px;padding:1px 8px;font-size:11px}
.thr{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-left:auto}.thr label{font-size:12px;color:var(--mut)}
.thr input{width:58px;background:var(--card);border:1px solid var(--line);color:var(--txt);border-radius:6px;padding:4px 6px;font-size:13px}
.rs{background:none;border:1px solid var(--line);color:var(--mut);border-radius:6px;padding:4px 10px;cursor:pointer;font-size:12px}
.bench{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(170px,100%),1fr));gap:10px}
.b{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}.b .t{font-weight:700}.b .s{font-size:12px;color:var(--mut)}
.b .p{display:flex;gap:8px;font-size:11px;margin-top:6px;flex-wrap:wrap}.mst{margin-bottom:6px;font-size:16px;font-weight:600}.why{color:var(--mut);font-size:12px;margin-bottom:10px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(330px,100%),1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.ch1{display:flex;align-items:center;gap:8px;margin-bottom:10px;flex-wrap:wrap}.rk{color:var(--mut);font-size:13px}.nm{font-size:15px;font-weight:600}
.sc{margin-left:auto;font-size:12px;color:var(--mut)}.sc b{color:var(--txt)}.up{color:var(--g);font-size:12px}.dn{color:var(--r);font-size:12px}
.chips{display:grid;grid-template-columns:repeat(4,1fr);gap:5px;margin-bottom:10px}.chip{border-radius:6px;padding:4px 0;text-align:center;font-size:12px}.chip span{display:block;font-size:10px;color:var(--mut)}
.chips3{display:grid;grid-template-columns:repeat(3,1fr);gap:5px;margin:6px 0}
.ch{width:100%;height:64px;display:block;margin-bottom:4px}.leg{font-size:10px;color:var(--mut);margin-bottom:10px}
.ld{display:grid;grid-template-columns:50px 1fr 120px;gap:8px;align-items:center;font-size:12px;margin-bottom:5px}.bar{height:7px;border-radius:4px;background:#1a1a1a}.bar i{display:block;height:7px;border-radius:4px}
.fg{background:var(--g)}.fy{background:var(--y)}.fn{background:#555555}.dd{border-top:1px solid var(--line);margin-top:10px;padding-top:8px;font-size:12px;color:var(--mut)}.dd b{color:var(--txt)}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;min-width:1000px}th,td{padding:5px 6px;font-size:12px;text-align:center;border-bottom:1px solid var(--line)}
th{color:var(--mut);font-weight:500;font-size:11px}td.l,th.l{text-align:left}.pc{display:block;border-radius:5px;padding:3px 0}.pc.ok{outline:1px solid var(--g)}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:600}.pg{background:rgba(46,204,140,.2);color:var(--g)}.py{background:rgba(245,197,66,.2);color:var(--y)}
.tk{font-weight:700;text-decoration:none}.tk:hover{text-decoration:underline}.btn{background:var(--card);border:1px solid var(--line);color:var(--txt);border-radius:8px;padding:6px 12px;cursor:pointer;font-size:12px;margin-bottom:8px}
.tag{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;background:#1a1a1a;margin:2px 4px 2px 0}.fn2{font-size:11px;color:var(--mut);margin-top:8px}
.empty{padding:18px;color:var(--mut);text-align:center}.trap{color:var(--y);font-size:11px;margin-top:2px;text-align:left}.nw{background:#1a1a1a;color:var(--mut);border-radius:6px;padding:0 5px;font-size:10px;margin-left:4px}
.mob{display:none}
.tabs{position:sticky;top:0;z-index:10;display:flex;gap:4px;margin:0 -16px;padding:6px 16px 0;background:#0a0a0a;border-bottom:2px solid var(--b)}
.tabs a{padding:7px 16px;text-decoration:none;border-radius:8px 8px 0 0;color:var(--mut);font-weight:600;font-size:13px}.tabs a.on{background:var(--b);color:#fff}.sk{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:10px}
.sk .top{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.sk .fl{font-size:12px;margin-top:6px;color:var(--mut)}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(380px,100%),1fr));gap:12px}
.row{display:grid;grid-template-columns:1fr repeat(4,56px);gap:6px;align-items:center;font-size:12px;padding:4px 0;border-bottom:1px solid var(--line)}.row .pc{font-size:11px}
@media(max-width:760px){.tbl{display:none}.mob{display:block}.thr{margin-left:0}h1{font-size:22px}}
body{font-size:13px}h1{font-size:20px}header{padding:10px 0 4px}h2{margin:16px 0 6px}
.card,.b,.sk{border-radius:8px;padding:9px 10px}.cards,.two{gap:8px}.chips{margin-bottom:6px}.ch{height:48px}.ld{margin-bottom:3px}
.pager{top:36px;padding:6px 0}.nav{width:34px;height:34px;font-size:15px}.mn{font-size:17px}
@media(max-width:760px){.pager{position:static}}
"""

TEMPLATE = r"""<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Temarankning v3</title><style>__CSS__</style></head><body>
<nav class="tabs"><a href="index.html">Styrka</a><a class="on" href="marknad.html">Marknad</a><a href="canslim.html">CANSLIM</a></nav>
<header><div class="sm">TEMARANKNING · VERSION 3</div><h1>Var finns styrkan just nu?</h1><div class="sm" id="meta"></div><div id="pre"></div></header>
<div class="pager" id="pager"></div>
<section id="market"></section><section id="sectors"></section><section id="themes"></section><section id="radar"></section><section id="stocks"></section><section id="comeback"></section><section id="small"></section><section id="missing"></section>
<noscript>Sidan behöver JavaScript.</noscript>
<script type="application/json" id="data">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const MODES=['BULL','BEAR'];
const SUB={BULL:'Stark marknad, höga krav',BEAR:'Svag marknad, lägre krav för fler alternativ'};
const PER=['1W','1M','3M','6M'];
const KEYS=['1M','3M','6M'];
let mode=D.suggest;
let thr=JSON.parse(JSON.stringify(D.modes));
try{const s=JSON.parse(localStorage.getItem('thr_v3')||'null');if(s){MODES.forEach(m=>{if(s[m])thr[m]=s[m]})}}catch(e){}
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=v=>v==null?'–':((v>=0?'+':'−')+Math.abs(v).toFixed(1).replace('.',',')+' %');
const fmt0=v=>v==null?'?':((v>=0?'+':'−')+Math.abs(v).toFixed(0)+' %');
const heat=v=>{if(v==null)return'';const a=Math.min(Math.abs(v)/30,1)*.55+.08;return 'background:rgba('+(v>=0?'46,204,140':'240,98,98')+','+a.toFixed(2)+')'};
const dot=x=>x==='g'?'🟢':'🟡';
function passN(per,th){let n=0;KEYS.forEach(k=>{if(per[k]!=null&&per[k]>=th[k])n++});return n}
function chg(c){return c==null?'':(c>0?'<span class="up">▲'+c+'</span>':(c<0?'<span class="dn">▼'+(-c)+'</span>':'<span class="sm">–</span>'))}
function chips(per){return '<div class="chips">'+PER.map(k=>'<div class="chip" style="'+heat(per[k])+'"><span>'+k+'</span>'+fmt(per[k])+'</div>').join('')+'</div>'}
function chart(a,b,lab,bl){
  if(!a)return '<div class="sm" style="margin-bottom:10px">Ingen kurva (för lite data)</div>';
  const all=a.concat(b||[]);const lo=Math.min.apply(null,all),hi=Math.max.apply(null,all);const W=300,H=64;
  const p=s=>s.map((v,i)=>(i/(s.length-1)*W).toFixed(1)+','+(H-4-(v-lo)/((hi-lo)||1)*(H-8)).toFixed(1)).join(' ');
  return '<svg viewBox="0 0 '+W+' '+H+'" preserveAspectRatio="none" class="ch">'+(b?'<polyline points="'+p(b)+'" fill="none" stroke="#666666" stroke-width="1.5" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/>':'')+'<polyline points="'+p(a)+'" fill="none" stroke="#d4d4d4" stroke-width="2" vector-effect="non-scaling-stroke"/></svg><div class="leg">ljus linje = '+esc(lab)+(b?' · streckad = '+bl:'')+' · 6 månader</div>';
}
function tvl(t){return 'https://www.tradingview.com/chart/?symbol='+encodeURIComponent(t)}
function tk(t){return '<a class="tk" href="'+tvl(t)+'" target="_blank" rel="noopener">'+esc(t)+'</a>'}

function renderStatic(){
  $('#meta').textContent='Uppdaterad '+D.date+' · temats värde = median av bolagen (minst '+D.min_members+' bolag) · poäng = '+KEYS.map(k=>Math.round(D.weights[k]*100)+' % '+k).join(' + ')+' · data: Yahoo Finance';
  $('#pre').innerHTML=D.prelim?'<span class="pre">Preliminärt: USA-börsen var öppen, dagens kurs är inte slutkurs</span>':'';
  let h='<h2>Marknad (M)</h2><div class="mst">'+esc(D.m_text)+' · föreslaget läge: '+MODES[D.suggest]+'</div><div class="why">'+D.reasons.map(esc).join(' · ')+'</div><div class="bench">';
  D.market.forEach(b=>{h+='<div class="b"><div class="t">'+b.t+'</div><div class="s">'+(b.up50==null?'?':(b.up50?'över':'under'))+' 50d · '+(b.up200==null?'?':(b.up200?'över':'under'))+' 200d</div><div class="p">'+PER.map(k=>'<span>'+k+' <span class="'+((b.per[k]||0)>=0?'pos':'neg')+'">'+fmt(b.per[k])+'</span></span>').join('')+'</div></div>'});
  $('#market').innerHTML=h+'</div>';
  h='<h2>Sektorer · topp '+D.sectors.length+'</h2><div class="cards">';
  D.sectors.forEach(s=>{h+='<div class="card"><div class="ch1"><span class="rk">#'+s.rank+'</span><span class="nm">'+esc(s.label)+'</span>'+chg(s.chg)+'<span class="sc">'+tk(s.etf)+' · poäng <b>'+fmt(s.score)+'</b></span></div>'+chips(s.per)+chart(s.series,D.spy_series,s.etf,'SPY')+'</div>'});
  $('#sectors').innerHTML=h+'</div>';

  h='<h2>Comeback Alert · tidig vändning (experiment)</h2><div class="two"><div class="card"><div class="sm" style="margin-bottom:6px">Teman: upp senaste veckan och månaden men fortfarande svaga på 3M eller 6M</div>';
  if(!D.comeback.themes.length)h+='<div class="sm">Inga teman just nu.</div>';
  D.comeback.themes.forEach(t=>{h+='<div class="row"><span>'+esc(t.name)+'</span>'+PER.map(k=>'<span class="pc" style="'+heat(t.per[k])+'">'+fmt0(t.per[k])+'</span>').join('')+'</div>'});
  h+='</div><div class="card"><div class="sm" style="margin-bottom:6px">Aktier: 1M minst +10 % och 1W upp, men 3M eller 6M under noll</div>';
  if(!D.comeback.stocks.length)h+='<div class="sm">Inga aktier just nu.</div>';
  D.comeback.stocks.forEach(s=>{h+='<div class="row"><span>'+tk(s.t)+' <span class="sm">'+esc(s.name)+'</span></span>'+PER.map(k=>'<span class="pc" style="'+heat(s.per[k])+'">'+fmt0(s.per[k])+'</span>').join('')+'</div>'});
  $('#comeback').innerHTML=h+'</div></div><div class="fn2">1W, 1M, 3M, 6M i den ordningen. Det här är en tidig varning och inte en köpsignal. Kontrollera alltid orsaken i chatten.</div>';

  h='<h2>Radar · topp 3 tema-ETF:er utanför dina teman</h2><div class="wrap"><table style="min-width:560px"><tr><th class="l">ETF</th><th class="l">Område</th>'+PER.map(k=>'<th>'+k+'</th>').join('')+'<th>Flagga</th></tr>';
  D.radar.forEach(r=>{h+='<tr><td class="l">'+tk(r.etf)+'</td><td class="l">'+esc(r.label)+'</td>'+PER.map(k=>'<td><span class="pc" style="'+heat(r.per[k])+'">'+fmt(r.per[k])+'</span></td>').join('')+'<td>'+esc(r.flag)+'</td></tr>'});
  $('#radar').innerHTML=h+'</table></div><div class="fn2">🟢 SCREEN THIS = slår SPY, QQQ och IWM med positiv 1M och 3M. 🟡 WATCH = slår QQQ.</div>';

  if(D.small.length){h='<h2>Teman med färre än '+D.min_members+' bolag · visas inte i rankingen</h2><div class="card">';
    D.small.forEach(s=>{h+='<div class="row" style="grid-template-columns:1fr"><span><b>'+esc(s.name)+'</b> '+s.members.map(m=>tk(m.t)+' <span class="sm">'+KEYS.map(k=>fmt0(m.per[k]).replace(' %','')).join(' · ')+' %</span>').join(' · ')+'</span></div>'});
    $('#small').innerHTML=h+'</div><div class="fn2">Ett tema med ett eller två bolag säger mer om bolaget än om temat. Bolagen ingår fortfarande i CANSLIM-screenern.</div>'}
  let m='';
  if(D.missing.length)m+='<h2>Ingen data hittades</h2><div class="sm" style="margin-bottom:6px">Kontrollera tickersymbolen (Yahoo kan använda annat format än TradingView).</div>'+D.missing.map(t=>'<span class="tag">'+esc(t)+'</span>').join('');
  if(D.short_hist.length)m+='<h2>För kort historik (ny aktie)</h2><div class="sm" style="margin-bottom:6px">Saknar 6 månaders kurser och kan inte klara 6M-gränsen.</div>'+D.short_hist.map(t=>'<span class="tag">'+esc(t)+'</span>').join('');
  $('#missing').innerHTML=m;
}

function renderPager(){
  const m=MODES[mode],th=thr[m];
  const sug=mode===D.suggest?'<div class="sug">Föreslaget av marknadsläget</div>':'<div><a href="#" class="sm" onclick="setMode('+D.suggest+');return false">Gå till föreslaget: '+MODES[D.suggest]+'</a></div>';
  $('#pager').innerHTML='<button class="nav" onclick="go(-1)" aria-label="Föregående sida">◀</button><div class="mid"><div class="mn">'+m+'</div><div class="ms">Sida '+(mode+1)+' av 2 · '+SUB[m]+'</div>'+sug+'<div class="dots3">'+MODES.map((x,i)=>'<i class="'+(i==mode?'on':'')+'"></i>').join('')+'</div></div><button class="nav" onclick="go(1)" aria-label="Nästa sida">▶</button><div class="thr">'+KEYS.map(k=>'<label>'+k+' ≥ <input type="number" id="th'+k+'" value="'+th[k]+'" min="0" step="5"> %</label>').join('')+'<button class="rs" onclick="resetThr()">Återställ</button></div>';
  KEYS.forEach(k=>{document.getElementById('th'+k).addEventListener('input',e=>{const v=parseFloat(e.target.value);if(!isNaN(v)){thr[MODES[mode]][k]=v;saveThr();renderBody()}})});
}
function saveThr(){try{localStorage.setItem('thr_v3',JSON.stringify(thr))}catch(e){}}
function setMode(i){mode=i;renderPager();renderBody()}
function go(d){setMode((mode+d+2)%2)}
function resetThr(){thr=JSON.parse(JSON.stringify(D.modes));saveThr();renderPager();renderBody()}
document.addEventListener('keydown',e=>{if(e.target.tagName==='INPUT')return;if(e.key==='ArrowLeft')go(-1);if(e.key==='ArrowRight')go(1)});

function themeCard(t,th,wt){
  const mem=t.members.map(m=>passN(m.per,th));
  const all3=mem.filter(n=>n>=3).length,two=mem.filter(n=>n>=D.min_pass).length;
  let lead='';
  t.members.slice(0,5).forEach(m=>{
    const n=passN(m.per,th);const c=n>=3?'fg':(n==2?'fy':'fn');
    const pct=m.score==null?4:Math.max(4,Math.min(100,m.score/wt*100));
    lead+='<div class="ld">'+tk(m.t)+'<div class="bar"><i class="'+c+'" style="width:'+pct.toFixed(0)+'%"></i></div><span class="sm" style="text-align:right">'+KEYS.map(k=>fmt0(m.per[k]).replace(' %','')).join(' · ')+' %</span></div>';
  });
  return '<div class="card"><div class="ch1"><span class="rk">#'+t.rank+'</span><span class="nm">'+esc(t.name)+'</span>'+chg(t.chg)+'<span class="sc">poäng <b>'+fmt(t.score)+'</b></span></div>'+chips(t.per)+chart(t.series,D.qqq_series,'temat','QQQ')+lead+'<div class="sm">Staplar: grön = alla tre gränser, gul = två, grå = färre. Siffror: 1M · 3M · 6M.</div><div class="dd"><b>'+all3+'</b> av '+t.members.length+' klarar alla tre · <b>'+two+'</b> klarar minst '+D.min_pass+'</div></div>';
}

function stockRow(s,th,i){
  const n=passN(s.per,th);
  const cell=k=>{const ok=s.per[k]!=null&&s.per[k]>=th[k];return '<td><span class="pc'+(ok?' ok':'')+'" style="'+heat(s.per[k])+'">'+fmt0(s.per[k])+'</span></td>'};
  const sp=s.spark||[];const lo=Math.min.apply(null,sp),hi=Math.max.apply(null,sp);
  const spk=sp.length?'<svg viewBox="0 0 70 22" width="70" height="22"><polyline fill="none" stroke="#d4d4d4" stroke-width="1.5" points="'+sp.map((v,j)=>(j/(sp.length-1)*70).toFixed(1)+','+(20-(v-lo)/((hi-lo)||1)*18).toFixed(1)).join(' ')+'"/></svg>':'';
  const nw=s.short?'<span class="nw">ny</span>':'';
  const trap=s.trap?'<div class="trap">⚠ '+esc(s.trap)+'</div>':'';
  return '<tr><td class="sm">'+(i+1)+'</td><td class="l">'+tk(s.t)+nw+'<div class="sm">'+esc(s.name)+'</div>'+trap+'</td><td class="l sm">'+esc(s.themes.join(', '))+'</td>'+cell('1M')+cell('3M')+cell('6M')+
    '<td><span class="pill '+(n>=3?'pg':'py')+'">'+n+' av 3</span></td><td>'+fmt(s.near)+'</td><td>'+(s.ud==null?'–':'×'+String(s.ud).replace('.',','))+'</td><td>'+s.rs+'</td>'+
    '<td title="EPS och sales senaste kvartalet från Yahoo, ej verifierad">🟡<div class="sm">'+fmt0(s.eps)+' / '+fmt0(s.rev)+'</div></td><td>'+dot(s.N)+'</td><td>'+dot(s.S)+'</td><td>'+dot(s.L)+'</td>'+
    '<td title="Institutionellt ägande från Yahoo, ej verifierad">🟡<div class="sm">'+(s.inst==null?'?':Math.round(s.inst)+' %')+'</div></td><td>'+spk+'</td></tr>';
}
function stockCard(s,th,i){
  const n=passN(s.per,th);
  return '<div class="sk"><div class="top"><span class="sm">'+(i+1)+'</span>'+tk(s.t)+(s.short?'<span class="nw">ny</span>':'')+'<span class="sm">'+esc(s.name)+'</span><span class="pill '+(n>=3?'pg':'py')+'" style="margin-left:auto">'+n+' av 3</span></div><div class="sm">'+esc(s.themes.join(', '))+'</div>'+
    '<div class="chips3">'+KEYS.map(k=>{const ok=s.per[k]!=null&&s.per[k]>=th[k];return '<div class="chip" style="'+heat(s.per[k])+(ok?';outline:1px solid #2ecc8c':'')+'"><span>'+k+'</span>'+fmt0(s.per[k])+'</div>'}).join('')+'</div>'+
    '<div class="fl">C 🟡 · N '+dot(s.N)+' · S '+dot(s.S)+' · L '+dot(s.L)+' · I 🟡 · RS '+s.rs+' · '+fmt(s.near)+' från 52v-high</div>'+(s.trap?'<div class="trap">⚠ '+esc(s.trap)+'</div>':'')+'</div>';
}

function renderBody(){
  const m=MODES[mode],th=thr[m];
  const wt=KEYS.reduce((a,k)=>a+D.weights[k]*th[k],0);
  let h='<h2>Teman · topp '+D.themes.length+' · '+m+'</h2><div class="cards">';
  D.themes.forEach(t=>{h+=themeCard(t,th,wt)});
  $('#themes').innerHTML=h+'</div>';
  renderTeaser();
}
let TOP=null,TOPERR=false;
function renderTeaser(){
  const m=MODES[mode];
  let h='<h2>CANSLIM · topp 5 aktier · '+m+'</h2><div class="card">';
  if(TOP){const l=(TOP.top[m]||[]);
    if(!l.length)h+='<div class="sm">Ingen aktie klarar alla filter i det här läget.</div>';
    l.forEach((x,i)=>{h+='<div class="row" style="grid-template-columns:24px 1fr auto"><span class="sm">'+(i+1)+'</span><span>'+tk(x.t)+' <span class="sm">'+esc(x.n)+' · '+esc(x.gl)+'</span></span><span class="sm">RS '+x.rs+'</span></div>'});
    h+='<div class="sm" style="margin-top:8px">Uppdaterad '+esc(TOP.date)+'</div>'}
  else h+='<div class="sm">'+(TOPERR?'Listan är inte skapad ännu.':'Hämtar…')+'</div>';
  $('#stocks').innerHTML=h+'<div style="margin-top:8px"><a href="canslim.html" style="color:#bdbdbd">Öppna hela CANSLIM-screenern →</a></div></div>';
}
fetch('canslim_top.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw 0;return r.json()}).then(j=>{TOP=j;renderTeaser()}).catch(()=>{TOPERR=true;renderTeaser()});
renderStatic();renderPager();renderBody();
</script></body></html>
"""

if __name__ == "__main__":
    main()
