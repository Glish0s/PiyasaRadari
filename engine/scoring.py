"""A+ sinyal motoru: çoklu zaman dilimi konfluens puanlaması, plan, senaryolar."""
import time

from indicators import ema, rsi, macd, atr, adx, stoch, bollinger, percentile_rank
from structure import (swings, swing_bias, cluster_levels, nearest_levels, impulse_leg,
                       fib_price, round_level, candle_patterns, rsi_divergence)
from util import fmt_num

FACTOR_META = {
    "trend": ("Trend uyumu (D1/H4/H1)", 24),
    "structure": ("Piyasa yapısı", 14),
    "momentum": ("Momentum", 12),
    "volatility": ("Oynaklık / ADX", 8),
    "level": ("Seviye konfluensi", 12),
    "candle": ("Mum onayı", 12),
    "session": ("Seans zamanlaması", 4),
    "rr": ("Risk / ödül", 10),
    "regime": ("Kross-piyasa rejimi", 4),
    "div": ("RSI ayrışması", 5),
}

DEFAULT_WEIGHTS = {k: 1.0 for k in FACTOR_META}

GRADE_ORDER = {"A+": 4, "A": 3, "B": 2, "C": 1}


def lv(arr, offset=-1):
    """Dizinin son (veya offset'ten geriye doğru) geçerli değeri."""
    if not arr:
        return None
    n = len(arr)
    i = n + offset if offset < 0 else min(offset, n - 1)
    if i >= n:
        i = n - 1
    for j in range(i, -1, -1):
        if arr[j] is not None:
            return arr[j]
    return None


def tf_dir(b):
    if not b:
        return 0
    s = 0
    if b["ema20_last"] is not None and b["ema50_last"] is not None:
        s += 2 if b["ema20_last"] > b["ema50_last"] else -2
    if b["close"] is not None and b["ema50_last"] is not None:
        s += 2 if b["close"] > b["ema50_last"] else -2
    if b["ema50_last"] is not None and b["ema200_last"] is not None:
        s += 1 if b["ema50_last"] > b["ema200_last"] else -1
        s += 1 if b["close"] > b["ema200_last"] else -1
    s += b.get("swing_bias", 0)
    if s >= 3:
        return 1
    if s <= -3:
        return -1
    return 0


def bundle(bars, tf):
    if not bars or len(bars) < 30:
        return None
    cs = [b["c"] for b in bars]
    b = {"tf": tf, "bars": bars, "n": len(bars), "last": bars[-1], "close": cs[-1], "dir": 0}
    b["ema20"] = ema(cs, 20)
    b["ema50"] = ema(cs, 50)
    b["ema200"] = ema(cs, 200)
    b["rsi"] = rsi(cs, 14)
    _m, _s, mh = macd(cs)
    b["macd_hist"] = mh
    b["atr_arr"] = atr(bars, 14)
    b["adx_arr"] = adx(bars, 14)
    b["stoch_k"], b["stoch_d"] = stoch(bars, 14, 3)
    b["bb_mid"], b["bb_up"], b["bb_lo"] = bollinger(cs, 20, 2.0)
    hi_p, lo_p = swings(bars, 3, 3)
    b["swing_highs"] = hi_p
    b["swing_lows"] = lo_p
    b["swing_bias"], b["swing_label"] = swing_bias(hi_p, lo_p)
    b["ema20_last"] = lv(b["ema20"])
    b["ema50_last"] = lv(b["ema50"])
    b["ema200_last"] = lv(b["ema200"])
    b["rsi_last"] = lv(b["rsi"])
    b["macd_hist_last"] = lv(b["macd_hist"])
    b["macd_hist_prev"] = lv(b["macd_hist"], -4)
    b["atr_last"] = lv(b["atr_arr"])
    b["adx_last"] = lv(b["adx_arr"])
    b["stoch_k_last"] = lv(b["stoch_k"])
    b["stoch_k_prev"] = lv(b["stoch_k"], -4)
    b["atr_pct"] = percentile_rank(b["atr_arr"][-300:], b["atr_last"]) if b["atr_last"] else None
    b["dir"] = tf_dir(b)
    return b


