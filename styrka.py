"""Forstasidan "Styrka": de starkaste temana och aktierna, med CANSLIM-stod. Anropas av canslim.py."""
import html
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))

# Tema: tydliga ord i borjan av bolagsbeskrivningen (exakt ett tema), annars Yahoos bransch. Inga handgjorda aktielistor.
KEYWORDS = {
    "Cybersecurity": ["cybersecurity", "cyber security", "cloud security", "zero trust", "network security"],
    "Quantum": ["quantum comput"],
    "Memory & Storage": ["flash memory", "data storage solutions", "data storage products", "dram"],
    "Optical & Networking": ["optical networking", "optical communication", "optical transceiver", "photonic"],
    "Defense & Drones": ["unmanned aircraft", "drone", "defense technology", "missile"],
    "Space": ["satellite launch", "spacecraft", "space infrastructure", "lunar"],
    "Nuclear & Uranium": ["uranium", "nuclear reactor", "nuclear fuel"],
    "AI Infra & Neocloud": ["gpu cloud", "ai cloud", "bitcoin mining and high-performance computing"],
    "Fintech & Payments": ["payment processing", "payments platform", "fintech", "lending platform"],
    "Adtech & Digital Media": ["advertising technology", "advertising platform", "digital advertising"],
    "Robotics": ["robotic"],
    "Crypto": ["digital asset treasury", "crypto treasury"],
}
SEC_IND = {"Software - Infrastructure", "Software - Application", "Information Technology Services", "Communication Equipment"}
SEC_TERMS = ["cybersecurity", "cyber security", "cyber risk", "cyber threat", "cyber exposure", "identity security", "identity and access",
             "cloud security", "network security", "data security", "endpoint", "zero trust", "threat detection", "threat intelligence",
             "vulnerability", "firewall", "ddos", "security platform", "security solutions", "security software", "secure access", "malware"]


def classify(desc, industry):
    full = (desc or "").lower()
    d = full[:450]
    if "quantum comput" in full:
        return "Quantum"
    if industry in SEC_IND:
        n = sum(term in full for term in SEC_TERMS)
        if n >= 3 or (n >= 1 and ("cybersecurity" in d or "identity security" in d)):
            return "Cybersecurity"
    hits = [th for th, words in KEYWORDS.items() if any(w in d for w in words)]
    return hits[0] if len(hits) == 1 else (industry or None)


def place(tickers, meta, demo, today):
    """ticker -> (tema, 'ord'|'bransch'|''). Sparas, sa att en aktie inte byter tema mellan dagarna."""
    path = os.path.join(ROOT, "teman_v3.json")
    try:
        with open(path, encoding="utf-8") as f:
            auto = json.load(f)
    except Exception:
        auto = {}
    need = [t for t in tickers if not (auto.get(t) or {}).get("tema")]
    if need and not demo:
        import yfinance as yf

        def one(t):
            for _ in range(2):
                try:
                    i = yf.Ticker(t).get_info()
                    return t, classify(i.get("longBusinessSummary"), i.get("industry"))
                except Exception:
                    time.sleep(1.5)
            return t, None
        with ThreadPoolExecutor(5) as ex:
            for t, th in ex.map(one, need):
                if th:
                    auto[t] = {"tema": th, "date": today}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(auto, f, ensure_ascii=False, indent=1)
    out = {}
    for t in tickers:
        ind = (meta.get(t) or {}).get("industry")
        th = (auto.get(t) or {}).get("tema") or ind
        out[t] = (th, "" if not th else ("ord" if th in KEYWORDS else "bransch"))
    return out


def support(f, rs, approved):
    """CANSLIM-stod: (klass, text)."""
    if not f or f.get("status") != "ok":
        return "x", "Hittar ej"
    ok = [approved(q) for q in f["q"][:3]]
    if len(ok) == 3 and all(ok):
        return ("g", "Ja") if (rs or 0) >= 80 else ("y", "Siffror ja, RS " + str(rs))
    if len(ok) >= 2 and ok[0] and ok[1]:
        return "y", "2 av 3 kvartal"
    if ok and ok[0]:
        return "y", "Senaste kvartalet"
    return "", "Bara kurs"


