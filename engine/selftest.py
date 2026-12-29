"""Motor kendi kendini test eder (ağ olmadan, sentetik veriyle)."""
import calendar
import json
import math
import os
import random
import sys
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
    # Son bar her zaman (geçmişteki en yakın) 12:00 UTC'ye sabitlenir: testlerin duvar
    # saatine (saat başı / gece yarısı sınırlarına) bağlı kalmaması için. Örneğin günlük
    # VWAP son UTC gününün barlarından hesaplanır; eskiden 01:00–02:00 UTC arasında son
    # güne tek bar düşüyor, session_vwap None dönüyor ve "vwap aralik" kontrolü düşüyordu.
    now = int(time.time())
    end = (now // 86400) * 86400 + 12 * 3600
    if end > now:
        end -= 86400
    for i in range(n):
        drift = trend * math.sin(i / 40.0)
        px = max(1e-6, px * (1 + drift + random.uniform(-0.004, 0.004)))
        hi = px * (1 + random.uniform(0.0005, 0.003))
        lo = px * (1 - random.uniform(0.0005, 0.003))
        bars.append({"t": end - (n - 1 - i) * 3600, "o": px * (1 + random.uniform(-0.001, 0.001)),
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
            chk("hedefler seviyede", p["tps"][0]["r"] >= 0.2 and p["rr2"] >= 1.85
                and p["tps"][2]["r"] > p["rr2"],
                f"{p['tps'][0]['r']}/{p['rr2']}/{p['tps'][2]['r']}")
            chk("exits_key var", bool(p.get("exits_key")), p.get("exits_key"))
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
            # ince (15 dk) yol: aynı H1 mumu hem TP1'e hem SL'ye değse bile önce TP1 sayılır
            # (eskiden SL önce sayılıyordu → TP'ye ulaşan işlem "stop oldu" görünüyordu)
            sig2 = {"id": "S2", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 102.0, "r": 1.0, "portion": 0.3},
                                         {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.4},
                                         {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.3}],
                    "status": "FILLED", "stage": 0, "filled": True, "filled_at": now - 3600,
                    "last_bar_t": now - 3600, "created_at": now - 3600,
                    "expires_at": now + 3600}
            h1b = [{"t": now - 3600, "o": 100.2, "h": 102.6, "l": 97.9, "c": 100.4, "v": 1.0}]
            f15 = [
                {"t": now - 2700, "o": 100.2, "h": 102.4, "l": 100.1, "c": 102.2, "v": 1.0},
                {"t": now - 1800, "o": 102.2, "h": 102.5, "l": 99.2, "c": 100.4, "v": 1.0},
            ]
            ev2 = simulate_signal(sig2, h1b, 100.4, now - 900, fine=f15)
            ks = [k for k, _ in ev2]
            chk("ince yol TP once", "TP1" in ks and sig2.get("r") is not None and sig2["r"] > 0.0,
                f"{ks} r={sig2.get('r')} durum={sig2.get('status')}")
            # saat başına denk gelen yeni sinyalde ilk saatlik ince barlar atlanmaz
            # (last_bar_t == created_at == HH:00 → eski-H1 atlama kuralı uygulanmamalı)
            hb = int(now // 3600) * 3600
            zsig = {"id": "S6", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 102.0, "r": 1.0, "portion": 1.0},
                                         {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.0},
                                         {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.0}],
                    "portions": [1.0, 0.0, 0.0], "status": "FILLED", "stage": 0, "filled": True,
                    "filled_at": hb, "last_bar_t": hb, "created_at": hb, "expires_at": hb + 3600}
            zfine = [{"t": hb + 900, "o": 100.2, "h": 102.4, "l": 100.1, "c": 102.2, "v": 1.0}]
            evz = simulate_signal(zsig, [], 102.2, hb + 1200, fine=zfine)
            chk("saat basi sinyal ince bar", "TP1" in [k for k, _ in evz],
                f"{evz} durum={zsig.get('status')}")
            # süre dolumu: girişi dolmuş pozisyon TP veya stop olmadan süreyle kapanmaz;
            # girişi dolmamış limit sinyal expires_at'ta EXPIRED olur (r yok, sayılmaz)
            xsig = {"id": "S4", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 101.0, "r": 0.5, "portion": 1.0},
                                         {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.0},
                                         {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.0}],
                    "portions": [1.0, 0.0, 0.0],
                    "status": "FILLED", "stage": 0, "filled": True, "filled_at": now - 13 * 3600,
                    "last_bar_t": now - 13 * 3600, "created_at": now - 13 * 3600,
                    "expires_at": now - 3600}
            xb = [{"t": now - 12 * 3600, "o": 99.6, "h": 99.9, "l": 99.2, "c": 99.6, "v": 1.0}]
            evx = simulate_signal(xsig, xb, 99.6, now)
            chk("dolmus sinyal sureyle kapanmaz",
                xsig.get("status") == "FILLED" and xsig.get("r") is None and not evx,
                f"{xsig.get('status')} r={xsig.get('r')} ev={evx}")
            ysig = {"id": "S5", "dir": 1, "entry": 99.0, "sl": 97.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 100.0, "r": 0.5, "portion": 1.0},
                                         {"label": "TP2", "price": 103.0, "r": 2.0, "portion": 0.0},
                                         {"label": "TP3", "price": 105.4, "r": 3.2, "portion": 0.0}],
                    "portions": [1.0, 0.0, 0.0], "entry_type": "limit",
                    "status": "ACTIVE", "stage": 0, "filled": False, "filled_at": None,
                    "last_bar_t": now - 13 * 3600, "created_at": now - 13 * 3600,
                    "expires_at": now - 3600}
            evy = simulate_signal(ysig, xb, 99.6, now)
            chk("dolmamis limit suresi dolar",
                ysig.get("status") == "EXPIRED" and ysig.get("r") is None
                and "EXPIRED" in [k for k, _ in evy],
                f"{ysig.get('status')} r={ysig.get('r')} ev={evy}")
            # güncel stop: başabaş kilidi devreye girince cur_sl girişin üstüne çıkar (panelde
            # "güncel stop · başabaş" görünür); fiyat stopun üstünde kaldıkça işlem açık kalır
            gsig = {"id": "S8", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 104.0, "r": 2.0, "portion": 1.0},
                                         {"label": "TP2", "price": 106.0, "r": 3.0, "portion": 0.0},
                                         {"label": "TP3", "price": 108.0, "r": 4.0, "portion": 0.0}],
                    "portions": [1.0, 0.0, 0.0], "status": "FILLED", "stage": 0, "filled": True,
                    "filled_at": now - 5400, "last_bar_t": now - 5400,
                    "created_at": now - 5400, "expires_at": now + 3600,
                    "be_at_r": 0.5, "be_lock_r": 0.1, "fine_on": True}
            gfine = [
                {"t": now - 4500, "o": 100.5, "h": 102.5, "l": 100.0, "c": 102.0, "v": 1.0},
                {"t": now - 3600, "o": 102.0, "h": 102.2, "l": 100.5, "c": 101.0, "v": 1.0},
            ]
            evg = simulate_signal(gsig, [], 101.0, now - 2700, fine=gfine)
            chk("guncel stop takip", float(gsig.get("cur_sl") or 0) > 100.0
                and gsig.get("be_moved") and gsig.get("status") == "FILLED",
                f"cur_sl={gsig.get('cur_sl')} be={gsig.get('be_moved')} durum={gsig.get('status')} ev={evg}")
            # TP1 kuralı (tüm enstrümanlar): fitil TP1'e değip mum hedefin gerisinde
            # kapanırsa (kırılım riski) tüm pozisyon TP1'den kapatılır; hedefi korursa
            # kısmi kâr alınır, SL girişe çekilir ve TP2/TP3'e beklenir.
            def tp1_sig(sid, t_fill):
                return {"id": sid, "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                        "risk": 2.0, "tps": [{"label": "TP1", "price": 101.0, "r": 0.5, "portion": 0.3},
                                              {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.4},
                                              {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.3}],
                        "portions": [0.3, 0.4, 0.3], "be_at_r": 0.0, "be_lock_r": 0.0,
                        "status": "FILLED", "stage": 0, "filled": True, "filled_at": t_fill,
                        "last_bar_t": t_fill, "created_at": t_fill,
                        "expires_at": t_fill + 12 * 3600, "fine_on": True}
            usig = tp1_sig("S-TP1A", now - 5400)
            ufine = [
                {"t": now - 4500, "o": 100.0, "h": 101.4, "l": 99.8, "c": 101.2, "v": 1.0},
                {"t": now - 3600, "o": 101.2, "h": 101.3, "l": 99.9, "c": 100.0, "v": 1.0},
            ]
            uev = simulate_signal(usig, [], 100.0, now - 2700, fine=ufine)
            uks = [k for k, _ in uev]
            chk("tp1 sonrasi sl girise",
                uks == ["TP1", "SL"] and usig.get("status") == "SL"
                and usig.get("tp1_exit") == "wait" and abs(float(usig.get("exit") or 0) - 100.0) < 1e-6
                and abs(float(usig.get("r") or 0) - 0.15) < 0.01,
                f"{uks} durum={usig.get('status')} exit={usig.get('exit')} r={usig.get('r')}")
            vsig = tp1_sig("S-TP1B", now - 3600)
            vfine = [{"t": now - 2700, "o": 100.0, "h": 101.4, "l": 99.8, "c": 100.4, "v": 1.0}]
            vev = simulate_signal(vsig, [], 100.4, now - 1800, fine=vfine)
            vks = [k for k, _ in vev]
            chk("tp1 kirilim kapat",
                vks == ["TP1"] and vsig.get("status") == "FULL"
                and vsig.get("tp1_exit") == "close"
                and abs(float(vsig.get("r") or 0) - 0.5) < 0.01
                and abs(float(vsig.get("exit") or 0) - 101.0) < 1e-6,
                f"{vks} durum={vsig.get('status')} r={vsig.get('r')} exit={vsig.get('exit')}")
            # TP1 tuttu → TP2 → TP3: kısmi paylar (%30/%40/%30) sırayla kapanır, R toplamı
            wsig = tp1_sig("S-TP1C", now - 9000)
            wfine = [
                {"t": now - 8100, "o": 100.0, "h": 101.4, "l": 99.8, "c": 101.2, "v": 1.0},
                {"t": now - 7200, "o": 101.2, "h": 104.4, "l": 101.5, "c": 104.2, "v": 1.0},
                {"t": now - 6300, "o": 104.2, "h": 106.8, "l": 105.0, "c": 106.6, "v": 1.0},
            ]
            wev = simulate_signal(wsig, [], 106.6, now - 5400, fine=wfine)
            wks = [k for k, _ in wev]
            chk("tp1 tp2 tp3 kismi",
                wks == ["TP1", "TP2", "TP3"] and wsig.get("status") == "TP3"
                and abs(float(wsig.get("r") or 0) - 1.91) < 0.02,
                f"{wks} durum={wsig.get('status')} r={wsig.get('r')}")
            # açık sinyal doğrulaması: panelde "Pozisyon açık / TP yok" kalmış açık sinyal,
            # karar anından itibaren 15 dk yoluyla baştan ölçülünce TP1 yakalanır, panel tazelenir
            import verify as verify_mod
            sig3 = {"id": "S3", "dir": 1, "entry": 100.0, "sl": 98.0, "invalid": 97.5,
                    "risk": 2.0, "tps": [{"label": "TP1", "price": 102.0, "r": 1.0, "portion": 0.3},
                                         {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.4},
                                         {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.3}],
                    "portions": [0.3, 0.4, 0.3], "entry_type": "limit",
                    "status": "FILLED", "stage": 0, "filled": True, "filled_at": now - 3600,
                    "seq": "FILLED", "last_bar_t": now - 3500, "created_at": now - 3600,
                    "expires_at": now + 3600}
            f15b = [
                {"t": now - 2700, "o": 100.2, "h": 100.5, "l": 99.9, "c": 100.1, "v": 1.0},
                {"t": now - 1800, "o": 100.1, "h": 102.4, "l": 99.8, "c": 102.2, "v": 1.0},
            ]
            ev3 = verify_mod.replay_open(sig3, h1b, 100.4, now - 900, f15b)
            k3 = [k for k, _ in ev3]
            chk("acik sinyal dogrulama", k3 == ["TP1"] and sig3.get("stage") == 1
                and sig3.get("status") == "TP1" and str(sig3.get("seq") or "") == "FILLED",
                f"{k3} durum={sig3.get('status')} seq={sig3.get('seq')}")
            # --- order flow testleri ---
            of = orderflow.build(bars)
            chk("order flow paketi", of is not None and "cvd" in of and len(of["cvd"]) == len(of["bars"]))
            if of:
                vp = of.get("vp")
                chk("hacim profili", vp is not None and vp["val"] <= vp["poc"] <= vp["vah"],
                    f"{vp['val']:.2f}/{vp['poc']:.2f}/{vp['vah']:.2f}" if vp else None)
                lo_all = min(b["l"] for b in bars)
                hi_all = max(b["h"] for b in bars)
                # son UTC gününde tek bar varsa (gece yarısı sınırı) oturum VWAP'ı None olabilir
                last_day = time.strftime("%Y-%m-%d", time.gmtime(bars[-1]["t"]))
                n_last = sum(1 for b in bars
                             if time.strftime("%Y-%m-%d", time.gmtime(b["t"])) == last_day)
                vw = of.get("vwap")
                chk("vwap aralik",
                    (vw is None and n_last < 2) or (vw is not None and lo_all <= vw <= hi_all),
                    f"vwap={vw} n_last={n_last}")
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
            # kontrol grafiği açılıştan itibaren kırpılır (sinyal öncesi fitiller SL'yi kesmesin)
            tmp_s = os.path.join(tempfile.gettempdir(), "radar_selftest_since.png")
            ok_since = render_signal(sig, bars[-120:], tmp_s, since=bars[-20]["t"])
            chk("gorsel acilistan", bool(ok_since and os.path.getsize(tmp_s) > 300))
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
            # --- USDJPY (JPY kotasyon): kâğıt hesap kâr/zararı USD'ye çevirmeli (fiyata böl) ---
            pcfg2 = {"paper": {"enabled": True, "account_size": 5000, "lots": 0.01,
                               "symbols": ["USDJPY"]}}
            pp2 = paper_mod.default(pcfg2)
            jsig = {"id": "J1", "instrument": "USDJPY", "name": "Dolar / Yen", "dir": 1,
                    "entry": 160.0, "sl": 159.5, "invalid": 159.55, "point_value": 100000,
                    "pnl_div": "price", "decimals": 3, "grade": "A", "status": "FILLED",
                    "stage": 1, "filled": True, "filled_at": now - 3600, "created_at": now - 3600,
                    "expires_at": now + 3600, "exit": 160.0,
                    "tps": [{"label": "TP1", "price": 160.5, "r": 0.5, "portion": 0.3},
                            {"label": "TP2", "price": 162.0, "r": 2.0, "portion": 0.4},
                            {"label": "TP3", "price": 163.2, "r": 3.2, "portion": 0.3}]}
            paper_mod.sync(pp2, pcfg2, {"J1": jsig}, {"USDJPY": {"price": 160.6}},
                           now, None, send=False)
            jt = (pp2.get("open") or [{}])[0]
            chk("kagit usd cevrimi",
                abs(float(jt.get("risk_usd") or 0) - 3.125) < 0.02
                and abs(float(jt.get("pnl") or 0) - 0.94) < 0.02
                and abs(float(jt.get("float_usd") or 0) - 2.62) < 0.03,
                f"risk_usd {jt.get('risk_usd')} pnl {jt.get('pnl')} yüzen {jt.get('float_usd')}")
            # --- tek hedef (portions 1.0/0/0): TP1 tüm pozisyonu kapatır, not "işlem kapandı" ---
            pcfg3 = {"paper": {"enabled": True, "account_size": 5000, "lots": 0.01,
                               "symbols": ["XAUUSD"]}}
            pp3 = paper_mod.default(pcfg3)
            tsig = {"id": "PT2", "instrument": "XAUUSD", "name": "Altin", "dir": 1,
                    "entry": 2000.0, "sl": 1990.0, "invalid": 1985.0, "point_value": 100,
                    "decimals": 2, "grade": "A", "status": "FULL", "stage": 1,
                    "filled": True, "filled_at": now - 3600, "created_at": now - 3600,
                    "closed_at": now, "expires_at": now + 3600, "exit": 2005.0,
                    "portions": [1.0, 0.0, 0.0],
                    "tps": [{"label": "TP1", "price": 2005.0, "r": 0.5, "portion": 1.0},
                            {"label": "TP2", "price": 2020.0, "r": 2.0, "portion": 0.0},
                            {"label": "TP3", "price": 2032.0, "r": 3.2, "portion": 0.0}]}
            paper_mod.sync(pp3, pcfg3, {"PT2": dict(tsig)}, {"XAUUSD": {"price": 2005.0}},
                           now, None, send=False)
            tev = [e for e in pp3.get("events") or [] if e.get("kind") == "TP1"]
            ttxt = str(tev[0].get("text") or "") if tev else ""
            chk("kagit tek hedef tp1",
                pp3["stats"].get("n") == 1
                and abs(float(pp3["account"]["balance"]) - 5005.0) < 0.05
                and "işlem kapandı" in ttxt and "SL başabaşa" not in ttxt,
                f"n {pp3['stats'].get('n')} bakiye {pp3['account']['balance']} metin {ttxt}")
            # TP1'de kırılım riski (tp1_exit=close): kâğıt işlem %100 TP1'den kapanır
            pcfg5 = {"paper": {"enabled": True, "account_size": 5000, "lots": 0.01,
                               "symbols": ["XAUUSD"]}}
            pp5 = paper_mod.default(pcfg5)
            csig = {"id": "PT5", "instrument": "XAUUSD", "name": "Altin", "dir": 1,
                    "entry": 2000.0, "sl": 1990.0, "invalid": 1985.0, "point_value": 100,
                    "decimals": 2, "grade": "A", "status": "FULL", "stage": 1,
                    "tp1_exit": "close", "filled": True, "filled_at": now - 3600,
                    "created_at": now - 3600, "closed_at": now, "expires_at": now + 3600,
                    "exit": 2005.0, "portions": [0.3, 0.4, 0.3],
                    "tps": [{"label": "TP1", "price": 2005.0, "r": 0.5, "portion": 0.3},
                            {"label": "TP2", "price": 2020.0, "r": 2.0, "portion": 0.4},
                            {"label": "TP3", "price": 2032.0, "r": 3.2, "portion": 0.3}]}
            paper_mod.sync(pp5, pcfg5, {"PT5": dict(csig)}, {"XAUUSD": {"price": 2005.0}},
                           now, None, send=False)
            cev = [e for e in pp5.get("events") or [] if e.get("kind") == "TP1"]
            ctxt = str(cev[0].get("text") or "") if cev else ""
            chk("kagit tp1 kirilim kapat",
                pp5["stats"].get("n") == 1
                and abs(float(pp5["account"]["balance"]) - 5005.0) < 0.05
                and "kırılım" in ctxt and "%100" in ctxt,
                f"n {pp5['stats'].get('n')} bakiye {pp5['account']['balance']} metin {ctxt}")
            # girişi dolmayan sinyal (MISSED) kapanan işlem istatistiğine girmez
            pcfg4 = {"paper": {"enabled": True, "account_size": 5000, "lots": 0.01,
                               "symbols": ["XAUUSD"]}}
            pp4 = paper_mod.default(pcfg4)
            msig = {"id": "PT3", "instrument": "XAUUSD", "name": "Altin", "dir": 1,
                    "entry": 2000.0, "sl": 1990.0, "invalid": 1985.0, "point_value": 100,
                    "decimals": 2, "grade": "A", "status": "MISSED", "stage": 0,
                    "filled": False, "filled_at": None, "created_at": now - 3600,
                    "closed_at": now, "expires_at": now + 3600, "entry_type": "limit",
                    "tps": [{"label": "TP1", "price": 2005.0, "r": 0.5, "portion": 1.0},
                            {"label": "TP2", "price": 2020.0, "r": 2.0, "portion": 0.0},
                            {"label": "TP3", "price": 2032.0, "r": 3.2, "portion": 0.0}]}
            paper_mod.sync(pp4, pcfg4, {"PT3": dict(msig)}, {"XAUUSD": {"price": 2001.0}},
                           now, None, send=False)
            chk("kagit miss sayilmaz",
                int((pp4.get("stats") or {}).get("n") or 0) == 0
                and len(pp4.get("trades") or []) == 1,
                f"n={(pp4.get('stats') or {}).get('n')} trades={len(pp4.get('trades') or [])}")
            # --- kayıp otopsisi: RSS okuma, stop avı ölçümü, geniş SL, kural ---
            import postmortem as pm_mod
            rss = ('<rss><channel>'
                   '<item><title>Bitcoin tops $47,000 in 6% jump as crypto rally wipes out shorts - CoinDesk</title>'
                   '<pubDate>Sat, 19 Dec 2026 17:08:11 GMT</pubDate>'
                   '<source url="https://www.coindesk.com">CoinDesk</source></item>'
                   '<item><title>Short Squeeze Fuelled Ethereum Rebound</title>'
                   '<pubDate>Sun, 20 Dec 2026 12:15:00 GMT</pubDate></item>'
                   '</channel></rss>')
            feed = pm_mod.parse_feed(rss)
            chk("otopsi rss", len(feed) == 2 and feed[0]["title"].startswith("Bitcoin tops")
                and feed[0]["source"] == "CoinDesk" and feed[0]["t"] > 0)
            atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Why is BTC pumping?</title>'
                    '<link href="https://reddit.com/x"/><updated>2026-12-20T13:40:00+00:00</updated>'
                    '</entry></feed>')
            chk("otopsi atom", len(pm_mod.parse_feed(atom)) == 1
                and pm_mod.parse_feed(atom)[0]["t"] > 0)
            sb = synth(700, 100.0, seed=3, trend=0.0)
            t_fill = sb[-1]["t"]
            base = sb[-1]["c"]
            risk_s = base * 0.01
            entry_s = base
            sl_s = entry_s + risk_s
            t_stop = t_fill + 3600
            sbars = sb + [
                {"t": t_stop, "o": base, "h": entry_s + 1.35 * risk_s, "l": base * 0.999,
                 "c": entry_s + 1.2 * risk_s, "v": 200.0},
                {"t": t_stop + 3600, "o": entry_s + 1.2 * risk_s, "h": entry_s + 1.2 * risk_s,
                 "l": entry_s - 1.2 * risk_s, "c": entry_s - 0.9 * risk_s, "v": 200.0},
                {"t": t_stop + 7200, "o": entry_s - 0.9 * risk_s, "h": entry_s - 0.8 * risk_s,
                 "l": entry_s - 1.6 * risk_s, "c": entry_s - 1.2 * risk_s, "v": 200.0},
            ]
            ssig = {"id": "S-TEST-SL", "instrument": "TEST", "name": "Test", "dir": -1,
                    "entry": entry_s, "sl": sl_s, "invalid": sl_s * 1.003, "risk": risk_s,
                    "tps": [{"label": "TP1", "price": entry_s - 0.5 * risk_s, "r": 0.5, "portion": 1.0},
                            {"label": "TP2", "price": entry_s - 2.0 * risk_s, "r": 2.0, "portion": 0.0},
                            {"label": "TP3", "price": entry_s - 3.2 * risk_s, "r": 3.2, "portion": 0.0}],
                    "decimals": 2, "grade": "A", "score": 55.0, "setup": "SWEEP",
                    "setup_label": "Likidite süpürmesi", "group": "crypto",
                    "filled_at": t_fill, "closed_at": t_stop, "created_at": t_fill - 3600,
                    "exit": sl_s, "r": -1.0, "mf_r": 0.0, "ma_r": -1.0}
            sweb = {"queries": ["bitcoin"], "ok": True, "forum_ok": False, "forums": [],
                    "news": [{"title": "Bitcoin tops $47,000 in 6% jump as crypto rally wipes out "
                                       "$313 million in BTC, ETH shorts", "t": t_stop, "source": "CoinDesk"},
                             {"title": "Short Squeeze Fuelled Ethereum Rebound: $160M In Shorts Liquidated",
                              "t": t_stop + 600, "source": "TalkMarkets"}]}
            d1t = synth(300, 50.0, seed=11, trend=0.001)
            srep = pm_mod.build_report(ssig, {"id": "TEST", "name_tr": "Test", "group": "crypto"},
                                       sbars, d1t, [], sweb, None, t_stop + 3 * 3600)
            codes_ = [c["code"] for c in srep["causes"]]
            chk("otopsi short squeeze", "short_squeeze" in codes_ and "stop_hunt" in codes_, codes_)
            chk("otopsi momentum", "momentum_burst" in codes_, codes_)
            cfw = [x for x in (srep["metrics"].get("counterfactual") or [])
                   if x.get("survives") and x.get("tp1_bar")]
            chk("otopsi genis SL olcumu", bool(cfw), srep["metrics"].get("counterfactual"))
            chk("otopsi ders", len(srep.get("lessons") or []) >= 2)
            slr = {"guards": [], "by_cause": {}, "losses": 0}
            pm_mod._apply_learn(slr, pm_mod.guards_for(srep, t_stop + 3 * 3600),
                                srep, t_stop + 3 * 3600)
            ok_bad, why_bad = pm_mod.guard_check(
                slr, {"id": "TEST", "dir": -1, "score": 60.0, "threshold": 70, "setup": "SWEEP"},
                t_stop + 3 * 3600)
            ok_good, _ = pm_mod.guard_check(
                slr, {"id": "TEST", "dir": -1, "score": 85.0, "threshold": 70, "setup": "PULLBACK"},
                t_stop + 3 * 3600)
            ok_other, _ = pm_mod.guard_check(
                slr, {"id": "OTHER", "dir": -1, "score": 55.0, "threshold": 70, "setup": "SWEEP"},
                t_stop + 3 * 3600)
            chk("otopsi koruma kurali", (not ok_bad) and ok_good and ok_other,
                f"{ok_bad}/{ok_good}/{ok_other} {why_bad}")
            # --- geç kalmış sinyal kapısı (fresh_filter) ---
            import main as main_mod
            fbars = synth(80, 100.0, seed=5, trend=0.0)
            sa = [x for x in atr(fbars, 14) if x][-1]
            fmk = {"h1": fbars, "price": 100.0, "tv_price": 100.0}
            fcfg = {"quality": {}}
            tnow = fbars[-1]["t"] + 60
            r_ok = {"id": "T", "dir": -1, "decimals": 2, "group": "crypto",
                    "plan": {"entry": 100.0 + 0.5 * sa, "entry_type": "limit",
                             "tps": [{"price": 100.0 - 0.5 * sa}]}}
            ok_a, _ = main_mod.fresh_filter(r_ok, fmk, fcfg, tnow)
            r_tp = {"id": "T", "dir": -1, "decimals": 2, "group": "crypto",
                    "plan": {"entry": 100.0 + 0.5 * sa, "entry_type": "limit",
                             "tps": [{"price": 100.0 + 0.1 * sa}]}}
            ok_b, why_b = main_mod.fresh_filter(r_tp, fmk, fcfg, tnow)
            r_far = {"id": "T", "dir": -1, "decimals": 2, "group": "crypto",
                     "plan": {"entry": 100.0 + 2.0 * sa, "entry_type": "limit",
                              "tps": [{"price": 100.0 - 0.5 * sa}]}}
            ok_c, why_c = main_mod.fresh_filter(r_far, fmk, fcfg, tnow)
            ok_d, why_d = main_mod.fresh_filter(r_ok, fmk, fcfg, fbars[-1]["t"] + 200 * 60)
            chk("tazelik kapisi", ok_a and (not ok_b) and (not ok_c) and (not ok_d),
                f"{ok_a}/{ok_b}/{ok_c}/{ok_d} {why_b} | {why_c} | {why_d}")
            # --- plan: hedefler seviyeye oturtulur; çıkış ayarı değişmedikçe _replan dokunmaz ---
            xcfg = {"exits": {"tp1_r": 0.5, "tp2_r": 2.0, "tp3_r": 3.2,
                              "portions": [1.0, 0.0, 0.0]}}
            xk = main_mod.exits_key(xcfg)
            rsig = {"id": "T", "dir": 1, "decimals": 2, "risk": 10.0, "entry": 100.0,
                    "sl": 90.0, "stage": 0, "exits_key": "eski",
                    "tps": [{"label": "TP1", "price": 101.0, "r": 0.1, "portion": 1.0},
                            {"label": "TP2", "price": 102.0, "r": 0.2, "portion": 0.0},
                            {"label": "TP3", "price": 103.0, "r": 0.3, "portion": 0.0}],
                    "portions": [0.3, 0.4, 0.3], "be_at_r": 0.0, "be_lock_r": 0.0}
            main_mod._replan(rsig, xcfg)
            ok_x1 = abs(float(rsig["tps"][0]["price"]) - 105.0) < 1e-9 and rsig.get("exits_key") == xk
            rsig["tps"][0]["price"] = 104.35
            main_mod._replan(rsig, xcfg)
            chk("plan hedef korunur", ok_x1 and abs(float(rsig["tps"][0]["price"]) - 104.35) < 1e-9,
                f"{ok_x1} {rsig['tps'][0]['price']} {rsig.get('exits_key')}")
            # --- TP1 bildirimi: hedef tuttu → "SL'yi girişe çekin, beklemeye devam edin";
            # kırılım riski (fitil TP1, kapanış geride) → "TP1 geldi — işlemi kapatın" ---
            import notify as notify_mod
            nsig = {"instrument": "XAUUSD", "name": "Altın", "dir": 1, "decimals": 2,
                    "entry": 2000.0, "sl": 1990.0, "exit": 2005.0, "r": 0.25,
                    "tp1_exit": "wait", "portions": [0.3, 0.4, 0.3],
                    "tps": [{"label": "TP1", "price": 2005.0}, {"label": "TP2", "price": 2020.0},
                            {"label": "TP3", "price": 2032.0}]}
            nt1, nx1, _, _ = notify_mod.event_notification(nsig, "TP1")
            chk("tp1 bildirimi sl girise",
                "SL'yi girişe çekin" in nx1 and "beklemeye devam" in nx1
                and "2.000,00" in nx1 and "TP2" in nx1,
                f"{nt1} | {nx1}")
            bsig = dict(nsig)
            bsig.update({"tp1_exit": "close", "r": 0.5})
            nt2, nx2, _, _ = notify_mod.event_notification(bsig, "TP1")
            chk("tp1 bildirimi kapat",
                "kapatın" in nt2.lower() and "Kırılım riski" in nx2,
                f"{nt2} | {nx2}")
            # --- öğrenme otomatik: enstrüman eşiği 10 işlemde bir kendi beklentisine göre ---
            import state as state_mod
            lperf = {"stats": {}, "by_instrument": {"DXY": {"n": 9, "r_sum": -2.0, "wins": 0,
                                                           "losses": 9, "gross_win": 0.0,
                                                           "gross_loss": 2.0}},
                     "by_setup": {}, "by_grade": {}, "equity": [], "weights": {},
                     "thresholds": {"global": 71, "per_instrument": {}},
                     "history": [], "log": [], "counts": {}}
            lsig = {"id": "L1", "instrument": "DXY", "dir": 1, "grade": "A", "setup": "SWEEP",
                    "entry": 100.0, "sl": 99.0, "exit": 99.0, "status": "SL", "r": -1.0,
                    "closed_at": now, "created_at": now - 3600, "decimals": 3,
                    "factor_shares": {}, "tps": []}
            state_mod.update_performance(lperf, lsig, {"learning_rate": 0.06,
                                                       "min_score_a_plus": 70})
            chk("enstruman esigi ogrenir",
                int((lperf["thresholds"].get("per_instrument") or {}).get("DXY") or 0) == 72,
                lperf["thresholds"])
            # --- gölge takip: sinyale dönüşmeyen aday sanal izlenir, kırılım kapanışı sayılır,
            # gerçek sinyal açılan enstrümandaki gölge düşer, 12 saat içinde aynısı açılmaz ---
            import shadow as shadow_mod
            shd = shadow_mod.default()
            gres = {"id": "XAUUSD", "dir": 1, "grade": "A+", "score": 82.0, "decimals": 2,
                    "group": "metal",
                    "plan": {"setup": "SWEEP", "entry": 100.0, "entry_type": "market",
                             "sl": 98.0, "invalid": 97.5, "risk": 2.0,
                             "portions": [0.3, 0.4, 0.3],
                             "tps": [{"label": "TP1", "price": 101.0, "r": 0.5, "portion": 0.3},
                                     {"label": "TP2", "price": 104.0, "r": 2.0, "portion": 0.4},
                                     {"label": "TP3", "price": 106.4, "r": 3.2, "portion": 0.3}]}}
            gs = shadow_mod.add(shd, gres, {"signal_valid_hours": 12}, now - 3600)
            gs["last_bar_t"] = now - 3600
            gmk = {"XAUUSD": {"h1": [], "price": 100.4, "tv_price": None}}
            gfine = [{"t": now - 2700, "o": 100.0, "h": 101.4, "l": 99.8, "c": 100.4, "v": 1.0}]
            shadow_mod.advance(shd, gmk, lambda _iid: gfine, now - 1800)
            gsum = shadow_mod.summarize(shd)
            chk("golge kirilim kapat sayilir",
                gsum.get("n") == 1 and abs(float(gsum.get("avg_r") or 0) - 0.5) < 0.01
                and not shadow_mod.can_add(shd, "XAUUSD", 1, "SWEEP", now - 600),
                f"n={gsum.get('n')} avg={gsum.get('avg_r')} open={gsum.get('open')}")
            g2 = shadow_mod.add(shd, dict(gres, id="XAGUSD"), {"signal_valid_hours": 12}, now)
            ndrop = shadow_mod.drop(shd, ["XAGUSD"])
            chk("golge gercek sinyalde duser",
                g2 is not None and ndrop == 1 and not shd.get("open"),
                f"drop={ndrop} open={len(shd.get('open') or [])}")
            # --- geçmiş test tohumu: ilk açılışta bir kez, sınırlar içinde, 30 kapanışta durur ---
            troot = tempfile.mkdtemp(prefix="radar_seed_")
            os.makedirs(os.path.join(troot, "state"), exist_ok=True)
            with open(os.path.join(troot, "state", "backtest.json"), "w", encoding="utf-8") as f_:
                json.dump({"weights_train_end": {"trend": 1.42, "flow": 0.61, "structure": 0.1},
                           "thresholds_train_end": {"global": 68,
                                                    "per_instrument": {"XAUUSD": 66}}}, f_)
            sperf = {"weights": dict(DEFAULT_WEIGHTS),
                     "thresholds": {"global": 70, "per_instrument": {}},
                     "counts": {"closed": 0}, "log": []}
            s1 = state_mod.seed_from_backtest(sperf, troot, {"min_score_a_plus": 70})
            s2 = state_mod.seed_from_backtest(sperf, troot, {"min_score_a_plus": 70})
            sperf2 = {"weights": dict(DEFAULT_WEIGHTS),
                      "thresholds": {"global": 70, "per_instrument": {}},
                      "counts": {"closed": 30}, "log": []}
            s3 = state_mod.seed_from_backtest(sperf2, troot, {"min_score_a_plus": 70})
            chk("backtest tohumlama",
                s1 and (not s2) and (not s3)
                and abs(float(sperf["weights"]["trend"]) - 1.42) < 1e-6
                and abs(float(sperf["weights"]["flow"]) - 0.61) < 1e-6
                and abs(float(sperf["weights"]["structure"]) - 0.55) < 1e-6
                and int(sperf["thresholds"]["global"]) == 68
                and int(sperf["thresholds"]["per_instrument"]["XAUUSD"]) == 66
                and bool(sperf.get("seeded_from_backtest"))
                and not sperf2.get("seeded_from_backtest")
                and any("tohumu" in str(l.get("text")) for l in sperf.get("log") or []),
                f"trend={sperf['weights'].get('trend')} th={sperf['thresholds']}")
            # --- gölge katkılı eşik öğrenmesi: 10 canlı kapanışta bir, gölge n≥5 ise katılır;
            # sayaç toplam n%10 değil, son kontrolden beri canlı kapanış sayısı ---
            lperf2 = {"stats": {},
                      "by_instrument": {"XAUUSD": {"n": 9, "r_sum": 0.0, "wins": 0, "losses": 0,
                                                   "gross_win": 0.0, "gross_loss": 0.0}},
                      "by_setup": {}, "by_grade": {}, "equity": [], "weights": {},
                      "thresholds": {"global": 71, "per_instrument": {}},
                      "history": [], "log": [], "counts": {}}
            lsig2 = dict(lsig, id="L2", instrument="XAUUSD", r=-1.0)
            shdst = {"by_instrument": {"XAUUSD": {"n": 10, "r_sum": -4.0}}}
            state_mod.update_performance(lperf2, lsig2,
                                         {"learning_rate": 0.06, "min_score_a_plus": 70},
                                         shadow_stats=shdst)
            th_ok = (int((lperf2["thresholds"].get("per_instrument") or {}).get("XAUUSD") or 0) == 72
                     and int(((lperf2["thresholds"].get("meta") or {}).get("per_instrument") or {})
                             .get("XAUUSD") or 0) == 10)
            lsig3 = dict(lsig2, id="L3", r=-1.0, closed_at=now + 60)
            state_mod.update_performance(lperf2, lsig3,
                                         {"learning_rate": 0.06, "min_score_a_plus": 70},
                                         shadow_stats=shdst)
            chk("golge esik ogrenmesi",
                th_ok
                and int((lperf2["thresholds"].get("per_instrument") or {}).get("XAUUSD") or 0) == 72
                and int(((lperf2["thresholds"].get("meta") or {}).get("per_instrument") or {})
                        .get("XAUUSD") or 0) == 10,
                f"th={lperf2['thresholds']}")
            # --- stop sonrası aynı yöne hemen tekrar girişi engelleme: yalnız gerçek kayıp
            # (r ≤ −0,5R), aynı enstrüman + aynı yön, 2 saat; kazanan/ters yön serbest ---
            from state import recent_losses, loss_cooldown_left
            ll = recent_losses([
                {"instrument": "XAGUSD", "dir": -1, "r": -1.002, "closed_at": now - 1800},
                {"instrument": "XAUUSD", "dir": -1, "r": 0.15, "closed_at": now - 600},
            ])
            lcfg = {"loss_cooldown_hours": 2}
            chk("stop sonrasi ayni yone bekleme",
                loss_cooldown_left(ll, "XAGUSD", -1, now, lcfg) > 0
                and loss_cooldown_left(ll, "XAGUSD", 1, now, lcfg) == 0
                and loss_cooldown_left(ll, "XAUUSD", -1, now, lcfg) == 0
                and loss_cooldown_left(ll, "XAGUSD", -1, now + 3 * 3600, lcfg) == 0
                and loss_cooldown_left(ll, "XAGUSD", -1, now, {"loss_cooldown_hours": 0}) == 0,
                f"{ll}")
            # --- günlük enstrüman kilidi: 2 stop ya da tek işlemde ≥20$ kayıp → o gün kilit ---
            from state import day_lock_reason, usd_at_001
            tlock = calendar.timegm((2026, 12, 28, 10, 0, 0, 0, 0, 0))
            dh = [
                {"instrument": "XAGUSD", "dir": -1, "r": -1.0, "closed_at": tlock - 7200,
                 "usd001": -12.0},
                {"instrument": "XAGUSD", "dir": -1, "r": -1.0, "closed_at": tlock - 3600,
                 "usd001": -11.0},
                {"instrument": "XAUUSD", "dir": -1, "r": -1.0, "closed_at": tlock - 3600,
                 "usd001": -25.5},
                {"instrument": "EURUSD", "dir": -1, "r": -1.0, "closed_at": tlock - 3600,
                 "usd001": -0.7},
                {"instrument": "GBPUSD", "dir": -1, "r": 0.5, "closed_at": tlock - 1800,
                 "usd001": 2.0},
            ]
            dcfg = {"day_max_stops": 2, "day_max_loss_usd": 20}
            chk("gunluk enstruman kilidi",
                day_lock_reason(dh, "XAGUSD", tlock, dcfg) is not None
                and day_lock_reason(dh, "XAUUSD", tlock, dcfg) is not None
                and day_lock_reason(dh, "EURUSD", tlock, dcfg) is None
                and day_lock_reason(dh, "GBPUSD", tlock, dcfg) is None
                and day_lock_reason(dh, "XAGUSD", tlock + 12 * 3600, dcfg) is None
                and day_lock_reason(dh, "XAGUSD", tlock,
                                    {"day_max_stops": 0, "day_max_loss_usd": 0}) is None
                and usd_at_001({"r": -1.0, "risk": 0.2, "point_value": 5000}) == -10.0,
                f"XAG={day_lock_reason(dh, 'XAGUSD', tlock, dcfg)} "
                f"XAU={day_lock_reason(dh, 'XAUUSD', tlock, dcfg)}")
            # --- kırılım nöbetçisi: dar kutu + hacimli güçlü mum kırılımı tetikler ---
            import breakout as bo_mod
            qbars = synth(140, 100.0, seed=9, trend=0.0)
            for k_ in range(len(qbars) - 13, len(qbars)):
                qbars[k_].update({"o": 100.0, "h": 100.15, "l": 99.85, "c": 100.0})
            qa = [x for x in atr(qbars, 14) if x]
            qatr = float(qa[-1])
            lb_ = qbars[-1]
            lb_.update({"o": 100.0, "c": 100.15 + 0.9 * qatr, "l": 99.95, "v": 5000.0})
            lb_["h"] = lb_["c"] + 0.1 * qatr
            qof = {"vol_ok": True, "rvol": 2.5, "cvd": [0.0] * len(qbars)}
            bres = bo_mod.detect(qbars, qof, lb_["c"], qatr, 1, 1, [], None, None, None,
                                 {"breakout": {"min_score": 40}}, 2)
            chk("kirilim nobetcisi tetik",
                bool(bres.get("triggered")) and bres.get("break_dir") == 1
                and float(bres.get("score") or 0) >= 20
                and bres.get("upper") is not None
                and float(bres.get("target_up") or 0) > float(bres.get("upper") or 0),
                f"score={bres.get('score')} trig={bres.get('triggered')} "
                f"dir={bres.get('break_dir')} why={bres.get('why')}")
            # --- yerel yapay zekâ modeli: ayrılabilir sentetik veride öğrenir ---
            import ai as ai_mod
            arows = []
            for i_ in range(30):
                arows.append({"id": f"W{i_}", "factors": [{"key": "trend", "points": 24, "max": 27}],
                              "score": 80, "grade": "A+", "setup": "SWEEP", "dir": 1,
                              "rr2": 2.5, "r": 0.5, "filled": True, "status": "FULL",
                              "closed_at": 1000 + i_})
                arows.append({"id": f"L{i_}", "factors": [{"key": "trend", "points": 4, "max": 27}],
                              "score": 50, "grade": "A", "setup": "MOMENTUM", "dir": -1,
                              "rr2": 1.8, "r": -1.0, "filled": True, "status": "SL",
                              "closed_at": 2000 + i_})
            amod = ai_mod.train(arows, now=1700000000)
            pw = ai_mod.predict(amod, arows[0])
            pl = ai_mod.predict(amod, arows[1])
            chk("ai modeli ogrenir",
                amod is not None and amod.get("n") == 60
                and pw is not None and pl is not None and pw > 0.6 and pl < 0.4,
                f"p_win={pw} p_loss={pl} n={amod.get('n') if amod else None}")
            # --- yerel AI koç notu: anahtarsız, ücretsiz, her zaman bir not üretir ---
            import ai_coach as ai_coach_mod
            lnote = ai_coach_mod.local_note(tempfile.gettempdir(), {}, now)
            chk("yerel ai koc notu",
                bool(lnote.get("ok")) and "Öneri" in str(lnote.get("text"))
                and lnote.get("source") == "local",
                str(lnote.get("text"))[:80])
            # gün sonu raporu zamanı: TR 23:50+ bugün, gece yarısından sonra dün, gündüz yok
            import watch as watch_mod
            old_root = watch_mod.ROOT
            try:
                watch_mod.ROOT = tempfile.mkdtemp(prefix="radar_rep_")
                t23 = calendar.timegm((2026, 12, 23, 20, 55, 0, 0, 0, 0))  # 23:55 TR
                t00 = calendar.timegm((2026, 12, 23, 21, 30, 0, 0, 0, 0))  # 00:30 TR (24 Aralık)
                t12 = calendar.timegm((2026, 12, 23, 9, 0, 0, 0, 0, 0))    # 12:00 TR
                d23 = watch_mod.report_day_due(t23)
                d24 = watch_mod.report_day_due(t00)
                d12 = watch_mod.report_day_due(t12)
                chk("gun sonu rapor zamani",
                    d23 == "2026-12-23" and d24 == "2026-12-23" and d12 is None,
                    f"{d23}/{d24}/{d12}")
            finally:
                watch_mod.ROOT = old_root
            # rapor "Hatalar ve çözümü": haber uyarısı doğru açıklamayı almalı (TradingView
            # fiyat kaynağı açıklaması değil — metin "TradingView takvimi" içeriyor)
            import daily_report as dr_mod
            fx = dr_mod._fix_for("haber: FF yanıt vermedi — TradingView takvimi kullanıldı (62 olay)")
            chk("rapor haber cozumu", "Haber takvimi" in fx and "TradingView fiyat" not in fx, fx[:70])
            # haber takvimi: önbellek uyarısı da doğru açıklanır; FF yedek JSON ayrıştırması
            fx2 = dr_mod._fix_for("haber: canlı takvim kaynakları yanıt vermedi — son önbellek kullanıldı (3 sa önce)")
            chk("rapor haber onbellek", "Haber takvimi" in fx2 and "TradingView fiyat" not in fx2, fx2[:70])
            from sources import _ff_events as ff_parse
            ffe = ff_parse([
                {"title": "Core PCE Price Index m/m", "country": "USD",
                 "date": "2026-12-23T08:30:00-05:00", "impact": "High",
                 "forecast": "0.2%", "previous": "0.3%"},
                {"title": "Low impact event", "country": "USD",
                 "date": "2026-12-23T09:00:00-05:00", "impact": "Low",
                 "forecast": "", "previous": ""},
            ])
            chk("haber ff ayristirma",
                len(ffe) == 1 and ffe[0]["impact"] == "high" and ffe[0]["country"] == "USD"
                and int(ffe[0]["t"]) == 1798032600,
                ffe)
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
    _res = run()
    print(json.dumps(_res, ensure_ascii=False, indent=1))
    # CI (GitHub Actions "Motor selftest" adımı) kırmızı olsun: test düşerse tarama başlamaz
    sys.exit(0 if _res.get("ok") else 1)