def day_levels(bars):
    """H1 barlarından önceki günün yükseği/düşüğü ve hafta açılışı."""
    by_day = {}
    for b in bars:
        g = time.gmtime(b["t"])
        key = (g.tm_year, g.tm_yday)
        d = by_day.get(key)
        if d is None:
            by_day[key] = {"h": b["h"], "l": b["l"], "o": b["o"], "t": b["t"]}
        else:
            if b["h"] > d["h"]:
                d["h"] = b["h"]
            if b["l"] < d["l"]:
                d["l"] = b["l"]
    keys = sorted(by_day.keys())
    pdh = pdl = wopen = None
    if len(keys) >= 2:
        prev = by_day[keys[-2]]
        pdh, pdl = prev["h"], prev["l"]
    for k in reversed(keys[-8:]):
        if time.gmtime(by_day[k]["t"]).tm_wday == 0:
            wopen = by_day[k]["o"]
            break
    if wopen is None and len(keys) >= 5:
        wopen = by_day[keys[-5]]["o"]
    return pdh, pdl, wopen


def session_info(now):
    h = time.gmtime(now).tm_hour
    if h >= 21 or h < 1:
        return 1, "Rollover / Asya", True
    if 12 <= h < 16:
        return 4, "Londra + New York ortası (en likit)", False
    if 7 <= h < 20:
        return 3, "Aktif seans (Londra/NY)", False
    if 1 <= h < 7:
        return 1, "Asya seansı (düşük oynaklık)", False
    return 1, "Sakin seans", False


def news_context(inst, ctx, now, cfg):
    curs = inst.get("news_ccy") or ["USD"]
    wind = int(cfg.get("news_blackout_minutes", 15)) * 60
    warn = int(cfg.get("news_warn_hours", 3)) * 3600
    blackout = False
    upcoming = []
    for e in ctx.get("news") or []:
        c = e.get("country")
        if c != "All" and c not in curs:
            continue
        if c == "All" and e.get("impact") != "high":
            continue
        dt = e["t"] - now
        if e.get("impact") == "high" and -wind <= dt <= wind:
            blackout = True
        if -wind <= dt <= warn:
            upcoming.append(e)
    return blackout, upcoming[:3]


def _sgn(x):
    if x is None:
        return 0
    return 1 if x > 0 else (-1 if x < 0 else 0)


def f_trend(C, d):
    pts = 0
    det = []
    d1, h4, h1 = C["d1"], C["h4"], C["h1"]

    def aligned(a, b):
        if a is None or b is None:
            return False
        return (a - b) * d > 0

    if d1:
        if aligned(d1["ema50_last"], d1["ema200_last"]):
            pts += 6
            det.append("D1 EMA50/EMA200 işlem yönüyle uyumlu")
        if aligned(d1["close"], d1["ema200_last"]):
            pts += 4
            det.append("D1 fiyat EMA200'ün doğru tarafında")
        if aligned(d1["close"], d1["ema50_last"]):
            pts += 2
        if d1["swing_bias"] * d > 0:
            pts += 2
            det.append(f"D1 yapısı: {d1['swing_label']}")
    if h4:
        if aligned(h4["ema20_last"], h4["ema50_last"]):
            pts += 4
            det.append("H4 EMA20/EMA50 uyumlu")
        if aligned(h4["close"], h4["ema50_last"]):
            pts += 2
        if h4["swing_bias"] * d > 0:
            pts += 2
            det.append(f"H4 yapısı: {h4['swing_label']}")
    if h1 and aligned(h1["ema20_last"], h1["ema50_last"]):
        pts += 2
    return min(pts, 24), det


def f_structure(C, d):
    pts = 0
    det = []
    h4, h1 = C["h4"], C["h1"]
    if h4:
        highs = [x["p"] for x in h4["swing_highs"][-4:]]
        lows = [x["p"] for x in h4["swing_lows"][-4:]]
        if d > 0 and len(highs) >= 2 and h4["close"] > max(highs[:-1]):
            pts += 6
            det.append(f"H4 yapısal kırılım (BOS) yukarı: {fmt_num(max(highs[:-1]), C['dec'])} üstünde kapandı")
        if d < 0 and len(lows) >= 2 and h4["close"] < min(lows[:-1]):
            pts += 6
            det.append(f"H4 yapısal kırılım (BOS) aşağı: {fmt_num(min(lows[:-1]), C['dec'])} altında kapandı")
        if h4["swing_bias"] * d > 0:
            pts += 5
            det.append(f"H4 swing yapısı: {h4['swing_label']}")
    if h1 and h1["swing_bias"] * d >= 0:
        pts += 3
    return min(pts, 14), det


