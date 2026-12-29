"""Yerel yapay zekâ modeli: kapanan sinyallerden olasılık öğrenir (sıfır bağımlılık).

Küçük, şeffaf bir lojistik regresyon: sinyalin 12 faktör puanı, genel skor, not (A+),
kurgu (SWEEP/MOMENTUM/KIRILIM), yön ve R:R'den "bu işlem kazançlı kapanır mı?"
olasılığını tahmin eder. Model her `ai.retrain_every` (varsayılan 5) yeni kapanışta
geçmişin tamamından (state/history.jsonl, tekilleştirilmiş) L2 cezalı gradyan inişiyle
yeniden eğitilir; doğruluk zaman sıralı son %30 ile ölçülür (dürüst test).

Kullanım:
- `state/ai_model.json`: ağırlıklar, n, doğruluk (dashboard Performans → Yapay zekâ).
- main: her aday sinyal için `ai_prob` hesaplanır; `ai.min_prob` (0.35) altındaysa sinyal
  açılmaz (çok zayıf görünen kurulum), hepsi `ai_prob` alanıyla bildirim/karta yazılır.
- Her kapanış `r` ile geçmişe zaten eklendiği için model kendini sürekli besler.
"""
import math
import os
import time

from util import read_json, read_jsonl, write_json

FACTOR_KEYS = ["trend", "structure", "momentum", "volatility", "level", "candle",
               "session", "rr", "regime", "div", "flow", "liquidity"]
FEATURES = FACTOR_KEYS + ["score", "a_plus", "sweep", "momentum_setup", "kirilim",
                          "long", "rr2", "bias"]


def _sig(z):
    try:
        z = max(-30.0, min(30.0, float(z)))
        return 1.0 / (1.0 + math.exp(-z))
    except Exception:  # noqa: BLE001
        return 0.5


def features(sig):
    """Sinyal/geçmiş kaydından sabit uzunlukta özellik vektörü üretir."""
    fac = {}
    for f in (sig.get("factors") or []):
        try:
            mx = float(f.get("max") or 1.0) or 1.0
            fac[str(f.get("key"))] = float(f.get("points") or 0.0) / mx
        except Exception:  # noqa: BLE001
            continue
    shares = sig.get("factor_shares") or {}
    if not fac and shares:
        # çok eski kayıtta points yoksa ağırlıklı paylardan kaba tahmin
        for k, v in shares.items():
            try:
                fac[str(k)] = min(1.0, float(v) * 6.0)
            except Exception:  # noqa: BLE001
                continue
    x = [float(fac.get(k, 0.0)) for k in FACTOR_KEYS]
    x.append(float(sig.get("score") or 0.0) / 100.0)
    x.append(1.0 if sig.get("grade") == "A+" else 0.0)
    st = str(sig.get("setup") or "")
    x.append(1.0 if st == "SWEEP" else 0.0)
    x.append(1.0 if st == "MOMENTUM" else 0.0)
    x.append(1.0 if st == "KIRILIM" else 0.0)
    x.append(1.0 if int(sig.get("dir") or 0) > 0 else 0.0)
    rr2 = sig.get("rr2")
    if rr2 is None:
        rr2 = (sig.get("plan") or {}).get("rr2")
    try:
        x.append(min(4.0, float(rr2 or 0.0)) / 4.0)
    except Exception:  # noqa: BLE001
        x.append(0.0)
    x.append(1.0)  # sabit terim (bias)
    return x


def _fit(data, l2=3.0, lr=0.4, iters=450):
    d = len(FEATURES)
    w = [0.0] * d
    b = 0.0
    n = len(data)
    if n == 0:
        return w, b
    for _ in range(iters):
        gw = [0.0] * d
        gb = 0.0
        for x, t, _ts in data:
            p = _sig(b + sum(w[i] * x[i] for i in range(d)))
            e = p - t
            gb += e
            for i in range(d):
                gw[i] += e * x[i]
        b -= lr * (gb / n)
        for i in range(d):
            w[i] -= lr * ((gw[i] / n) + (l2 * w[i] / n))
    return w, b


