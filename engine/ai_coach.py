"""AI Koç — günlük performansı isteğe bağlı bir dil modeline yorumlatır.

OpenAI uyumlu `/chat/completions` uç noktası kullanılır (`ai_coach.base_url` + model).
API anahtarı: `AI_API_KEY` ortam değişkeni (GitHub Actions secret'ı) ya da config
`ai_coach.api_key`. Anahtar yoksa sessizce devre dışı kalır (Telegram gibi).
Sonuç `state/ai_coach.json` dosyasına yazılır; panelde Performans → Yapay zekâ
bölümünde "AI koç notu" görünür. Öneriler yatırım tavsiyesi değildir; insan onayıyla
uygulanır (motor ayarları kendiliğinden değiştirilmez).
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
    """Günde en fazla bir kez AI koç notu üretir; anahtar yoksa atlar."""
    now = int(now or time.time())
    ccfg = (cfg or {}).get("ai_coach") or {}
    if not ccfg.get("enabled", True):
        return {"ok": False, "skipped": "kapali"}
    key = _key(cfg)
    if not key:
        return {"ok": False, "skipped": "api anahtari yok"}
    path = os.path.join(root, "state", "ai_coach.json")
    old = read_json(path, {}) or {}
    if not force and old.get("ok") and (now - int(old.get("updated") or 0)) < 20 * 3600:
        return {"ok": True, "skipped": "guncel"}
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
    out = {"updated": now, "model": model, "ok": False, "text": old.get("text") or ""}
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
    try:
        write_json(path, out)
    except Exception:  # noqa: BLE001
        pass
    return out
