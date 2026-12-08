#!/usr/bin/env python3
"""Fetch Taiwan stock quotes, index / TAIEX futures and news into data/*.json.

Runs in GitHub Actions on a schedule. Standard library only.
If a source fails, the previous good value in data/*.json is kept.
"""
import datetime as dt
import email.utils
import html
import http.cookiejar
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TZ = dt.timezone(dt.timedelta(hours=8))
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

_jar = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_jar))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def http_get(url, data=None, headers=None, timeout=20):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with _opener.open(req, timeout=timeout) as r:
        return r.read()


def num(v):
    try:
        if v in (None, "", "-", "--"):
            return None
        f = float(str(v).replace(",", ""))
        return f
    except (TypeError, ValueError):
        return None


def load_json(name, default):
    p = DATA / name
    if p.exists():
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:
            pass
    return default


def save_json(name, obj):
    DATA.mkdir(exist_ok=True)
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1), "utf-8")


def now_iso():
    return dt.datetime.now(TZ).isoformat(timespec="seconds")


# ---------------------------------------------------------------- TWSE MIS
def mis_quotes(channels):
    """channels: list like ['tse_2330.tw', 'otc_5904.tw']. Returns {code: dict}."""
    try:
        http_get("https://mis.twse.com.tw/stock/index.jsp")  # session cookie
    except Exception as e:
        log("MIS index warmup failed:", e)
    url = ("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch="
           + urllib.parse.quote("|".join(channels), safe="|_.")
           + "&_=" + str(int(dt.datetime.now().timestamp() * 1000)))
    raw = http_get(url, headers={"Referer": "https://mis.twse.com.tw/stock/fibest.jsp"})
    js = json.loads(raw.decode("utf-8"))
    out = {}
    for it in js.get("msgArray", []):
        code = it.get("c")
        last = num(it.get("z"))
        if last is None:  # no trade in this snapshot: use best bid / ask
            for key in ("b", "a"):
                first = (it.get(key) or "").split("_")[0]
                if num(first):
                    last = num(first)
                    break
        if last is None:
            last = num(it.get("pz"))
        prev = num(it.get("y"))
        ts = None
        if it.get("tlong"):
            ts = dt.datetime.fromtimestamp(int(it["tlong"]) / 1000, TZ).isoformat(timespec="seconds")
        out[code] = {
            "name": it.get("n"),
            "full_name": it.get("nf"),
            "price": last,
            "prev_close": prev,
            "open": num(it.get("o")),
            "high": num(it.get("h")),
            "low": num(it.get("l")),
            "volume": num(it.get("v")),  # 張 (stocks) / 百萬元 (index)
            "limit_up": num(it.get("u")),
            "limit_down": num(it.get("w")),
            "time": ts,
            "source": "TWSE MIS",
        }
    return out


# ---------------------------------------------------------------- Yahoo
def yahoo_chart(symbol, rng="6mo", interval="1d"):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval={interval}&includePrePost=false")
    js = json.loads(http_get(url).decode("utf-8"))
    res = js["chart"]["result"][0]
    meta = res.get("meta", {})
    ts = res.get("timestamp") or []
    q = (res.get("indicators", {}).get("quote") or [{}])[0]
    closes = q.get("close") or []
    hist = []
    for t, c in zip(ts, closes):
        if c is None:
            continue
        d = dt.datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d")
        if hist and hist[-1][0] == d:
            hist[-1] = [d, round(c, 2)]
        else:
            hist.append([d, round(c, 2)])
    quote = {
        "name": meta.get("shortName") or meta.get("longName"),
        "price": meta.get("regularMarketPrice"),
        "prev_close": _yahoo_prev(meta, hist),
        "high": meta.get("regularMarketDayHigh"),
        "low": meta.get("regularMarketDayLow"),
        "volume": (meta.get("regularMarketVolume") or 0) / 1000 or None,
        "time": dt.datetime.fromtimestamp(meta["regularMarketTime"], TZ).isoformat(timespec="seconds")
        if meta.get("regularMarketTime") else None,
        "source": "Yahoo Finance",
    }
    return quote, hist


