"""Teknik göstergeler - sıfır bağımlılık, saf Python."""


def sma(vals, n):
    out = [None] * len(vals)
    if n <= 0:
        return out
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(vals, n):
    out = [None] * len(vals)
    if not vals or n <= 0:
        return out
    k = 2.0 / (n + 1.0)
    prev = None
    for i, v in enumerate(vals):
        if prev is None:
            prev = v
        else:
            prev = prev + k * (v - prev)
        out[i] = prev
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    ag = 0.0
    al = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            ag += d
        else:
            al -= d
    ag /= n
    al /= n
    out[n] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        up = d if d > 0 else 0.0
        dn = -d if d < 0 else 0.0
        ag = (ag * (n - 1) + up) / n
        al = (al * (n - 1) + dn) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def atr(bars, n=14):
    out = [None] * len(bars)
    if len(bars) < n + 1:
        return out
    tr = [None] * len(bars)
    for i in range(1, len(bars)):
        pc = bars[i - 1]["c"]
        tr[i] = max(bars[i]["h"] - bars[i]["l"], abs(bars[i]["h"] - pc), abs(bars[i]["l"] - pc))
    v = sum(tr[1:n + 1]) / n
    out[n] = v
    for i in range(n + 1, len(bars)):
        v = (v * (n - 1) + tr[i]) / n
        out[i] = v
    return out


def adx(bars, n=14):
    out = [None] * len(bars)
    if len(bars) < 2 * n + 2:
        return out
    tr = [None] * len(bars)
    pdm = [None] * len(bars)
    ndm = [None] * len(bars)
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["h"], bars[i]["l"], bars[i - 1]["c"]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
        up = h - bars[i - 1]["h"]
        dn = bars[i - 1]["l"] - l
        pdm[i] = up if (up > dn and up > 0) else 0.0
        ndm[i] = dn if (dn > up and dn > 0) else 0.0
    str_ = sum(tr[1:n + 1])
    sp = sum(pdm[1:n + 1])
    sn = sum(ndm[1:n + 1])
    dx = [None] * len(bars)
    for i in range(n, len(bars)):
        if i > n:
            str_ = str_ - str_ / n + tr[i]
            sp = sp - sp / n + pdm[i]
            sn = sn - sn / n + ndm[i]
        pdi = 100.0 * sp / str_ if str_ else 0.0
        ndi = 100.0 * sn / str_ if str_ else 0.0
        dx[i] = 100.0 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) else 0.0
    first = 2 * n - 1
    if len(bars) <= first:
        return out
    seq = [dx[i] for i in range(n, first + 1) if dx[i] is not None]
    if not seq:
        return out
    out[first] = sum(seq) / len(seq)
    for i in range(first + 1, len(bars)):
        if dx[i] is None or out[i - 1] is None:
            continue
        out[i] = (out[i - 1] * (n - 1) + dx[i]) / n
    return out


def macd(closes, fast=12, slow=26, sig=9):
    ef = ema(closes, fast)
    es = ema(closes, slow)
    line = [a - b for a, b in zip(ef, es)]
    signal = ema(line, sig)
    hist = [a - b for a, b in zip(line, signal)]
    return line, signal, hist


def stoch(bars, k=14, d=3):
    n = len(bars)
    kk = [None] * n
    for i in range(k - 1, n):
        window = bars[i - k + 1:i + 1]
        hi = max(b["h"] for b in window)
        lo = min(b["l"] for b in window)
        kk[i] = 100.0 * (bars[i]["c"] - lo) / (hi - lo) if hi > lo else 50.0
    dd = [None] * n
    valid = [(i, x) for i, x in enumerate(kk) if x is not None]
    for idx in range(d - 1, len(valid)):
        dd[valid[idx][0]] = sum(v[1] for v in valid[idx - d + 1:idx + 1]) / d
    return kk, dd


def bollinger(closes, n=20, mult=2.0):
    mid = sma(closes, n)
    up = [None] * len(closes)
    lo = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        m = mid[i]
        var = sum((closes[j] - m) ** 2 for j in range(i - n + 1, i + 1)) / n
        sd = var ** 0.5
        up[i] = m + mult * sd
        lo[i] = m - mult * sd
    return mid, up, lo


def percentile_rank(hist, value):
    """value'nun hist içindeki yüzdelik sırası (0..1)."""
    if value is None:
        return None
    vals = [x for x in hist if x is not None]
    if not vals:
        return None
    below = sum(1 for x in vals if x <= value)
    return below / float(len(vals))
