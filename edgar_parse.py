"""Tolkar SEC EDGAR companyfacts (XBRL) till kvartalsdata. Fristaende modul så att den kan testas utan natverk."""
import datetime as dt

EPS_CONCEPTS = ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "EarningsPerShareBasic"]
# Vissa bolag (t.ex. BlackBerry fran 2026) rapporterar bara EPS for kvarvarande verksamhet.
EPS_CONT_CONCEPTS = ["IncomeLossFromContinuingOperationsPerDilutedShare", "IncomeLossFromContinuingOperationsPerBasicAndDilutedShare",
                     "IncomeLossFromContinuingOperationsPerBasicShare"]
REV_CONCEPTS = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "SalesRevenueGoodsNet", "SalesRevenueServicesNet"]
NI_CONCEPTS = ["NetIncomeLoss", "ProfitLoss"]
EQ_CONCEPTS = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
SH_CONCEPTS = ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"]


def _d(s):
    return dt.date.fromisoformat(s)


def _entries(facts, concept, unit):
    try:
        return facts["facts"]["us-gaap"][concept]["units"][unit]
    except (KeyError, TypeError):
        return []


def _latest_by_period(entries):
    """(start,end) -> (val, filed). Senast inlämnade vinner (hanterar omräkningar och split)."""
    out = {}
    for e in entries:
        if "start" not in e or "end" not in e or e.get("val") is None:
            continue
        try:
            key = (_d(e["start"]), _d(e["end"]))
        except ValueError:
            continue
        f = e.get("filed", "")
        if key not in out or f > out[key][1]:
            out[key] = (e["val"], f)
    return out


def quarterly(per):
    """Gor diskreta kvartal (slutdatum -> (varde, inlamnad)) av 3-manaders, halvars-, niomanaders- och helarsfakta."""
    qs, ytd, ann = {}, {}, {}
    for (s, e), (v, f) in per.items():
        d = (e - s).days
        if 80 <= d <= 100:
            qs[e] = (v, f)
        elif 170 <= d <= 195 or 255 <= d <= 285:
            ytd[(s, e)] = (v, f)
        elif 345 <= d <= 385:
            ann[(s, e)] = (v, f)
    # Q2 och Q3 fran ackumulerade tal om de saknas
    for (s, e), (v, f) in sorted(ytd.items(), key=lambda kv: kv[0][1]):
        d = (e - s).days
        if e in qs:
            continue
        if d <= 195:  # halvar: halvar minus Q1
            q1 = [k for k in qs if 0 < (k - s).days <= 100 and abs((e - k).days - 91) <= 15]
            if q1:
                qs[e] = (v - qs[q1[0]][0], f)
        else:  # nio manader: nio minus halvar
            h = [(k, vv) for k, vv in ytd.items() if k[0] == s and 170 <= (k[1] - k[0]).days <= 195]
            if h:
                qs[e] = (v - h[0][1][0], f)
    # Q4 = helar minus nio manader (eller minus summan av Q1-Q3)
    for (s, e), (v, f) in ann.items():
        if e in qs:
            continue
        nine = [vv for k, vv in ytd.items() if k[0] == s and 255 <= (k[1] - k[0]).days <= 285 and 80 <= (e - k[1]).days <= 100]
        if nine:
            qs[e] = (v - nine[0][0], f)
            continue
        three = [(k, vv) for k, vv in qs.items() if s < k < e and (e - k).days > 60]
        if len(three) == 3:
            qs[e] = (v - sum(vv[0] for _, vv in three), f)
    return qs, ann


def _series(facts, concepts, unit):
    """Slar ihop flera begrepp (bolag byter begrepp over tid). Forsta begreppet som har perioden vinner."""
    qs_all, ann_all = {}, {}
    for c in concepts:
        per = _latest_by_period(_entries(facts, c, unit))
        if not per:
            continue
        qs, ann = quarterly(per)
        for k, v in qs.items():
            qs_all.setdefault(k, v)
        for k, v in ann.items():
            ann_all.setdefault(k, v)
    return qs_all, ann_all


def _eps_series(facts):
    """Vanlig EPS. Har bolaget slutat rapportera den anvands EPS for kvarvarande verksamhet, i forsta hand for bada aren,
    sa att samma matt jamfors med sig sjalvt."""
    eps, ann = _series(facts, EPS_CONCEPTS, "USD/shares")
    cont, cont_a = _series(facts, EPS_CONT_CONCEPTS, "USD/shares")
    if cont and (not eps or max(cont) > max(eps)):
        return {**eps, **cont}, {**ann, **cont_a}
    return eps, ann


def _prior(qs, end):
    best = None
    for k in qs:
        gap = abs((end - k).days - 365)
        if gap <= 20 and (best is None or gap < best[0]):
            best = (gap, k)
    return best[1] if best else None


def _growth(cur, prior):
    """Returnerar (tillvaxt %, vandning_fran_forlust, forlust_nu). Mot forlust raknas procenten mot forlustens storlek."""
    if cur is None or prior is None:
        return None, False, False
    pct = None if prior == 0 else round((cur - prior) / abs(prior) * 100, 1)
    return pct, prior <= 0 and cur > 0, cur <= 0


def _annual(ann, n=3):
    by_end = {e: v for (s, e), (v, f) in ann.items()}
    ends = sorted(by_end, reverse=True)
    out = []
    for end in ends[:n]:
        p = _prior(by_end, end)
        if p is None:
            break
        g, t, l = _growth(by_end[end], by_end[p])
        out.append({"y": end.year, "eg": g, "t": 1 if t else 0, "l": 1 if l else 0})
    return out


