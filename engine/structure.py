"""Piyasa yapısı: swing'ler, destek/direnç kümeleri, fibonacci, mum formasyonları."""


def swings(bars, left=3, right=3):
    highs = []
    lows = []
    n = len(bars)
    if n < left + right + 2:
        return highs, lows
    for i in range(left, n - right):
        h = bars[i]["h"]
        l = bars[i]["l"]
        is_h = True
        is_l = True
        for j in range(i - left, i + right + 1):
            if j == i:
                continue
            if bars[j]["h"] >= h:
                is_h = False
            if bars[j]["l"] <= l:
                is_l = False
            if not is_h and not is_l:
                break
        if is_h:
            highs.append({"i": i, "p": h, "t": bars[i]["t"]})
        if is_l:
            lows.append({"i": i, "p": l, "t": bars[i]["t"]})
    return highs, lows


def swing_bias(highs, lows):
    if len(highs) < 2 or len(lows) < 2:
        return 0, "yapı belirsiz"
    hh = highs[-1]["p"] > highs[-2]["p"]
    hl = lows[-1]["p"] > lows[-2]["p"]
    lh = highs[-1]["p"] < highs[-2]["p"]
    ll = lows[-1]["p"] < lows[-2]["p"]
    score = (1 if hh else 0) + (1 if hl else 0) - (1 if lh else 0) - (1 if ll else 0)
    if score >= 1 and hh and hl:
        return 1, "HH/HL (yükseliş yapısı)"
    if score <= -1 and lh and ll:
        return -1, "LH/LL (düşüş yapısı)"
    if score > 0:
        return 1, "karışık (yükseliş eğilimli)"
    if score < 0:
        return -1, "karışık (düşüş eğilimli)"
    return 0, "karışık yapı"


def cluster_levels(points, tol):
    pts = sorted([(float(p), float(w)) for p, w in points if p is not None], key=lambda x: x[0])
    clusters = []
    for p, w in pts:
        if clusters and abs(p - clusters[-1]["price"]) <= tol:
            c = clusters[-1]
            tot = c["strength"] + w
            c["price"] = (c["price"] * c["strength"] + p * w) / tot
            c["strength"] = tot
            c["touches"] += 1
        else:
            clusters.append({"price": p, "strength": w, "touches": 1})
    out = []
    for c in clusters:
        out.append({"price": round(c["price"], 6), "strength": round(c["strength"], 2), "touches": c["touches"]})
    return out


def nearest_levels(levels, price):
    sup = None
    res = None
    for l in levels:
        if l["price"] < price:
            if sup is None or l["price"] > sup["price"]:
                sup = l
        elif l["price"] > price:
            if res is None or l["price"] < res["price"]:
                res = l
    return sup, res


def impulse_leg(bars, direction, lookback=120):
    """Son itki bacağı (trade yönündeki en son impuls)."""
    if not bars:
        return None
    seg = bars[-lookback:]
    n = len(seg)
    if n < 10:
        return None
    if direction > 0:
        lo_i = min(range(n), key=lambda i: seg[i]["l"])
        hi_p, hi_i = max(((seg[i]["h"], i) for i in range(lo_i, n)), key=lambda x: x[0])
        if hi_i <= lo_i or hi_p <= seg[lo_i]["l"]:
            return None
        return {"dir": 1, "from": seg[lo_i]["l"], "to": hi_p, "from_i": lo_i, "to_i": hi_i}
    hi_i = max(range(n), key=lambda i: seg[i]["h"])
    lo_p, lo_i = min(((seg[i]["l"], i) for i in range(hi_i, n)), key=lambda x: x[0])
    if lo_i <= hi_i or seg[hi_i]["h"] <= lo_p:
        return None
    return {"dir": -1, "from": seg[hi_i]["h"], "to": lo_p, "from_i": hi_i, "to_i": lo_i}


def fib_price(leg, ratio):
    """ratio: geri çekilme oranı (0.382, 0.5, 0.618...). Fiyat döner."""
    if not leg:
        return None
    return leg["to"] - (leg["to"] - leg["from"]) * ratio


def round_level(price, decimals):
    """En yakın psikolojik/yuvarlak seviye."""
    try:
        p = float(price)
        if p >= 1000:
            step = 100.0
        elif p >= 100:
            step = 10.0
        elif p >= 10:
            step = 1.0
        elif p >= 1:
            step = 0.1
        else:
            step = 0.01
        return round(p / step) * step
    except Exception:  # noqa: BLE001
        return None


def candle_patterns(bars, direction):
    """Son kapanmış mumlarda yön lehine formasyon arar. (puan, isimler) döner."""
    names = []
    pts = 0
    if len(bars) < 4:
        return 0, names
    b = bars[-1]
    p = bars[-2]
    body = abs(b["c"] - b["o"])
    rng = max(b["h"] - b["l"], 1e-9)
    upper = b["h"] - max(b["c"], b["o"])
    lower = min(b["c"], b["o"]) - b["l"]
    if direction > 0:
        if b["c"] > b["o"] and p["c"] < p["o"] and b["c"] >= p["o"] and b["o"] <= p["c"]:
            pts += 6
            names.append("Yutan boğa mumu (H1)")
        if lower > 2.0 * body and b["c"] >= b["l"] + 0.6 * rng and b["c"] > b["o"]:
            pts += 4
            names.append("Çekiç / alt fitil reddi (H1)")
        if b["c"] > b["o"] and body / rng > 0.6:
            pts += 2
            names.append("Güçlü kapanış (gövde %60+)")
    else:
        if b["c"] < b["o"] and p["c"] > p["o"] and b["c"] <= p["o"] and b["o"] >= p["c"]:
            pts += 6
            names.append("Yutan ayı mumu (H1)")
        if upper > 2.0 * body and b["c"] <= b["h"] - 0.6 * rng and b["c"] < b["o"]:
            pts += 4
            names.append("Kayan yıldız / üst fitil reddi (H1)")
        if b["c"] < b["o"] and body / rng > 0.6:
            pts += 2
            names.append("Güçlü düşüş kapanışı (gövde %60+)")
    return min(pts, 6), names


def rsi_divergence(bars, rsi_vals, direction, lookback=60):
    """RSI ayrışması: 'opposing' (ters), 'supporting' (destek), 'none'."""
    n = len(bars)
    if n < 30 or not rsi_vals or len(rsi_vals) != n:
        return "none"
    start = max(0, n - lookback)
    seg = bars[start:]
    rs = rsi_vals[start:]
    highs, lows = swings(seg, 2, 2)

    def rsi_at(i):
        for j in range(min(i, len(rs) - 1), max(-1, i - 3), -1):
            if 0 <= j < len(rs) and rs[j] is not None:
                return rs[j]
        return None

    if direction > 0 and len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        ra, rb = rsi_at(a["i"]), rsi_at(b["i"])
        if ra is not None and rb is not None and b["p"] > a["p"] and rb < ra - 1.5:
            return "opposing"
    if direction < 0 and len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        ra, rb = rsi_at(a["i"]), rsi_at(b["i"])
        if ra is not None and rb is not None and b["p"] < a["p"] and rb > ra + 1.5:
            return "opposing"
    if direction > 0 and len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        ra, rb = rsi_at(a["i"]), rsi_at(b["i"])
        if ra is not None and rb is not None and b["p"] < a["p"] and rb > ra + 1.5:
            return "supporting"
    if direction < 0 and len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        ra, rb = rsi_at(a["i"]), rsi_at(b["i"])
        if ra is not None and rb is not None and b["p"] > a["p"] and rb < ra - 1.5:
            return "supporting"
    return "none"
