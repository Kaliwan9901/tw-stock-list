#!/usr/bin/env python3
"""0050 分析頁資料：成分股（依產業）、市場溫度計、回檔風險訊號、歷史統計、產業／趨勢新聞。

輸出 data/etf0050.json；長期歷史與快取存在 data/longhist.json、data/etf_meta.json。
所有指標都是規則計算，僅供參考，不是投資建議。
"""
import datetime as dt
import json
import re
import statistics as st
import time

from fetch import (TZ, adjust_splits, google_news, http_get, load_json, log, mis_quotes,
                   now_iso, num, save_json, _roc)

INDUSTRY = {
    "01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜",
    "08": "玻璃陶瓷", "09": "造紙", "10": "鋼鐵", "11": "橡膠", "12": "汽車", "14": "建材營造",
    "15": "航運", "16": "觀光餐旅", "17": "金融保險", "18": "貿易百貨", "19": "綜合", "20": "其他",
    "21": "化學", "22": "生技醫療", "23": "油電燃氣", "24": "半導體", "25": "電腦及週邊",
    "26": "光電", "27": "通信網路", "28": "電子零組件", "29": "電子通路", "30": "資訊服務",
    "31": "其他電子", "32": "文化創意", "35": "綠能環保", "36": "數位雲端", "37": "運動休閒",
    "38": "居家生活", "91": "存託憑證",
}
# 產業新聞關鍵字（沒列到的用前兩大成分股名稱）
INDUSTRY_NEWS = {
    "24": "半導體 產業 展望",
    "17": "金控 獲利 金融股",
    "28": "電子零組件 PCB 被動元件",
    "25": "AI伺服器 電腦 供應鏈",
    "31": "鴻海 AI 伺服器",
    "27": "電信 網通 產業",
    "03": "塑化 台塑 景氣",
    "26": "面板 光電 產業",
    "15": "航運 運價",
    "10": "鋼鐵 景氣",
}
MACRO_TOPICS = [
    ("outlook", "台股展望", "台股 展望 法人"),
    ("macro", "大局：美股／Fed", "Fed 利率 美股 台股"),
    ("ai", "AI 趨勢", "AI 半導體 需求 展望"),
    ("flows", "外資動向", "外資 台股 買超 賣超"),
]
DISCLAIMER = ("以下溫度計、訊號與統計皆由公開資料依固定規則計算，無法預測確切漲跌時點，"
              "僅供參考，不構成投資建議；投資前請自行評估風險。")


# ---------------------------------------------------------------- helpers
def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def rsi(xs, n=14):
    if len(xs) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = xs[i] - xs[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(xs)):
        d = xs[i] - xs[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def rsi_series(xs, n=14):
    out = [None] * len(xs)
    if len(xs) <= n:
        return out
    gains = sum(max(xs[i] - xs[i - 1], 0) for i in range(1, n + 1))
    losses = sum(max(xs[i - 1] - xs[i], 0) for i in range(1, n + 1))
    ag, al = gains / n, losses / n
    out[n] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(xs)):
        d = xs[i] - xs[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, v))


def pct_rank(sample, v):
    if not sample:
        return 50.0
    return 100.0 * sum(1 for s in sample if s <= v) / len(sample)


def r2(v, d=2):
    return None if v is None else round(v, d)


# ---------------------------------------------------------------- long history (incremental)
def _month_list(n):
    t = dt.datetime.now(TZ).date().replace(day=1)
    out = []
    for _ in range(n):
        out.append(t)
        t = (t - dt.timedelta(days=1)).replace(day=1)
    return out[::-1]


def update_longhist(lh, months=62, budget=140):
    """Fetch monthly daily closes for TAIEX and 0050; only months not yet stored
    (the current and previous month are always refreshed)."""
    lh.setdefault("months", {})
    recent = {m.strftime("%Y-%m") for m in _month_list(2)}
    calls = 0
    for key in ("TAIEX", "0050"):
        store = lh["months"].setdefault(key, {})
        for m in _month_list(months):
            mk = m.strftime("%Y-%m")
            if mk in store and mk not in recent:
                continue
            if calls >= budget:
                break
            if key == "TAIEX":
                url = f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={m:%Y%m%d}&response=json"
                ci = 4
            else:
                url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={m:%Y%m%d}"
                       f"&stockNo=0050&response=json")
                ci = 6
            try:
                js = json.loads(http_get(url))
                rows = [[_roc(r[0]), num(r[ci])] for r in (js.get("data") or []) if num(r[ci])]
                if rows or js.get("stat") == "OK":
                    store[mk] = rows
            except Exception as e:
                log("longhist", key, mk, "failed:", e)
            calls += 1
            time.sleep(1.2)
    log("longhist calls:", calls)