def _yahoo_prev(meta, hist):
    if meta.get("previousClose"):
        return meta["previousClose"]
    if not hist:
        return None
    t = meta.get("regularMarketTime")
    today = dt.datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d") if t else None
    if hist[-1][0] == today and len(hist) >= 2:
        return hist[-2][1]
    return hist[-1][1]


# ---------------------------------------------------------------- TAIFEX
def taifex_txf():
    """Nearest-month TAIEX futures (台指期) quote, day or night session."""
    url = "https://mis.taifex.com.tw/futures/api/getQuoteList"
    best = None
    for market_type, session in (("0", "日盤"), ("1", "夜盤")):
        body = {"MarketType": market_type, "SymbolType": "F", "KindID": "1", "CID": "TXF",
                "ExpireMonth": "", "RowSize": "全部", "PageNo": "", "SortColumn": "", "AscDesc": "A"}
        try:
            raw = http_get(url, data=json.dumps(body).encode(), headers={
                "Content-Type": "application/json;charset=UTF-8",
                "Origin": "https://mis.taifex.com.tw",
                "Referer": "https://mis.taifex.com.tw/futures/RegularSession/EquityIndices/FuturesDomestic/",
            })
            js = json.loads(raw.decode("utf-8"))
        except Exception as e:
            log("TAIFEX", session, "failed:", e)
            continue
        rows = (js.get("RtData") or {}).get("QuoteList") or []
        for r in rows:
            sym = r.get("SymbolID", "")
            # skip the index row (e.g. TXF-S) and spreads; keep the first real contract
            if not re.match(r"^TXF[A-Z]\d", sym):
                continue
            price = num(r.get("CLastPrice"))
            ref = num(r.get("CRefPrice"))
            if price is None:
                continue
            t = r.get("CTime") or ""
            d = r.get("CDate") or ""
            stamp = None
            if len(d) == 8 and len(t) >= 6:
                stamp = dt.datetime.strptime(d + t[:6], "%Y%m%d%H%M%S").replace(tzinfo=TZ)
            cand = {
                "name": r.get("DispCName") or "台指期",
                "symbol": sym,
                "session": session,
                "price": price,
                "prev_close": ref,
                "open": num(r.get("COpenPrice")),
                "high": num(r.get("CHighPrice")),
                "low": num(r.get("CLowPrice")),
                "volume": num(r.get("CTotalVolume")),
                "time": stamp.isoformat(timespec="seconds") if stamp else None,
                "source": "TAIFEX",
            }
            if best is None or (stamp and best.get("_ts") and stamp > best["_ts"]) or \
                    (stamp and not best.get("_ts")):
                cand["_ts"] = stamp
                best = cand
            break  # first contract = nearest month
    if best:
        best.pop("_ts", None)
    return best


