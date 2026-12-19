"""Motor kendi kendini test eder (ağ olmadan, sentetik veriyle)."""
import math
import os
import random
import tempfile
import time

from indicators import ema, rsi, atr, adx, stoch, bollinger, macd
from scoring import analyze, DEFAULT_WEIGHTS, post_news_state
from structure import swings, swing_bias, impulse_leg, fib_price, cluster_levels, nearest_levels
import orderflow
from snapshot import render_signal


def synth(n=700, start=100.0, seed=7, trend=0.002):
    random.seed(seed)
    bars = []
    px = start
    now = int(time.time())
    for i in range(n):
        drift = trend * math.sin(i / 40.0)
        px = max(1e-6, px * (1 + drift + random.uniform(-0.004, 0.004)))
        hi = px * (1 + random.uniform(0.0005, 0.003))
        lo = px * (1 - random.uniform(0.0005, 0.003))
        bars.append({"t": now - (n - i) * 3600, "o": px * (1 + random.uniform(-0.001, 0.001)),
                     "h": hi, "l": lo, "c": px, "v": random.uniform(100, 1000)})
    return bars


def _h4_from_h1(h1):
    out = []
    cur = None
    for b in h1:
        k = (b["t"] // 14400) * 14400
        if cur is None or cur["t"] != k:
            if cur:
                out.append(cur)
            cur = {"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]}
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
            cur["v"] += b["v"]
    if cur:
        out.append(cur)
    return out


def run():
    checks = []
    errors = []

    def chk(name, cond, extra=""):
        checks.append({"name": name, "ok": bool(cond), "extra": str(extra)[:120]})
        if not cond:
            errors.append(name + " " + str(extra)[:120])

    try:
        bars = synth(700)
        cs = [b["c"] for b in bars]
        e = ema(cs, 20)
        chk("ema uzunluk", len(e) == len(cs))
        r = rsi(cs, 14)
        rv = [x for x in r if x is not None]
        chk("rsi aralik", bool(rv) and min(rv) >= 0 and max(rv) <= 100)
        a = atr(bars, 14)
        av = [x for x in a if x is not None]
        chk("atr pozitif", bool(av) and min(av) > 0)
        ax = adx(bars, 14)
        axv = [x for x in ax if x is not None]
        chk("adx aralik", bool(axv) and min(axv) >= 0 and max(axv) <= 100, len(axv))
        k, d = stoch(bars, 14, 3)
        chk("stoch uretildi", len(k) == len(bars))
        mid, up, lo = bollinger(cs, 20, 2.0)
        i = len(cs) - 1
        chk("bollinger sirali", mid[i] is not None and up[i] >= mid[i] >= lo[i])
        m = macd(cs)
        chk("macd uzunluk", len(m[0]) == len(cs) and len(m[2]) == len(cs))
        hi_p, lo_p = swings(bars, 3, 3)
        chk("swing bulundu", len(hi_p) >= 2 and len(lo_p) >= 2, f"{len(hi_p)}/{len(lo_p)}")
        bias, label = swing_bias(hi_p, lo_p)
        chk("swing bias gecerli", bias in (-1, 0, 1), label)
        leg = impulse_leg(bars, 1) or impulse_leg(bars, -1)
        chk("impuls bacagi", leg is not None and fib_price(leg, 0.5) is not None)
        lv = cluster_levels([(b["h"], 1.0) for b in bars[-50:]], 0.5)
        chk("seviye kumeleme", len(lv) > 0)
        sup, res = nearest_levels(lv, cs[i])
        chk("en yakin seviyeler calisti", True)
        # analiz dongusu
        inst = {"id": "TEST", "name_tr": "Test", "tv": "OANDA:XAUUSD", "point_value": 100,
                "decimals": 2, "group": "metal", "usd_inverse": True, "news_ccy": ["USD"]}
        inst["_price"] = bars[-1]["c"]
        d1 = synth(500, bars[0]["c"], 11, 0.001)
        h1 = bars
        h4 = _h4_from_h1(h1)
        ctx = {"dxy_dir": -1, "dxy": 97.0, "dxy_ema20": 97.1, "dxy_ema50": 97.5,
               "vix": 18.0, "vix_chg": -1.0, "tnx": 4.1, "news": []}
        cfg = {"account_size": 10000, "risk_percent": 1.0, "min_score_a_plus": 70,
               "news_blackout_minutes": 15, "news_warn_hours": 3,
               "signal_valid_hours": 12, "max_portfolio_risk": 3}
        perf = {"weights": dict(DEFAULT_WEIGHTS), "thresholds": {"global": 70, "per_instrument": {}}}
        resu = analyze(inst, {"D1": d1, "H4": h4, "H1": h1}, ctx, cfg, perf, int(time.time()))
        chk("analiz sonucu", resu is not None and 0 <= resu["score"] <= 100,
            resu.get("score") if resu else None)
        if resu:
            p = resu["plan"]
            dsg = int(resu["dir"])
            chk("SL dogru tarafta", (p["entry"] - p["sl"]) * dsg > 0,
                f"{p['entry']}/{p['sl']}")
            chk("TP sirali", (p["tps"][0]["price"] - p["entry"]) * dsg > 0
                and (p["tps"][1]["price"] - p["tps"][0]["price"]) * dsg > 0
                and (p["tps"][2]["price"] - p["tps"][1]["price"]) * dsg > 0)
            chk("RR makul", 0.5 < p["rr2"] < 10, p["rr2"])
            chk("lot pozitif", p["lots"] >= 0.01, p["lots"])
            chk("AV/TP sirali", (p["invalid"] - p["sl"]) * dsg > 0,
                f"invalid {p['invalid']} sl {p['sl']}")
            chk("gerekce var", len(resu["reasons"]) >= 1)
            chk("senaryo var", len(resu["scenarios"]) >= 1)
            # simülasyon testi: sinyal anında TP1'den yukarıda bar
            from state import simulate_signal
            now = int(time.time())
            sig = {"id": "S1", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                   "risk": 2.0, "tps": [{"label": "TP1", "price": 102.0, "r": 1.0, "portion": 0.3},
                                        {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.4},
                                        {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.3}],
                   "status": "ACTIVE", "stage": 0, "filled": False, "last_bar_t": now - 3600,
                   "created_at": now - 3600, "expires_at": now + 3600}
            bs = [
                {"t": now, "o": 100.5, "h": 102.5, "l": 99.5, "c": 102.2, "v": 1.0},
                {"t": now + 3600, "o": 102.2, "h": 104.5, "l": 102.4, "c": 104.1, "v": 1.0},
                {"t": now + 7200, "o": 104.1, "h": 106.6, "l": 105.0, "c": 106.5, "v": 1.0},
            ]
            ev = simulate_signal(sig, bs, 106.5, now + 7200)
            chk("simulasyon TP3", sig["status"] == "TP3" and sig["r"] > 2.0,
                f"{sig['status']} r={sig.get('r')} ev={ev}")
            # --- order flow testleri ---
            of = orderflow.build(bars)
            chk("order flow paketi", of is not None and "cvd" in of and len(of["cvd"]) == len(of["bars"]))
            if of:
                vp = of.get("vp")
                chk("hacim profili", vp is not None and vp["val"] <= vp["poc"] <= vp["vah"],
                    f"{vp['val']:.2f}/{vp['poc']:.2f}/{vp['vah']:.2f}" if vp else None)
                lo_all = min(b["l"] for b in bars)
                hi_all = max(b["h"] for b in bars)
                chk("vwap aralik", of.get("vwap") is not None and lo_all <= of["vwap"] <= hi_all)
                chk("fvg/ob calisti", isinstance(of.get("fvg"), list) and isinstance(of.get("ob"), list))
                chk("sweep calisti", isinstance(of.get("sweep"), dict) and "bull" in of["sweep"])
            # --- haber sonrası teyit ---
            stt, _ = post_news_state(
                [{"t": now - 7200, "title": "test", "impact": "high", "country": "USD"}],
                bs, now + 7200, 1)
            chk("haber sonrasi teyit", stt in ("ok", "wait"), stt)
            # --- görsel (PNG) üretimi ---
            tmp = os.path.join(tempfile.gettempdir(), "radar_selftest.png")
            okpng = render_signal(sig, bars[-120:], tmp)
            chk("gorsel png", bool(okpng and os.path.getsize(tmp) > 300))
            # --- kagit hesap testi: 5000$, 0.01 lot, P&L birebir ---
            import paper as paper_mod
            pcfg = {"paper": {"enabled": True, "account_size": 5000, "lots": 0.01,
                              "symbols": ["XAUUSD"]}}
            pp = paper_mod.default(pcfg)
            psig = {"id": "PT1", "instrument": "XAUUSD", "name": "Altin", "dir": 1,
                    "entry": 2000.0, "sl": 1990.0, "invalid": 1985.0, "point_value": 100,
                    "decimals": 2, "grade": "A", "status": "FILLED", "stage": 1,
                    "filled": True, "filled_at": now - 3600, "created_at": now - 3600,
                    "expires_at": now + 3600, "exit": 2000.0,
                    "tps": [{"label": "TP1", "price": 2002.0, "r": 0.2},
                            {"label": "TP2", "price": 2020.0, "r": 2.0},
                            {"label": "TP3", "price": 2032.0, "r": 3.2}],
                    "mf_r": 0.25, "ma_r": -0.1}
            paper_mod.sync(pp, pcfg, {"PT1": dict(psig)}, {"XAUUSD": {"price": 2001.0}},
                           now, None, send=False)
            chk("kagit tp1 pnl", bool(pp["open"]) and abs(float(pp["open"][0]["pnl"]) - 0.6) < 0.02,
                pp["open"][0]["pnl"] if pp["open"] else None)
            psig2 = dict(psig)
            psig2.update({"status": "SL", "exit": 2000.0, "closed_at": now + 60})
            paper_mod.sync(pp, pcfg, {"PT1": psig2}, {"XAUUSD": {"price": 2000.0}},
                           now + 60, None, send=False)
            chk("kagit kapanis", pp["stats"].get("n") == 1
                and abs(float(pp["account"]["balance"]) - 5000.6) < 0.05,
                f"bakiye {pp['account']['balance']} n {pp['stats'].get('n')}")
    except Exception as ex:  # noqa: BLE001
        import traceback
        errors.append(repr(ex)[:200])
        checks.append({"name": "exception", "ok": False, "extra": traceback.format_exc()[-400:]})
    return {"ok": len(errors) == 0, "checks": checks, "errors": errors}


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    import json
    print(json.dumps(run(), ensure_ascii=False, indent=1))
