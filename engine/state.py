"""Sinyal durumu: simülasyon, performans istatistikleri, kendini geliştiren ağırlıklar."""
import math
import time

from scoring import DEFAULT_WEIGHTS

TERMINAL = {"TP3", "FULL", "SL", "EXPIRED", "MISSED", "INVALID"}
STATUS_TEXT = {
    "ACTIVE": "Giriş bekleniyor",
    "FILLED": "Pozisyon açık",
    "TP1": "TP1 alındı — kalan sürüyor",
    "TP2": "TP2 alındı — kalan sürüyor",
    "FULL": "TP1 hedefi — kapatıldı",
    "TP3": "TP3 alındı — kapatıldı",
    "SL": "Stop oldu",
    "EXPIRED": "Süresi doldu",
    "MISSED": "Kaçırıldı (giriş dolmadan TP1 görüldü)",
    "INVALID": "Geçersiz oldu (kurgu bozuldu)",
}


def default_perf(cfg):
    return {
        "updated": 0, "version": 1,
        "stats": {"n": 0, "wins": 0, "losses": 0, "be": 0, "win_rate": 0,
                  "r_sum": 0, "avg_r": 0, "gross_win": 0, "gross_loss": 0, "profit_factor": None},
        "by_instrument": {}, "by_setup": {}, "by_grade": {},
        "equity": [],
        "thresholds": {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}},
        "weights": dict(DEFAULT_WEIGHTS),
        "log": [], "history": [], "counts": {"signals_total": 0, "closed": 0},
    }


def compute_r(sig, stage, close_price):
    """Kısmi çıkış planına göre R: TP1 %30, TP2 %40, TP3 %30 (varsayılan).
    sig["portions"] = [1.0, 0.0, 0.0] ise tüm pozisyon TP1'de kapanır (tek hedef)."""
    entry = float(sig["entry"])
    risk = float(sig["risk"])
    d = int(sig["dir"])
    tps = [float(t["price"]) for t in sig["tps"]]
    portions = sig.get("portions") or [0.30, 0.40, 0.30]
    if risk <= 0:
        return 0.0
    r = 0.0
    for i in range(min(stage, 3)):
        r += portions[i] * ((tps[i] - entry) * d / risk)
    rem = 1.0 - sum(portions[:min(stage, 3)])
    if rem > 1e-9 and close_price is not None:
        r += rem * ((close_price - entry) * d / risk)
    return r


