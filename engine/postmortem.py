#!/usr/bin/env python3
"""Kayıp otopsisi + internet araştırması — her stop olan sinyal için.

Bir sinyal SL ile kapandığında motor şunları yapar:
  1) O anın gerçek piyasa verisini toplar: H1 barları (Yahoo, 1 ay), D1 (1 yıl),
     ATR/EMA/RSI/ADX, DXY değişimi ve ekonomik takvim olayları (TradingView).
  2) Kaybı ölçülebilir kanıtlarla sınıflandırır: D1 trendine karşı mı, tek mumda
     ani momentum mu (kaç ATR), stop avı mı (stop sonrası fiyat girişe döndü mü),
     haber şoku mu, short/long sıkışması mı (manşetlerde tasfiye geçiyor mu)...
  3) İnternete bakar: Google News RSS (İngilizce + Türkçe) ve Reddit RSS
     (r/Bitcoin, r/ethereum, ...) — o saatlerdeki gerçek başlıkları okur.
  4) "SL biraz daha geniş olsaydı?" sorusunu gerçek sonraki barlarla ölçer
     (1,25R / 1,5R / 2,0R): hayatta kalıyor ve TP1 görülüyor mu?
  5) Raporu `state/postmortems.json`'a yazar, ntfy ile "🩺 Kayıp raporu" gönderir.
  6) Raporu kurala çevirir: `state/learning.json` içindeki koruma (guard) sonraki
     sinyallere uygulanır (sıkışma sonrası aynı yöne skor eşiği +6 / 24 saat...).

Hiçbir cümle uydurulmaz; her bulgu bir bara, takvim olayına veya manşete dayanır.
"""
import datetime as dt
import email.utils
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

from util import read_json, write_json, http_get, fmt_num, read_jsonl
from indicators import ema, atr, rsi, adx
from sources import resample, yahoo_bars, binance_bars
from notify import ntfy_publish, telegram_send
import newscal

HOUR = 3600
DAY = 86400

# --- internet araması: enstrüman → (İngilizce terim, Türkçe terim) ---
NEWS_TERMS = {
    "XAUUSD": ("gold price", "altın fiyatı"),
    "XAGUSD": ("silver price", "gümüş fiyatı"),
    "US100": ("nasdaq 100", "nasdaq"),
    "US500": ("s&p 500", "s&p 500"),
    "US30": ("dow jones", "dow jones"),
    "EURUSD": ("euro dollar", "euro dolar"),
    "GBPUSD": ("pound dollar", "sterlin dolar"),
    "USDJPY": ("dollar yen", "dolar yen"),
    "AUDUSD": ("aussie dollar", "avustralya doları"),
    "BTCUSD": ("bitcoin price", "bitcoin"),
    "ETHUSD": ("ethereum price", "ethereum"),
    "USOIL": ("oil price wti", "petrol fiyatı"),
    "DXY": ("dollar index", "dolar endeksi"),
}
SQUEEZE_RX = re.compile(
    r"short[\s-]?squeez|squeez|short[\s-]?covering|liquidat|tasfiye|sıkışma|"
    r"(?:shorts?|short positions?)[^.]{0,60}(?:liquidat|wiped|squeez|flush)|"
    r"(?:wip(?:e|es|ed)|flush(?:es|ed)?)[^.]{0,60}\bshorts?\b", re.I)
LONGSQ_RX = re.compile(
    r"long[s]? (?:were |got |are )?liquidat|long[\s-]?squeez|longs? flush|uzun (?:pozisyon|tasfiye)", re.I)
PUMP_RX = re.compile(
    r"\b(rall(?:y|ies)|surge[sd]?|soar(?:s|ed)?|jump(?:s|ed)?|spike[sd]?|climb(?:s|ed)?|rebound(?:s|ed)?|"
    r"pump(?:s|ed)?|yüksel\w*|ralli|rekor|fırla\w*)\b", re.I)
DUMP_RX = re.compile(
    r"\b(plunge[sd]?|crash(?:es|ed)?|slump(?:s|ed)?|tumble[sd]?|slide[sd]?|drop(?:s|ped)?|dip(?:s|ped)?|"
    r"fall(?:s|ing)?|düşüş\w*|çakıl\w*|gerile\w*)\b", re.I)

MAX_REPORTS = 60


# ---------------------------------------------------------------- yardımcılar
def _f(x, dflt=0.0):
    try:
        v = float(x)
        if v != v:  # NaN
            return dflt
        return v
    except Exception:  # noqa: BLE001
        return dflt


def _fmt(ts, fmt="%d.%m %H:%M"):
    try:
        return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).strftime(fmt)
    except Exception:  # noqa: BLE001
        return "—"


def _local(tag):
    return str(tag).split("}")[-1]


def parse_ts(s):
    """RSS pubDate (RFC 822) veya Atom (ISO 8601) → unix saniye (0 = bilinmiyor)."""
    s = str(s or "").strip()
    if not s:
        return 0
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d is not None:
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return int(d.timestamp())
    except Exception:  # noqa: BLE001
        pass
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00")[:32])
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return int(d.timestamp())
    except Exception:  # noqa: BLE001
        return 0