def build(docs, now_txt, prelim, today, strong, U, meta, uni, fcache, approved, th_bull, today_d, demo, css, busday, merged=None, unchecked=()):
    import datetime as dt
    merged = merged or {}  # ticker -> datum: kurserna kan galla ett annat bolag, raknas inte i temat
    placed = place(strong, meta, demo, today)
    rows = {}
    for t in strong:
        r = U[t]
        p = r["p"]
        strength = sum(w * min(max((p[i] or 0) / th_bull[k], -1), 3) for i, (k, w) in enumerate((("1M", .3), ("3M", .4), ("6M", .3))))
        f = fcache.get(t)
        cls, txt = ("x", "Osäkert, nyss sammanslaget") if t in merged else support(f, r["rs"], approved)
        rep = None
        if f and f.get("est_next"):
            d = dt.date.fromisoformat(f["est_next"])
            if d >= today_d and busday(today_d, d) <= 10:
                rep = int(busday(today_d, d))
        rows[t] = {"t": t, "n": (meta.get(t) or {}).get("name") or uni.get(t, {}).get("name", ""), "s": round(strength, 2),
                   "p": p, "cls": cls, "txt": txt, "rep": rep, "tema": placed[t][0], "src": placed[t][1], "new": r.get("new")}
    groups = {}
    unsure = sorted((x for x in rows.values() if x["t"] in merged), key=lambda x: x["t"])
    for x in rows.values():
        if x["tema"] and x["t"] not in merged:
            groups.setdefault(x["tema"], []).append(x)
    themes = []
    for name, m in groups.items():
        m.sort(key=lambda x: -x["s"])
        if len(m) >= 3:
            themes.append({"name": name, "members": m, "score": sum(x["s"] for x in m[:5]) / 5})
    themes.sort(key=lambda g: -g["score"])

    path = os.path.join(ROOT, "state_styrka.json")
    try:
        with open(path, encoding="utf-8") as f:
            hist = json.load(f)
    except Exception:
        hist = []
    prev = None
    for h in hist:
        if h["date"] < today:
            prev = h
    prev_rank = {n: i + 1 for i, n in enumerate(prev["themes"])} if prev else {}
    shown = {x["t"] for g in themes[:5] for x in g["members"][:8]}
    new = sorted(shown - set(prev["shown"])) if prev else []
    gone = []
    if prev:
        for t in prev["shown"]:
            if t not in shown:
                why = "tappade kursstyrkan" if t not in rows else "kurs osäker, nyss sammanslaget" if t in merged else "temat eller aktien föll ur topplistan"
                gone.append((t, why))
    if not demo:
        hist = [h for h in hist if h["date"] != today] + [{"date": today, "themes": [g["name"] for g in themes], "shown": sorted(shown)}]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(hist[-10:], f, ensure_ascii=False)

    e = html.escape

    def tk(t):
        return f'<a class="tk" href="https://www.tradingview.com/chart/?symbol={e(t)}" target="_blank" rel="noopener">{e(t)}</a>'

    def pc(v):
        if v is None:
            return '<span class="v">–</span>'
        return f'<span class="v {"pos" if v > 0 else "neg"}">{"+" if v > 0 else "−"}{abs(v):.0f}%</span>'

    def line(x):
        tags = ('<span class="nw">ny</span>' if x["new"] else "") + ('<span class="nw">bransch</span>' if x["src"] == "bransch" else "")
        rep = f'<span class="rp">rapport om ca {x["rep"]} d</span>' if x["rep"] is not None else ""
        flag = ' <b class="pos">NY IDAG</b>' if x["t"] in new else ""
        weak = '<span class="rp">svag 3 och 6 mån</span>' if x["cls"] == "g" and (x["p"][1] or 0) < 0 and (x["p"][2] or 0) < 0 else ""
        return (f'<div class="st"><div>{tk(x["t"])}{tags}{flag}<div class="sm">{e(x["n"])}</div></div>'
                f'<div class="num"><b>{str(x["s"]).replace(".", ",")}</b></div>{pc(x["p"][0])}{pc(x["p"][1])}{pc(x["p"][2])}'
                f'<div><span class="sup {x["cls"]}">{e(x["txt"])}</span>{weak}{rep}</div></div>')

    head = '<div class="st hd"><div>Aktie</div><div class="num">Styrka</div><span class="v">1M</span><span class="v">3M</span><span class="v">6M</span><div>CANSLIM-stöd</div></div>'

    def card(i, g):
        was = prev_rank.get(g["name"])
        move = "" if was is None or was == i else (f'<span class="up">▲{was - i}</span>' if was > i else f'<span class="dn">▼{i - was}</span>')
        sup = sum(1 for x in g["members"] if x["cls"] == "g")
        more = " ".join(tk(x["t"]) for x in g["members"][8:] if x["cls"] == "g")
        more = f'<div class="ex"><b>Också fullt stöd:</b> {more} <span class="sm">utanför temats 8 starkaste</span></div>' if more else ""
        uns = " ".join(tk(x["t"]) for x in unsure if x["tema"] == g["name"])
        uns = f'<div class="ex"><b>Kurs osäker:</b> {uns} <span class="sm">nyss sammanslaget bolag, räknas inte i temat</span></div>' if uns else ""
        return (f'<div class="card tm"><div class="ch1"><span class="rk">#{i}</span><span class="nm">{e(g["name"])}</span>{move}'
                f'<span class="sc">{len(g["members"])} starka · {sup} med fullt stöd</span></div>{head}'
                + "".join(line(x) for x in g["members"][:8]) + more + uns + "</div>")

    body = []
    if not themes:
        body.append('<div class="card empty">Inget tema har minst tre starka aktier just nu.</div>')
    if themes[:3]:
        body.append("<h2>Leder · topp 3 teman</h2>" + "".join(card(i, g) for i, g in enumerate(themes[:3], 1)))
    if themes[3:5]:
        body.append("<h2>Kan ta över · plats 4 och 5</h2>" + "".join(card(i, g) for i, g in enumerate(themes[3:5], 4)))
    if prev:
        body.append("<h2>Ut och in sedan " + e(prev["date"]) + '</h2><div class="card"><div><b>Nya:</b> ' + (", ".join(tk(t) for t in new) or "inga")
                    + '</div><div style="margin-top:6px"><b>Ute:</b> ' + (" · ".join(f'{tk(t)} <span class="sm">{e(w)}</span>' for t, w in gone) or "inga") + "</div></div>")
    rest = "".join(f'<div class="rr"><b>#{i} {e(g["name"])}</b> ' + " ".join(tk(x["t"]) for x in g["members"][:8]) + "</div>" for i, g in enumerate(themes[5:], 6))
    small = "".join(f'<div class="rr"><b>{e(n)}</b> ' + " ".join(tk(x["t"]) for x in m) + "</div>" for n, m in groups.items() if len(m) < 3)
    loose = sorted([x for x in rows.values() if not x["tema"] and x["t"] not in merged], key=lambda x: -x["s"])
    body.append(f"<details><summary>Övriga teman ({len(themes[5:])})</summary>{rest}<div class='sm' style='margin-top:8px'>Färre än tre starka aktier:</div>{small}</details>")
    body.append(f"<details><summary>Utan tema ({len(loose)}) · Yahoo har ingen branschuppgift</summary>{head}" + "".join(line(x) for x in loose) + "</details>")
    if unsure:
        body.append(f"<details><summary>Kurs osäker ({len(unsure)}) · nyss sammanslagna bolag</summary>" + "".join(
            f'<div class="rr">{tk(x["t"])} {e(x["n"])} <span class="sm">sammanslaget, anmält till SEC {e(merged[x["t"]])}</span></div>' for x in unsure) + "</details>")
    if unchecked:
        body.append(f"<details><summary>Sammanslagning ej kontrollerad ({len(unchecked)}) · Hittar ej hos SEC</summary>" + '<div class="rr">' + " ".join(tk(t) for t in unchecked) + "</div></details>")
    body.append('<details><summary>Så läser du sidan</summary><div class="sm" style="font-size:12px;line-height:1.6;margin-top:6px">'
                "<b>Stark aktie:</b> klarar minst en av dina skanningar: 1M +30 %, 3M +60 % eller 6M +100 % (med omsättning, ADR och börsvärde). Aktier som inte längre gör det försvinner.<br>"
                "<b>Styrka:</b> 1,0 = precis på gränserna. 30 % 1M, 40 % 3M, 30 % 6M, högst 3 per period.<br>"
                "<b>Temats rank:</b> summan av de fem starkaste aktiernas styrka delat med fem, så både styrka och bredd räknas. Minst tre aktier.<br>"
                "<b>CANSLIM-stöd:</b> Ja = tre senaste kvartalen godkända (EPS och försäljning minst 25 %) och RS minst 80. Det sållar inte bort någon.<br>"
                "<b>Kurs osäker:</b> bolaget gick samman med ett annat bolag det senaste halvåret. Äldre kurser och siffror kan gälla det gamla bolaget, så aktien räknas inte i temat.<br>"
                "<b>Tema:</b> sätts av programmet, från tydliga ord i bolagets beskrivning (till exempel cybersecurity). Annars används Yahoos bransch, märkt bransch. Rapportdatum är uppskattat.</div></details>")

    page = (f'<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Styrka</title><style>{css}{CSS3}</style></head><body>'
            '<nav class="tabs"><a class="on" href="index.html">Styrka</a><a href="marknad.html">Marknad</a><a href="canslim.html">CANSLIM</a></nav>'
            f'<header><h1>De starkaste temana och aktierna</h1><div class="sm">Uppdaterad {e(now_txt)} · {len(rows)} starka aktier på NYSE och Nasdaq</div>'
            + ('<span class="pre">Preliminärt: USA-börsen var öppen</span>' if prelim else "") + "</header>" + "".join(body) + "</body></html>")
    market = os.path.join(docs, "v3.html")
    if os.path.exists(market):
        with open(market, encoding="utf-8") as f:
            m = f.read()
        if "De starkaste temana och aktierna" not in m:
            shutil.copy(market, os.path.join(docs, "marknad.html"))
    for name in ("v3.html", "styrka.html"):  # arbetsflodet kopierar v3.html till startsidan
        with open(os.path.join(docs, name), "w", encoding="utf-8") as f:
            f.write(page)
    print(f"Styrka: {len(rows)} starka aktier, {len(themes)} teman, {len(loose)} utan tema. Topp 5: " + ", ".join(g["name"] for g in themes[:5]))


