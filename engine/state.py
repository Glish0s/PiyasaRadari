"""Sinyal durumu: simülasyon, performans istatistikleri, kendini geliştiren ağırlıklar."""
import math
import os
import time

from scoring import DEFAULT_WEIGHTS
from util import read_json

TERMINAL = {"TP3", "FULL", "SL", "EXPIRED", "MISSED", "INVALID"}
STATUS_TEXT = {
    "ACTIVE": "Giriş bekleniyor",
    "FILLED": "Pozisyon açık",
    "TP1": "Hedef TP1 oldu — SL girişte, beklemeye devam",
    "TP2": "TP2 oldu — SL TP1'de, beklemeye devam",
    "FULL": "TP1 geldi — işlem kapatıldı",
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


def seed_from_backtest(perf, root, cfg):
    """İlk açılışta (az kapanış varken) geçmiş testin eğitim sonu ağırlık/eşiklerini tohumlar.

    Yalnızca kapanmış işlem sayısı < 30 ve daha önce tohumlanmadıysa BİR kez uygulanır;
    ağırlıklar [0.55, 1.7], genel eşik [60, 85], enstrüman eşikleri [60, 90] aralığına
    sıkıştırılır. `state/backtest.json` yoksa/boşsa dokunmaz (False döner; sonraki
    geçmiş test koşusundan sonra tohumlanabilir). Uygulanırsa True döner."""
    if perf.get("seeded_from_backtest"):
        return False
    if int((perf.get("counts") or {}).get("closed") or 0) >= 30:
        return False
    bt = read_json(os.path.join(root, "state", "backtest.json"), None) or {}
    w_bt = bt.get("weights_train_end") or {}
    th_bt = bt.get("thresholds_train_end") or {}
    if not w_bt and not th_bt:
        return False
    weights = perf.setdefault("weights", {})
    for k, v in DEFAULT_WEIGHTS.items():
        weights.setdefault(k, v)
    n_w = 0
    for k, v in w_bt.items():
        if k not in DEFAULT_WEIGHTS or not isinstance(v, (int, float)):
            continue
        weights[k] = round(max(0.55, min(1.7, float(v))), 4)
        n_w += 1
    thresholds = perf.setdefault(
        "thresholds",
        {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}})
    applied_t = []
    g = th_bt.get("global")
    if isinstance(g, (int, float)):
        thresholds["global"] = max(60, min(85, int(g)))
        applied_t.append(f"genel {thresholds['global']}")
    pt = thresholds.setdefault("per_instrument", {})
    for k, v in (th_bt.get("per_instrument") or {}).items():
        if isinstance(v, (int, float)):
            pt[k] = max(60, min(90, int(v)))
            applied_t.append(f"{k} {pt[k]}")
    perf["seeded_from_backtest"] = {
        "t": int(time.time()), "weights": n_w, "thresholds": applied_t,
    }
    log = perf.setdefault("log", [])
    log.append({
        "t": int(time.time()), "r": None, "id": None, "instrument": None,
        "text": "geçmiş test tohumu: %d faktör ağırlığı, eşik %s (eğitim sonu)"
                % (n_w, ", ".join(applied_t) or "değişmedi"),
    })
    if len(log) > 60:
        del log[:-60]
    return True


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


def _hit_order(anchor, sl, tp):
    """Aynı bar içinde hem SL hem TP görünüyorsa hangisi önce vuruldu?

    Dayanak noktaya (bar açılışı; giriş barında giriş) daha YAKIN olan seviye önce sayılır.
    Beraberlikte SL (muhafazakâr). Eskiden her zaman SL sayılıyordu; H1 mumu iki seviyeye de
    değdiğinde TP'ye ulaşmış işlem "stop oldu" yazılıyordu (veri gecikmesiyle birleşince).
    """
    ds = abs(anchor - sl)
    dt = abs(anchor - tp)
    return "tp" if dt + 1e-12 < ds else "sl"


