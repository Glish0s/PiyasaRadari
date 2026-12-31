"""Piyasa verisi kaynakları.

Birincil (kripto dışı): **TradingView** — kullanıcının grafikte gördüğü OANDA/BINANCE/TVC
sembollerinin canlıya yakın mumları (WebSocket, `engine/tvws.py`); H1 + D1 birlikte gelir.
Kripto: Binance kline (TradingView'daki BINANCE grafiğiyle aynı borsa, canlıya yakın).
Yedekler: Yahoo Finance chart API (gecikmeli ~10-15 dk; query1 + query2, çerezli, tempolu,
429'da bekleyip yeniden dener; art arda 429 gelirse bu tarama için hızlıca devre dışı kalır),
Twelve Data (isteğe bağlı ücretsiz anahtar), Coinbase (PAXG altın token, BTC, ETH),
Frankfurter (günlük FX), Stooq (günlük), gold-api (altın/gümüş canlı spot → baz düzeltmesi).
`fine_bars`: sinyali ilerletmek için 15 dakikalık barlar (aynı kaynağın ince verisi).
H1 verisi hiçbir kaynaktan gelmezse "düşük çözünürlük" moduna düşer (günlük barlar; A+ verilmez).
Haber takvimi: TradingView ekonomik takvimi (`newscal`, canlı + geçmiş test ortak, birincil) →
Forex Factory haftalık JSON (haftada bir erişilebilir; yedek) → son başarılı Forex Factory
yanıtı (`state/ff_calendar_cache.json`); kaynak hatası taramayı hata saymaz, yalnız hepsi
başarısız olursa `diag["warnings"]`e not düşülür."""
import os
import time
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from util import get_json, http_get, closed_bars, warm_cookies, read_json, write_json
import tvws


class SourceError(Exception):
    pass


_YH = {"fails": 0, "opened": False, "last": 0.0}
_TV = {"fails": 0}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEWS_FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
NEWS_CACHE = "ff_calendar_cache.json"


def _yh_request(path):
    """Yahoo chart isteği: query1 → query2, tempo + 429 bekleme + devre kesici."""
    if _YH["fails"] >= 3:
        raise SourceError("art arda 429 (bu taramada atlandı)")
    if not _YH["opened"]:
        _YH["opened"] = True
        warm_cookies()
    last = None
    for host, att in (("https://query1.finance.yahoo.com", 2),
                      ("https://query2.finance.yahoo.com", 1)):
        for a in range(att):
            gap = time.time() - _YH["last"]
            if gap < 1.1:
                time.sleep(1.1 - gap + 0.15 * a)
            _YH["last"] = time.time()
            try:
                data = get_json(host + path, timeout=20, retries=0,
                                headers={"Referer": "https://finance.yahoo.com/"})
                _YH["fails"] = 0
                return data
            except urllib.error.HTTPError as e:
                last = e
                if getattr(e, "code", 0) == 429:
                    time.sleep(2.5 + 2.5 * a)
                    continue
                raise SourceError(f"HTTP {getattr(e, 'code', '?')}")
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.6)
    _YH["fails"] += 1
    if getattr(last, "code", None) == 429:
        raise SourceError("HTTP 429 (rate limit)")
    raise SourceError(str(last)[:110])


def yahoo_bars(symbol, interval, rng):
    path = ("/v8/finance/chart/" + urllib.parse.quote(symbol, safe="")
            + f"?interval={interval}&range={rng}")
    data = _yh_request(path)
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise SourceError(f"sonuç yok ({symbol})")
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
        raise SourceError(f"az bar ({symbol}, {len(bars)})")
    price = meta.get("regularMarketPrice")
    if price is None:
        price = bars[-1]["c"]
    return {"bars": bars, "price": float(price),
            "meta": {"symbol": symbol,
                     "name": meta.get("shortName") or meta.get("longName") or symbol,
                     "currency": meta.get("currency"),
                     "exchange": meta.get("fullExchangeName")}}


