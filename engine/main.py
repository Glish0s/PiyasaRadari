#!/usr/bin/env python3
"""Piyasa Radarı — 7/24 tarama döngüsü (tek çalışma)."""
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json, write_json, append_jsonl, fmt_num
from sources import load_market, load_context
from scoring import analyze, GRADE_ORDER
from state import (simulate_signal, update_performance, TERMINAL, STATUS_TEXT,
                    default_perf, counted_signal)
from notify import notify_new, notify_event
import selftest

VERSION = "1.0.0"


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
        "tps": p["tps"], "rr2": p["rr2"], "rr3": p["rr3"],
        "lots": p["lots"], "risk_usd": p["risk_usd"], "point_value": p["point_value"],
        "decimals": dec,
        "invalidate_text": res["invalidate_text"],
        "scenarios": res["scenarios"], "advice": res["advice"], "reasons": res["reasons"],
        "factors": res["factors"], "factor_shares": res["factor_shares"],
        "status": "ACTIVE", "stage": 0,
        "filled": p["entry_type"] == "market",
        "filled_at": now if p["entry_type"] == "market" else None,
        "last_bar_t": now, "source": res.get("source"),
        "ma_r": 0.0, "mf_r": 0.0,
    }


def watch_row(r):
    return {
        "id": r["id"], "name": r["name"], "tv": r["tv"], "price": r["price"],
        "decimals": r["decimals"], "dir": r["dir"], "bias": r["bias"],
        "score": r["score"], "grade": r["grade"], "setup": r["setup_label"],
        "tf": r["tf_dirs"], "rsi": r["rsi_h4"], "adx": r["adx_h4"], "atr_pct": r["atr_pct"],
        "supports": r["key_levels"]["support"], "resistance": r["key_levels"]["resistance"],
        "needs": r["needs"][:3], "stale": r["stale"], "blackout": r["blackout"],
        "source": r.get("source"), "news_soon": r["news_soon"],
        "warnings": r["warnings"][:3], "threshold": r["threshold"],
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
    prev = read_json(sig_path, {}) or {}
    prev_active = prev.get("active_signals") or []
    diag = {"ok": True, "version": VERSION, "started": now, "errors": [],
            "instruments": {}, "notifications": [], "duration": 0}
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
            res = analyze(inst2, {"D1": mk["d1"], "H4": mk["h4"], "H1": mk["h1"]}, ctx, cfg, perf, now)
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

    # --- 1) aktif sinyalleri ilerlet ---
    active = []
    events_all = []
    for sig in prev_active:
        iid = sig.get("instrument")
        mk = markets.get(iid)
        if mk and mk.get("h1"):
            try:
                ev = simulate_signal(sig, mk["h1"], mk["price"], now)
            except Exception as e:  # noqa: BLE001
                diag["errors"].append(f"{sig.get('id')} sim: {repr(e)[:160]}")
                ev = []
            for kind, ts in ev:
                events_all.append((sig, kind, ts))
        if sig.get("status") in TERMINAL:
            if counted_signal(sig):
                try:
                    update_performance(perf, sig, cfg)
                except Exception as e:  # noqa: BLE001
                    diag["errors"].append(f"{sig.get('id')} perf: {repr(e)[:160]}")
                append_jsonl(hist_path, sig)
            elif sig.get("status") in ("INVALID", "MISSED"):
                append_jsonl(hist_path, sig)
        else:
            active.append(sig)

    # --- 2) yeni sinyaller ---
    min_grade = cfg.get("notify_min_grade", "A+")
    min_ord = GRADE_ORDER.get(min_grade, 4)
    active_keys = {(s.get("instrument"), s.get("dir")) for s in active}
    active_groups = {(s.get("group"), s.get("dir")) for s in active if s.get("group")}
    created = []
    max_active = int(cfg.get("max_active_signals", 6) or 6)
    for res in sorted(results, key=lambda x: -x["score"]):
        if GRADE_ORDER.get(res["grade"], 0) < min_ord:
            continue
        if res.get("stale") or res.get("blackout"):
            continue
        key = (res["id"], res["dir"])
        if key in active_keys:
            continue
        gkey = (res.get("group"), res["dir"])
        if res.get("group") in ("metal", "index", "fx") and gkey in active_groups:
            diag.setdefault("skipped", []).append(f"{res['id']}: aynı gruptan aktif sinyal var (korelasyon)")
            continue
        if len(active) + len(created) >= max_active:
            diag.setdefault("skipped", []).append(f"{res['id']}: maksimum aktif sinyal ({max_active})")
            continue
        sig = build_signal(res, cfg, now)
        created.append(sig)
        active.append(sig)
        active_keys.add(key)
        active_groups.add(gkey)
        perf.setdefault("counts", {})
        perf["counts"]["signals_total"] = int(perf["counts"].get("signals_total", 0)) + 1
        try:
            notify_new(sig, cfg, diag)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{sig['id']} bildirim: {repr(e)[:160]}")

    # --- 3) kapanış bildirimleri ---
    for sig, kind, ts in events_all:
        if kind not in ("FILLED", "TP1", "TP2", "TP3", "SL", "EXPIRED", "MISSED", "INVALID"):
            continue
        try:
            notify_event(sig, kind, cfg, diag)
        except Exception as e:  # noqa: BLE001
            diag["errors"].append(f"{sig.get('id')} olay bildirimi: {repr(e)[:160]}")

    # --- 4) çıktılar ---
    watch_rows = [watch_row(r) for r in results]
    watch_rows.sort(key=lambda x: -x["score"])
    news_out = [e for e in ctx.get("news") or [] if e["impact"] == "high" and e["t"] <= now + 86400][:12]
    signals_out = {
        "updated": now, "version": VERSION,
        "engine": "ok" if not diag["errors"] else "degraded",
        "market_regime": ctx.get("regime_out"),
        "active_signals": sorted(active, key=lambda s: -float(s.get("score") or 0)),
        "watch": watch_rows,
        "news": news_out,
        "sources": ctx.get("sources_out"),
        "account": cfg.get("account_size"), "risk_percent": cfg.get("risk_percent"),
        "ntfy": {"server": cfg.get("ntfy_server"), "topic": cfg.get("ntfy_topic")},
        "config": {"max_active_signals": max_active, "notify_min_grade": min_grade,
                   "signal_valid_hours": cfg.get("signal_valid_hours", 12)},
        "disclaimer": "Yatırım tavsiyesi değildir; sistem kural bazlı olasılık analizi üretir.",
        "status_text": STATUS_TEXT,
    }
    write_json(sig_path, signals_out)
    perf["updated"] = now
    write_json(perf_path, perf)
    diag["finished"] = int(time.time())
    diag["duration"] = round(time.time() - t0, 1)
    diag["signals"] = {"active": len(active), "created": len(created), "events": len(events_all)}
    diag["ok"] = bool(diag["selftest"].get("ok")) and len(results) >= max(1, len(watchlist) // 2)
    if diag["errors"]:
        diag["ok"] = diag["ok"] and len(results) >= max(1, len(watchlist) * 3 // 4)
    write_json(diag_path, diag)

    print(f"== Piyasa Radari {VERSION} ==")
    print(f"taranan {len(results)}/{len(watchlist)} | aktif {len(active)} | yeni {len(created)} | "
          f"olay {len(events_all)} | sure {diag['duration']}s")
    for r in results:
        side = "AL" if r["dir"] > 0 else "SAT"
        print(f"{r['id']:<7} {r['grade']:<2} skor {r['score']:>5.1f} {side:<3} {r['plan']['setup']:<9} "
              f"giris {fmt_num(r['plan']['entry'], r['decimals'])} SL {fmt_num(r['plan']['sl'], r['decimals'])} "
              f"RR {r['plan']['rr2']:.2f} kaynak {r.get('source')}")
    for e in diag["errors"][:10]:
        print("HATA:", e)
    print("durum:", "BASARILI" if diag["ok"] else "KISMEN BASARILI / HATALI")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
