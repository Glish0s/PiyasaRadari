"""A+ / A sinyal motoru: çoklu zaman dilimi konfluens puanlaması, order flow,
plan, senaryolar."""
import time

import orderflow
import breakout
from indicators import ema, rsi, macd, atr, adx, stoch, bollinger, percentile_rank
from structure import (swings, swing_bias, cluster_levels, nearest_levels, impulse_leg,
                       fib_price, round_level, candle_patterns, rsi_divergence)
from util import fmt_num

FACTOR_META = {
    "trend": ("Trend uyumu (D1/H4/H1/M30/M15)", 27),
    "structure": ("Piyasa yapısı", 17),
    "momentum": ("Momentum", 15),
    "volatility": ("Oynaklık / ADX", 10),
    "level": ("Seviye konfluensi", 12),
    "candle": ("Mum onayı", 15),
    "session": ("Seans zamanlaması", 4),
    "rr": ("Risk / ödül", 10),
    "regime": ("Kross-piyasa rejimi", 4),
    "div": ("RSI ayrışması", 5),
    "flow": ("Order flow (hacim/CVD/VWAP)", 12),
    "liquidity": ("Likidite & dengesizlik", 10),
}

DEFAULT_WEIGHTS = {
    "trend": 1.05, "structure": 1.1, "momentum": 1.05, "volatility": 1.1, "level": 0.8,
    "candle": 1.0, "session": 1.0, "rr": 1.0, "regime": 0.9, "div": 1.0,
    "flow": 0.75, "liquidity": 0.8,
}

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
    """(blackout, upcoming, post) döner.

    blackout: yüksek etkili haber ±15 dk, öncesinde `news_pre_minutes` (varsayılan 60 dk)
    veya orta etkili haber ±5 dk penceresi. Yani yüksek etkili haberden önceki son
    saatte yeni sinyal açılmaz (haber öncesi giriş yapılmaz).
    upcoming: yaklaşan haberler (uyarı için).
    post: son 60 dk içinde geçmiş yüksek etkili haberler (haber sonrası teyit için)."""
    curs = inst.get("news_ccy") or ["USD"]
    wind = int(cfg.get("news_blackout_minutes", 15)) * 60
    mwind = int(cfg.get("news_medium_minutes", 5)) * 60
    pre = int(cfg.get("news_pre_minutes", 60)) * 60
    warn = int(cfg.get("news_warn_hours", 3)) * 3600
    blackout = False
    upcoming = []
    post = []
    for e in ctx.get("news") or []:
        c = e.get("country")
        if c != "All" and c not in curs:
            continue
        if c == "All" and e.get("impact") != "high":
            continue
        dt = e["t"] - now
        if e.get("impact") == "high":
            if -wind <= dt <= wind or 0 < dt <= pre:
                blackout = True
            if -3600 <= dt < 0:
                post.append(e)
        else:
            if -mwind <= dt <= mwind:
                blackout = True
        if -wind <= dt <= warn:
            upcoming.append(e)
    post.sort(key=lambda x: -x["t"])
    return blackout, upcoming[:3], post[:2]


def post_news_state(post, h1_bars, now, d):
    """Haber sonrası teyit: ('none' | 'ok' | 'wait', açıklama metni).

    Yüksek etkili haberden sonra en az 5 dk beklenir; ardından haber anından sonra
    açılmış ve tamamlanmış son H1 mumunun yönü işlem yönüyle aynı olana kadar
    sinyal açılmaz ("haber sonrası teyit bekliyor")."""
    if not post:
        return "none", None
    e = post[0]
    et = int(e["t"])
    if now < et + 300:
        return "wait", f"Haber yeni: {e.get('title')} — 5 dk bekleme"
    after = [b for b in h1_bars if b["t"] >= et and b["t"] + 3600 <= now]
    if not after:
        return "wait", "Haber sonrası ilk H1 mumu kapanmadı"
    b = after[-1]
    if (b["c"] - b["o"]) * d > 0:
        return "ok", (f"Haber sonrası H1 mumu ({time.strftime('%H:%M', time.gmtime(b['t']))} UTC) "
                      f"yönü teyit etti")
    return "wait", "Haber sonrası H1 mumu yönü ters — teyit bekleniyor"


