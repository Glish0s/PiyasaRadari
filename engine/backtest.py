#!/usr/bin/env python3
"""Geçmiş test (walk-forward): motorun A+/A kurallarını son ~2 yılın gerçek verisinde dener.

Yöntem
- Her enstrüman için Yahoo'dan 1h (~2 yıl) + 1d (2 yıl) çekilir.
- 2 saatlik adımlarla (2 H1 bar) o ana kadarki KAPANMIŞ mumlarla motor çalıştırılır;
  eşiği geçen (A / A+) sinyal açılır ve SONRAKİ barlarla (giriş, SL, TP1-3, iptal)
  birebir canlı döngüdeki gibi simüle edilir. (Eskiden adım 24 bardı = günde 1 karar;
  canlı ise her dakika tarıyor — günlük adım 2 yılda yalnız ~46 sinyal bırakıyordu,
  eğitim/doğrulama kartları 2-3 işleme düşüp gürültü oluyordu. 2 saatlik adım örneklemi
  büyütür ve canlıya yaklaştırır.)
- Zaman çizelgesinin ilk %70'i "eğitim" (ağırlık/eşik güncellenir), son %30'u "test"
  (kurallar dondurulmuş) olarak ayrılır (walk-forward).
- Yaklaşıklıklar (çıktıya "notes" olarak yazılır):
    * spread/komisyon/kayma yok
    * haber takvimi: TradingView ekonomik takvimi (newscal.py, state/news_calendar.json
      önbelleği) — yüksek/orta etkili olaylar; haber öncesi blok + haber sonrası teyit
      canlıdaki kurallarla aynı işler (Forex Factory sayfaları GitHub'a 403 veriyor)
    * VIX / ABD 10Y geçmişi yok → rejim faktörünün bir kısmı hesaplanmaz (DXY dahil)
    * sinyal başına risk %1 sabit; portföy risk kalkanı kapalı
    * TP1 seviyesi için ayrı bir tarama (`tp1_sweep`) yapılır: aynı sinyaller farklı
      TP1 çarpanlarıyla (0.3R–1.0R) yeniden simüle edilir, kazanma oranı/R karşılaştırılır
"""
import copy
import bisect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json, write_json
from sources import yahoo_bars, resample
from indicators import ema
from scoring import analyze, GRADE_ORDER, DEFAULT_WEIGHTS, FACTOR_META
from state import (simulate_signal, counted_signal, update_performance, TERMINAL,
                   loss_cooldown_left, day_lock_reason)
from main import build_signal, creation_filter, fresh_filter
import newscal

# Çıkış politikası taraması: AYNI sinyaller (giriş/SL), farklı çıkış yönetimi.
# kind=plan   → plan_for'un TP1/TP2/TP3 planı (config.exits)
# kind=trail  → TP1 (tp1_r) %30 + SL başabaşa, kalan trail_r geriden takip (koşucu)
# kind=usd_all→ hepsi sabit $ hedefte kapanır (0.01 lot ile N dolar)
# kind=usd_split → %30 ilk $ hedefte (sonra SL başabaşa), kalan ikinci $ hedefte
POLICIES = {
    "plan": {"kind": "plan"},
    "tp1_0.2": {"kind": "tp1", "tp1_r": 0.2, "tp2_r": 2.0, "tp3_r": 3.2},
    "tp1_0.3": {"kind": "tp1", "tp1_r": 0.3, "tp2_r": 2.0, "tp3_r": 3.2},
    "tp1_0.5": {"kind": "tp1", "tp1_r": 0.5, "tp2_r": 2.0, "tp3_r": 3.2},
    "tp1_0.8": {"kind": "tp1", "tp1_r": 0.8, "tp2_r": 2.0, "tp3_r": 3.2},
    "tp1_1.0": {"kind": "tp1", "tp1_r": 1.0, "tp2_r": 2.0, "tp3_r": 3.2},
    "trail_0.2_1.0": {"kind": "trail", "tp1_r": 0.2, "trail_r": 1.0},
    "trail_0.5_1.0": {"kind": "trail", "tp1_r": 0.5, "trail_r": 1.0},
    "trail_1.0_1.0": {"kind": "trail", "tp1_r": 1.0, "trail_r": 1.0},
    "trail_1.0_1.5": {"kind": "trail", "tp1_r": 1.0, "trail_r": 1.5},
    "usd5_all": {"kind": "usd_all", "usd": 5.0},
    "usd10_all": {"kind": "usd_all", "usd": 10.0},
    "usd15_all": {"kind": "usd_all", "usd": 15.0},
    "usd20_all": {"kind": "usd_all", "usd": 20.0},
}

H1_WIN = 900
H4_H1 = 1400
D1_WIN = 300
STEP = 2  # 2 saatlik adım (eskiden 24 = günlük; 2 yılda çok az sinyal kalıyordu)
MIN_H1 = 220
MIN_D1 = 210


