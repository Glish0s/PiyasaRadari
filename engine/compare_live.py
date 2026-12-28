#!/usr/bin/env python3
"""Canlı dönem karşılaştırması: eski sonuçlar yerine mevcut sistem olsaydı ne olurdu?

Canlı botun ilk sinyalinden bugüne kadarki günler, **şu anki kurallarla** (mevcut
config: yapısal giriş/SL, TP1 kırılım kuralı, `quality.skip_setups`, `analysis_only`,
haber kapıları, portföy risk kalkanı; varsayılan ağırlıklar, eşik `min_score_a_plus`)
Yahoo'nun gerçek geçmiş verisiyle saatlik adımlarla baştan oynatılır. Eski dönemin
gerçek sonuçları `state/performance.json` (eşit ağırlıklı R) ve `state/paper.json`
(0,01 lot sabit $ kâğıt hesap) içinden okunur; sonuç `state/backtest.json →
live_compare` altına yazılır.

Yöntem notları
- Karar her H1 mum kapanışında verilir (canlıda 1–10 dk tarama; aynı kapanmış mum).
- Simülasyon canlı/geçmiş testle aynı `state.simulate_signal`: 12 saatlik limit süresi,
  dolmuş pozisyon TP/SL'ye kadar sürer; TP1 kırılım kuralı dahil.
- $ sonuçları kâğıt hesapla aynı ölçekte: sabit 0.01 lot. `net` grup maliyetini
  (`cost_r`) düşer, `gross` maliyetsizdir (eski kâğıt hesap maliyetsizdi).
- Öğrenme (ağırlık/eşik) replay sırasında kapanan sinyallerle çalışır (canlı gibi).
- Kripto (BTC/ETH) ve DXY işlemleri yoktur (mevcut sistem); eski sonuçlarda vardı.
- Ölçüm farkı: eski sonuçlar canlı TradingView/15 dk akışıyla, yeni replay Yahoo H1
  kapanmış mumlarıyla ölçülür — fark birkaç işlemin sonucunu değiştirebilir.
"""
import bisect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json, read_jsonl
from sources import yahoo_bars, resample
from scoring import analyze, GRADE_ORDER, DEFAULT_WEIGHTS
from state import (simulate_signal, counted_signal, update_performance, TERMINAL,
                   loss_cooldown_left, day_lock_reason)
from main import build_signal, creation_filter, fresh_filter
from backtest import _dxy_bias, _summ, _breakdown
import newscal

H1_WIN = 900
H4_H1 = 1400
D1_WIN = 300
MIN_H1 = 220
MIN_D1 = 210


