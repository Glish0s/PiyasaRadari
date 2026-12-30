#!/usr/bin/env python3
"""Piyasa Radarı — 7/24 tarama döngüsü (tek çalışma)."""
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json, write_json, append_jsonl, fmt_num
from sources import load_market, load_context, fine_bars
from scoring import analyze, GRADE_ORDER, DEFAULT_WEIGHTS, exits_key
from indicators import atr
from state import (simulate_signal, update_performance, TERMINAL, STATUS_TEXT,
                    default_perf, counted_signal, seed_from_backtest,
                    recent_losses, loss_cooldown_left, day_lock_reason)
from notify import notify_new, notify_event, notify_failure, notify_breakout
import snapshot
import selftest
import paper
import postmortem
import verify
import shadow as shadow_mod
import ai as ai_mod
import ai_coach

VERSION = "1.0.0"


def creation_filter(res, cfg):
    """Kalite kapıları: geçmiş testte negatif çıkan kurguları eler (canlı ve backtest ortak).

    config: quality.skip_setups (liste) — bu kurgular yalnızca skip_setups_except_grade
    notu ve üzeriyse açılır (varsayılan: yalnızca A+)."""
    q = cfg.get("quality") or {}
    skip = q.get("skip_setups") or []
    if not skip:
        return True, None
    setup = (res.get("plan") or {}).get("setup") or res.get("setup")
    if setup not in skip:
        return True, None
    min_g = q.get("skip_setups_except_grade") or "A+"
    grade = res.get("grade")
    if GRADE_ORDER.get(min_g, 9) <= GRADE_ORDER.get(grade, 0):
        return True, None
    return False, f"zayıf kurgu ({setup}) — geçmiş testte negatif; yalnızca {min_g} ile açılır"


def fresh_filter(res, mk, cfg, now):
    """Geç kalmış sinyali eler: haber/karar verildiğinde hareket çoktan bitmişse açma.

    - Fiyat TP1'i zaten geçmişse (long'da fiyat ≥ TP1, short'ta ≤ TP1) → sinyal "kaçırılmış"
      olarak doğar; hiç gönderme. Limit girişte bu "limit dolmadan TP1 görüldü" demektir:
      motor böyle bir sinyali ilk barda MISSED sayar (giriş dolmadan TP1'e giden kurgu).
    - Limit giriş fiyattan quality.max_entry_atr'dan (varsayılan 1.0) daha uzaksa → giriş için
      büyük bir geri çekilme gerekiyor; sinyal geç kalmış.
    - 24 saat açık piyasada (kripto) son kapanmış H1 mumu quality.max_data_age_min'den
      (varsayılan 135 dk) eskiyse → veri bayat, sinyal gönderme.
    """
    q = cfg.get("quality") or {}
    max_atr = float(q.get("max_entry_atr", 1.0) or 1.0)
    p = res.get("plan") or {}
    d = int(res.get("dir") or 0)
    dec = int(res.get("decimals") or 2)
    if not mk or not d:
        return True, None
    px = mk.get("price")
    if px is None:
        px = mk.get("tv_price")
    if px is None:
        return True, None
    px = float(px)
    tps = p.get("tps") or []
    tp1 = None
    try:
        tp1 = float(tps[0]["price"]) if tps else None
    except Exception:  # noqa: BLE001
        tp1 = None
    if tp1 is not None and (px - tp1) * d >= 0:
        if p.get("entry_type") == "limit":
            return False, (f"geç kalmış: limit giriş dolmadan TP1 görüldü "
                           f"(fiyat {fmt_num(px, dec)} · TP1 {fmt_num(tp1, dec)})")
        return False, (f"geç kalmış: fiyat TP1'i zaten geçmiş "
                       f"(fiyat {fmt_num(px, dec)} · TP1 {fmt_num(tp1, dec)})")
    bars = mk.get("h1") or []
    atr_v = 0.0
    if bars:
        try:
            a_s = atr(bars, 14)
            for v in reversed(a_s):
                if v:
                    atr_v = float(v)
                    break
        except Exception:  # noqa: BLE001
            atr_v = 0.0
        if res.get("group") == "crypto":
            age = int(now) - int(bars[-1]["t"])
            max_age = int(float(q.get("max_data_age_min", 135) or 135) * 60)
            if age > max_age:
                return False, f"geç kalmış: veri bayat (son H1 mum {age // 60} dk önce)"
    entry = float(p.get("entry") or px)
    if atr_v > 0 and p.get("entry_type") == "limit":
        dist = abs(px - entry) / atr_v
        if dist > max_atr:
            return False, (f"geç kalmış: giriş {fmt_num(entry, dec)} fiyattan {dist:.2f} ATR uzakta "
                           f"(> {max_atr:.1f}) — geri çekilme çok uzak")
    return True, None