def twelvedata_bars(symbol, interval, outputsize, key):
    url = ("https://api.twelvedata.com/time_series?symbol=" + urllib.parse.quote(symbol, safe="")
           + f"&interval={interval}&outputsize={int(outputsize)}&timezone=UTC&apikey="
           + urllib.parse.quote(key))
    data = get_json(url, timeout=25, retries=1)
    if not isinstance(data, dict) or data.get("status") != "ok" or not data.get("values"):
        msg = ""
        if isinstance(data, dict):
            msg = str(data.get("message") or data.get("status") or "")
        raise SourceError("twelvedata: " + (msg or "boş yanıt")[:120])
    bars = []
    for v in data.get("values") or []:
        try:
            ts = int(datetime.strptime(str(v.get("datetime"))[:19], "%Y-%m-%d %H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp())
            bars.append({"t": ts, "o": float(v["open"]), "h": float(v["high"]),
                         "l": float(v["low"]), "c": float(v["close"]),
                         "v": float(v.get("volume") or 0)})
        except Exception:  # noqa: BLE001
            continue
    bars.sort(key=lambda b: b["t"])
    if len(bars) < 30:
        raise SourceError(f"twelvedata: az bar ({symbol}, {len(bars)})")
    return bars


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


def binance_bars(symbol, interval="1h", limit=720):
    """Binance halka açık kline verisi — TradingView'daki BINANCE grafiğiyle aynı borsa.
    data-api.binance.vision (coğrafi engelsiz, salt piyasa verisi) → api.binance.com."""
    last = None
    for host in ("https://data-api.binance.vision", "https://api.binance.com"):
        try:
            url = (host + "/api/v3/klines?symbol=" + urllib.parse.quote(str(symbol), safe="")
                   + "&interval=" + urllib.parse.quote(str(interval), safe="")
                   + "&limit=" + str(int(limit)))
            rows = get_json(url, timeout=20, retries=1)
            bars = []
            for row in rows or []:
                try:
                    bars.append({"t": int(row[0]) // 1000, "o": float(row[1]), "h": float(row[2]),
                                 "l": float(row[3]), "c": float(row[4]), "v": float(row[5])})
                except Exception:  # noqa: BLE001
                    continue
            bars.sort(key=lambda b: b["t"])
            if len(bars) < 30:
                raise SourceError(f"binance: az bar ({symbol}, {len(bars)})")
            return bars
        except Exception as e:  # noqa: BLE001
            last = e
    raise SourceError("binance: " + str(last)[:110])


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
    txt = http_get(url, timeout=22, retries=1)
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
    d = get_json("https://api.gold-api.com/price/" + symbol, timeout=15, retries=1)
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


def _apply_basis(market, spot_symbol, log):
    """Vadeli/proxy fiyatları canlı spot fiyata hizala (tüm OHLC kaydırılır)."""
    try:
        spot = goldapi_spot(spot_symbol)
    except Exception as e:  # noqa: BLE001
        log["warnings"].append("spot baz fiyatı alınamadı: " + str(e)[:100])
        return
    last = float(market.get("src_price") or market["price"])
    off = spot["price"] - last
    if 0 < abs(off) < last * 0.03:
        seen = set()
        for key in ("d1", "h4", "h1", "m30", "m15"):
            for b in market.get(key) or []:
                if id(b) in seen:
                    continue
                seen.add(id(b))
                for f in ("o", "h", "l", "c"):
                    b[f] += off
        market["price"] = spot["price"]
        # anlık fiyat referansı da aynı (spot) çerçeveye çekilir (kaynak TV olsa bile tutarlı kalsın)
        market["tv_price"] = round(float(spot["price"]), 6)
        log["basis_offset"] = round(off, 4)
        log["warnings"].append(f"Spot baz düzeltmesi uygulandı: {off:+.2f} (kaynak → canlı spot)")
    elif abs(off) >= last * 0.03:
        log["warnings"].append(f"Spot baz farkı çok büyük ({off:+.2f}); düzeltme yapılmadı")


def tv_quote(tv_symbol):
    """TradingView scanner'dan anlık fiyat (kullanıcının gördüğü grafikle aynı besleme)."""
    if not tv_symbol:
        return None
    url = ("https://scanner.tradingview.com/symbol?symbol=" +
           urllib.parse.quote(str(tv_symbol), safe="") +
           "&fields=close,open,high,low,volume")
    d = get_json(url, timeout=15, retries=1, headers={
        "Origin": "https://www.tradingview.com",
        "Referer": "https://www.tradingview.com/",
    })
    if not isinstance(d, dict) or d.get("close") is None:
        return None
    return {"price": float(d["close"]), "open": d.get("open"), "high": d.get("high"),
            "low": d.get("low"), "volume": d.get("volume")}


def _tv_bars(tv_symbol, resolution, count):
    """TradingView mumları (canlıya yakın) — art arda hata olursa bu taramada atlanır."""
    if not tv_symbol:
        raise SourceError("tv sembolü yok")
    if _TV["fails"] >= 2:
        raise SourceError("art arda hata (bu taramada atlandı)")
    try:
        bars = tvws.tv_bars(tv_symbol, resolution, count)
        _TV["fails"] = 0
        return bars
    except Exception as e:  # noqa: BLE001
        _TV["fails"] += 1
        raise SourceError(str(e)[:190])


def fine_bars(inst, now, prefer=None, offset=0.0):
    """Sinyal ilerletme için 15 dakikalık barlar (ince yol) — **TradingView önce**.

    Sıra: Binance kripto → TradingView 15 dk (kullanıcının grafiğiyle aynı, canlıya yakın)
    → Coinbase PAXG → Yahoo 15m (gecikmeli yedek). Yahoo'nun ~10-15 dk gecikmesi yüzden
    "girişe değmeden TP1 görüldü" (yanlış kaçtı) bildirimleri oluyordu; önce TV denenir.
    `offset`: taramanın baz düzeltmesi (`log.basis_offset`). İnce barlar **aynı kaynaktan**
    geldiyse (prefer == kaynak) aynı kaydırma uygulanır; farklı kaynaktan (ör. tarama Yahoo
    vadeli, ince bar TV spot) geldiyse kaydırılmaz — yoksa vadeli/spot farkı iki kez karışırdı."""
    inst = inst or {}
    tv_sym = str(inst.get("tv") or "")
    alt = inst.get("alt") or {}
    bars = None
    src = None
    if tv_sym.upper().startswith("BINANCE:"):
        try:
            bars = binance_bars(tv_sym.split(":", 1)[1], "15m", 400)
            src = "binance"
        except Exception:  # noqa: BLE001
            bars = None
    if bars is None and tv_sym and not tv_sym.upper().startswith("BINANCE:"):
        try:
            bars = _tv_bars(tv_sym, "15", 300)
            src = "tradingview"
        except Exception:  # noqa: BLE001
            bars = None
    if bars is None and alt.get("kind") == "coinbase" and alt.get("symbol"):
        try:
            bars = coinbase_bars(alt["symbol"], 900)
            src = "coinbase-paxg" if str(alt.get("symbol", "")).startswith("PAXG") else "coinbase"
        except Exception:  # noqa: BLE001
            bars = None
    if bars is None and inst.get("yahoo"):
        try:
            bars = yahoo_bars(inst["yahoo"], "15m", "5d")["bars"]
            src = "yahoo"
        except Exception:  # noqa: BLE001
            bars = None
    if not bars:
        return []
    off = float(offset or 0.0)
    if off and prefer and src == str(prefer):
        bars = [dict(b, o=b["o"] + off, h=b["h"] + off, l=b["l"] + off, c=b["c"] + off)
                for b in bars]
    return closed_bars(bars, 900, now)


def load_market(inst, now, diag, cfg):
    log = {"sources": [], "warnings": []}
    market = None
    # 0) Kripto: Binance — TradingView'daki BINANCE grafiğiyle aynı borsa ve aynı fitiller
    tv_sym = str(inst.get("tv") or "")
    if tv_sym.upper().startswith("BINANCE:"):
        try:
            bsym = tv_sym.split(":", 1)[1]
            h1b = binance_bars(bsym, "1h", 720)
            d1b = binance_bars(bsym, "1d", 400)
            log["sources"].append("binance")
            market = {"d1": d1b, "h1": h1b, "price": h1b[-1]["c"],
                      "meta": {"symbol": bsym, "exchange": "BINANCE"}, "source": "binance"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("binance: " + str(e)[:120])
    # 0.5) TradingView (canlıya yakın; kullanıcının grafiğiyle aynı mumlar)
    if market is None and tv_sym:
        try:
            h1b = _tv_bars(tv_sym, "60", 300)
            d1b = _tv_bars(tv_sym, "D", 400)
            log["sources"].append("tradingview")
            market = {"d1": d1b, "h1": h1b, "price": h1b[-1]["c"],
                      "meta": {"symbol": tv_sym}, "source": "tradingview"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("tradingview: " + str(e)[:220])
    # 1) Yahoo (yedek; gecikmeli ~10-15 dk — TradingView başarısız olursa)
    if market is None:
        try:
            h1 = yahoo_bars(inst["yahoo"], "1h", "3mo")
            d1 = yahoo_bars(inst["yahoo"], "1d", "2y")
            log["sources"].append("yahoo")
            market = {"d1": d1["bars"], "h1": h1["bars"], "price": h1["price"],
                      "meta": h1["meta"], "source": "yahoo"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("yahoo: " + str(e)[:120])
    alt = inst.get("alt") or {}
    kind = alt.get("kind")
    # 2) Twelve Data (isteğe bağlı ücretsiz anahtar)
    key = (cfg or {}).get("twelvedata_key") or ""
    if market is None and key and inst.get("td"):
        try:
            h1b = twelvedata_bars(inst["td"], "1h", 1500, key)
            d1b = twelvedata_bars(inst["td"], "1d", 700, key)
            log["sources"].append("twelvedata")
            market = {"d1": d1b, "h1": h1b, "price": h1b[-1]["c"],
                      "meta": {"symbol": inst["td"]}, "source": "twelvedata"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("twelvedata: " + str(e)[:120])
    # 3) Coinbase (kripto + PAXG altın tokeni)
    if market is None and kind == "coinbase":
        try:
            h1b = coinbase_bars(alt["symbol"], 3600)
            d1b = coinbase_bars(alt["symbol"], 86400)
            src = "coinbase-paxg" if str(alt.get("symbol", "")).startswith("PAXG") else "coinbase"
            log["sources"].append(src)
            market = {"d1": d1b, "h1": h1b, "price": h1b[-1]["c"],
                      "meta": {"symbol": alt["symbol"]}, "source": src}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("coinbase: " + str(e)[:120])
    # 4) Frankfurter (günlük FX)
    if market is None and kind == "frankfurter":
        try:
            d1b = frankfurter_bars(alt["base"], alt["quote"], 700)
            log["sources"].append("frankfurter")
            market = {"d1": d1b, "h1": None, "price": d1b[-1]["c"],
                      "meta": {"symbol": alt["base"] + alt["quote"]}, "source": "frankfurter"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("frankfurter: " + str(e)[:120])
    # 5) Stooq (günlük)
    if market is None and alt.get("stooq"):
        try:
            d1b = stooq_daily(alt["stooq"])
            log["sources"].append("stooq")
            market = {"d1": d1b, "h1": None, "price": d1b[-1]["c"],
                      "meta": {"symbol": alt["stooq"]}, "source": "stooq"}
        except Exception as e:  # noqa: BLE001
            log["warnings"].append("stooq: " + str(e)[:120])
    if market is None:
        raise SourceError("veri alınamadı: " + "; ".join(log["warnings"]))
    src_last = float(market.get("price") or 0.0)  # kaynağın kendi son fiyatı (baz düzeltmesi için)
    # TradingView fiyatı: kullanıcının grafikle gördüğü anlık fiyat (Yahoo gecikmesi/farkı yerine)
    try:
        tq = tv_quote(inst.get("tv"))
        if tq and tq.get("price"):
            yp = float(market.get("price") or 0.0)
            if yp > 0 and abs(tq["price"] - yp) / yp > 0.001:
                log["warnings"].append(f"tv fiyat farkı: yahoo {yp} → tv {tq['price']}")
            market["tv_price"] = round(float(tq["price"]), 6)
            market["price"] = round(float(tq["price"]), 6)
            log["sources"].append("tv-fiyat")
    except Exception as e:  # noqa: BLE001
        # TradingView'dan zaten mumlar geldiyse (fiyat aynı beslemeden) fiyat uyarısı gürültü olur
        if market.get("source") != "tradingview":
            log["warnings"].append("tv: " + str(e)[:100])
    market["d1"] = closed_bars(market["d1"], 86400, now)
    market["degraded"] = False
    if market.get("h1"):
        market["h1"] = closed_bars(market["h1"], 3600, now)
        market["h4"] = resample(market["h1"], 4 * 3600)
    else:
        # yalnızca günlük veri: düşük çözünürlük modu (A+ verilmez)
        market["h1"] = [dict(b) for b in market["d1"]]
        market["h4"] = [dict(b) for b in market["d1"]]
        market["degraded"] = True
        log["warnings"].append("H1 verisi yok: günlük veriyle düşük çözünürlük modu (A+ verilmez)")
    # 5.5) Alt zaman dilimleri: M15 barları → M30 (M15/M30 konfluensi, parametre çeşitliliği).
    # M15/M30 canlıda TV 15m / Binance 15m / Yahoo 15m; günlük kaynaklarda (frankfurter/stooq) yok.
    m15b = None
    try:
        _src = market.get("source")
        if _src == "binance":
            m15b = binance_bars(str(market["meta"].get("symbol")), "15m", 400)
        elif _src == "tradingview":
            m15b = _tv_bars(str(market["meta"].get("symbol")), "15", 400)
        elif _src == "yahoo":
            m15b = yahoo_bars(inst["yahoo"], "15m", "5d")["bars"]
        elif _src == "twelvedata" and key:
            m15b = twelvedata_bars(inst["td"], "15min", 500, key)
        elif _src in ("coinbase", "coinbase-paxg"):
            m15b = coinbase_bars(alt["symbol"], 900)
    except Exception as e:  # noqa: BLE001
        log["warnings"].append("m15: " + str(e)[:120])
        m15b = None
    if m15b:
        market["m15"] = closed_bars(m15b, 900, now)
        market["m30"] = resample(market["m15"], 1800)
    else:
        market["m15"] = None
        market["m30"] = None
    # 6) Altın/gümüş: canlı spot referansına baz düzeltmesi — YALNIZ yedek (vadeli/proxy) kaynakta.
    #    TradingView barları ve TV anlık fiyatı aynı beslemedir; gold-api spot farkıyla her
    #    taramada tüm geçmişi kaydırmak, sabit sinyal seviyelerini (giriş/SL/TP) oynatıyordu
    #    (31 Ara 2026: XAUUSD'de TP'ye değmeden "TP oldu" hatası). TV kaynağında kaydırma yok.
    spot_sym = inst.get("spot")
    if spot_sym and market.get("h1") and market.get("source") != "tradingview":
        market["src_price"] = src_last
        _apply_basis(market, spot_sym, log)
    market["log"] = log
    return market


def _ff_events(raw):
    """Forex Factory haftalık JSON → yüksek/orta etkili olaylar (pencere süzülmeden)."""
    out = []
    for ev in raw or []:
        if not isinstance(ev, dict):
            continue
        impact = (ev.get("impact") or "").lower()
        if impact not in ("high", "medium"):
            continue
        try:
            ts = int(datetime.fromisoformat(str(ev.get("date"))).timestamp())
        except Exception:  # noqa: BLE001
            continue
        title = str(ev.get("title") or "").strip()
        if not title:
            continue
        out.append({"t": ts, "title": title[:120], "country": ev.get("country") or "",
                    "impact": impact, "forecast": ev.get("forecast") or "",
                    "previous": ev.get("previous") or ""})
    return out


def _news_window(events, now):
    """Olayları pencereye süz (şimdiden 1 sa öncesi → 3 gün sonrası; tekrar yok)."""
    lo = int(now) - 3600
    hi = int(now) + 3 * 86400
    seen = set()
    out = []
    for e in sorted(events or [], key=lambda x: int(x.get("t") or 0)):
        try:
            t = int(e.get("t") or 0)
        except Exception:  # noqa: BLE001
            continue
        if t < lo or t > hi:
            continue
        k = (t, e.get("title"))
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def _tv_news(now):
    """TradingView ekonomik takvimi (newscal; önbellek parçaları dahil) — haber yedeği."""
    try:
        import newscal
        errs = []
        evs = newscal.ensure(ROOT, int(now) - 86400, int(now) + 3 * 86400, errs)
    except Exception:  # noqa: BLE001
        return None
    if not evs and errs:
        return None
    out = []
    for e in evs or []:
        try:
            out.append({"t": int(e["t"]), "title": str(e.get("title") or "")[:120],
                        "country": e.get("country") or "",
                        "impact": "high" if e.get("impact") == "high" else "medium",
                        "forecast": "", "previous": ""})
        except Exception:  # noqa: BLE001
            continue
    return out


def news_calendar(now, diag):
    """Bu haftanın yüksek/orta etkili haber takvimi.

    Sıra: **TradingView ekonomik takvimi** (`newscal`, canlı ve geçmiş testte ortak; parça
    parça önbelleklenir `state/news_calendar.json`) → Forex Factory haftalık JSON (tv
    alınamazsa; 10 dk'da bir denenir) → son başarılı Forex Factory yanıtının önbelleği
    (`state/ff_calendar_cache.json`, en fazla 2 günlük). Kaynak geçici olarak hata verirse
    tarama "hata" saymaz: hiçbiri çalışmazsa `diag["warnings"]`e not düşülür; yedek takvim
    çalıştığında uyarı yazılmaz (rapor "Hatalar ve çözümü" bölümünde her gün aynı uyarı
    çıkmasın diye). Forex Factory GitHub sunucularına 403/429 verebildiği için artık
    birincil kaynak değil. Döner: (olaylar, ok)."""
    # 1) TradingView takvimi (birincil) — canlı taramada da geçmiş testle aynı kaynak
    tv = _tv_news(now)
    if tv is not None:
        return _news_window(tv, now), True
    # 2) TV alınamadı: Forex Factory haftalık JSON (10 dk'da bir denenir)
    path = os.path.join(ROOT, "state", NEWS_CACHE)
    cached = read_json(path, None) or {}
    if not isinstance(cached, dict):
        cached = {}
    try:
        fail_age = int(now) - int(cached.get("fail_at") or 0)
    except Exception:  # noqa: BLE001
        fail_age = 10 ** 9
    err = None
    if not (0 <= fail_age < 600):
        try:
            raw = get_json(NEWS_FF_URL, timeout=15, retries=1)
            events = _ff_events(raw)
            if not events:
                raise SourceError("haber: boş yanıt")
            write_json(path, {"updated": int(now), "events": events})
            return _news_window(events, now), True
        except Exception as e:  # noqa: BLE001
            err = e
            cached = dict(cached)
            cached["fail_at"] = int(now)
            write_json(path, cached)
    # 3) İki canlı kaynak da olmadı: son FF önbelleği (2 güne kadar)
    try:
        age = int(now) - int(cached.get("updated") or 0)
    except Exception:  # noqa: BLE001
        age = 10 ** 9
    if cached.get("events") and 0 <= age <= 2 * 86400:
        diag.setdefault("warnings", []).append(
            "haber: canlı takvim kaynakları yanıt vermedi — son önbellek kullanıldı (%d sa önce)" % (age // 3600))
        return _news_window(cached["events"], now), True
    diag.setdefault("warnings", []).append("haber: takvim alınamadı — " + repr(err)[:110])
    return [], False


def load_context(now, diag):
    ctx = {"dxy": None, "dxy_dir": 0, "dxy_ema20": None, "dxy_ema50": None, "dxy_ok": False,
           "vix": None, "vix_chg": None, "tnx": None, "news": [],
           "regime_out": {}, "sources_out": {}, "notes": []}
    vix_ok = False
    tnx_ok = False
    try:
        d = yahoo_bars("DX-Y.NYB", "1d", "6mo")
        bars = closed_bars(d["bars"], 86400, now)
        cs = [b["c"] for b in bars]
        from indicators import ema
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
        vix_ok = True
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("bağlam vix: " + repr(e)[:160])
    try:
        t = yahoo_bars("^TNX", "1d", "3mo")
        ctx["tnx"] = round(t["price"], 2)
        tnx_ok = True
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("bağlam tnx: " + repr(e)[:160])
    # Ekonomik takvim (bu hafta, yüksek/orta etkili): FF → TradingView → önbellek
    ctx["news"], news_ok = news_calendar(now, diag)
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
    # Panel üst satırı: gerçekte hangi kaynak çalıştı (enstrüman sayıları main'de eklenir)
    ctx["sources_out"] = {"tv": 0, "binance": 0, "market_yahoo": 0,
                          "yahoo": bool(ctx["dxy_ok"] or vix_ok or tnx_ok),
                          "dxy": ctx["dxy_ok"], "vix": vix_ok, "tnx": tnx_ok,
                          "news": len(ctx["news"]), "news_ok": news_ok}
    return ctx
