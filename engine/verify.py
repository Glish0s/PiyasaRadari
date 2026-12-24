"""Grafik doğrulama — her 5 dakikalık taramada sinyalleri yeniden ölçüp düzeltir.

- Açık sinyaller her taramada **karar anından itibaren baştan ölçülür** (`replay_open`):
  TradingView anlık fiyatı + 15 dakikalık barlar giriş/SL/TP1-3 seviyeleriyle kıyaslanır;
  dolum, TP1-3, SL, MFE/MAE ve en iyi fiyat tazelenir. Panelde eksik kalmış seviye (ör.
  TP1'e değmiş ama hâlâ "Pozisyon açık" görünen) yakalanırsa sinyal güncellenir, yeni
  olaylar bildirilir; kontrol grafiği `state/snaps/<id>-kontrol.png` her taramada tazelenir.
- Son ~36 saatte kapanmış sinyaller (history.jsonl — kalıcı kayıt) 15 dakikalık barlarla
  **baştan simüle edilir**: fiyat önce TP'ye mi SL'ye mi değmiş? Kayıtlı sonuç (status/R)
  farklıysa (ör. TP önce vurulmuş ama "SL" yazılmışsa) kayıt düzeltilir:
  history.jsonl + performance.history güncellenir, sonuç grafiği yeniden çizilir,
  istatistikler (stats/by_*/equity/history) yeniden hesaplanır ve "✏️ Sonuç düzeltildi"
  bildirimi gider (kayıt başına bir kez; `corrected` alanı).

Not: TP seviyeleri eski kayıtta yoksa giriş/SL + çıkış ayarından türetilir (yaklaşık).
Öğrenme ağırlıkları yeniden eğitilmez; yalnız istatistik/geçmiş/grafik düzeltilir.
"""
import os

from util import read_jsonl, append_jsonl
from state import simulate_signal, recompute_perf
from sources import fine_bars
import notify
import snapshot

HOUR = 3600

PLAIN_OUTCOME = {
    "FULL": "TP1 hedefi (tam kâr)",
    "TP1": "TP1 kısmi kâr",
    "TP2": "TP2 kısmi kâr",
    "TP3": "TP3 hedefi",
    "SL": "Stop",
    "EXPIRED": "Süre doldu",
    "MISSED": "Kaçırıldı",
    "INVALID": "İptal",
}


def _plain(st):
    return PLAIN_OUTCOME.get(str(st or ""), str(st or ""))


# baştan ölçümde sinyalden kopyalanacak durum alanları (sıra `seq` main'de eklenir)
STATE_KEYS = ("status", "stage", "filled", "filled_at", "closed_at", "exit", "r",
              "last_bar_t", "best_px", "be_moved", "cur_sl", "tp1_exit", "mf_r", "ma_r", "fine_on")


def _seq_kinds(v):
    return [k for k in str(v or "").split(">") if k]


def fresh_state(sig, c_at):
    """Sinyali karar anındaki hâline döndürür (kopya) — baştan ölçüm için.

    Piyasa girişi anında doludur (`FILLED`); limit girişte girişin dolması beklenir."""
    s = dict(sig)
    s["status"] = "ACTIVE"
    s["stage"] = 0
    s["r"] = None
    s["exit"] = None
    s["closed_at"] = None
    s["last_bar_t"] = c_at
    s["best_px"] = None
    s["be_moved"] = False
    s["cur_sl"] = None
    s["tp1_exit"] = None
    s["mf_r"] = 0.0
    s["ma_r"] = 0.0
    s["fine_on"] = False
    s["seq"] = None
    if str(s.get("entry_type") or "") == "market":
        s["filled"] = True
        s["filled_at"] = c_at
        s["status"] = "FILLED"
    else:
        s["filled"] = False
        s["filled_at"] = None
    return s


def _replay(s, h1, price, now, fine=None, live=None):
    """Baştan ölçüm simülasyonu: piyasa girişli sinyalde dolum olayı başta sayılır
    (sıra kaydı `FILLED>...` olsun diye). Döner: [(kind, t)]"""
    ev = simulate_signal(s, h1 or [], price, now, fine=fine, live=live)
    if str(s.get("entry_type") or "") == "market":
        ev = [("FILLED", int(s.get("filled_at") or s.get("created_at") or now))] + list(ev)
    return ev


