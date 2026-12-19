#!/usr/bin/env python3
"""Geçmiş ekonomik takvim — geçmiş test (backtest) için haber penceresi verisi.

Canlı motor haberleri `nfs.faireconomy.media/ff_calendar_thisweek.json` (bu hafta)
üzerinden alır. Geçmiş test ise son 2 yılın haberlerine ihtiyaç duyar; bu modül
Forex Factory'nin AYLIK takvim sayfalarını indirir ve sayfanın içine gömülü
`window.calendarComponentStates[..].days` JSON'undan yüksek/orta etkili olayları
çıkarır (zaman damgası olayın kendi `dateline`'ı, yani UTC — sayfa saat diliminden
bağımsız).

Sonuç `state/news_calendar.json` içine önbelleklenir; bir sonraki koşuda yalnız
eksik aylar indirilir. İndirilemeyen ay sessizce atlanır ve `errs` listesine yazılır.
"""
import datetime as dt
import json
import os
import time

from util import http_get, read_json, write_json

# Takvimde tutulan para birimleri (watchlist'teki tüm haber para birimleri)
CCYS = {"USD", "EUR", "GBP", "JPY", "AUD", "CAD", "NZD", "CHF"}
_MON = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
CACHE_NAME = "news_calendar.json"


def _ym(ts):
    t = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc)
    return t.year, t.month


def _month_key(y, m):
    return f"{y}-{m:02d}"


def parse_month_html(html):
    """Aylık takvim sayfasının HTML'inden olayları çıkarır: [(t, ccy, 'H'|'M', ad)].
    Bulunamazsa None döner."""
    i = html.find("calendarComponentStates")
    if i < 0:
        return None
    i = html.find("days:", i)
    if i < 0:
        return None
    j = html.find("[", i)
    if j < 0:
        return None
    try:
        days, _ = json.JSONDecoder().raw_decode(html, j)
    except Exception:  # noqa: BLE001
        return None
    out = []
    seen = set()
    for d in days or []:
        if not isinstance(d, dict):
            continue
        for e in d.get("events") or []:
            if not isinstance(e, dict):
                continue
            try:
                imp = str(e.get("impactName") or "").lower()
                if imp not in ("high", "medium"):
                    continue
                ccy = str(e.get("currency") or "").upper()
                if ccy not in CCYS:
                    continue
                t = int(e.get("dateline") or 0)
                title = str(e.get("name") or "")[:80]
                if t <= 0 or not title:
                    continue
                k = (t, ccy, title)
                if k in seen:
                    continue
                seen.add(k)
                out.append((t, ccy, "H" if imp == "high" else "M", title))
            except Exception:  # noqa: BLE001
                continue
    return out


def fetch_month(y, m, errs):
    """Bir ayın takvimini indirir. Başarısızsa None (ve errs'e kısa not)."""
    toks = [_MON[m - 1]]
    if m == 9:
        toks.append("sept")
    last = None
    for tok in toks:
        url = f"https://www.forexfactory.com/calendar?month={tok}.{y}"
        try:
            html = http_get(url, timeout=28, retries=1, pause=0.7,
                            headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
        except Exception as e:  # noqa: BLE001
            last = e
            continue
        ev = parse_month_html(html)
        if ev is None:
            last = RuntimeError("takvim verisi yok (bot sayfasi olabilir)")
            continue
        if not ev:
            last = RuntimeError("olay bulunamadi")
            continue
        # ay doğrulaması: olayların bir kısmı gerçekten bu ayda mı?
        if not any(_ym(t) == (y, m) for (t, _, _, _) in ev):
            last = RuntimeError("ay uyusmadi")
            continue
        return ev
    if errs is not None and last is not None and len(errs) < 6:
        errs.append(f"haber {_month_key(y, m)}: " + repr(last)[:100])
    return None


def _save(path, months, ev, now):
    write_json(path, {"updated": now, "months": sorted(months),
                      "events": [[int(t), c, i, n] for (t, c, i, n) in sorted(ev)]}, indent=None)


def ensure(root, start_ts, end_ts, errs, verbose=False):
    """[start_ts, end_ts] aralığının haber olaylarını döndürür:
    [{"t": unix, "country": "USD", "impact": "high"|"medium", "title": ...}] (zaman sıralı)."""
    path = os.path.join(root, "state", CACHE_NAME)
    cache = read_json(path, None) or {}
    months = set(str(x) for x in (cache.get("months") or []))
    ev = [tuple(x) for x in (cache.get("events") or []) if len(x) == 4]
    y, m = _ym(start_ts)
    y2, m2 = _ym(end_ts)
    want = []
    while (y, m) <= (y2, m2) and len(want) < 40:
        want.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    fetched = 0
    fails = 0
    for (yy, mm) in want:
        key = _month_key(yy, mm)
        if key in months:
            continue
        got = fetch_month(yy, mm, errs)
        if got is None:
            fails += 1
            if fails >= 4:
                break
            continue
        fails = 0
        ev.extend(got)
        months.add(key)
        fetched += 1
        time.sleep(0.35)
        if fetched % 4 == 0:
            _save(path, months, ev, int(time.time()))
    if fetched or not cache:
        _save(path, months, ev, int(time.time()))
    if verbose and fetched:
        print(f"haber takvimi: {fetched} ay indirildi, önbellek {len(ev)} olay")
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