def f_momentum(C, d):
    pts = 0
    det = []
    h4, h1 = C["h4"], C["h1"]
    if h4 and h4["rsi_last"] is not None:
        r = h4["rsi_last"]
        if d > 0:
            if 48 <= r <= 68:
                pts += 5
                det.append(f"RSI(H4) {r:.0f}: sağlıklı yükseliş bandında")
            elif 38 <= r < 48:
                pts += 3
            elif r > 68:
                pts += 1
                det.append(f"RSI(H4) {r:.0f}: aşırı alım bölgesine yakın")
            else:
                pts += 2
        else:
            if 32 <= r <= 52:
                pts += 5
                det.append(f"RSI(H4) {r:.0f}: sağlıklı düşüş bandında")
            elif 52 < r <= 62:
                pts += 3
            elif r < 32:
                pts += 1
                det.append(f"RSI(H4) {r:.0f}: aşırı satım bölgesine yakın")
            else:
                pts += 2
    if h4 and h4["macd_hist_last"] is not None and h4["macd_hist_prev"] is not None:
        hn, hp = h4["macd_hist_last"], h4["macd_hist_prev"]
        if (hn - hp) * d > 0:
            pts += 4
            det.append("MACD(H4) histogramı işlem yönüne dönüyor")
    if h1 and h1["stoch_k_last"] is not None and h1["stoch_k_prev"] is not None:
        k, kp = h1["stoch_k_last"], h1["stoch_k_prev"]
        if d > 0 and k < 30 and k > kp:
            pts += 3
            det.append("Stochastic(H1) aşırı satımdan dönüyor")
        if d < 0 and k > 70 and k < kp:
            pts += 3
            det.append("Stochastic(H1) aşırı alımdan dönüyor")
    return min(pts, 12), det


def f_volatility(C, d):
    pts = 0
    det = []
    h4 = C["h4"]
    ax = h4["adx_last"] if h4 else None
    if ax is not None:
        if ax >= 25:
            pts += 5
            det.append(f"ADX(H4) {ax:.0f}: trend güçlü")
        elif ax >= 20:
            pts += 3
            det.append(f"ADX(H4) {ax:.0f}: trend orta")
        elif ax >= 15:
            pts += 1
    p = C["atr_pct"]
    if p is None:
        pts += 1
    elif 0.25 <= p <= 0.80:
        pts += 3
    elif p > 0.95:
        pts += 1
        det.append("Oynaklık son 300 mumun en yüksek %5'inde")
    elif p < 0.15:
        pts += 1
    return min(pts, 8), det


def f_level(C, d):
    pts = 0
    det = []
    price, atr_h1, atr_h4, dec = C["price"], C["atr_h1"], C["atr_h4"], C["dec"]
    lvl = C["sup"] if d > 0 else C["res"]
    if lvl:
        dist = abs(price - lvl["price"]) / atr_h1 if atr_h1 else 9.0
        side = "Destek" if d > 0 else "Direnç"
        if dist <= 0.35:
            pts += 5
            det.append(f"{side} çok yakın: {fmt_num(lvl['price'], dec)} ({lvl['touches']} dokunuş)")
        elif dist <= 0.60:
            pts += 4
        elif dist <= 1.00:
            pts += 2
    leg = C["legs"].get(d)
    if leg:
        lo = fib_price(leg, 0.618)
        hi = fib_price(leg, 0.382)
        if lo is not None and hi is not None:
            if lo > hi:
                lo, hi = hi, lo
            if lo <= price <= hi:
                pts += 4
                det.append("Fiyat fibonacci 0.382–0.618 değer bölgesinde")
            elif atr_h4 and min(abs(price - lo), abs(price - hi)) <= 0.5 * atr_h4:
                pts += 2
    if C["round_lvl"] is not None and abs(price - C["round_lvl"]) <= 0.25 * atr_h1:
        pts += 1
    hit = None
    for name, lv_ in (("önceki gün dip", C["pdl"]), ("önceki gün zirve", C["pdh"]),
                      ("hafta açılışı", C["week_open"])):
        if lv_ and abs(price - lv_) <= 0.5 * atr_h1:
            hit = name
            break
    if hit:
        pts += 2
        det.append(f"{hit.capitalize()} yakını")
    return min(pts, 12), det