def _at(facts, concepts, end):
    """Balanspost per bokslutsdag. Senast inlamnade, men varden som ar under 1 % av det storsta sorteras bort (skalfel)."""
    for c in concepts:
        xs = []
        for x in _entries(facts, c, "USD"):
            if "end" in x and x.get("val") is not None:
                try:
                    if abs((_d(x["end"]) - end).days) <= 7:
                        xs.append(x)
                except ValueError:
                    pass
        if xs:
            big = max(abs(x["val"]) for x in xs)
            xs = [x for x in xs if abs(x["val"]) >= 0.01 * big]
            return sorted(xs, key=lambda x: x.get("filed", ""))[-1]["val"]
    return None


def summarize(facts, today=None, n_quarters=5):
    """facts = companyfacts-JSON. Returnerar dict eller {"status": "nodata", "why": ...}."""
    today = today or dt.date.today()
    if not facts or "facts" not in facts:
        return {"status": "nodata", "why": "SEC saknar data för bolaget"}
    if "us-gaap" not in facts["facts"]:
        return {"status": "nodata", "why": "Inga US GAAP-data (troligen utländskt bolag, 20-F/IFRS)"}
    eps, eps_a = _eps_series(facts)
    rev, _ = _series(facts, REV_CONCEPTS, "USD")
    if not eps:
        return {"status": "nodata", "why": "Inga kvartalsvisa EPS-data hittades"}
    ends = sorted(eps, reverse=True)
    if (today - ends[0]).days > 200:
        return {"status": "nodata", "why": "Senaste rapporterade kvartalet är äldre än 200 dagar"}
    sh, _ = _series(facts, SH_CONCEPTS, "shares")
    quarters = []
    for end in ends[:n_quarters]:
        pe = _prior(eps, end)
        eg, turn, loss = _growth(eps[end][0], eps[pe][0] if pe else None)
        pr = _prior(rev, end) if end in rev else None
        rg = None
        if end in rev and pr:
            rg = _growth(rev[end][0], rev[pr][0])[0]
        quarters.append({"e": end.strftime("%Y-%m"), "end": end.isoformat(), "eg": eg, "rg": rg,
                         "t": 1 if turn else 0, "l": 1 if loss else 0, "filed": eps[end][1]})
    # utspadning: senaste kvartalet mot samma kvartal ett ar tidigare
    dil = None
    if ends[0] in sh:
        p = _prior(sh, ends[0])
        if p and sh[p][0]:
            dil = round((sh[ends[0]][0] / sh[p][0] - 1) * 100, 1)
    # ROE: senaste helar
    roe, roe_info = None, None
    ni_q, ni_a = _series(facts, NI_CONCEPTS, "USD")
    if ni_a:
        s, e = max(ni_a, key=lambda k: k[1])
        equity = _at(facts, EQ_CONCEPTS, e)
        assets = _at(facts, ["Assets"], e)
        if equity and equity > 0:
            val = ni_a[(s, e)][0] / equity * 100
            # orimligt litet eget kapital mot tillgangarna = troligen skalfel i SEC-datan
            if not (abs(val) > 500 and assets and equity < 0.005 * assets):
                roe = round(val, 1)
                roe_info = {"y": e.year, "ni": ni_a[(s, e)][0], "eq": equity}
    # nasta rapport (grov uppskattning): fjolarets motsvarande inlamningsdatum
    est_next = None
    tgt = ends[0] + dt.timedelta(days=91)
    p = [k for k in eps if abs((tgt - k).days - 364) <= 15]
    if p:
        est_next = (_d(eps[p[0]][1]) + dt.timedelta(days=364)).isoformat() if eps[p[0]][1] else None
    return {"status": "ok", "v": 3, "roe_info": roe_info, "years": _annual(eps_a), "q": quarters, "roe": roe, "dil": dil, "est_next": est_next,
            "latest_end": ends[0].isoformat(), "asof": today.isoformat()}


def _shares(q):
    e, n = q.get("eps"), q.get("ni")
    return n / e if e and n and n / e > 0 else None


def summarize_yahoo(raw, today=None, n_quarters=5):
    """Reserv nar SEC saknar kvartalsdata (oftast utlandska bolag som lamnar 6-K).
    raw = {slutdatum: {"eps", "rev", "ni"}} fran Yahoo. Yahoo har ofta bara fem kvartal, da finns tillvaxt bara for det senaste.
    Kvartal utan jamforelse far None. Returnerar None om datan inte gar att anvanda."""
    today = today or dt.date.today()
    qs = {_d(k): v for k, v in raw.items() if v.get("eps") is not None}
    if not qs:
        return None
    ends = sorted(qs, reverse=True)
    if (today - ends[0]).days > 200:
        return None
    quarters = []
    for end in ends[:n_quarters]:
        cur, p = qs[end], _prior(qs, end)
        old = qs[p] if p else {}
        eg, turn, loss = _growth(cur["eps"], old.get("eps"))
        a, b = _shares(cur), _shares(old)
        if p and (a is None or b is None or not 1 / 3 <= a / b <= 3):
            eg, turn = None, False  # EPS och vinst gar inte ihop mellan aren (valuta, split eller sammanslagning)
        rg = _growth(cur.get("rev"), old.get("rev"))[0]
        quarters.append({"e": end.strftime("%Y-%m"), "end": end.isoformat(), "eg": eg, "rg": rg,
                         "t": 1 if turn else 0, "l": 1 if cur["eps"] <= 0 else 0, "filed": ""})
    return {"status": "ok", "v": 3, "src": "yahoo", "roe_info": None, "years": [], "q": quarters, "roe": None, "dil": None,
            "est_next": None, "latest_end": ends[0].isoformat(), "asof": today.isoformat()}