def replay_open(sig, h1, price, now, fine, live=None):
    """Açık sinyali karar anından itibaren 15 dk yoluyla (varsa canlı fiyatla) baştan ölçer.

    Kapanmış kayıtlardaki gibi: saklanan sıra (`seq`) yeni ölçümün başıysa sinyalin durumu
    yerinde tazelenir (dolum, TP1-3, SL, MFE/MAE, en iyi fiyat) ve **yalnız yeni olaylar**
    döner; sıra kaydını çağıran (main) ekler. İnce barlar sinyalin başlangıcını kapsamıyorsa
    ya da saklanan sıra yeni ölçümle uyuşmuyorsa (ör. canlı fiyatla görülen ama 15 dk
    barında olmayan TP) saklanan korunur, eski artımlı ilerletme yapılır.

    Döner: [(kind, t)] — yalnız yeni olaylar."""
    c_at = int(sig.get("created_at") or 0)
    old_kinds = _seq_kinds(sig.get("seq"))
    if fine and c_at and int(fine[0]["t"]) <= c_at + 900:
        s_ = fresh_state(sig, c_at)
        ev_all = _replay(s_, h1, price, now, fine=fine, live=live)
        new_kinds = [k for k, _ in ev_all]
        if new_kinds[:len(old_kinds)] == old_kinds:
            for k_ in STATE_KEYS:
                if k_ in s_:
                    sig[k_] = s_.get(k_)
            return ev_all[len(old_kinds):]
    return simulate_signal(sig, h1 or [], price, now, fine=fine, live=live)


