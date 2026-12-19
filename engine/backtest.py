#!/usr/bin/env python3
"""Geçmiş test (walk-forward): motorun A+/A kurallarını son ~2 yılın gerçek verisinde dener.

Yöntem
- Her enstrüman için Yahoo'dan 1h (~2 yıl) + 1d (2 yıl) çekilir.
- Günlük adımlarla (24 H1 bar) o ana kadarki KAPANMIŞ mumlarla motor çalıştırılır;
  eşiği geçen (A / A+) sinyal açılır ve SONRAKİ barlarla (giriş, SL, TP1-3, iptal)
  birebir canlı döngüdeki gibi simüle edilir.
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
from state import simulate_signal, counted_signal, update_performance
from main import build_signal, creation_filter
import newscal

# TP1 taraması: aynı sinyaller bu TP1 çarpanlarıyla yeniden simüle edilir
SWEEP_TP1 = [0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.8, 1.0]

H1_WIN = 900
H4_H1 = 1400
D1_WIN = 300
STEP = 24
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


def _summ(sigs, with_eq=True):
    n = wins = losses = be = 0
    r_sum = 0.0
    gw = 0.0
    gl = 0.0
    eq = []
    cum = 0.0
    peak = 0.0
    dd = 0.0
    for s in sorted(sigs, key=lambda x: x.get("closed_at") or 0):
        r = float(s.get("r") or 0.0)
        n += 1
        r_sum += r
        if r > 0.05:
            wins += 1
            gw += r
        elif r < -0.05:
            losses += 1
            gl += abs(r)
        else:
            be += 1
        cum += r
        if cum > peak:
            peak = cum
        dd = min(dd, cum - peak)
        if with_eq:
            eq.append({"t": int(s.get("closed_at") or 0), "cum_r": round(cum, 3), "r": round(r, 3)})
    out = {
        "n": n, "wins": wins, "losses": losses, "be": be,
        "win_rate": round(wins / n, 3) if n else 0.0,
        "r_sum": round(r_sum, 2),
        "avg_r": round(r_sum / n, 3) if n else 0.0,
        "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "max_dd_r": round(dd, 2),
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
    max_active = int(cfg.get("max_active_signals", 6) or 6)
    out = {
        "updated": now, "version": 1, "engine": "backtest", "ok": True,
        "period": {}, "coverage": {}, "train": {}, "test": {},
        "by_instrument": {}, "by_grade": {}, "by_setup": {},
        "train_end": None, "weights_train_end": None, "thresholds_train_end": None,
        "notes": [
            "Yaklaşık sonuç: spread/komisyon/kayma yok.",
            "Haber takvimi: TradingView ekonomik takvimi (newscal.py) — son 2 yılın yüksek/orta etkili olayları; haber öncesi blok ve haber sonrası teyit canlıdaki gibi uygulanır.",
            "VIX ve ABD 10Y geçmişi yok → rejim faktörünün bir kısmı hesaplanmaz; DXY geçmişi dahil.",
            "Sinyal başına risk %1 sabit; portföy risk kalkanı kapalı.",
            "İlk %70 eğitim (ağırlık/eşik güncellenir), son %30 test (kurallar dondurulmuş).",
            "Sinyaller 1 günlük adımlarla değerlendirilir (canlıda 10 dakikada bir taranır).",
            "`tp1_sweep` içindeki `win_rate_net` / `avg_r_net`: işlem başına `cost_r` (varsayılan 0.03R) spread+komisyon düşülmüş hâli; ana istatistik brüttür.",
            "Haber kapıları yüzünden kaçan sinyaller `news_skips` içinde (blackout = haber öncesi/sırası, confirm_wait = haber sonrası teyit).",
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
        if len(h1) < 500 or len(d1) < MIN_D1:
            out["errors"].append(f"{iid}: yetersiz veri ({len(h1)} H1 / {len(d1)} D1)")
            continue
        t_lo = h1[0]["t"]
        t_hi = h1[-1]["t"]
        T = t_lo + int(0.70 * (t_hi - t_lo))
        steps = []
        i = MIN_H1
        while i < len(h1):
            steps.append((h1[i]["t"] + 3600, i))
            i += STEP
        datas[iid] = {"inst": inst, "h1": h1, "d1": d1, "steps": steps, "j": 0,
                      "T": T, "open": [], "t0": t_lo, "t1": t_hi}
        out["coverage"][iid] = {"h1": len(h1), "d1": len(d1), "steps": len(steps), "signals": 0}
    if not datas:
        out["ok"] = False
        out["errors"].append("hiçbir enstrüman için yeterli geçmiş veri yok")
        write_json(os.path.join(root, "state", "backtest.json"), out, indent=1)
        return out

    perf = {"weights": {k: 1.0 for k in DEFAULT_WEIGHTS},
            "thresholds": {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}}}
    train_sigs = []
    test_sigs = []
    score_hist = {}
    t_start = min(d["t0"] for d in datas.values())
    t_end = max(d["t1"] for d in datas.values())
    out["train_end"] = min(d["T"] for d in datas.values())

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
    sweep = {}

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
        dd, e20, e50 = _dxy_bias(dxy_d1, t_now)
        nlo, nhi = t_now - 2 * 3600, t_now + 5 * 3600
        news_win = news_ev[bisect.bisect_left(news_t, nlo):bisect.bisect_right(news_t, nhi)]
        ctx = {"dxy": None, "dxy_dir": dd, "dxy_ema20": e20, "dxy_ema50": e50, "dxy_ok": dd != 0,
               "vix": None, "vix_chg": None, "tnx": None, "news": news_win}
        inst2 = dict(d["inst"])
        inst2["_price"] = h1_slice[-1]["c"]
        try:
            res = analyze(inst2, {"D1": d1_slice, "H4": h4, "H1": h1_slice}, ctx, cfg, perf, t_now)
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
        ok_q, why_q = creation_filter(res, cfg)
        if not ok_q:
            try:
                nm = why_q.split("(")[1].split(")")[0]
            except Exception:  # noqa: BLE001
                nm = "?"
            flt = out.setdefault("filtered", {})
            flt[nm] = int(flt.get(nm, 0)) + 1
            continue
        opens = all_open(t_now)
        if any(s.get("instrument") == iid and int(s.get("dir") or 0) == int(res["dir"]) for s in opens):
            continue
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
        exp = int(sig["expires_at"])
        fut = []
        for b in h1[i + 1:]:
            if b["t"] > exp:
                break
            fut.append(b)
        endp = fut[-1]["c"] if fut else h1_slice[-1]["c"]
        pristine = copy.deepcopy(sig)
        try:
            simulate_signal(sig, fut, endp, exp + 1)
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{iid} sim: {repr(e)[:110]}")
            continue
        if not sig.get("closed_at"):
            sig["closed_at"] = exp
        d["open"].append(sig)
        out["coverage"][iid]["signals"] = int(out["coverage"][iid]["signals"]) + 1
        if counted_signal(sig):
            # --- TP1 taraması: aynı sinyal, farklı TP1 çarpanı (giriş/SL/TP2/TP3 sabit) ---
            dec_ = int(d["inst"].get("decimals") or 5)
            sphase = "train" if t_now < d["T"] else "test"
            for k in SWEEP_TP1:
                alt = copy.deepcopy(pristine)
                alt["tps"][0]["price"] = round(float(alt["entry"]) + int(alt["dir"]) * k * float(alt["risk"]), dec_)
                alt["tps"][0]["r"] = k
                try:
                    simulate_signal(alt, fut, endp, exp + 1)
                except Exception:  # noqa: BLE001
                    continue
                if not alt.get("closed_at"):
                    alt["closed_at"] = exp
                if not counted_signal(alt):
                    continue
                sb = sweep.setdefault(str(k), {}).setdefault(
                    sphase, {"n": 0, "wins": 0, "losses": 0, "be": 0, "r_sum": 0.0, "gw": 0.0, "gl": 0.0,
                             "wins_net": 0, "r_sum_net": 0.0})
                rr_ = float(alt.get("r") or 0.0)
                rn_ = rr_ - cost_r
                sb["n"] += 1
                sb["r_sum"] = round(sb["r_sum"] + rr_, 4)
                sb["r_sum_net"] = round(sb["r_sum_net"] + rn_, 4)
                if rr_ > 0.05:
                    sb["wins"] += 1
                    sb["gw"] = round(sb["gw"] + rr_, 4)
                elif rr_ < -0.05:
                    sb["losses"] += 1
                    sb["gl"] = round(sb["gl"] + abs(rr_), 4)
                else:
                    sb["be"] += 1
                if rn_ > 0.05:
                    sb["wins_net"] += 1
            if t_now < d["T"]:
                train_sigs.append(sig)
                try:
                    update_performance(perf, sig, cfg)
                except Exception as e:  # noqa: BLE001
                    out["errors"].append(f"{iid} perf: {repr(e)[:110]}")
            else:
                test_sigs.append(sig)

    all_sigs = train_sigs + test_sigs
    out["period"] = {"from": t_start, "to": t_end}
    out["train"] = _summ(train_sigs)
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
    out["cost_r"] = cost_r
    out["tp1_sweep"] = {}
    for k, b in sweep.items():
        row = {}
        for phase in ("train", "test"):
            v = b.get(phase)
            if not v or not v["n"]:
                continue
            row[phase] = {"n": v["n"], "win_rate": round(v["wins"] / v["n"], 3),
                          "avg_r": round(v["r_sum"] / v["n"], 3),
                          "profit_factor": round(v["gw"] / v["gl"], 2) if v["gl"] > 0 else None,
                          "win_rate_net": round(v["wins_net"] / v["n"], 3),
                          "avg_r_net": round(v["r_sum_net"] / v["n"], 3)}
        out["tp1_sweep"][k] = row
    out["coverage"]["_sweep"] = {"steps": sum(d["j"] for d in datas.values())}
    out["duration"] = round(time.time() - t0, 1)
    out["ok"] = len(out["errors"]) <= 2
    write_json(os.path.join(root, "state", "backtest.json"), out, indent=1)
    if verbose:
        tr = out["train"]
        te = out["test"]
        print(f"== Piyasa Radari backtest ==")
        print(f"donem: {time.strftime('%Y-%m-%d', time.gmtime(t_start))} → "
              f"{time.strftime('%Y-%m-%d', time.gmtime(t_end))} | "
              f"bolme: {time.strftime('%Y-%m-%d', time.gmtime(out['train_end']))}")
        print(f"haber: {out['news']['events']} olay (yuksek {out['news']['high']}) | "
              f"atlanan: {news_skips} | hata: {len(news_errs)}")
        print(f"egitim: {tr['n']} sinyal | kazanma %{tr['win_rate'] * 100:.0f} | R {tr['r_sum']} | ort {tr['avg_r']}")
        print(f"test  : {te['n']} sinyal | kazanma %{te['win_rate'] * 100:.0f} | R {te['r_sum']} | ort {te['avg_r']}")
        for k, row in sorted(out["tp1_sweep"].items(), key=lambda kv: float(kv[0])):
            a = row.get("train") or {}
            b = row.get("test") or {}
            print(f"TP1 {k}R: egitim n={a.get('n')} kazanma %{100 * (a.get('win_rate') or 0):.0f} "
                  f"net %{100 * (a.get('win_rate_net') or 0):.0f} ort {a.get('avg_r')} PF {a.get('profit_factor')} | "
                  f"test n={b.get('n')} kazanma %{100 * (b.get('win_rate') or 0):.0f} "
                  f"net %{100 * (b.get('win_rate_net') or 0):.0f} ort {b.get('avg_r')} PF {b.get('profit_factor')}")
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
