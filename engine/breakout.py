"""Kırılım Nöbetçisi — ani kırılımları ÖNCEDEN fark eden sıkışma (squeeze) ölçümü.

Sıkışma dört bileşenle ölçülür (0–100 puan):
- Bollinger bant genişliği dip seviyelerde (oynaklık daralması),
- ATR daralması (son 14 bar ATR ortalamasının altında),
- son 12 mumun dar bir "kutu"da kalması,
- kritik seviyeye (kutu kenarı, önceki gün ucu, yuvarlak seviye, destek/direnç) yakınlık.
Ek iz: hacim kuruması ve CVD birikimi/dağılımı.

Çıktı sözlüğü:
- ready: puan eşiği aşıldı → sinyals.json "breakouts" listesinde ve "⏳ Kırılım hazırlığı"
  bildiriminde görünür (işlem değildir; tetik seviyesi ve hedefi yazar).
- triggered: son kapanmış H1 mumu kutuyu gövdesiyle ve hacimle aştı → plan kurgusu
  "KIRILIM" (sıkışma kırılımı) olur ve skip_setups filtresine takılmadan sinyal açabilir.
- upper/lower: kırılım tetik seviyeleri; target_up/target_down: ölçülmüş hareket hedefi
  (kutu yüksekliği kadar).
"""
from indicators import atr, bollinger


def _p(x):
    try:
        return float(x)
    except Exception:  # noqa: BLE001
        return None