def simulate_signal(sig, bars, price, now):
    """Yeni kapanmış H1 barları ile sinyali ilerletir. Olay listesi döner: [(kind, t)]."""
    events = []
    if sig.get("status") in TERMINAL:
        return events
    d = int(sig["dir"])
    entry = float(sig["entry"])
    sl0 = float(sig["sl"])
    invalid = float(sig["invalid"])
    tps = [float(t["price"]) for t in sig["tps"]]
    portions = sig.get("portions") or [0.30, 0.40, 0.30]
    risk = float(sig.get("risk") or 0.0)
    trail_r = float(sig.get("trail_r") or 0.0)
    trail_from = int(sig.get("trail_from") or 99)
    be_at = float(sig.get("be_at_r") or 0.0)      # TP1 mesafesinin oranı (0.6 = %60 yaklaşınca)
    be_lock = float(sig.get("be_lock_r") or 0.0)  # SL girişe çekilince kilitlenen küçük kâr (R)
    best = float(sig.get("best_px") or entry)  # en lehte görülen fiyat (trailing stop için)
    last_t = sig.get("last_bar_t") or sig.get("created_at") or 0
    for b in bars:
        if b["t"] <= last_t:
            continue
        sig["last_bar_t"] = b["t"]
        hi, lo = b["h"], b["l"]
        if not sig.get("filled"):
            if d > 0:
                hit_invalid = lo <= invalid
                hit_entry = lo <= entry
                hit_tp1 = hi >= tps[0]
            else:
                hit_invalid = hi >= invalid
                hit_entry = hi >= entry
                hit_tp1 = lo <= tps[0]
            if hit_invalid:
                sig["status"] = "INVALID"
                sig["closed_at"] = b["t"]
                sig["r"] = None
                events.append(("INVALID", b["t"]))
                return events
            if hit_entry:
                sig["filled"] = True
                sig["filled_at"] = b["t"]
                sig["status"] = "FILLED"
                sig.setdefault("ma_r", 0.0)
                sig.setdefault("mf_r", 0.0)
                events.append(("FILLED", b["t"]))
            elif hit_tp1:
                sig["status"] = "MISSED"
                sig["closed_at"] = b["t"]
                sig["r"] = None
                events.append(("MISSED", b["t"]))
                return events
            else:
                continue
        # pozisyon dolu (ya önceden ya bu barda)
        stage = int(sig.get("stage", 0))
        if stage == 0:
            cur_sl = sl0
        elif stage == 1:
            cur_sl = entry
        elif stage == 2:
            cur_sl = tps[0]
        else:
            cur_sl = tps[1]
        # trailing stop: kalan kısım en lehte fiyattan trail_r geride takip edilir
        # (aynı bar içinde bakmamak için önceki barların "best" değeri kullanılır)
        if trail_r > 0 and risk > 0 and stage >= trail_from:
            if d > 0:
                cand = best - trail_r * risk
                if cand > cur_sl:
                    cur_sl = cand
            else:
                cand = best + trail_r * risk
                if cand < cur_sl:
                    cur_sl = cand
        # hedefe yaklaşınca SL'yi girişe (küçük kâr kilidiyle) çek: ters teperse yine kârda
        if stage == 0 and be_at > 0 and risk > 0:
            need = be_at * (tps[0] - entry) * d
            if (best - entry) * d >= need - 1e-12:
                cand = entry + d * be_lock * risk
                if (cand - cur_sl) * d > 0:
                    cur_sl = cand
                    sig["be_moved"] = True
        if risk > 0:
            fav = (hi - entry) * d / risk
            adv = (lo - entry) * d / risk
            sig["mf_r"] = max(float(sig.get("mf_r", 0.0)), round(fav, 3))
            sig["ma_r"] = min(float(sig.get("ma_r", 0.0)), round(adv, 3))
        hit_sl = (lo <= cur_sl) if d > 0 else (hi >= cur_sl)
        if hit_sl:
            r = compute_r(sig, stage, cur_sl)
            sig["status"] = "SL"
            sig["closed_at"] = b["t"]
            sig["r"] = round(r, 3)
            sig["exit"] = round(float(cur_sl), 6)
            events.append(("SL", b["t"]))
            return events
        # bu barın en lehte fiyatı (sonraki barın trailing'i için)
        if d > 0:
            if hi > best:
                best = hi
        else:
            if lo < best:
                best = lo
        sig["best_px"] = round(best, 6)
        broke = False
        for i in range(stage, 3):
            hit = (hi >= tps[i]) if d > 0 else (lo <= tps[i])
            if not hit:
                continue
            stage = i + 1
            sig["stage"] = stage
            events.append((f"TP{stage}", b["t"]))
            if sum(portions[:stage]) >= 0.999:
                # plan tek hedef: tüm pozisyon bu TP'de kapanır
                r = compute_r(sig, stage, None)
                sig["status"] = f"TP{stage}" if stage == 3 else "FULL"
                sig["closed_at"] = b["t"]
                sig["r"] = round(r, 3)
                sig["exit"] = round(float(tps[i]), 6)
                return events
            if stage == 3:
                r = compute_r(sig, 3, None)
                sig["status"] = "TP3"
                sig["closed_at"] = b["t"]
                sig["r"] = round(r, 3)
                sig["exit"] = round(float(tps[2]), 6)
                return events
            sig["status"] = f"TP{stage}"
            broke = True
            break
        if not broke:
            continue
    # süre dolumu
    if now > int(sig.get("expires_at") or 0):
        if not sig.get("filled"):
            sig["status"] = "EXPIRED"
            sig["closed_at"] = now
            sig["r"] = None
            events.append(("EXPIRED", now))
        else:
            stage = int(sig.get("stage", 0))
            r = compute_r(sig, stage, price)
            sig["status"] = "EXPIRED"
            sig["closed_at"] = now
            sig["r"] = round(r, 3)
            sig["exit"] = round(float(price), 6)
            events.append(("EXPIRED", now))
    return events


def counted_signal(sig):
    """İstatistiğe dahil mi? (dolmadan iptal/kaçan/geçersiz sinyaller hariç)"""
    return sig.get("status") in TERMINAL and sig.get("r") is not None and bool(sig.get("filled"))


