#!/usr/bin/env python3
"""CANSLIM-screener (version 4, spar A). Skriver docs/canslim.html, docs/data.json och docs/canslim_top.json.
Kor:  python canslim.py          (riktig data: Nasdaq Trader + Yahoo Finance + SEC EDGAR)
      python canslim.py --demo   (slumpdata for att testa layouten, inget natverk)
Kor efter rank_v3.py (den skriver docs/groups.json som anvands for gruppfiltret).
"""
import datetime as dt
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import edgar_parse as ep
import sammanslagning
import styrka

ROOT = os.path.dirname(os.path.abspath(__file__))
DEMO = "--demo" in sys.argv
DOCS = os.path.join(ROOT, "docs")


def load_json(name, default, base=ROOT):
    p = os.path.join(base, name)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def save_json(name, data, base=ROOT, indent=None):
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, name), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent, separators=(",", ":") if indent is None else None)


CFG = load_json("themes.json", None)
if CFG is None:
    sys.exit("themes.json saknas eller ar trasig")
W = CFG["weights"]
BENCH = CFG["benchmarks"]
SECTORS = CFG["sectors"]
RADAR = CFG["radar"]
MODES = {k: CFG["modes"][k] for k in ("BULL", "BEAR")}
MODE_NAMES = list(MODES)
CS = CFG.get("canslim", {})
QMIN = CS.get("quarter_min", 25)
TOP_GROUPS = CS.get("top_groups", 5)
RS_MIN = CS.get("rs_min", 80)
RISE_MAX = CS.get("rise_max_rank", 12)
RISE_STEP = CS.get("rise_min_step", 3)
MAX_EDGAR = CS.get("max_edgar_per_run", 1200)
SEC_UA = os.environ.get("SEC_USER_AGENT", "").strip()
MONTHS = {"1M": 1, "3M": 3, "6M": 6}
KEYS = ("1M", "3M", "6M")

# Prisscanner, efter dina TradingView-skarmbilder. Perf-granserna kommer fran MODES (BULL/BEAR).
SCANS = {
    "1M": {"px": 0, "dvol": 4e6, "adr": (4, 30), "mcap": (5e8, 1e12), "vol10": 1e6},
    "3M": {"px": 4.0, "dvol": 3e6, "adr": (4, 30), "mcap": (3e8, None), "vol10": None},
    "6M": {"px": 4.0, "dvol": 3e6, "adr": (4, 30), "mcap": (1e9, None), "vol10": None},
}

SEC_MAP = {"Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF", "Consumer Cyclical": "XLY",
           "Consumer Defensive": "XLP", "Communication Services": "XLC", "Energy": "XLE", "Utilities": "XLU",
           "Real Estate": "XLRE", "Basic Materials": "XLB", "Industrials": "XLI"}
# Yahoos branschnamn -> tema-ETF (radar). Det som saknas faller tillbaka pa sektor.
IND_MAP = {
    "Semiconductors": "SOXX", "Semiconductor Equipment & Materials": "SOXX",
    "Software - Application": "IGV", "Software - Infrastructure": "IGV",
    "Security & Protection Services": "CIBR", "Biotechnology": "XBI",
    "Aerospace & Defense": "ITA", "Uranium": "URA", "Solar": "ICLN", "Utilities - Renewable": "ICLN",
    "Gold": "GDX", "Silver": "SIL", "Copper": "COPX", "Oil & Gas E&P": "XOP",
    "Other Industrial Metals & Mining": "XME", "Steel": "XME", "Coking Coal": "XME", "Aluminum": "XME",
    "Engineering & Construction": "PAVE", "Building Materials": "PAVE", "Infrastructure Operations": "PAVE",
}
TRAPS = {"TE": "T1 Energy (solar/batteri), inte TE Connectivity (TEL)", "VG": "Venture Global (LNG), inte Vonage",
         "QMCO": "Quantum Corp: datalagring, inte quantum computing", "QSI": "Quantum-Si: protein-sekvensering, inte quantum computing",
         "SPCX": "Behöver verifieras (SpaceX?)", "ARXS": "Arxis, Inc.: aerospace/defense, IPO apr 2026",
         "KRMN": "Karman Space & Defense", "NIQ": "NIQ Global Intelligence (NielsenIQ)", "DD": "DuPont, inte DDD (3D Systems)"}
TRAPS.update(CFG.get("name_traps", {}))
BAD_NAME = re.compile(r"\b(Warrants?|Rights?|Units?|Preferred|Notes?|Debentures?|Acquisition|SPAC|ETF|ETN|Trust|Fund|Subordinated)\b", re.I)


# ---------- universum ----------
def http_text(url):
    import requests
    for i in range(3):
        try:
            r = requests.get(url, timeout=60, headers={"User-Agent": SEC_UA or "Mozilla/5.0"})
            if r.status_code == 200:
                return r.text
        except Exception:
            pass
        time.sleep(2 * (i + 1))
    return None


def parse_dir(text, kind):
    out = {}
    lines = [l for l in text.splitlines() if "|" in l]
    head = lines[0].split("|")
    for l in lines[1:]:
        p = l.split("|")
        if len(p) < len(head) or p[0].startswith("File Creation"):
            continue
        r = dict(zip(head, p))
        if kind == "nasdaq":
            sym, name, test, etf = r.get("Symbol", ""), r.get("Security Name", ""), r.get("Test Issue"), r.get("ETF")
            ex = "NASDAQ"
        else:
            sym, name, test, etf = r.get("ACT Symbol", ""), r.get("Security Name", ""), r.get("Test Issue"), r.get("ETF")
            ex = "NYSE" if r.get("Exchange") == "N" else None
        if not ex or test == "Y" or etf == "Y" or not sym or BAD_NAME.search(name) or "%" in name or not re.fullmatch(r"[A-Z]{1,5}([.\-][A-Z])?", sym):
            continue
        out[sym.replace(".", "-")] = {"name": re.sub(r"\s*-\s*(Common Stock|Class [A-Z] Common Stock|Ordinary Shares).*$", "", name), "ex": ex}
    return out


def load_universe(extra):
    if DEMO:
        rng = np.random.default_rng(11)
        extra = [t for ts in CFG["themes"].values() for t in ts]
        u = {t: {"name": t + " Inc.", "ex": "NASDAQ"} for t in extra}
        for i in range(520):
            u[f"D{i:03d}"] = {"name": f"Demo {i} Corp", "ex": "NYSE" if i % 2 else "NASDAQ"}
        return u
    nas = http_text("https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt")
    oth = http_text("https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt")
    if nas and oth:
        u = parse_dir(nas, "nasdaq")
        u.update(parse_dir(oth, "other"))
        if len(u) > 3000:
            save_json("universe_v4.json", u)
            return u
    cached = load_json("universe_v4.json", {})
    if len(cached) > 3000:
        print("OBS: Nasdaq-listan kunde inte hämtas, använder sparad lista")
        return cached
    sys.exit("DATAFEL: kunde inte hamta aktielistan fran Nasdaq Trader och ingen sparad lista finns")


