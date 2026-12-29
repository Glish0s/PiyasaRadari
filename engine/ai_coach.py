"""AI Koç — günlük performans yorumu. VARSAYILAN: yerel koç (ücretsiz, sınırsız, anahtarsız).

İki katman:
1) Yerel koç (`local_note`): performans, kurgu/enstrüman kırılımı, gölge takip, geçmiş test
   ve yerel AI modeli istatistiklerinden sade Türkçe 4–7 maddelik not üretir. İnternet/API
   gerektirmez; GitHub Actions'ın ücretsiz dakikalarında çalışır.
2) İsteğe bağlı dil modeli (`ai_coach.enabled: true` + `AI_API_KEY` ya da config.api_key):
   OpenAI uyumlu /chat/completions uç noktasına özet gönderilir; anahtar yoksa ya da kapalıysa
   hiç çağrılmaz. Ücret doğurabilecek tek parça budur; varsayılan kapalıdır.

Sonuç `state/ai_coach.json`; panelde Performans → Yapay zekâ bölümünde görünür.
Yatırım tavsiyesi değildir; öneriler insan onayıyla uygulanır.
"""
import json
import os
import time

from util import read_json, write_json, post_json


def _key(cfg):
    k = os.environ.get("AI_API_KEY") or ""
    if not k:
        k = str((cfg.get("ai_coach") or {}).get("api_key") or "")
    return k.strip()


def local_note(root, cfg, now):
    """Ücretsiz yerel koç notu: istatistiklerden sade Türkçe değerlendirme + öneriler."""
    perf = read_json(os.path.join(root, "state", "performance.json"), {}) or {}
    bt = read_json(os.path.join(root, "state", "backtest.json"), {}) or {}
    sh = read_json(os.path.join(root, "state", "shadow.json"), {}) or {}
    ai = read_json(os.path.join(root, "state", "ai_model.json"), {}) or {}
    lines = []
    st = perf.get("stats") or {}
    n = int(st.get("n") or 0)
    if n:
        lines.append(
            "Canlı: %d kapanış, kazanma %%%.0f, ort %+.2fR, PF %s." % (
                n, 100.0 * float(st.get("win_rate") or 0),
                float(st.get("avg_r") or 0),
                st.get("profit_factor") if st.get("profit_factor") is not None else "—"))
    bs = perf.get("by_setup") or {}
    good = ["%s (%s işlem, %+.2fR)" % (k, v.get("n"), float(v.get("avg_r") or 0))
            for k, v in bs.items() if int(v.get("n") or 0) >= 8 and float(v.get("avg_r") or 0) > 0.05]
    bad = ["%s (%s işlem, %+.2fR)" % (k, v.get("n"), float(v.get("avg_r") or 0))
           for k, v in bs.items() if int(v.get("n") or 0) >= 8 and float(v.get("avg_r") or 0) < -0.02]
    if good:
        lines.append("İyi çalışan kurgular: " + ", ".join(good[:2]) + " — bunlara ağırlık ver.")
    if bad:
        lines.append("Zayıf kurgular: " + ", ".join(bad[:2]) + " — filtre/kilit kuralları devrede, dikkatli izle.")
    bi = perf.get("by_instrument") or {}
    insts = [(k, v) for k, v in bi.items() if int(v.get("n") or 0) >= 5]
    insts.sort(key=lambda kv: float(kv[1].get("avg_r") or 0))
    if insts and float(insts[0][1].get("avg_r") or 0) < -0.03:
        k, v = insts[0]
        lines.append("En zayıf enstrüman: %s (%s işlem, ort %+.2fR) — eşik öğrenmesi ve günlük 2 stop/20$ kilidi devrede." % (
            k, v.get("n"), float(v.get("avg_r") or 0)))
    if insts and float(insts[-1][1].get("avg_r") or 0) > 0.08:
        k, v = insts[-1]
        lines.append("En güçlü enstrüman: %s (%s işlem, ort %+.2fR)." % (
            k, v.get("n"), float(v.get("avg_r") or 0)))
    te = bt.get("test") or {}
    if te.get("n"):
        tar = float(te.get("avg_r") or 0)
        lines.append("Geçmiş test (son %%30): %s işlem, ort %+.2fR, PF %s — %s" % (
            te.get("n"), tar, te.get("profit_factor"),
            "beklenti pozitif." if tar > 0 else "beklenti zayıf, temkinli ol."))
    shn = int(sh.get("n") or 0)
    if shn:
        sar = float(sh.get("avg_r") or 0)
        lines.append("Gölge takip: %d elenen aday, ort %+.2fR — %s" % (
            shn, sar,
            "elenenler zayıf, filtreler iyi çalışıyor." if sar < 0
            else "elenenler de iyi; filtre fazla sıkı olabilir."))
    if int(ai.get("n") or 0):
        va, br = ai.get("val_acc"), ai.get("base_rate")
        ok_txt = ("temel oranın üstünde, güven artıyor."
                  if (va is not None and br is not None and float(va) > float(br) + 0.01)
                  else "henüz temel oran seviyesinde; her 5 kapanışta yeniden eğitiliyor.")
        lines.append("Yerel AI modeli: %s işlemle eğitildi; test doğruluğu %%%.0f (temel oran %%%.0f) — %s" % (
            ai.get("n"), 100.0 * float(va or 0), 100.0 * float(br or 0), ok_txt))
    rec = "Öneri: 20–30 yeni canlı kapanış birikmeden ayarları değiştirme; kilitler ve stop beklemesi açık kalsın."
    body = (lines[:6] + [rec]) if len(lines) > 6 else (lines + [rec])
    text = "\n".join("• " + s for s in body)
    return {"updated": int(now), "model": "yerel koç", "source": "local", "ok": True,
            "text": text[:1600]}