def _acc(w, b, data):
    if not data:
        return None
    ok = 0
    for x, t, _ts in data:
        p = _sig(b + sum(w[i] * x[i] for i in range(len(w))))
        if (1 if p >= 0.5 else 0) == int(t):
            ok += 1
    return round(ok / float(len(data)), 3)


def train(rows, now=None):
    """Kapanmış işlem kayıtlarından model eğitir; yeterli veri yoksa None."""
    data = []
    for r in rows or []:
        if not isinstance(r, dict) or r.get("r") is None:
            continue
        if r.get("filled") is False:
            continue
        if str(r.get("status") or "") in ("INVALID", "MISSED", "EXPIRED"):
            continue
        try:
            rv = float(r.get("r"))
        except Exception:  # noqa: BLE001
            continue
        try:
            ts = int(r.get("closed_at") or 0)
        except Exception:  # noqa: BLE001
            ts = 0
        data.append((features(r), 1.0 if rv > 0.05 else 0.0, ts))
    if len(data) < 20:
        return None
    data.sort(key=lambda z: z[2])
    n = len(data)
    split = max(10, int(n * 0.7))
    val_acc, base_rate = None, None
    if n - split >= 5:
        w70, b70 = _fit(data[:split])
        val_acc = _acc(w70, b70, data[split:])
        wins = sum(1 for _x, t, _ts in data[split:] if t > 0.5)
        base_rate = round(wins / float(n - split), 3)
    w, b = _fit(data)
    return {
        "w": [round(x, 5) for x in w], "b": round(b, 5),
        "n": n, "acc": _acc(w, b, data),
        "val_acc": val_acc, "val_n": max(0, n - split), "base_rate": base_rate,
        "features": FEATURES, "updated": int(now or time.time()),
    }


def load(root):
    m = read_json(os.path.join(root, "state", "ai_model.json"), None)
    return m if isinstance(m, dict) and m.get("w") else None


def predict(model, sig):
    if not model or not model.get("w"):
        return None
    x = features(sig)
    w = model["w"]
    if len(x) != len(w):
        return None
    z = float(model.get("b") or 0.0) + sum(float(w[i]) * x[i] for i in range(len(w)))
    return round(_sig(z), 4)


def _history_rows(root):
    recs = read_jsonl(os.path.join(root, "state", "history.jsonl"))
    last = {}
    for r in recs:
        if isinstance(r, dict) and r.get("id"):
            last[r["id"]] = r
    out = []
    for r in last.values():
        if r.get("r") is None or r.get("filled") is False:
            continue
        if str(r.get("status") or "") in ("INVALID", "MISSED", "EXPIRED"):
            continue
        out.append(r)
    return out


def maybe_retrain(root, cfg, now=None):
    """Yeni kapanış biriktiyse modeli geçmişin tamamından yeniden eğitir (ve kaydeder)."""
    now = int(now or time.time())
    acfg = (cfg or {}).get("ai") or {}
    model = load(root)
    if not acfg.get("enabled", True):
        return model
    min_n = int(acfg.get("min_samples", 40) or 40)
    every = int(acfg.get("retrain_every", 5) or 5)
    rows = _history_rows(root)
    if model and len(rows) - int(model.get("n") or 0) < every:
        return model
    if len(rows) < min_n:
        return model
    new_model = train(rows, now)
    if not new_model:
        return model
    new_model["ready"] = bool(int(new_model.get("n") or 0) >= min_n)
    write_json(os.path.join(root, "state", "ai_model.json"), new_model)
    return new_model


def summary(model):
    if not model:
        return {"ready": False, "n": 0, "acc": None, "base_rate": None, "updated": 0}
    return {
        "ready": bool(model.get("ready")),
        "n": int(model.get("n") or 0),
        "acc": model.get("val_acc") if model.get("val_acc") is not None else model.get("acc"),
        "acc_train": model.get("acc"),
        "base_rate": model.get("base_rate"),
        "updated": int(model.get("updated") or 0),
    }