def build_signal(res, cfg, now):
    d = int(res["dir"])
    p = res["plan"]
    dec = int(res["decimals"])
    return {
        "id": f"{res['id']}-{'L' if d > 0 else 'S'}-{now}",
        "instrument": res["id"], "name": res["name"], "tv": res["tv"],
        "dir": d, "dir_label": "LONG" if d > 0 else "SHORT",
        "grade": res["grade"], "score": res["score"],
        "setup": p["setup"], "setup_label": p["setup_label"],
        "group": res.get("group"),
        "created_at": now,
        "expires_at": now + int(float(cfg.get("signal_valid_hours", 12)) * 3600),
        "entry": p["entry"], "entry_type": p["entry_type"], "entry_zone": p["entry_zone"],
        "market_entry": p["market_entry"],
        "sl": p["sl"], "invalid": p["invalid"], "risk": p["risk"],
        "tps": p["tps"], "portions": p.get("portions"), "rr2": p["rr2"], "rr3": p["rr3"],
        "exits_key": p.get("exits_key"),
        "trail_r": p.get("trail_r", 0.0), "trail_from": p.get("trail_from", 99),
        "be_at_r": p.get("be_at_r", 0.0), "be_lock_r": p.get("be_lock_r", 0.0),
        "lots": p["lots"], "risk_usd": p["risk_usd"], "point_value": p["point_value"],
        "pnl_div": p.get("pnl_div"),
        "decimals": dec,
        "invalidate_text": res["invalidate_text"],
        "scenarios": res["scenarios"], "advice": res["advice"], "reasons": res["reasons"],
        "factors": res["factors"], "factor_shares": res.get("factor_shares") or {},
        "status": "FILLED" if p["entry_type"] == "market" else "ACTIVE", "stage": 0,
        "filled": p["entry_type"] == "market",
        "filled_at": now if p["entry_type"] == "market" else None,
        "seq": "FILLED" if p["entry_type"] == "market" else None,
        "last_bar_t": now, "source": res.get("source"),
        "ma_r": 0.0, "mf_r": 0.0,
        "risk_pct": round(float(cfg.get("risk_percent") or 1.0), 3),
        "flow": res.get("flow"), "news_wait": res.get("news_wait"),
        "snap": None, "snap_url": None,
    }


def _replan(sig, cfg):
    """Aktif sinyali güncel çıkış ayarına hizala (eski ayarla açılmış sinyaller de düzelir).

    Çıkış ayarı (tp1/tp2/tp3 R + paylar) değişmediyse sinyale dokunulmaz: hedefler gerçek
    seviyeye oturtulmuş (nokta atışı) kalır, her taramada sabit R'ye sıfırlanmaz."""
    ex = cfg.get("exits") or {}
    d = int(sig.get("dir") or 0)
    entry = float(sig.get("entry") or 0)
    risk = float(sig.get("risk") or 0)
    tps = sig.get("tps") or []
    if not d or not entry or not risk or len(tps) < 3 or int(sig.get("stage") or 0) > 0:
        return
    key_now = exits_key(cfg)
    if str(sig.get("exits_key") or "") == key_now:
        return  # ayar aynı → seviyeye oturtulmuş hedefler korunur
    tp1_r = float(ex.get("tp1_r", 0.5) or 0.5)
    portions = ex.get("portions") or [0.30, 0.40, 0.30]
    dec = int(sig.get("decimals") or 2)
    tps[0]["price"] = round(entry + d * tp1_r * risk, dec)
    tps[0]["r"] = round(tp1_r, 2)
    tps[1]["price"] = round(entry + d * float(ex.get("tp2_r", 2.0)) * risk, dec)
    tps[2]["price"] = round(entry + d * float(ex.get("tp3_r", 3.2)) * risk, dec)
    for i_ in (1, 2):
        tps[i_]["r"] = round(((tps[i_]["price"] - entry) * d) / risk, 2)
    sig["rr2"] = tps[1]["r"]
    sig["rr3"] = tps[2]["r"]
    sig["tp1_r"] = tps[0]["r"]
    sig["exits_key"] = key_now
    for i_ in range(3):
        tps[i_]["portion"] = portions[i_]
    sig["portions"] = portions
    sig["be_at_r"] = float(ex.get("be_at_r", 0.0) or 0.0)
    sig["be_lock_r"] = float(ex.get("be_lock_r", 0.0) or 0.0)


def watch_row(r):
    bo = r.get("breakout") or {}
    return {
        "id": r["id"], "name": r["name"], "tv": r["tv"], "price": r["price"],
        "decimals": r["decimals"], "dir": r["dir"], "bias": r["bias"],
        "score": r["score"], "grade": r["grade"], "setup": r["setup_label"],
        "tf": r["tf_dirs"], "rsi": r["rsi_h4"], "adx": r["adx_h4"], "atr_pct": r["atr_pct"],
        "supports": r["key_levels"]["support"], "resistance": r["key_levels"]["resistance"],
        "needs": r["needs"][:3], "stale": r["stale"], "blackout": r["blackout"],
        "source": r.get("source"), "news_soon": r["news_soon"],
        "warnings": r["warnings"][:3], "threshold": r["threshold"],
        "news_wait": r.get("news_wait"), "flow": r.get("flow"),
        "breakout": {
            "score": int(round(float(bo.get("score") or 0))), "ready": bool(bo.get("ready")),
            "dir": int(bo.get("dir") or 0), "upper": bo.get("upper"), "lower": bo.get("lower"),
            "target_up": bo.get("target_up"), "target_down": bo.get("target_down"),
            "triggered": bool(bo.get("triggered")), "why": (bo.get("why") or [])[:3],
        },
        "plan_brief": {
            "entry": r["plan"]["entry"], "entry_type": r["plan"]["entry_type"],
            "sl": r["plan"]["sl"], "tp2": r["plan"]["tps"][1]["price"],
            "rr2": r["plan"]["rr2"],
        },
    }