def _load_data(watchlist, errs):
    datas = {}
    for inst in watchlist:
        iid = inst.get("id")
        if not iid:
            continue
        try:
            h1 = yahoo_bars(inst["yahoo"], "1h", "3mo")["bars"]
            if len(h1) < 1100:
                h1 = yahoo_bars(inst["yahoo"], "1h", "6mo")["bars"]
        except Exception as e:  # noqa: BLE001
            errs.append(f"{iid} h1: {str(e)[:90]}")
            continue
        try:
            d1 = yahoo_bars(inst["yahoo"], "1d", "2y")["bars"]
        except Exception as e:  # noqa: BLE001
            errs.append(f"{iid} d1: {str(e)[:90]}")
            continue
        try:
            m15 = yahoo_bars(inst["yahoo"], "15m", "60d")["bars"]
        except Exception:  # noqa: BLE001
            m15 = []
        h1 = [b for b in h1 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        d1 = [b for b in d1 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        m15 = [b for b in m15 if min(b["o"], b["h"], b["l"], b["c"]) > 0]
        if len(h1) < 950 or len(d1) < MIN_D1:
            errs.append(f"{iid}: yetersiz veri ({len(h1)} H1 / {len(d1)} D1)")
            continue
        datas[iid] = {"inst": inst, "h1": h1, "d1": d1, "m15": m15}
    return datas


def _replay(cfg, datas, dxy_d1, news_ev, news_t, t_start, t_end, errs):
    min_grade = cfg.get("notify_min_grade", "A")
    min_ord = GRADE_ORDER.get(min_grade, 3)
    max_active = int(cfg.get("max_active_signals", 6) or 6)
    max_pr = float(cfg.get("max_portfolio_risk", 3.0) or 3.0)
    base_rp = float(cfg.get("risk_percent", 1.0) or 1.0)
    cost_r = float(cfg.get("cost_r", 0.03) or 0.0)
    lots_fixed = float((cfg.get("paper") or {}).get("lots", 0.01) or 0.01)
    cost_by_group = cfg.get("costs") or {"metal": 0.03, "index": 0.02, "fx": 0.08,
                                         "crypto": 0.05, "energy": 0.04, "dollar": 0.03}
    analysis_only = {str(x) for x in (cfg.get("analysis_only") or [])}
    # mevcut sistemin başlangıç noktası: varsayılan ağırlıklar + config eşiği
    perf = {"weights": dict(DEFAULT_WEIGHTS),
            "thresholds": {"global": int(cfg.get("min_score_a_plus", 70)),
                           "per_instrument": {}}}
    events = []
    for iid, d in datas.items():
        h1 = d["h1"]
        for k in range(H1_WIN - 1, len(h1)):
            tn = int(h1[k]["t"]) + 3600
            if tn > t_end:
                break
            if tn < t_start:
                continue
            events.append((tn, iid, k))
    events.sort(key=lambda x: (x[0], x[1]))
    opens = []
    sigs = []
    opened = []
    skips = {"stale": 0, "blackout": 0, "confirm_wait": 0, "grade": 0, "quality": 0,
             "fresh": 0, "analysis_only": 0, "same_inst": 0, "group": 0,
             "max_active": 0, "portfolio": 0, "loss_cooldown": 0, "day_lock": 0}
    last_loss = {}
    closed_log = []
    for t_now, iid, k in events:
        d = datas[iid]
        h1 = d["h1"]
        opens = [s for s in opens if (s.get("closed_at") or 0) > t_now]
        d1_slice = [b for b in d["d1"] if b["t"] + 86400 <= t_now][-D1_WIN:]
        h1_slice = h1[max(0, k + 1 - H1_WIN):k + 1]
        if len(h1_slice) < MIN_H1 or len(d1_slice) < MIN_D1:
            continue
        h4 = resample(h1[max(0, k + 1 - H4_H1):k + 1], 4 * 3600)
        if len(h4) < 60:
            continue
        dd, e20, e50 = _dxy_bias(dxy_d1, t_now)
        nlo, nhi = t_now - 2 * 3600, t_now + 5 * 3600
        news_win = news_ev[bisect.bisect_left(news_t, nlo):bisect.bisect_right(news_t, nhi)]
        ctx = {"dxy": None, "dxy_dir": dd, "dxy_ema20": e20, "dxy_ema50": e50,
               "dxy_ok": dd != 0, "vix": None, "vix_chg": None, "tnx": None, "news": news_win}
        inst2 = dict(d["inst"])
        inst2["_price"] = h1_slice[-1]["c"]
        m15_slice = [b for b in d.get("m15") or [] if b["t"] + 900 <= t_now][-400:]
        m30 = resample(m15_slice, 1800) if len(m15_slice) >= 30 else None
        try:
            res = analyze(inst2, {"D1": d1_slice, "H4": h4, "H1": h1_slice,
                                  "M30": m30, "M15": m15_slice or None},
                          ctx, cfg, perf, t_now)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{iid} analiz: {repr(e)[:100]}")
            continue
        if not res:
            continue
        if res.get("stale"):
            skips["stale"] += 1
            continue
        if res.get("blackout"):
            skips["blackout"] += 1
            continue
        if res.get("confirm") == "wait":
            skips["confirm_wait"] += 1
            continue
        if GRADE_ORDER.get(res["grade"], 0) < min_ord:
            skips["grade"] += 1
            continue
        ok_q, _ = creation_filter(res, cfg)
        if not ok_q:
            skips["quality"] += 1
            continue
        ok_f, _ = fresh_filter(res, {"h1": h1_slice, "price": h1_slice[-1]["c"]}, cfg, t_now)
        if not ok_f:
            skips["fresh"] += 1
            continue
        if iid in analysis_only:
            skips["analysis_only"] += 1
            continue
        # canlıdaki gibi: aynı enstrümanda açık işlem/sinyal varken yenisi açılmaz (yön fark etmez)
        if any(s.get("instrument") == iid for s in opens):
            skips["same_inst"] += 1
            continue
        if day_lock_reason(closed_log, iid, t_now, cfg):
            skips["day_lock"] += 1
            continue
        if loss_cooldown_left(last_loss, iid, int(res["dir"]), t_now, cfg) > 0:
            skips["loss_cooldown"] += 1
            continue
        if res.get("group") in ("metal", "index", "fx"):
            if any(s.get("group") == res.get("group") and int(s.get("dir") or 0) == int(res["dir"])
                   for s in opens):
                skips["group"] += 1
                continue
        if len(opens) >= max_active:
            skips["max_active"] += 1
            continue
        total_risk = sum(float(s.get("risk_pct") or base_rp) for s in opens)
        remaining = max(0.0, max_pr - total_risk)
        if remaining < 0.25 * base_rp:
            skips["portfolio"] += 1
            continue
        sig = build_signal(res, cfg, t_now)
        # canlı gibi: karar anından SONRAKİ ilk H1 barı da izlenir (backtest'te created_at
        # bar kapanışına eşit olduğu için o bar atlanıyordu); -1 sınırı bunu açar
        sig["last_bar_t"] = t_now - 1
        sig["instrument"] = iid
        sig["group"] = res.get("group")
        sig["source"] = "compare"
        sig["snap"] = None
        sig["snap_url"] = None
        pv_ = float(d["inst"].get("point_value") or 1.0)
        div_ = 1.0
        if d["inst"].get("pnl_div") == "price" and float(h1_slice[-1]["c"]) > 0:
            div_ = float(h1_slice[-1]["c"])
        sig["risk_usd_fixed"] = round(
            abs(float(sig["entry"]) - float(sig["sl"])) * pv_ * lots_fixed / div_, 2)
        sig["cost_r"] = float(cost_by_group.get(
            res.get("group") or d["inst"].get("group") or "", cost_r))
        sig["risk_pct"] = round(remaining if remaining < base_rp else base_rp, 3)
        exp = int(sig["expires_at"])
        rest_all = h1[k + 1:]
        fut = []
        for b in rest_all:
            if b["t"] > exp:
                break
            fut.append(b)
        endp = fut[-1]["c"] if fut else h1_slice[-1]["c"]
        try:
            simulate_signal(sig, fut, endp, exp + 1)
            if sig.get("filled") and sig.get("status") not in TERMINAL:
                if rest_all and int(rest_all[-1]["t"]) > int(sig.get("last_bar_t") or 0):
                    simulate_signal(sig, rest_all, rest_all[-1]["c"],
                                    int(rest_all[-1]["t"]) + 1)
            if sig.get("status") in TERMINAL and not sig.get("closed_at"):
                sig["closed_at"] = exp
        except Exception as e:  # noqa: BLE001
            errs.append(f"{iid} sim: {repr(e)[:100]}")
            continue
        opened.append(sig)
        opens.append(sig)
        if (sig.get("filled") and sig.get("r") is not None
                and float(sig.get("r")) <= -0.5 and sig.get("closed_at")):
            key_l = (iid, int(sig.get("dir") or 0))
            last_loss[key_l] = max(int(last_loss.get(key_l) or 0), int(sig["closed_at"]))
            closed_log.append({
                "instrument": iid, "closed_at": int(sig["closed_at"]),
                "r": float(sig["r"]),
                "usd001": round(float(sig["r"]) * float(sig.get("risk_usd_fixed") or 0.0), 2),
            })
        if counted_signal(sig):
            sigs.append(sig)
            try:
                update_performance(perf, sig, cfg)
            except Exception:  # noqa: BLE001
                pass
    return sigs, opened, skips


def run_window(cfg, watchlist, root, verbose=True):
    t0 = time.time()
    now = int(time.time())
    errs = []
    perf_old = read_json(os.path.join(root, "state", "performance.json"), {}) or {}
    paper_old = read_json(os.path.join(root, "state", "paper.json"), {}) or {}
    recs = read_jsonl(os.path.join(root, "state", "history.jsonl"))
    starts = [int(r.get("created_at") or 0) for r in recs if r.get("created_at")]
    if not starts:
        ps = int(paper_old.get("started") or 0)
        if ps:
            starts.append(ps)
    if not starts:
        return {"ok": False, "error": "canlı geçmiş yok (history/paper boş)"}
    t_start = min(starts)
    t_end = now
    datas = _load_data(watchlist, errs)
    if not datas:
        return {"ok": False, "error": "veri alınamadı", "errors": errs[:5]}
    dxy_d1 = []
    try:
        dxy_d1 = yahoo_bars("DX-Y.NYB", "1d", "2y")["bars"]
    except Exception as e:  # noqa: BLE001
        errs.append("dxy: " + str(e)[:90])
    news_errs = []
    news_ev = newscal.ensure(root, t_start - 3 * 86400, t_end + 2 * 86400,
                             news_errs, verbose=verbose)
    news_t = [e["t"] for e in news_ev]
    sigs, opened, skips = _replay(cfg, datas, dxy_d1, news_ev, news_t,
                                  t_start, t_end, errs)

    new_net = _summ(sigs)
    gross_r = sum(float(s.get("r") or 0.0) for s in sigs)
    gross_usd = sum(float(s.get("r") or 0.0) * float(s.get("risk_usd_fixed") or 0.0)
                    for s in sigs)
    cost_usd = sum(float(s.get("cost_r") or 0.0) * float(s.get("risk_usd_fixed") or 0.0)
                   for s in sigs)
    old_perf = perf_old.get("stats") or {}
    old_paper = paper_old.get("stats") or {}
    acct = paper_old.get("account") or {}
    start_usd = float(acct.get("start") or 5000.0)

    out = {
        "ok": True,
        "window": {
            "from": t_start, "to": t_end,
            "from_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(t_start)),
            "to_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(t_end)),
            "days": round((t_end - t_start) / 86400.0, 1),
        },
        "old": {
            "r": {"n": old_perf.get("n"), "win_rate": old_perf.get("win_rate"),
                  "avg_r": old_perf.get("avg_r"), "r_sum": old_perf.get("r_sum"),
                  "profit_factor": old_perf.get("profit_factor")},
            "paper": {
                "n": old_paper.get("n"), "win_rate": old_paper.get("win_rate"),
                "pnl_usd": old_paper.get("pnl"), "profit_factor": old_paper.get("profit_factor"),
                "start": acct.get("start"), "balance": acct.get("balance"),
                "return_pct": round(100.0 * float(old_paper.get("pnl") or 0.0) / start_usd, 2),
            },
            "by_instrument": {k: {"n": v.get("n"), "avg_r": v.get("avg_r")}
                              for k, v in (perf_old.get("by_instrument") or {}).items()},
            "by_setup": {k: {"n": v.get("n"), "avg_r": v.get("avg_r")}
                         for k, v in (perf_old.get("by_setup") or {}).items()},
        },
        "new": {
            **new_net,
            "signals_opened": len(opened),
            "signals_counted": len(sigs),
            "open_at_end": sum(1 for s in opened
                               if s.get("status") not in TERMINAL),
            "gross_r_sum": round(gross_r, 2),
            "gross_usd_sum": round(gross_usd, 2),
            "cost_usd_sum": round(cost_usd, 2),
            "balance_net": round(start_usd + float(new_net.get("usd_sum") or 0.0), 2),
            "return_pct": round(100.0 * float(new_net.get("usd_sum") or 0.0) / start_usd, 2),
        },
        "by_instrument": _breakdown(sigs, "instrument"),
        "by_setup": _breakdown(sigs, "setup"),
        "by_grade": _breakdown(sigs, "grade"),
        "skips": skips,
        "news": {"events": len(news_ev), "errors": news_errs[:3]},
        "errors": errs[:10],
        "duration": round(time.time() - t0, 1),
    }
    if verbose:
        w = out["window"]
        o_r = out["old"]["r"]
        o_p = out["old"]["paper"]
        nw = out["new"]
        print("== Canli donem karsilastirmasi ==")
        print(f"pencere: {w['from_utc']} → {w['to_utc']} ({w['days']} gun)")
        print(f"eski (gercek): n={o_r.get('n')} kazanma %{100 * float(o_r.get('win_rate') or 0):.0f} "
              f"| ort R {o_r.get('avg_r')} | kagit {o_p.get('pnl_usd')}$ "
              f"(%{o_p.get('return_pct')})")
        print(f"yeni (mevcut sistem): n={nw.get('n')} kazanma %{100 * float(nw.get('win_rate') or 0):.0f} "
              f"| ort R {nw.get('avg_r')} | net {nw.get('usd_sum')}$ "
              f"(brut {nw.get('gross_usd_sum')}$ · maliyet {nw.get('cost_usd_sum')}$) "
              f"| acilis {nw.get('signals_opened')} sinyal | PF {nw.get('profit_factor')}")
        print(f"atlanan: {skips} | hata: {len(out['errors'])} | sure: {out['duration']}s")
    return out


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _cfg = read_json(os.path.join(_root, "config.json"), {}) or {}
    _wl = read_json(os.path.join(_root, "watchlist.json"), []) or []
    _res = run_window(_cfg, _wl, _root)
    print("durum:", "BASARILI" if _res.get("ok") else "HATA")
    sys.exit(0 if _res.get("ok") else 1)