def f_candle(C, d):
    pts = 0
    det = []
    h1, h4 = C["h1"], C["h4"]
    cp, names = candle_patterns(h1["bars"], d)
    pts += min(6, cp)
    det.extend(names)
    if h4:
        last = h4["last"]
        rng = max(last["h"] - last["l"], 1e-9)
        pos = (last["c"] - last["l"]) / rng
        if d > 0 and pos >= 0.65:
            pts += 3
        if d < 0 and pos <= 0.35:
            pts += 3
    if h1["n"] >= 3:
        b = h1["bars"]
        if d > 0 and b[-1]["l"] > b[-2]["l"] and b[-1]["c"] > b[-2]["c"]:
            pts += 3
            det.append("H1 daha yüksek dip + yönlü kapanış")
        if d < 0 and b[-1]["h"] < b[-2]["h"] and b[-1]["c"] < b[-2]["c"]:
            pts += 3
            det.append("H1 daha düşük zirve + yönlü kapanış")
    return min(pts, 12), det


def f_session(C, d):
    return C["session_pts"], [C["session_label"]] if C["session_pts"] >= 3 else []


def f_regime(C, d):
    pts = 0
    det = []
    inst, ctx = C["inst"], C["ctx"]
    dxy = ctx.get("dxy_dir") or 0
    if inst.get("usd_inverse") and dxy:
        if d * dxy < 0:
            pts += 4
            det.append("DXY ters korelasyonu sinyali destekliyor (dolar "
                       + ("zayıflıyor" if dxy < 0 else "güçleniyor") + ")")
    if inst.get("group") == "dollar" and dxy:
        if d == dxy:
            pts += 4
            det.append("DXY kendi trendiyle uyumlu")
    if inst.get("group") == "index" and ctx.get("vix") is not None:
        v = ctx["vix"]
        ch = ctx.get("vix_chg") or 0
        if d > 0 and v < 22 and ch <= 2:
            pts += 2
            det.append(f"VIX {v:.1f}: risk iştahı destekliyor")
        elif d < 0 and (v > 22 or ch > 5):
            pts += 2
            det.append(f"VIX {v:.1f}: riskten kaçış satışı destekliyor")
    if C["blackout"]:
        pts = 0
    elif C["upcoming"]:
        pts = min(pts, 2)
    return min(pts, 4), det


def f_div(C, d):
    a = C["div_h4"].get(d)
    b = C["div_h1"].get(d)
    if a == "opposing":
        return 0, ["H4 RSI ayrışması işlem yönünün tersinde (dikkat)"]
    if b == "opposing":
        return 2, ["H1 RSI ayrışması ters"]
    if a == "supporting" or b == "supporting":
        return 5, ["RSI ayrışması işlem yönünü destekliyor"]
    return 4, []