def verify_closed(root, cfg, watchlist, markets, perf, now, diag=None):
    """Kapanmış sinyalleri 15 dk yoluyla baştan ölçer; yanlış kaydı düzeltir.

    Döner: düzeltilen kayıt sayısı."""
    hist_path = os.path.join(root, "state", "history.jsonl")
    recs = read_jsonl(hist_path)
    if not recs:
        return 0
    latest = {}
    for rec in recs:
        if isinstance(rec, dict) and rec.get("id"):
            latest[rec["id"]] = rec
    wl = {}
    for w in watchlist or []:
        if isinstance(w, dict) and w.get("id"):
            wl[w["id"]] = w
    sb = (cfg.get("snap_base")
          or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/").rstrip("/") + "/"
    ex_ = cfg.get("exits") or {}
    fixed = 0
    for rid, rec in list(latest.items()):
        try:
            if rec.get("r") is None or not rec.get("filled"):
                continue
            closed_at = int(rec.get("closed_at") or 0)
            if not closed_at or now - closed_at > 36 * HOUR:
                continue
            if rec.get("corrected"):
                continue  # kayıt başına bir kez düzeltilir
            iid = rec.get("instrument")
            mk = (markets or {}).get(iid)
            if not mk or not mk.get("h1"):
                continue
            inst = wl.get(iid) or {"id": iid, "tv": rec.get("tv"), "group": rec.get("group")}
            fine = []
            try:
                off = float((mk.get("log") or {}).get("basis_offset") or 0.0)
                fine = fine_bars(inst, now, prefer=mk.get("source"), offset=off)
            except Exception:  # noqa: BLE001
                fine = []
            if not fine:
                continue
            c_at = int(rec.get("created_at") or 0)
            if not c_at or fine[0]["t"] > c_at + 900:
                continue  # ince barlar işlem penceresini kapsamıyor (çok eski kayıt)
            s = fresh_state(rec, c_at)
            # simülasyonu baştan kur: karar anından itibaren 15 dk yoluyla ilerlet
            tps_ = s.get("tps")
            ok_tps = (isinstance(tps_, list) and len(tps_) >= 3
                      and isinstance(tps_[0], dict) and tps_[0].get("price"))
            if not ok_tps:
                # eski kayıtta TP yok: giriş/SL + çıkış ayarından türet (yaklaşık)
                d_ = int(s.get("dir") or 1)
                ent_ = float(s.get("entry") or 0)
                sl_ = float(s.get("sl") or 0)
                rk_ = abs(ent_ - sl_)
                s["tps"] = [
                    {"label": "TP1", "price": round(ent_ + d_ * rk_ * float(ex_.get("tp1_r", 0.5) or 0.5), 6),
                     "r": float(ex_.get("tp1_r", 0.5) or 0.5), "portion": 0.3},
                    {"label": "TP2", "price": round(ent_ + d_ * rk_ * float(ex_.get("tp2_r", 2.0) or 2.0), 6),
                     "r": float(ex_.get("tp2_r", 2.0) or 2.0), "portion": 0.4},
                    {"label": "TP3", "price": round(ent_ + d_ * rk_ * float(ex_.get("tp3_r", 3.2) or 3.2), 6),
                     "r": float(ex_.get("tp3_r", 3.2) or 3.2), "portion": 0.3},
                ]
                if not isinstance(s.get("portions"), list) or len(s.get("portions")) < 3:
                    s["portions"] = [0.3, 0.4, 0.3]
            # 15 dk yolunu yalnız kapanış anına kadar kullan (sonraki barlar karışmasın):
            # "fiyat önce TP'ye mi SL'ye mi değdi?" sorusunun cevabı bu pencerede.
            fine_use = [b for b in fine if int(b["t"]) <= closed_at]
            if not fine_use:
                continue
            px_use = float(fine_use[-1]["c"])
            ev = _replay(s, mk.get("h1") or [], px_use, closed_at, fine=fine_use)
            new_st = s.get("status")
            new_r = s.get("r")
            old_st = rec.get("status")
            old_r = float(rec.get("r") or 0.0)
            if new_r is None or new_st in ("ACTIVE", "FILLED", "MISSED", "INVALID"):
                continue
            changed = (str(new_st) != str(old_st)) or (
                str(old_st) != "EXPIRED" and abs(float(new_r) - old_r) > 0.02)
            if not changed:
                continue
            fixed += 1
            s["id"] = rid
            s["corrected"] = int(now)
            s["corrected_from"] = {"status": old_st, "r": old_r}
            if ev:
                s["seq"] = ">".join(k for k, _ in ev)
            # sonuç grafiğini taze çiz
            try:
                rel_ = f"state/snaps/{rid}-sonuc.png"
                if snapshot.render_signal(s, mk.get("h1") or [], os.path.join(root, rel_),
                                          since=int(s.get("created_at") or 0) or None,
                                          until=int(s.get("closed_at") or 0) or None):
                    s["result_snap"] = rel_
                    s["result_snap_url"] = sb + rel_
            except Exception:  # noqa: BLE001
                pass
            append_jsonl(hist_path, s)
            hist = perf.setdefault("history", [])
            for h_ in hist:
                if isinstance(h_, dict) and h_.get("id") == rid:
                    h_.update({
                        "status": s.get("status"), "r": round(float(s.get("r") or 0.0), 3),
                        "exit": s.get("exit"), "closed_at": s.get("closed_at"),
                        "mf_r": s.get("mf_r"), "ma_r": s.get("ma_r"),
                        "seq": s.get("seq"),
                        "result_snap": s.get("result_snap"),
                        "result_snap_url": s.get("result_snap_url"),
                        "corrected": s.get("corrected"),
                        "corrected_from": s.get("corrected_from"),
                    })
                    break
            try:
                side = "LONG" if int(s.get("dir") or 0) > 0 else "SHORT"
                old_txt = "%s (%+.2fR)" % (_plain(old_st), old_r)
                new_txt = "%s (%+.2fR)" % (_plain(new_st), float(new_r))
                txt = ("Grafik doğrulama 15 dk yoluyla baştan ölçtü: %s %s kaydı düzeltildi.\n"
                       "Eski: %s\nYeni: %s\nSebep: fiyat önce %s tarafına değmiş."
                       % (rec.get("name") or iid, side, old_txt, new_txt,
                          "hedef (TP)" if float(new_r) > old_r else "stop (SL)"))
                res = notify.ntfy_publish(
                    cfg, "✏️ Sonuç düzeltildi · %s %s" % (rec.get("name") or iid, side),
                    txt, priority=3, click=cfg.get("dashboard_url"))
                if diag is not None:
                    diag.setdefault("notifications", []).append(
                        {"kind": "result_fix", "id": rid, "ok": res.get("ok"),
                         "status": res.get("status")})
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            if diag is not None:
                diag.setdefault("errors", []).append("grafik dogrulama: " + repr(e)[:140])
    if fixed:
        recs2 = read_jsonl(hist_path)
        latest2 = {}
        for rec in recs2:
            if isinstance(rec, dict) and rec.get("id"):
                latest2[rec["id"]] = rec
        counted = [r for r in latest2.values() if r.get("r") is not None and r.get("filled")]
        recompute_perf(perf, counted, now)
        if diag is not None:
            diag.setdefault("fixes", []).append(
                "%d sonuç grafik doğrulamayla düzeltildi (istatistik yeniden hesaplandı)" % fixed)
    return fixed