def _zone_dist(z, price):
    if z is None:
        return None
    if z["bottom"] <= price <= z["top"]:
        return 0.0
    return min(abs(price - z["bottom"]), abs(price - z["top"]))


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
    m30, m15 = C.get("m30"), C.get("m15")
    if m30 and aligned(m30["ema20_last"], m30["ema50_last"]):
        pts += 2
        det.append("M30 EMA20/EMA50 uyumlu")
    if m15 and aligned(m15["ema20_last"], m15["ema50_last"]):
        pts += 1
        det.append("M15 EMA20/EMA50 uyumlu")
    return min(pts, 27), det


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
    m30, m15 = C.get("m30"), C.get("m15")
    if m30 and m30["swing_bias"] * d > 0:
        pts += 2
        det.append(f"M30 swing yapısı: {m30['swing_label']}")
    if m15 and m15["swing_bias"] * d >= 0:
        pts += 1
    return min(pts, 17), det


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
    m30, m15 = C.get("m30"), C.get("m15")
    for buf, add, name in ((m30, 2, "M30"), (m15, 1, "M15")):
        if buf and buf["rsi_last"] is not None:
            r = buf["rsi_last"]
            if d > 0 and 48 <= r <= 68:
                pts += add
                det.append(f"RSI({name}) {r:.0f}: sağlıklı yükseliş bandında")
            elif d < 0 and 32 <= r <= 52:
                pts += add
                det.append(f"RSI({name}) {r:.0f}: sağlıklı düşüş bandında")
    return min(pts, 15), det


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
    m30 = C.get("m30")
    if m30 and m30["adx_last"] is not None:
        am = m30["adx_last"]
        if am >= 25:
            pts += 2
            det.append(f"ADX(M30) {am:.0f}: trend güçlü")
        elif am >= 20:
            pts += 1
    return min(pts, 10), det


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
    m30, m15 = C.get("m30"), C.get("m15")
    if m30 and len(m30["bars"]) >= 2:
        bm = m30["bars"]
        if d > 0 and bm[-1]["c"] > bm[-1]["o"] and bm[-1]["c"] > bm[-2]["c"]:
            pts += 2
            det.append("M30 yönlü kapanış")
        if d < 0 and bm[-1]["c"] < bm[-1]["o"] and bm[-1]["c"] < bm[-2]["c"]:
            pts += 2
            det.append("M30 yönlü kapanış")
    if m15 and len(m15["bars"]) >= 2:
        bm = m15["bars"]
        if d > 0 and bm[-1]["c"] > bm[-1]["o"]:
            pts += 1
            det.append("M15 yönlü kapanış")
        if d < 0 and bm[-1]["c"] < bm[-1]["o"]:
            pts += 1
            det.append("M15 yönlü kapanış")
    return min(pts, 15), det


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


def f_flow(C, d):
    """Order flow: CVD eğimi/ayrışması, RVOL, absorpsiyon, VWAP kontrolü."""
    pts = 0
    det = []
    of = C.get("of")
    if not of:
        return 2, ["Order flow verisi yok (yetersiz hacim serisi)"]
    bars = of["bars"]
    last = bars[-1]
    atr_h1 = C["atr_h1"]
    price = C["price"]
    # 1) CVD eğimi — akış işlem yönünde mi (max 4)
    sl = orderflow.cvd_slope_rel(bars, of["cvd"], 12, of["proxy"])
    if sl * d >= 0.08:
        pts += 4
        det.append("CVD akışı işlem yönünde güçlü (alıcı/satıcı kontrolü)")
    elif sl * d >= 0.02:
        pts += 2
        det.append("CVD akışı hafifçe işlem yönünde")
    elif sl * d <= -0.08:
        det.append("CVD akışı işlem yönünün tersinde (dikkat)")
    # 2) CVD / fiyat ayrışması — birikim/dağıtım izi (max 3)
    dv = orderflow.cvd_divergence(bars, of["cvd"], d)
    if dv == "supporting":
        pts += 3
        det.append("CVD/fiyat ayrışması: birikim-dağıtım işlem yönünü destekliyor")
    elif dv == "opposing":
        det.append("CVD/fiyat ayrışması ters (dağıtım/birikim şüphesi)")
    # 3) RVOL + yönlü kapanış (max 3)
    rv = of.get("rvol")
    if rv is not None and (last["c"] - last["o"]) * d > 0:
        if rv >= 1.8:
            pts += 3
            det.append(f"RVOL {rv:.1f}: kurumsal hacim kapanışı yönü destekliyor")
        elif rv >= 1.3:
            pts += 1
    # 4) absorpsiyon — yüksek hacim + dar gövde + fitil reddi (max 2)
    ab = orderflow.absorption(bars, d) if of["vol_ok"] else None
    if ab:
        pts += 2
        det.append(f"Absorpsiyon: RVOL {ab['rvol']:.1f} ile yönlü fitil reddi (büyük oyuncu emilimi)")
    # 5) VWAP kontrolü (max 2) — absorpsiyon/akışla aynı anda sayılmaz
    vw = of.get("vwap")
    if vw is not None and not ab:
        if (price - vw) * d > 0.15 * atr_h1:
            pts += 2
            det.append("Fiyat VWAP'ın kontrol tarafında")
        elif abs(price - vw) <= 0.25 * atr_h1:
            pts += 1
    pts = min(pts, 12)
    if not of["vol_ok"]:
        pts = min(pts, 6)
        det.append("Hacim verisi yok (FX): order flow aralık proxy'siyle hesaplandı")
    return pts, det