def main():
    t0 = time.time()
    now = int(time.time())
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = read_json(os.path.join(root, "config.json"), {}) or {}
    watchlist = read_json(os.path.join(root, "watchlist.json"), []) or []
    perf_path = os.path.join(root, "state", "performance.json")
    sig_path = os.path.join(root, "state", "signals.json")
    diag_path = os.path.join(root, "state", "diagnostics.json")
    hist_path = os.path.join(root, "state", "history.jsonl")

    perf = read_json(perf_path, None) or default_perf(cfg)
    wl_by_id = {}
    for _wi0 in watchlist:
        _wid0 = _wi0.get("id") or _wi0.get("yahoo")
        if _wid0:
            wl_by_id[_wid0] = _wi0
    # enstrümanın görünen adı/sembolü watchlist'te değişince geçmiş sonuç kayıtlarındaki
    # ad ve grafik sembolü de tazelenir (id aynı kaldığı için istatistikler bozulmaz)
    for _h0 in perf.get("history") or []:
        if isinstance(_h0, dict):
            _wi0 = wl_by_id.get(_h0.get("instrument"))
            if _wi0:
                if _wi0.get("name_tr"):
                    _h0["name"] = _wi0["name_tr"]
                if _wi0.get("tv"):
                    _h0["tv"] = _wi0["tv"]
    # eski sürümden kalan state/performance.json alanlarını tamamla:
    # hiç kapanış olmadıysa öğrenme hiç çalışmadı → ağırlık/eşik config ve DEFAULT_WEIGHTS'tır
    st_n = int((perf.get("stats") or {}).get("n") or 0)
    if st_n == 0 and not (perf.get("log") or []):
        perf["weights"] = dict(DEFAULT_WEIGHTS)
        perf["thresholds"] = {"global": int(cfg.get("min_score_a_plus", 70)), "per_instrument": {}}
    else:
        wcur = perf.setdefault("weights", {})
        for k_, v_ in DEFAULT_WEIGHTS.items():
            wcur.setdefault(k_, v_)
        thcur = perf.setdefault("thresholds", {})
        thcur.setdefault("global", int(cfg.get("min_score_a_plus", 70)))
        thcur.setdefault("per_instrument", {})
    prev = read_json(sig_path, {}) or {}
    prev_active = prev.get("active_signals") or []
    diag = {"ok": True, "version": VERSION, "started": now, "errors": [], "warnings": [],
            "instruments": {}, "notifications": [], "duration": 0}
    # ilk açılış tohumu: az canlı kapanış varken geçmiş testin eğitim sonu ağırlık/eşikleri
    # başlangıç noktası olur (bir kez; sonra canlı sonuçlarla öğrenme devam eder)
    seeded_bt = False
    try:
        seeded_bt = seed_from_backtest(perf, root, cfg)
        if seeded_bt:
            diag["warnings"].append("geçmiş test tohumu: ağırlık ve eşikler geçmiş testten başlatıldı")
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("gecmis test tohumu: " + repr(e)[:140])
    sh = None
    shadow_summary = None
    try:
        sh = shadow_mod.load(root)
        shadow_summary = shadow_mod.summarize(sh)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("golge takip: " + repr(e)[:140])
    learn = postmortem.load_learning(root)
    st = selftest.run()
    if not st.get("ok"):
        # Duvar saati sınırı gibi geçici bir düşüşse tekrar dene (kalıcı bozuksa iki koşuda da düşer).
        # Selftest düşünce motor bir tarama "kısmen çalışıyor" görünüp hata bildirimi gönderiyordu.
        st = selftest.run()
    diag["selftest"] = {"ok": st.get("ok"), "checks": st.get("checks"), "errors": st.get("errors")}
    if not st.get("ok"):
        diag["errors"].append("selftest: " + "; ".join(st.get("errors") or [])[:3])

    ctx = load_context(now, diag)

    results = []
    markets = {}
    for inst in watchlist:
        iid = inst.get("id") or inst.get("yahoo")
        if not iid:
            continue
        try:
            mk = load_market(inst, now, diag, cfg)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{iid} veri: {str(e)[:180]}")
            diag["instruments"][iid] = {"ok": False, "error": str(e)[:220]}
            continue
        markets[iid] = mk
        inst2 = dict(inst)
        inst2["_price"] = mk["price"]
        try:
            res = analyze(inst2, {"D1": mk["d1"], "H4": mk["h4"], "H1": mk["h1"],
                                  "M30": mk.get("m30"), "M15": mk.get("m15")},
                          ctx, cfg, perf, now)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{iid} analiz: {repr(e)[:180]} | {traceback.format_exc().splitlines()[-1][:140]}")
            diag["instruments"][iid] = {"ok": False, "error": repr(e)[:220]}
            continue
        if not res:
            diag["instruments"][iid] = {"ok": False, "error": "analiz boş (yetersiz veri)"}
            continue
        if mk.get("degraded"):
            res["warnings"].append("Düşük çözünürlük: H1 verisi yok, günlük veriden analiz (A+ verilmez)")
            if res.get("grade") == "A+":
                res["grade"] = "A"
        res["source"] = mk["source"]
        results.append(res)
        diag["instruments"][iid] = {"ok": True, "source": mk["source"], "score": res["score"],
                                    "grade": res["grade"], "dir": res["dir"],
                                    "warnings": mk["log"]["warnings"]}

    # Veri kaynakları: enstrümanlar hangi kaynaktan geldi (panel üst satırı + tanı)
    src_counts = {}
    for _mk in markets.values():
        s_ = str(_mk.get("source") or "")
        if s_:
            src_counts[s_] = src_counts.get(s_, 0) + 1
    sources_out = dict(ctx.get("sources_out") or {})
    sources_out["tv"] = src_counts.get("tradingview", 0)
    sources_out["binance"] = src_counts.get("binance", 0)
    sources_out["market_yahoo"] = src_counts.get("yahoo", 0)
    sources_out["yahoo"] = bool(sources_out.get("yahoo")) or sources_out["market_yahoo"] > 0
    ctx["sources_out"] = sources_out
    diag["sources"] = sources_out

    # --- 1) aktif sinyalleri ilerlet ---
    active = []
    events_all = []
    insts = {}
    for _wi in watchlist:
        _wid = _wi.get("id") or _wi.get("yahoo")
        if _wid:
            insts[_wid] = _wi
    fine_cache = {}
    for sig in prev_active:
        _replan(sig, cfg)
        iid = sig.get("instrument")
        _wcur = insts.get(iid)
        if _wcur:
            if _wcur.get("name_tr"):
                sig["name"] = _wcur["name_tr"]
            if _wcur.get("tv"):
                sig["tv"] = _wcur["tv"]
        mk = markets.get(iid)
        if mk and mk.get("h1"):
            bars_ = mk["h1"]
            # eski sürümdeki sanal bar "now" damgalıydı ve içinde bulunduğu saatin gerçek H1
            # barını maskeliyordu (bar t=13:00 < last_bar_t=13:42 → hiç işlenmiyordu): düzelt.
            # Yalnız ESKİ durum için (ince akış kullanmayan): last_bar_t'yi saate hizala.
            lb_ = int(sig.get("last_bar_t") or 0)
            if (lb_ and lb_ % 3600 != 0 and lb_ != int(sig.get("created_at") or 0)
                    and not sig.get("fine_on")):
                sig["last_bar_t"] = (lb_ // 3600 - 2) * 3600
                sig["be_moved"] = False
                sig["best_px"] = sig.get("entry")
            # ince (15 dk) barlar: aynı taramada enstrüman başına bir kez çekilir; sinyal,
            # karar anından sonraki ilk 15 dk barından itibaren izlenir (geç TP/SL yok)
            fine = None
            if now - int(sig.get("created_at") or now) <= 2 * 86400:
                if iid not in fine_cache:
                    try:
                        off = float((mk.get("log") or {}).get("basis_offset") or 0.0)
                        fb = fine_bars(insts.get(iid) or {}, now, prefer=mk.get("source"),
                                       offset=off)
                    except Exception as e:  # noqa: BLE001
                        diag["errors"].append(f"{iid} ince veri: {repr(e)[:140]}")
                        fb = []
                    fine_cache[iid] = fb
                fine = fine_cache.get(iid) or None
            try:
                # 5 dk doğrulama (AÇIK sinyaller de): karar anından itibaren 15 dk yolu +
                # TradingView anlık fiyatıyla baştan ölçülür; dolum/TP1-3/SL, MFE/MAE ve en iyi
                # fiyat tazelenir, panelde eksik kalan seviye yakalanırsa sinyal güncellenir.
                # (ince barlar başlangıcı kapsamıyorsa eski artımlı ilerletme yapılır)
                prev_status = sig.get("status")
                ev = verify.replay_open(sig, bars_, mk["price"], now, fine,
                                        live=mk.get("tv_price"))
                # canlı fiyatla TP1 "bekle" demişti ama bar TP1'in gerisinde kapandı (kırılım
                # riski) → durum FULL'e döndü; olay listesi aynı olduğu için kapanış bildirimi
                # ayrıca üretilir (yoksa kullanıcı "beklemeye devam" mesajıyla kalırdı)
                if (not ev and prev_status and prev_status != sig.get("status")
                        and sig.get("status") in TERMINAL):
                    kfix = str(sig.get("status"))
                    if kfix == "FULL" and str(sig.get("tp1_exit") or "") == "close":
                        kfix = "TP1"  # kırılım kapanışı: "TP1 geldi — işlemi kapatın" bildirimi
                    ev = [(kfix, int(sig.get("closed_at") or now))]
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{sig.get('id')} sim: {repr(e)[:160]}")
                ev = []
            for kind, ts in ev:
                events_all.append((sig, kind, ts))
                s0_ = str(sig.get("seq") or "")
                if (s0_.split(">")[-1] if s0_ else "") != str(kind):
                    sig["seq"] = (s0_ + ">" if s0_ else "") + str(kind)
            if ev:
                # açık sinyalin paneli grafik doğrulamayla tazelendi (gecikmiş dolum/TP/SL yakalandı)
                k_txt = ">".join(k for k, _ in ev)
                diag.setdefault("fixes", []).append(
                    "%s açık sinyal grafikle tazelendi: %s" % (sig.get("id"), k_txt))
                print("acik sinyal tazelendi: %s %s" % (sig.get("id"), k_txt))
        if sig.get("status") in TERMINAL:
            # sonuç grafiği: kapanan sinyalin yolu (giriş/SL/TP1-3 işaretli) — doğrulama için
            try:
                if (bool(cfg.get("snapshots", True)) and not sig.get("result_snap_url")
                        and mk and mk.get("h1")):
                    sb_s = (cfg.get("snap_base")
                            or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/").rstrip("/") + "/"
                    rel_s = f"state/snaps/{sig['id']}-sonuc.png"
                    if snapshot.render_signal(sig, mk["h1"], os.path.join(root, rel_s),
                                              since=int(sig.get("created_at") or 0) or None,
                                              until=int(sig.get("closed_at") or 0) or None):
                        sig["result_snap"] = rel_s
                        sig["result_snap_url"] = sb_s + rel_s
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{sig.get('id')} sonuc gorsel: {repr(e)[:140]}")
            if counted_signal(sig):
                try:
                    update_performance(perf, sig, cfg, shadow_stats=shadow_summary)
                except Exception as e:  # noqa: BLE001
                    diag["errors"].append(f"{sig.get('id')} perf: {repr(e)[:160]}")
                append_jsonl(hist_path, sig)
            elif sig.get("status") in ("INVALID", "MISSED"):
                append_jsonl(hist_path, sig)
        else:
            # canlı kontrol grafiği (her taramada tazelenir): yalnız işlemin açılışından
            # itibaren çizilir — sinyalden önceki fitiller SL çizgisini kesip "stop oldu"
            # gibi görünmesin; açılış anı dikey çizgiyle işaretlenir.
            try:
                if bool(cfg.get("snapshots", True)) and mk and mk.get("h1"):
                    sb_k = (cfg.get("snap_base")
                            or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/").rstrip("/") + "/"
                    rel_k = f"state/snaps/{sig['id']}-kontrol.png"
                    since_k = int(sig.get("filled_at") or sig.get("created_at") or 0) or None
                    if snapshot.render_signal(sig, mk["h1"], os.path.join(root, rel_k), since=since_k):
                        sig["control_snap"] = rel_k
                        sig["control_snap_url"] = sb_k + rel_k
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{sig.get('id')} kontrol gorsel: {repr(e)[:120]}")
            active.append(sig)

    # --- 1.2) sonuç doğrulama grafiği (geriye dönük): grafiği olmayan kapanmış sinyaller ---
    try:
        if bool(cfg.get("snapshots", True)):
            sb_h = (cfg.get("snap_base")
                    or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/").rstrip("/") + "/"
            ex_ = cfg.get("exits") or {}
            for h_ in (perf.get("history") or [])[-15:]:
                if not isinstance(h_, dict) or h_.get("result_snap_url"):
                    continue
                mk_ = markets.get(h_.get("instrument"))
                if not mk_ or not mk_.get("h1"):
                    continue
                bars_h = mk_["h1"]
                c_at = int(h_.get("created_at") or 0)
                cl_at = int(h_.get("closed_at") or 0)
                if not c_at or not cl_at:
                    continue
                # barlar işlem penceresini kapsamalı ve kapanış son ~110 H1 barı içinde olmalı
                # (render_signal son 120 barı çizer)
                if bars_h[0]["t"] > c_at or bars_h[-1]["t"] + 3600 < cl_at:
                    continue
                if bars_h[-1]["t"] - cl_at > 110 * 3600:
                    continue
                dir_ = int(h_.get("dir") or 1)
                ent_ = float(h_.get("entry") or 0)
                sl_ = float(h_.get("sl") or 0)
                rk_ = abs(ent_ - sl_)
                tps_ = h_.get("tps")
                ok_tps = (isinstance(tps_, list) and len(tps_) >= 3
                          and isinstance(tps_[0], dict) and tps_[0].get("price"))
                if not ok_tps:
                    # eski kayıtta TP yok: giriş/SL ve çıkış ayarından türet (yaklaşık)
                    tps_ = [
                        {"label": "TP1", "price": round(ent_ + dir_ * rk_ * float(ex_.get("tp1_r", 0.5) or 0.5), 6)},
                        {"label": "TP2", "price": round(ent_ + dir_ * rk_ * float(ex_.get("tp2_r", 2.0) or 2.0), 6)},
                        {"label": "TP3", "price": round(ent_ + dir_ * rk_ * float(ex_.get("tp3_r", 3.2) or 3.2), 6)},
                    ]
                sig_draw = {"id": h_.get("id"), "dir": dir_, "entry": ent_, "sl": sl_, "tps": tps_}
                rel_h = f"state/snaps/{h_.get('id')}-sonuc.png"
                if snapshot.render_signal(sig_draw, bars_h, os.path.join(root, rel_h),
                                          since=c_at, until=cl_at):
                    h_["result_snap"] = rel_h
                    h_["result_snap_url"] = sb_h + rel_h
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("sonuc gorsel geriye: " + repr(e)[:140])

    # --- 1.3) grafik doğrulama (5 dk): kapanmış sinyalleri 15 dk yoluyla yeniden ölç/düzelt ---
    try:
        n_fix = verify.verify_closed(root, cfg, watchlist, markets, perf, now, diag)
        if n_fix:
            print("grafik dogrulama: %d sonuc duzeltildi" % n_fix)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("grafik dogrulama: " + repr(e)[:140])

    # --- 1.5) kayıp otopsisi: her STOP için internet araştırmalı rapor + kural ---
    # (yeni sinyallerden ÖNCE çalışır ki o kayıptan doğan koruma aynı taramada geçerli olsun)
    loss_sigs = []
    seen_loss = set()
    for _s, _k, _t in events_all:
        if _k != "SL" or _s.get("status") != "SL":
            continue
        if _s.get("id") in seen_loss:
            continue
        seen_loss.add(_s.get("id"))
        loss_sigs.append(_s)
    pm_store = {}
    try:
        pm_res = postmortem.process(root, cfg, watchlist, loss_sigs, markets, now, diag)
        pm_store = pm_res.get("store") or {}
        learn = pm_res.get("learn") or learn
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("kayip raporu: " + repr(e)[:160])

    # --- 1.9) yerel yapay zekâ modeli: yeni kapanış varsa geçmişin tamamından yeniden eğit ---
    ai_model = None
    try:
        ai_model = ai_mod.maybe_retrain(root, cfg, now)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("ai model: " + repr(e)[:140])

    # --- 2) yeni sinyaller ---
    min_grade = cfg.get("notify_min_grade", "A")
    min_ord = GRADE_ORDER.get(min_grade, 3)
    active_keys = {(s.get("instrument"), s.get("dir")) for s in active}
    active_insts = {s.get("instrument") for s in active if s.get("instrument")}
    active_groups = {(s.get("group"), s.get("dir")) for s in active if s.get("group")}
    # stopla −1R kaybedilen enstrüman + yöne hemen tekrar girmeyi önleyen kısa bekleme
    losses = recent_losses(perf.get("history"))
    # günlük enstrüman kilidi: 2 stop ya da tek işlemde yüksek $ kayıp → o gün (TR) kilitli
    day_locks = {}
    for _r in results:
        _lw = day_lock_reason(perf.get("history"), _r["id"], now, cfg)
        if _lw:
            day_locks[_r["id"]] = _lw
    created = []
    max_active = int(cfg.get("max_active_signals", 6) or 6)
    max_pr = float(cfg.get("max_portfolio_risk", 3.0) or 3.0)
    base_rp = float(cfg.get("risk_percent", 1.0) or 1.0)
    analysis_only = {str(x) for x in (cfg.get("analysis_only") or [])}
    snap_base = (cfg.get("snap_base")
                 or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/")
    if not snap_base.endswith("/"):
        snap_base += "/"
    snap_on = bool(cfg.get("snapshots", True))
    for res in sorted(results, key=lambda x: -x["score"]):
        if GRADE_ORDER.get(res["grade"], 0) < min_ord:
            continue
        if res.get("stale") or res.get("blackout") or res.get("confirm") == "wait":
            continue
        # yalnız analiz enstrümanları (ör. DXY): tarayıcıda görünür, bağlam için analiz edilir,
        # ama işlem sinyali açılmaz
        if res["id"] in analysis_only:
            diag.setdefault("skipped", []).append(f"{res['id']}: sadece analiz — işlem açılmaz")
            continue
        key = (res["id"], res["dir"])
        if key in active_keys:
            continue
        # açık işlem/sinyal varken aynı enstrümanda yeni sinyal açılmaz (yön fark etmez):
        # pozisyon TP veya stop olmadan başka seviyeden "işlem aç" bildirimi gitmesin
        if res["id"] in active_insts:
            diag.setdefault("skipped", []).append(
                f"{res['id']}: açık işlem var (TP/SL bekleniyor) — aynı enstrümanda yeni sinyal açılmaz")
            continue
        if res["id"] in day_locks:
            diag.setdefault("skipped", []).append(f"{res['id']}: {day_locks[res['id']]}")
            continue
        left_loss = loss_cooldown_left(losses, res["id"], int(res["dir"]), now, cfg)
        if left_loss > 0:
            diag.setdefault("skipped", []).append(
                f"{res['id']}: aynı yönde son işlem stopla kapandı — "
                f"{left_loss / 3600.0:.1f} saat bekleme")
            continue
        ok_q, why_q = creation_filter(res, cfg)
        if not ok_q:
            diag.setdefault("skipped", []).append(f"{res['id']}: {why_q}")
            continue
        ok_l, why_l = postmortem.guard_check(learn, res, now)
        if not ok_l:
            diag.setdefault("skipped", []).append(f"{res['id']}: {why_l}")
            continue
        ok_f, why_f = fresh_filter(res, markets.get(res["id"]), cfg, now)
        if not ok_f:
            diag.setdefault("skipped", []).append(f"{res['id']}: {why_f}")
            continue
        gkey = (res.get("group"), res["dir"])
        if res.get("group") in ("metal", "index", "fx") and gkey in active_groups:
            diag.setdefault("skipped", []).append(f"{res['id']}: aynı gruptan aktif sinyal var (korelasyon)")
            continue
        if len(active) + len(created) >= max_active:
            diag.setdefault("skipped", []).append(f"{res['id']}: maksimum aktif sinyal ({max_active})")
            continue
        # portföy risk kalkanı: toplam açık risk sınırı aşılmasın, lot gerekirse küçültülsün
        total_risk = sum(float(s.get("risk_pct") or base_rp) for s in active)
        remaining = max(0.0, max_pr - total_risk)
        if remaining < 0.25 * base_rp:
            diag.setdefault("skipped", []).append(
                f"{res['id']}: portföy risk limiti dolu (%{total_risk:.1f}/%{max_pr:.1f}) — izleme")
            continue
        # yerel AI modeli: kazanma olasılığı — çok düşükse sinyal açılmaz, hepsinde kartta görünür
        ai_prob = None
        if ai_model and ai_model.get("ready") and (cfg.get("ai") or {}).get("enabled", True):
            try:
                ai_prob = ai_mod.predict(ai_model, res)
            except Exception:  # noqa: BLE001
                ai_prob = None
            if ai_prob is not None:
                min_p = float((cfg.get("ai") or {}).get("min_prob", 0.35) or 0.0)
                if min_p > 0 and ai_prob < min_p:
                    diag.setdefault("skipped", []).append(
                        f"{res['id']}: AI olasılığı düşük (%{ai_prob * 100:.0f} < %{min_p * 100:.0f})")
                    continue
        sig = build_signal(res, cfg, now)
        sig["ai_prob"] = round(ai_prob, 3) if ai_prob is not None else None
        if remaining < base_rp:
            scale = remaining / base_rp
            sig["lots"] = max(0.01, int(float(sig["lots"]) * scale * 100) / 100.0)
            sig["risk_usd"] = round(float(sig["risk_usd"]) * scale, 2)
            sig["risk_pct"] = round(remaining, 3)
            sig["advice"].insert(0, f"Portföy risk kalkanı: kalan risk %{remaining:.1f} olduğu için lot %{scale * 100:.0f} küçültüldü")
        else:
            sig["risk_pct"] = round(base_rp, 3)
        # sinyal anı grafiği (snapshot) — son 120 H1 mumu, giriş/SL/TP işaretli
        if snap_on and res["grade"] in ("A+", "A"):
            try:
                mk_i = markets.get(res["id"]) or {}
                rel = f"state/snaps/{sig['id']}.png"
                if mk_i.get("h1") and snapshot.render_signal(sig, mk_i["h1"], os.path.join(root, rel)):
                    sig["snap"] = rel
                    sig["snap_url"] = snap_base + rel
                # kartta görünen canlı grafik: işlem açılışından itibaren (hemen hazır olsun)
                rel_k = f"state/snaps/{sig['id']}-kontrol.png"
                since_i = int(sig.get("filled_at") or sig.get("created_at") or 0) or None
                if mk_i.get("h1") and snapshot.render_signal(sig, mk_i["h1"], os.path.join(root, rel_k),
                                                             since=since_i):
                    sig["control_snap"] = rel_k
                    sig["control_snap_url"] = snap_base + rel_k
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{sig['id']} gorsel: {repr(e)[:120]}")
        created.append(sig)
        active.append(sig)
        active_keys.add(key)
        active_insts.add(res["id"])
        active_groups.add(gkey)
        perf.setdefault("counts", {})
        perf["counts"]["signals_total"] = int(perf["counts"].get("signals_total", 0)) + 1
        try:
            notify_new(sig, cfg, diag)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{sig['id']} bildirim: {repr(e)[:160]}")

    # --- 2.5) gölge takip: sinyale dönüşmeyen adayları sanal izle (bildirim yok) ---
    if sh is not None:
        try:
            # gerçek sinyal açılan enstrümandaki gölge sessizce düşer (çift sayım olmasın)
            shadow_mod.drop(sh, active_insts)

            def _shadow_fine(iid_):
                mk_ = markets.get(iid_) or {}
                if iid_ not in fine_cache:
                    try:
                        off_ = float((mk_.get("log") or {}).get("basis_offset") or 0.0)
                        fine_cache[iid_] = fine_bars(insts.get(iid_) or {}, now,
                                                     prefer=mk_.get("source"), offset=off_)
                    except Exception as e:  # noqa: BLE001
                        diag["errors"].append(f"{iid_} golge ince veri: {repr(e)[:120]}")
                        fine_cache[iid_] = []
                return fine_cache[iid_] or None

            shadow_mod.advance(sh, markets, _shadow_fine, now)
            for res in sorted(results, key=lambda x: -x["score"]):
                if GRADE_ORDER.get(res["grade"], 0) < min_ord:
                    continue
                if res.get("stale") or res.get("blackout") or res.get("confirm") == "wait":
                    continue
                if res["id"] in analysis_only or res["id"] in active_insts:
                    continue
                ok_f, _ = fresh_filter(res, markets.get(res["id"]), cfg, now)
                if not ok_f:
                    continue
                if not shadow_mod.can_add(sh, res["id"], int(res["dir"]),
                                          (res.get("plan") or {}).get("setup"), now):
                    continue
                shadow_mod.add(sh, res, cfg, now)
            shadow_mod.save(root, sh)
            shadow_summary = shadow_mod.summarize(sh)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append("golge takip: " + repr(e)[:140])

    # --- 2.6) kırılım nöbetçisi: sıkışan enstrümanları önceden bildir (işlem değil) ---
    bo_out = []
    try:
        for _r in sorted(results,
                         key=lambda x: -(float((x.get("breakout") or {}).get("score") or 0))):
            _b = _r.get("breakout") or {}
            if not _b.get("ready") or _r.get("stale") or _r.get("blackout"):
                continue
            if _r["id"] in analysis_only:
                continue
            _d = int(_b.get("dir") or 0)
            bo_out.append({
                "id": _r["id"], "name": _r["name"], "tv": _r["tv"],
                "price": _r["price"], "decimals": _r.get("decimals", 2),
                "score": int(_b.get("score") or 0), "dir": _d,
                "bias": "AL" if _d > 0 else ("SAT" if _d < 0 else "İKİ YÖN"),
                "upper": _b.get("upper"), "lower": _b.get("lower"),
                "target_up": _b.get("target_up"), "target_down": _b.get("target_down"),
                "triggered": bool(_b.get("triggered")),
                "break_dir": int(_b.get("break_dir") or 0),
                "why": (_b.get("why") or [])[:4],
            })
        _al_path = os.path.join(root, "state", "breakout_alerts.json")
        _al = read_json(_al_path, {}) or {}
        _day_key = time.strftime("%Y-%m-%d", time.gmtime(now + 3 * 3600))
        if _al.get("day") != _day_key:
            _al = {"day": _day_key, "sent": {}}
        _sent = _al.setdefault("sent", {})
        _changed_al = False
        for _b in bo_out:
            if not _b["dir"] or _b.get("triggered"):
                continue  # kırılım zaten tetiklendiyse sinyal haberi gelir
            _k = f"{_b['id']}:{_b['dir']}"
            if _k in _sent:
                continue
            try:
                notify_breakout(_b, cfg, diag)
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{_b['id']} kirilim bildirimi: {repr(e)[:120]}")
            _sent[_k] = int(now)
            _changed_al = True
        if _changed_al:
            write_json(_al_path, _al)
    except Exception as e:  # noqa: BLE001
        diag["errors"].append("kirilim nobetcisi: " + repr(e)[:140])

    # --- 3) kapanış bildirimleri ---
    for sig, kind, ts in events_all:
        if kind not in ("FILLED", "TP1", "TP2", "TP3", "FULL", "SL", "EXPIRED", "MISSED", "INVALID"):
            continue
        if kind == "FILLED" and str(sig.get("entry_type") or "") == "market":
            continue  # piyasa girişi: yeni sinyal bildirimi girişin anında dolduğunu söyler
        try:
            notify_event(sig, kind, cfg, diag)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{sig.get('id')} olay bildirimi: {repr(e)[:160]}")

    # --- 3.5) kâğıt hesap (5000$ · 0.01 lot): olaylar canlı sinyalden birebir ---
    pp_path = os.path.join(root, "state", "paper.json")
    paper_out = None
    if (cfg.get("paper") or {}).get("enabled"):
        try:
            pp = read_json(pp_path, None) or paper.default(cfg)
            live_map = {}
            for _s in active:
                live_map[_s["id"]] = _s
            for _s, _k, _t in events_all:
                live_map[_s["id"]] = _s
            for _s in created:
                live_map[_s["id"]] = _s
            paper.sync(pp, cfg, live_map, markets, now, diag)
            for _t in (pp.get("open") or []) + (pp.get("trades") or []):
                _wi = insts.get(_t.get("instrument"))
                if _wi:
                    if _wi.get("name_tr"):
                        _t["name"] = _wi["name_tr"]
                    if _wi.get("tv"):
                        _t["tv"] = _wi["tv"]
            write_json(pp_path, pp)
            paper_out = pp
        except Exception as e:  # noqa: BLE001
            diag["errors"].append("kagit hesap: " + repr(e)[:160])

    # --- 4) çıktılar ---
    watch_rows = [watch_row(r) for r in results]
    watch_rows.sort(key=lambda x: -x["score"])
    news_out = [e for e in ctx.get("news") or [] if e["impact"] == "high" and e["t"] <= now + 86400][:12]
    open_risk = round(sum(float(s.get("risk_pct") or base_rp) for s in active), 2)
    try:
        ai_coach.maybe_run(root, cfg, now)  # günlük not: yerel koç ücretsiz; dil modeli varsa o
    except Exception as e:  # noqa: BLE001
        diag.setdefault("warnings", []).append("ai koc: " + repr(e)[:100])
    _coach = read_json(os.path.join(root, "state", "ai_coach.json"), None)
    if isinstance(_coach, dict) and _coach.get("ok"):
        _coach_out = {"t": int(_coach.get("updated") or 0),
                      "text": str(_coach.get("text") or "")[:1600],
                      "model": _coach.get("model"), "source": _coach.get("source")}
    else:
        _coach_out = None
    pm_out = []
    for _r0 in (pm_store.get("reports") or []):
        if str(_r0.get("phase") or "") == "corrected":
            continue
        _t0 = postmortem.trim(_r0)
        _wi0 = insts.get(_t0.get("instrument"))
        if _wi0 and _wi0.get("name_tr"):
            _t0["name"] = _wi0["name_tr"]
        pm_out.append(_t0)
    signals_out = {
        "updated": now, "version": VERSION,
        "engine": "ok" if not diag["errors"] else "degraded",
        "market_regime": ctx.get("regime_out"),
        "active_signals": sorted(active, key=lambda s: -float(s.get("score") or 0)),
        "watch": watch_rows,
        "news": news_out,
        "sources": ctx.get("sources_out"),
        "account": cfg.get("account_size"), "risk_percent": cfg.get("risk_percent"),
        "portfolio": {"open_risk": open_risk, "limit": max_pr, "risk_percent": base_rp},
        "shadow": shadow_summary,
        "breakouts": bo_out,
        "ai": ai_mod.summary(ai_model),
        "ai_coach": _coach_out,
        "ntfy": {"server": cfg.get("ntfy_server"), "topic": cfg.get("ntfy_topic")},
        "config": {"max_active_signals": max_active, "notify_min_grade": min_grade,
                   "signal_valid_hours": cfg.get("signal_valid_hours", 12)},
        "disclaimer": "Yatırım tavsiyesi değildir; sistem kural bazlı olasılık analizi üretir.",
        "status_text": STATUS_TEXT,
        "postmortems": pm_out[:5],
        "learning": {"guards": postmortem.active_guards(learn, now)[:8],
                     "by_cause": learn.get("by_cause") or {},
                     "losses": int(learn.get("losses") or 0)},
    }
    write_json(sig_path, signals_out)
    perf["updated"] = now
    write_json(perf_path, perf)
    diag["finished"] = int(time.time())
    diag["duration"] = round(time.time() - t0, 1)
    diag["signals"] = {"active": len(active), "created": len(created), "events": len(events_all)}
    ok_selftest = bool(diag["selftest"].get("ok"))
    ok_data = len(results) >= max(1, int(len(watchlist) * 0.6))
    diag["ok"] = ok_selftest and ok_data
    if not diag["ok"] or len(diag["errors"]) >= 3:
        try:
            notify_failure(cfg, diag)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append("hata bildirimi: " + repr(e)[:120])
    write_json(diag_path, diag)

    print(f"== Piyasa Radari {VERSION} ==")
    print(f"taranan {len(results)}/{len(watchlist)} | aktif {len(active)} | yeni {len(created)} | "
          f"olay {len(events_all)} | portfoy risk %{open_risk}/{max_pr} | sure {diag['duration']}s")
    if paper_out:
        _pa = paper_out.get("account") or {}
        print(f"kagit hesap: bakiye {_pa.get('balance')}$ | ozkaynak {_pa.get('equity')}$ | "
              f"acik {_pa.get('open_count')} | islem {len(paper_out.get('trades') or [])}")
    for r in results:
        side = "AL" if r["dir"] > 0 else "SAT"
        print(f"{r['id']:<7} {r['grade']:<2} skor {r['score']:>5.1f} {side:<3} {r['plan']['setup']:<9} "
              f"giris {fmt_num(r['plan']['entry'], r['decimals'])} SL {fmt_num(r['plan']['sl'], r['decimals'])} "
              f"RR {r['plan']['rr2']:.2f} kaynak {r.get('source')}")
    for e in diag["errors"][:10]:
        print("HATA:", e)
    for w in (diag.get("warnings") or [])[:10]:
        print("NOT:", w)
    print("durum:", "BASARILI" if diag["ok"] else "KISMEN BASARILI / HATALI")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
