"""Piyasa Radarı - ortak yardımcılar (sıfır bağımlılık)."""
import gzip
import json
import os
import time
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


def http_get(url, timeout=18, retries=2, headers=None, pause=0.35):
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(pause * (attempt + 1))
    raise last if last else RuntimeError("http_get failed")


def http_post_text(url, body_bytes, headers=None, timeout=15):
    h = {"User-Agent": UA}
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
    """Sadece tamamlanmış mumları dondur (repaint önlemek için)."""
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
