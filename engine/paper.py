#!/usr/bin/env python3
"""Kâğıt (paper) hesap — sabit lotlu, gerçek fiyatlarla canlı simülasyon.

Ne yapar
- Motorun ürettiği herbir sinyal (config `paper.symbols`, varsayılan XAUUSD) kâğıt
  işleme dönüşür: `paper.account_size` (varsayılan 5000$) hesap, `paper.lots`
  (varsayılan 0.01) sabit lot.
- Olaylar **birebir canlı sinyalden** kopyalanır: sinyal ne zaman dolduysa, hangi
  TP'ye değdiyse, SL nerede olduysa aynı sırayla ve aynı fiyatla işlenir (kâğıt
  hesap kendi başına mum okumaz; `state/signals.json`'daki sinyalin durumunu izler).
- Para matematigi: P&L = (çıkış − giriş) × yön × lot × sözleşme büyüklüğü
  (XAUUSD `point_value` = 100 → 0.01 lot = 1 ons). Kısmi çıkışlar motorun `exits.portions`
  ayarıyla uygulanır (varsayılan %30 / %40 / %30; tek hedef [1.0, 0.0, 0.0] ise tüm pozisyon
  TP1'de kapanır). 0.01 lotun %30'u = 0.003 lot; broker'da 0.01 altı lot yoktur, bu yüzden
  kısmi paylar **sanal** hesaplanır ve panelde yazar).
- Her olay için ntfy bildirimi gider (giriş doldu, TP1/2/3, SL, süre dolumu, iptal).
- Çıktı: `state/paper.json` → hesap (başlangıç/bakiye/özkaynak), açık işlem, kapanan
  işlemler, olay günlüğü ve istatistikler.
"""
import time

from util import fmt_num
from notify import ntfy_publish, telegram_send

PORTIONS = [0.30, 0.40, 0.30]
HOUR = 3600


def cfg_of(cfg):
    return cfg.get("paper") or {}


def default(cfg):
    p = cfg_of(cfg)
    start = float(p.get("account_size", 5000) or 5000)
    return {
        "updated": 0, "started": 0,
        "account": {
            "start": start, "balance": start, "equity": start, "float": 0.0,
            "lots": float(p.get("lots", 0.01) or 0.01),
            "leverage": int(p.get("leverage", 100) or 100),
            "symbols": list(p.get("symbols") or ["XAUUSD"]),
            "currency": "USD",
        },
        "open": [], "trades": [], "events": [],
        "stats": {"n": 0, "wins": 0, "losses": 0, "be": 0, "pnl": 0.0,
                  "gross_win": 0.0, "gross_loss": 0.0, "best": 0.0, "worst": 0.0,
                  "risk_sum": 0.0},
    }


def _pnl(entry, price, d, lots, pv, div=1.0):
    """P&L (USD). `div`: kotasyon para birimi USD değilse (ör. USDJPY → JPY) fiyat çarpanı
    (backtest'teki `pnl_div == "price"` kuralıyla aynı: fiyat farkı işlem fiyatına bölünür)."""
    return (float(price) - float(entry)) * int(d) * float(lots) * float(pv) / (float(div) or 1.0)


def _div_of(t):
    """İşlemin USD çevrim böleni: JPY kotasyonlu paritede giriş fiyatı, diğerlerinde 1."""
    if str(t.get("pnl_div") or "") == "price":
        try:
            return float(t.get("entry") or 0.0) or 1.0
        except Exception:  # noqa: BLE001
            return 1.0
    return 1.0