def f_liquidity(C, d):
    """Likidite ve dengesizlik: stop avı (sweep), FVG, order block, prim/iskonto."""
    pts = 0
    det = []
    of = C.get("of")
    if not of:
        return 2, ["Likidite verisi yok"]
    atr_h1 = C["atr_h1"]
    price = C["price"]
    now = C["now"]
    # 1) likidite süpürmesi (stop avı) — son 24 saat (max 4)
    sw = of["sweep"].get("bull" if d > 0 else "bear")
    if sw and (now - int(sw["t"])) <= 24 * 3600:
        pts += 4
        det.append("Likidite süpürmesi (stop avı) " + ("dip tarafında" if d > 0 else "zirve tarafında")
                   + " — geri dönüş başladı")
    # 2) FVG (dengesizlik) bölgesi (max 3)
    fv = orderflow.nearest_fvg(of.get("fvg") or [], d, price)
    dz = _zone_dist(fv, price)
    if fv is not None and dz is not None:
        if dz <= 1.0 * atr_h1:
            pts += 3
            det.append("FVG dengesizlik bölgesi fiyatın yanında" + (" (taze)" if fv.get("fresh") else ""))
        elif dz <= 2.0 * atr_h1:
            pts += 1
    # 3) Order block bölgesi (max 2)
    ob = orderflow.nearest_ob(of.get("ob") or [], d, price)
    dzo = _zone_dist(ob, price)
    if ob is not None and dzo is not None and dzo <= 0.8 * atr_h1:
        pts += 2
        det.append("Order block bölgesi fiyatın yanında")
    # 4) prim / iskonto (max 1)
    rg = of.get("range")
    if rg:
        if d > 0 and rg["pos"] <= 0.5:
            pts += 1
            det.append("Fiyat işlem aralığının iskonto yarısında (alım için uygun)")
        if d < 0 and rg["pos"] >= 0.5:
            pts += 1
            det.append("Fiyat işlem aralığının prim yarısında (satım için uygun)")
    return min(pts, 10), det