# ---------- priser ----------
def download_prices(tickers):
    """Returnerar dict med DataFrames Close/High/Low/Volume (index datum, kolumn ticker)."""
    if DEMO:
        idx = pd.bdate_range(end=dt.date.today(), periods=320)
        rng = np.random.default_rng(23)
        n = len(tickers)
        mu = rng.normal(0.0013, 0.0032, n)
        vol_sd = rng.uniform(0.018, 0.04, n)
        rets = rng.normal(mu, vol_sd, (len(idx), n))
        c = 40 * np.cumprod(1 + rets, axis=0) * rng.uniform(0.5, 6, n)
        spread = np.abs(rng.normal(0.03, 0.012, (len(idx), n)))
        v = rng.integers(200_000, 6_000_000, (len(idx), n)).astype(float)
        for j, t in enumerate(tickers):
            if t.startswith("D") and j % 17 == 0:
                c[:-90, j] = np.nan
            if t.startswith("D") and j % 23 == 0:
                c[:, j] *= 2.5 / c[-1, j]
        out = {"Close": pd.DataFrame(c, idx, tickers), "High": pd.DataFrame(c * (1 + spread), idx, tickers),
               "Low": pd.DataFrame(c * (1 - spread), idx, tickers), "Volume": pd.DataFrame(v, idx, tickers)}
        return out
    import yfinance as yf
    parts = {k: [] for k in ("Close", "High", "Low", "Volume")}
    chunk = 300
    failed = []
    for i in range(0, len(tickers), chunk):
        sub = tickers[i:i + chunk]
        df = None
        for attempt in range(2):
            try:
                df = yf.download(sub, period="15mo", auto_adjust=True, progress=False, threads=True)
                if df is not None and len(df) > 0:
                    break
            except Exception as e:
                print("yf.download-fel:", str(e)[:120])
            time.sleep(5)
        if df is None or len(df) == 0:
            failed += sub
            continue
        for k in parts:
            if k in df.columns.get_level_values(0):
                parts[k].append(df[k])
        time.sleep(1)
        print(f"  prisbatch {i // chunk + 1}/{(len(tickers) - 1) // chunk + 1}", flush=True)
    if not parts["Close"]:
        sys.exit("DATAFEL: inga kurser kunde hamtas fran Yahoo")
    return {k: pd.concat(v, axis=1) for k, v in parts.items()}


def month_pos(idx, n):
    """Radnummer for stangningen n kalendermanader fore sista dagen (som i TradingView)."""
    return idx.searchsorted(idx[-1] - pd.DateOffset(months=n), side="right") - 1


def etf_perf(series, back=0):
    s = series.dropna()
    if back:
        s = s.iloc[:-back]
    if len(s) < 130:
        return None
    return {k: float((s.iloc[-1] / s.iloc[month_pos(s.index, n)] - 1) * 100) for k, n in MONTHS.items()}


def grp_score(per):
    if any(per.get(k) is None for k in W):
        return None
    return sum(per[k] * w for k, w in W.items())


# ---------- meta (borsvarde, sektor, bransch, institutioner) ----------
def get_meta(cands, price, today):
    meta = load_json("meta_v4.json", {})
    limit = (dt.date.fromisoformat(today) - dt.timedelta(days=7)).isoformat()
    need = [t for t in cands if t not in meta or meta[t].get("date", "") < limit]
    if DEMO:
        rng = np.random.default_rng(5)
        secs = list(SEC_MAP)
        inds = list(IND_MAP) + ["Packaged Foods", "Banks - Regional", "Restaurants", "Apparel Retail"]
        for t in need:
            meta[t] = {"date": today, "mcap": float(10 ** rng.uniform(8.3, 11.3)), "px": float(price[t]), "sector": str(rng.choice(secs)),
                       "industry": str(rng.choice(inds)), "inst": float(rng.uniform(5, 95)), "name": ""}
        return meta, 0
    import yfinance as yf

    def one(t):
        for a in range(2):
            try:
                i = yf.Ticker(t).get_info()
                inst = i.get("heldPercentInstitutions")
                return t, {"date": today, "mcap": i.get("marketCap"), "px": float(price[t]), "sector": i.get("sector"),
                           "industry": i.get("industry"), "inst": None if inst is None else round(inst * 100, 1),
                           "name": i.get("shortName") or i.get("longName") or ""}
            except Exception:
                time.sleep(1.5)
        return t, None

    done = 0
    t0 = time.time()
    with ThreadPoolExecutor(5) as ex:
        for t, d in ex.map(one, need[:3000]):
            if d:
                meta[t] = d
                done += 1
    print(f"  meta hämtad för {done} av {len(need)} på {time.time() - t0:.0f}s")
    save_json("meta_v4.json", meta)
    return meta, len(need) - done


# ---------- EDGAR ----------
class Edgar:
    def __init__(self, ua):
        import requests
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.last = 0.0

    def get(self, url):
        for i in range(3):
            wait = 0.13 - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            try:
                r = self.s.get(url, timeout=90)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 404:
                    return None
                time.sleep(5 * (i + 1))
            except Exception:
                time.sleep(3 * (i + 1))
        return None

    def cik_map(self):
        js = self.get("https://www.sec.gov/files/company_tickers.json")
        if not js:
            return {}
        return {v["ticker"].upper(): int(v["cik_str"]) for v in js.values()}

    def facts(self, cik):
        return self.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")


NODATA_V = 2  # hoj nar tolkningen blir battre, sa provas alla "Hittar ej" om direkt


def yahoo_quarters(t, saved):
    """Kvartal fran Yahoo, sammanslagna med tidigare sparade (Yahoo visar bara de senaste)."""
    import yfinance as yf
    out = dict(saved or {})
    try:
        df = yf.Ticker(t).quarterly_income_stmt
        if df is None:
            return out
        for col in df.columns:
            def val(*names):
                for n in names:
                    if n in df.index and pd.notna(df.at[n, col]):
                        return float(df.at[n, col])
                return None
            q = {"eps": val("Diluted EPS", "Basic EPS"), "rev": val("Total Revenue"), "ni": val("Net Income")}
            if q["eps"] is not None:
                out[col.date().isoformat()] = q
    except Exception as e:
        print(f"  Yahoo-kvartal {t}: {str(e)[:80]}")
    return dict(sorted(out.items())[-12:])


def needs_refresh(c, today):
    if not c:
        return True
    age = (today - dt.date.fromisoformat(c["asof"])).days
    if c.get("status") == "ok" and c.get("v") != 3:
        return True
    if c.get("status") != "ok":
        return c.get("nv") != NODATA_V or age >= 7
    if age >= 45:
        return True
    exp = dt.date.fromisoformat(c["latest_end"]) + dt.timedelta(days=91)
    return age >= 1 and exp + dt.timedelta(days=8) <= today <= exp + dt.timedelta(days=60)