def update_performance(perf, sig, cfg):
    r = float(sig.get("r") or 0.0)
    lr = float(cfg.get("learning_rate", 0.06) or 0.06)

    def bump(block):
        block["n"] = int(block.get("n", 0)) + 1
        block["r_sum"] = round(float(block.get("r_sum", 0.0)) + r, 4)
        if r > 0.05:
            block["wins"] = int(block.get("wins", 0)) + 1
            block["gross_win"] = round(float(block.get("gross_win", 0.0)) + r, 4)
        elif r < -0.05:
            block["losses"] = int(block.get("losses", 0)) + 1
            block["gross_loss"] = round(float(block.get("gross_loss", 0.0)) + abs(r), 4)
        else:
            block["be"] = int(block.get("be", 0)) + 1
        n = block["n"]
        block["win_rate"] = round(block["wins"] / n, 3) if "wins" in block else round(0.0, 3)
        block["avg_r"] = round(block["r_sum"] / n, 3)
        gl = float(block.get("gross_loss", 0.0))
        block["profit_factor"] = round(float(block.get("gross_win", 0.0)) / gl, 2) if gl > 0 else None

    perf.setdefault("stats", {})
    bump(perf["stats"])
    bump(perf.setdefault("by_instrument", {}).setdefault(sig.get("instrument", "?"), {}))
    bump(perf.setdefault("by_setup", {}).setdefault(sig.get("setup", "?"), {}))
    bump(perf.setdefault("by_grade", {}).setdefault(sig.get("grade", "?"), {}))
    eq = perf.setdefault("equity", [])
    cum = (eq[-1]["cum_r"] if eq else 0.0) + r
    eq.append({"t": sig.get("closed_at") or int(time.time()), "cum_r": round(cum, 3), "r": round(r, 3)})
    if len(eq) > 300:
        del eq[:-300]
    # --- kendini geliştirme: faktör ağırlıkları ---
    weights = perf.setdefault("weights", {})
    if not weights:
        for k in DEFAULT_WEIGHTS:
            weights[k] = 1.0
    shares = sig.get("factor_shares") or {}
    changed = []
    if shares:
        mean = sum(float(v) for v in shares.values()) / max(1, len(shares))
        rr = max(-1.0, min(1.0, r))
        for k, sh in shares.items():
            cur = float(weights.get(k, 1.0))
            adj = lr * rr * (float(sh) - mean)
            nw = max(0.55, min(1.7, cur * math.exp(adj)))
            if abs(nw - cur) > 0.004:
                changed.append(f"{k} {cur:.2f}→{nw:.2f}")
            weights[k] = round(nw, 4)
    # --- eşik uyarlaması: KAZANMA ORANINA göre değil, NET BEKLENTİYE (avg_r) göre ---
    # (TP1 geometrisi kazanma oranını şişirdiği için oran eşiği düşürüp zayıf sinyal dolduruyordu)
    thr = perf.setdefault("thresholds", {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}})
    st = perf["stats"]
    n_all = int(st.get("n", 0))
    if n_all >= 25 and n_all % 25 == 0:
        g = int(thr.get("global", 70))
        ar = float(st.get("avg_r", 0.0))
        if ar < 0.0 and g < 85:
            thr["global"] = g + 1
            changed.append(f"eşik {g}→{g + 1} (beklenti {ar:+.2f}R)")
        elif ar > 0.20 and g > 62:
            thr["global"] = g - 1
            changed.append(f"eşik {g}→{g - 1} (beklenti {ar:+.2f}R)")
    bi = perf.get("by_instrument", {}).get(sig.get("instrument", "?"), {})
    per = thr.setdefault("per_instrument", {})
    if int(bi.get("n", 0)) >= 20 and int(bi.get("n", 0)) % 20 == 0:
        cur = int(per.get(sig.get("instrument"), thr.get("global", 70)))
        ar = float(bi.get("avg_r", 0.0))
        if ar < 0.0 and cur < 90:
            per[sig.get("instrument")] = cur + 1
            changed.append(f"{sig.get('instrument')} eşiği {cur}→{cur + 1} (beklenti {ar:+.2f}R)")
        elif ar > 0.20 and cur > 62:
            per[sig.get("instrument")] = cur - 1
            changed.append(f"{sig.get('instrument')} eşiği {cur}→{cur - 1} (beklenti {ar:+.2f}R)")
    # --- geçmiş kaydı (sonuç ekranı için) ---
    hist = perf.setdefault("history", [])
    hist.append({
        "id": sig.get("id"), "instrument": sig.get("instrument"), "name": sig.get("name"),
        "dir": int(sig.get("dir") or 1), "grade": sig.get("grade"), "setup": sig.get("setup"),
        "entry": sig.get("entry"), "sl": sig.get("sl"), "exit": sig.get("exit"),
        "status": sig.get("status"), "r": round(r, 3),
        "mf_r": sig.get("mf_r"), "ma_r": sig.get("ma_r"),
        "created_at": sig.get("created_at"), "closed_at": sig.get("closed_at") or int(time.time()),
        "decimals": sig.get("decimals", 2), "risk_pct": sig.get("risk_pct"),
    })
    if len(hist) > 60:
        del hist[:-60]
    # --- öğrenme günlüğü ---
    log = perf.setdefault("log", [])
    side = "LONG" if int(sig.get("dir", 1)) > 0 else "SHORT"
    parts = [f"{sig.get('instrument')} {side} → {sig.get('status')} ({r:+.2f}R)"]
    if changed:
        parts.append("güncelleme: " + ", ".join(changed[:4]))
    if sig.get("setup"):
        parts.append(f"kurgu: {sig.get('setup')}")
    log.append({"t": int(time.time()), "r": round(r, 3), "id": sig.get("id"),
                "instrument": sig.get("instrument"), "text": " · ".join(parts)})
    if len(log) > 60:
        del log[:-60]
    counts = perf.setdefault("counts", {})
    counts["closed"] = int(counts.get("closed", 0)) + 1
    perf["updated"] = int(time.time())