def _tp_note(portions, i, tp1_close=False):
    """TP kademesi notu: TP1'de kırılım riskiyle tam kapanış / kısmi kâr + SL girişe.

    Paylar motorun `exits.portions` ayarından gelir (varsayılan %30/%40/%30; tek hedef
    [1.0, 0.0, 0.0] olabilir). Not paylara göre yazılır:
    TP1'de tüm pozisyon kapanıyorsa "işlem kapandı"; kısmi kârda "SL girişe çekildi"."""
    try:
        por = [float(x) for x in (portions or PORTIONS)]
        tot = sum(por[:i + 1])
    except Exception:  # noqa: BLE001
        tot = 0.0
    if tp1_close:
        return " — işlem kapatıldı (kırılım riski)"
    if tot >= 0.999:
        return " — işlem kapandı"
    if i == 0:
        return " — SL girişe çekildi"
    if i == 1:
        return " — SL TP1'e"
    return " — kalan yok"


def money(x):
    """Türkçe dolar biçimi: 5.012,34 $"""
    try:
        return fmt_num(float(x), 2) + " $"
    except Exception:  # noqa: BLE001
        return str(x)


def _new_trade(sig, a, now):
    pv = float(sig.get("point_value") or 100)
    lots = float(a["lots"])
    entry = float(sig["entry"])
    sl = float(sig["sl"])
    pnl_div = sig.get("pnl_div") or None
    div = entry if str(pnl_div or "") == "price" else 1.0
    tps = []
    for i, t in enumerate((sig.get("tps") or [])[:3]):
        tps.append({"label": t.get("label") or f"TP{i + 1}", "price": float(t["price"]),
                    "r": t.get("r"), "portion": PORTIONS[i]})
    return {
        "id": "P-" + str(sig.get("id")), "signal_id": sig.get("id"),
        "instrument": sig.get("instrument"), "name": sig.get("name"), "tv": sig.get("tv"),
        "dir": int(sig["dir"]), "dir_label": "LONG" if int(sig["dir"]) > 0 else "SHORT",
        "grade": sig.get("grade"), "score": sig.get("score"), "setup": sig.get("setup"),
        "lots": lots, "point_value": pv, "pnl_div": pnl_div, "decimals": int(sig.get("decimals") or 2),
        "entry": entry, "sl": sl, "invalid": float(sig.get("invalid") or 0), "tps": tps,
        "risk_px": abs(entry - sl),
        "risk_usd": round(abs(entry - sl) * lots * pv / div, 2),
        "created_at": int(sig.get("created_at") or now), "expires_at": int(sig.get("expires_at") or 0),
        "status": "PENDING", "stage": 0, "filled": False, "filled_at": None,
        "pnl": 0.0, "closed": False, "closed_at": None, "exit": None,
        "cur_price": None, "float_usd": 0.0, "r": None,
        "mf_r": 0.0, "ma_r": 0.0, "mf_usd": 0.0, "ma_usd": 0.0,
        "events": [],
    }