def _summary_text(root, cfg):
    perf = read_json(os.path.join(root, "state", "performance.json"), {}) or {}
    bt = read_json(os.path.join(root, "state", "backtest.json"), {}) or {}
    ai = read_json(os.path.join(root, "state", "ai_model.json"), {}) or {}
    lines = []
    st = perf.get("stats") or {}
    lines.append(
        "Canlı: n=%s kazanma=%s ortR=%s PF=%s toplamR=%s" % (
            st.get("n"), st.get("win_rate"), st.get("avg_r"),
            st.get("profit_factor"), st.get("r_sum")))
    bs = perf.get("by_setup") or {}
    if bs:
        lines.append("Kurgular: " + ", ".join(
            "%s n=%s ort=%s" % (k, v.get("n"), v.get("avg_r")) for k, v in bs.items()))
    bi = perf.get("by_instrument") or {}
    if bi:
        lines.append("Enstrümanlar: " + ", ".join(
            "%s n=%s ort=%s" % (k, v.get("n"), v.get("avg_r"))
            for k, v in sorted(bi.items(), key=lambda kv: -(int(kv[1].get("n") or 0)))[:6]))
    th = perf.get("thresholds") or {}
    lines.append("Eşikler: global=%s özel=%s" % (th.get("global"), th.get("per_instrument")))
    logs = [str(x.get("text") or "") for x in (perf.get("log") or [])[-8:]]
    if logs:
        lines.append("Son kapanışlar: " + " | ".join(logs))
    te = bt.get("test") or {}
    if te.get("n"):
        lines.append("Geçmiş test (son %%30): n=%s kazanma=%s ortR=%s PF=%s" % (
            te.get("n"), te.get("win_rate"), te.get("avg_r"), te.get("profit_factor")))
    if ai.get("n"):
        lines.append("Yerel AI modeli: n=%s test doğruluğu=%s temel oran=%s" % (
            ai.get("n"), ai.get("val_acc"), ai.get("base_rate")))
    lines.append(
        "Kurallar: TP1 0.5R (fitil TP1'de kapanış gerisinde kalırsa tüm pozisyon kapanır); "
        "stopla -1R kaybedilen yöne 2 saat yeni sinyal yok; aynı gün 2 stop ya da tek işlemde "
        "20$ (0.01 lot) kayıp enstrümanı gün sonuna kadar kilitler; BREAKOUT/PULLBACK/REVERSAL/OB "
        "yalnız A+ ile; KIRILIM (sıkışma kırılımı) serbest; gölge takip ve eşik öğrenmesi açık.")
    return "\n".join(lines)


def maybe_run(root, cfg, now=None, force=False):
    """Günde en fazla bir kez not üretir.

    `ai_coach.enabled` true VE anahtar varsa dil modeli denenir; değilse (varsayılan)
    ücretsiz yerel koç notu üretilir. Dil modeli hata verirse yerel nota düşülür (panel
    boş kalmaz; 20 saat boyunca tekrar denenmez)."""
    now = int(now or time.time())
    ccfg = (cfg or {}).get("ai_coach") or {}
    path = os.path.join(root, "state", "ai_coach.json")
    old = read_json(path, {}) or {}
    if not force and old.get("ok") and (now - int(old.get("updated") or 0)) < 20 * 3600:
        return {"ok": True, "skipped": "guncel", "source": old.get("source")}
    key = _key(cfg)
    use_llm = bool(ccfg.get("enabled", False)) and bool(key)
    if not use_llm:
        out = local_note(root, cfg, now)
        try:
            write_json(path, out)
        except Exception:  # noqa: BLE001
            pass
        return out
    base = str(ccfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    model = str(ccfg.get("model") or "gpt-4o-mini")
    body = {
        "model": model,
        "temperature": 0.3,
        "max_tokens": int(ccfg.get("max_tokens", 420) or 420),
        "messages": [
            {"role": "system", "content":
                "Sen bir trading botunun gelişim koçusun. Sade, kısa Türkçe yaz. Kesin kâr vaadi "
                "verme; yatırım tavsiyesi değil. 4-6 kısa madde halinde somut, uygulanabilir öneri "
                "ver: hangi kural/ayar değişmeli, hangi enstrüman/kurgu izlenmeli. Uydurma veri "
                "kullanma; yalnız verilen özete dayan."},
            {"role": "user", "content":
                "Sistem özeti:\n" + _summary_text(root, cfg) +
                "\n\nBu sonuçlara göre sistemin kendini geliştirmesi için önerilerin neler? "
                "Kısa maddeler halinde yaz."},
        ],
    }
    try:
        status, text = post_json(base + "/chat/completions", body,
                                 headers={"Authorization": "Bearer " + key}, timeout=45)
    except Exception as e:  # noqa: BLE001
        status, text = 0, repr(e)[:200]
    out = {"updated": now, "model": model, "source": "llm", "ok": False,
           "text": old.get("text") or ""}
    try:
        if 200 <= int(status) < 300:
            data = json.loads(text)
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            content = str(content).strip()
            if content:
                out["ok"] = True
                out["text"] = content[:1600]
                out["model"] = str(data.get("model") or model)
            else:
                out["error"] = "bos yanit"
        else:
            out["error"] = "HTTP %s: %s" % (status, str(text)[:160])
    except Exception as e:  # noqa: BLE001
        out["error"] = "ayristirma: " + repr(e)[:140]
    if not out.get("ok"):
        loc = local_note(root, cfg, now)
        loc["error"] = ("dil modeli: " + str(out.get("error") or "hata"))[:160]
        out = loc
    try:
        write_json(path, out)
    except Exception:  # noqa: BLE001
        pass
    return out