CSS3 = r"""
.tm{margin-bottom:8px}.st{display:grid;grid-template-columns:minmax(150px,1.6fr) 52px 52px 52px 52px minmax(150px,1.2fr);gap:6px;align-items:center;padding:4px 0;border-bottom:1px solid var(--line);font-size:12px}
.st.hd{color:var(--mut);font-size:11px}.num,.v{text-align:right}.sup{display:inline-block;border-radius:6px;padding:2px 8px;background:#1a1a1a;color:var(--mut)}
.sup.g{background:rgba(46,204,140,.22);color:var(--g)}.sup.y{background:rgba(245,197,66,.2);color:var(--y)}.sup.x{background:none;border:1px dashed var(--line)}
.rp{display:inline-block;background:rgba(245,197,66,.2);color:var(--y);border-radius:999px;padding:1px 8px;font-size:11px;margin-left:6px}
.ex{padding:6px 0 0;font-size:12px}
.rr{padding:5px 0;border-bottom:1px solid var(--line);font-size:12px}
details{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:9px 10px;margin-top:8px}summary{cursor:pointer;font-weight:600}
@media(max-width:640px){.st{grid-template-columns:minmax(0,1.4fr) 36px 44px 44px 44px}.st>div:last-child{grid-column:1 / -1}.st.hd>div:last-child{display:none}}
"""
