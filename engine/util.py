"""Piyasa Radarı - ortak yardımcılar (sıfır bağımlılık)."""
import gzip
import http.cookiejar as cookiejar
import json
import os
import time
import urllib.error
import urllib.request

try:  # isteğe bağlı: Yahoo'nun bot korumasını (429) aşmak için Chrome TLS parmak izi
    from curl_cffi import requests as _creq  # type: ignore
except Exception:  # noqa: BLE001
    _creq = None

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, text/csv, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,tr;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

_OPENER = None


def _opener():
    """Çerez saklayan opener (bazı kaynaklar oturum çerezi ister)."""
    global _OPENER
    if _OPENER is None:
        jar = cookiejar.CookieJar()
        _OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    return _OPENER


def warm_cookies(urls=("https://fc.yahoo.com", "https://finance.yahoo.com/")):
    """Yahoo çerezlerini alınır (bot filtresini / 429'u yumuşatmak için)."""
    for u in urls:
        try:
            req = urllib.request.Request(u, headers=dict(_HEADERS, Referer="https://www.google.com/"))
            with _opener().open(req, timeout=12) as r:
                r.read(512)
        except Exception:  # noqa: BLE001
            pass


def http_get(url, timeout=18, retries=2, headers=None, pause=0.35):
    h = dict(_HEADERS)
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            if _creq is not None:
                r = _creq.get(url, headers=h, timeout=timeout, impersonate="chrome")
                if r.status_code >= 400:
                    raise urllib.error.HTTPError(url, r.status_code,
                                                 getattr(r, "reason", "") or "", None, None)
                return r.text
            req = urllib.request.Request(url, headers=h)
            with _opener().open(req, timeout=timeout) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            code = getattr(e, "code", 0)
            if code == 404:
                break
            if code == 429:
                time.sleep(2.5 * (attempt + 1) * (attempt + 1))
            else:
                time.sleep(pause * (attempt + 1))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(pause * (attempt + 1))
    raise last if last else RuntimeError("http_get failed")


def http_post_text(url, body_bytes, headers=None, timeout=15):
    h = dict(_HEADERS)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body_bytes, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            return e.code, str(e)
    except Exception as e:  # noqa: BLE001
        return 0, repr(e)[:300]


def get_json(url, **kw):
    return json.loads(http_get(url, **kw))


def post_json(url, obj, headers=None, timeout=15):
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        h.update(headers)
    return http_post_text(url, raw, headers=h, timeout=timeout)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def write_json(path, obj, indent=1):
    tmp = path + ".tmp"
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def append_jsonl(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path, limit=None):
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        return []
    if limit:
        return out[-limit:]
    return out


def closed_bars(bars, interval_sec, now):
    """Sadece tamamlanmış mumları döndür (repaint önlemek için)."""
    out = [b for b in bars if b["t"] + interval_sec <= now]
    if len(out) < 20:
        return bars
    return out


def fmt_num(x, decimals=2):
    """Türkçe sayı biçimi: 3.651,20"""
    try:
        dec = max(0, int(decimals))
        s = ("{:,.%df}" % dec).format(float(x))
    except Exception:  # noqa: BLE001
        return str(x)
    return s.replace(",", "_").replace(".", ",").replace("_", ".")