def _dxy_bias(dxy_d1, t_now):
    """Geçmişten DXY yönü: son kapanmış günlük mumlarda EMA20 vs EMA50."""
    closed = [b for b in dxy_d1 if b["t"] + 86400 <= t_now]
    if len(closed) < 60:
        return 0, None, None
    cs = [b["c"] for b in closed[-260:]]
    e20 = ema(cs, 20)[-1]
    e50 = ema(cs, 50)[-1]
    if e20 is None or e50 is None:
        return 0, None, None
    return (1 if e20 > e50 else -1), round(e20, 3), round(e50, 3)


def _variant(base, pol, pv, lots, dec):
    """Sinyalin kopyasında yalnız çıkış hedeflerini değiştirir (giriş/SL aynı)."""
    s = copy.deepcopy(base)
    entry = float(s["entry"])
    d = int(s["dir"])
    risk = float(s["risk"]) or 1e-9
    kind = pol.get("kind")
    if kind == "tp1":
        tp1r = float(pol.get("tp1_r", 1.0))
        s["tps"][0]["price"] = round(entry + d * tp1r * risk, dec)
        s["tps"][0]["r"] = round(tp1r, 2)
        s["portions"] = [1.0, 0.0, 0.0]
        s["trail_r"] = 0.0
        s["trail_from"] = 99
    elif kind == "trail":
        tp1r = float(pol.get("tp1_r", 1.0))
        far = entry + d * 50.0 * risk
        s["tps"][0]["price"] = round(entry + d * tp1r * risk, dec)
        s["tps"][0]["r"] = round(tp1r, 2)
        s["tps"][1]["price"] = round(far, dec)
        s["tps"][2]["price"] = round(far, dec)
        s["portions"] = [0.30, 0.40, 0.30]
        s["trail_r"] = float(pol.get("trail_r", 1.0))
        s["trail_from"] = 1
    elif kind == "usd_all":
        px = entry + d * (float(pol["usd"]) / max(1e-9, pv * lots))
        for i in range(3):
            s["tps"][i]["price"] = round(px, dec)
        s["portions"] = [1.0, 0.0, 0.0]
        s["trail_r"] = 0.0
        s["trail_from"] = 99
    elif kind == "usd_split":
        px1 = entry + d * (float(pol["usd1"]) / max(1e-9, pv * lots))
        px2 = entry + d * (float(pol["usd2"]) / max(1e-9, pv * lots))
        s["tps"][0]["price"] = round(px1, dec)
        s["tps"][1]["price"] = round(px2, dec)
        s["tps"][2]["price"] = round(px2, dec)
        s["portions"] = [0.30, 0.70, 0.0]
        s["trail_r"] = 0.0
        s["trail_from"] = 99
    return s


def _summ(sigs, with_eq=True):
    """Özet: NET (işlem başına grup maliyeti düşülmüş) R ve $ (0.01 lot sabit)."""
    n = wins = losses = be = 0
    r_sum = 0.0
    gw = 0.0
    gl = 0.0
    eq = []
    cum = 0.0
    peak = 0.0
    dd = 0.0
    u_sum = 0.0
    uw = []
    ul = []
    for s in sorted(sigs, key=lambda x: x.get("closed_at") or 0):
        r = float(s.get("r") or 0.0)
        rn = r - float(s.get("cost_r") or 0.0)
        usd = float(s.get("risk_usd_fixed") or 0.0)
        un = rn * usd
        n += 1
        r_sum += rn
        u_sum += un
        # NET sonuca göre: maliyet düşüldükten sonra pozitif = kazanç
        if rn > 0.005:
            wins += 1
            gw += rn
            uw.append(un)
        elif rn < -0.005:
            losses += 1
            gl += abs(rn)
            ul.append(abs(un))
        else:
            be += 1
        cum += rn
        if cum > peak:
            peak = cum
        dd = min(dd, cum - peak)
        if with_eq:
            eq.append({"t": int(s.get("closed_at") or 0), "cum_r": round(cum, 3),
                       "r": round(rn, 3), "usd": round(un, 2)})
    out = {
        "n": n, "wins": wins, "losses": losses, "be": be,
        "win_rate": round(wins / n, 3) if n else 0.0,
        "r_sum": round(r_sum, 2),
        "avg_r": round(r_sum / n, 3) if n else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "max_dd_r": round(dd, 2),
        "usd_sum": round(u_sum, 2),
        "avg_usd": round(u_sum / n, 2) if n else 0.0,
        "avg_win_usd": round(sum(uw) / len(uw), 2) if uw else 0.0,
        "avg_loss_usd": round(sum(ul) / len(ul), 2) if ul else 0.0,
        "wl_ratio": round((sum(uw) / len(uw)) / (sum(ul) / len(ul)), 2) if uw and ul else None,
        "avg_risk_usd": round(sum(float(s.get("risk_usd_fixed") or 0.0) for s in sigs) / n, 2) if n else 0.0,
    }
    # kayıptan sonraki işlem: kaybı takip eden ilk işlem kaybı karşılıyor mu?
    seq = sorted(sigs, key=lambda x: x.get("closed_at") or 0)
    after_r = []
    after_u = []
    prev_loss = False
    for s in seq:
        rn = float(s.get("r") or 0.0) - float(s.get("cost_r") or 0.0)
        un = rn * float(s.get("risk_usd_fixed") or 0.0)
        if prev_loss:
            after_r.append(rn)
            after_u.append(un)
        prev_loss = rn < -0.005
    if after_r:
        out["after_loss"] = {
            "n": len(after_r),
            "win_rate": round(sum(1 for x in after_r if x > 0.005) / len(after_r), 3),
            "avg_usd": round(sum(after_u) / len(after_u), 2),
            "sum_usd": round(sum(after_u), 2),
        }
    if with_eq:
        out["equity"] = eq[-240:]
    return out