def plan_for(C, d):
    inst = C["inst"]
    cfg = C["cfg"]
    dec = C["dec"]
    price = C["price"]
    atr_h1 = C["atr_h1"]
    h4 = C["h4"]
    h1 = C["h1"]
    s = d
    bars = h1["bars"]
    recent = bars[-12:]
    extreme = min(b["l"] for b in recent) if s > 0 else max(b["h"] for b in recent)
    leg = C["legs"].get(s)
    cands = []
    if h4 and h4["ema20_last"]:
        cands.append(h4["ema20_last"])
    if leg:
        cands.append(fib_price(leg, 0.5))
        cands.append(fib_price(leg, 0.618))
    lvl = C["sup"] if s > 0 else C["res"]
    if lvl:
        cands.append(lvl["price"])
    cands = [c for c in cands if (price - c) * s > 0.05 * atr_h1 and abs(price - c) <= 1.6 * atr_h1]
    if cands:
        trigger = min(cands, key=lambda c: abs(price - c))
    else:
        trigger = price - s * 0.45 * atr_h1
    if abs(price - trigger) <= 0.15 * atr_h1:
        entry = price
        entry_type = "market"
    else:
        entry = trigger
        entry_type = "limit"
    risk_min = 0.9 * atr_h1
    risk_max = 2.6 * atr_h1
    sl_struct = extreme - s * 0.35 * atr_h1
    if (entry - sl_struct) * s > risk_min:
        sl = sl_struct
    else:
        sl = entry - s * risk_min
    if (entry - sl) * s > risk_max:
        sl = entry - s * risk_max
    risk = abs(entry - sl)
    if risk < 1e-9:
        risk = max(atr_h1, price * 0.001)
        sl = entry - s * risk
    invalid = extreme - s * 0.10 * atr_h1
    # iptal seviyesi her zaman giriş ile SL arasında (anlamlı yakınlıkta) olmalı
    if (entry - invalid) * s < 0.25 * risk or (entry - invalid) * s > 1.25 * risk:
        invalid = entry - s * 0.75 * risk
    tp1 = entry + s * 1.0 * risk
    tp2 = entry + s * 2.0 * risk
    for lv_ in sorted(C["levels"], key=lambda x: abs(x["price"] - entry)):
        p = lv_["price"]
        dist = (p - entry) * s
        if 1.6 * risk <= dist <= 2.9 * risk:
            tp2 = p
            break
    tp3 = entry + s * 3.2 * risk
    for lv_ in sorted(C["levels"], key=lambda x: abs(x["price"] - entry)):
        p = lv_["price"]
        dist = (p - entry) * s
        if (tp2 - entry) * s + 0.7 * risk <= dist <= 4.2 * risk:
            tp3 = p
            break
    if (tp2 - tp1) * s < 0.6 * risk:
        tp2 = tp1 + s * 0.8 * risk
    if (tp3 - tp2) * s < 0.6 * risk:
        tp3 = tp2 + s * 0.8 * risk
    bos = False
    if h4:
        highs = [x["p"] for x in h4["swing_highs"][-4:]]
        lows = [x["p"] for x in h4["swing_lows"][-4:]]
        if s > 0 and len(highs) >= 2 and h4["close"] > max(highs[:-1]):
            bos = True
        if s < 0 and len(lows) >= 2 and h4["close"] < min(lows[:-1]):
            bos = True
    d1 = C["d1"]
    if bos and entry_type == "market":
        setup, setup_label = "BREAKOUT", "Yapı kırılımı (BOS) devamı"
    elif entry_type == "limit":
        setup, setup_label = "PULLBACK", "Trend geri çekilmesi (değer bölgesi)"
    elif d1 and d1["dir"] == s and h4 and h4["dir"] == s:
        setup, setup_label = "MOMENTUM", "Trend devamı (momentum)"
    else:
        setup, setup_label = "REVERSAL", "Dönüş denemesi (karşı trend)"
    pv = float(inst.get("point_value") or 1.0)
    account = float(cfg.get("account_size") or 10000)
    risk_pct = float(cfg.get("risk_percent") or 1.0)
    risk_usd = account * risk_pct / 100.0
    lots = risk_usd / (risk * pv) if risk > 0 and pv > 0 else 0.0
    lots = int(lots * 100) / 100.0
    if lots < 0.01:
        lots = 0.01
    rr2 = round(((tp2 - entry) * s) / risk, 2) if risk else 0.0
    rr3 = round(((tp3 - entry) * s) / risk, 2) if risk else 0.0

    def rnd(x):
        return round(float(x), dec)

    return {
        "setup": setup, "setup_label": setup_label,
        "entry": rnd(entry), "entry_type": entry_type,
        "entry_zone": [rnd(trigger - s * 0.35 * atr_h1), rnd(trigger)],
        "market_entry": rnd(price),
        "sl": rnd(sl), "invalid": rnd(invalid),
        "risk": round(risk, 6),
        "tps": [
            {"label": "TP1", "price": rnd(tp1), "r": 1.0, "portion": 0.30},
            {"label": "TP2", "price": rnd(tp2), "r": rr2, "portion": 0.40},
            {"label": "TP3", "price": rnd(tp3), "r": rr3, "portion": 0.30},
        ],
        "rr2": rr2, "rr3": rr3,
        "lots": lots, "risk_usd": round(risk_usd, 2), "point_value": pv,
        "tp2_usd": round(rr2 * risk_usd, 2), "tp3_usd": round(rr3 * risk_usd, 2),
        "dist_to_entry_atr": round(abs(price - entry) / atr_h1, 2) if atr_h1 else 0,
    }