def simulate_signal(sig, bars, price, now, fine=None, live=None):
    """Kapanmış barlarla sinyali ilerletir. Olay listesi döner: [(kind, t)].

    - `fine`: 15 dakikalık barlar (varsa) — aynı H1 mumu içinde önce TP mi SL mi vurulduğunu
      ince yolla belirler; ayrıca sinyal, karar anından sonraki ilk 15 dk barından itibaren
      izlenir (eski kod karar saatinin H1 barını atlıyordu → sinyal/TP geç görünüyordu).
    - `live`: TradingView anlık fiyatı — son kapanmış barın ardından o an için düz bir kontrol
      (dokunulan seviye aynı taramada işlenir; `last_bar_t` ilerlemez, sonraki gerçek bar kaybolmaz).
    - `fine` yoksa eski davranış: H1 barları; aynı bar içinde SL/TP çakışması `_hit_order` ile çözülür.
    - **TP1 kuralı**: fitil TP1'e değip mum TP1'in gerisinde kapandıysa (reddedilme / kırılım
      riski) pozisyonun tamamı TP1'den kapatılır (`status=FULL`, `tp1_exit="close"`). Aksi
      halde TP1'de kısmi kâr alınır, SL girişe çekilir ve TP2/TP3'e beklenir
      (`status=TP1`, `tp1_exit="wait"`).
    - Açık pozisyonun **güncel stopu** `cur_sl` alanında tutulur (başabaş / kısmi kâr kilidi /
      trailing dahil). Panel bunu "güncel stop" olarak gösterir; kontrol grafiği açılıştan
      itibaren çizilir, böylece sinyalden ÖNCEKİ fitillerin stop çizgisini kesmesi yanlış
      "stop oldu" izlenimi vermez.
    - Süre dolumu (`expires_at`) yalnızca girişi DOLMAMIŞ sinyali kapatır (EXPIRED, r yok →
      istatistiğe girmez). Girişi dolmuş pozisyon TP veya stop olana kadar açık kalır.
    """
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
    last_t = int(sig.get("last_bar_t") or sig.get("created_at") or 0)
    created = int(sig.get("created_at") or 0)

    # --- akış: ince (15 dk) barlar varsa onlardan, yoksa H1 barlardan ---
    stream = []
    use_fine = False
    if fine:
        if sig.get("fine_on"):
            lt = last_t
        else:
            # Eski (H1 ile izlenen) sinyal: last_bar_t son işlenen H1 barının başlangıcıdır
            # (created_at'ından sonradır) → o saatin ince barları atlanır (tekrar yok).
            # Saat başına denk gelen YENİ sinyalde last_bar_t == created_at'tir; o saat
            # atlanmamalı (yoksa ilk saatin 15 dk barları kaçar — selftest saat başında düşerdi).
            if last_t and last_t % 3600 == 0 and last_t > created:
                lt = last_t + 3600 - 1
            else:
                lt = last_t or created
            lt = max(lt, int(now) - 2 * 86400)
        stream = [b for b in fine if int(b["t"]) > lt]
        use_fine = bool(stream)
    if not use_fine:
        stream = [b for b in bars if int(b["t"]) > last_t]
    if use_fine:
        sig["fine_on"] = True

    def cur_sl_at(stage):
        if stage == 0:
            s = sl0
        elif stage == 1:
            s = entry
        elif stage == 2:
            s = tps[0]
        else:
            s = tps[1]
        # trailing stop: en lehte fiyattan trail_r geride (önceki barların best'i)
        if trail_r > 0 and risk > 0 and stage >= trail_from:
            if d > 0:
                cand = best - trail_r * risk
                if cand > s:
                    s = cand
            else:
                cand = best + trail_r * risk
                if cand < s:
                    s = cand
        # hedefe yaklaşınca SL'yi girişe (küçük kâr kilidiyle) çek
        if stage == 0 and be_at > 0 and risk > 0:
            need = be_at * (tps[0] - entry) * d
            if (best - entry) * d >= need - 1e-12:
                cand = entry + d * be_lock * risk
                if (cand - s) * d > 0:
                    s = cand
                    sig["be_moved"] = True
        return s

    def step(hi, lo, op, cl, t, flat_live=False):
        """Tek barı işler. Kapanış olduysa True döner.

        `flat_live=True`: TradingView anlık fiyatından tek nokta (bar yolu değil) — bu
        örnekte dolum/TP/SL sayılır ama INVALID/MISSED **kesinleştirilmez**: fiyat girişe
        değip TP'ye gitmiş olabilir; yolu 15 dk barlar söyler (yanlış "kaçtı" bildirimi
        gitmesin — Yahoo'nun gecikmesi yüzünden oluyordu)."""
        nonlocal best
        if not sig.get("filled"):
            if d > 0:
                hit_invalid = lo <= invalid
                hit_entry = lo <= entry
                hit_tp1 = hi >= tps[0]
            else:
                hit_invalid = hi >= invalid
                hit_entry = hi >= entry
                hit_tp1 = lo <= tps[0]
            if hit_invalid and hit_entry:
                # giriş de bozulma da aynı barda: açılışa yakın olan önce gelir
                if abs(invalid - op) < abs(entry - op):
                    hit_entry = False
            if hit_invalid and not hit_entry:
                if flat_live:
                    return False
                sig["status"] = "INVALID"
                sig["closed_at"] = t
                sig["r"] = None
                events.append(("INVALID", t))
                return True
            if not hit_entry:
                if hit_tp1:
                    if flat_live:
                        # girişe değmeden TP göründü şüphesi → bar yolu beklenir
                        sig["tp1_seen"] = t
                        return False
                    sig["status"] = "MISSED"
                    sig["closed_at"] = t
                    sig["r"] = None
                    events.append(("MISSED", t))
                    return True
                return False
            sig["filled"] = True
            sig["filled_at"] = t
            sig["status"] = "FILLED"
            sig.setdefault("ma_r", 0.0)
            sig.setdefault("mf_r", 0.0)
            events.append(("FILLED", t))
        # pozisyon dolu (ya önceden ya bu barda)
        stage = int(sig.get("stage", 0))
        cur_sl = cur_sl_at(stage)
        if risk > 0:
            if d > 0:
                fav = (hi - entry) / risk
                adv = (lo - entry) / risk
            else:
                # short: lehte = fiyat aşağı (entry - lo), aleyhte = fiyat yukarı (entry - hi)
                fav = (entry - lo) / risk
                adv = (entry - hi) / risk
            sig["mf_r"] = max(float(sig.get("mf_r", 0.0)), round(fav, 3))
            sig["ma_r"] = min(float(sig.get("ma_r", 0.0)), round(adv, 3))
        tp_i = None
        for i in range(stage, 3):
            if (hi >= tps[i]) if d > 0 else (lo <= tps[i]):
                tp_i = i
                break
        sl_hit = (lo <= cur_sl) if d > 0 else (hi >= cur_sl)
        anchor = entry if sig.get("filled_at") == t else op
        if sl_hit and tp_i is not None and _hit_order(anchor, cur_sl, tps[tp_i]) == "tp":
            sl_hit = False
        if sl_hit:
            r = compute_r(sig, stage, cur_sl)
            sig["status"] = "SL"
            sig["closed_at"] = t
            sig["r"] = round(r, 3)
            sig["exit"] = round(float(cur_sl), 6)
            events.append(("SL", t))
            return True
        # bu barın en lehte fiyatı (sonraki barın trailing'i için)
        if d > 0:
            if hi > best:
                best = hi
        else:
            if lo < best:
                best = lo
        sig["best_px"] = round(best, 6)
        if tp_i is None:
            return False
        for i in range(tp_i, 3):
            hit = (hi >= tps[i]) if d > 0 else (lo <= tps[i])
            if not hit:
                break
            stage = i + 1
            sig["stage"] = stage
            events.append((f"TP{stage}", t))
            if i == 0:
                # TP1 kuralı (tüm enstrümanlar): fitil TP1'e değdi ama mum TP1'in gerisinde
                # kapandıysa (reddedilme = kırılım riski) tüm pozisyon TP1'den kapatılır;
                # mum TP1'i koruyorsa kısmi kâr alınır, SL girişe çekilir ve TP2/TP3 beklenir.
                back = (cl < tps[0]) if d > 0 else (cl > tps[0])
                if back:
                    sig["tp1_exit"] = "close"
                    sig["status"] = "FULL"
                    sig["closed_at"] = t
                    sig["r"] = round(((tps[0] - entry) * d / risk), 3) if risk else 0.0
                    sig["exit"] = round(float(tps[0]), 6)
                    return True
                sig["tp1_exit"] = "wait"
            if sum(portions[:stage]) >= 0.999:
                # plan tek hedef: tüm pozisyon bu TP'de kapanır
                if i == 0:
                    sig["tp1_exit"] = "full"
                r = compute_r(sig, stage, None)
                sig["status"] = f"TP{stage}" if stage == 3 else "FULL"
                sig["closed_at"] = t
                sig["r"] = round(r, 3)
                sig["exit"] = round(float(tps[i]), 6)
                return True
            if stage == 3:
                r = compute_r(sig, 3, None)
                sig["status"] = "TP3"
                sig["closed_at"] = t
                sig["r"] = round(r, 3)
                sig["exit"] = round(float(tps[2]), 6)
                return True
            sig["status"] = f"TP{stage}"
        return False

    for b in stream:
        sig["last_bar_t"] = int(b["t"])
        if step(float(b["h"]), float(b["l"]), float(b["o"]), float(b["c"]), int(b["t"])):
            return events
    # anlık fiyat (TradingView): son kapanmış barın ardından düz kontrol (sayaç ilerlemez)
    if live and sig.get("status") not in TERMINAL:
        lp = float(live)
        if step(lp, lp, lp, lp, int(now), flat_live=True):
            return events
    # açık pozisyonun güncel stopu (başabaş / kısmi kâr kilidi / trailing dahil) — görünüm için
    if sig.get("filled") and sig.get("status") not in TERMINAL:
        sig["cur_sl"] = round(float(cur_sl_at(int(sig.get("stage", 0)))), 6)
    # süre dolumu — YALNIZCA girişi dolmamış (bekleyen limit) sinyal için.
    # Açık pozisyon (filled) TP veya stop olmadan süreyle kapanmaz: eskiden 12 saatte
    # "EXPIRED" sayılıyordu → kullanıcının açık işlemi sürerken bot sinyali kapatıp
    # başka seviyeden yeni "işlem aç" bildirimi gönderiyordu; sabit R dışı EXPIRED
    # sonuçları (ör. −0.17R) öğrenme/istatistiği de bozuyordu.
    if now > int(sig.get("expires_at") or 0) and not sig.get("filled"):
        sig["status"] = "EXPIRED"
        sig["closed_at"] = now
        sig["r"] = None
        events.append(("EXPIRED", now))
    return events


