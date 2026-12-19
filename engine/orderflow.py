"""Order flow / büyük oyuncu izliği — hacim tabanlı proxy'ler (sıfır bağımlılık).

Gerçek emir defteri (L2) veya footprint verisi ücretsiz ve anahtarsız gelmediği için
tüm ölçümler tamamlanmış H1 mumlarının OHLCV'sinden türetilir:
  - CVD: bar delta proxy'si (hacim × kapanış konumu) ve kümülatif serisi
  - Oturum VWAP'ı (UTC gününe göre sıfırlanır) + standart sapma
  - Hacim profili: POC / VAH / VAL (değer alanı %70), HVN/LVN
  - RVOL (göreli hacim), absorpsiyon (yüksek hacim + dar gövde + fitil reddi)
  - Likidite süpürmesi (stop avı): fitille swing seviyesini kırıp geri kapanma
  - FVG (Fair Value Gap / dengesizlik) ve Order Block (kurumsal emir bloğu)
  - İşlem aralığı: prim / iskonto (equilibrium 50%)
  - CVD / fiyat ayrışması (birikim – dağıtım izi)

FX paritelerinde Yahoo hacmi 0'dır; o enstrümanlarda "aralık ağırlıklı proxy" kullanılır
ve bu durum skorlamada uyarı olarak yazılır (vol_ok=False).
"""
import time

from structure import swings

BINS = 48
PROFILE_BARS = 240
SEG_BARS = 300


def has_volume(bars, n=60):
    seg = bars[-n:]
    return bool(seg) and sum((b.get("v") or 0.0) for b in seg) > 0.0


def _volume_series(bars, proxy=False):
    if not proxy:
        return [(b.get("v") or 0.0) for b in bars]
    rs = [max(b["h"] - b["l"], 1e-12) for b in bars]
    avg = (sum(rs) / len(rs)) if rs else 1.0
    return [1000.0 * (r / avg if avg > 0 else 1.0) for r in rs]


def delta_series(bars, proxy=False):
    """Bar delta proxy'si: hacim × (2×kapanış konumu − 1)."""
    vols = _volume_series(bars, proxy)
    out = []
    for b, v in zip(bars, vols):
        h, l, c = b["h"], b["l"], b["c"]
        pos = ((c - l) / (h - l)) if h > l else 0.5
        out.append(v * (2.0 * pos - 1.0))
    return out


def cvd_series(bars, proxy=False):
    s = 0.0
    out = []
    for x in delta_series(bars, proxy):
        s += x
        out.append(s)
    return out


def cvd_slope_rel(bars, cvd_arr, n=12, proxy=False):
    """Son n barın CVD eğimi, ortalama bar hacmine göre normalize (yaklaşık -1..1)."""
    if len(cvd_arr) < n or n < 2:
        return 0.0
    ys = cvd_arr[-n:]
    xs = list(range(n))
    mx = (n - 1) / 2.0
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs) or 1.0
    slope = num / den
    vols = _volume_series(bars[-n:], proxy)
    av = (sum(vols) / len(vols)) if vols else 1.0
    return slope / (av if av > 0 else 1.0)


def rvol(bars, n=20):
    """Son kapanmış barın hacmi, önceki n barın ortalamasına göre (RVOL)."""
    if len(bars) < n + 2:
        return None
    v = bars[-1].get("v") or 0.0
    prev = [(b.get("v") or 0.0) for b in bars[-n - 1:-1]]
    avg = sum(prev) / len(prev)
    if avg <= 0 or v <= 0:
        return None
    return round(v / avg, 2)


def session_vwap(bars, proxy=False):
    """Son UTC gününün VWAP'ı ve standart sapması."""
    if not bars:
        return None
    g0 = time.gmtime(bars[-1]["t"])
    day0 = (g0.tm_year, g0.tm_yday)
    seg = []
    for b in bars:
        g = time.gmtime(b["t"])
        if (g.tm_year, g.tm_yday) == day0:
            seg.append(b)
    if len(seg) < 2:
        return None
    vols = _volume_series(seg, proxy)
    pv = 0.0
    vv = 0.0
    for b, v in zip(seg, vols):
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        pv += tp * v
        vv += v
    if vv <= 0:
        return None
    vwap = pv / vv
    var = 0.0
    for b, v in zip(seg, vols):
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        var += v * (tp - vwap) ** 2
    sd = (var / vv) ** 0.5 if vv > 0 else 0.0
    return {"vwap": vwap, "sd": sd, "bars": len(seg), "t": seg[0]["t"]}