def _evaluate(C, d):
    f = {}
    det = {}
    for key, fn in (("trend", f_trend), ("structure", f_structure), ("momentum", f_momentum),
                    ("volatility", f_volatility), ("level", f_level), ("candle", f_candle),
                    ("session", f_session), ("regime", f_regime), ("div", f_div)):
        p, ds = fn(C, d)
        f[key] = p
        det[key] = ds
    plan = plan_for(C, d)
    rr = plan["rr2"]
    if rr >= 2.5:
        f["rr"] = 10
    elif rr >= 2.0:
        f["rr"] = 8
    elif rr >= 1.6:
        f["rr"] = 5
    elif rr >= 1.3:
        f["rr"] = 2
    else:
        f["rr"] = 0
    weights = C["weights"]
    wsum = 0.0
    wmax = 0.0
    for k, (_label, mx) in FACTOR_META.items():
        w = float(weights.get(k, 1.0))
        wsum += w * max(0, min(mx, f.get(k, 0)))
        wmax += w * mx
    score = 100.0 * wsum / wmax if wmax else 0.0
    thr = C["thr"]
    d1_ok = C["d1_dir"] == d
    h4_ok = C["h4_dir"] == d
    rr_ok = rr >= 1.8
    div_ok = C["div_h4"].get(d) != "opposing"
    news_ok = not C["blackout"]
    sess_ok = not C["rollover"]
    vol_ok = C["atr_pct"] is None or C["atr_pct"] < 0.97
    data_ok = C["full_data"]
    live_ok = not C["stale"]
    gates = [
        {"ok": d1_ok, "text": "D1 trendi işlem yönüyle uyumlu"},
        {"ok": h4_ok, "text": "H4 trendi işlem yönüyle uyumlu"},
        {"ok": rr_ok, "text": "R:R (TP2) ≥ 1:1.8"},
        {"ok": div_ok, "text": "H4'te ters RSI ayrışması yok"},
        {"ok": news_ok, "text": "Yüksek etkili haber penceresinde değil"},
        {"ok": sess_ok, "text": "Rollover penceresinde değil"},
        {"ok": vol_ok, "text": "Oynaklık aşırı zirvede değil"},
        {"ok": data_ok, "text": "Veri kalitesi tam (D1+H4+H1)"},
        {"ok": live_ok, "text": "Piyasa açık / veri taze"},
        {"ok": score >= thr, "text": f"Skor eşiği ({thr}) aşıldı"},
    ]
    all_ok = all(g["ok"] for g in gates)
    if all_ok:
        grade = "A+"
    elif score >= 75 and d1_ok and rr_ok and news_ok:
        grade = "A"
    elif score >= 65:
        grade = "B"
    else:
        grade = "C"
    if not data_ok and grade == "A+":
        grade = "A"
    # eksikler: A+ için başarısız kapılar + zayıf faktörler
    needs = [g["text"] for g in gates if not g["ok"]]
    short = []
    for k, (label, mx) in FACTOR_META.items():
        p = f.get(k, 0)
        if p < 0.55 * mx:
            short.append((mx - p, f"{label} ({p}/{mx})"))
    short.sort(key=lambda x: -x[0])
    needs.extend([s[1] for s in short[:3]])
    factor_list = [{"key": k, "label": FACTOR_META[k][0], "points": f.get(k, 0), "max": FACTOR_META[k][1]}
                   for k in FACTOR_META]
    shares = {}
    for k, (_label, mx) in FACTOR_META.items():
        w = float(weights.get(k, 1.0))
        shares[k] = round((w * max(0, min(mx, f.get(k, 0)))) / wsum, 4) if wsum else 0.0
    # gerekçeler (yalnızca katkı veren faktörlerden)
    reasons = []
    for k, (_label, mx) in FACTOR_META.items():
        if f.get(k, 0) >= mx * 0.5:
            for t in det.get(k, []):
                if t not in reasons:
                    reasons.append(t)
    reasons.append(f"R:R 1:{rr:.2f} (TP2) → TP3 1:{plan['rr3']:.2f}")
    if plan["entry_type"] == "limit":
        reasons.append("Giriş limit: değer bölgesine geri çekilme bekleniyor")
    reasons = reasons[:8]
    # senaryolar (olası ters tepme)
    dec = C["dec"]
    inv_txt = ("altında" if d > 0 else "üzerinde")
    scenarios = [
        f"Yapı bozulması: H1 kapanış {fmt_num(plan['invalid'], dec)} {inv_txt} → kurgu iptal, işlem açmayın (SL {fmt_num(plan['sl'], dec)}).",
    ]
    h4 = C["h4"]
    if h4 and h4["ema50_last"]:
        scenarios.append(
            f"Trend zayıflaması: H4 kapanış {fmt_num(h4['ema50_last'], dec)} {'altında' if d > 0 else 'üzerinde'} "
            f"(EMA50) → TP1'de kısmi kâr alın, kalanı başabaşa çekin.")
    ctx = C["ctx"]
    if C["inst"].get("usd_inverse") and ctx.get("dxy_ema50"):
        scenarios.append(
            f"Dolar kırılması: DXY'de H4 kapanış {fmt_num(ctx['dxy_ema50'], 3)} üzerine → dolar güçlenir, "
            f"{C['inst'].get('name_tr')} üzerinde baskı; sinyalden vazgeçin.")
    if C["inst"].get("group") == "index" and ctx.get("vix") is not None:
        scenarios.append(f"Risk iştahı bozulursa (VIX > {max(22.0, ctx['vix'] * 1.3):.0f} veya günlük +%5) → endeks long'larını kapatın.")
    # tavsiyeler
    adv = []
    name = C["inst"].get("name_tr") or C["inst"].get("id")
    z0, z1 = plan["entry_zone"]
    if plan["entry_type"] == "limit":
        adv.append(f"Limit giriş: fiyat {fmt_num(min(z0, z1), dec)}–{fmt_num(max(z0, z1), dec)} bölgesine geri çekilmezse kovalamayın; "
                   f"bölgeye değmeden TP1 görülürse sinyal iptal.")
    else:
        adv.append(f"Piyasa girişi: {name} {fmt_num(plan['entry'], dec)} seviyesinden {plan['lots']} lot girilebilir; "
                   f"{fmt_num(plan['invalid'], dec)} {inv_txt} H1 kapanışta çıkın.")
    if C["upcoming"]:
        ev = C["upcoming"][0]
        mins = max(0, (ev["t"] - C["now"]) // 60)
        adv.append(f"Yaklaşan haber: {ev['title']} ({ev['country']}, {ev['impact']}) {mins} dk sonra — "
                   f"haber öncesi pozisyonu yarıya indirin veya girişi haber sonrasına bırakın.")
    if C["blackout"]:
        adv.append("Şu an yüksek etkili haber penceresindesiniz; bu sinyal ancak haber sonrası teyitle alınmalı.")
    adv.append("Aynı gruptan ikinci sinyal açmayın (korelasyon riski). Toplam açık risk hesabın %3'ünü geçmesin.")
    if grade != "A+":
        adv.append(f"A+ değil ({grade}): skor {score:.0f}/{thr}. Bildirim gönderilmedi, izleme listesinde.")
    return {"dir": d, "score": round(score, 1), "grade": grade, "gates": gates,
            "needs": needs[:5], "factors": factor_list, "factor_shares": shares,
            "plan": plan, "reasons": reasons, "advice": adv, "scenarios": scenarios,
            "invalidate_text": f"H1 kapanış {fmt_num(plan['invalid'], dec)} {inv_txt} olursa kurgu iptal"}


def analyze(inst, tf_bars, ctx, cfg, perf, now):
    tf = {k: bundle(tf_bars.get(k) or [], k) for k in ("D1", "H4", "H1")}
    h1, h4, d1 = tf["H1"], tf["H4"], tf["D1"]
    if not h1:
        return None
    price = float(inst.get("_price") or h1["close"])
    dec = int(inst.get("decimals", 2) or 2)
    atr_h1 = h1["atr_last"] or (price * 0.002)
    atr_h4 = h4["atr_last"] if (h4 and h4["atr_last"]) else atr_h1 * 2.0
    warnings = []
    stale = (now - h1["last"]["t"]) > 3 * 3600
    if stale and inst.get("group") != "crypto":
        warnings.append("Piyasa kapalı görünüyor (son H1 mum: "
                        + time.strftime("%a %H:%M", time.gmtime(h1["last"]["t"])) + " UTC)")
    tol = max(atr_h1 * 0.75, price * 0.0008)
    pts = []
    for tfb, wgt in ((d1, 2.0), (h4, 1.5), (h1, 1.0)):
        if not tfb:
            continue
        for x in tfb["swing_highs"][-12:]:
            pts.append((x["p"], wgt))
        for x in tfb["swing_lows"][-12:]:
            pts.append((x["p"], wgt))
    levels = cluster_levels(pts, tol)
    levels = [l for l in levels if l["touches"] >= 2 or l["strength"] >= 1.5]
    sup, res = nearest_levels(levels, price)
    fib_src = (h4 or h1)["bars"]
    legs = {1: impulse_leg(fib_src, 1), -1: impulse_leg(fib_src, -1)}
    pdh, pdl, wopen = day_levels(h1["bars"])
    blackout, upcoming = news_context(inst, ctx, now, cfg)
    sess_pts, sess_label, rollover = session_info(now)
    full = bool(d1 and h4 and h1["n"] >= 100 and h4["n"] >= 50 and d1["n"] >= 180)
    if not full:
        warnings.append(f"Veri derinliği sınırlı ({h1['n']}/{h4['n'] if h4 else 0}/{d1['n'] if d1 else 0} bar) → A+ yerine en fazla A")
    if not h4:
        warnings.append("H4 verisi yok; kurgu kalitesi düşürüldü")
    if blackout:
        warnings.append("Yüksek etkili haber penceresi (±15 dk)")
    if rollover:
        warnings.append("Rollover penceresi (spread genişlemesi)")
    div_h4 = {}
    div_h1 = {}
    for dd in (1, -1):
        div_h4[dd] = rsi_divergence(h4["bars"], h4["rsi"], dd) if h4 else "none"
        div_h1[dd] = rsi_divergence(h1["bars"], h1["rsi"], dd)
    perf = perf or {}
    weights = perf.get("weights") or {}
    thr_all = perf.get("thresholds") or {}
    thr = int(thr_all.get("per_instrument", {}).get(inst["id"], thr_all.get("global", cfg.get("min_score_a_plus", 85))))
    C = {
        "inst": inst, "cfg": cfg, "weights": weights, "now": now, "dec": dec,
        "price": price, "atr_h1": atr_h1, "atr_h4": atr_h4, "tol": tol,
        "tf": tf, "d1": d1, "h4": h4, "h1": h1,
        "d1_dir": d1["dir"] if d1 else 0, "h4_dir": h4["dir"] if h4 else 0, "h1_dir": h1["dir"],
        "levels": levels, "sup": sup, "res": res, "legs": legs,
        "pdh": pdh, "pdl": pdl, "week_open": wopen,
        "round_lvl": round_level(price, dec),
        "atr_pct": h1["atr_pct"], "full_data": full,
        "stale": stale, "blackout": blackout, "upcoming": upcoming, "rollover": rollover,
        "session_pts": sess_pts, "session_label": sess_label,
        "ctx": ctx, "thr": thr, "div_h4": div_h4, "div_h1": div_h1,
    }
    r_long = _evaluate(C, 1)
    r_short = _evaluate(C, -1)
    best = r_long if r_long["score"] >= r_short["score"] else r_short
    d = best["dir"]
    out = dict(best)
    out.update({
        "id": inst["id"], "name": inst.get("name_tr") or inst["id"], "tv": inst.get("tv"),
        "group": inst.get("group"), "decimals": dec, "price": round(price, dec),
        "bias": "AL" if d > 0 else "SAT",
        "setup": best["plan"]["setup"], "setup_label": best["plan"]["setup_label"],
        "tf_dirs": {"D1": C["d1_dir"], "H4": C["h4_dir"], "H1": C["h1_dir"]},
        "rsi_h4": round(h4["rsi_last"], 1) if (h4 and h4["rsi_last"] is not None) else None,
        "adx_h4": round(h4["adx_last"], 1) if (h4 and h4["adx_last"] is not None) else None,
        "atr_pct": round((h1["atr_pct"] or 0) * 100, 0) if h1["atr_pct"] is not None else None,
        "key_levels": {
            "support": [round(x["price"], dec) for x in sorted([l for l in levels if l["price"] < price], key=lambda x: -x["price"])[:2]],
            "resistance": [round(x["price"], dec) for x in sorted([l for l in levels if l["price"] > price], key=lambda x: x["price"])[:2]],
        },
        "stale": stale, "blackout": blackout,
        "news_soon": [{"t": e["t"], "title": e["title"], "country": e["country"], "impact": e["impact"]} for e in upcoming],
        "warnings": warnings,
        "data_depth": {"H1": h1["n"], "H4": h4["n"] if h4 else 0, "D1": d1["n"] if d1 else 0},
        "generated": now, "threshold": thr,
    })
    return out