def counted_signal(sig):
    """İstatistiğe dahil mi? (dolmadan iptal/kaçan/geçersiz sinyaller hariç)"""
    return sig.get("status") in TERMINAL and sig.get("r") is not None and bool(sig.get("filled"))


def recent_losses(history):
    """Enstrüman+yön başına son ZARARLA kapanan işlem zamanı (r ≤ −0,5R).

    Yalnız gerçek kayıplar (stopla −1R) sayılır; TP1 sonrası başabaş (+0,15R) veya kârlı
    kapanışlar sayılmaz. Aynı yöne hemen tekrar girişi önleyen kısa bekleme bunu kullanır."""
    out = {}
    for h in history or []:
        if not isinstance(h, dict):
            continue
        try:
            r = float(h.get("r"))
        except Exception:  # noqa: BLE001
            continue
        if r > -0.5:
            continue
        iid = h.get("instrument")
        d = int(h.get("dir") or 0)
        t = int(h.get("closed_at") or 0)
        if iid and d and t:
            key = (iid, d)
            if t > out.get(key, 0):
                out[key] = t
    return out


def loss_cooldown_left(losses, iid, d, now, cfg):
    """Aynı enstrüman + aynı yönde son işlem kayıpsa kalan bekleme (saniye); 0 = serbest.

    config: loss_cooldown_hours (varsayılan 2, 0 = kapalı). Stopla −1R kaybedilen yöne
    hemen tekrar girmeyi engeller; kazanan yön ve ters yön serbesttir."""
    try:
        hours = float((cfg or {}).get("loss_cooldown_hours", 2.0) or 0.0)
    except Exception:  # noqa: BLE001
        hours = 2.0
    if hours <= 0:
        return 0
    try:
        t = int((losses or {}).get((iid, int(d or 0))) or 0)
    except Exception:  # noqa: BLE001
        t = 0
    if not t:
        return 0
    left = hours * 3600.0 - (int(now) - t)
    return left if left > 0 else 0


