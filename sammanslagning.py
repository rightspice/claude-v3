"""Hittar bolag som nyss gatt samman (omvand fusion, SPAC). Da kan aldre kurser och siffror galla ett annat bolag."""
import datetime as dt

DAYS = 190  # sidans langsta period ar 6 manader


def merger_date(js, today_d):
    """Datum for en 8-K med bade 2.01 (forvarv klart) och 5.01 (nya agare tar over) de senaste DAYS dagarna, annars None."""
    r = js["filings"]["recent"]
    for form, filed, items in zip(r["form"], r["filingDate"], r["items"]):
        if form == "8-K" and {"2.01", "5.01"} <= set(items.split(",")) and (today_d - dt.date.fromisoformat(filed)).days <= DAYS:
            return filed
    return None


def find(tickers, ed, today_d):
    """({ticker: datum}, [tickers som inte kunde kontrolleras]). ed = canslim.Edgar, eller None om SEC-hemligheten saknas."""
    cmap = ed.cik_map() if ed else {}
    merged, unchecked = {}, []
    for t in tickers:
        cik = cmap.get(t.upper())
        js = ed.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json") if cik else None
        try:
            d = merger_date(js, today_d)
        except (KeyError, TypeError, ValueError, AttributeError):
            unchecked.append(t)
            continue
        if d:
            merged[t] = d
    print(f"  Sammanslagna bolag: {', '.join(merged) or 'inga'} · ej kontrollerade: {', '.join(unchecked) or 'inga'}")
    return merged, unchecked