def _breakdown(sigs, key):
    groups = {}
    for s in sigs:
        k = s.get(key) or "?"
        groups.setdefault(k, []).append(s)
    return {k: _summ(v, with_eq=False) for k, v in sorted(groups.items())}


def run(cfg, watchlist, root, verbose=True):
    t0 = time.time()
    now = int(time.time())
    min_grade = cfg.get("notify_min_grade", "A")
    min_ord = GRADE_ORDER.get(min_grade, 3)
    base_rp = float(cfg.get("risk_percent", 1.0) or 1.0)
    cost_r = float(cfg.get("cost_r", 0.03) or 0.0)  # işlem başına spread+komisyon (R cinsinden)
    lots_fixed = float((cfg.get("paper") or {}).get("lots", 0.01) or 0.01)
    cost_by_group = cfg.get("costs") or {"metal": 0.03, "index": 0.02, "fx": 0.08,
                                         "crypto": 0.05, "energy": 0.04, "dollar": 0.03}
    max_active = int(cfg.get("max_active_signals", 6) or 6)
    out = {
        "updated": now, "version": 1, "engine": "backtest", "ok": True,
        "period": {}, "coverage": {}, "train": {}, "val": {}, "test": {},
        "by_instrument": {}, "by_grade": {}, "by_setup": {},
        "train_end": None, "val_end": None,
        "weights_train_end": None, "thresholds_train_end": None,
        "notes": [
            "Tüm sonuçlar NET'tir: işlem başına grup maliyeti (spread+komisyon) R'den düşülür; $ değerleri 0.01 lot sabittir.",
            "Grup maliyeti (R): metal 0,015 · index 0,01 · fx 0,04 · crypto 0,02 · energy 0,02 · dollar 0,02 (config.costs).",
            "Haber takvimi: TradingView ekonomik takvimi (newscal.py) — son 2 yılın yüksek/orta etkili olayları; haber öncesi blok ve haber sonrası teyit canlıdaki gibi uygulanır.",
            "VIX ve ABD 10Y geçmişi yok → rejim faktörünün bir kısmı hesaplanmaz; DXY geçmişi dahil.",
            "Bölme: ilk %50 eğitim (ağırlık/eşik güncellenir), %50–70 doğrulama (politika seçimi), son %30 test (hiç dokunulmaz — dürüst sonuç).",
            "Sinyaller 2 saatlik adımlarla değerlendirilir (canlıda 10 dakikada bir taranır; günlük adım 2 yılda çok az sinyal bıraktığı için sıklaştırıldı).",
            "Politika taraması (`policies`): aynı sinyaller farklı çıkış yönetimiyle simüle edilir; seçim YALNIZ doğrulama kümesinde yapılır (`policy_best_val`), test sonucu olduğu gibi raporlanır.",
            "Haber kapıları yüzünden kaçan sinyaller `news_skips` içinde (blackout = haber öncesi/sırası, confirm_wait = haber sonrası teyit).",
            "Geç kalmış kapısı (`fresh_filter`) canlıdaki gibi uygulanır: fiyat TP1'i geçmişse, limit giriş 1 ATR'dan uzaksa ya da kripto verisi bayatsa sinyal açılmaz (`fresh_skips`).",
            "Girişi dolmuş sinyal süre dolunca kapanmaz: TP veya stop olana kadar sonraki barlarla (veri sonuna kadar) izlenir — canlıdaki gibi (`sim_full`); yalnızca dolmamış limit sinyal `expires_at`ta EXPIRED olur (istatistiğe girmez).",
            "TP1 kuralı canlıdaki gibidir: fitil TP1'e değip mum TP1'in gerisinde kapandıysa tüm pozisyon TP1'den kapanır (FULL); aksi halde TP1'de kısmi kâr alınır, SL girişe çekilir ve kalan TP2/TP3'e bekler (paylar %30/%40/%30).",
            "Stop sonrası aynı yöne bekleme: stopla −1R kaybedilen enstrüman+yönde `loss_cooldown_hours` (varsayılan 2 saat) yeni sinyal açılmaz; kazanan yön ve ters yön serbesttir (canlıdaki gibi).",
            "Günlük enstrüman kilidi: aynı gün (TR) bir enstrüman `day_max_stops` (2) kez stop olursa ya da tek işlemde `day_max_loss_usd` (20$, 0.01 lot) veya fazla kaybettirirse o gün kapanana kadar o enstrümana yeni sinyal açılmaz (canlıdaki gibi).",
            "Kırılım Nöbetçisi: sıkışmadan (dar Bollinger/ATR + kutu) hacimli güçlü kırılım tetiklenirse kurgu KIRILIM olur ve `skip_setups` filtresine takılmaz; hazırlık bildirimleri işlem açmaz.",
        ],
        "errors": [],
    }
    dxy_d1 = []
    try:
        dxy_d1 = yahoo_bars("DX-Y.NYB", "1d", "2y")["bars"]
    except Exception as e:  # noqa: BLE001
        out["errors"].append("dxy: " + str(e)[:100])

    datas = {}
    for inst in watchlist:
        iid = inst.get("id")
        if not iid:
            continue
        try:
            h1 = yahoo_bars(inst["yahoo"], "1h", "2y")["bars"]
            d1 = yahoo_bars(inst["yahoo"], "1d", "2y")["bars"]
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{iid} veri: {str(e)[:110]}")
            continue
        h1 = [b for b in h1 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        d1 = [b for b in d1 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        try:
            m15 = yahoo_bars(inst["yahoo"], "15m", "60d")["bars"]
        except Exception:  # noqa: BLE001
            m15 = []
        m15 = [b for b in m15 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        if len(h1) < 500 or len(d1) < MIN_D1:
            out["errors"].append(f"{iid}: yetersiz veri ({len(h1)} H1 / {len(d1)} D1)")
            continue
        t_lo = h1[0]["t"]
        t_hi = h1[-1]["t"]
        T = t_lo + int(0.50 * (t_hi - t_lo))
        V = t_lo + int(0.70 * (t_hi - t_lo))
        steps = []
        i = MIN_H1
        while i < len(h1):
            steps.append((h1[i]["t"] + 3600, i))
            i += STEP
        datas[iid] = {"inst": inst, "h1": h1, "d1": d1, "m15": m15, "steps": steps, "j": 0,
                      "T": T, "V": V, "open": [], "t0": t_lo, "t1": t_hi}
        out["coverage"][iid] = {"h1": len(h1), "d1": len(d1), "m15": len(m15),
                                "steps": len(steps), "signals": 0}
    if not datas:
        out["ok"] = False
        out["errors"].append("hiçbir enstrüman için yeterli geçmiş veri yok")
        write_json(os.path.join(root, "state", "backtest.json"), out, indent=1)
        return out

    perf = {"weights": dict(DEFAULT_WEIGHTS),
            "thresholds": {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}}}
    train_sigs = []
    val_sigs = []
    test_sigs = []
    score_hist = {}
    t_start = min(d["t0"] for d in datas.values())
    t_end = max(d["t1"] for d in datas.values())
    out["train_end"] = min(d["T"] for d in datas.values())
    out["val_end"] = min(d["V"] for d in datas.values())

    # --- geçmiş haber takvimi (Forex Factory aylık sayfaları, önbellekli) ---
    news_errs = []
    news_ev = newscal.ensure(root, t_start - 3 * 86400, t_end + 2 * 86400, news_errs, verbose=verbose)
    news_t = [e["t"] for e in news_ev]
    out["news"] = {
        "events": len(news_ev),
        "high": sum(1 for e in news_ev if e["impact"] == "high"),
        "from": news_ev[0]["t"] if news_ev else None,
        "to": news_ev[-1]["t"] if news_ev else None,
        "errors": news_errs,
    }
    news_skips = {}
    last_loss = {}
    lc_skips = 0
    closed_log = []
    dl_skips = 0
    pol_sigs = {}
    pol_paper = {}
    paper_syms = set((cfg.get("paper") or {}).get("symbols") or [])
    analysis_only = {str(x) for x in (cfg.get("analysis_only") or [])}

    def all_open(t_now):
        res_ = []
        for d in datas.values():
            for s in d["open"]:
                if (s.get("closed_at") or 0) > t_now:
                    res_.append(s)
        return res_

    while True:
        pick = None
        for iid, d in datas.items():
            if d["j"] < len(d["steps"]):
                t = d["steps"][d["j"]][0]
                if pick is None or t < pick[0]:
                    pick = (t, iid)
        if pick is None:
            break
        t_now, iid = pick
        d = datas[iid]
        _, i = d["steps"][d["j"]]
        d["j"] += 1
        h1 = d["h1"]
        d1_slice = [b for b in d["d1"] if b["t"] + 86400 <= t_now][-D1_WIN:]
        h1_slice = h1[max(0, i + 1 - H1_WIN):i + 1]
        if len(h1_slice) < MIN_H1 or len(d1_slice) < MIN_D1:
            continue
        h4 = resample(h1[max(0, i + 1 - H4_H1):i + 1], 4 * 3600)
        if len(h4) < 60:
            continue
        # açık sinyalleri buda
        d["open"] = [s for s in d["open"] if (s.get("closed_at") or 0) > t_now]
        # canlıdaki gibi: aynı enstrümanda açık sinyal varken yenisi açılmaz (yön fark etmez).
        # Analizden önce çık — sık adımda açık pozisyon süresince boşa hesap yapılmasın.
        if d["open"]:
            continue
        dd, e20, e50 = _dxy_bias(dxy_d1, t_now)
        nlo, nhi = t_now - 2 * 3600, t_now + 5 * 3600
        news_win = news_ev[bisect.bisect_left(news_t, nlo):bisect.bisect_right(news_t, nhi)]
        ctx = {"dxy": None, "dxy_dir": dd, "dxy_ema20": e20, "dxy_ema50": e50, "dxy_ok": dd != 0,
               "vix": None, "vix_chg": None, "tnx": None, "news": news_win}
        inst2 = dict(d["inst"])
        inst2["_price"] = h1_slice[-1]["c"]
        # M15/M30: yalnız son 60 günlük 15 dk verisi var (Yahoo 15m sınırı); eski adımlarda yok
        m15_slice = [b for b in d.get("m15") or [] if b["t"] + 900 <= t_now][-400:]
        m30 = resample(m15_slice, 1800) if len(m15_slice) >= 30 else None
        try:
            res = analyze(inst2, {"D1": d1_slice, "H4": h4, "H1": h1_slice,
                                  "M30": m30, "M15": m15_slice or None},
                          ctx, cfg, perf, t_now)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{iid} analiz: {repr(e)[:110]}")
            continue
        if not res:
            continue
        # eşik kalibrasyonu için: D1 uyumu + R:R ≥ 1.8 kapılarını geçen adımların skor dağılımı
        if res["tf_dirs"]["D1"] == res["dir"] and float(res["plan"]["rr2"]) >= 1.8:
            bk = str(int(float(res["score"]) // 5) * 5)
            score_hist[bk] = int(score_hist.get(bk, 0)) + 1
        # haber kapıları: haber penceresi / haber sonrası teyit sinyali bekletir (A+ yerine B
        # notuna düşürmeden önce say → kaç sinyalin haber yüzünden kaçtığı görünür)
        score_ok = float(res.get("score") or 0) >= float(res.get("threshold") or 0)
        if res.get("stale"):
            continue
        if res.get("blackout"):
            if score_ok:
                news_skips["blackout"] = int(news_skips.get("blackout", 0)) + 1
            continue
        if res.get("confirm") == "wait":
            if score_ok:
                news_skips["confirm_wait"] = int(news_skips.get("confirm_wait", 0)) + 1
            continue
        if GRADE_ORDER.get(res["grade"], 0) < min_ord:
            continue
        if day_lock_reason(closed_log, iid, t_now, cfg):
            dl_skips += 1
            continue
        if loss_cooldown_left(last_loss, iid, int(res["dir"]), t_now, cfg) > 0:
            lc_skips += 1
            continue
        ok_q, why_q = creation_filter(res, cfg)
        if not ok_q:
            try:
                nm = why_q.split("(")[1].split(")")[0]
            except Exception:  # noqa: BLE001
                nm = "?"
            flt = out.setdefault("filtered", {})
            flt[nm] = int(flt.get(nm, 0)) + 1
            continue
        # canlıdaki geç-kalmış kapısı (fresh_filter) geriye dönük de aynen uygulanır:
        # fiyat TP1'i geçmişse / limit giriş çok uzaksa / kripto verisi bayatsa sinyal açılmaz
        ok_f, why_f = fresh_filter(res, {"h1": h1_slice, "price": h1_slice[-1]["c"]}, cfg, t_now)
        if not ok_f:
            wf = str(why_f or "")
            kf = "tp1" if "TP1" in wf else ("atr" if "ATR" in wf else "stale")
            fsk = out.setdefault("fresh_skips", {})
            fsk[kf] = int(fsk.get(kf, 0)) + 1
            continue
        if iid in analysis_only:
            continue
        opens = all_open(t_now)
        if res.get("group") in ("metal", "index", "fx"):
            if any(s.get("group") == res.get("group") and int(s.get("dir") or 0) == int(res["dir"])
                   for s in opens):
                continue
        if len(opens) >= max_active:
            continue
        sig = build_signal(res, cfg, t_now)
        sig["risk_pct"] = round(base_rp, 3)
        sig["instrument"] = iid
        sig["group"] = res.get("group")
        sig["source"] = "backtest"
        sig["snap"] = None
        sig["snap_url"] = None
        # sabit 0.01 lot ile bu işlemin dolar riski ve grup maliyeti (R)
        pv_ = float(d["inst"].get("point_value") or 1.0)
        dec_ = int(d["inst"].get("decimals") or 5)
        div_ = 1.0
        if d["inst"].get("pnl_div") == "price":
            div_ = float(h1_slice[-1]["c"]) or 1.0  # JPY kârı → USD (USDJPY)
        sig["risk_usd_fixed"] = round(abs(float(sig["entry"]) - float(sig["sl"])) * pv_ * lots_fixed / div_, 2)
        sig["cost_r"] = float(cost_by_group.get(res.get("group") or d["inst"].get("group") or "", cost_r))
        exp = int(sig["expires_at"])
        rest_all = h1[i + 1:]
        fut = []
        for b in rest_all:
            if b["t"] > exp:
                break
            fut.append(b)
        endp = fut[-1]["c"] if fut else h1_slice[-1]["c"]

        def sim_full(s_):
            """Canlıdaki gibi: giriş dolduysa süre dolunca kapanmaz — TP veya stop olana
            kadar sonraki barlarla (veri sonuna kadar) sürer; dolmamış limit exp'te EXPIRED."""
            simulate_signal(s_, fut, endp, exp + 1)
            if s_.get("filled") and s_.get("status") not in TERMINAL:
                if rest_all and int(rest_all[-1]["t"]) > int(s_.get("last_bar_t") or 0):
                    simulate_signal(s_, rest_all, rest_all[-1]["c"], int(rest_all[-1]["t"]) + 1)
            if s_.get("status") in TERMINAL and not s_.get("closed_at"):
                s_["closed_at"] = exp
            return s_

        pristine = copy.deepcopy(sig)
        try:
            sim_full(sig)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{iid} sim: {repr(e)[:110]}")
            continue
        d["open"].append(sig)
        if (sig.get("filled") and sig.get("r") is not None
                and float(sig.get("r")) <= -0.5 and sig.get("closed_at")):
            key_l = (iid, int(sig.get("dir") or 0))
            last_loss[key_l] = max(int(last_loss.get(key_l) or 0), int(sig["closed_at"]))
            closed_log.append({
                "instrument": iid, "closed_at": int(sig["closed_at"]),
                "r": float(sig["r"]),
                "usd001": round(float(sig["r"]) * float(sig.get("risk_usd_fixed") or 0.0), 2),
            })
        out["coverage"][iid]["signals"] = int(out["coverage"][iid]["signals"]) + 1
        if counted_signal(sig):
            # --- politika taraması: AYNI sinyal (giriş/SL), farklı çıkış yönetimi ---
            sphase = "train" if t_now < d["T"] else ("val" if t_now < d["V"] else "test")
            for pname, pol in POLICIES.items():
                if pol.get("kind") == "plan":
                    alt = sig
                else:
                    alt = _variant(pristine, pol, pv_, lots_fixed, dec_)
                    try:
                        sim_full(alt)
                    except Exception:  # noqa: BLE001
                        continue
                if not counted_signal(alt):
                    continue
                pol_sigs.setdefault(pname, {}).setdefault(sphase, []).append(alt)
                if iid in paper_syms:
                    pol_paper.setdefault(pname, {}).setdefault(sphase, []).append(alt)
            if t_now < d["T"]:
                train_sigs.append(sig)
                try:
                    update_performance(perf, sig, cfg)
                except Exception as e:  # noqa: BLE001
                    out["errors"].append(f"{iid} perf: {repr(e)[:110]}")
            elif t_now < d["V"]:
                val_sigs.append(sig)
            else:
                test_sigs.append(sig)

    all_sigs = train_sigs + val_sigs + test_sigs
    out["period"] = {"from": t_start, "to": t_end}
    out["train"] = _summ(train_sigs)
    out["val"] = _summ(val_sigs)
    out["test"] = _summ(test_sigs)
    out["weights_train_end"] = perf.get("weights")
    out["thresholds_train_end"] = perf.get("thresholds")
    out["by_instrument"] = _breakdown(all_sigs, "instrument")
    out["by_grade"] = _breakdown(all_sigs, "grade")
    out["by_setup"] = _breakdown(all_sigs, "setup")
    out["signals_total"] = len(all_sigs)
    out["score_hist"] = score_hist
    # --- hata teşhisi: kazanan/kaybeden sinyallerde faktör puanları, MFE/MAE, skor bantları ---
    fkeys = list(FACTOR_META.keys())
    wsum = {k: 0.0 for k in fkeys}
    lsum = {k: 0.0 for k in fkeys}
    wn = 0
    ln = 0
    status_counts = {}
    status_r = {}
    sl_stage = {}
    mfe_w = []
    mae_w = []
    mfe_l = []
    mae_l = []
    bands = {}
    losers = []
    for s in all_sigs:
        r = float(s.get("r") or 0.0)
        st = s.get("status")
        status_counts[st] = int(status_counts.get(st, 0)) + 1
        sb = status_r.setdefault(st, {"n": 0, "wins": 0, "r_sum": 0.0})
        sb["n"] += 1
        sb["r_sum"] = round(sb["r_sum"] + r, 3)
        if r > 0.05:
            sb["wins"] += 1
        if st == "SL":
            k2 = str(int(s.get("stage", 0)))
            sl_stage[k2] = int(sl_stage.get(k2, 0)) + 1
        fmap = {f["key"]: float(f.get("points") or 0) for f in (s.get("factors") or [])}
        bk = str(int(float(s.get("score") or 0) // 5) * 5)
        bb = bands.setdefault(bk, {"n": 0, "wins": 0, "r_sum": 0.0})
        bb["n"] += 1
        bb["r_sum"] = round(bb["r_sum"] + r, 3)
        if r > 0.05:
            bb["wins"] += 1
            wn += 1
            for k in fkeys:
                wsum[k] += fmap.get(k, 0.0)
            mfe_w.append(float(s.get("mf_r") or 0.0))
            mae_w.append(float(s.get("ma_r") or 0.0))
        elif r < -0.05:
            ln += 1
            for k in fkeys:
                lsum[k] += fmap.get(k, 0.0)
            mfe_l.append(float(s.get("mf_r") or 0.0))
            mae_l.append(float(s.get("ma_r") or 0.0))
            if len(losers) < 30:
                losers.append({
                    "t": s.get("created_at"), "inst": s.get("instrument"), "dir": s.get("dir"),
                    "grade": s.get("grade"), "setup": s.get("setup"), "score": s.get("score"),
                    "status": st, "r": round(r, 3), "mf": s.get("mf_r"), "ma": s.get("ma_r"),
                    "entry_type": s.get("entry_type"),
                    "phase": ("train" if (s.get("created_at") or 0)
                              < (datas.get(s.get("instrument")) or {}).get("T", 0) else "test"),
                    "factors": fmap,
                })

    def _avg(xs):
        return round(sum(xs) / len(xs), 2) if xs else None

    fact_diag = {}
    for k in fkeys:
        wa = round(wsum[k] / wn, 2) if wn else None
        la = round(lsum[k] / ln, 2) if ln else None
        fact_diag[k] = {"max": FACTOR_META[k][1], "win_avg": wa, "loss_avg": la,
                        "gap": round(wa - la, 2) if (wa is not None and la is not None) else None}
    out["diag"] = {
        "factors": fact_diag,
        "mfe_mae": {"wins": {"mfe": _avg(mfe_w), "mae": _avg(mae_w)},
                    "losses": {"mfe": _avg(mfe_l), "mae": _avg(mae_l)}},
        "status_counts": status_counts,
        "by_status": {k: {"n": v["n"], "wins": v["wins"],
                          "avg_r": round(v["r_sum"] / v["n"], 3) if v["n"] else 0}
                      for k, v in sorted(status_r.items())},
        "sl_stage": sl_stage,
        "bands": {k: {"n": v["n"], "win_rate": round(v["wins"] / v["n"], 3) if v["n"] else 0,
                      "r_sum": v["r_sum"], "avg_r": round(v["r_sum"] / v["n"], 3) if v["n"] else 0}
                  for k, v in sorted(bands.items(), key=lambda kv: int(kv[0]))},
        "losers": losers,
    }
    out["news_skips"] = news_skips
    out["loss_cooldown_skips"] = lc_skips
    out["day_lock_skips"] = dl_skips
    out["cost_r"] = cost_r
    out["lots_fixed"] = lots_fixed
    out["policies"] = {}
    for pname, ph in pol_sigs.items():
        row = {}
        for phase in ("train", "val", "test"):
            if ph.get(phase):
                row[phase] = _summ(ph[phase], with_eq=False)
        out["policies"][pname] = row
    # kâğıt hesap enstrümanı (XAUUSD) için politika sonuçları ayrı: seçim bunun
    # DOĞRULAMA (val) sonuçlarına göre yapılır → test sonucu dürüst kalır
    out["policy_paper"] = {}
    for pname, ph in pol_paper.items():
        row = {}
        for phase in ("train", "val", "test"):
            if ph.get(phase):
                row[phase] = _summ(ph[phase], with_eq=False)
        out["policy_paper"][pname] = row
    src_pol = out["policy_paper"] if out["policy_paper"] else out["policies"]
    best_p, best_v = None, None
    for pname, row in src_pol.items():
        v = row.get("val") or {}
        if not v.get("n"):
            continue
        wr = float(v.get("wl_ratio") or 0.0)
        if wr <= 1.0 or float(v.get("win_rate") or 0.0) < 0.50:
            continue
        au = float(v.get("avg_usd") or 0.0)
        if best_v is None or au > best_v:
            best_v = au
            best_p = pname
    out["policy_best_val"] = best_p
    # --- canlı dönem karşılaştırması: eski sonuçlar yerine mevcut sistem olsaydı ne olurdu? ---
    try:
        from compare_live import run_window
        lc = run_window(cfg, watchlist, root, verbose=verbose)
        out["live_compare"] = lc
        if lc.get("ok"):
            out["notes"].append(
                "Canlı dönem karşılaştırması (`live_compare`): canlı botun ilk sinyalinden "
                "bugüne kadarki günler mevcut kurallarla (güncel config, saatlik adım, sabit "
                "0.01 lot, maliyet düşülmüş net) yeniden oynatılır; eski gerçek sonuç "
                "`state/performance.json` / `state/paper.json` ile karşılaştırılır.")
    except Exception as e:  # noqa: BLE001
        out["live_compare"] = {"ok": False, "error": repr(e)[:200]}
        out["errors"].append("canli karsilastirma: " + repr(e)[:140])
    out["coverage"]["_sweep"] = {"steps": sum(d["j"] for d in datas.values())}
    out["duration"] = round(time.time() - t0, 1)
    out["ok"] = len(out["errors"]) <= 2
    write_json(os.path.join(root, "state", "backtest.json"), out, indent=1)
    if verbose:
        def _line(tag, s_):
            if not s_ or not s_.get("n"):
                return f"{tag}: sinyal yok"
            return (f"{tag}: n={s_['n']} kazanma %{s_['win_rate'] * 100:.0f} | R {s_['r_sum']} "
                    f"ort {s_['avg_r']} | $ ort {s_.get('avg_usd')} (K {s_.get('avg_win_usd')} / "
                    f"Z {s_.get('avg_loss_usd')} · K/Z {s_.get('wl_ratio')}) | PF {s_.get('profit_factor')} "
                    f"| risk$ {s_.get('avg_risk_usd')}")
        print("== Piyasa Radari backtest ==")
        print(f"donem: {time.strftime('%Y-%m-%d', time.gmtime(t_start))} → "
              f"{time.strftime('%Y-%m-%d', time.gmtime(t_end))} | "
              f"bolme: egitim {time.strftime('%Y-%m-%d', time.gmtime(out['train_end']))} / "
              f"val {time.strftime('%Y-%m-%d', time.gmtime(out['val_end']))}")
        print(f"haber: {out['news']['events']} olay (yuksek {out['news']['high']}) | "
              f"atlanan: {news_skips} | hata: {len(news_errs)}")
        print(_line("egitim", out["train"]))
        print(_line("val   ", out["val"]))
        print(_line("test  ", out["test"]))
        print(f"politika secimi (val): {best_p}")
        for pname, row in src_pol.items():
            v = row.get("val") or {}
            t_ = row.get("test") or {}
            tr_ = row.get("train") or {}
            print(f"POL {pname:<14} egitim $ {tr_.get('avg_usd')} (n {tr_.get('n')}) | "
                  f"val $ {v.get('avg_usd')} kazanma %{100 * (v.get('win_rate') or 0):.0f} "
                  f"K/Z {v.get('wl_ratio')} PF {v.get('profit_factor')} (n {v.get('n')}) | "
                  f"test $ {t_.get('avg_usd')} kazanma %{100 * (t_.get('win_rate') or 0):.0f} "
                  f"K/Z {t_.get('wl_ratio')} PF {t_.get('profit_factor')} (n {t_.get('n')})")
        print(f"sure: {out['duration']}s | hata: {len(out['errors'])}")
        for e in out["errors"][:8]:
            print("HATA:", e)
    return out


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = read_json(os.path.join(root, "config.json"), {}) or {}
    wl = read_json(os.path.join(root, "watchlist.json"), []) or []
    r = run(cfg, wl, root)
    sys.exit(0 if r.get("ok") else 1)