def _sync_trade(t, sig, now, out):
    """Kâğıt işlemi canlı sinyalin durumuna göre ilerletir (olaylar birebir)."""
    d = t["dir"]
    lots = t["lots"]
    pv = t["point_value"]
    div = _div_of(t)
    entry = t["entry"]
    # 1) giriş dolumu
    if not t["filled"] and sig.get("filled"):
        t["filled"] = True
        t["filled_at"] = int(sig.get("filled_at") or now)
        t["status"] = "FILLED"
        out.append({"kind": "FILLED", "t": t["filled_at"], "price": entry, "pnl": 0.0,
                    "text": f"Giriş doldu @ {fmt_num(entry, t['decimals'])} · {t['lots']} lot"})
    # 2) TP'ler (sinyalin ulaştığı kademeye kadar)
    sstage = int(sig.get("stage") or 0)
    if sstage > 0 and not t["filled"]:
        sstage = 0  # giriş dolmadan TP görüldüyse işlem açılmaz (MISSED)
    tp1_close = str(sig.get("tp1_exit") or "") == "close"
    while t["stage"] < min(sstage, 3):
        i = t["stage"]
        price = t["tps"][i]["price"]
        por_now = t.get("portions") or PORTIONS
        portion = float(por_now[i])
        if i == 0 and tp1_close:
            # TP1'de kırılım riskiyle tam kapanış: kalan paylar da TP1'den kapanır
            portion = round(1.0 - sum(float(x) for x in por_now[:i]), 6)
            t["_tp1_full"] = True
        pnl_p = round(_pnl(entry, price, d, lots * portion, pv, div), 2)
        t["pnl"] = round(t["pnl"] + pnl_p, 2)
        t["stage"] = i + 1
        t["status"] = f"TP{i + 1}"
        note = _tp_note(por_now, i, tp1_close=(i == 0 and tp1_close))
        out.append({"kind": f"TP{i + 1}", "t": int(sig.get("closed_at") or now) if i == 2 else now,
                    "price": price, "pnl": pnl_p, "portion": portion, "note": note,
                    "text": f"{t['tps'][i]['label']} %{int(round(portion * 100))} kapatıldı @ "
                            f"{fmt_num(price, t['decimals'])}{note}"})
        t["events"].append({"t": now, "kind": f"TP{i + 1}", "price": price, "pnl": pnl_p,
                           "portion": portion, "note": note})
    # 3) kapanış
    st = sig.get("status")
    if st in ("TP3", "FULL", "SL", "EXPIRED", "INVALID", "MISSED") and not t["closed"]:
        ct = int(sig.get("closed_at") or now)
        if st in ("INVALID", "MISSED"):
            t["status"] = st
            t["closed"] = True
            t["closed_at"] = ct
            out.append({"kind": st, "t": ct, "price": None, "pnl": 0.0,
                        "text": "Kurgu bozuldu, işlem açılmadı" if st == "INVALID"
                                else "Giriş dolmadan TP1 görüldü, işlem açılmadı"})
        elif st in ("TP3", "FULL"):
            # TP olayı yukarıdaki TP döngüsünde yazıldı; burada kalan pay (varsa) çıkıştan
            # kapatılır ve kapanış işaretlenir (TP1 kırılım kapanışında pay zaten %100'dü)
            t["status"] = st
            st_i = min(2, max(0, int(t.get("stage") or 1) - 1))
            exitp = float(t["tps"][st_i]["price"]) if t.get("tps") else entry
            rem = 1.0 - sum((t.get("portions") or PORTIONS)[:t["stage"]])
            if rem > 1e-9 and not t.get("_tp1_full"):
                pnl_r = round(_pnl(entry, exitp, d, lots * rem, pv, div), 2)
                t["pnl"] = round(t["pnl"] + pnl_r, 2)
            t.pop("_tp1_full", None)
            t["exit"] = exitp
            t["closed"] = True
            t["closed_at"] = ct
        elif not t["filled"]:
            t["status"] = st
            t["closed"] = True
            t["closed_at"] = ct
            out.append({"kind": st, "t": ct, "price": None, "pnl": 0.0,
                        "text": "Giriş dolmadan süre doldu"})
        else:
            exitp = float(sig.get("exit") if sig.get("exit") is not None else entry)
            rem = 1.0 - sum((t.get("portions") or PORTIONS)[:t["stage"]])
            pnl_p = round(_pnl(entry, exitp, d, lots * rem, pv, div), 2) if rem > 1e-9 else 0.0
            t["pnl"] = round(t["pnl"] + pnl_p, 2)
            t["exit"] = exitp
            t["status"] = st
            t["closed"] = True
            t["closed_at"] = ct
            remaining_txt = f"Kalan %{int(round(rem * 100))} kapatıldı @ {fmt_num(exitp, t['decimals'])}" \
                if rem > 1e-9 else "Kalan yok"
            out.append({"kind": st, "t": ct, "price": exitp, "pnl": pnl_p,
                        "text": ("STOP · " if st == "SL" else "Süre doldu · ") + remaining_txt})
    # 4) tepe/dip (MFE/MAE — sinyalden R olarak gelir)
    if sig.get("mf_r") is not None:
        t["mf_r"] = round(float(sig.get("mf_r") or 0.0), 3)
        t["ma_r"] = round(float(sig.get("ma_r") or 0.0), 3)


