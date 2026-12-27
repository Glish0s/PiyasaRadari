"""Gölge takip: sinyale dönüşmeyen A/A+ adayları sanal olarak izler.

Amaç: motorun açmadığı (korelasyon, portföy riski, aynı enstrümanda açık işlem,
kalite kapısı, maksimum aktif sinyal vb.) ya da henüz sinyale dönüşmemiş kurulumların
gerçekte ne yaptığını ölçmek. Gölge sinyal kullanıcıya gitmez, bildirim üretmez;
`state/shadow.json` içinde ayrı tutulur. Kapanan gölgelerin istatistiği (enstrüman
başına n / r_sum) enstrüman eşik öğrenmesine katkı verir: az canlı işlem olan
enstrümanda öğrenme gölge sonuçlarla daha hızlı olgunlaşır.

Kurallar:
- Aynı enstrüman + yönde açık gölge varken yenisi açılmaz; aynı enstrüman + yön +
  kurgu 12 saat içinde tekrar denenmez.
- En fazla MAX_OPEN açık gölge; kapananlar son MAX_CLOSED kayıt (özet bunlardan hesaplanır).
- Gerçek sinyal açılan enstrümandaki gölge sessizce düşer (çift sayım olmaz).
- Simülasyon canlı sinyalle aynıdır (`state.simulate_signal`): 15 dk ince yollar (ilk 2 gün),
  anlık fiyat, TP1 kırılım kuralı. Girişi dolmadan iptal/kaçan/süresi dolan gölge sayılmaz.
"""
import os
import time

from state import simulate_signal, TERMINAL
from util import read_json, write_json

MAX_OPEN = 12
MAX_CLOSED = 60
DEDUPE_SEC = 12 * 3600


def default():
    return {"version": 1, "updated": 0, "open": [], "closed": []}


def load(root):
    sh = read_json(os.path.join(root, "state", "shadow.json"), None)
    if not isinstance(sh, dict):
        sh = default()
    sh.setdefault("version", 1)
    sh.setdefault("updated", 0)
    if not isinstance(sh.get("open"), list):
        sh["open"] = []
    if not isinstance(sh.get("closed"), list):
        sh["closed"] = []
    return sh


def save(root, sh):
    if len(sh.get("closed") or []) > MAX_CLOSED:
        del sh["closed"][:-MAX_CLOSED]
    sh["updated"] = int(time.time())
    write_json(os.path.join(root, "state", "shadow.json"), sh)


def can_add(sh, iid, d, setup, now):
    """Yeni gölge eklenebilir mi? (açık sayısı, aynı enstrüman+yön, 12 sa tekrar)"""
    opened = sh.get("open") or []
    if len(opened) >= MAX_OPEN:
        return False
    d = int(d or 0)
    for s in opened:
        if s.get("instrument") == iid and int(s.get("dir") or 0) == d:
            return False
    for s in opened + (sh.get("closed") or []):
        if (s.get("instrument") == iid and int(s.get("dir") or 0) == d
                and s.get("setup") == setup
                and abs(int(now) - int(s.get("created_at") or 0)) < DEDUPE_SEC):
            return False
    return True


def add(sh, res, cfg, now):
    """Aday sonucundan gölge sinyal üretir (bildirim yok, plan canlıdakiyle aynı)."""
    p = res.get("plan") or {}
    d = int(res.get("dir") or 0)
    if not d or not p.get("entry") or not p.get("sl") or not p.get("tps"):
        return None
    sig = {
        "id": f"G-{res.get('id')}-{'L' if d > 0 else 'S'}-{now}",
        "instrument": res.get("id"), "dir": d,
        "grade": res.get("grade"), "score": res.get("score"),
        "setup": p.get("setup"), "group": res.get("group"),
        "created_at": int(now),
        "expires_at": int(now) + int(float(cfg.get("signal_valid_hours", 12)) * 3600),
        "entry": p["entry"], "entry_type": p.get("entry_type"),
        "sl": p["sl"], "invalid": p.get("invalid"), "risk": p.get("risk"),
        "tps": p["tps"],
        "portions": p.get("portions") or [0.30, 0.40, 0.30],
        "trail_r": p.get("trail_r", 0.0), "trail_from": p.get("trail_from", 99),
        "be_at_r": p.get("be_at_r", 0.0), "be_lock_r": p.get("be_lock_r", 0.0),
        "decimals": int(res.get("decimals") or 2),
        "status": "FILLED" if p.get("entry_type") == "market" else "ACTIVE",
        "stage": 0,
        "filled": p.get("entry_type") == "market",
        "filled_at": int(now) if p.get("entry_type") == "market" else None,
        "last_bar_t": int(now), "ma_r": 0.0, "mf_r": 0.0,
    }
    sh.setdefault("open", []).append(sig)
    return sig