def volume_profile(bars, bins=BINS):
    """Yakın dönem hacim profili: POC, VAH, VAL (değer alanı %70)."""
    if not bars:
        return None
    lo = min(b["l"] for b in bars)
    hi = max(b["h"] for b in bars)
    if hi <= lo:
        return None
    step = (hi - lo) / bins
    prof = [0.0] * bins
    for b in bars:
        v = b.get("v") or 0.0
        if v <= 0:
            v = max(b["h"] - b["l"], 1e-12)
        i0 = int((b["l"] - lo) / step)
        i1 = int((b["h"] - lo) / step)
        i0 = max(0, min(bins - 1, i0))
        i1 = max(0, min(bins - 1, i1))
        if i1 < i0:
            i0, i1 = i1, i0
        n = i1 - i0 + 1
        w = v / n
        for i in range(i0, i1 + 1):
            prof[i] += w
    tot = sum(prof) or 1.0
    poc_i = max(range(bins), key=lambda i: prof[i])
    acc = prof[poc_i]
    lo_i = hi_i = poc_i
    while acc < 0.70 * tot and (lo_i > 0 or hi_i < bins - 1):
        up = prof[hi_i + 1] if hi_i < bins - 1 else -1.0
        dn = prof[lo_i - 1] if lo_i > 0 else -1.0
        if up >= dn:
            hi_i += 1
            acc += prof[hi_i]
        else:
            lo_i -= 1
            acc += prof[lo_i]

    def at(i):
        return lo + (i + 0.5) * step

    return {"poc": at(poc_i), "vah": at(hi_i), "val": at(lo_i),
            "lo": lo, "hi": hi, "step": step, "profile": prof}


def absorption(bars, direction, n=20):
    """Yüksek hacim + dar gövde + yönlü fitil reddi (büyük oyuncu emilimi)."""
    if len(bars) < n + 2:
        return None
    b = bars[-1]
    prev = bars[-(n + 1):-1]
    v = b.get("v") or 0.0
    av_v = sum((x.get("v") or 0.0) for x in prev) / len(prev)
    if av_v <= 0 or v <= 0:
        return None
    rv = v / av_v
    rng = b["h"] - b["l"]
    body = abs(b["c"] - b["o"])
    avg_rng = sum((x["h"] - x["l"]) for x in prev) / len(prev)
    if avg_rng <= 0:
        return None
    if rv >= 1.8 and rng <= 0.8 * avg_rng and body <= 0.5 * rng:
        low_wick = min(b["c"], b["o"]) - b["l"]
        up_wick = b["h"] - max(b["c"], b["o"])
        if direction > 0 and low_wick >= 0.4 * rng:
            return {"rvol": round(rv, 2), "dir": 1}
        if direction < 0 and up_wick >= 0.4 * rng:
            return {"rvol": round(rv, 2), "dir": -1}
    return None


def liquidity_sweep(bars, lookback=24):
    """Son lookback bar içinde swing seviyesini fitille kırıp geri kapanma (stop avı).

    bull: dip süpürüldü (alt stoplar alındı) ve seviye üzerinde kapanış → yükseliş lehine
    bear: zirve süpürüldü (üst stoplar alındı) ve seviye altında kapanış → düşüş lehine
    """
    seg = bars[-(lookback + 30):]
    n = len(seg)
    if n < 40:
        return {"bull": None, "bear": None}
    highs, lows = swings(seg, 3, 3)
    sh = [x for x in highs if x["i"] < n - 1]
    sl = [x for x in lows if x["i"] < n - 1]
    start = max(0, n - lookback)
    bull = None
    bear = None
    for i in range(start, n):
        b = seg[i]
        for x in sh:
            if x["i"] < i and b["h"] > x["p"] and b["c"] < x["p"]:
                bear = {"i": i, "p": x["p"], "t": b["t"]}
        for x in sl:
            if x["i"] < i and b["l"] < x["p"] and b["c"] > x["p"]:
                bull = {"i": i, "p": x["p"], "t": b["t"]}
    return {"bull": bull, "bear": bear}


def fvg_zones(bars, lookback=60):
    """3 barlık dengesizlik (Fair Value Gap) bölgeleri; tazelik/doluluk bilgisiyle."""
    n = len(bars)
    out = []
    if n < 10:
        return out
    start = max(1, n - lookback)
    for i in range(start, n - 1):
        a, b, c = bars[i - 1], bars[i], bars[i + 1]
        if c["l"] > a["h"]:
            bottom, top = a["h"], c["l"]
            low_after = top
            for j in range(i + 2, n):
                if bars[j]["l"] < low_after:
                    low_after = bars[j]["l"]
            if low_after <= bottom:
                continue
            bottom_eff = max(bottom, low_after) if low_after < top else bottom
            out.append({"dir": 1, "bottom": bottom_eff, "top": top, "t": b["t"],
                        "fresh": low_after >= top})
        elif c["h"] < a["l"]:
            bottom, top = c["h"], a["l"]
            high_after = bottom
            for j in range(i + 2, n):
                if bars[j]["h"] > high_after:
                    high_after = bars[j]["h"]
            if high_after >= top:
                continue
            top_eff = min(top, high_after) if high_after > bottom else top
            out.append({"dir": -1, "bottom": bottom, "top": top_eff, "t": b["t"],
                        "fresh": high_after <= bottom})
    return out


