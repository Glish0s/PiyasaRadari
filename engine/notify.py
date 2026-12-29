"""Bildirim: ntfy.sh (anahtarsız, ücretsiz push), opsiyonel Telegram."""
import json

from util import post_json, http_post_text, fmt_num


def ntfy_publish(cfg, title, message, priority=3, tags=None, click=None, actions=None):
    server = (cfg.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
    topic = cfg.get("ntfy_topic")
    if not topic:
        return {"ok": False, "error": "ntfy_topic yok"}
    payload = {"topic": topic, "title": title, "message": message,
               "priority": int(priority), "tags": tags or [], "markdown": False}
    if click:
        payload["click"] = click
    if actions:
        payload["actions"] = actions
    status, text = post_json(server + "/", payload, timeout=15)
    return {"ok": 200 <= status < 300, "status": status, "text": text[:200]}


def telegram_send(cfg, text):
    token = cfg.get("telegram_bot_token")
    chat = cfg.get("telegram_chat_id")
    if not token or not chat:
        return {"ok": False, "error": "telegram ayarı yok"}
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    raw = json.dumps({"chat_id": chat, "text": text[:3900], "disable_web_page_preview": True},
                     ensure_ascii=False).encode("utf-8")
    status, body = http_post_text(url, raw, headers={"Content-Type": "application/json; charset=utf-8"})
    return {"ok": 200 <= status < 300, "status": status}


def _tp_line(sig, dec):
    """Plan hedefleri: TP1 … · TP2 … · TP3 … (yoksa boş)."""
    tps = sig.get("tps")
    if tps is None:
        tps = (sig.get("plan") or {}).get("tps")
    parts = []
    for i, t in enumerate(tps or []):
        if i >= 3:
            break
        try:
            lab = t.get("label") or f"TP{i + 1}"
            parts.append(f"{lab} {fmt_num(t.get('price'), dec)}")
        except Exception:  # noqa: BLE001
            continue
    return " · ".join(parts)


def format_signal(sig):
    """Kısa sinyal mesajı: enstrüman + giriş/SL/TP (kısa; uzun gerekçe/tavsiye yok)."""
    dec = int(sig.get("decimals", 2))
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    p = sig["plan"] if "plan" in sig else sig
    et = str(p.get("entry_type") or "")
    tip = "limit" if et == "limit" else "piyasa"
    lines = [
        f"{sig.get('instrument') or sig.get('name')} {side}",
        f"Giriş {fmt_num(p['entry'], dec)} ({tip}) · SL {fmt_num(p['sl'], dec)}",
    ]
    tps_txt = _tp_line(p, dec)
    if tps_txt:
        lines.append(tps_txt)
    if sig.get("ai_prob") is not None:
        try:
            lines.append(f"AI olasılık: %{round(float(sig['ai_prob']) * 100)}")
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(lines)


EVENT_TITLES = {
    "FILLED": ("✅ Giriş doldu", 3, ["white_check_mark"]),
    "TP1": ("🎯 Hedef TP1 oldu", 4, ["dart"]),
    "TP2": ("🎯 TP2", 4, ["dart"]),
    "TP3": ("🏁 TP3", 4, ["checkered_flag"]),
    "FULL": ("🏁 TP1 geldi — kapatıldı", 4, ["checkered_flag"]),
    "SL": ("🛑 STOP", 4, ["octagonal_sign"]),
    "EXPIRED": ("⌛ Süre doldu", 2, ["hourglass"]),
    "MISSED": ("⏭️ Kaçtı (TP1)", 2, ["fast_forward"]),
    "INVALID": ("❌ Geçersiz", 3, ["no_entry"]),
}


def event_notification(sig, kind):
    """Kısa olay mesajı: enstrüman + sonuç (R / çıkış) + TP1-3 seviyeleri."""
    dec = int(sig.get("decimals", 2))
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    title_base, prio, tags = EVENT_TITLES.get(kind, (kind, 3, ["bell"]))
    code = sig.get("instrument") or sig.get("name")
    r = sig.get("r")
    rtxt = f"{float(r):+.2f}R" if r is not None else "—"
    ex = sig.get("exit")
    ex_txt = f" · çıkış {fmt_num(ex, dec)}" if ex is not None else ""
    tp1_close = str(sig.get("tp1_exit") or "") == "close"
    tp1_wait = str(sig.get("tp1_exit") or "") == "wait"
    title = f"{title_base} · {code} {side}"
    if kind == "TP1" and tp1_close:
        # fitil TP1'e değdi ama mum geride kapandı (kırılım riski) → işlemi kapat
        title = f"🎯 TP1 geldi — işlemi kapatın · {code} {side}"
        text = "Kırılım riski var: TP1 geldi, işlemi kapatın."
        if r is not None:
            text += f"\nSonuç {rtxt}{ex_txt}"
        return title, text, 4, ["dart"]
    if kind == "TP1" and tp1_wait:
        # TP1 tuttu: kısmi kâr alındı, SL girişe çekilir, TP2/TP3 beklenir
        text = "SL'yi girişe çekin, beklemeye devam edin."
        text += f"\nSL (giriş): {fmt_num(sig.get('entry'), dec)}"
        tps_txt = _tp_line({"tps": (sig.get("tps") or [])[1:3]}, dec)
        if tps_txt:
            text += " · " + tps_txt
        por = sig.get("portions") or []
        try:
            if por and 0 < float(por[0]) < 0.999:
                text += f"\nTP1'de %{int(round(float(por[0]) * 100))} kâr alındı"
        except Exception:  # noqa: BLE001
            pass
        return title, text, 4, ["dart"]
    if kind == "FILLED":
        text = f"Giriş {fmt_num(sig['entry'], dec)} · SL {fmt_num(sig['sl'], dec)}"
    elif kind == "SL":
        if tp1_wait:
            text = "Başabaş stop — SL girişe çekilmişti, TP1 kârı kilitli."
            if r is not None:
                text += f"\nSonuç {rtxt}{ex_txt}"
        else:
            text = rtxt + ex_txt
    elif kind in ("TP1", "TP2", "FULL", "TP3"):
        text = rtxt + ex_txt
    elif kind == "MISSED":
        text = "Girişe değmeden TP1 göründü"
    elif kind == "INVALID":
        text = "Kurgu bozuldu (geçersiz)"
    elif kind == "EXPIRED":
        text = rtxt + " · süre doldu"
    else:
        text = rtxt
    tps_txt = _tp_line(sig, dec)
    if tps_txt:
        text = text + "\n" + tps_txt
    return title, text, prio, tags


def notify_new(sig, cfg, diag):
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    is_a_plus = sig.get("grade") == "A+"
    title = f"{sig['grade']} SİNYAL · {sig['name']} {side}"
    text = format_signal(sig)
    acts = []
    if sig.get("snap_url"):
        acts.append({"action": "view", "label": "Grafiği gör", "url": sig["snap_url"]})
    if cfg.get("dashboard_url"):
        acts.append({"action": "view", "label": "Dashboard", "url": cfg["dashboard_url"]})
    res = ntfy_publish(cfg, title, text, priority=(5 if is_a_plus else 4),
                       tags=["rotating_light"] if is_a_plus else ["bell"],
                       click=cfg.get("dashboard_url"), actions=acts or None)
    diag.setdefault("notifications", []).append(
        {"kind": "new", "id": sig["id"], "grade": sig.get("grade"), "ok": res.get("ok"),
         "status": res.get("status"),
         "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        ttext = text + ("\n" + sig["snap_url"] if sig.get("snap_url") else "")
        tr = telegram_send(cfg, f"{title}\n\n{ttext}")
        diag["notifications"].append({"kind": "telegram", "id": sig["id"], "ok": tr.get("ok")})


def notify_breakout(b, cfg, diag):
    """Kırılım hazırlığı bildirimi (işlem değil; günde bir kez, enstrüman+yön başına)."""
    d = int(b.get("dir") or 0)
    side = "AL" if d > 0 else ("SAT" if d < 0 else "İKİ YÖN")
    title = f"⏳ Kırılım hazırlığı · {b.get('name')} {side}"
    dec = int(b.get("decimals", 2))
    lines = []
    if b.get("lower") is not None and b.get("upper") is not None:
        lines.append(f"Kutu: {fmt_num(b['lower'], dec)} – {fmt_num(b['upper'], dec)}")
    if d > 0 and b.get("target_up") is not None:
        lines.append(f"Tetik: H1 kapanış {fmt_num(b['upper'], dec)} üzeri · hedef {fmt_num(b['target_up'], dec)}")
    elif d < 0 and b.get("target_down") is not None:
        lines.append(f"Tetik: H1 kapanış {fmt_num(b['lower'], dec)} altı · hedef {fmt_num(b['target_down'], dec)}")
    elif b.get("upper") is not None and b.get("lower") is not None:
        lines.append(f"Yukarı: {fmt_num(b['upper'], dec)} üzeri · aşağı: {fmt_num(b['lower'], dec)} altı")
    if b.get("why"):
        lines.append(" · ".join(str(x) for x in b["why"][:3]))
    lines.append("Hazırlık bildirimi — işlem değil; sinyal kırılım teyidinde gelir.")
    text = "\n".join(lines)
    res = ntfy_publish(cfg, title, text, priority=3,
                       click=cfg.get("dashboard_url"))
    if diag is not None:
        diag.setdefault("notifications", []).append(
            {"kind": "breakout", "id": b.get("id"), "dir": d, "ok": res.get("ok"),
             "status": res.get("status"),
             "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, f"{title}\n\n{text}")
        if diag is not None:
            diag["notifications"].append({"kind": "telegram_breakout", "id": b.get("id"),
                                          "ok": tr.get("ok")})


def notify_failure(cfg, diag):
    """Motor hata verdiğinde kullanıcıya haber ver (sessiz kalmamak için)."""
    errs = diag.get("errors") or []
    st = diag.get("selftest") or {}
    lines = []
    if not st.get("ok"):
        lines.append("Selftest: " + "; ".join(st.get("errors") or [])[:2])
    for e in errs[:5]:
        lines.append(str(e)[:180])
    text = "\n".join(lines) or "Bilinmeyen hata"
    res = ntfy_publish(cfg, "Piyasa Radarı: motor hatası", text, priority=4,
                       tags=["warning"], click=cfg.get("dashboard_url"))
    diag.setdefault("notifications", []).append(
        {"kind": "failure", "ok": res.get("ok"), "status": res.get("status"),
         "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, "Piyasa Radarı: motor hatası\n\n" + text)
        diag["notifications"].append({"kind": "telegram_failure", "ok": tr.get("ok")})


def notify_event(sig, kind, cfg, diag):
    title, text, prio, _tags = event_notification(sig, kind)
    # başlıkta zaten emoji var (✅ / 🎯 / 🛑 ...); ntfy etiketi de emoji eklediği için
    # ikisi birden görünüyordu ("✅ ✅ Giriş doldu") → etiketsiz gönder (tek emoji)
    res = ntfy_publish(cfg, title, text, priority=prio, tags=None,
                       click=cfg.get("dashboard_url"))
    diag.setdefault("notifications", []).append(
        {"kind": kind, "id": sig["id"], "ok": res.get("ok"), "status": res.get("status"),
         "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, f"{title}\n\n{text}")
        diag["notifications"].append({"kind": "telegram_" + kind, "id": sig["id"], "ok": tr.get("ok")})