def exits_key(cfg):
    """Çıkış ayarı imzası: tp1/tp2/tp3 R çarpanı + paylar (ör. "0.500/2.000/3.200/1.000/0.000/0.000").

    Hedefler artık gerçek seviyeye oturtulur (nokta atışı); `main._replan` eski sinyalleri
    yalnızca bu imza değiştiğinde sabit R'ye göre yeniden hizalar — ayar aynıysa seviyeye
    oturtulmuş hedefler her taramada sıfırlanmaz."""
    cfg = cfg or {}
    ex = cfg.get("exits") or {}
    try:
        tp1_r = float(ex.get("tp1_r", cfg.get("tp1_r", 0.8)) or 0.8)
    except Exception:  # noqa: BLE001
        tp1_r = 0.8
    try:
        tp2_r = float(ex.get("tp2_r")) if ex.get("tp2_r") is not None else 2.0
    except Exception:  # noqa: BLE001
        tp2_r = 2.0
    try:
        tp3_r = float(ex.get("tp3_r")) if ex.get("tp3_r") is not None else 3.2
    except Exception:  # noqa: BLE001
        tp3_r = 3.2
    try:
        portions = [float(x) for x in (ex.get("portions") or [0.30, 0.40, 0.30])][:3]
    except Exception:  # noqa: BLE001
        portions = [0.30, 0.40, 0.30]
    while len(portions) < 3:
        portions.append(0.0)
    return "%.3f/%.3f/%.3f/%s" % (tp1_r, tp2_r, tp3_r,
                                   "/".join("%.3f" % x for x in portions))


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
    # Giriş adayları: (fiyat, konfluens ağırlığı). Ağırlık kaynağın gücünü taşır — aynı
    # bölgede birden çok faktör birleşirse (EMA + fib + destek/direnç + VWAP/POC + FVG/OB)
    # ağırlıklar toplanır: giriş "nokta atışı" en güçlü konfluens bölgesine konur.
    cands = []

    def add_c(v, w):
        if v is None:
            return
        try:
            v = float(v)
        except Exception:  # noqa: BLE001
            return
        if v > 0:
            cands.append((v, float(w)))

    if h4 and h4["ema20_last"]:
        add_c(h4["ema20_last"], 1.4)
    if leg:
        add_c(fib_price(leg, 0.5), 1.2)
        add_c(fib_price(leg, 0.618), 1.2)
    lvl = C["sup"] if s > 0 else C["res"]
    if lvl:
        add_c(lvl["price"], 2.0)
    # order flow seviyeleri (VWAP, POC, değer alanı, FVG, order block) giriş bölgesine katılır
    of = C.get("of")
    if of:
        add_c(of.get("vwap"), 1.5)
        vp = of.get("vp")
        if vp:
            add_c(vp["poc"], 2.0)
            add_c(vp["val"] if s > 0 else vp["vah"], 1.5)
        fv = orderflow.nearest_fvg(of.get("fvg") or [], s, price)
        if fv is not None:
            add_c(fv["top"] if s > 0 else fv["bottom"], 1.2)
        ob = orderflow.nearest_ob(of.get("ob") or [], s, price)
        if ob is not None:
            add_c(ob["top"] if s > 0 else ob["bottom"], 1.5)
    cands = [(c_, w_) for c_, w_ in cands
             if (price - c_) * s > 0.05 * atr_h1 and abs(price - c_) <= 1.6 * atr_h1]
    trigger = None
    if cands:
        # Konfluens bölgesi: 0.25 ATR içindeki adaylar aynı bölge sayılır, ağırlıkları
        # toplanır; fiyata yakınlıkla dengelenir (1.0 ATR üstü limit giriş "geç kalmış" olur).
        tol_c = 0.25 * atr_h1
        best_c = None
        for c_, _w in cands:
            wsum = sum(w2 for c2, w2 in cands if abs(c2 - c_) <= tol_c)
            dist = abs(price - c_) / atr_h1 if atr_h1 else 9.0
            if dist > 0.9:
                continue
            sc_c = wsum / (1.0 + 0.6 * dist)
            if best_c is None or sc_c > best_c[0]:
                best_c = (sc_c, c_)
        if best_c is not None:
            trigger = best_c[1]
    if trigger is None:
        # gerçek seviye yoksa uydurma limit koyma: piyasadan gir (eskiden 0.45 ATR aşağıya
        # keyfi bir limit konuyordu → "giriş seviyeden alakasız" görünüyordu)
        entry = price
        entry_type = "market"
        trigger = price
    elif abs(price - trigger) <= 0.15 * atr_h1:
        entry = price
        entry_type = "market"
    else:
        entry = trigger
        entry_type = "limit"
    # --- yapısal SL: girişin ters tarafındaki GERÇEK seviyelerin (son 12 bar ucu, H1/H4
    # swing'leri, destek/direnç kümeleri, önceki gün ucu) ötesine küçük tamponla konur.
    # Eski kod 0.9 ATR'ye zorluyor / 2.6 ATR'ye kırpıyordu → SL seviyeden kopuk olabiliyordu.
    sl_cands = []
    ex_c = extreme - s * 0.15 * atr_h1
    if (entry - ex_c) * s > 0.05 * atr_h1:
        sl_cands.append(ex_c)
    h1_sw = (h1.get("swing_lows") or [])[-6:] if s > 0 else (h1.get("swing_highs") or [])[-6:]
    for sw_ in h1_sw:
        try:
            p_ = float(sw_.get("p") if isinstance(sw_, dict) else sw_)
        except Exception:  # noqa: BLE001
            continue
        if (entry - p_) * s > 0.05 * atr_h1:
            sl_cands.append(p_ - s * 0.15 * atr_h1)
    if h4:
        h4_sw = (h4.get("swing_lows") or [])[-4:] if s > 0 else (h4.get("swing_highs") or [])[-4:]
        for sw_ in h4_sw:
            try:
                p_ = float(sw_.get("p") if isinstance(sw_, dict) else sw_)
            except Exception:  # noqa: BLE001
                continue
            if (entry - p_) * s > 0.05 * atr_h1:
                sl_cands.append(p_ - s * 0.20 * atr_h1)
    for lv_ in C.get("levels") or []:
        try:
            p_ = float(lv_["price"])
        except Exception:  # noqa: BLE001
            continue
        if (entry - p_) * s > 0.05 * atr_h1:
            sl_cands.append(p_ - s * 0.15 * atr_h1)
    pday = C.get("pdl") if s > 0 else C.get("pdh")
    if pday and (entry - float(pday)) * s > 0.05 * atr_h1:
        sl_cands.append(float(pday) - s * 0.15 * atr_h1)
    sl_cands = sorted({round(x, 8) for x in sl_cands if x and x > 0},
                      key=lambda x: abs(entry - x))
    min_risk = 0.55 * atr_h1
    best_sl = None
    for cand in sl_cands:
        if (entry - cand) * s >= min_risk:
            best_sl = cand
            break
    if best_sl is None:
        # tüm yapısal adaylar çok yakın: en korunaklı (en uzak) yapı; hiç aday yoksa ATR
        best_sl = max(sl_cands, key=lambda x: (entry - x) * s) if sl_cands else entry - s * 0.6 * atr_h1
    sl = best_sl
    risk = abs(entry - sl)
    if risk < 1e-9:
        risk = max(atr_h1, price * 0.001)
        sl = entry - s * risk
    invalid = extreme - s * 0.10 * atr_h1
    # iptal seviyesi her zaman giriş ile SL arasında (anlamlı yakınlıkta) olmalı
    if (entry - invalid) * s < 0.25 * risk or (entry - invalid) * s > 1.25 * risk:
        invalid = entry - s * 0.75 * risk
    ex = cfg.get("exits") or {}
    portions = ex.get("portions") or [0.30, 0.40, 0.30]
    tp1_r = float(ex.get("tp1_r", cfg.get("tp1_r", 0.8)) or 0.8)
    tp2_r = float(ex.get("tp2_r")) if ex.get("tp2_r") is not None else 2.0
    tp3_r = float(ex.get("tp3_r")) if ex.get("tp3_r") is not None else 3.2

    def snap_target(prefer_r, lo_r, hi_r):
        """Tercih edilen R'ye en yakın gerçek seviye (nokta atışı hedef); yoksa None.

        Seviyeler `C["levels"]`: D1/H4/H1 swing kümeleri + VWAP/POC/VAH/VAL/FVG/OB —
        fiyatın gerçekten tepki verdiği seviyeler. [lo_r, hi_r] × risk bandı dışındakiler
        alınmaz; tercih edilen R'ye yakınlık + seviye gücü (dokunuş/konfluens) ile seçilir.
        Hedef seviyenin tam kendisine konur (mum o seviyeye dokununca TP dolar)."""
        if risk <= 0:
            return None
        best = None
        best_sc = None
        for lv_ in C.get("levels") or []:
            try:
                p = float(lv_["price"])
            except Exception:  # noqa: BLE001
                continue
            dist = (p - entry) * s
            if dist <= 0:
                continue
            r_mul = dist / risk
            if r_mul < lo_r or r_mul > hi_r:
                continue
            st_ = min(3.0, float(lv_.get("strength") or 1.0))
            sc_t = abs(r_mul - prefer_r) - 0.06 * st_
            if best_sc is None or sc_t < best_sc:
                best_sc = sc_t
                best = p
        return best

    # --- nokta atışı hedefler: sabit R yerine gerçek seviyeye oturt (bant içindeyse) ---
    t1 = snap_target(tp1_r, tp1_r * 0.6, tp1_r * 1.6)
    tp1 = t1 if t1 is not None else entry + s * tp1_r * risk
    t2 = snap_target(tp2_r, max(1.9, tp2_r * 0.75), tp2_r * 1.45)
    tp2 = t2 if t2 is not None else entry + s * tp2_r * risk
    lo3 = max((tp2 - entry) * s / risk + 0.7 if risk > 0 else 0.0, tp3_r * 0.75)
    t3 = snap_target(tp3_r, lo3, tp3_r * 1.4)
    tp3 = t3 if t3 is not None else entry + s * tp3_r * risk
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
    sw = None
    near_ob = False
    if of:
        sw = of["sweep"].get("bull" if s > 0 else "bear")
        ob = orderflow.nearest_ob(of.get("ob") or [], s, price)
        dzo = _zone_dist(ob, price)
        near_ob = dzo is not None and dzo <= 1.2 * atr_h1
    if sw and (C["now"] - int(sw["t"])) <= 24 * 3600 and entry_type == "limit":
        setup, setup_label = "SWEEP", "Likidite süpürmesi (stop avı) sonrası geri dönüş"
    elif near_ob and entry_type == "limit":
        setup, setup_label = "OB", "Order block geri testi"
    elif bos and entry_type == "market":
        setup, setup_label = "BREAKOUT", "Yapı kırılımı (BOS) devamı"
    elif entry_type == "limit":
        setup, setup_label = "PULLBACK", "Trend geri çekilmesi (değer bölgesi)"
    elif d1 and d1["dir"] == s and h4 and h4["dir"] == s:
        setup, setup_label = "MOMENTUM", "Trend devamı (momentum)"
    else:
        setup, setup_label = "REVERSAL", "Dönüş denemesi (karşı trend)"
    pv = float(inst.get("point_value") or 1.0)
    # ters kotasyonlu parite (ör. USDJPY → JPY): kâr/zarar fiyat farkı × fiyat → fiyata bölünür
    # (backtest'teki `pnl_div == "price"` kuralıyla aynı; lot hesabı da USD riskine göre olur)
    pnl_div = inst.get("pnl_div") or None
    pv_usd = (pv / price) if (pnl_div == "price" and price) else pv
    account = float(cfg.get("account_size") or 10000)
    risk_pct = float(cfg.get("risk_percent") or 1.0)
    risk_usd = account * risk_pct / 100.0
    lots = risk_usd / (risk * pv_usd) if risk > 0 and pv_usd > 0 else 0.0
    lots = int(lots * 100) / 100.0
    if lots < 0.01:
        lots = 0.01
    rr1 = round(((tp1 - entry) * s) / risk, 2) if risk else 0.0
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
            {"label": "TP1", "price": rnd(tp1), "r": rr1, "portion": portions[0]},
            {"label": "TP2", "price": rnd(tp2), "r": rr2, "portion": portions[1]},
            {"label": "TP3", "price": rnd(tp3), "r": rr3, "portion": portions[2]},
        ],
        "portions": portions,
        "rr2": rr2, "rr3": rr3, "tp1_r": rr1,
        "exits_key": exits_key(cfg),
        "trail_r": float(ex.get("trail_r", 0.0) or 0.0),
        "trail_from": int(ex.get("trail_from", 99) or 99),
        "be_at_r": float(ex.get("be_at_r", 0.0) or 0.0),
        "be_lock_r": float(ex.get("be_lock_r", 0.0) or 0.0),
        "lots": lots, "risk_usd": round(risk_usd, 2), "point_value": pv,
        "pnl_div": pnl_div,
        "tp2_usd": round(rr2 * risk_usd, 2), "tp3_usd": round(rr3 * risk_usd, 2),
        "dist_to_entry_atr": round(abs(price - entry) / atr_h1, 2) if atr_h1 else 0,
    }


