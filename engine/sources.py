"""Piyasa verisi kaynakları: Yahoo (birincil), Coinbase, gold-api (spot baz),
Frankfurter (günlük FX), Stooq (günlük yedek). Tümü anahtarsız gerçek veri."""
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from util import get_json, http_get, closed_bars
from indicators import ema


class SourceError(Exception):
    pass


def yahoo_bars(symbol, interval, rng):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol, safe="") + f"?interval={interval}&range={rng}")
    data = get_json(url, timeout=20)
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise SourceError(f"yahoo: sonuç yok ({symbol})")
    r = res[0]
    meta = r.get("meta") or {}
    ts = r.get("timestamp") or []
    q = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []
    bars = []
    for i, t in enumerate(ts):
        if i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes):
            continue
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        if o is None or h is None or l is None or c is None:
            continue
        v = vols[i] if i < len(vols) and vols[i] is not None else 0.0
        bars.append({"t": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)})
    if len(bars) < 30:
        raise SourceError(f"yahoo: az bar ({symbol}, {len(bars)})")
    price = meta.get("regularMarketPrice")
    if price is None:
        price = bars[-1]["c"]
    return {"bars": bars, "price": float(price),
            "meta": {"symbol": symbol,
                     "name": meta.get("shortName") or meta.get("longName") or symbol,
                     "currency": meta.get("currency"),
                     "exchange": meta.get("fullExchangeName")}}


def coinbase_bars(product, granularity=3600):
    url = f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={int(granularity)}"
    rows = get_json(url, timeout=20)
    bars = []
    for row in rows or []:
        try:
            t, lo, hi, op, cl, vol = row[:6]
            bars.append({"t": int(t), "o": float(op), "h": float(hi), "l": float(lo), "c": float(cl), "v": float(vol)})
        except Exception:  # noqa: BLE001
            continue
    bars.sort(key=lambda b: b["t"])
    if len(bars) < 30:
        raise SourceError(f"coinbase: az bar ({product}, {len(bars)})")
    return bars


def frankfurter_bars(base, quote, days=700):
    end = date.today()
    start = end - timedelta(days=days)
    url = f"https://api.frankfurter.dev/v1/{start.isoformat()}..{end.isoformat()}?base={base}&symbols={quote}"
    data = get_json(url, timeout=22)
    rates = data.get("rates") or {}
    bars = []
    for d, r in sorted(rates.items()):
        v = r.get(quote)
        if v is None:
            continue
        try:
            ts = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            v = float(v)
        except Exception:  # noqa: BLE001
            continue
        bars.append({"t": ts, "o": v, "h": v, "l": v, "c": v, "v": 0.0})
    if len(bars) < 30:
        raise SourceError(f"frankfurter: az bar ({base}/{quote}, {len(bars)})")
    return bars