def detect(h1_bars, of, price, atr_h1, d1_dir, h4_dir, levels, pdh, pdl, round_lvl,
           cfg=None, dec=2):
    out = {"ok": False, "score": 0, "ready": False, "triggered": False, "dir": 0,
           "upper": None, "lower": None, "target_up": None, "target_down": None,
           "why": []}
    try:
        bars = h1_bars or []
        price = _p(price)
        atr_h1 = _p(atr_h1)
        if len(bars) < 80 or not price or not atr_h1 or atr_h1 <= 0:
            return out
        closes = [float(b["c"]) for b in bars]
        mid, up, lo = bollinger(closes, 20, 2.0)
        bws = []
        for i in range(len(closes)):
            if mid[i] is None or up[i] is None or lo[i] is None or not mid[i]:
                continue
            bws.append((up[i] - lo[i]) / mid[i])
        if len(bws) < 60:
            return out
        last_bw = bws[-1]
        hist = bws[-120:]
        bw_pct = sum(1 for x in hist if x <= last_bw) / float(len(hist))
        atrs = atr(bars[-120:], 14)
        av = [x for x in atrs if x]
        if len(av) < 30:
            return out
        atr_now = float(av[-1])
        atr_avg = sum(av[-50:]) / float(len(av[-50:])) if av[-50:] else atr_now
        atr_ratio = atr_now / atr_avg if atr_avg else 1.0
        # kutu: son kapanmış mum hariç son 12 mumun aralığı (tetik mumu kutuyu aşar)
        box_bars = bars[-13:-1]
        if len(box_bars) < 6:
            return out
        box_hi = max(float(b["h"]) for b in box_bars)
        box_lo = min(float(b["l"]) for b in box_bars)
        box_h = box_hi - box_lo
        if box_h <= 0:
            return out
        tight = box_h <= 2.2 * atr_h1
        # hacim kuruması (yalnız gerçek hacim varsa)
        vols = [float(b.get("v") or 0.0) for b in bars]
        vol_dry = None
        if of is not None and of.get("vol_ok") and len(vols) >= 45:
            v10 = sum(vols[-11:-1]) / 10.0
            v30 = sum(vols[-41:-11]) / 30.0
            if v30 > 0:
                vol_dry = v10 / v30
        # CVD birikimi/dağılımı (son 24 bar)
        cvd_bias = 0
        if of is not None and of.get("vol_ok") and of.get("cvd") and len(of["cvd"]) >= 30:
            cv = of["cvd"]
            dv = float(cv[-1]) - float(cv[-24])
            avv = sum(vols[-24:]) / 24.0 if len(vols) >= 24 else 0.0
            if avv > 0:
                rel = dv / (avv * 24.0)
                if rel >= 0.06:
                    cvd_bias = 1
                elif rel <= -0.06:
                    cvd_bias = -1
        # kritik seviyeye yakınlık
        near_name, near_dist = None, 9.9
        cands = [("aralık direnci", box_hi), ("aralık desteği", box_lo)]
        if pdh:
            cands.append(("önceki gün yüksek", _p(pdh)))
        if pdl:
            cands.append(("önceki gün düşük", _p(pdl)))
        if round_lvl:
            cands.append(("yuvarlak seviye", _p(round_lvl)))
        for lv in (levels or [])[-10:]:
            lp = _p(lv.get("price") if isinstance(lv, dict) else lv)
            if lp:
                cands.append(("destek/direnç", lp))
        for nm, p_ in cands:
            if p_ and p_ > 0:
                dd = abs(price - float(p_)) / atr_h1
                if dd < near_dist:
                    near_dist, near_name = dd, nm
        near_ok = near_dist <= 0.5
        # --- sıkışma puanı ---
        score = 0.0
        why = []
        if bw_pct <= 0.15:
            score += 30
            why.append("Bollinger bantları çok dar (dip %15)")
        elif bw_pct <= 0.30:
            score += 20
            why.append("Bollinger bantları dar")
        elif bw_pct <= 0.45:
            score += 10
            why.append("Bant genişliği ortalamanın altında")
        if atr_ratio <= 0.75:
            score += 20
            why.append("ATR daralması belirgin")
        elif atr_ratio <= 0.90:
            score += 12
            why.append("ATR daralıyor")
        if tight:
            score += 15
            why.append("Son 12 mum dar kutuda")
        if near_ok:
            score += 15
            why.append(f"Kritik seviyeye yakın ({near_name})")
        if vol_dry is not None and vol_dry <= 0.8:
            score += 10
            why.append("Hacim kurudu (patlama öncesi)")
        if cvd_bias:
            score += 10
            why.append("CVD birikim gösteriyor" if cvd_bias > 0 else "CVD dağıtım gösteriyor")
        # yön eğilimi: önce D1+H4 uyumu, sonra tek başına D1/H4
        if d1_dir and h4_dir and int(d1_dir) == int(h4_dir):
            bias = 1 if int(d1_dir) > 0 else -1
        elif d1_dir:
            bias = 1 if int(d1_dir) > 0 else -1
        elif h4_dir:
            bias = 1 if int(h4_dir) > 0 else -1
        else:
            bias = 0
        # --- kırılım tetiği: son kapanmış mum kutuyu gövdesiyle ve hacimle aştı mı ---
        lb = bars[-1]
        lc, lop = float(lb["c"]), float(lb["o"])
        body = abs(lc - lop) / atr_h1
        vol_ok = True
        if of is not None and of.get("vol_ok") and of.get("rvol") is not None:
            rv = _p(of.get("rvol"))
            if rv is not None:
                vol_ok = rv >= 1.2
        trig_dir = 0
        if body >= 0.5 and vol_ok:
            if lc > box_hi:
                trig_dir = 1
            elif lc < box_lo:
                trig_dir = -1
        bcfg = (cfg or {}).get("breakout") or {}
        min_score = float(bcfg.get("min_score", 55) or 55)
        out = {
            "ok": True,
            "score": int(round(min(100.0, score))),
            "ready": score >= min_score,
            "dir": bias,
            "upper": round(box_hi, dec),
            "lower": round(box_lo, dec),
            "target_up": round(box_hi + box_h, dec),
            "target_down": round(box_lo - box_h, dec),
            "bw_pct": round(bw_pct, 2),
            "atr_ratio": round(atr_ratio, 2),
            "tight": bool(tight),
            "near": near_name if near_ok else None,
            "vol_dry": round(vol_dry, 2) if vol_dry is not None else None,
            "cvd": cvd_bias,
            "triggered": bool(trig_dir),
            "break_dir": trig_dir,
            "why": why[:4],
        }
        return out
    except Exception:  # noqa: BLE001
        return out