def _evaluate(C, d):
    f = {}
    det = {}
    for key, fn in (("trend", f_trend), ("structure", f_structure), ("momentum", f_momentum),
                    ("volatility", f_volatility), ("level", f_level), ("candle", f_candle),
                    ("session", f_session), ("regime", f_regime), ("div", f_div),
                    ("flow", f_flow), ("liquidity", f_liquidity)):
        p, ds = fn(C, d)
        f[key] = p
        det[key] = ds
    plan = plan_for(C, d)
    # Kırılım Nöbetçisi: sıkışmadan hacimli/güçlü kırılım tetiklendiyse kurgu KIRILIM olur
    # (skip_setups listesine takılmaz; seviye/stop planı plan_for'dan aynen gelir)
    bo = C.get("bo") or {}
    if (bo.get("triggered") and int(bo.get("break_dir") or 0) == int(d)
            and int(bo.get("score") or 0) >= int((((C.get("cfg") or {}).get("breakout") or {})
                                                  .get("trigger_min", 40)) or 40)
            and plan.get("setup") in ("BREAKOUT", "PULLBACK", "REVERSAL", "OB")):
        plan["setup"] = "KIRILIM"
        plan["setup_label"] = "Sıkışma kırılımı (hacimli çıkış)"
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
    conf_state, conf_txt = post_news_state(C.get("post") or [], C["h1"]["bars"], C["now"], d)
    confirm_ok = conf_state != "wait"
    gates = [
        {"ok": d1_ok, "text": "D1 trendi işlem yönüyle uyumlu"},
        {"ok": h4_ok, "text": "H4 trendi işlem yönüyle uyumlu"},
        {"ok": rr_ok, "text": "R:R (TP2) ≥ 1:1.8"},
        {"ok": div_ok, "text": "H4'te ters RSI ayrışması yok"},
        {"ok": news_ok, "text": "Haber penceresinde değil"},
        {"ok": confirm_ok, "text": "Haber sonrası H1 teyidi"
         + (f" — {conf_txt}" if (not confirm_ok and conf_txt) else "")},
        {"ok": sess_ok, "text": "Rollover penceresinde değil"},
        {"ok": vol_ok, "text": "Oynaklık aşırı zirvede değil"},
        {"ok": data_ok, "text": "Veri kalitesi tam (D1+H4+H1)"},
        {"ok": live_ok, "text": "Piyasa açık / veri taze"},
        {"ok": score >= thr, "text": f"Skor eşiği ({thr}) aşıldı"},
    ]
    # güçlü momentum barına karşı (ters yöne) sinyal: son kapanmış H1 gövdesi ≥ 0,9 ATR ise
    # ters yöndeki kurulum A+ olamaz (büyük yükselişin ortasında short açmayı engeller)
    try:
        _hb = C["h1"]["bars"][-1]
        _body = (_hb["c"] - _hb["o"]) / (float(C.get("atr_h1") or 0.0) or 1e-9)
        _contra = (d < 0 and _body >= 0.9) or (d > 0 and _body <= -0.9)
        gates.append({"ok": not _contra,
                      "text": f"Güçlü ters momentum barı yok (son H1 gövde {_body:+.2f} ATR)"})
    except Exception:  # noqa: BLE001
        pass
    all_ok = all(g["ok"] for g in gates)
    # A çubuğu M15/M30 puanları eklendikten sonra yukarı kaydı (eski skor dağılımına göre
    # thr−22 çok düşüktü → 50–55 bandı negatifti). Veri: 50–59 bandı negatif, 65+ pozitif
    # (state/backtest.json → diag.bands) → A çubuğu thr−10, B çubuğu thr−16.
    a_bar = max(45, thr - 10)
    b_bar = max(35, thr - 16)
    # enstrümana özel A çubuğu (ör. XAUUSD): config.quality.a_bar_by_instrument
    a_map = (C["cfg"].get("quality") or {}).get("a_bar_by_instrument") or {}
    if C["inst"].get("id") in a_map:
        try:
            a_bar = max(40, min(int(thr), int(a_map[C["inst"]["id"]])))
        except Exception:  # noqa: BLE001
            pass
    if all_ok:
        grade = "A+"
    elif score >= a_bar and (d1_ok or h4_ok) and rr_ok and news_ok and confirm_ok:
        # A notu D1 uyumu şartına kilitliydi: D1 trendi tek yönlüyken (ör. düşüşte) yalnızca
        # o yönde (short) sinyal açılıyor, karşı-trend H4 dönüşleri hiç A olamadığı için
        # (notify_min_grade A) hiç açılmıyordu. H4 uyumlu karşı-trend kurulumu da A olabilir.
        grade = "A"
    elif score >= b_bar:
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
    of = C.get("of")
    if of:
        vp = of.get("vp")
        if vp:
            reasons.append(f"Değer bölgesi: POC {fmt_num(vp['poc'], C['dec'])} · VAH {fmt_num(vp['vah'], C['dec'])} · VAL {fmt_num(vp['val'], C['dec'])}")
        if of.get("vwap") is not None:
            reasons.append(f"VWAP {fmt_num(of['vwap'], C['dec'])} (oturum ortalaması)")
    reasons = reasons[:9]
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
    if of and of.get("vol_ok"):
        scenarios.append("Hacim/CVD tersine dönerse (fiyat yükselirken CVD düşerse = dağıtım) → TP1'de kısmi kâr alın, kalanı başabaşa çekin.")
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
        adv.append("Şu an haber penceresindesiniz (yüksek etkili ±15 dk / orta etkili ±5 dk); sinyal haber sonrası teyitle alınmalı.")
    if conf_state == "wait":
        adv.append("Haber sonrası teyit bekleniyor: " + str(conf_txt or "H1 mumu yönü teyidi yok")
                   + " — H1 mumu yönü teyit edene kadar işlem açmayın.")
    adv.append("Aynı gruptan ikinci sinyal açmayın (korelasyon riski). Toplam açık risk hesabın %3'ünü geçmesin.")
    if grade not in ("A+", "A"):
        adv.append(f"Bildirim eşiği ({C.get('min_grade', 'A')}) altında: {grade} · skor {score:.0f}/{thr}. İzleme listesinde.")
    flow_out = None
    if of:
        vp2 = of.get("vp")
        swp = of.get("sweep") or {}

        def _fresh(x):
            return bool(x and (C["now"] - int(x["t"])) <= 24 * 3600)

        flow_out = {
            "vol_ok": bool(of.get("vol_ok")),
            "vwap": round(of["vwap"], C["dec"]) if of.get("vwap") is not None else None,
            "poc": round(vp2["poc"], C["dec"]) if vp2 else None,
            "vah": round(vp2["vah"], C["dec"]) if vp2 else None,
            "val": round(vp2["val"], C["dec"]) if vp2 else None,
            "rvol": of.get("rvol"),
            "sweep_bull": _fresh(swp.get("bull")),
            "sweep_bear": _fresh(swp.get("bear")),
        }
    return {"dir": d, "score": round(score, 1), "grade": grade, "gates": gates,
            "needs": needs[:5], "factors": factor_list, "factor_shares": shares,
            "plan": plan, "reasons": reasons, "advice": adv, "scenarios": scenarios,
            "confirm": conf_state, "news_wait": (conf_txt if conf_state == "wait" else None),
            "flow": flow_out,
            "invalidate_text": f"H1 kapanış {fmt_num(plan['invalid'], dec)} {inv_txt} olursa kurgu iptal"}