def stooq_daily(symbol):
    url = "https://stooq.com/q/d/l/?s=" + urllib.parse.quote(symbol) + "&i=d"
    txt = http_get(url, timeout=22)
    lines = txt.strip().splitlines()
    if len(lines) < 30 or not lines[0].lower().startswith("date"):
        raise SourceError(f"stooq: beklenmeyen yanıt ({symbol})")
    bars = []
    for ln in lines[1:]:
        p = ln.split(",")
        if len(p) < 5:
            continue
        try:
            ts = int(datetime.strptime(p[0], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            o, h, l, c = float(p[1]), float(p[2]), float(p[3]), float(p[4])
            v = float(p[5]) if len(p) > 5 and p[5] not in ("", "-") else 0.0
        except Exception:  # noqa: BLE001
            continue
        if min(o, h, l, c) <= 0:
            continue
        bars.append({"t": ts, "o": o, "h": h, "l": l, "c": c, "v": v})
    if len(bars) < 30:
        raise SourceError(f"stooq: az bar ({symbol}, {len(bars)})")
    return bars


def goldapi_spot(symbol):
    d = get_json("https://api.gold-api.com/price/" + symbol, timeout=15)
    return {"price": float(d["price"]), "updated": d.get("updatedAt")}


def resample(bars, sec):
    out = []
    cur = None
    for b in bars:
        k = (b["t"] // sec) * sec
        if cur is None or cur["t"] != k:
            if cur:
                out.append(cur)
            cur = {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b.get("v", 0.0)}
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
            cur["v"] += b.get("v", 0.0)
    if cur:
        out.append(cur)
    return out


def load_market(inst, now, diag):
    log = {"sources": [], "warnings": []}
    market = None
    try:
        d1 = yahoo_bars(inst["yahoo"], "1d", "2y")
        h1 = yahoo_bars(inst["yahoo"], "1h", "3mo")
        log["sources"].append("yahoo")
        market = {"d1": d1["bars"], "h1": h1["bars"], "price": h1["price"],
                  "meta": h1["meta"], "source": "yahoo"}
    except Exception as e:  # noqa: BLE001
        log["warnings"].append("yahoo: " + str(e)[:120])
    alt = inst.get("alt") or {}
    kind = alt.get("kind")
    if market is None:
        if kind == "coinbase":
            try:
                h1b = coinbase_bars(alt["symbol"], 3600)
                d1b = coinbase_bars(alt["symbol"], 86400)
                market = {"d1": d1b, "h1": h1b, "price": h1b[-1]["c"],
                          "meta": {"symbol": alt["symbol"]}, "source": "coinbase"}
                log["sources"].append("coinbase")
            except Exception as e:  # noqa: BLE001
                log["warnings"].append("coinbase: " + str(e)[:120])
        if market is None and kind == "frankfurter":
            try:
                d1b = frankfurter_bars(alt["base"], alt["quote"], 700)
                market = {"d1": d1b, "h1": None, "price": d1b[-1]["c"],
                          "meta": {"symbol": alt["base"] + alt["quote"]}, "source": "frankfurter"}
                log["sources"].append("frankfurter")
            except Exception as e:  # noqa: BLE001
                log["warnings"].append("frankfurter: " + str(e)[:120])
        if market is None and alt.get("stooq"):
            try:
                d1b = stooq_daily(alt["stooq"])
                market = {"d1": d1b, "h1": None, "price": d1b[-1]["c"],
                          "meta": {"symbol": alt["stooq"]}, "source": "stooq"}
                log["sources"].append("stooq")
            except Exception as e:  # noqa: BLE001
                log["warnings"].append("stooq: " + str(e)[:120])
    if market is None:
        raise SourceError("veri alınamadı: " + "; ".join(log["warnings"]))
    market["d1"] = closed_bars(market["d1"], 86400, now)
    if market.get("h1"):
        market["h1"] = closed_bars(market["h1"], 3600, now)
        market["h4"] = resample(market["h1"], 4 * 3600)
    else:
        market["h4"] = None
    # Altın/gümüş: vadeli veriyi canlı spot fiyata hizala (baz düzeltmesi)
    if kind == "goldapi" and market.get("h1"):
        try:
            spot = goldapi_spot(alt["symbol"])
            last = market["price"]
            off = spot["price"] - last
            if 0 < abs(off) < last * 0.03:
                for key in ("d1", "h4", "h1"):
                    for b in market.get(key) or []:
                        for f in ("o", "h", "l", "c"):
                            b[f] += off
                market["price"] = spot["price"]
                log["basis_offset"] = round(off, 4)
                log["warnings"].append(f"Spot baz düzeltmesi uygulandı: {off:+.2f} (vadeli → spot)")
            elif abs(off) >= last * 0.03:
                log["warnings"].append(f"Spot baz farkı çok büyük ({off:+.2f}); düzeltme yapılmadı")
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("spot fiyat alınamadı: " + str(e)[:100])
    market["log"] = log
    return market


def load_context(now, diag):
    ctx = {"dxy": None, "dxy_dir": 0, "dxy_ema20": None, "dxy_ema50": None, "dxy_ok": False,
           "vix": None, "vix_chg": None, "tnx": None, "news": [],
           "regime_out": {}, "sources_out": {}, "notes": []}
    try:
        d = yahoo_bars("DX-Y.NYB", "1d", "6mo")
        bars = closed_bars(d["bars"], 86400, now)
        cs = [b["c"] for b in bars]
        e20 = ema(cs, 20)[-1] if cs else None
        e50 = ema(cs, 50)[-1] if cs else None
        ctx["dxy"] = round(d["price"], 3)
        ctx["dxy_ema20"] = round(e20, 3) if e20 else None
        ctx["dxy_ema50"] = round(e50, 3) if e50 else None
        if e20 is not None and e50 is not None:
            ctx["dxy_dir"] = 1 if e20 > e50 else -1
        ctx["dxy_ok"] = True
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("bağlam dxy: " + repr(e)[:160])
    try:
        v = yahoo_bars("^VIX", "1d", "3mo")
        vb = closed_bars(v["bars"], 86400, now)
        prev_c = vb[-1]["c"] if vb else None
        ctx["vix"] = round(v["price"], 2)
        if prev_c:
            ctx["vix_chg"] = round((v["price"] - prev_c) / prev_c * 100.0, 1)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("bağlam vix: " + repr(e)[:160])
    try:
        t = yahoo_bars("^TNX", "1d", "3mo")
        ctx["tnx"] = round(t["price"], 2)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("bağlam tnx: " + repr(e)[:160])
    # Ekonomik takvim (bu hafta + gelecek hafta, yüksek/orta etkili)
    events = []
    for u in ("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
              "https://nfs.faireconomy.media/ff_calendar_nextweek.json"):
        try:
            raw = get_json(u, timeout=22)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append("haber: " + repr(e)[:120])
            continue
        for ev in raw or []:
            try:
                ts = int(datetime.fromisoformat(ev.get("date")).timestamp())
            except Exception:  # noqa: BLE001
                continue
            impact = (ev.get("impact") or "").lower()
            if impact not in ("high", "medium"):
                continue
            if ts < now - 3600 or ts > now + 3 * 86400:
                continue
            events.append({"t": ts, "title": ev.get("title"), "country": ev.get("country"),
                            "impact": impact, "forecast": ev.get("forecast") or "",
                            "previous": ev.get("previous") or ""})
    seen = set()
    dedup = []
    for e in sorted(events, key=lambda x: x["t"]):
        k = (e["t"], e["title"])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(e)
    ctx["news"] = dedup
    regime = "karışık"
    if ctx["vix"] is not None:
        if ctx["vix"] < 18:
            regime = "risk-on (iştah açık)"
        elif ctx["vix"] > 25:
            regime = "risk-off (savunmacı)"
    ctx["regime_out"] = {
        "dxy": ctx["dxy"], "dxy_dir": ctx["dxy_dir"], "dxy_ema20": ctx["dxy_ema20"],
        "dxy_ema50": ctx["dxy_ema50"], "vix": ctx["vix"], "vix_chg": ctx["vix_chg"],
        "tnx": ctx["tnx"], "risk": regime,
    }
    ctx["sources_out"] = {"yahoo": True, "dxy": ctx["dxy_ok"],
                          "vix": ctx["vix"] is not None, "tnx": ctx["tnx"] is not None,
                          "news": len(ctx["news"])}
    return ctx