def _bump(stats, t):
    """İstatistiğe ekler — yalnızca girişi dolmuş (gerçekten açılmış) işlemler sayılır;
    girişi dolmadan kaçan/iptal olan sinyaller (MISSED/INVALID) kapanan işlem değildir
    (eskiden "başabaş" olarak sayılıp kapanan işlem sayısını şişiriyordu)."""
    if t.get("filled") is False:
        return
    stats["n"] = int(stats.get("n", 0)) + 1
    pnl = float(t.get("pnl") or 0.0)
    stats["pnl"] = round(float(stats.get("pnl", 0.0)) + pnl, 2)
    stats["risk_sum"] = round(float(stats.get("risk_sum", 0.0)) + float(t.get("risk_usd") or 0.0), 2)
    r = (pnl / t["risk_usd"]) if t.get("risk_usd") else 0.0
    if r > 0.05:
        stats["wins"] = int(stats.get("wins", 0)) + 1
        stats["gross_win"] = round(float(stats.get("gross_win", 0.0)) + pnl, 2)
    elif r < -0.05:
        stats["losses"] = int(stats.get("losses", 0)) + 1
        stats["gross_loss"] = round(float(stats.get("gross_loss", 0.0)) + abs(pnl), 2)
    else:
        stats["be"] = int(stats.get("be", 0)) + 1
    stats["best"] = round(max(float(stats.get("best", 0.0)), pnl), 2)
    stats["worst"] = round(min(float(stats.get("worst", 0.0)), pnl), 2)
    n = max(1, stats["n"])
    stats["win_rate"] = round(int(stats.get("wins", 0)) / n, 3)
    stats["profit_factor"] = (round(float(stats.get("gross_win", 0.0)) /
                                    float(stats.get("gross_loss", 1e-9)), 2)
                               if float(stats.get("gross_loss", 0.0)) > 0 else None)


def _tps_line(t):
    """TP1 · TP2 · TP3 (kâğıt işlemin plan hedefleri; yoksa boş)."""
    dec = int(t.get("decimals") or 2)
    parts = []
    for i, tp in enumerate((t.get("tps") or [])[:3]):
        try:
            lab = tp.get("label") or ("TP" + str(i + 1))
            parts.append(f"{lab} {fmt_num(tp.get('price'), dec)}")
        except Exception:  # noqa: BLE001
            continue
    return " · ".join(parts)


def _trade_line(t, grade=False):
    """Kâğıt bildirim satırı: enstrüman/yön/lot · giriş · SL, altında TP1 · TP2 · TP3."""
    dec = int(t.get("decimals") or 2)
    line = f"{t['instrument']} {t['dir_label']} {t['lots']} lot"
    if grade and t.get("grade"):
        line += f" · {t['grade']}"
    line += f" · giriş {fmt_num(t['entry'], dec)} · SL {fmt_num(t['sl'], dec)}"
    tps_txt = _tps_line(t)
    if tps_txt:
        line += "\n" + tps_txt
    return line