# ---------------------------------------------------------------- quotes
def build_quotes(cfg):
    old = load_json("quotes.json", {})
    old_stocks = {s["code"]: s for s in old.get("stocks", [])}
    old_idx = {s["code"]: s for s in old.get("indices", [])}

    stocks_cfg = cfg["watchlist"]
    chans = [f"{s['market']}_{s['code']}.tw" for s in stocks_cfg] + ["tse_t00.tw", "otc_o00.tw"]
    mis = {}
    try:
        mis = mis_quotes(chans)
        log("MIS got", len(mis), "items")
    except Exception as e:
        log("MIS failed:", e)

    stocks = []
    for s in stocks_cfg:
        code = s["code"]
        ysym = f"{code}.TW" if s["market"] == "tse" else f"{code}.TWO"
        item = {"code": code, "name": s["name"], "market": s["market"]}
        q = mis.get(code)
        hist = None
        try:
            yq, hist = yahoo_chart(ysym)
            if not q or q.get("price") is None:
                q = yq
        except Exception as e:
            log("Yahoo", ysym, "failed:", e)
        prev = old_stocks.get(code, {})
        if q and q.get("price") is not None:
            item.update({k: v for k, v in q.items() if v is not None and k != "name"})
            if q.get("name") and s["name"] == code:
                item["name"] = q["name"]
        else:
            item.update({k: v for k, v in prev.items() if k not in ("history",)})
            item["stale"] = True
        item["history"] = hist if hist else prev.get("history", [])
        stocks.append(item)

    indices = []
    for code, mis_code, ysym, name in (("TAIEX", "t00", "^TWII", "加權指數"),
                                       ("TPEX", "o00", "^TWOII", "櫃買指數")):
        item = {"code": code, "name": name}
        q = mis.get(mis_code)
        hist = None
        try:
            yq, hist = yahoo_chart(ysym)
            if not q or q.get("price") is None:
                q = yq
        except Exception as e:
            log("Yahoo", ysym, "failed:", e)
        if q and q.get("price") is not None:
            item.update({k: v for k, v in q.items() if v is not None and k not in ("name", "full_name")})
        else:
            item.update({k: v for k, v in old_idx.get(code, {}).items() if k != "history"})
            item["stale"] = True
        item["history"] = hist if hist else old_idx.get(code, {}).get("history", [])
        indices.append(item)

    try:
        fut = taifex_txf()
    except Exception as e:
        log("TAIFEX failed:", e)
        fut = None
    if fut:
        fut["code"] = "TXF"
        indices.insert(1, fut)
    elif "TXF" in old_idx:
        f = dict(old_idx["TXF"])
        f["stale"] = True
        indices.insert(1, f)

    for it in stocks + indices:
        p, y = it.get("price"), it.get("prev_close")
        if p is not None and y:
            it["change"] = round(p - y, 2)
            it["change_pct"] = round((p - y) / y * 100, 2)

    return {"updated": now_iso(), "stocks": stocks, "indices": indices}


# ---------------------------------------------------------------- news
def google_news(query, limit):
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query + " when:7d")
           + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
    root = ET.fromstring(http_get(url))
    items = []
    for it in root.iter("item"):
        title = html.unescape(it.findtext("title") or "").strip()
        src_el = it.find("source")
        source = src_el.text.strip() if src_el is not None and src_el.text else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        pub = it.findtext("pubDate")
        try:
            pub_iso = email.utils.parsedate_to_datetime(pub).astimezone(TZ).isoformat(timespec="minutes")
        except Exception:
            pub_iso = None
        items.append({"title": title, "link": it.findtext("link"), "source": source, "time": pub_iso})
    items.sort(key=lambda x: x["time"] or "", reverse=True)
    seen, out = set(), []
    for x in items:
        key = re.sub(r"\W", "", x["title"])[:30]
        if key in seen:
            continue
        seen.add(key)
        out.append(x)
        if len(out) >= limit:
            break
    return out


def build_news(cfg):
    old = {t["id"]: t for t in load_json("news.json", {}).get("topics", [])}
    limit = cfg.get("news_per_topic", 15)
    topics = list(cfg.get("news_topics", []))
    for s in cfg["watchlist"]:
        q = f"{s['name']} {s['code']}" if s["name"] != s["code"] else s["code"]
        topics.append({"id": s["code"], "label": s["name"], "query": q})
    out = []
    for t in topics:
        try:
            items = google_news(t["query"], limit)
            log("news", t["id"], len(items))
        except Exception as e:
            log("news", t["id"], "failed:", e)
            items = old.get(t["id"], {}).get("items", [])
        out.append({"id": t["id"], "label": t["label"], "items": items})
    return {"updated": now_iso(), "topics": out}


def main():
    cfg = json.loads((ROOT / "config.json").read_text("utf-8"))
    what = sys.argv[1:] or ["quotes", "news"]
    if "quotes" in what:
        save_json("quotes.json", build_quotes(cfg))
    if "news" in what:
        save_json("news.json", build_news(cfg))


if __name__ == "__main__":
    main()