def series(lh, key):
    rows = []
    for mk in sorted(lh.get("months", {}).get(key, {})):
        rows.extend(lh["months"][key][mk])
    rows = [[d, c] for d, c in sorted({d: c for d, c in rows}.items())]
    return adjust_splits(rows) if key != "TAIEX" else rows


def update_flows(lh, dates, budget=40):
    """三大法人（外資）買賣超與融資餘額，依交易日補齊。單位：億元。"""
    flows = lh.setdefault("foreign", {})
    margin = lh.setdefault("margin", {})
    calls = 0
    for d in dates:
        ymd = d.replace("-", "")
        if d not in flows and calls < budget:
            try:
                js = json.loads(http_get(
                    f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&type=day&dayDate={ymd}"))
                for r in js.get("data") or []:
                    if r[0].startswith("外資及陸資"):
                        flows[d] = round(num(r[3]) / 1e8, 1)
            except Exception as e:
                log("BFI82U", d, e)
            calls += 1
            time.sleep(1.2)
        if d not in margin and calls < budget:
            try:
                js = json.loads(http_get(
                    f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=MS&date={ymd}"))
                for r in (js.get("tables") or [{}])[0].get("data") or []:
                    if r[0].startswith("融資金額"):
                        margin[d] = round(num(r[5]) / 1e5, 1)  # 仟元 -> 億
            except Exception as e:
                log("MI_MARGN", d, e)
            calls += 1
            time.sleep(1.2)
    # keep ~1 year
    for k in ("foreign", "margin"):
        for d in sorted(lh[k])[:-260]:
            del lh[k][d]


# ---------------------------------------------------------------- constituents
def refresh_meta(meta, force=False):
    today = dt.datetime.now(TZ).strftime("%Y-%m-%d")
    if not force and meta.get("date") == today and meta.get("companies"):
        return meta
    try:
        rows = json.loads(http_get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", timeout=40))
        comp = {}
        for r in rows:
            sh = num(r.get("已發行普通股數或TDR原股發行股數"))
            if sh:
                comp[r["公司代號"]] = {"name": r.get("公司簡稱"), "ind": r.get("產業別"), "shares": sh}
        meta["companies"] = comp
        log("companies:", len(comp))
    except Exception as e:
        log("t187ap03_L failed:", e)
    try:
        t = http_get("https://tw.stock.yahoo.com/quote/0050.TW/holding", timeout=30).decode("utf-8", "replace")
        m = re.search(r'"investIndustryWeights":(\{.*?\]\})', t)
        if m:
            iw = json.loads(m.group(1))
            meta["industry_weights"] = {
                "date": iw.get("date", "").replace("\\u002F", "/"),
                "items": {d["id"].split("-")[-1]: num(d["weighting"]) for d in iw.get("detail", [])},
                "names": {d["id"].split("-")[-1]: d["name"] for d in iw.get("detail", [])},
            }
        top = re.findall(r'>(\d+)\.</div>([^<]+)</div><div class="Fx\(n\) Pstart\(16px\)">([\d.]+)%', t)
        if top:
            meta["top10"] = [{"name": n.strip(), "weight": float(w)} for _, n, w in top[:10]]
        log("yahoo holding: industries", len(meta.get("industry_weights", {}).get("items", {})),
            "top", len(meta.get("top10", [])))
    except Exception as e:
        log("yahoo holding failed:", e)
    meta["date"] = today
    return meta


def daily_tables():
    out = {"close": {}, "val": {}}
    try:
        for r in json.loads(http_get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=40)):
            c = num(r.get("ClosingPrice"))
            if c:
                out["close"][r["Code"]] = {"close": c, "change": num(r.get("Change")), "date": _roc_compact(r.get("Date"))}
    except Exception as e:
        log("STOCK_DAY_ALL failed:", e)
    try:
        for r in json.loads(http_get("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL", timeout=40)):
            out["val"][r["Code"]] = {"pe": num(r.get("PEratio")), "yield": num(r.get("DividendYield")),
                                     "pb": num(r.get("PBratio"))}
    except Exception as e:
        log("BWIBBU_ALL failed:", e)
    return out


def _roc_compact(s):
    if not s or len(s) < 7:
        return None
    return f"{int(s[:-4]) + 1911}-{s[-4:-2]}-{s[-2:]}"


def build_constituents(meta, tables, old):
    comp = meta.get("companies") or {}
    closes = tables["close"]
    cands = []
    for code, c in comp.items():
        px = closes.get(code, {}).get("close")
        if px and re.fullmatch(r"\d{4}", code):
            cands.append((code, c["name"], c["ind"], c["shares"] * px))
    cands.sort(key=lambda x: -x[3])
    top50 = cands[:50]
    if len(top50) < 30:  # source failed: keep previous list
        return old.get("constituents") or []
    total = sum(x[3] for x in top50)
    stocks = [{"code": c, "name": n, "ind": i, "weight": 100 * mc / total, "est": True} for c, n, i, mc in top50]

    # calibrate with official top-10 weights (Yahoo) when names match
    off = {t["name"]: t["weight"] for t in meta.get("top10", [])}
    if off:
        matched = [s for s in stocks if s["name"] in off]
        rest = [s for s in stocks if s["name"] not in off]
        off_sum = sum(off[s["name"]] for s in matched)
        rest_sum = sum(s["weight"] for s in rest)
        if matched and rest_sum and off_sum < 100:
            for s in matched:
                s["weight"], s["est"] = off[s["name"]], False
            k = (100 - off_sum) / rest_sum
            for s in rest:
                s["weight"] *= k
    for s in stocks:
        s["weight"] = round(s["weight"], 2)
    return stocks


def live_prices(codes):
    out = {}
    for i in range(0, len(codes), 20):
        chunk = codes[i:i + 20]
        for attempt in range(2):
            try:
                out.update(mis_quotes([f"tse_{c}.tw" for c in chunk]))
                break
            except Exception as e:
                log("MIS chunk failed:", e)
                time.sleep(2)
        time.sleep(0.6)
    return out


# ---------------------------------------------------------------- analysis
def price_temp_series(closes):
    """Price-only temperature for every day (RSI14, 60MA bias percentile, 52w position)."""
    n = len(closes)
    rs = rsi_series(closes)
    bias = [None] * n
    for i in range(59, n):
        m = sum(closes[i - 59:i + 1]) / 60
        bias[i] = (closes[i] / m - 1) * 100
    sample = sorted(b for b in bias if b is not None)
    temps = [None] * n
    for i in range(250, n):
        w = closes[i - 249:i + 1]
        hi, lo = max(w), min(w)
        pos = 50 if hi == lo else (closes[i] - lo) / (hi - lo) * 100
        temps[i] = (rs[i] + pct_rank(sample, bias[i]) + pos) / 3
    return temps, sample


def forward_stats(closes, temps, now_t, band=7.5):
    out = {}
    for h in (20, 60):
        rets, dds, idx = [], [], []
        for i, t in enumerate(temps):
            if t is None or i + h >= len(closes) or abs(t - now_t) > band:
                continue
            idx.append(i)
            rets.append((closes[i + h] / closes[i] - 1) * 100)
            dds.append((min(closes[i + 1:i + h + 1]) / closes[i] - 1) * 100)
        if len(rets) >= 15:
            rs = sorted(rets)
            out[f"h{h}"] = {
                "n": len(rets),
                "episodes": 1 + sum(1 for a, b in zip(idx, idx[1:]) if b - a > 10),
                "down_prob": round(100 * sum(1 for r in rets if r < 0) / len(rets)),
                "avg": r2(st.mean(rets)), "median": r2(st.median(rets)),
                "p10": r2(rs[int(len(rs) * 0.1)]), "p90": r2(rs[int(len(rs) * 0.9)]),
                "avg_dd": r2(st.mean(dds)),
            }
    return out


def level_of(score):
    for lim, key, label in ((25, "cold", "極冷"), (40, "cool", "偏冷"), (60, "neutral", "中性"),
                            (75, "warm", "偏熱"), (101, "hot", "過熱")):
        if score < lim:
            return key, label


def build(cfg):
    old = load_json("etf0050.json", {})
    lh = load_json("longhist.json", {})
    meta = load_json("etf_meta.json", {})
    force = "history" in cfg.get("_what", [])

    update_longhist(lh, budget=140 if force or not lh.get("months") else 6)
    meta = refresh_meta(meta, force=force)
    tables = daily_tables()

    # ---- constituents & live prices
    stocks = build_constituents(meta, tables, old)
    live = live_prices([s["code"] for s in stocks] + ["0050"])
    val = tables["val"]
    for s in stocks:
        q = live.get(s["code"]) or {}
        p, y = q.get("price"), q.get("prev_close")
        if p is None:
            d = tables["close"].get(s["code"], {})
            p = d.get("close")
            y = p - d["change"] if p is not None and d.get("change") is not None else None
        s["price"] = p
        s["change_pct"] = r2((p / y - 1) * 100) if p and y else None
        v = val.get(s["code"], {})
        s.update({"pe": v.get("pe"), "yield": v.get("yield")})

    # ---- industries
    iw = meta.get("industry_weights", {})
    groups = {}
    for s in stocks:
        groups.setdefault(s["ind"], []).append(s)
    industries = []
    for ind, mem in groups.items():
        mem.sort(key=lambda x: -x["weight"])
        w_est = sum(m["weight"] for m in mem)
        w_off = (iw.get("items") or {}).get(ind)
        chg = [(m["weight"], m["change_pct"]) for m in mem if m["change_pct"] is not None]
        cp = sum(w * c for w, c in chg) / sum(w for w, _ in chg) if chg else None
        weight = w_off if w_off else w_est
        industries.append({
            "id": ind, "name": INDUSTRY.get(ind, (iw.get("names") or {}).get(ind, ind)),
            "weight": r2(weight), "official": bool(w_off), "change_pct": r2(cp),
            "contrib": r2(weight * cp / 100, 3) if cp is not None else None,
            "stocks": [{k: m[k] for k in ("code", "name", "weight", "est", "price", "change_pct", "pe", "yield")}
                       for m in mem],
        })
    industries.sort(key=lambda x: -(x["weight"] or 0))

    # valuation (weighted, harmonic PE)
    ey = [(s["weight"], 1 / s["pe"]) for s in stocks if s.get("pe")]
    pe = sum(w for w, _ in ey) / sum(w * e for w, e in ey) if ey else None
    yl = [(s["weight"], s["yield"]) for s in stocks if s.get("yield") is not None]
    dy = sum(w * y for w, y in yl) / sum(w for w, _ in yl) if yl else None

    # ---- TAIEX / 0050 series incl. today
    quotes = load_json("quotes.json", {})
    tx_now = next((i for i in quotes.get("indices", []) if i.get("code") == "TAIEX"), {})
    tx = series(lh, "TAIEX")
    if tx_now.get("price") and tx_now.get("time"):
        d = tx_now["time"][:10]
        tx = [x for x in tx if x[0] != d] + [[d, tx_now["price"]]]
    e = series(lh, "0050")
    q50 = live.get("0050") or {}
    if q50.get("price") and q50.get("time"):
        d = q50["time"][:10]
        e = [x for x in e if x[0] != d] + [[d, q50["price"]]]
    tc = [c for _, c in tx]
    ec = [c for _, c in e]
    dates = [d for d, _ in tx]

    update_flows(lh, dates[-25:], budget=60 if force else 8)

    res = {"updated": now_iso(), "disclaimer": DISCLAIMER}
    if len(tc) < 260:
        log("not enough TAIEX history:", len(tc))
        res.update({k: old.get(k) for k in ("thermo", "signals", "stats", "levels", "trend", "advice", "etf")
                    if old.get(k) is not None})
    else:
        price = tc[-1]
        ma20, ma60, ma240 = sma(tc, 20), sma(tc, 60), sma(tc, 240)
        r = rsi(tc)
        bias60 = (price / ma60 - 1) * 100
        temps, bias_sample = price_temp_series(tc)
        hi52, lo52 = max(tc[-250:]), min(tc[-250:])
        pos52 = (price - lo52) / (hi52 - lo52) * 100 if hi52 > lo52 else 50

        fdates = [d for d in dates[-20:] if d in lh.get("foreign", {})]
        f20 = sum(lh["foreign"][d] for d in fdates)
        f5 = sum(lh["foreign"][d] for d in fdates[-5:])
        mdates = [d for d in dates[-21:] if d in lh.get("margin", {})]
        m_chg = ((lh["margin"][mdates[-1]] / lh["margin"][mdates[0]] - 1) * 100) if len(mdates) >= 10 else None

        comps = [
            {"key": "rsi", "name": "RSI(14)", "display": f"{r:.0f}", "score": clamp(r),
             "note": "70 以上代表短線漲多、30 以下代表超賣"},
            {"key": "bias", "name": "季線乖離", "display": f"{bias60:+.1f}%", "score": pct_rank(bias_sample, bias60),
             "note": "加權指數離 60 日均線多遠；在過去 5 年的百分位越高越熱"},
            {"key": "pos", "name": "52 週位置", "display": f"{pos52:.0f}%", "score": clamp(pos52),
             "note": "目前點位在一年高低區間的位置"},
        ]
        if pe:
            comps.append({"key": "pe", "name": "0050 本益比", "display": f"{pe:.1f} 倍",
                          "score": clamp((pe - 12) / (24 - 12) * 100),
                          "note": "成分股加權本益比；12 倍以下偏便宜、24 倍以上偏貴（經驗區間）"})
        if fdates:
            comps.append({"key": "foreign", "name": "外資 20 日買賣超", "display": f"{f20:+,.0f} 億",
                          "score": clamp(50 + f20 / 60),
                          "note": "外資大買推升熱度，大賣代表資金退潮"})
        if m_chg is not None:
            comps.append({"key": "margin", "name": "融資 20 日增減", "display": f"{m_chg:+.1f}%",
                          "score": clamp(50 + m_chg * 5),
                          "note": "融資快速增加代表散戶槓桿升溫"})
        for c in comps:
            c["score"] = round(c["score"])
        score = round(sum(c["score"] for c in comps) / len(comps))
        lv, label = level_of(score)

        # trend
        up = price > ma60 and ma60 > ma240
        down = price < ma60 and ma60 < ma240
        if up:
            trend = ("bull", "多頭格局", "指數在季線之上、季線高於年線，中長期趨勢向上。")
        elif down:
            trend = ("bear", "空頭格局", "指數在季線之下、季線低於年線，中長期趨勢偏弱。")
        elif price > ma240:
            trend = ("range_up", "盤整（年線之上）", "仍守住年線，長線未轉空，但季線方向不明。")
        else:
            trend = ("range_down", "盤整（年線之下）", "跌破年線，長線轉弱，需等待重新站回。")

        if trend[0] == "bull" and score >= 75:
            adv = ("不追高，等拉回", "多頭但溫度過熱，短線回檔機率偏高；單筆宜等拉回季線附近再分批，定期定額可續扣。")
        elif trend[0] == "bull":
            adv = ("可分批／定期定額", "趨勢向上且未過熱，適合定期定額或分批買進，避免一次重壓。")
        elif trend[0] == "bear" and score < 30:
            adv = ("小額分批、保留現金", "空頭中但已明顯超跌，歷史上常是長線布局區，但可能續跌，宜小額分批並保留資金。")
        elif trend[0] == "bear":
            adv = ("觀望為主", "空頭格局且未見超跌，單筆宜觀望；定期定額者可續扣以攤平成本。")
        elif score >= 70:
            adv = ("謹慎，等拉回", "盤整中溫度偏高，追價風險大，等待回檔再分批。")
        elif score <= 35:
            adv = ("可留意分批機會", "盤整中溫度偏低，可開始小額分批。")
        else:
            adv = ("中性，定期定額", "沒有明顯過熱或超跌訊號，維持定期定額紀律即可。")

        # signals
        streak = 0
        for i in range(len(tc) - 1, 0, -1):
            if tc[i] > tc[i - 1]:
                streak += 1
            else:
                break
        ma20s = [sma(tc[:i], 20) for i in range(len(tc) - 4, len(tc) + 1)]
        ma60s = [sma(tc[:i], 60) for i in range(len(tc) - 4, len(tc) + 1)]
        dead = any(ma20s[k - 1] >= ma60s[k - 1] and ma20s[k] < ma60s[k] for k in range(1, len(ma20s)))
        sell_streak = 0
        for d in reversed(fdates):
            if lh["foreign"][d] < 0:
                sell_streak += 1
            else:
                break
        dd_from_high = (price / hi52 - 1) * 100
        signals = [
            {"name": "RSI 過熱（>70）", "on": r > 70, "desc": f"目前 {r:.0f}"},
            {"name": "季線正乖離過大（>8%）", "on": bias60 > 8, "desc": f"目前 {bias60:+.1f}%"},
            {"name": "連續上漲 5 天以上", "on": streak >= 5, "desc": f"目前連漲 {streak} 天"},
            {"name": "跌破月線", "on": price < ma20, "desc": f"月線 {ma20:,.0f}"},
            {"name": "月線下彎穿過季線（死亡交叉）", "on": dead, "desc": "近 5 日內"},
            {"name": "跌破年線", "on": price < ma240, "desc": f"年線 {ma240:,.0f}"},
            {"name": "外資連續賣超 3 天以上", "on": sell_streak >= 3, "desc": f"連賣 {sell_streak} 天" if fdates else "無資料"},
            {"name": "融資 20 日增加 > 5%", "on": (m_chg or 0) > 5, "desc": f"{m_chg:+.1f}%" if m_chg is not None else "無資料"},
            {"name": "距一年高點跌逾 10%（修正）", "on": dd_from_high < -10, "desc": f"{dd_from_high:+.1f}%"},
        ]

        stats = {"temp_price": round(temps[-1]), "band": 7.5, "years": round(len(tc) / 250, 1)}
        stats.update(forward_stats(tc, temps, temps[-1]))

        levels = [
            {"name": "月線（20日）", "value": r2(ma20, 0)},
            {"name": "季線（60日）", "value": r2(ma60, 0)},
            {"name": "年線（240日）", "value": r2(ma240, 0)},
            {"name": "一年高點", "value": r2(hi52, 0)},
            {"name": "一年低點", "value": r2(lo52, 0)},
        ]
        etf = {"price": ec[-1] if ec else None}
        if len(ec) >= 2:
            p0 = q50.get("prev_close") or ec[-2]
            etf.update({
                "change": r2(ec[-1] - p0), "change_pct": r2((ec[-1] / p0 - 1) * 100),
                "ma20": r2(sma(ec, 20)), "ma60": r2(sma(ec, 60)), "ma240": r2(sma(ec, 240)),
                "rsi": r2(rsi(ec), 0), "pe": r2(pe, 1), "yield": r2(dy),
                "ret_1y": r2((ec[-1] / ec[-251] - 1) * 100) if len(ec) > 251 else None,
                "history": e[-250:],
            })
        res.update({
            "taiex": {"price": price, "rsi": r2(r, 0), "bias60": r2(bias60), "pos52": r2(pos52, 0)},
            "thermo": {"score": score, "level": lv, "label": label, "components": comps},
            "trend": {"key": trend[0], "label": trend[1], "desc": trend[2]},
            "advice": {"title": adv[0], "text": adv[1]},
            "signals": signals, "stats": stats, "levels": levels, "etf": etf,
            "flows": {"foreign_5d": r2(f5, 0), "foreign_20d": r2(f20, 0), "margin_chg20": r2(m_chg),
                      "foreign_series": [[d, lh["foreign"][d]] for d in fdates]},
        })

    res["industries"] = industries
    res["meta"] = {"industry_weight_date": iw.get("date"), "constituents_note":
                   "成分股依上市公司市值前 50 大估算，前十大權重採元大公告（經 Yahoo 股市），"
                   "其餘依市值比例推估，可能與實際持股略有差異。"}

    # ---- news (refresh at most every 40 min)
    old_news = old.get("news") or {}
    fresh = False
    try:
        last = dt.datetime.fromisoformat(old_news.get("updated"))
        fresh = (dt.datetime.now(TZ) - last).total_seconds() < 40 * 60
    except Exception:
        pass
    if fresh and not force:
        res["news"] = old_news
    else:
        oldt = {t["id"]: t for t in old_news.get("topics", [])}
        topics = []
        for tid, label, q in MACRO_TOPICS:
            topics.append({"id": tid, "label": label, "kind": "macro", "q": q})
        for ind in industries:
            if (ind["weight"] or 0) < 1:
                continue
            names = [s["name"] for s in ind["stocks"][:2]]
            q = INDUSTRY_NEWS.get(ind["id"]) or " OR ".join(names)
            topics.append({"id": "ind" + ind["id"], "label": ind["name"], "kind": "industry", "q": q})
        out = []
        for t in topics:
            try:
                items = google_news(t["q"], 10)
            except Exception as ex:
                log("news", t["id"], "failed:", ex)
                items = oldt.get(t["id"], {}).get("items", [])
            out.append({"id": t["id"], "label": t["label"], "kind": t["kind"], "items": items})
            time.sleep(0.5)
        res["news"] = {"updated": now_iso(), "topics": out}

    save_json("longhist.json", lh)
    save_json("etf_meta.json", meta)
    return res
