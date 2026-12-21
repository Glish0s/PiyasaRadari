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


def format_signal(sig):
    """A+ sinyal raporu (Türkçe, kopyala-yapıştır kullanılabilir)."""
    dec = int(sig.get("decimals", 2))
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    p = sig["plan"] if "plan" in sig else sig
    tps = p["tps"]
    e = float(p["entry"])
    risk = float(p["risk"])
    rp = (risk / e * 100.0) if e else 0.0
    lines = [
        f"{'🟢' if int(sig['dir']) > 0 else '🔴'} {sig['grade']} SİNYAL — {sig['name']} {side}",
        f"Skor: {float(sig['score']):.0f}/100 · Kurgu: {sig['setup_label']}",
        f"Giriş: {fmt_num(p['entry'], dec)} ({p['entry_type']})"
        + (f" · bölge {fmt_num(p['entry_zone'][0], dec)}–{fmt_num(p['entry_zone'][1], dec)}" if p["entry_type"] == "limit" else ""),
        f"SL: {fmt_num(p['sl'], dec)} · Risk: {fmt_num(risk, dec)} (%{rp:.2f})",
        f"TP1: {fmt_num(tps[0]['price'], dec)} ({tps[0]['r']:.2f}R) · TP2: {fmt_num(tps[1]['price'], dec)} ({tps[1]['r']:.2f}R) · TP3: {fmt_num(tps[2]['price'], dec)} ({tps[2]['r']:.2f}R)",
        f"R:R 1:{float(p['rr2']):.2f} · Pozisyon: {p['lots']} lot (risk {fmt_num(p['risk_usd'], 2)}$)",
        f"İptal: {sig.get('invalidate_text', '')}",
        f"Geçerlilik: {max(0, (int(sig['expires_at']) - int(sig['created_at'])) // 3600)} saat",
    ]
    for a in (sig.get("advice") or [])[:2]:
        lines.append("Tavsiye: " + a)
    fl = sig.get("flow") or {}
    if fl.get("vol_ok") and (fl.get("vwap") is not None or fl.get("poc") is not None):
        bits = []
        if fl.get("vwap") is not None:
            bits.append("VWAP " + fmt_num(fl["vwap"], dec))
        if fl.get("poc") is not None:
            bits.append("POC " + fmt_num(fl["poc"], dec))
        if fl.get("rvol") is not None:
            bits.append(f"RVOL {fl['rvol']:.1f}")
        if bits:
            lines.append("Order flow: " + " · ".join(bits))
    if sig.get("reasons"):
        lines.append("Gerekçe: " + "; ".join(sig["reasons"][:4]))
    return "\n".join(lines)


EVENT_TITLES = {
    "FILLED": ("✅ Giriş doldu", 3, ["white_check_mark"]),
    "TP1": ("🎯 TP1 alındı", 4, ["dart"]),
    "TP2": ("🎯 TP2 alındı", 4, ["dart"]),
    "TP3": ("🏁 TP3 alındı — kapatıldı", 4, ["checkered_flag"]),
    "FULL": ("🏁 TP1 hedefi doldu — kapatıldı", 4, ["checkered_flag"]),
    "SL": ("🛑 STOP oldu", 4, ["octagonal_sign"]),
    "EXPIRED": ("⌛ Süresi doldu", 2, ["hourglass"]),
    "MISSED": ("⏭️ Kaçırıldı (giriş dolmadan TP1)", 2, ["fast_forward"]),
    "INVALID": ("❌ Geçersiz (kurgu bozuldu)", 3, ["no_entry"]),
}


def event_notification(sig, kind):
    dec = int(sig.get("decimals", 2))
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    title_base, prio, tags = EVENT_TITLES.get(kind, (kind, 3, ["bell"]))
    r = sig.get("r")
    rtxt = f"{float(r):+.2f}R" if r is not None else "—"
    title = f"{title_base} · {sig['name']} {side}"
    lines = [
        f"{title}",
        f"Sonuç: {rtxt} · Giriş {fmt_num(sig['entry'], dec)} · SL {fmt_num(sig['sl'], dec)}",
    ]
    tps = sig.get("tps") or []
    if tps:
        lines.append("Hedefler: " + " / ".join(f"{t['label']} {fmt_num(t['price'], dec)}" for t in tps))
    if kind == "FILLED":
        parts = sig.get("portions") or [0.30, 0.40, 0.30]
        try:
            single = float(parts[0] or 0.0) >= 0.999
        except Exception:  # noqa: BLE001
            single = False
        if single:
            lines.append("Yönetim: tek hedef planı — TP1'de tüm pozisyonu kapat "
                         "(başabaş kilidi: fiyat TP1'in yarısına gelince SL girişe +0,1R).")
        else:
            lines.append("Yönetim: TP1'de %30 kapat ve SL'yi başabaşa çek; TP2'de %40 kapat ve SL'yi TP1'e çek.")
    if sig.get("advice"):
        lines.append("Tavsiye: " + sig["advice"][0])
    return title, "\n".join(lines), prio, tags


def notify_new(sig, cfg, diag):
    side = "LONG" if int(sig["dir"]) > 0 else "SHORT"
    is_a_plus = sig.get("grade") == "A+"
    title = f"{sig['grade']} SİNYAL · {sig['name']} {side}"
    text = format_signal(sig)
    acts = []
    if sig.get("snap_url"):
        acts.append({"action": "view", "label": "Grafiği gör", "url": sig["snap_url"]})
        text += "\nGrafik: " + sig["snap_url"]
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
        tr = telegram_send(cfg, f"{title}\n\n{text}")
        diag["notifications"].append({"kind": "telegram", "id": sig["id"], "ok": tr.get("ok")})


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
    title, text, prio, tags = event_notification(sig, kind)
    res = ntfy_publish(cfg, title, text, priority=prio, tags=tags,
                       click=cfg.get("dashboard_url"))
    diag.setdefault("notifications", []).append(
        {"kind": kind, "id": sig["id"], "ok": res.get("ok"), "status": res.get("status"),
         "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, f"{title}\n\n{text}")
        diag["notifications"].append({"kind": "telegram_" + kind, "id": sig["id"], "ok": tr.get("ok")})