def analyze(inst, tf_bars, ctx, cfg, perf, now):
    tf = {k: bundle(tf_bars.get(k) or [], k) for k in ("D1", "H4", "H1", "M30", "M15")}
    h1, h4, d1 = tf["H1"], tf["H4"], tf["D1"]
    m30, m15 = tf["M30"], tf["M15"]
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
    # order flow seviyeleri (VWAP, POC/VAH/VAL, FVG ve order block orta çizgileri) seviye listesine katılır
    of = orderflow.build(h1["bars"])
    if of:
        flow_lv = []
        if of.get("vwap") is not None:
            flow_lv.append((of["vwap"], 1.6))
        vp0 = of.get("vp")
        if vp0:
            flow_lv.append((vp0["poc"], 2.0))
            flow_lv.append((vp0["vah"], 1.5))
            flow_lv.append((vp0["val"], 1.5))
        for z in (of.get("fvg") or [])[-6:]:
            flow_lv.append(((z["bottom"] + z["top"]) / 2.0, 1.2))
        for z in (of.get("ob") or [])[-4:]:
            flow_lv.append(((z["bottom"] + z["top"]) / 2.0, 1.4))
        for p_, w_ in flow_lv:
            if p_ and abs(p_ - price) <= 10.0 * atr_h4:
                levels.append({"price": round(float(p_), 6), "strength": w_, "touches": 2})
    sup, res = nearest_levels(levels, price)
    fib_src = (h4 or h1)["bars"]
    legs = {1: impulse_leg(fib_src, 1), -1: impulse_leg(fib_src, -1)}
    pdh, pdl, wopen = day_levels(h1["bars"])
    blackout, upcoming, post = news_context(inst, ctx, now, cfg)
    sess_pts, sess_label, rollover = session_info(now)
    full = bool(d1 and h4 and h1["n"] >= 100 and h4["n"] >= 50 and d1["n"] >= 180
                and m30 and m30["n"] >= 50 and m15 and m15["n"] >= 100)
    if not full:
        warnings.append(
            f"Veri derinliği sınırlı ({h1['n']}/{h4['n'] if h4 else 0}/{d1['n'] if d1 else 0}/"
            f"{m30['n'] if m30 else 0}/{m15['n'] if m15 else 0} bar) → A+ yerine en fazla A")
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
    thr = int(thr_all.get("per_instrument", {}).get(inst["id"], thr_all.get("global", cfg.get("min_score_a_plus", 70))))
    C = {
        "inst": inst, "cfg": cfg, "weights": weights, "now": now, "dec": dec,
        "price": price, "atr_h1": atr_h1, "atr_h4": atr_h4, "tol": tol,
        "tf": tf, "d1": d1, "h4": h4, "h1": h1, "m30": m30, "m15": m15,
        "d1_dir": d1["dir"] if d1 else 0, "h4_dir": h4["dir"] if h4 else 0, "h1_dir": h1["dir"],
        "m30_dir": m30["dir"] if m30 else 0, "m15_dir": m15["dir"] if m15 else 0,
        "levels": levels, "sup": sup, "res": res, "legs": legs,
        "pdh": pdh, "pdl": pdl, "week_open": wopen,
        "round_lvl": round_level(price, dec),
        "atr_pct": h1["atr_pct"], "full_data": full,
        "stale": stale, "blackout": blackout, "upcoming": upcoming, "rollover": rollover,
        "session_pts": sess_pts, "session_label": sess_label,
        "ctx": ctx, "thr": thr, "div_h4": div_h4, "div_h1": div_h1,
        "of": of, "post": post, "min_grade": cfg.get("notify_min_grade", "A"),
    }
    # Kırılım Nöbetçisi: sıkışma ölçümü (iki yönlü değerlendirme öncesi bir kez)
    try:
        C["bo"] = breakout.detect(h1["bars"], of, price, atr_h1, C["d1_dir"], C["h4_dir"],
                                  levels, pdh, pdl, C["round_lvl"], cfg, dec)
    except Exception:  # noqa: BLE001
        C["bo"] = {}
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
        "tf_dirs": {"D1": C["d1_dir"], "H4": C["h4_dir"], "H1": C["h1_dir"],
                    "M30": C["m30_dir"], "M15": C["m15_dir"]},
        "rsi_h4": round(h4["rsi_last"], 1) if (h4 and h4["rsi_last"] is not None) else None,
        "adx_h4": round(h4["adx_last"], 1) if (h4 and h4["adx_last"] is not None) else None,
        "atr_pct": round((h1["atr_pct"] or 0) * 100, 0) if h1["atr_pct"] is not None else None,
        "key_levels": {
            "support": [round(x["price"], dec) for x in sorted([l for l in levels if l["price"] < price], key=lambda x: -x["price"])[:2]],
            "resistance": [round(x["price"], dec) for x in sorted([l for l in levels if l["price"] > price], key=lambda x: x["price"])[:2]],
        },
        "stale": stale, "blackout": blackout,
        "news_soon": [{"t": e["t"], "title": e["title"], "country": e["country"], "impact": e["impact"]} for e in upcoming],
        "news_wait": best.get("news_wait"), "confirm": best.get("confirm"), "flow": best.get("flow"),
        "breakout": C.get("bo") or {},
        "warnings": warnings,
        "data_depth": {"H1": h1["n"], "H4": h4["n"] if h4 else 0, "D1": d1["n"] if d1 else 0},
        "generated": now, "threshold": thr,
    })
    return out