def order_blocks(bars, lookback=48):
    """Displacement (güçlü impuls) öncesi son ters mum: order block bölgesi."""
    n = len(bars)
    out = []
    if n < 20:
        return out
    bodies = [abs(b["c"] - b["o"]) for b in bars]
    start = max(2, n - lookback)
    for i in range(start, n - 1):
        b = bars[i]
        nxt = bars[i + 1]
        avg_body = sum(bodies[max(0, i - 14):i]) / max(1, len(bodies[max(0, i - 14):i]))
        if avg_body <= 0:
            continue
        disp = abs(nxt["c"] - nxt["o"]) >= 1.5 * avg_body
        if not disp:
            continue
        if b["c"] < b["o"] and nxt["c"] > nxt["o"] and nxt["c"] > b["h"]:
            out.append({"dir": 1, "bottom": b["l"], "top": b["h"], "t": b["t"]})
        elif b["c"] > b["o"] and nxt["c"] < nxt["o"] and nxt["c"] < b["l"]:
            out.append({"dir": -1, "bottom": b["l"], "top": b["h"], "t": b["t"]})
    return out


def dealing_range(bars, lookback=120):
    """İşlem aralığı ve fiyatın konumu (≤0.5 iskonto, ≥0.5 prim)."""
    seg = bars[-lookback:]
    if len(seg) < 20:
        return None
    hi = max(b["h"] for b in seg)
    lo = min(b["l"] for b in seg)
    if hi <= lo:
        return None
    price = bars[-1]["c"]
    pos = (price - lo) / (hi - lo)
    return {"hi": hi, "lo": lo, "mid": (hi + lo) / 2.0, "pos": pos}


def cvd_divergence(bars, cvd_arr, direction, lookback=48):
    """CVD / fiyat ayrışması: 'supporting' (birikim/dağıtım), 'opposing', 'none'."""
    n = len(bars)
    if n < 30 or len(cvd_arr) != n:
        return "none"
    start = max(0, n - lookback)
    seg = bars[start:]
    cs = cvd_arr[start:]
    highs, lows = swings(seg, 2, 2)

    def val(i):
        for j in range(min(i, len(cs) - 1), max(-1, i - 3), -1):
            if 0 <= j < len(cs):
                return cs[j]
        return None

    if direction > 0 and len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        va, vb = val(a["i"]), val(b["i"])
        if va is not None and vb is not None and b["p"] < a["p"] and vb > va:
            return "supporting"
    if direction > 0 and len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        va, vb = val(a["i"]), val(b["i"])
        if va is not None and vb is not None and b["p"] > a["p"] and vb < va:
            return "opposing"
    if direction < 0 and len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        va, vb = val(a["i"]), val(b["i"])
        if va is not None and vb is not None and b["p"] > a["p"] and vb < va:
            return "supporting"
    if direction < 0 and len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        va, vb = val(a["i"]), val(b["i"])
        if va is not None and vb is not None and b["p"] < a["p"] and vb > va:
            return "opposing"
    return "none"


def nearest_fvg(zones, direction, price):
    best = None
    best_d = None
    for z in zones:
        if z["dir"] != direction:
            continue
        d = 0.0 if z["bottom"] <= price <= z["top"] else min(abs(price - z["bottom"]), abs(price - z["top"]))
        if best is None or d < best_d:
            best = z
            best_d = d
    return best


def nearest_ob(obs, direction, price):
    best = None
    best_d = None
    for z in obs:
        if z["dir"] != direction:
            continue
        d = 0.0 if z["bottom"] <= price <= z["top"] else min(abs(price - z["bottom"]), abs(price - z["top"]))
        if best is None or d < best_d:
            best = z
            best_d = d
    return best


def build(bars_h1):
    """Tüm order flow ölçümleri tek pakette (H1 kapanmış barlar)."""
    if not bars_h1 or len(bars_h1) < 60:
        return None
    seg = bars_h1[-SEG_BARS:]
    vol_ok = has_volume(seg)
    proxy = not vol_ok
    cv = cvd_series(seg, proxy=proxy)
    vp = volume_profile(seg[-PROFILE_BARS:], bins=BINS)
    vw = session_vwap(seg, proxy=proxy)
    out = {
        "vol_ok": vol_ok,
        "proxy": proxy,
        "bars": seg,
        "cvd": cv,
        "vwap": vw["vwap"] if vw else None,
        "vwap_sd": vw["sd"] if vw else None,
        "vwap_t": vw["t"] if vw else None,
        "vp": vp,
        "rvol": rvol(seg) if vol_ok else None,
        "sweep": liquidity_sweep(seg),
        "fvg": fvg_zones(seg, lookback=72),
        "ob": order_blocks(seg, lookback=60),
        "range": dealing_range(seg, lookback=120),
    }
    return out
