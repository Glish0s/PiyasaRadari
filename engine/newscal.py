#!/usr/bin/env python3
"""Geçmiş ekonomik takvim — geçmiş test (backtest) için haber penceresi verisi.

Kaynak: TradingView ekonomik takvimi (economic-calendar.tradingview.com/events).
Canlı motor haberleri Forex Factory'nin haftalık JSON'undan alır; Forex Factory
sayfaları GitHub sunucularına 403 verdiği için geçmiş test TradingView takvimini
kullanır (aynı olaylar: NFP, CPI, FOMC/ECB/BOE/BOJ kararları, PMI'lar...).

Önem ölçeği: 1 = yüksek (high), 0 = orta (medium), -1 = düşük.
Sonuç `state/news_calendar.json` içine 14 günlük parçalar hâlinde önbelleklenir
(`chunks`); bir sonraki koşuda yalnız eksik parçalar indirilir.
"""
import datetime as dt
import json
import os
import time

from util import http_get, read_json, write_json

CCYS = {"USD", "EUR", "GBP", "JPY", "AUD", "CAD", "NZD", "CHF"}
COUNTRIES = "US,EU,GB,JP,AU,CA,NZ,CH"
API = "https://economic-calendar.tradingview.com/events"
ANCHOR = 1704067200  # 2024-01-01 00:00 UTC
CHUNK = 14 * 86400
CACHE_NAME = "news_calendar.json"
MAX_ROWS = 2000  # API tek istekte en fazla 2000 satır verir


def _iso(ts):
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _chunk_idx(ts):
    return int((int(ts) - ANCHOR) // CHUNK)


def _parse_iso(s):
    try:
        return int(dt.datetime.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S")
                   .replace(tzinfo=dt.timezone.utc).timestamp())
    except Exception:  # noqa: BLE001
        return 0


def parse_events(payload):
    """TV API yanıtından [(t, ccy, 'H'|'M', başlık)] listesi."""
    out = []
    seen = set()
    rows = (payload or {}).get("result") if isinstance(payload, dict) else payload
    for e in rows or []:
        if not isinstance(e, dict):
            continue
        try:
            imp = e.get("importance")
            if imp == 1 or imp == 1.0:
                im = "H"
            elif imp == 0 or imp == 0.0:
                im = "M"
            else:
                continue
            ccy = str(e.get("currency") or "").upper()
            if ccy not in CCYS:
                continue
            t = _parse_iso(e.get("date"))
            title = str(e.get("title") or e.get("indicator") or "")[:80]
            if t <= 0 or not title:
                continue
            k = (t, ccy, title)
            if k in seen:
                continue
            seen.add(k)
            out.append((t, ccy, im, title))
        except Exception:  # noqa: BLE001
            continue
    return out


def _request(t0, t1, errs, depth=0):
    url = f"{API}?from={_iso(t0)}&to={_iso(t1)}&countries={COUNTRIES}"
    payload = json.loads(http_get(url, timeout=25, retries=2, pause=0.6, headers={
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.tradingview.com",
        "Referer": "https://www.tradingview.com/economic-calendar/",
    }))
    rows = (payload or {}).get("result") or []
    if len(rows) >= MAX_ROWS and depth < 4 and (t1 - t0) > 2 * 86400:
        mid = t0 + (t1 - t0) // 2
        return _request(t0, mid, errs, depth + 1) + _request(mid, t1, errs, depth + 1)
    return parse_events(payload)


def fetch_chunk(idx, errs):
    t0 = ANCHOR + idx * CHUNK
    t1 = t0 + CHUNK
    try:
        return _request(t0, t1, errs)
    except Exception as e:  # noqa: BLE001
        if errs is not None and len(errs) < 6:
            errs.append(f"haber {_iso(t0)[:10]}: " + repr(e)[:100])
        return None


def _save(path, chunks, ev, now):
    write_json(path, {"updated": now, "chunks": sorted(chunks),
                      "events": [[int(t), c, i, n] for (t, c, i, n) in sorted(ev)]}, indent=None)


def ensure(root, start_ts, end_ts, errs, verbose=False):
    """[start_ts, end_ts] aralığının haber olayları:
    [{"t": unix, "country": "USD", "impact": "high"|"medium", "title": ...}] (zaman sıralı)."""
    path = os.path.join(root, "state", CACHE_NAME)
    cache = read_json(path, None) or {}
    chunks = set(int(x) for x in (cache.get("chunks") or []))
    ev = [tuple(x) for x in (cache.get("events") or []) if len(x) == 4]
    c0 = _chunk_idx(start_ts) - 1
    c1 = _chunk_idx(end_ts) + 1
    fetched = 0
    fails = 0
    for idx in range(c0, c1 + 1):
        if idx in chunks:
            continue
        got = fetch_chunk(idx, errs)
        if got is None:
            fails += 1
            if fails >= 4:
                break
            continue
        fails = 0
        ev.extend(got)
        chunks.add(idx)
        fetched += 1
        time.sleep(0.45)
        if fetched % 6 == 0:
            _save(path, chunks, ev, int(time.time()))
    if fetched or not cache:
        _save(path, chunks, ev, int(time.time()))
    if verbose and fetched:
        print(f"haber takvimi: {fetched} parca indirildi, onbellek {len(ev)} olay")
    out = []
    seen = set()
    for (t, c, i, n) in sorted(ev):
        if t < start_ts - 86400 or t > end_ts + 86400:
            continue
        if i not in ("H", "M"):
            continue
        k = (t, c, n)
        if k in seen:
            continue
        seen.add(k)
        out.append({"t": int(t), "country": c, "title": n,
                    "impact": "high" if i == "H" else "medium"})
    return out


if __name__ == "__main__":
    try:
        import sys
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    now = int(time.time())
    e = []
    evs = ensure(root, now - 40 * 86400, now, e, verbose=True)
    hi = sum(1 for x in evs if x["impact"] == "high")
    print(f"olay: {len(evs)} (yuksek {hi}) | hata: {len(e)}")
    for x in e:
        print(" HATA:", x)