def _stat_add(block, r):
    block["n"] = int(block.get("n", 0)) + 1
    block["r_sum"] = round(float(block.get("r_sum", 0.0)) + r, 4)
    if r > 0.05:
        block["wins"] = int(block.get("wins", 0)) + 1
        block["gross_win"] = round(float(block.get("gross_win", 0.0)) + r, 4)
    elif r < -0.05:
        block["losses"] = int(block.get("losses", 0)) + 1
        block["gross_loss"] = round(float(block.get("gross_loss", 0.0)) + abs(r), 4)
    else:
        block["be"] = int(block.get("be", 0)) + 1
    n = block["n"]
    block["win_rate"] = round(int(block.get("wins", 0)) / n, 3)
    block["avg_r"] = round(block["r_sum"] / n, 3)
    gl = float(block.get("gross_loss", 0.0))
    block["profit_factor"] = round(float(block.get("gross_win", 0.0)) / gl, 2) if gl > 0 else None


def advance(sh, markets, fine_for, now):
    """Açık gölgeleri kapanmış barlarla (ve anlık fiyatla) ilerletir; kapananı istatistiğe yazar."""
    still = []
    closed_any = False
    for s in sh.get("open") or []:
        iid = s.get("instrument")
        mk = (markets or {}).get(iid)
        if mk:
            bars = mk.get("h1") or []
            fine = None
            if now - int(s.get("created_at") or now) <= 2 * 86400:
                try:
                    fine = fine_for(iid)
                except Exception:  # noqa: BLE001
                    fine = None
            try:
                simulate_signal(s, bars, mk.get("price"), now, fine=fine,
                                live=mk.get("tv_price"))
            except Exception:  # noqa: BLE001
                continue  # bozuk gölge kaydı sessizce düşer (açık gölge birikmesin)
        if s.get("status") in TERMINAL:
            if s.get("filled") and s.get("r") is not None:
                sh.setdefault("closed", []).append({
                    k: s.get(k) for k in ("id", "instrument", "dir", "grade", "setup",
                                          "status", "r", "exit", "created_at", "closed_at")
                })
                closed_any = True
            continue
        still.append(s)
    sh["open"] = still
    if len(sh.get("closed") or []) > MAX_CLOSED:
        del sh["closed"][:-MAX_CLOSED]
    return closed_any


def drop(sh, insts):
    """Gerçek sinyal açılan enstrümanlardaki açık gölgeleri sessizce düşürür."""
    insts = {i for i in (insts or []) if i}
    if not insts:
        return 0
    op = sh.get("open") or []
    kept = [s for s in op if s.get("instrument") not in insts]
    sh["open"] = kept
    return len(op) - len(kept)


def summarize(sh):
    """Kapanan gölgelerden özet (dashboard + eşik öğrenmesi bunu kullanır)."""
    st = {"n": 0, "wins": 0, "losses": 0, "be": 0, "win_rate": 0, "r_sum": 0.0,
          "avg_r": 0.0, "profit_factor": None,
          "open": len((sh or {}).get("open") or []),
          "by_instrument": {}, "by_setup": {}, "by_grade": {}}
    stats = {}
    for rec in (sh or {}).get("closed") or []:
        try:
            r = float(rec.get("r"))
        except Exception:  # noqa: BLE001
            continue
        _stat_add(stats, r)
        _stat_add(st["by_instrument"].setdefault(rec.get("instrument") or "?", {}), r)
        _stat_add(st["by_setup"].setdefault(rec.get("setup") or "?", {}), r)
        _stat_add(st["by_grade"].setdefault(rec.get("grade") or "?", {}), r)
    for k in ("n", "wins", "losses", "be", "win_rate", "r_sum", "avg_r", "profit_factor"):
        if k in stats:
            st[k] = stats[k]
    return st