def _notify(cfg, pp, ev, diag):
    a = pp["account"]
    kind = ev["kind"]
    title_map = {
        "SIGNAL": "📄 Kâğıt: yeni sinyal açıldı",
        "FILLED": "📄 Kâğıt: giriş doldu",
        "SL": "📄 Kâğıt: STOP oldu",
        "EXPIRED": "📄 Kâğıt: süre doldu",
        "INVALID": "📄 Kâğıt: kurgu bozuldu",
        "MISSED": "📄 Kâğıt: giriş dolmadan TP1",
        "START": "📄 Kâğıt hesap başlatıldı",
    }
    inst_txt = str(ev.get("instrument") or ", ".join(a.get("symbols") or []))
    if kind in ("TP1", "TP2", "TP3"):
        # başlık paya göre: "TP1 (%100) — işlem kapandı" (eskiden sabit "%30 — SL başabaşa")
        portion = ev.get("portion")
        ptxt = (" (%" + str(int(round(float(portion) * 100))) + ")") if portion is not None else ""
        title = "📄 Kâğıt: " + kind + ptxt + (ev.get("note") or "") + " · " + inst_txt
    else:
        title = title_map.get(kind, kind) + " · " + inst_txt
    prio = {"SL": 4, "TP3": 4, "FILLED": 3, "TP1": 3, "TP2": 3}.get(kind, 2)
    lines = [f"Hesap: {money(a.get('start', 0))} · sabit {a.get('lots')} lot · {', '.join(a.get('symbols') or [])}"]
    if ev.get("trade_line"):
        lines.append(ev["trade_line"])
    if ev.get("text"):
        lines.append(ev["text"])
    if ev.get("kind") not in ("SIGNAL", "START"):
        lines.append(f"İşlem sonucu: {money(ev.get('pnl', 0.0))} · Bakiye {money(a.get('balance', 0))} · "
                     f"Özkaynak {money(a.get('equity', 0))}")
    # başlıkta zaten 📄 var; ntfy etiketi de emoji eklediği için "📄 📄" görünüyordu → etiketsiz
    res = ntfy_publish(cfg, title, "\n".join(lines), priority=prio, tags=None,
                       click=cfg.get("dashboard_url"))
    if diag is not None:
        diag.setdefault("notifications", []).append(
            {"kind": "paper_" + str(kind), "id": ev.get("trade_id"), "ok": res.get("ok"),
             "status": res.get("status"),
             "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, title + "\n" + "\n".join(lines))
        if diag is not None:
            diag["notifications"].append({"kind": "telegram_paper_" + str(kind),
                                          "id": ev.get("trade_id"), "ok": tr.get("ok")})


def _fix_legacy_div(pp):
    """Eski kâğıt hesapta JPY kotasyonlu işlemler (USDJPY) JPY kârı USD sanılmıştı.

    Backtest `pnl_div: price` kuralını uygular ama canlı kâğıt hesap uygulamıyordu →
    USDJPY kâğıt işlemleri ~161 kat büyük görünüyordu (ör. 25 pip SL −250 $ yerine −1,55 $).
    Bir kez düzeltir: para alanları giriş fiyatına bölünür, istatistikler yeniden kurulur."""
    if pp.get("usd_div_fixed"):
        return
    trades = pp.get("trades") or []
    by_id = {t.get("id"): t for t in trades}
    fixed_any = False
    for t in trades:
        legacy_jpy = str(t.get("instrument") or "").upper() == "USDJPY"
        if t.get("usd_fixed") or (str(t.get("pnl_div") or "") != "price" and not legacy_jpy):
            continue
        entry = float(t.get("entry") or 0.0)
        if entry <= 0:
            continue
        for k in ("risk_usd", "pnl", "mf_usd", "ma_usd", "float_usd"):
            if t.get(k) is not None:
                t[k] = round(float(t.get(k)) / entry, 2)
        t["pnl_div"] = "price"
        t["usd_fixed"] = True
        fixed_any = True
    if fixed_any:
        for ev in pp.get("events") or []:
            tid = ev.get("trade_id")
            t = by_id.get(tid) if tid else None
            if not t or t.get("pnl_div") != "price" or ev.get("usd_fixed"):
                continue
            entry = float(t.get("entry") or 0.0)
            if entry > 0 and ev.get("pnl") is not None:
                ev["pnl"] = round(float(ev.get("pnl")) / entry, 2)
            ev["usd_fixed"] = True
        st = {"n": 0, "wins": 0, "losses": 0, "be": 0, "pnl": 0.0, "gross_win": 0.0,
              "gross_loss": 0.0, "best": 0.0, "worst": 0.0, "risk_sum": 0.0,
              "win_rate": 0, "profit_factor": None}
        for t in trades:
            _bump(st, t)
        pp["stats"] = st
    pp["usd_div_fixed"] = True


def sync(pp, cfg, live, markets, now, diag=None, send=True):
    """Kâğıt hesabı canlı sinyallerle senkronize eder.

    pp: state/paper.json içeriği (dict, yerinde güncellenir)
    live: {sinyal_id: sinyal} — bu taramadaki aktif + yeni + kapanan sinyaller
    markets: {enstrüman: {"price": ...}} — açık işlemin anlık kârı için"""
    p = cfg_of(cfg)
    if not p.get("enabled", False):
        return pp
    a = pp.setdefault("account", {})
    a["start"] = float(p.get("account_size", 5000) or 5000)
    a["lots"] = float(p.get("lots", 0.01) or 0.01)
    a["leverage"] = int(p.get("leverage", 100) or 100)
    a["symbols"] = list(p.get("symbols") or ["XAUUSD"])
    symbols = set(a["symbols"])
    pp.setdefault("stats", {})
    pp.setdefault("events", [])
    pp.setdefault("open", [])
    pp.setdefault("trades", [])
    _fix_legacy_div(pp)
    if not pp.get("stats_filled_only"):
        # eski istatistik girişi dolmamış sinyalleri de (başabaş) sayıyordu → bir kez
        # yalnızca dolmuş işlemlerden yeniden kur
        st0 = {"n": 0, "wins": 0, "losses": 0, "be": 0, "pnl": 0.0, "gross_win": 0.0,
               "gross_loss": 0.0, "best": 0.0, "worst": 0.0, "risk_sum": 0.0,
               "win_rate": 0, "profit_factor": None}
        for t_ in pp["trades"]:
            _bump(st0, t_)
        pp["stats"] = st0
        pp["stats_filled_only"] = True
    if not pp.get("started"):
        pp["started"] = now
        start_ev = {"t": now, "kind": "START", "instrument": ",".join(a["symbols"]),
                    "text": f"Kâğıt hesap başlatıldı: {money(a['start'])} · {a['lots']} lot · "
                            f"{', '.join(a['symbols'])}"}
    else:
        start_ev = None
    by_sig = {t.get("signal_id"): t for t in pp["open"] + pp["trades"]}
    new_events = [start_ev] if start_ev else []
    for sid, sig in live.items():
        if sig.get("instrument") not in symbols:
            continue
        t = by_sig.get(sid)
        if t is None:
            t = _new_trade(sig, a, now)
            pp["open"].append(t)
            by_sig[sid] = t
            new_events.append({"kind": "SIGNAL", "t": now, "trade_id": t["id"], "instrument": t["instrument"],
                               "price": t["entry"], "pnl": 0.0,
                               "trade_line": _trade_line(t, grade=True),
                               "text": "Sinyal kâğıt hesaba alındı; giriş/SL/TP seviyeleri canlı sinyalle aynı."})
        if not t["closed"]:
            # kâğıt işlem seviyelerini canlı sinyalle hizalı tut (eski planla açılmışsa da güncellenir)
            if sig.get("tps"):
                for i_ in range(min(3, len(t["tps"]), len(sig["tps"]))):
                    t["tps"][i_]["price"] = float(sig["tps"][i_]["price"])
                    t["tps"][i_]["r"] = sig["tps"][i_].get("r")
                    por_i = sig["tps"][i_].get("portion")
                    if por_i is not None:
                        t["tps"][i_]["portion"] = float(por_i)
            if sig.get("portions"):
                t["portions"] = list(sig["portions"])
            before = len(new_events)
            _sync_trade(t, sig, now, new_events)
            for ev in new_events[before:]:
                ev.setdefault("trade_id", t["id"])
                ev.setdefault("instrument", t["instrument"])
                ev.setdefault("trade_line", _trade_line(t))
    # kapananları taşı
    still = []
    for t in pp["open"]:
        if t.get("closed"):
            rs = float(t.get("risk_usd") or 0.0)
            t["r"] = round(float(t.get("pnl") or 0.0) / rs, 3) if rs > 0 else 0.0
            t["mf_usd"] = round(float(t.get("mf_r") or 0.0) * rs, 2)
            t["ma_usd"] = round(float(t.get("ma_r") or 0.0) * rs, 2)
            t["duration_h"] = round(max(0, int(t.get("closed_at") or now) - int(t.get("created_at") or now)) / HOUR, 1)
            t.pop("events", None)
            _bump(pp["stats"], t)
            pp["trades"].append(t)
        else:
            still.append(t)
    pp["open"] = still
    pp["trades"] = pp["trades"][-200:]
    # olay günlüğü + bildirim
    for ev in new_events:
        ev["t"] = int(ev.get("t") or now)
        pp["events"].append(ev)
    pp["events"] = pp["events"][-300:]
    # bakiye / özkaynak
    bal = float(a["start"]) + sum(float(t.get("pnl") or 0.0) for t in pp["trades"])
    flt = 0.0
    for t in pp["open"]:
        mk = markets.get(t["instrument"]) or {}
        px = mk.get("price")
        if px and t.get("filled"):
            rem = 1.0 - sum((t.get("portions") or PORTIONS)[:int(t.get("stage") or 0)])
            t["cur_price"] = px
            t["float_usd"] = round(_pnl(t["entry"], px, t["dir"], t["lots"] * rem,
                                       t["point_value"], _div_of(t)), 2) \
                if rem > 1e-9 else 0.0
            flt += float(t["float_usd"])
        else:
            t["float_usd"] = 0.0
    a["balance"] = round(bal, 2)
    a["float"] = round(flt, 2)
    a["equity"] = round(bal + flt, 2)
    a["open_count"] = len(pp["open"])
    pv_any = 100
    if pp["open"]:
        pv_any = int(pp["open"][0].get("point_value") or 100)
    elif pp["trades"]:
        pv_any = int(pp["trades"][-1].get("point_value") or 100)
    a["note"] = ("Kısmi paylar sanal: 0.01 lotun %30'u = 0.003 lot (broker'da 0.01'in altı lot yok). "
                 f"1 lot = {pv_any} birim · kaldıraç 1:{a['leverage']} · P&L spread/komisyon hariçtir.")
    por_any = None
    for _t in pp["open"] + pp["trades"][-1:]:
        if isinstance(_t, dict) and isinstance(_t.get("portions"), list):
            por_any = _t.get("portions")
    if por_any is not None:
        try:
            _nz = sum(1 for x_ in por_any[:3] if float(x_ or 0.0) > 1e-9)
        except Exception:  # noqa: BLE001
            _nz = 3
        if _nz <= 1:
            a["note"] = ("Tek hedef: tüm pozisyon TP1'de kapanır (0.01 lot sabit; kısmi pay yok). "
                         f"1 lot = {pv_any} birim · kaldıraç 1:{a['leverage']} · P&L spread/komisyon hariçtir.")
    pp["updated"] = now
    if send and new_events:
        for ev in new_events:
            if ev.get("kind") == "SIGNAL" and not p.get("notify_signals", False):
                continue
            if ev.get("kind") == "FILLED" and not p.get("notify_filled", False):
                continue  # kâğıt girişi bildirimi istenmiyor ("giriş doldu" bidaha gelmesin)
            try:
                _notify(cfg, pp, ev, diag)
            except Exception as e:  # noqa: BLE001
                if diag is not None:
                    diag.setdefault("errors", []).append("kagit bildirim: " + repr(e)[:120])
    return pp