def usd_at_001(sig):
    """0,01 lot sabit kâğıt hesap karşılığı ($): r × fiyat riski × point_value × 0,01 / pnl_div.

    Rapordaki/kâğıt hesaptaki dolar ölçeğiyle aynıdır (USDJPY gibi pnl_div=price olanda
    fiyata bölünür). Hesaplanamazsa None."""
    try:
        r = float(sig.get("r"))
        risk_px = sig.get("risk")
        if risk_px is None:
            risk_px = abs(float(sig.get("entry")) - float(sig.get("sl")))
        pv = float(sig.get("point_value") or 1.0)
        div = 1.0
        if str(sig.get("pnl_div") or "") == "price":
            div = float(sig.get("entry") or 0.0) or 1.0
        return round(r * float(risk_px) * pv * 0.01 / div, 2)
    except Exception:  # noqa: BLE001
        return None


def day_bounds_tr(now):
    """TR günü (UTC+3) sınırları: (gün başı UTC, gün sonu UTC)."""
    off = 3 * 3600
    d0 = ((int(now) + off) // 86400) * 86400 - off
    return d0, d0 + 86400


def day_lock_reason(history, iid, now, cfg):
    """Bugün (TR günü) bu enstrüman kilitli mi? Sebep metni ya da None döner.

    İki kural (config, 0 = kapalı):
    - day_max_stops (varsayılan 2): aynı gün bu enstrümanda bu kadar stopla −1R kayıp
      (r ≤ −0,5) olduysa o gün kapanana kadar enstrüman kilitlenir (yön fark etmez).
    - day_max_loss_usd (varsayılan 20): tek bir işlem bu kadar $ veya daha fazla kaybettirdiyse
      (0,01 lot kâğıt karşılığı; rapordaki dolar) yine o gün kilitlenir.
    Kilit TR gece yarısında (21:00 UTC) kendiliğinden kalkar."""
    try:
        max_stops = int((cfg or {}).get("day_max_stops", 2) or 0)
    except Exception:  # noqa: BLE001
        max_stops = 2
    try:
        max_usd = float((cfg or {}).get("day_max_loss_usd", 20.0) or 0.0)
    except Exception:  # noqa: BLE001
        max_usd = 20.0
    if max_stops <= 0 and max_usd <= 0:
        return None
    d0, d1 = day_bounds_tr(now)
    stops = 0
    worst = 0.0
    for h in history or []:
        if not isinstance(h, dict) or h.get("instrument") != iid:
            continue
        try:
            t = int(h.get("closed_at") or 0)
        except Exception:  # noqa: BLE001
            continue
        if t < d0 or t > int(now):
            continue
        try:
            r = float(h.get("r"))
        except Exception:  # noqa: BLE001
            continue
        if r <= -0.5:
            stops += 1
            u = h.get("usd001")
            if u is None:
                u = usd_at_001(h)
            if u is not None:
                worst = min(worst, float(u))
    if max_stops > 0 and stops >= max_stops:
        return f"bugün {stops} kez stop oldu — gün sonuna kadar kilitli"
    if max_usd > 0 and worst <= -abs(max_usd):
        return f"bugün tek işlemde {abs(worst):.2f}$ kayıp — gün sonuna kadar kilitli"
    return None


def recompute_perf(perf, records, now):
    """Tarihçe kayıtlarından istatistikleri yeniden kurar (sonuç düzeltmelerinden sonra).

    records: sayılan (filled ve r dolu) kapanmış sinyal kayıtları (history.jsonl'in son hâli).
    stats / by_instrument / by_setup / by_grade / equity / history yeniden yazılır;
    ağırlıklar, eşikler ve öğrenme günlüğü olduğu gibi kalır."""
    def add(block, r):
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
        block["win_rate"] = round(int(block.get("wins", 0)) / n, 3)
        block["avg_r"] = round(block["r_sum"] / n, 3)
        gl = float(block.get("gross_loss", 0.0))
        block["profit_factor"] = round(float(block.get("gross_win", 0.0)) / gl, 2) if gl > 0 else None

    stats = {}
    by_i, by_s, by_g = {}, {}, {}
    eq = []
    cum = 0.0
    ordered = sorted(records, key=lambda x: int(x.get("closed_at") or 0))
    for rec in ordered:
        r = float(rec.get("r") or 0.0)
        add(stats, r)
        add(by_i.setdefault(rec.get("instrument", "?"), {}), r)
        add(by_s.setdefault(rec.get("setup", "?"), {}), r)
        add(by_g.setdefault(rec.get("grade", "?"), {}), r)
        cum += r
        eq.append({"t": rec.get("closed_at") or now, "cum_r": round(cum, 3), "r": round(r, 3)})
    perf["stats"] = stats
    perf.setdefault("counts", {})["closed"] = int(stats.get("n", 0))
    perf["by_instrument"] = by_i
    perf["by_setup"] = by_s
    perf["by_grade"] = by_g
    perf["equity"] = eq[-300:]
    # eski history kayıtlarındaki (varsa) grafik/sıra alanlarını koru (geriye dönük dolum kaybolmasın)
    prev = {}
    for h_ in (perf.get("history") or []):
        if isinstance(h_, dict) and h_.get("id"):
            prev[h_["id"]] = h_
    hist = []
    for rec in ordered[-60:]:
        p_ = prev.get(rec.get("id")) or {}
        hist.append({
            "id": rec.get("id"), "instrument": rec.get("instrument"), "name": rec.get("name"),
            "dir": int(rec.get("dir") or 1), "grade": rec.get("grade"), "setup": rec.get("setup"),
            "entry": rec.get("entry"), "sl": rec.get("sl"), "exit": rec.get("exit"),
            "status": rec.get("status"), "r": round(float(rec.get("r") or 0.0), 3),
            "usd001": usd_at_001(rec),
            "mf_r": rec.get("mf_r"), "ma_r": rec.get("ma_r"),
            "created_at": rec.get("created_at"), "closed_at": rec.get("closed_at") or now,
            "decimals": rec.get("decimals", 2), "risk_pct": rec.get("risk_pct"),
            "seq": rec.get("seq") or p_.get("seq"),
            "result_snap": rec.get("result_snap") or p_.get("result_snap"),
            "result_snap_url": rec.get("result_snap_url") or p_.get("result_snap_url"),
            "tps": rec.get("tps") or p_.get("tps"),
            "corrected": rec.get("corrected") or p_.get("corrected"),
            "corrected_from": rec.get("corrected_from") or p_.get("corrected_from"),
        })
    perf["history"] = hist
    perf["updated"] = int(now)


def update_performance(perf, sig, cfg, shadow_stats=None):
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
    # Kademe sayacı `meta` içinde tutulur (toplam n % N'e bağlı değil; gölge katkısı veya
    # atlanan kapanışlar sayacı kaydırmaz): genel eşik her 25 yeni kapanışta, enstrüman
    # eşiği her 10 yeni kapanışta en fazla ±1 oynar.
    thr = perf.setdefault("thresholds", {"global": int(cfg.get("min_score_a_plus", 70)),
                                         "per_instrument": {}})
    meta = thr.setdefault("meta", {})
    meta.setdefault("global_n", 0)
    meta.setdefault("per_instrument", {})
    st = perf["stats"]
    n_all = int(st.get("n", 0))
    if n_all - int(meta.get("global_n", 0)) >= 25:
        meta["global_n"] = n_all
        g = int(thr.get("global", 70))
        ar = float(st.get("avg_r", 0.0))
        if ar < -0.02 and g < 85:
            thr["global"] = g + 1
            changed.append(f"eşik {g}→{g + 1} (beklenti {ar:+.2f}R)")
        elif ar > 0.15 and g > 62:
            thr["global"] = g - 1
            changed.append(f"eşik {g}→{g - 1} (beklenti {ar:+.2f}R)")
    iid = sig.get("instrument", "?")
    bi = perf.get("by_instrument", {}).get(iid, {})
    n_live = int(bi.get("n", 0))
    n_i = n_live
    r_sum_i = float(bi.get("r_sum", 0.0))
    # enstrümanın gölge takip kapanışı yeterliyse (n≥5) beklentisine katılır: az canlı
    # işlem olan enstrümanda eşik daha erken ve daha sağlam öğrenilir
    sh_i = ((shadow_stats or {}).get("by_instrument") or {}).get(iid) or {}
    if int(sh_i.get("n", 0)) >= 5:
        n_i += int(sh_i.get("n", 0))
        r_sum_i += float(sh_i.get("r_sum", 0.0))
    pm = meta["per_instrument"]
    per = thr.setdefault("per_instrument", {})
    if n_live - int(pm.get(iid, 0)) >= 10:
        pm[iid] = n_live
        cur = int(per.get(iid, thr.get("global", 70)))
        ar_i = round(r_sum_i / max(1, n_i), 3)
        if ar_i < -0.03 and cur < 88:
            per[iid] = cur + 1
            changed.append(f"{iid} eşiği {cur}→{cur + 1} (beklenti {ar_i:+.2f}R)")
        elif ar_i > 0.15 and cur > 62:
            per[iid] = cur - 1
            changed.append(f"{iid} eşiği {cur}→{cur - 1} (beklenti {ar_i:+.2f}R)")
    # --- geçmiş kaydı (sonuç ekranı için) ---
    hist = perf.setdefault("history", [])
    hist.append({
        "id": sig.get("id"), "instrument": sig.get("instrument"), "name": sig.get("name"),
        "dir": int(sig.get("dir") or 1), "grade": sig.get("grade"), "setup": sig.get("setup"),
        "entry": sig.get("entry"), "sl": sig.get("sl"), "exit": sig.get("exit"),
        "status": sig.get("status"), "r": round(r, 3),
        "usd001": usd_at_001(sig),
        "mf_r": sig.get("mf_r"), "ma_r": sig.get("ma_r"),
        "created_at": sig.get("created_at"), "closed_at": sig.get("closed_at") or int(time.time()),
        "decimals": sig.get("decimals", 2), "risk_pct": sig.get("risk_pct"),
        "seq": sig.get("seq"), "result_snap": sig.get("result_snap"),
        "result_snap_url": sig.get("result_snap_url"),
        "tps": [{"label": t.get("label"), "price": t.get("price")} for t in (sig.get("tps") or [])[:3]],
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