def parse_feed(text, limit=80):
    """RSS/Atom (Google News, Reddit) → [{"title","t","source","link"}]. Ağ yok."""
    out = []
    if not text:
        return out
    try:
        root = ET.fromstring(text)
    except Exception:  # noqa: BLE001
        return out
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = ""
        link = ""
        when = ""
        src = ""
        try:
            for ch in list(el):
                tag = _local(ch.tag)
                if tag == "title":
                    title = str(ch.text or "").strip()
                elif tag == "link":
                    link = str(ch.get("href") or ch.text or "").strip()
                elif tag in ("pubDate", "published", "updated"):
                    when = str(ch.text or "").strip()
                elif tag == "source":
                    src = str(ch.text or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if not title:
            continue
        if src and title.endswith(" - " + src):
            title = title[:-(len(src) + 3)].strip()
        out.append({"title": title[:220], "t": parse_ts(when), "source": src[:40], "link": link[:300]})
        if len(out) >= limit:
            break
    return out


def _get_text(url, headers=None):
    try:
        return http_get(url, timeout=20, retries=1, pause=0.4, headers=headers)
    except Exception:  # noqa: BLE001
        return None


def news_search(term, lang="en", days=2):
    """Google News RSS araması — gerçek manşetler (anahtarsız)."""
    q = urllib.parse.quote(str(term) + " when:%dd" % max(1, int(days)))
    if lang == "tr":
        url = "https://news.google.com/rss/search?q=" + q + "&hl=tr&gl=TR&ceid=TR:tr"
    else:
        url = "https://news.google.com/rss/search?q=" + q + "&hl=en-US&gl=US&ceid=US:en"
    return parse_feed(_get_text(url), 60)


def forum_search(tv_symbol, limit=40):
    """TradingView Fikirleri akışı — o sembolde traderlar/forum ne yazıyor (ücretsiz RSS)."""
    if not tv_symbol:
        return []
    url = ("https://www.tradingview.com/feed/?symbol="
           + urllib.parse.quote(str(tv_symbol), safe=":"))
    txt = _get_text(url, headers={"Accept": "application/rss+xml, application/xml, "
                                            "text/xml;q=0.9, */*;q=0.8"})
    return parse_feed(txt, limit)


def web_research(inst, since_ts, now, diag=None):
    """O saatlerin gerçek internet başlıkları: Google News (EN+TR) + TradingView fikirleri."""
    inst = inst or {}
    out = {"queries": [], "news": [], "forums": [], "ok": False, "forum_ok": False, "errors": []}
    iid = inst.get("id")
    terms = NEWS_TERMS.get(iid) or (str(inst.get("name_tr") or iid or ""), "")
    seen = set()
    for pair in ((terms[0] if len(terms) > 0 else "", "en"),
                 (terms[1] if len(terms) > 1 else "", "tr")):
        term, lang = pair
        if not term:
            continue
        items = news_search(term, lang, 2)
        out["queries"].append(term)
        if not items and len(out["errors"]) < 4:
            out["errors"].append("haber boş: " + term)
        for it in items:
            t = int(it.get("t") or 0)
            if t and t < since_ts:
                continue
            key = re.sub(r"\W+", " ", str(it.get("title") or "").lower())[:70]
            if not key or key in seen:
                continue
            seen.add(key)
            it2 = dict(it)
            it2["lang"] = lang
            out["news"].append(it2)
    out["news"].sort(key=lambda x: -int(x.get("t") or 0))
    out["news"] = out["news"][:8]
    out["ok"] = bool(out["news"])
    # topluluk/forum akışı: TradingView fikirleri (aynı sembol)
    items = forum_search(inst.get("tv"))
    if not items and len(out["errors"]) < 6:
        out["errors"].append("forum boş: " + str(inst.get("tv") or "?"))
    for it in items:
        t = int(it.get("t") or 0)
        if t and t < since_ts:
            continue
        it2 = dict(it)
        it2["sub"] = "TradingView Fikirleri"
        out["forums"].append(it2)
    out["forums"].sort(key=lambda x: -int(x.get("t") or 0))
    out["forums"] = out["forums"][:4]
    out["forum_ok"] = bool(out["forums"])
    if out["errors"] and diag is not None:
        diag.setdefault("postmortem_web", []).extend(out["errors"][:4])
    return out


def fresh_bars(inst, market, diag=None):
    """H1 (1 ay) + D1 (1 yıl) taze veri; kriptoda Binance → Yahoo → taramanın verisi."""
    inst = inst or {}
    out = {"h1": None, "d1": None, "src": "tarama", "shift": 0.0, "errors": []}
    tv_sym = str(inst.get("tv") or "")
    if tv_sym.upper().startswith("BINANCE:"):
        try:
            bsym = tv_sym.split(":", 1)[1]
            out["h1"] = binance_bars(bsym, "1h", 720)
            out["d1"] = binance_bars(bsym, "1d", 400)
            out["src"] = "binance"
        except Exception as e:  # noqa: BLE001
            out["errors"].append("binance: " + str(e)[:100])
    ysym = inst.get("yahoo")
    if ysym and out["h1"] is None:
        try:
            h = yahoo_bars(ysym, "1h", "1mo")
            out["h1"] = h["bars"]
            out["src"] = "yahoo"
        except Exception as e:  # noqa: BLE001
            out["errors"].append("h1: " + str(e)[:100])
    if ysym and out["d1"] is None:
        try:
            d = yahoo_bars(ysym, "1d", "1y")
            out["d1"] = d["bars"]
        except Exception as e:  # noqa: BLE001
            out["errors"].append("d1: " + str(e)[:100])
    if out["h1"] is None and market:
        out["h1"] = list(market.get("h1") or []) or None
    if out["d1"] is None and market:
        out["d1"] = list(market.get("d1") or []) or None
    # altın/gümüş: vadeli (GC=F) → spot farkı taramanın baz düzeltmesiyle hizala
    off = _f(((market or {}).get("log") or {}).get("basis_offset"), 0.0)
    if out["src"] == "yahoo" and off and out["h1"]:
        out["shift"] = off
        try:
            for b in out["h1"]:
                for k in ("o", "h", "l", "c"):
                    b[k] = float(b[k]) + off
        except Exception:  # noqa: BLE001
            pass
    return out


def _dxy_bars():
    try:
        return yahoo_bars("DX-Y.NYB", "1h", "5d")["bars"]
    except Exception:  # noqa: BLE001
        return None


def _idx_at(bars, ts):
    """ts'de ya da ondan önce kapanmış son barın indeksi (-1 = yok)."""
    lo, hi = 0, len(bars) - 1
    ans = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        try:
            bt = int(bars[mid]["t"])
        except Exception:  # noqa: BLE001
            return ans
        if bt <= int(ts):
            ans = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return ans


def _close_at(bars, ts):
    k = _idx_at(bars or [], ts)
    if k < 0:
        return None
    try:
        return float(bars[k]["c"])
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- depo
def load_store(root):
    st = read_json(os.path.join(root, "state", "postmortems.json"), None)
    if not isinstance(st, dict):
        st = {}
    st.setdefault("updated", 0)
    if not isinstance(st.get("reports"), list):
        st["reports"] = []
    return st


def load_learning(root):
    lr = read_json(os.path.join(root, "state", "learning.json"), None)
    if not isinstance(lr, dict):
        lr = {}
    lr.setdefault("updated", 0)
    if not isinstance(lr.get("guards"), list):
        lr["guards"] = []
    if not isinstance(lr.get("by_cause"), dict):
        lr["by_cause"] = {}
    lr.setdefault("losses", 0)
    return lr


def already_done(store, sig_id):
    for r in store.get("reports") or []:
        if r.get("id") == sig_id:
            return True
    return False


def active_guards(learn, now):
    return [g for g in (learn.get("guards") or []) if int(g.get("until") or 0) > int(now)]


# ---------------------------------------------------------------- ölçüm
def analyze_loss(sig, inst, bars, d1bars, news_events, web, dxy_bars, now):
    """Kaybın ölçülebilir anatomisi. Yalnız veri; yorum classify/lessons içinde."""
    sig = sig or {}
    inst = inst or {}
    dec = int(sig.get("decimals") or 2)
    d = int(sig.get("dir") or 0)
    entry = _f(sig.get("entry"))
    sl = _f(sig.get("sl"), entry)
    risk = _f(sig.get("risk")) or abs(entry - sl)
    exitp = _f(sig.get("exit"), sl) if sig.get("exit") is not None else sl
    t_in = int(sig.get("filled_at") or sig.get("created_at") or now)
    t_out = int(sig.get("closed_at") or now)
    tps = sig.get("tps") or []
    tp1 = _f(tps[0].get("price")) if tps and isinstance(tps[0], dict) else None
    m = {
        "entry": round(entry, 6), "sl": round(sl, 6), "exit": round(exitp, 6),
        "risk": round(risk, 6), "tp1": tp1, "t_in": t_in, "t_out": t_out,
        "hold_min": max(0, int((t_out - t_in) // 60)),
        "mfe_r": round(_f(sig.get("mf_r")), 2), "mae_r": round(_f(sig.get("ma_r")), 2),
        "bars_n": len(bars or []), "after_n": 0, "dxy_chg_pct": None,
        "atr_fill": None, "risk_atr": None, "adv3_r": None, "stopbar_atr": None,
        "day_chg_pct": None, "rsi_fill": None, "adx_fill": None,
        "ema20_dist_atr": None, "d1_dir": 0, "h4_dir": 0, "d1_basis": None,
        "continued_r": None, "reverted_bars": None, "favorable_after_r": None,
        "counterfactual": [], "news_cal": [], "news_heads": len((web or {}).get("news") or []),
    }
    b = []
    for x in bars or []:
        try:
            if isinstance(x, dict) and "t" in x:
                b.append(x)
        except Exception:  # noqa: BLE001
            continue
    b.sort(key=lambda x: int(x["t"]))
    k0 = _idx_at(b, t_in)
    k1 = _idx_at(b, t_out)
    # ATR / EMA / RSI / ADX — giriş anına kadar (geleceğe bakmadan)
    if k0 >= 14:
        sub = b[:k0 + 1]
        a_s = atr(sub, 14)
        for v in reversed(a_s):
            if v:
                m["atr_fill"] = round(float(v), 6)
                break
        cs = [float(x["c"]) for x in sub]
        if k0 >= 20:
            e20 = ema(cs, 20)[-1]
            if e20 and m["atr_fill"]:
                m["ema20_dist_atr"] = round(abs(entry - float(e20)) / m["atr_fill"], 2)
        rv = rsi(cs, 14)[-1]
        if rv is not None:
            m["rsi_fill"] = round(float(rv), 1)
        if k0 >= 30:
            ax = adx(sub, 14)[-1]
            if ax is not None:
                m["adx_fill"] = round(float(ax), 1)
        if m["atr_fill"] and risk > 0:
            m["risk_atr"] = round(risk / m["atr_fill"], 2)
    # stop barı: momentum patlaması ve gün içi hareket
    if k1 >= 0 and risk > 0 and d:
        sb = b[k1]
        j = max(0, k1 - 3)
        adv_px = -(float(sb["c"]) - float(b[j]["o"])) * d
        m["adv3_r"] = round(adv_px / risk, 2)
        if m["atr_fill"]:
            bar_adv = (float(sb["h"]) - float(sb["o"])) if d < 0 else (float(sb["o"]) - float(sb["l"]))
            m["stopbar_atr"] = round(max(0.0, bar_adv) / m["atr_fill"], 2)
        day0 = (t_out // DAY) * DAY
        db = [x for x in b if day0 <= int(x["t"]) <= t_out]
        if db and float(db[0]["o"]):
            m["day_chg_pct"] = round((float(db[-1]["c"]) - float(db[0]["o"]))
                                     / float(db[0]["o"]) * 100.0, 2)
    # D1 trendi (EMA50/EMA200; yeterli bar yoksa EMA20/EMA50)
    dbars = [x for x in (d1bars or []) if isinstance(x, dict) and int(x.get("t") or 0) <= t_out + DAY]
    if len(dbars) >= 60:
        dc = [float(x["c"]) for x in dbars]
        e50 = ema(dc, 50)[-1]
        e200 = ema(dc, 200)[-1] if len(dc) >= 200 else None
        e20 = ema(dc, 20)[-1]
        if e50 is not None and e200 is not None:
            m["d1_dir"] = 1 if e50 > e200 else -1
            m["d1_basis"] = "EMA50/EMA200 (D1)"
        elif e50 is not None and e20 is not None:
            m["d1_dir"] = 1 if e20 > e50 else -1
            m["d1_basis"] = "EMA20/EMA50 (D1)"
    # H4 trendi (H1 → 4 saat)
    if len(b) >= 120:
        h4 = resample([x for x in b if int(x["t"]) <= t_out + HOUR], 4 * HOUR)
        if len(h4) >= 50:
            hc = [float(x["c"]) for x in h4]
            he20 = ema(hc, 20)[-1]
            he50 = ema(hc, 50)[-1]
            if he20 is not None and he50 is not None:
                m["h4_dir"] = 1 if he20 > he50 else -1
    # DXY aynı pencerede ne yaptı
    if dxy_bars:
        a = _close_at(dxy_bars, t_in)
        c = _close_at(dxy_bars, t_out)
        if a and c:
            m["dxy_chg_pct"] = round((c - a) / a * 100.0, 2)
    # ekonomik takvim: işlem penceresi ±30 dk
    ncal = []
    for e in news_events or []:
        try:
            if not isinstance(e, dict):
                continue
            t = int(e.get("t") or 0)
        except Exception:  # noqa: BLE001
            continue
        if t_in - 1800 <= t <= t_out + 1800:
            ncal.append({"t": t, "title": str(e.get("title") or "")[:90],
                         "country": e.get("country"), "impact": e.get("impact")})
    ncal.sort(key=lambda x: x["t"])
    m["news_cal"] = ncal[:6]
    # stop sonrası: fiyat ne yaptı, geniş SL hayatta kalır mıydı?
    after = [x for x in b if int(x["t"]) > t_out]
    m["after_n"] = len([x for x in after if int(x["t"]) % HOUR == 0])
    seq = [x for x in b if int(x["t"]) >= int(b[k1]["t"])] if k1 >= 0 else after
    if after and risk > 0 and d:
        if d < 0:
            worst = max(float(x["h"]) for x in after)
            best = min(float(x["l"]) for x in after)
        else:
            worst = min(float(x["l"]) for x in after)
            best = max(float(x["h"]) for x in after)
        m["continued_r"] = round(max(0.0, (worst - entry) * d / risk), 2)
        m["favorable_after_r"] = round(max(0.0, (best - entry) * d / risk), 2)
        for i, x in enumerate(after, 1):
            if (float(x["c"]) - entry) * d > 0:
                m["reverted_bars"] = i
                break
        cf = []
        for wider in (1.25, 1.5, 2.0):
            sl_w = entry - d * wider * risk
            alive = True
            hit_tp1 = None
            for i, x in enumerate(seq, 1):
                hit_sl = (float(x["h"]) >= sl_w) if d < 0 else (float(x["l"]) <= sl_w)
                if hit_sl:
                    alive = False
                    break
                if tp1 is not None:
                    hit_tp = (float(x["l"]) <= tp1) if d < 0 else (float(x["h"]) >= tp1)
                    if hit_tp:
                        hit_tp1 = i
                        break
            cf.append({"sl_r": wider, "sl": round(sl_w, 6), "survives": bool(alive),
                       "tp1_bar": hit_tp1})
        m["counterfactual"] = cf
    return m


def classify(m, web, sig, inst):
    """Ölçümleri sebep kodlarına çevirir (her sebep bir kanıta dayanır)."""
    out = []
    sig = sig or {}
    d = int(sig.get("dir") or 0)
    side = "LONG" if d > 0 else "SHORT"
    dec = int(sig.get("decimals") or 2)

    def add(code, label, detail, weight):
        out.append({"code": code, "label": label, "detail": str(detail)[:440], "weight": int(weight)})

    heads = [h for h in ((web or {}).get("news") or []) if h.get("title")]
    sq = [h for h in heads if SQUEEZE_RX.search(str(h["title"]))]
    lsq = [h for h in heads if LONGSQ_RX.search(str(h["title"]))]
    dump = [h for h in heads if DUMP_RX.search(str(h["title"]))]
    if d < 0 and sq:
        h0 = sq[0]
        add("short_squeeze", "Short sıkışması (kısa tasfiye)",
            "Manşetlerde %d kez sıkışma/tasfiye geçiyor: “%s”%s, %s UTC"
            % (len(sq), h0["title"], (" (%s)" % h0["source"]) if h0.get("source") else "",
               _fmt(h0.get("t"))), 5)
    if d > 0 and (lsq or (sq and dump)):
        h0 = (lsq or sq)[0]
        add("long_squeeze", "Long sıkışması (uzun tasfiye)",
            "Manşetlerde %d kez uzun tasfiye/düşüş geçiyor: “%s”%s"
            % (len(lsq or sq), h0["title"], (" (%s)" % h0["source"]) if h0.get("source") else ""), 5)
    adv3 = m.get("adv3_r")
    sba = m.get("stopbar_atr")
    if (adv3 is not None and adv3 >= 1.0) or (sba is not None and sba >= 1.5):
        bits = []
        if adv3 is not None:
            bits.append("3 saatte %.2fR aleyhte" % adv3)
        if sba is not None:
            bits.append("stop barı %.2f ATR" % sba)
        add("momentum_burst", "Ani momentum patlaması", " · ".join(bits), 4)
    nc = [e for e in (m.get("news_cal") or []) if e.get("impact") == "high"]
    if nc:
        e0 = nc[0]
        add("news_shock", "Haber şoku (yüksek etkili takvim olayı)",
            "%s (%s, %s UTC)" % (e0.get("title"), e0.get("country"), _fmt(e0.get("t"))), 4)
    if m.get("d1_dir") and d and m["d1_dir"] != d:
        add("dir_against_d1", "D1 trendine karşı işlem",
            "D1 trendi %s (%s); sinyal %s idi"
            % ("yukarı" if m["d1_dir"] > 0 else "aşağı", m.get("d1_basis") or "EMA", side), 3)
    if m.get("h4_dir") and d and m["h4_dir"] != d:
        add("dir_against_h4", "H4 trendine karşı işlem",
            "H4 EMA20/EMA50 %s; sinyal %s idi"
            % ("yukarı" if m["h4_dir"] > 0 else "aşağı", side), 3)
    if m.get("day_chg_pct") is not None and m["day_chg_pct"] * (1 if d < 0 else -1) >= 2.0:
        add("day_extreme", "Gün içi güçlü hareket (sinyalin tersine)",
            "Gün başından beri %+.2f%% — %s yönlü sinyalin aleyhine" % (m["day_chg_pct"], side), 3)
    if m.get("adx_fill") is not None and m["adx_fill"] < 20:
        add("weak_trend", "Zayıf trend (ADX < 20)",
            "ADX(H1) giriş anında %.1f" % m["adx_fill"], 2)
    if m.get("ema20_dist_atr") is not None and m["ema20_dist_atr"] >= 2.0:
        add("extended", "Uzamış hareketin ucuna giriş",
            "Giriş EMA20(H1)'den %.2f ATR uzakta" % m["ema20_dist_atr"], 2)
    cf_win = [x for x in (m.get("counterfactual") or [])
              if x.get("survives") and x.get("tp1_bar")]
    if m.get("reverted_bars"):
        bits = ["Stop sonrası fiyat %d barda girişin kâr tarafına döndü" % int(m["reverted_bars"])]
        if m.get("continued_r") is not None:
            bits.append("en fazla %.2fR daha aleyhte gitti" % m["continued_r"])
        if cf_win:
            w0 = cf_win[0]
            bits.append("%.2fR stop (=%s) hayatta kalır ve TP1'i %d barda görürdü"
                        % (w0["sl_r"], fmt_num(w0["sl"], dec), int(w0["tp1_bar"])))
        add("stop_hunt", "Stop avı (likidite süpürmesi)", "; ".join(bits), 4)
    if not out:
        add("unexplained", "Belirgin tetikleyici yok",
            "Ölçülen faktörlerde eşiği aşan sebep yok (trend uyumlu, ani momentum yok, haber yok)", 1)
    out.sort(key=lambda x: -int(x.get("weight") or 0))
    seen = set()
    ded = []
    for c in out:
        if c["code"] in seen:
            continue
        seen.add(c["code"])
        ded.append(c)
    return ded


def lessons(m, causes, sig, inst):
    """Rapordan çıkan dersler (kısa, somut, ölçüme dayalı)."""
    out = []
    codes = {c["code"] for c in causes}
    dec = int((sig or {}).get("decimals") or 2)
    if "short_squeeze" in codes or "long_squeeze" in codes:
        out.append("Kayıp bir sıkışma/tasfiye dalgasında geldi: yön doğru olsa bile sıkışma anında "
                   "stop likidite süpürmesine açık.")
    cf = [x for x in (m.get("counterfactual") or []) if x.get("survives") and x.get("tp1_bar")]
    if cf and ("stop_hunt" in codes or "short_squeeze" in codes or "long_squeeze" in codes):
        w = cf[0]
        out.append("Stop süpürmenin içindeydi: %.2fR stop (%s) hayatta kalıyor ve TP1'i %d barda görüyordu."
                   % (w["sl_r"], fmt_num(w["sl"], dec), int(w["tp1_bar"])))
    if "momentum_burst" in codes:
        bits = []
        if m.get("adv3_r") is not None:
            bits.append("3 saatte %.2fR" % m["adv3_r"])
        if m.get("stopbar_atr") is not None:
            bits.append("stop barı %.2f ATR" % m["stopbar_atr"])
        out.append("Ters yöne ani momentum vardı (%s): sinyal momentum barının karşısında açılmış."
                   % ", ".join(bits))
    if "dir_against_d1" in codes:
        out.append("Kurulum D1 trendine karşıydı; trende karşı kurgularda skor eşiği yükseltilmeli.")
    if "news_shock" in codes:
        out.append("Yüksek etkili takvim olayı penceresindeydi; haber öncesi/sonrası bekleme daha sıkı olmalı.")
    if "weak_trend" in codes:
        out.append("ADX(H1) %.1f ile zayıf trendde açılmış; yatay piyasada stop daha kolay avlanır."
                   % m["adx_fill"])
    if not out:
        out.append("Kayıp olağan dağılım içinde; kural değişikliği gerekmiyor.")
    return out[:4]


def guards_for(rep, now):
    """Raporu canlı taramaya uygulanacak korumaya çevirir (tek skor şartı + gerekirse kurgu kapatma)."""
    codes = {c["code"] for c in (rep.get("causes") or [])}
    iid = rep.get("instrument")
    d = int(rep.get("dir") or 0)
    out = []
    bump = 0
    hours = 0
    why = ""
    if "short_squeeze" in codes or "long_squeeze" in codes:
        bump, hours = 6, 24
        why = "sıkışma/tasfiye sonrası aynı yöne sinyal: skor eşiği +6 (24 sa)"
    if "momentum_burst" in codes:
        if "dir_against_d1" in codes or "dir_against_h4" in codes:
            if 8 > bump:
                bump, hours = 8, 24
                why = "trende karşı ani momentum kaybı: skor eşiği +8 (24 sa)"
        elif bump < 4:
            bump, hours = 4, 12
            why = "ani momentum kaybı sonrası aynı yöne sinyal: skor eşiği +4 (12 sa)"
    if "news_shock" in codes and bump < 5:
        bump, hours = 5, 12
        why = "haber şoku sonrası aynı yöne sinyal: skor eşiği +5 (12 sa)"
    if bump:
        out.append({"kind": "score_bump", "instrument": iid, "dir": d, "bump": bump,
                    "hours": hours, "until": now + hours * HOUR, "why": why})
    if "dir_against_d1" in codes and rep.get("setup") in ("SWEEP", "REVERSAL"):
        out.append({"kind": "block_setup", "instrument": iid, "dir": d, "setup": rep.get("setup"),
                    "hours": 12, "until": now + 12 * HOUR,
                    "why": "D1 trendine karşı %s stop oldu: 12 sa aynı kurgu kapatıldı" % rep.get("setup")})
    return out


def guard_check(learn, res, now):
    """Yeni sinyal adayına öğrenme kurallarını uygular. (ok, neden) döner."""
    for g in (learn or {}).get("guards") or []:
        try:
            if int(g.get("until") or 0) <= int(now):
                continue
            if g.get("instrument") != res.get("id"):
                continue
            if int(g.get("dir") or 0) not in (0, int(res.get("dir") or 0)):
                continue
            kind = g.get("kind")
            if kind == "block_setup" and (g.get("setup") or "") == (res.get("setup") or ""):
                return False, "öğrenme: " + str(g.get("why") or "kayıp sonrası kurgu kapatıldı")
            if kind == "score_bump":
                bump = _f(g.get("bump"))
                thr = _f(res.get("threshold"), 70.0)
                sc = _f(res.get("score"))
                if sc < thr + bump:
                    return False, ("öğrenme: %s (skor %.0f < %.0f)"
                                   % (g.get("why") or "kayıp sonrası skor şartı", sc, thr + bump))
        except Exception:  # noqa: BLE001
            continue
    return True, None


def build_report(sig, inst, bars, d1bars, news_events, web, dxy_bars, now):
    """Tek kayıp için tam rapor sözlüğü."""
    sig = sig or {}
    inst = inst or {}
    m = analyze_loss(sig, inst, bars, d1bars, news_events, web, dxy_bars, now)
    causes = classify(m, web, sig, inst)
    les = lessons(m, causes, sig, inst)
    d = int(sig.get("dir") or 0)
    trade = {}
    for k in ("id", "instrument", "name", "dir", "entry", "sl", "exit", "r", "risk", "tps",
              "filled_at", "closed_at", "created_at", "decimals", "grade", "score",
              "setup", "setup_label", "group", "point_value", "mf_r", "ma_r"):
        if k in sig:
            trade[k] = sig.get(k)
    return {
        "id": sig.get("id"), "instrument": sig.get("instrument"),
        "name": inst.get("name_tr") or sig.get("name") or sig.get("instrument"),
        "group": inst.get("group") or sig.get("group"),
        "dir": d, "dir_label": "LONG" if d > 0 else "SHORT",
        "grade": sig.get("grade"), "score": sig.get("score"),
        "setup": sig.get("setup"), "setup_label": sig.get("setup_label") or sig.get("setup"),
        "entry": sig.get("entry"), "sl": sig.get("sl"),
        "exit": (sig.get("exit") if sig.get("exit") is not None else sig.get("sl")),
        "r": sig.get("r"), "risk": sig.get("risk"), "decimals": sig.get("decimals"),
        "t_in": m["t_in"], "t_out": m["t_out"], "created": now,
        "causes": causes, "primary": causes[0]["code"] if causes else None,
        "lessons": les, "metrics": m,
        "news": (web or {}).get("news") or [], "forums": (web or {}).get("forums") or [],
        "queries": (web or {}).get("queries") or [],
        "web_ok": bool((web or {}).get("ok")), "forum_ok": bool((web or {}).get("forum_ok")),
        "news_cal": m.get("news_cal") or [],
        "complete": bool(int(m.get("after_n") or 0) >= 2),
        "enrich_tries": 0, "guards": [], "phase": "new", "note": None,
        "trade": trade,
    }


def trim(rep):
    """Dashboard için kısa kopya (state/signals.json içine gömülür)."""
    m = rep.get("metrics") or {}
    return {
        "id": rep.get("id"), "instrument": rep.get("instrument"), "name": rep.get("name"),
        "dir": rep.get("dir"), "dir_label": rep.get("dir_label"), "grade": rep.get("grade"),
        "score": rep.get("score"), "setup": rep.get("setup"),
        "setup_label": rep.get("setup_label"), "entry": rep.get("entry"), "sl": rep.get("sl"),
        "exit": rep.get("exit"), "r": rep.get("r"), "decimals": rep.get("decimals"),
        "t_in": rep.get("t_in"), "t_out": rep.get("t_out"),
        "causes": [{"code": c.get("code"), "label": c.get("label"), "detail": c.get("detail")}
                   for c in (rep.get("causes") or [])[:5]],
        "lessons": (rep.get("lessons") or [])[:4],
        "news": [{"t": h.get("t"), "title": h.get("title"), "source": h.get("source")}
                 for h in (rep.get("news") or [])[:3]],
        "forums": [{"t": h.get("t"), "title": h.get("title"), "sub": h.get("sub")}
                   for h in (rep.get("forums") or [])[:2]],
        "guards": rep.get("guards") or [],
        "metrics": {k: m.get(k) for k in ("risk_atr", "adv3_r", "stopbar_atr", "day_chg_pct",
                                           "after_n", "reverted_bars", "counterfactual",
                                           "adx_fill", "atr_fill", "continued_r", "d1_dir",
                                           "h4_dir", "dxy_chg_pct")},
        "complete": rep.get("complete"), "phase": rep.get("phase"),
    }


# ---------------------------------------------------------------- kayıt/öğrenme
def _apply_learn(learn, guards, rep, now, extend=False, count=True):
    """Korumaları ve sebep sayaçlarını işler; rep["guards"] bu rapora uygulanan kurallar."""
    act = learn.setdefault("guards", [])
    keep = []
    for g in guards or []:
        gg = dict(g)
        gg["id"] = "%s:%s:%s:%d:%s:%s" % (rep.get("id"), gg.get("kind"), gg.get("instrument"),
                                         int(gg.get("dir") or 0), gg.get("setup") or "",
                                         gg.get("bump") or "")
        gg["created"] = int(now)
        gg["source"] = rep.get("id")
        dup = None
        for cur in act:
            if cur.get("id") == gg["id"] and int(cur.get("until") or 0) > int(now):
                dup = cur
                break
        if dup is not None:
            if extend:
                dup["until"] = max(int(dup.get("until") or 0), int(gg.get("until") or 0))
            keep.append(dup)
            continue
        act.append(gg)
        keep.append(gg)
    learn["guards"] = [g for g in act if int(g.get("until") or 0) > int(now) - 7 * DAY][-40:]
    rep["guards"] = keep
    if count:
        bc = learn.setdefault("by_cause", {})
        for c in rep.get("causes") or []:
            k = c.get("code")
            if not k:
                continue
            cur = bc.get(k) or {"n": 0, "last": 0, "label": c.get("label")}
            cur["n"] = int(cur.get("n") or 0) + 1
            cur["last"] = int(now)
            cur["label"] = c.get("label")
            bc[k] = cur
        learn["losses"] = int(learn.get("losses") or 0) + 1
    learn["updated"] = int(now)
    return keep


def report_text(rep):
    """Telefon bildirimi / okunur rapor metni."""
    dec = int(rep.get("decimals") or 2)
    m = rep.get("metrics") or {}
    side = "LONG" if int(rep.get("dir") or 0) > 0 else "SHORT"
    r = _f(rep.get("r"))
    hold = int(m.get("hold_min") or 0)
    lines = [
        "%s %s · %s · %s · skor %.0f/100" % (rep.get("instrument"), side, rep.get("setup"),
                                              rep.get("grade"), _f(rep.get("score"))),
        "Sonuç: %+.2fR · giriş %s → stop %s" % (r, fmt_num(rep.get("entry"), dec),
                                                fmt_num(rep.get("exit"), dec)),
        "Risk %s%s · süre %d sa %d dk · MFE %+.2fR / MAE %+.2fR"
        % (fmt_num(m.get("risk"), dec),
           (" = %.2f ATR" % m["risk_atr"]) if m.get("risk_atr") else "",
           hold // 60, hold % 60, _f(m.get("mfe_r")), _f(m.get("mae_r"))),
    ]
    lines.append("")
    lines.append("Neden (kanıt):")
    for c in (rep.get("causes") or [])[:5]:
        lines.append("• %s — %s" % (c.get("label"), c.get("detail")))
    news = rep.get("news") or []
    if news:
        lines.append("")
        lines.append("İnternet (o saatlerin başlıkları):")
        for h in news[:3]:
            lines.append("• %s · %s%s" % (_fmt(h.get("t")), h.get("title"),
                                          (" (%s)" % h["source"]) if h.get("source") else ""))
    for h in (rep.get("forums") or [])[:2]:
        lines.append("• forum · %s" % h.get("title"))
    les = rep.get("lessons") or []
    if les:
        lines.append("")
        lines.append("Ders:")
        for s in les[:3]:
            lines.append("• " + s)
    gs = rep.get("guards") or []
    if gs:
        lines.append("")
        lines.append("Uygulanan kural:")
        for g in gs[:3]:
            lines.append("• %s" % g.get("why"))
    return "\n".join(lines)[:3500]


def _notify(rep, cfg, phase, diag=None):
    side = "LONG" if int(rep.get("dir") or 0) > 0 else "SHORT"
    name = rep.get("name") or rep.get("instrument")
    if phase == "update":
        title = "🩺 Kayıp raporu güncellendi · %s %s" % (name, side)
    else:
        title = "🩺 Kayıp raporu · %s %s" % (name, side)
    text = report_text(rep)
    res = ntfy_publish(cfg, title, text, priority=4, tags=["microscope"],
                       click=cfg.get("dashboard_url"))
    if diag is not None:
        diag.setdefault("notifications", []).append(
            {"kind": "postmortem_" + str(phase), "id": rep.get("id"), "ok": res.get("ok"),
             "status": res.get("status"),
             "err": res.get("error") or (res.get("text") if not res.get("ok") else None)})
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = telegram_send(cfg, title + "\n\n" + text)
        if diag is not None:
            diag["notifications"].append({"kind": "telegram_postmortem_" + str(phase),
                                          "id": rep.get("id"), "ok": tr.get("ok")})


def process(root, cfg, watchlist, loss_sigs, markets, now, diag=None):
    """Yeni kayıpları inceler, eski eksik raporları stop sonrası barlarla tamamlar."""
    store = load_store(root)
    learn = load_learning(root)
    changed = False
    # Rapor güncellenirken (phase: update) trade kopyasında r yoktu → raporun r'si
    # kayboluyordu (panelde +0,00R). Eksik r'yi geçmiş kaydından tamamla; trade'e de yaz.
    # Grafik doğrulama sonucu sonradan değiştirdiyse (ör. STOP → TP1/FULL) stop raporu
    # arşivlenir: korumaları ve sebep sayacı geri alınır (kayıp sayılmaz).
    try:
        hist = {}
        for rec in read_jsonl(os.path.join(root, "state", "history.jsonl")):
            if isinstance(rec, dict) and rec.get("id"):
                hist[rec["id"]] = rec
        for rep in store.get("reports") or []:
            if not isinstance(rep, dict):
                continue
            rid = rep.get("id")
            hrec = hist.get(rid) or {}
            if rep.get("r") is None and hrec.get("filled") and hrec.get("r") is not None:
                rep["r"] = round(float(hrec["r"]), 3)
                if isinstance(rep.get("trade"), dict):
                    rep["trade"]["r"] = rep["r"]
                changed = True
            st_ = str(hrec.get("status") or "")
            if rid and st_ and hrec.get("filled") and st_ != "SL" \
                    and rep.get("phase") != "corrected":
                rep["phase"] = "corrected"
                rep["note"] = ("Grafik doğrulama sonucu sonradan düzeltti: %s (%+.2fR) — "
                               "stop raporu arşivlendi." % (st_, float(hrec.get("r") or 0.0)))
                learn["guards"] = [g for g in (learn.get("guards") or [])
                                   if not str(g.get("id") or "").startswith(str(rid) + ":")]
                bc = learn.get("by_cause") or {}
                for c in rep.get("causes") or []:
                    k = c.get("code")
                    if k in bc and int(bc[k].get("n") or 0) > 0:
                        bc[k]["n"] = int(bc[k]["n"]) - 1
                learn["losses"] = max(0, int(learn.get("losses") or 0) - 1)
                changed = True
    except Exception:  # noqa: BLE001
        pass
    new_reports = []
    wl = {}
    for w in watchlist or []:
        if isinstance(w, dict) and w.get("id"):
            wl[w["id"]] = w
    news_cache = None
    dxy_cache = None
    dxy_tried = False
    for sig in loss_sigs or []:
        try:
            sid = sig.get("id")
            if not sid or already_done(store, sid):
                continue
            iid = sig.get("instrument")
            inst = wl.get(iid) or {"id": iid, "name_tr": sig.get("name"), "group": sig.get("group")}
            mk = (markets or {}).get(iid) or {}
            t_in = int(sig.get("filled_at") or sig.get("created_at") or now)
            if news_cache is None:
                news_cache = []
                try:
                    news_cache = newscal.ensure(root, t_in - DAY,
                                                int(sig.get("closed_at") or now) + HOUR, [])
                except Exception as e:  # noqa: BLE001
                    if diag is not None:
                        diag.setdefault("errors", []).append("otopsi takvim: " + repr(e)[:120])
            if not dxy_tried:
                dxy_tried = True
                dxy_cache = _dxy_bars()
            fb = fresh_bars(inst, mk, diag)
            web = web_research(inst, max(0, t_in - 12 * HOUR), now, diag)
            rep = build_report(sig, inst, fb.get("h1"), fb.get("d1"), news_cache, web,
                               dxy_cache, now)
            store["reports"].insert(0, rep)
            _apply_learn(learn, guards_for(rep, now), rep, now, count=True)
            _notify(rep, cfg, "new", diag)
            new_reports.append(rep)
            changed = True
        except Exception as e:  # noqa: BLE001
            if diag is not None:
                diag.setdefault("errors", []).append("%s otopsi: %s" % (sig.get("id"), repr(e)[:140]))
    # eksik raporlar: stop sonrası fiyat ne yaptı (tekrar tekrar değil, sınırlı)
    rich = 0
    for rep in list((store.get("reports") or [])[:15]):
        if rich >= 2:
            break
        try:
            if rep.get("complete") or rep.get("phase") == "corrected":
                continue
            t_out = int(rep.get("t_out") or 0)
            if now - t_out < HOUR + 600:
                continue
            tries = int(rep.get("enrich_tries") or 0)
            if tries >= 8:
                rep["complete"] = True
                rep["note"] = "Stop sonrası yeterli yeni bar gelmedi; rapor bu hâliyle kapatıldı."
                changed = True
                continue
            rep["enrich_tries"] = tries + 1
            changed = True
            iid = rep.get("instrument")
            inst = wl.get(iid) or {"id": iid, "name_tr": rep.get("name"), "group": rep.get("group")}
            mk = (markets or {}).get(iid) or {}
            if not dxy_tried:
                dxy_tried = True
                dxy_cache = _dxy_bars()
            fb = fresh_bars(inst, mk, diag)
            web = {"queries": rep.get("queries") or [], "news": rep.get("news") or [],
                   "forums": rep.get("forums") or [], "ok": rep.get("web_ok"),
                   "forum_ok": rep.get("forum_ok")}
            rep2 = build_report(rep.get("trade") or {}, inst, fb.get("h1"), fb.get("d1"),
                                rep.get("news_cal") or [], web, dxy_cache, now)
            if int((rep2.get("metrics") or {}).get("after_n") or 0) < 1:
                continue
            rep2["phase"] = "update"
            rep2["created"] = rep.get("created") or now
            rep2["enrich_tries"] = tries + 1
            rep2["complete"] = bool(int(rep2["metrics"].get("after_n") or 0) >= 2
                                    or (now - t_out) >= 6 * HOUR)
            idx = store["reports"].index(rep)
            store["reports"][idx] = rep2
            _apply_learn(learn, guards_for(rep2, now), rep2, now, extend=False, count=False)
            # "güncellendi" bildirimi her denemede değil, yalnız rapor tamamlanınca (1 kez) gitsin
            # (eskiden bar sayısı 2'ye ulaşana kadar her taramada gidiyordu → bildirim spamı)
            if rep2.get("complete"):
                _notify(rep2, cfg, "update", diag)
            rich += 1
        except Exception as e:  # noqa: BLE001
            if diag is not None:
                diag.setdefault("errors", []).append("otopsi guncelleme: " + repr(e)[:120])
    # kuralı yazılmamış raporlar (ör. eski sürümle üretilmiş) için korumayı tamamla
    fixed = 0
    for rep in (store.get("reports") or [])[:10]:
        if rep.get("guards") or rep.get("phase") == "corrected" or fixed >= 3:
            continue
        try:
            gs = guards_for(rep, int(rep.get("t_out") or now))
            gs = [g for g in gs if int(g.get("until") or 0) > int(now)]
            if not gs:
                continue
            _apply_learn(learn, gs, rep, now, count=False)
            fixed += 1
            changed = True
        except Exception:  # noqa: BLE001
            continue
    if changed:
        store["reports"] = (store.get("reports") or [])[:MAX_REPORTS]
        store["updated"] = int(now)
        learn["updated"] = int(now)
        write_json(os.path.join(root, "state", "postmortems.json"), store)
        write_json(os.path.join(root, "state", "learning.json"), learn)
    return {"changed": changed, "reports": new_reports, "store": store, "learn": learn}