def get_fundamentals(tickers, today_d):
    cache = load_json("edgar_cache_v4.json", {})
    if DEMO:
        rng = np.random.default_rng(31)
        for i, t in enumerate(tickers):
            if t in cache:
                continue
            if rng.random() < 0.07:
                cache[t] = {"status": "nodata", "why": "Inga US GAAP-data (troligen utländskt bolag, 20-F/IFRS)", "asof": today_d.isoformat()}
                continue
            good = rng.random() < 0.55
            base = rng.uniform(28, 120) if good else rng.uniform(-10, 40)
            qs = []
            for k in range(5):
                end = dt.date(2026, 9, 30) - dt.timedelta(days=91 * k + k // 4)
                miss = rng.random() < 0.12
                eg = round(base * rng.uniform(0.5, 1.8) - (25 if miss else 0) + rng.normal(0, 8), 1)
                if rng.random() < 0.04:
                    qs.append({"e": end.strftime("%Y-%m"), "end": end.isoformat(), "eg": 140.0, "rg": round(base * rng.uniform(0.4, 1.2), 1), "t": 1, "l": 0, "filed": ""})
                    continue
                qs.append({"e": end.strftime("%Y-%m"), "end": end.isoformat(), "eg": min(eg, 2400), "rg": round(base * rng.uniform(0.4, 1.2) - (10 if miss else 0), 1), "t": 0, "l": 0, "filed": ""})
            est = (today_d + dt.timedelta(days=int(rng.integers(1, 75)))).isoformat()
            ys = []
            for k in range(3):
                g = round(float(rng.normal(base if good else 5, 30)), 1)
                ys.append({"y": 2025 - k, "eg": g, "t": 0, "l": 1 if g < -60 else 0})
            if rng.random() < 0.15:
                qs[4].update({"eg": 80.0, "l": 1, "t": 0})
            if rng.random() < 0.15:
                qs[3].update({"eg": -45.0, "l": 0, "t": 0})
            cache[t] = {"status": "ok", "v": 3, "roe_info": {"y": 2025, "ni": 12e6, "eq": 80e6}, "years": ys, "q": qs, "roe": round(float(rng.normal(16, 12)), 1) if rng.random() > 0.1 else None,
                        "dil": round(float(rng.normal(3, 8)), 1), "est_next": est, "latest_end": qs[0]["end"], "asof": today_d.isoformat()}
        return cache, 0, ""
    if not SEC_UA or "@" not in SEC_UA:
        return cache, len(tickers), "Hemligheten SEC_USER_AGENT saknas (se guiden). Utan den hämtas inga kvartalsdata."
    ed = Edgar(SEC_UA)
    cmap = ed.cik_map()
    if not cmap:
        return cache, len(tickers), "Kunde inte hämta SEC:s tickerlista"
    yq = load_json("yahoo_kvartal.json", {})
    todo = [t for t in tickers if needs_refresh(cache.get(t), today_d)]
    todo.sort(key=lambda t: (t in cache, cache.get(t, {}).get("asof", "")))
    print(f"  EDGAR: {len(todo)} bolag att hämta/uppdatera (max {MAX_EDGAR})")
    t0 = time.time()
    n = 0
    for t in todo:
        if n >= MAX_EDGAR or time.time() - t0 > 45 * 60:
            break
        cik = cmap.get(t.upper())
        try:
            js = ed.facts(cik) if cik else None
            res = ep.summarize(js, today_d) if js else {"status": "nodata", "why": "SEC svarade inte" if cik else "Hittar inte bolaget hos SEC (ofta utländskt bolag)"}
        except Exception as e:
            res = {"status": "nodata", "why": "Tolkningsfel: " + str(e)[:60]}
        old = cache.get(t) or {}
        if res.get("status") == "nodata":
            if old.get("status") == "ok" and old.get("src") != "yahoo" and (today_d - dt.date.fromisoformat(old["latest_end"])).days <= 200:
                continue  # behall gammal bra SEC-data vid tillfalligt fel
            yq[t] = yahoo_quarters(t, yq.get(t))
            res = ep.summarize_yahoo(yq[t], today_d) or res
        if res.get("status") == "nodata":
            res["nv"] = NODATA_V
        res["asof"] = today_d.isoformat()
        cache[t] = res
        n += 1
    save_json("edgar_cache_v4.json", cache)
    save_json("yahoo_kvartal.json", yq)
    pending = len([t for t in tickers if t not in cache])
    return cache, pending, ""


# ---------- regler (samma som i webblasaren) ----------
def approved(q, qmin):
    return bool(not q.get("l") and (q.get("t") or (q.get("eg") is not None and q["eg"] >= qmin)) and q.get("rg") is not None and q["rg"] >= qmin)


def scan_pass(s, th):
    return any(s["b"][i] and s["p"][i] is not None and s["p"][i] >= th[k] for i, k in enumerate(KEYS))


def eligible(s, mode, th, qmin, spy3, bubble=False):
    if (s["grp"] if bubble else not s["grp"]) or len(s["q"]) < 3 or not scan_pass(s, th) or s["rs"] < RS_MIN:
        return False
    if not all(approved(q, qmin) for q in s["q"][:3]):
        return False
    if mode == "BEAR" and (s["p"][1] is None or spy3 is None or s["p"][1] <= spy3):
        return False
    return True


def why_not(s, mode, th, qmin, spy3):
    if s is None or not scan_pass(s, th):
        return "klarar inte prisgränserna längre"
    if not s["grp"]:
        return "gruppen är inte längre topp 5"
    if s["rs"] < RS_MIN:
        return f"RS under {RS_MIN}"
    if len(s["q"]) < 3 or not all(approved(q, qmin) for q in s["q"][:3]):
        return "de tre senaste kvartalen är inte längre godkända"
    if mode == "BEAR" and (s["p"][1] is None or spy3 is None or s["p"][1] <= spy3):
        return "svagare än marknaden på 3M"
    return "föll ur Topp 20"


def mcap_txt(m):
    if m is None:
        return "?"
    return (f"{m / 1e9:.1f}".replace(".", ",") + " mdr USD") if m >= 1e9 else (f"{m / 1e6:.0f} mn USD")


def main():
    now = dt.datetime.now(ZoneInfo("Europe/Stockholm"))
    today = now.strftime("%Y-%m-%d")
    today_d = now.date()
    ny = now.astimezone(ZoneInfo("America/New_York"))
    prelim = ny.weekday() < 5 and (9, 30) <= (ny.hour, ny.minute) < (16, 0)
    groups = load_json("groups.json", None, DOCS)
    all_theme_t = []

    uni = load_universe(all_theme_t)
    tickers = sorted(uni)
    etfs = sorted(set(BENCH) | set(SECTORS) | set(RADAR))
    print(f"Universum: {len(tickers)} aktier")
    px = download_prices(tickers + etfs)
    C, H, L, V = (px[k].sort_index() for k in ("Close", "High", "Low", "Volume"))
    if len(C) < 260:
        sys.exit("DATAFEL: för kort kurshistorik i nedladdningen")
    fresh = [t for t in C.columns if C[t].iloc[-5:].notna().any() and C[t].notna().sum() >= 22]
    C = C.ffill()
    cols = [t for t in tickers if t in fresh]
    if not DEMO and (len(cols) < 0.6 * len(tickers) or "SPY" not in fresh or "QQQ" not in fresh):
        print(f"DATAFEL: bara {len(cols)} av {len(tickers)} aktier och/eller SPY/QQQ saknas. Sidan uppdateras inte.")
        sys.exit(1)
    nodata_px = [t for t in tickers if t not in cols]

    # ----- ETF-ranking: sektorer och branscher -----
    def ranks(d, back):
        per = {e: etf_perf(C[e], back) for e in d if e in C.columns}
        sc = {e: grp_score(p) for e, p in per.items() if p}
        return {e: i + 1 for i, e in enumerate(sorted(sc, key=lambda e: -sc[e]))}
    sec_rank, ind_rank = ranks(SECTORS, 0), ranks(RADAR, 0)
    table, rising = {}, set()
    for key, d, now_r in (("sectors", SECTORS, sec_rank), ("industries", RADAR, ind_rank)):
        w, m = ranks(d, 5), ranks(d, 21)
        table[key] = []
        for e, r in sorted(now_r.items(), key=lambda x: x[1]):
            up = TOP_GROUPS < r <= RISE_MAX and e in m and m[e] - r >= RISE_STEP
            if up:
                rising.add(e)
            table[key].append({"label": d[e], "etf": e, "rank": r, "w": w.get(e), "m": m.get(e), "up": up})
    spy = etf_perf(C["SPY"]) if "SPY" in C.columns else None
    spy3 = spy["3M"] if spy else None

    # ----- matt for hela universumet -----
    A = C[cols].values
    Hh, Ll, Vv = H[cols].reindex(C.index).values, L[cols].reindex(C.index).values, V[cols].reindex(C.index).values
    last = A[-1]
    with np.errstate(all="ignore"):
        perf = {k: (last / A[month_pos(C.index, n)] - 1) * 100 for k, n in MONTHS.items()}
        dvol = np.nansum(A[-5:] * Vv[-5:], axis=0)  # hela veckan, som TradingView
        vol10 = np.nanmean(Vv[-10:], axis=0)
        adr = (np.nanmean(Hh[-20:] / Ll[-20:], axis=0) - 1) * 100
    hist_n = (~np.isnan(A)).sum(axis=0)
    first = A[np.argmax(~np.isnan(A), axis=0), np.arange(A.shape[1])]
    num, den = np.zeros(A.shape[1]), np.zeros(A.shape[1])
    with np.errstate(all="ignore"):
        for k, wq in enumerate((0.4, 0.2, 0.2, 0.2)):
            end, start = A[-1 - 63 * k], A[-1 - 63 * (k + 1)] if len(A) > 63 * (k + 1) else np.full(A.shape[1], np.nan)
            start = np.where(np.isnan(start), first, start)  # ny aktie: rakna fran forsta kursen
            have = hist_n > 63 * k + 1
            num += np.where(have, wq * np.nan_to_num(end / start), 0)
            den += np.where(have, wq, 0)
        rs_raw = np.where(den > 0, num / np.where(den > 0, den, 1), np.nan)
    ok_rs = ~np.isnan(rs_raw)
    order = np.argsort(np.where(ok_rs, rs_raw, -9e9))
    rs = np.full(len(cols), np.nan)
    nrs = ok_rs.sum()
    rank_pos = np.empty(len(cols), dtype=int)
    rank_pos[order] = np.arange(len(cols))
    rs = np.where(ok_rs, np.clip(np.round((rank_pos - (len(cols) - nrs)) / max(nrs - 1, 1) * 98 + 1), 1, 99), np.nan)

    colidx = {t: i for i, t in enumerate(cols)}
    bear = MODES["BEAR"]
    U = {}
    cand = []
    for i, t in enumerate(cols):
        row = {"px": float(last[i]), "p": [None if np.isnan(perf[k][i]) else round(float(perf[k][i]), 1) for k in KEYS],
               "adr": None if np.isnan(adr[i]) else round(float(adr[i]), 1), "dv": None if np.isnan(dvol[i]) else float(dvol[i]),
               "v10": None if np.isnan(vol10[i]) else float(vol10[i]), "rs": None if np.isnan(rs[i]) else int(rs[i]), "new": bool(hist_n[i] < 252)}
        U[t] = row
        if row["adr"] is None or row["dv"] is None:
            continue
        if not (SCANS["1M"]["adr"][0] <= row["adr"] <= SCANS["1M"]["adr"][1]):
            continue
        for j, k in enumerate(KEYS):
            sc = SCANS[k]
            if row["p"][j] is None or row["p"][j] < bear[k] or row["dv"] < sc["dvol"] or row["px"] < sc["px"]:
                continue
            if sc["vol10"] and (row["v10"] or 0) < sc["vol10"]:
                continue
            cand.append(t)
            break
    print(f"Kandidater efter pris/volym/ADR/perf (BEAR-gränser): {len(cand)}")

    meta, meta_missing = get_meta(cand, {t: U[t]["px"] for t in cand}, today)

    # ----- slutgiltiga scan-flaggor (borsvarde) och pool -----
    def mcap_now(t):
        m = meta.get(t)
        if not m or not m.get("mcap") or not m.get("px"):
            return None
        return m["mcap"] * U[t]["px"] / m["px"]

    pool = []
    for t in cand:
        mc = mcap_now(t)
        if mc is None:
            continue
        r = U[t]
        b = []
        for k in KEYS:
            sc = SCANS[k]
            lo, hi = sc["mcap"]
            ok = r["px"] >= sc["px"] and r["dv"] >= sc["dvol"] and sc["adr"][0] <= r["adr"] <= sc["adr"][1] and mc >= lo and (hi is None or mc <= hi)
            if sc["vol10"]:
                ok = ok and (r["v10"] or 0) >= sc["vol10"]
            b.append(1 if ok else 0)
        r["b"], r["mc"] = b, mc
        if any(b[j] and r["p"][j] is not None and r["p"][j] >= bear[k] for j, k in enumerate(KEYS)):
            pool.append(t)
    print(f"Pool (klarar minst en prisscan med BEAR-gränser): {len(pool)}")

    # ----- grupper -----
    top_themes = []  # inga handgjorda aktielistor i urvalet
    theme_of = {}
    for th_ in top_themes:
        for t in th_["members"]:
            theme_of.setdefault(t, th_["name"])
    for t in pool:
        m = meta.get(t, {})
        sec, ind = m.get("sector"), m.get("industry")
        se, ie = SEC_MAP.get(sec), IND_MAP.get(ind)
        routes = []
        if se and sec_rank.get(se, 99) <= TOP_GROUPS:
            routes.append("sektor " + SECTORS[se])
        if ie and ind_rank.get(ie, 99) <= TOP_GROUPS:
            routes.append("bransch " + RADAR[ie])
        if t in theme_of:
            routes.append("tema " + theme_of[t])
        lead = []
        if se and sec_rank.get(se, 99) <= TOP_GROUPS:
            lead.append((sec_rank[se], SECTORS[se]))
        if ie and ind_rank.get(ie, 99) <= TOP_GROUPS:
            lead.insert(0, (ind_rank[ie], RADAR[ie]))
        if lead:
            U[t]["gr"], U[t]["gl"] = lead[0]
        elif ie:
            U[t]["gl"], U[t]["gr"] = RADAR[ie], ind_rank.get(ie)
        elif se:
            U[t]["gl"], U[t]["gr"] = SECTORS[se], sec_rank.get(se)
        else:
            U[t]["gl"], U[t]["gr"] = (sec or "?"), None
        U[t]["ok"], U[t]["routes"], U[t]["th"] = bool(routes), routes, theme_of.get(t, "")
        U[t]["rise"] = [] if routes else [d[e] for e, d in ((se, SECTORS), (ie, RADAR)) if e in rising]
        own = []
        U[t]["tag"], U[t]["own"] = (", ".join(own[:2]) if own else (ind or "")), bool(own)

    # ----- fundamentaldata (EDGAR) bara for pool-aktier i ledande grupper -----
    bull = MODES["BULL"]
    strong = [t for t in pool if any(U[t]["b"][j] and U[t]["p"][j] is not None and U[t]["p"][j] >= bull[k] for j, k in enumerate(KEYS))]
    need_f = strong + [t for t in pool if (U[t]["ok"] or U[t]["rise"]) and t not in set(strong)]
    fcache, pending, f_warn = get_fundamentals(need_f, today_d)

    # ----- bygg aktieposter -----
    spy_series = None
    stocks, nodata_f = [], []
    for t in pool:
        r = U[t]
        if not (r["ok"] or r["rise"]):
            continue
        f = fcache.get(t)
        if not f or f.get("status") != "ok":
            nodata_f.append({"t": t, "why": (f or {}).get("why", "ej hämtad än")})
            continue
        qs = [{k: q[k] for k in ("e", "eg", "rg", "t", "l")} for q in f["q"]]
        years = f.get("years", [])
        fund = []
        for q in qs[:3]:
            e = 100.0 if q["t"] else min(max(q["eg"] or 0, 0), 100)
            g = min(max(q["rg"] or 0, 0), 100)
            fund.append(min(e, g))
        fund_s = sum(fund) / len(fund)
        rsv = r["rs"]
        if rsv is None:
            nodata_f.append({"t": t, "why": "för kort kurshistorik för RS"})
            continue
        # S: upp/ned-volym 20 dagar
        i = colidx[t]
        d = np.diff(A[-21:, i])
        vv = Vv[-20:, i]
        up, dn = float(np.nansum(vv[d > 0])), float(np.nansum(vv[d < 0]))
        ud = round(up / dn, 2) if dn > 0 else None
        dil = f.get("dil")
        s_flag = "n"
        if ud is not None and ud >= 1.2 and not (dil is not None and dil > 10):
            s_flag = "g"
        elif (ud is not None and ud >= 1.0) or (dil is not None and dil > 10):
            s_flag = "y"
        inst = meta.get(t, {}).get("inst")
        stocks.append({"t": t, "n": meta.get(t, {}).get("name") or uni.get(t, {}).get("name", ""), "ex": uni.get(t, {}).get("ex", ""),
                       "gl": r["gl"], "gr": r["gr"], "th": r["th"], "routes": r["routes"], "mc": r["mc"], "px": round(r["px"], 2),
                       "p": r["p"], "b": r["b"], "adr": r["adr"], "dv": round(r["dv"] / 1e6, 2), "v10": round((r["v10"] or 0) / 1e6, 2), "rs": rsv, "ud": ud, "dil": dil, "S": s_flag, "roe": f.get("roe"), "inst": inst,
                       "q": qs, "years": years, "grp": r["ok"], "rise": r["rise"], "tag": r["tag"], "own": r["own"], "new": r["new"], "roei": f.get("roe_info"), "fund": round(fund_s, 1), "sc": round(0.5 * rsv + 0.5 * fund_s, 1),
                       "trap": TRAPS.get(t, ""), "est": f.get("est_next")})

    # ----- rapportdatum (Yahoo-kalender, annars uppskattning) för de som kan hamna på listorna -----
    cand_nr = [s for s in stocks if any(eligible(s, m, MODES[m], QMIN, spy3, b) for m in MODE_NAMES for b in (False, True))]
    cal = {}
    if not DEMO and cand_nr:
        import yfinance as yf

        def one(t):
            try:
                c = yf.Ticker(t).calendar
                ed = c.get("Earnings Date") if isinstance(c, dict) else None
                if ed:
                    d = ed[0] if isinstance(ed, (list, tuple)) else ed
                    return t, pd.Timestamp(d).date().isoformat()
            except Exception:
                pass
            return t, None
        with ThreadPoolExecutor(5) as ex:
            for t, d in ex.map(one, [s["t"] for s in cand_nr][:400]):
                if d:
                    cal[t] = d
    for s in stocks:
        d, est = cal.get(s["t"]), False
        if not d and s.get("est"):
            d, est = s["est"], True
        s.pop("est", None)
        s["nr"] = None
        if d:
            dd = dt.date.fromisoformat(d)
            if dd >= today_d:
                s["nr"] = {"d": d, "td": int(np.busday_count(today_d, dd)), "est": est}

    # ----- listor med standardgranser, tillstand och "nytt sedan sist" -----
    tops, lists = {}, {}
    for m in MODE_NAMES:
        el = sorted([s for s in stocks if eligible(s, m, MODES[m], QMIN, spy3)], key=lambda s: -s["sc"])
        lists[m] = el
        tops[m] = [s["t"] for s in el[:20]]
    hist = load_json("state_v4.json", [])
    prev = None
    for h in hist:
        if h["date"] < today:
            prev = h
    bymap = {s["t"]: s for s in stocks}
    news = {}
    for m in MODE_NAMES:
        cur20 = set(tops[m])
        if prev is None:
            news[m] = None
            continue
        pt = prev["top"].get(m, [])
        new = [t for t in tops[m] if t not in pt]
        gone = [{"t": t, "why": why_not(bymap.get(t), m, MODES[m], QMIN, spy3)} for t in pt if t not in cur20]
        rep = []
        for s in lists[m]:
            pe = prev["last_end"].get(s["t"])
            if pe and s["q"] and s["q"][0]["e"] != pe:
                rep.append({"t": s["t"], "e": s["q"][0]["e"], "eg": s["q"][0]["eg"], "rg": s["q"][0]["rg"], "tn": s["q"][0]["t"]})
        news[m] = {"new": new, "gone": gone, "rep": rep[:12], "since": prev["date"]}
    if not DEMO:
        hist = [h for h in hist if h["date"] != today] + [{"date": today, "top": tops, "last_end": {s["t"]: s["q"][0]["e"] for s in stocks if s["q"]}}]
        save_json("state_v4.json", hist[-8:])

    suggest = (groups or {}).get("suggest", 1)
    suggest = min(suggest, len(MODE_NAMES) - 1)
    # kompakt universum for "Kolla ticker" (utan pool-aktierna, de finns i stocks)
    in_stocks = set(bymap)
    Uc = {t: [round(r["px"], 2), r["p"], r["adr"], None if r["dv"] is None else round(r["dv"] / 1e6, 2),
              None if r["v10"] is None else round(r["v10"] / 1e6, 2), r["rs"], r.get("gl"), r.get("ok"), r.get("routes", [])]
          for t, r in U.items() if t not in in_stocks}
    data = {"date": now.strftime("%Y-%m-%d %H:%M"), "prelim": prelim, "mode_names": MODE_NAMES, "modes": MODES, "qmin": QMIN, "rsmin": RS_MIN,
            "suggest": suggest, "m_text": (groups or {}).get("m_text", ""), "spy3": spy3, "stocks": stocks, "news": news,
            "nodata": nodata_f, "table": table, "rise_max": RISE_MAX, "rise_step": RISE_STEP, "nodata_px": nodata_px[:300], "n_universe": len(tickers), "n_cols": len(cols), "n_pool": len(pool),
            "U": Uc, "pending": pending, "warn": f_warn, "meta_missing": meta_missing, "have_groups": bool(groups),
            "groups": {"sectors": [{"etf": e, "label": SECTORS[e], "rank": r} for e, r in sorted(sec_rank.items(), key=lambda x: x[1])],
                       "industries": [{"etf": e, "label": RADAR[e], "rank": r} for e, r in sorted(ind_rank.items(), key=lambda x: x[1])],
                       "themes": [t["name"] for t in top_themes]},
            "top": {m: [{"t": s["t"], "n": s["n"], "rs": s["rs"], "sc": s["sc"], "gl": s["gl"]} for s in lists[m][:5]] for m in MODE_NAMES}}
    os.makedirs(DOCS, exist_ok=True)
    save_json("data.json", data, DOCS)
    save_json("canslim_top.json", {"date": data["date"], "top": data["top"], "mode_names": MODE_NAMES}, DOCS)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    from rank_v3 import CSS
    page = TEMPLATE.replace("__CSS__", CSS + CSS2).replace("__DATA__", blob)
    with open(os.path.join(DOCS, "canslim.html"), "w", encoding="utf-8") as f:
        f.write(page)
    merged, unchecked = ({}, []) if DEMO else sammanslagning.find(strong, Edgar(SEC_UA) if "@" in SEC_UA else None, today_d)
    styrka.build(DOCS, data["date"], prelim, today, strong, U, meta, uni, fcache, lambda q: approved(q, QMIN), bull,
                 today_d, DEMO, CSS + CSS2, np.busday_count, merged, unchecked)
    print(f"Klar. Aktier med fullständiga data: {len(stocks)} · saknar data: {len(nodata_f)}")
    for m in MODE_NAMES:
        print(m, "topp 5:", ", ".join(tops[m][:5]) or "–")


CSS2 = r"""
.lnk{display:inline-block;margin:6px 0;color:#bdbdbd}
.sr{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--b);border-radius:8px;padding:6px 10px;margin-bottom:5px;display:grid;grid-template-columns:34px minmax(180px,1.3fr) minmax(250px,1.6fr) minmax(300px,1.5fr);gap:10px;align-items:center}
.sr .no{color:var(--mut);font-size:13px}.sr .tk{font-size:16px}.l2{font-size:11px;color:var(--mut);margin-top:2px}
.th{display:inline-block;background:rgba(46,204,140,.16);color:var(--g);border-radius:999px;padding:1px 8px;font-size:11px;margin-top:3px}
.qr{display:grid;grid-template-columns:34px repeat(5,1fr);gap:2px;margin-bottom:2px;align-items:center}.qr .lb{font-size:10px;color:var(--mut)}
.qc{border-radius:5px;text-align:center;font-size:11px;padding:1px 0;background:#1a1a1a;color:var(--mut)}.qc.g{background:rgba(46,204,140,.22);color:var(--g)}.qc.y{background:rgba(245,197,66,.2);color:var(--y)}.qc.e{background:none}
.bxs{display:grid;grid-template-columns:repeat(6,1fr);gap:4px}.bx{border-radius:6px;text-align:center;padding:3px 0;font-size:11px;background:#1a1a1a;color:var(--mut)}.bx span{display:block;font-size:10px;font-weight:700}
.bx.g{background:rgba(46,204,140,.22);color:var(--g)}.bx.y{background:rgba(245,197,66,.2);color:var(--y)}.bx.x{background:none;border:1px dashed var(--line)}
.rp{display:inline-block;background:rgba(245,197,66,.2);color:var(--y);border-radius:999px;padding:1px 9px;font-size:11px;margin-left:6px}
.ir{font-size:11px;color:var(--mut);margin-top:2px}
.tri{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:10px}.tri .card{padding:10px 12px}.tri h3{margin:0 0 6px;font-size:13px}
details{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin-top:10px}summary{cursor:pointer;font-weight:600}
.ck input{background:var(--bg);border:1px solid var(--line);color:var(--txt);border-radius:6px;padding:6px 8px;font-size:14px;width:120px;text-transform:uppercase}
.ck ul{margin:8px 0 0;padding-left:18px}.ck li{margin:3px 0}.qc.lg{color:var(--g)}.qr.yr{margin-top:4px;border-top:1px solid var(--line);padding-top:3px}.th.yf{background:#1a1a1a;color:var(--mut)}tr.rise td{background:rgba(46,204,140,.09)}.okl{color:var(--g)}.nol{color:var(--y)}
@media(max-width:760px){.pager{position:static}}
@media(max-width:900px){.sr{grid-template-columns:28px 1fr}.sr .qq,.sr .bxs{grid-column:1 / -1}}
"""

TEMPLATE = r"""<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CANSLIM-screener</title><style>__CSS__</style></head><body>
<nav class="tabs"><a href="index.html">Styrka</a><a href="marknad.html">Marknad</a><a class="on" href="canslim.html">CANSLIM</a></nav>
<header><div class="sm">CANSLIM-SCREENER · VERSION 4</div><h1>De starkaste aktierna just nu</h1><div class="sm" id="meta"></div><div id="pre"></div></header>
<div class="pager" id="pager"></div>
<div id="warn"></div><section id="top5"></section><section id="top20"></section><section id="rise"></section><section id="news"></section><section id="check"></section><section id="foot"></section>
<script type="application/json" id="data">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const MODES=D.mode_names;
const SUB={BULL:'Stark marknad, höga prisgränser',BEAR:'Svag marknad, lägre prisgränser och RS över marknaden'};
const KEYS=['1M','3M','6M'];
let mode=D.suggest;
let thr=JSON.parse(JSON.stringify(D.modes));let qmin=D.qmin;
try{const s=JSON.parse(localStorage.getItem('thr_v4')||'null');if(s){MODES.forEach(m=>{if(s.thr&&s.thr[m])thr[m]=s.thr[m]});if(s.qmin)qmin=s.qmin}}catch(e){}
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const f1=v=>String(v).replace('.',',');
const mcap=m=>m==null?'?':(m>=1e9?f1((m/1e9).toFixed(1))+' mdr USD':Math.round(m/1e6)+' mn USD');
const tvl=t=>'https://www.tradingview.com/chart/?symbol='+encodeURIComponent(t);
const tk=t=>'<a class="tk" href="'+tvl(t)+'" target="_blank" rel="noopener">'+esc(t)+'</a>';
function approved(q){return !!(!q.l&&(q.t||(q.eg!=null&&q.eg>=qmin))&&q.rg!=null&&q.rg>=qmin)}
function scanPass(s,th){return KEYS.some((k,i)=>s.b[i]&&s.p[i]!=null&&s.p[i]>=th[k])}
function eligible(s,bub){const th=thr[MODES[mode]];if((bub?s.grp:!s.grp)||s.q.length<3||!scanPass(s,th)||s.rs<D.rsmin)return false;
  if(!(approved(s.q[0])&&approved(s.q[1])&&approved(s.q[2])))return false;
  if(MODES[mode]==='BEAR'&&(s.p[1]==null||D.spy3==null||s.p[1]<=D.spy3))return false;return true}
function inRow(s){let n=0;for(const q of s.q){if(approved(q))n++;else break}return n}
function pct(v){if(v==null)return '–';const n=Math.round(v);if(n>=999)return '999+%';if(n<=-999)return '−999%';return (n>0?'+':(n<0?'−':''))+Math.abs(n)+'%'}
function gcell(v,q,kind){ // kind eg/rg
  const loss=kind==='eg'&&q.l,turn=kind==='eg'&&q.t;
  let c='';
  if(loss){c=(v!=null&&v>0)?'lg':''}
  else if(turn||(v!=null&&v>=qmin))c='g';
  else if(v!=null&&v>=20)c='y';
  return '<div class="qc '+c+'"'+(loss?' title="Förlust i kvartalet"':(turn?' title="Från förlust till vinst"':''))+'>'+pct(v)+'</div>'}
function box(l,cls,val){return '<div class="bx '+cls+'"><span>'+l+'</span>'+val+'</div>'}
function row(s,i){
  const qs=s.q.slice(0,5).slice().reverse();while(qs.length<5)qs.unshift(null);
  const e=qs.map(q=>q?gcell(q.eg,q,'eg'):'<div class="qc e"></div>').join(''),r=qs.map(q=>q?gcell(q.rg,q,'rg'):'<div class="qc e"></div>').join('');
  const q0=s.q[0],ap0=approved(q0);
  const cc=ap0?'g':(!q0.l&&(q0.eg!=null||q0.t)&&q0.rg!=null&&Math.min(q0.t?99:q0.eg,q0.rg)>=20?'y':'');
  const cv=pct(q0.eg);
  const ys=(s.years||[]).slice(0,3),yok=y=>!y.l&&(y.t||(y.eg!=null&&y.eg>=25));
  const all3=ys.length===3&&ys.every(yok),r17=s.roe!=null&&s.roe>=17;
  const a=(!ys.length&&s.roe==null)?box('A','x','Hittar ej'):box('A',all3&&r17?'g':(s.roe!=null&&s.roe<0?'':((ys.length&&yok(ys[0]))||r17?'y':'')),s.roe==null?'ROE ?':'ROE '+pct(s.roe).replace('+',''));
  const at=s.roei?'<span style="display:contents" title="Helår '+s.roei.y+': vinst '+f1((s.roei.ni/1e6).toFixed(1))+' mn USD, eget kapital '+f1((s.roei.eq/1e6).toFixed(1))+' mn USD">'+a+'</span>':a;
  const yr=ys.slice().reverse();while(yr.length<5)yr.unshift(null);
  const yh=yr.map(y=>{if(!y)return '<div class="qc e"></div>';const c=y.l?(y.eg>0?'lg':''):(yok(y)?'g':(y.eg>=20?'y':''));return '<div class="qc '+c+'" title="Helår '+y.y+'">'+pct(y.eg)+'</div>'}).join('');
  const sv=(s.ud==null?'?':'×'+f1(s.ud))+(s.dil!=null&&s.dil>10?' utsp.':'');
  const l=s.rs>=80?'g':(s.rs>=70?'y':'');
  const iv=s.inst==null?box('I','x','Hittar ej'):box('I',s.inst>=25?'g':(s.inst>=10?'y':''),Math.round(s.inst)+'%');
  const n=inRow(s);
  const pill=(s.nr&&s.nr.td<=10)?'<span class="rp">rapport om '+(s.nr.est?'ca ':'')+s.nr.td+' börsdagar</span>':'';
  return '<div class="sr"><div class="no">'+(i+1)+'</div><div>'+tk(s.t)+(s['new']?'<span class="nw">ny</span>':'')+pill+'<div class="sm">'+esc(s.n)+'</div><div class="l2">'+esc(s.gl)+(s.gr?' #'+s.gr:'')+' · '+mcap(s.mc)+'</div>'+(s.tag?'<span class="th'+(s.own?'':' yf')+'">'+esc(s.tag)+'</span>':'')+(s.trap?'<div class="trap">⚠ '+esc(s.trap)+'</div>':'')+'</div>'+
   '<div class="qq"><div class="qr"><span class="lb">EPS</span>'+e+'</div><div class="qr"><span class="lb">Sales</span>'+r+'</div><div class="qr yr"><span class="lb">År</span>'+yh+'</div><div class="ir">'+n+' i rad godkända av senaste '+s.q.length+' · poäng '+s.sc+'</div></div>'+
   '<div class="bxs">'+box('C',cc,cv)+at+box('N','x','Ej mätt')+box('S',s.S,sv)+box('L',l,'RS '+s.rs)+iv+'</div></div>'}
function renderTop(){
  const th=thr[MODES[mode]];
  const el=D.stocks.filter(s=>eligible(s,false)).sort((a,b)=>b.sc-a.sc);
  window._el=el;
  const head='<div class="sm" style="margin-bottom:6px">Kvartal: äldst till vänster, senaste till höger. Grönt = minst '+qmin+' %, gult = 20 % till '+qmin+' %.</div>';
  let h='<h2>Topp 5 · '+MODES[mode]+'</h2>'+head;
  if(!el.length)h+='<div class="card empty">Ingen aktie klarar alla filter med de här gränserna. Prova nästa sida.</div>';
  el.slice(0,5).forEach((s,i)=>{h+=row(s,i)});
  $('#top5').innerHTML=h;
  h='';
  if(el.length>5){h='<h2>Topp 20 (plats 6–'+Math.min(el.length,20)+')</h2>';el.slice(5,20).forEach((s,i)=>{h+=row(s,i+5)})}
  renderRise();
  if(el.length)h+='<div class="fn2">'+el.length+' aktier klarar alla filter i '+MODES[mode]+'. Sorterade på poäng = 50 % RS + 50 % tillväxt (de tre senaste kvartalen, EPS och sales, högst 100 % per kvartal).</div>';
  $('#top20').innerHTML=h}
function arrowTxt(r){const d=r.m==null?0:r.m-r.rank;return d>0?'<span class="up">▲'+d+'</span>':(d<0?'<span class="dn">▼'+(-d)+'</span>':'<span class="sm">–</span>')}
function gtable(title,rows){return '<div class="card"><table style="min-width:0"><tr><th class="l">'+title+'</th><th>Idag</th><th>1 v sedan</th><th>1 mån sedan</th><th></th></tr>'+rows.map(r=>'<tr'+(r.up?' class="rise"':'')+'><td class="l">'+esc(r.label)+' <span class="sm">'+r.etf+'</span></td><td>'+r.rank+'</td><td>'+(r.w==null?'?':r.w)+'</td><td>'+(r.m==null?'?':r.m)+'</td><td>'+arrowTxt(r)+(r.up?' <b class="pos">på väg upp</b>':'')+'</td></tr>').join('')+'</table></div>'}
function renderRise(){
  const all=D.table.sectors.concat(D.table.industries),up=all.filter(r=>r.up);
  let h='<h2>Grupper på väg upp</h2><div class="sm" style="margin-bottom:6px">Plats 6–'+D.rise_max+' som har klättrat minst '+D.rise_step+' platser på en månad.</div>';
  h+='<div class="card">'+(up.length?up.map(r=>'<span class="tag">'+esc(r.label)+' · plats '+r.rank+' (var '+r.m+')</span>').join(''):'<span class="sm">Ingen grupp uppfyller det just nu.</span>')+'</div>';
  h+='<details><summary>Alla sektorer och branscher</summary><div class="two" style="margin-top:8px">'+gtable('Sektor',D.table.sectors)+gtable('Bransch',D.table.industries)+'</div></details>';
  const bub=D.stocks.filter(s=>eligible(s,true)).sort((a,b)=>b.sc-a.sc).slice(0,10);
  h+='<h2>Bubblare · klarar allt utom gruppen · '+MODES[mode]+'</h2>';
  h+=bub.length?bub.map((s,i)=>row(s,i)).join(''):'<div class="card empty">Inga bubblare just nu.</div>';
  $('#rise').innerHTML=h}
function renderPager(){
  const m=MODES[mode],th=thr[m];
  const sug=mode===D.suggest?'<div class="sug">Föreslaget av marknadsläget</div>':'<div><a href="#" class="sm" onclick="setMode('+D.suggest+');return false">Gå till föreslaget: '+MODES[D.suggest]+'</a></div>';
  $('#pager').innerHTML='<button class="nav" onclick="go(-1)" aria-label="Föregående">◀</button><div class="mid"><div class="mn">'+m+'</div><div class="ms">Sida '+(mode+1)+' av '+MODES.length+' · '+SUB[m]+'</div>'+sug+'</div><button class="nav" onclick="go(1)" aria-label="Nästa">▶</button><div class="thr">'+KEYS.map(k=>'<label>'+k+' ≥ <input type="number" id="th'+k+'" value="'+th[k]+'" min="0" step="5"> %</label>').join('')+'<label>kvartal ≥ <input type="number" id="qm" value="'+qmin+'" min="0" step="5"> %</label><button class="rs" onclick="resetThr()">Återställ</button></div>';
  KEYS.forEach(k=>{document.getElementById('th'+k).addEventListener('input',e=>{const v=parseFloat(e.target.value);if(!isNaN(v)){thr[MODES[mode]][k]=v;save();renderTop()}})});
  document.getElementById('qm').addEventListener('input',e=>{const v=parseFloat(e.target.value);if(!isNaN(v)){qmin=v;save();renderTop()}});
}
function save(){try{localStorage.setItem('thr_v4',JSON.stringify({thr:thr,qmin:qmin}))}catch(e){}}
function setMode(i){mode=i;renderPager();renderTop();renderNews()}
function go(d){setMode((mode+d+MODES.length)%MODES.length)}
function resetThr(){thr=JSON.parse(JSON.stringify(D.modes));qmin=D.qmin;save();renderPager();renderTop()}
function renderNews(){
  const n=D.news[MODES[mode]];
  let h='<h2>Nytt sedan förra körningen · '+MODES[mode]+'</h2>';
  if(!n){$('#news').innerHTML=h+'<div class="card empty">Första körningen. Jämförelsen börjar nästa dag.</div>';return}
  const by={};D.stocks.forEach(s=>by[s.t]=s);
  h+='<div class="tri"><div class="card"><h3>Nya på Topp 20</h3>'+(n.new.length?n.new.map(t=>'<div>'+tk(t)+' <span class="sm">'+esc((by[t]||{}).n||'')+'</span></div>').join(''):'<div class="sm">Inga nya.</div>')+'</div>'+
  '<div class="card"><h3>Rapporterade sedan sist</h3>'+(n.rep.length?n.rep.map(r=>'<div>'+tk(r.t)+' <span class="sm">'+r.e+' · EPS '+pct(r.eg)+' · Sales '+pct(r.rg)+'</span></div>').join(''):'<div class="sm">Ingen på listorna har rapporterat.</div>')+'</div>'+
  '<div class="card"><h3>Försvann från Topp 20</h3>'+(n.gone.length?n.gone.map(g=>'<div>'+tk(g.t)+' <span class="sm">'+esc(g.why)+'</span></div>').join(''):'<div class="sm">Ingen försvann.</div>')+'</div></div><div class="fn2">Jämfört med '+n.since+', med standardgränserna.</div>';
  $('#news').innerHTML=h}
function diag(t){
  t=t.trim().toUpperCase();const out=$('#ckout');if(!t){out.innerHTML='';return}
  const th=thr[MODES[mode]];const L=[];
  const s=D.stocks.find(x=>x.t===t);
  const scanTxt=(px,p,adr,dv,v10,b)=>{
    const rows=[];const S={'1M':{px:0,dv:4,adr:[4,30],v10:1},'3M':{px:4,dv:3,adr:[4,30]},'6M':{px:4,dv:3,adr:[4,30]}};
    KEYS.forEach((k,i)=>{const sc=S[k],why=[];if(px<sc.px)why.push('kurs under '+sc.px+' USD');if(dv==null||dv<sc.dv)why.push('omsättning 1 vecka under '+sc.dv+' mn USD');
      if(adr==null||adr<4||adr>30)why.push('ADR '+(adr==null?'?':f1(adr))+' % utanför 4–30');if(sc.v10&&(v10==null||v10<sc.v10))why.push('snittvolym 10 dagar under 1 mn');
      if(p[i]==null||p[i]<th[k])why.push(k+' '+(p[i]==null?'?':f1(Math.round(p[i])))+' % under '+th[k]+' %');
      if(b&&!b[i])why.push('börsvärdesgränsen');
      rows.push('<li class="'+(why.length?'nol':'okl')+'">'+k+'-scan: '+(why.length?'faller på '+why.join(', '):'klarar')+'</li>')});return rows.join('')};
  if(s){
    L.push('<li>'+esc(s.n)+' · '+esc(s.gl)+' · '+mcap(s.mc)+'</li>');
    L.push(scanTxt(s.px,s.p,s.adr,s.dv,s.v10,s.b));
    L.push('<li class="'+(scanPass(s,th)?'okl':'nol')+'">Prisgränser: '+(scanPass(s,th)?'klarar minst en scan':'klarar ingen scan')+'</li>');
    L.push('<li class="'+(s.grp?'okl':'nol')+'">Grupp: '+esc(s.grp?s.routes.join(', '):'inte topp 5, men på väg upp: '+s.rise.join(', '))+'</li>');
    L.push('<li class="'+(s.rs>=D.rsmin?'okl':'nol')+'">RS '+s.rs+' (krav minst '+D.rsmin+')</li>');
    const ap=s.q.slice(0,3).map(approved);
    L.push('<li class="'+(ap.every(x=>x)&&s.q.length>=3?'okl':'nol')+'">Tre senaste kvartalen godkända: '+ap.map(x=>x?'ja':'nej').join(' · ')+' (senaste först)</li>');
    if(MODES[mode]==='BEAR')L.push('<li class="'+(s.p[1]!=null&&D.spy3!=null&&s.p[1]>D.spy3?'okl':'nol')+'">3M över marknaden ('+(s.p[1]==null?'?':Math.round(s.p[1]))+' % mot '+(D.spy3==null?'?':Math.round(D.spy3))+' %)</li>');
    const idx=(window._el||[]).findIndex(x=>x.t===t);
    L.push('<li class="'+(idx>=0?'okl':'nol')+'">'+(idx>=0?'Klarar alla filter. Plats '+(idx+1)+' i '+MODES[mode]+(idx>=20?' (utanför Topp 20)':''):'Klarar inte alla filter i '+MODES[mode])+'</li>');
  }else if(D.U[t]){
    const u=D.U[t];
    L.push('<li class="nol">Aktien klarar ingen prisscan eller är inte i ledande grupp (börsvärde är inte kontrollerat för den här aktien).</li>');
    L.push(scanTxt(u[0],u[1],u[2],u[3],u[4],null));
    if(u[7]===false)L.push('<li class="nol">Grupp: ingen av dess sektor, bransch eller tema ligger bland de '+5+' främsta.</li>');
  }else{
    const nd=D.nodata.find(x=>x.t===t);
    if(nd)L.push('<li class="nol">Hittar ej kvartalsdata: '+esc(nd.why)+'. Aktien klarar prisgränserna och gruppfiltret men kan inte bedömas på C.</li>');
    else if(D.nodata_px.includes(t))L.push('<li class="nol">Yahoo gav ingen (eller för kort) kurshistorik för tickern.</li>');
    else L.push('<li class="nol">Hittar ej tickern i universum (NYSE och Nasdaq, stamaktier). Kontrollera symbolen.</li>');
  }
  out.innerHTML='<ul>'+L.join('')+'</ul>'}
function renderStatic(){
  $('#meta').textContent='Uppdaterad '+D.date+' · '+D.n_cols+' aktier skannade (NYSE + Nasdaq) · '+D.n_pool+' klarar minst en prisscan med BEAR-gränser · kurser: Yahoo, bokslut: SEC EDGAR, annars Yahoo';
  $('#pre').innerHTML=D.prelim?'<span class="pre">Preliminärt: USA-börsen var öppen, dagens kurs är inte slutkurs</span>':'';
  let w='';
  if(false)w+='<div class="card empty">Gruppfiltret saknar temadata (docs/groups.json hittades inte). Sektor och bransch används ändå.</div>';
  if(D.warn)w+='<div class="card empty">'+esc(D.warn)+'</div>';
  if(D.meta_missing>0)w+='<div class="card empty">Yahoo gav inget svar för '+D.meta_missing+' bolag den här gången. De kan saknas tills nästa körning.</div>';
  if(D.pending>0)w+='<div class="card empty">'+D.pending+' bolag väntar på första hämtningen av bokslut från SEC. De kommer med de närmaste dagarna.</div>';
  $('#warn').innerHTML=w;
  $('#check').innerHTML='<details class="ck"><summary>Kolla ticker</summary><div style="margin-top:8px"><input id="cki" placeholder="t.ex. NVDA" oninput="diag(this.value)"></div><div id="ckout" class="sm" style="font-size:13px"></div></details>';
  let f='<details><summary>Bolag utan kvartalsdata ('+D.nodata.length+')</summary><div class="sm" style="margin:8px 0">Klarar prisgränserna och gruppfiltret men har ingen användbar kvartalsdata, och kan därför inte bedömas. Utländska bolag (20-F) är vanligast.</div>'+D.nodata.map(x=>'<span class="tag" title="'+esc(x.why)+'">'+esc(x.t)+'</span>').join('')+'</details>';
  f+='<details><summary>Så läser du sidan</summary><div class="sm" style="margin-top:8px;font-size:12px;line-height:1.6">'+
   '<b>Urval:</b> aktier på NYSE och Nasdaq som klarar minst en av dina tre prisscanner (1M, 3M, 6M), är i en ledande sektor eller bransch (topp 5), har RS minst '+D.rsmin+', har de tre senaste kvartalen godkända (EPS och sales minst '+qmin+' % mot samma kvartal året innan) och, i BEAR, slår marknaden på 3M. Från förlust till vinst räknas som godkänt, och procenten är då räknad mot förlustens storlek. Minskad förlust visas med grön siffra i grå ruta och är inte godkänd.<br>'+
   '<b>C</b> = senaste kvartalet. <b>A</b> = raden "År" visar EPS-tillväxt de tre senaste räkenskapsåren (senaste till höger). Grön A-ruta = alla tre minst 25 % och ROE minst 17 %, gul = senaste året eller ROE klarar sin gräns. Äldre år kan bli fel vid aktiesplit. <b>N</b> = ej mätt (kräver läsning av nyheter). <b>S</b> = upp/ned-volym över 20 dagar minst 1,2 och ingen utspädning över 10 %. <b>L</b> = RS, grön ≥ 80. <b>I</b> = institutionellt ägande från Yahoo, ungefärlig uppgift.<br>'+
   '<b>RS</b> = 40 % senaste kvartalet + 20 % vardera av de tre föregående, rangordnat 1–99 mot hela universumet. Det är en IBD-lik uträkning och inte IBD:s egen.<br>'+
   '<b>Fördröjning:</b> bokslutssiffrorna kommer från SEC:s databas och dyker upp när bolaget lämnat in sin kvartalsrapport (10-Q/10-K), ofta några dagar efter pressmeddelandet. Saknar SEC kvartalsdata används Yahoo, där bara det senaste kvartalet brukar gå att jämföra. EPS är GAAP och inte justerad vinst, så siffrorna kan avvika från TradingView och från bolagets egna rubrikvinst. Q4 räknas som helår minus nio månader.<br>'+
   '<b>Rapport om N börsdagar:</b> från Yahoos kalender. "ca" betyder uppskattad från fjolårets datum.</div></details>';
  $('#foot').innerHTML=f;
}
renderStatic();renderPager();renderTop();renderNews();
</script></body></html>
"""

if __name__ == "__main__":
    main()
