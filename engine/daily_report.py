#!/usr/bin/env python3
"""Gün sonu raporu — dashboard'dan bağımsız, aşırı sade günlük özet.

Her gün Türkiye saati 23:50'de radar nöbetçisi (`engine/watch.py`) tarafından çalıştırılır
(`--schedule`); zamanlanmış yedek koşu 00:30 TR'dedir (cron gecikirse rapor yine gider).
- `state/` dosyalarını okur (paper, signals, performance, learning),
- `reports/<YYYY-MM-DD>/` klasörüne raporu yazar:
    rapor.html (grafiklerle), rapor.md (sade yazı), rapor.json (veri),
    grafik-gunluk.png, grafik-hesap.png,
- raporu telefonuna mesaj olarak gönderir (ntfy + varsa Telegram),
- `reports/index.html` arşivini yeniler.

Dashboard'a (web/) hiç dokunmaz; kendi klasörü `reports/` içinde yaşar.

Not: kâğıt hesap P&L'leri USD'dir; USDJPY gibi JPY kotasyonlu işlemler fiyata
bölünerek çevrilir (`state/paper.json` → `pnl_div: "price"`). Kod değişince bu
workflow yeniden koşup bugünün rapor dosyalarını tazeler (mesaj tekrar gitmez).
"""
import argparse
import calendar
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json, write_json, fmt_num
from notify import ntfy_publish, telegram_send
import report_view as rv

TZ = 3 * 3600  # Türkiye saati (UTC+3)

MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
          "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
WEEKDAYS = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

COUNTRY_TR = {
    "USD": "ABD", "EUR": "Euro Bölgesi", "GBP": "İngiltere", "JPY": "Japonya",
    "AUD": "Avustralya", "CAD": "Kanada", "CHF": "İsviçre", "NZD": "Yeni Zelanda",
    "CNY": "Çin", "TRY": "Türkiye",
}

PLAIN_RESULT = {
    "TP3": "hedefe ulaştı, kârla kapandı",
    "FULL": "hedefe ulaştı, kârla kapandı",
    "TP2": "kısmen kâr aldı",
    "TP1": "kısmen kâr aldı",
    "SL": "zararla kapandı",
    "EXPIRED": "süresi doldu",
    "INVALID": "işlem açılmadı (kurgu bozuldu)",
    "MISSED": "giriş gelmeden kaçtı",
}


# ---------------------------------------------------------------- tarih / biçim
def day_of(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(int(ts) + TZ))


def day_bounds(day):
    base = calendar.timegm(time.strptime(day, "%Y-%m-%d"))
    d_start = base - TZ
    return d_start, d_start + 86400


def day_label(day):
    g = time.gmtime(calendar.timegm(time.strptime(day, "%Y-%m-%d")))
    return "%d %s %d %s" % (g.tm_mday, MONTHS[g.tm_mon - 1], g.tm_year, WEEKDAYS[g.tm_wday])


def short_day(day):
    g = time.gmtime(calendar.timegm(time.strptime(day, "%Y-%m-%d")))
    return "%02d.%02d" % (g.tm_mday, g.tm_mon)


def short_date(day):
    g = time.gmtime(calendar.timegm(time.strptime(day, "%Y-%m-%d")))
    return "%02d.%02d.%d" % (g.tm_mday, g.tm_mon, g.tm_year)


def day_list(last_day, n):
    d_start, _ = day_bounds(last_day)
    return [day_of(d_start - i * 86400) for i in range(n - 1, -1, -1)]


def money(x):
    return fmt_num(float(x), 2) + " $"


def signed_money(x):
    x = float(x)
    s = fmt_num(x, 2)
    if x > 0:
        s = "+" + s
    return s + " $"


def r_txt(x):
    try:
        x = float(x)
    except Exception:  # noqa: BLE001
        return "—"
    s = fmt_num(x, 2)
    if x > 0:
        s = "+" + s
    return s + "R"


def short_name(nm, fallback=""):
    nm = str(nm or fallback or "")
    if " / " in nm:
        nm = nm.split(" / ")[0]
    return nm.strip() or str(fallback or "")


# ---------------------------------------------------------------- veri toplama
def _outcome(t):
    r = t.get("r")
    if r is None:
        rs = float(t.get("risk_usd") or 0.0)
        r = float(t.get("pnl") or 0.0) / rs if rs else 0.0
    r = float(r)
    if r > 0.05:
        return "win"
    if r < -0.05:
        return "loss"
    return "be"


# ---------------------------------------------------------------- hatalar / çözüm
def _fix_for(text):
    """Bir hataya göre aşırı sade 'nerede, nasıl düzeltilir' cümlesi döner."""
    t = str(text).lower()
    if "429" in t or "too many requests" in t or "istek sınır" in t:
        return ("Yahoo geçici olarak isteklerini sınırladı. Bir şey yapmana gerek yok; sonraki taramada düzelir. "
                "Sık olursa config.json → twelvedata_key alanına ücretsiz Twelve Data anahtarı yaz (twelvedata.com).")
    if "twelvedata" in t or "twelve data" in t or "twelve_data" in t:
        return ("Twelve Data'ya ulaşılamadı. config.json → twelvedata_key alanındaki anahtarı kontrol et; "
                "anahtar boşsa sistem Yahoo + yedek kaynaklarla çalışmaya devam eder.")
    # "haber" kontrolü TradingView kontrolünden ÖNCE: yedek takvim mesajı "TradingView takvimi
    # kullanıldı" içeriyor; aksi hâlde yanlışlıkla "TradingView fiyat kaynağı yanıt vermedi"
    # açıklaması yazılıyordu.
    if "haber" in t and ("kullanıldı" in t or "kullanildi" in t):
        return ("Haber takvimi kaynağı geçici olarak yanıt vermedi; motor yedek takvimi kullandı, "
                "haber penceresi aynen çalışır. Bir şey yapmana gerek yok.")
    if "haber" in t:
        return ("Haber takvimi alınamadı; sonraki taramada yeniden denenir. Sürerse Actions → Piyasa Radari → "
                "son koşunun loglarında 'haber' satırına bak.")
    if "404" in t or t.startswith("tv:") or "tradingview" in t:
        return ("TradingView fiyat kaynağı yanıt vermedi; motor Yahoo fiyatını kullanıyor, sinyallere etkisi yok. "
                "Bir şey yapmana gerek yok.")
    if "telegram" in t:
        return ("Telegram mesajı gitmedi. config.json → telegram_bot_token ve telegram_chat_id doğru mu kontrol et; "
                "botu sohbete eklediğinden emin ol, sonra Actions → Piyasa Radari Test Bildirimi → Run workflow.")
    if "selftest" in t or "kendi kendini test" in t:
        return ("Kendi kendini test düştü: motor kodunda bir şey bozulmuş olabilir. Actions → Piyasa Radari → "
                "son koşunun loglarına bak; orada kırmızı adım hangi test olduğunu söyler.")
    if "gorsel" in t or "görsel" in t or "snapshot" in t or "png" in t:
        return ("Sinyal görseli çizilemedi; sonraki sinyalde yeniden denenir. Sürerse Actions loglarında "
                "'gorsel' satırına bak.")
    if "kayip" in t or "otopsi" in t or "postmortem" in t:
        return ("Kayıp raporu (otopsi) tamamlanamadı; sonraki taramada taze barlarla yeniden denenir. "
                "Sürerse Actions → Piyasa Radari → son koşunun loglarına bak.")
    if "kagit" in t or "kâğıt" in t:
        return ("Kâğıt hesap güncellenemedi; sonraki taramada düzelir. Sürerse Actions loglarında "
                "'kagit hesap' satırına bak.")
    if "düşük çözünürlük" in t or "h1 verisi" in t or "h1" in t:
        return ("H1 (saatlik) verisi gelmedi, motor günlük barlarla analiz etti (A+ verilmez). "
                "config.json → twelvedata_key alanına ücretsiz Twelve Data anahtarı yazarsan H1 yedeği açılır.")
    if "bildirim" in t or "ntfy" in t:
        return ("Mesaj gitmedi. Telefonundaki ntfy uygulamasında konuya abone olduğundan emin ol "
                "(config.json → ntfy_topic); Actions → Piyasa Radari Test Bildirimi → Run workflow ile test et.")
    if "veri" in t or "analiz boş" in t or "yetersiz" in t:
        return ("O enstrümanın verisi gelmedi. Piyasa kapalıysa (hafta sonu) normaldir; sonraki taramada düzelir. "
                "Sürerse watchlist.json'daki sembolü ve Actions loglarındaki kaynak satırını kontrol et.")
    return ("Sonraki taramada düzelip düzelmediğine bu bölümden bak. Sürerse Actions → Piyasa Radari → "
            "son koşunun loglarında hatanın nedeni yazar.")


def collect(root, cfg, day, now):
    d_start, d_end = day_bounds(day)

    wl = read_json(os.path.join(root, "watchlist.json"), []) or []
    names = {}
    for inst in wl:
        iid = inst.get("id")
        if iid:
            names[iid] = short_name(inst.get("name_tr") or iid, iid)

    pp = read_json(os.path.join(root, "state", "paper.json"), {}) or {}
    ss = read_json(os.path.join(root, "state", "signals.json"), {}) or {}
    perf = read_json(os.path.join(root, "state", "performance.json"), {}) or {}
    learn = read_json(os.path.join(root, "state", "learning.json"), {}) or {}

    # --- kâğıt hesap ---
    acct = pp.get("account") if isinstance(pp.get("account"), dict) else {}
    has_paper = bool(acct) and acct.get("balance") is not None
    balance = float(acct.get("balance") or 0.0) if has_paper else 0.0
    start_bal = float(acct.get("start") or balance) if has_paper else 0.0
    trades = pp.get("trades") if isinstance(pp.get("trades"), list) else []
    opens = pp.get("open") if isinstance(pp.get("open"), list) else []

    # "Kapanan işlemler": yalnızca girişi DOLMUŞ (gerçekten açılmış) işlemler — girişi
    # dolmadan kaçan/iptal olan sinyaller (MISSED/INVALID) işlem sayılmaz, listeye girmez
    # (eskiden "0,00 $ — başabaş" satırı olarak kapanan işlemler arasında görünüyordu).
    today_raw = [t for t in trades
                 if t.get("filled") is not False and d_start <= int(t.get("closed_at") or 0) < d_end]
    today_count = len(today_raw)
    wins = sum(1 for t in today_raw if _outcome(t) == "win")
    losses = sum(1 for t in today_raw if _outcome(t) == "loss")
    be = today_count - wins - losses
    today_pnl = round(sum(float(t.get("pnl") or 0.0) for t in today_raw), 2)

    opened_today = 0
    for t in opens + trades:
        if d_start <= int(t.get("created_at") or 0) < d_end:
            opened_today += 1

    active = ss.get("active_signals") if isinstance(ss.get("active_signals"), list) else []
    open_count = len(active)
    port = ss.get("portfolio") if isinstance(ss.get("portfolio"), dict) else {}
    open_risk = float(port.get("open_risk") or 0.0)
    if not open_risk and active:
        open_risk = sum(float(s.get("risk_pct") or 0.0) for s in active)

    # --- günlük kâr/zarar ve hesap eğrisi ---
    pnl_by_day = {}
    for t in trades:
        ct = int(t.get("closed_at") or 0)
        if not ct:
            continue
        k = day_of(ct)
        pnl_by_day[k] = pnl_by_day.get(k, 0.0) + float(t.get("pnl") or 0.0)

    days14 = day_list(day, 14)
    days30 = day_list(day, 30)
    if has_paper:
        daily = [{"day": d, "label": short_day(d), "pnl": round(pnl_by_day.get(d, 0.0), 2)}
                 for d in days14]
        curve = []
        for d in days30:
            _, d_end = day_bounds(d)
            after = 0.0
            for t in trades:
                if int(t.get("closed_at") or 0) >= d_end:
                    after += float(t.get("pnl") or 0.0)
            curve.append({"day": d, "label": short_day(d), "balance": round(balance - after, 2)})
    else:
        daily = []
        curve = []

    # --- bugün kapanan işlemler (sade dil) ---
    def _tr_time(ts, with_day=False):
        """Türkiye saatiyle saat (aynı gün değilse gün de yazılır)."""
        try:
            ts = int(ts or 0)
        except Exception:  # noqa: BLE001
            return "—"
        if not ts:
            return "—"
        return time.strftime("%d.%m %H:%M" if with_day else "%H:%M", time.gmtime(ts + TZ))

    today_trades = []
    for t in sorted(today_raw, key=lambda x: -abs(float(x.get("pnl") or 0.0))):
        iid = t.get("instrument") or ""
        pnl = float(t.get("pnl") or 0.0)
        tone = "pos" if pnl > 0.004 else ("neg" if pnl < -0.004 else "muted")
        st_ = str(t.get("status") or "")
        res_txt = PLAIN_RESULT.get(st_, str(st_ or "kapandı"))
        if st_ == "SL" and pnl > 0.004:
            res_txt = "başabaş stopu — kârla kapandı"
        op_ts = int(t.get("filled_at") or t.get("created_at") or 0)
        cl_ts = int(t.get("closed_at") or 0)
        today_trades.append({
            "id": iid,
            "name": short_name(t.get("name") or names.get(iid, iid), iid),
            "side": "AL" if int(t.get("dir") or 0) > 0 else "SAT",
            "result": res_txt,
            "pnl_txt": signed_money(pnl),
            "r_txt": r_txt(t.get("r")),
            "tone": tone,
            "open_txt": _tr_time(op_ts, day_of(op_ts) != day) if op_ts else "—",
            "close_txt": _tr_time(cl_ts) if cl_ts else "—",
        })

    best_t = max(today_raw, key=lambda x: float(x.get("pnl") or 0.0)) if today_raw else None
    worst_t = min(today_raw, key=lambda x: float(x.get("pnl") or 0.0)) if today_raw else None

    # --- sinyal karnesi (motor) ---
    pst = perf.get("stats") if isinstance(perf.get("stats"), dict) else {}
    sig_n = int(pst.get("n") or 0)
    donut = {
        "n": sig_n,
        "wins": int(pst.get("wins") or 0),
        "losses": int(pst.get("losses") or 0),
        "be": int(pst.get("be") or 0),
    }
    signal_stats = {
        "n": sig_n,
        "win_rate": float(pst.get("win_rate") or 0.0),
        "avg_r": float(pst.get("avg_r") or 0.0),
        "r_sum": float(pst.get("r_sum") or 0.0),
    }
    instruments = []
    by_inst = perf.get("by_instrument")
    if not isinstance(by_inst, dict):
        by_inst = {}
    for iid, blk in by_inst.items():
        if not isinstance(blk, dict) or not int(blk.get("n") or 0):
            continue
        instruments.append({
            "id": iid, "name": names.get(iid, iid), "n": int(blk.get("n") or 0),
            "r_sum": float(blk.get("r_sum") or 0.0),
            "avg_r": float(blk.get("avg_r") or 0.0),
            "win_rate": float(blk.get("win_rate") or 0.0),
        })
    instruments.sort(key=lambda x: -abs(x["r_sum"]))

    # --- yarın için: geçici korumalar + yaklaşan önemli haberler ---
    tomorrow_notes = []
    for g in (learn.get("guards") or []):
        if int(g.get("until") or 0) <= int(now):
            continue
        iid = g.get("instrument") or ""
        nm = names.get(iid, iid)
        d = int(g.get("dir") or 0)
        side = "AL" if d > 0 else ("SAT" if d < 0 else "")
        side_txt = (side + " ") if side else ""
        if g.get("kind") == "score_bump":
            txt = ("%s için yeni %ssinyalde gereken skor %d puan daha yüksek (geçici koruma)."
                   % (nm, side_txt, int(g.get("bump") or 0)))
        elif g.get("kind") == "block_setup":
            txt = ("%s için %s kurgusu kısa süre devre dışı (geçici koruma)."
                   % (nm, g.get("setup") or "bir"))
        else:
            txt = "%s: %s" % (nm, g.get("why") or "geçici koruma")
        if txt not in tomorrow_notes:
            tomorrow_notes.append(txt)
    tomorrow_notes = tomorrow_notes[:4]

    tomorrow_news = []
    for h in (ss.get("news") or []):
        if not isinstance(h, dict):
            continue
        try:
            ht = int(h.get("t") or 0)
        except Exception:  # noqa: BLE001
            continue
        if ht <= int(now):
            continue
        country = str(h.get("country") or "").upper()
        tomorrow_news.append({
            "t": ht,
            "when": time.strftime("%d.%m %H:%M", time.gmtime(ht + TZ)),
            "where": COUNTRY_TR.get(country, country or "Piyasa"),
            "title": str(h.get("title") or "Önemli haber"),
            "impact": h.get("impact") or "high",
        })
    tomorrow_news.sort(key=lambda x: x["t"])
    tomorrow_news = tomorrow_news[:4]

    # --- hatalar nerede, nasıl düzeltilir (state/diagnostics.json) ---
    dg = read_json(os.path.join(root, "state", "diagnostics.json"), {}) or {}
    problems = []
    seen_p = set()

    def add_problem(kind, what):
        w = str(what).strip()[:180]
        if not w or w in seen_p:
            return
        seen_p.add(w)
        problems.append({"kind": kind, "what": w, "fix": _fix_for(w)})

    if not dg:
        add_problem("Uyarı", "Tanı dosyası yok — henüz tarama yapılmamış olabilir.")
    for e in (dg.get("errors") or [])[:5]:
        add_problem("Hata", e)
    for w in (dg.get("warnings") or [])[:4]:
        add_problem("Uyarı", w)
    st = dg.get("selftest") if isinstance(dg.get("selftest"), dict) else {}
    for c in (st.get("checks") or []):
        if isinstance(c, dict) and not c.get("ok"):
            add_problem("Test", "Kendi kendini test: " + str(c.get("name") or "test"))
    for e in (st.get("errors") or [])[:3]:
        add_problem("Test", "Kendi kendini test: " + str(e))
    inst_diag = dg.get("instruments")
    if isinstance(inst_diag, dict):
        for iid, blk in inst_diag.items():
            if not isinstance(blk, dict):
                continue
            nmv = names.get(iid, iid)
            if not blk.get("ok"):
                err = str(blk.get("error") or "veri gelmedi")
                add_problem("Veri", "%s: %s" % (nmv, err[:140]))
            for w in (blk.get("warnings") or []):
                ws = str(w)
                wl = ws.lower()
                if wl.startswith("tv fiyat farkı") or wl.startswith("spot baz"):
                    continue
                # TradingView WebSocket denemesi Yedek zincire düşerse normaldir — raporu boğmasın
                if "tradingview:" in wl or wl.startswith("tv:") or wl.startswith("style "):
                    continue
                add_problem("Uyarı", "%s: %s" % (nmv, ws[:140]))
    for n in (dg.get("notifications") or []):
        if not isinstance(n, dict) or n.get("ok"):
            continue
        kind = str(n.get("kind") or "bildirim")
        what = "Bildirim gitmedi (" + kind + ")"
        if n.get("err"):
            what += ": " + str(n.get("err"))[:100]
        add_problem("Bildirim", what)
    if dg and not dg.get("ok") and not problems:
        add_problem("Uyarı", "Son tarama tam başarılı değildi.")
    problems = problems[:8]

    # --- sade başlık, alt başlık, maddeler ---
    total_pnl = round(balance - start_bal, 2) if has_paper else 0.0
    if not has_paper:
        headline = "Bugün için kâğıt hesap verisi bulunamadı."
        subline = "İlk taramanın ardından rapor dolmaya başlar."
    elif today_count == 0:
        if opened_today:
            headline = "Bugün kâğıt hesapta işlem kapanmadı; yeni sinyal açıldı."
        else:
            headline = "Bugün sakin bir gün: kapanan işlem yok."
        subline = ("%d yeni sinyal" % opened_today) if opened_today else "Yeni sinyal yok"
    elif today_pnl > 0.004:
        headline = "Bugün kâğıt hesap %s kazandı." % money(today_pnl)
        subline = _subline(today_count, wins, losses, be, opened_today)
    elif today_pnl < -0.004:
        headline = "Bugün kâğıt hesap %s kaybetti." % money(abs(today_pnl))
        subline = _subline(today_count, wins, losses, be, opened_today)
    else:
        headline = "Bugün kâğıt hesap başabaş kapandı."
        subline = _subline(today_count, wins, losses, be, opened_today)

    lines = []
    if not has_paper:
        lines.append("Kâğıt hesap henüz başlamadı ya da veri yok.")
    else:
        if today_count:
            parts = ["%d tanesi kârlı" % wins, "%d tanesi zararlı" % losses]
            if be:
                parts.append("%d tanesi başabaş" % be)
            lines.append("Bugün %d işlem kapandı: %s." % (today_count, ", ".join(parts)))
        else:
            lines.append("Bugün kâğıt hesapta işlem kapandı yok.")
        if opened_today:
            lines.append("Bugün %d yeni sinyal açıldı." % opened_today)
        else:
            lines.append("Bugün yeni sinyal açılmadı.")
        if best_t is not None and float(best_t.get("pnl") or 0.0) > 0.004:
            lines.append("En iyi işlem: %s %s, %s kazandırdı." % (
                _trade_name(best_t, names), _side(best_t), money(float(best_t.get("pnl") or 0.0))))
        if worst_t is not None and float(worst_t.get("pnl") or 0.0) < -0.004:
            lines.append("En kötü işlem: %s %s, %s kaybettirdi." % (
                _trade_name(worst_t, names), _side(worst_t),
                money(abs(float(worst_t.get("pnl") or 0.0)))))
        if open_count:
            lines.append("Şu an %d açık sinyal var (toplam risk %%%s)."
                         % (open_count, fmt_num(open_risk, 1)))
        else:
            lines.append("Şu an açık sinyal yok.")
        lines.append("Hesap %s oldu (başlangıçtan %s)." % (money(balance), signed_money(total_pnl)))

    message_notes = []
    real_probs = [p for p in problems if p.get("kind") != "Uyarı"]
    if real_probs:
        message_notes.append("Sorun: %d tane · ilki: %s (çözümü raporda)."
                             % (len(real_probs), real_probs[0]["what"][:70]))
    elif problems:
        message_notes.append("Not: %d küçük uyarı var (çözümü raporda)." % len(problems))
    if has_paper:
        if open_count:
            message_notes.append("Açık sinyal: %d (toplam risk %%%s)"
                                 % (open_count, fmt_num(open_risk, 1)))
        else:
            message_notes.append("Şu an açık sinyal yok.")
        if best_t is not None and float(best_t.get("pnl") or 0.0) > 0.004:
            message_notes.append("En iyi: %s %s, %s kazandırdı." % (
                _trade_name(best_t, names), _side(best_t), money(float(best_t.get("pnl") or 0.0))))
        if worst_t is not None and float(worst_t.get("pnl") or 0.0) < -0.004:
            message_notes.append("En kötü: %s %s, %s kaybettirdi." % (
                _trade_name(worst_t, names), _side(worst_t),
                money(abs(float(worst_t.get("pnl") or 0.0)))))

    # --- kartlar ---
    if has_paper:
        cards = [
            {"label": "Bugün", "value": signed_money(today_pnl),
             "tone": "pos" if today_pnl > 0.004 else ("neg" if today_pnl < -0.004 else ""),
             "sub": ("%d işlem kapandı" % today_count) if today_count else "işlem yok"},
            {"label": "Kâğıt hesap", "value": money(balance),
             "tone": "", "sub": "başlangıçtan " + signed_money(total_pnl)},
            {"label": "Bugün kazanan",
             "value": ("%d / %d" % (wins, today_count)) if today_count else "—",
             "tone": "pos" if wins and wins * 2 >= today_count else "",
             "sub": "kârlı / kapanan"},
            {"label": "Açık sinyal", "value": str(open_count), "tone": "",
             "sub": ("toplam risk %%%s" % fmt_num(open_risk, 1)) if open_count else "risk yok"},
        ]
    else:
        cards = [
            {"label": "Bugün", "value": "—", "tone": "", "sub": "veri yok"},
            {"label": "Kâğıt hesap", "value": "—", "tone": "", "sub": "veri yok"},
            {"label": "Bugün kazanan", "value": "—", "tone": "", "sub": "işlem yok"},
            {"label": "Açık sinyal", "value": str(open_count), "tone": "", "sub": ""},
        ]

    return {
        "day": day,
        "day_label": day_label(day),
        "short_date": short_date(day),
        "generated_at": int(now),
        "has_paper": has_paper,
        "headline": headline,
        "subline": subline,
        "lines": lines,
        "message_notes": message_notes,
        "cards": cards,
        "today_trades": today_trades,
        "paper": {
            "balance": round(balance, 2),
            "start": round(start_bal, 2),
            "total_pnl": total_pnl,
            "today_pnl": today_pnl,
            "today_count": today_count,
            "wins": wins,
            "losses": losses,
            "be": be,
            "opened_today": opened_today,
            "open_count": open_count,
            "open_risk": round(open_risk, 2),
        },
        "daily": daily,
        "curve": curve,
        "donut": donut,
        "signal_stats": signal_stats,
        "instruments": instruments,
        "tomorrow_notes": tomorrow_notes,
        "tomorrow_news": tomorrow_news,
        "problems": problems,
        "problem_count": len(problems),
    }


def _side(t):
    return "AL" if int(t.get("dir") or 0) > 0 else "SAT"


def _trade_name(t, names):
    iid = t.get("instrument") or ""
    return short_name(t.get("name") or names.get(iid, iid), iid)


def _subline(today_count, wins, losses, be, opened_today):
    if today_count:
        s = "%d işlem kapandı: %d kârlı, %d zararlı" % (today_count, wins, losses)
        if be:
            s += ", %d başabaş" % be
    else:
        s = "Kapanan işlem yok"
    s += (" · %d yeni sinyal" % opened_today) if opened_today else " · yeni sinyal yok"
    return s


# ---------------------------------------------------------------- URL'ler
def report_urls(cfg, day):
    snap_base = (cfg.get("snap_base")
                 or "https://raw.githubusercontent.com/Glish0s/PiyasaRadari/main/").rstrip("/") + "/"
    raw_dir = snap_base + "reports/" + day + "/"
    repo = cfg.get("repo_url") or ""
    m = re.search(r"github\.com/([^/]+)/([^/?#]+)", repo)
    if m:
        owner = m.group(1)
        name = m.group(2).replace(".git", "")
        html_base = "https://raw.githack.com/%s/%s/main/reports/" % (owner, name)
    else:
        html_base = snap_base + "reports/"
    return {
        "html": html_base + day + "/rapor.html",
        "index": html_base + "index.html",
        "index_rel": "../index.html",
        "png": raw_dir + "grafik-gunluk.png",
        "png_account": raw_dir + "grafik-hesap.png",
    }


# ---------------------------------------------------------------- dosya gönderimi
def ntfy_send_file(cfg, title, text, path, filename, click_url):
    """Rapor dosyasını ntfy bildirimine EK olarak gönderir (PUT + Filename).

    Başlık/mesaj query parametresiyle URL kodlu gider (Türkçe karakter sorun değil);
    başlıklar yalnızca ASCII (Filename, Tags, Click). Telefonda bildirimin ekinde
    dosya görünür ve indirilip açılabilir."""
    server = (cfg.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
    topic = cfg.get("ntfy_topic")
    if not topic:
        return {"ok": False, "error": "ntfy_topic yok"}
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "rapor okunamadı: " + repr(e)[:120]}
    q = urlencode({"title": title, "message": text, "priority": "3"})
    url = server + "/" + topic + "?" + q
    h = {"Filename": filename, "Tags": "bar_chart", "Click": click_url}
    try:
        req = urllib.request.Request(url, data=raw, headers=h, method="PUT")
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")[:200]
            return {"ok": 200 <= r.status < 300, "status": r.status, "text": body, "file": True}
    except urllib.error.HTTPError as e:
        try:
            t = e.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            t = str(e)
        return {"ok": False, "status": e.code, "error": t, "file": True}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": repr(e)[:200], "file": True}


def telegram_send_file(cfg, path, filename, caption):
    """Rapor dosyasını Telegram'a belge (sendDocument) olarak gönderir."""
    token = cfg.get("telegram_bot_token")
    chat = cfg.get("telegram_chat_id")
    if not token or not chat:
        return {"ok": False, "error": "telegram ayarı yok"}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": "rapor okunamadı: " + repr(e)[:120]}
    boundary = "----piyasaradari" + str(int(time.time()))
    parts = []

    def field(name, value):
        parts.append(("--" + boundary + "\r\n").encode("utf-8"))
        parts.append(('Content-Disposition: form-data; name="%s"\r\n\r\n' % name).encode("utf-8"))
        parts.append(str(value).encode("utf-8"))
        parts.append(b"\r\n")

    field("chat_id", chat)
    field("caption", str(caption)[:1024])
    parts.append(("--" + boundary + "\r\n").encode("utf-8"))
    parts.append(('Content-Disposition: form-data; name="document"; filename="%s"\r\n' % filename).encode("utf-8"))
    parts.append(b"Content-Type: text/html; charset=utf-8\r\n\r\n")
    parts.append(data)
    parts.append(b"\r\n")
    parts.append(("--" + boundary + "--\r\n").encode("utf-8"))
    url = "https://api.telegram.org/bot%s/sendDocument" % token
    try:
        req = urllib.request.Request(
            url, data=b"".join(parts), method="POST",
            headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")[:200]
            return {"ok": 200 <= r.status < 300, "status": r.status, "text": body}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": repr(e)[:200]}


# ---------------------------------------------------------------- mesaj + arşiv
def build_message(rep, urls):
    title = "📊 Günün raporu geldi · " + str(rep.get("short_date") or rep.get("day") or "")
    lines = ["📊 Günün raporu geldi — incelemek için basın.",
             str(rep.get("day_label") or rep.get("day") or ""), ""]
    lines.append(str(rep.get("headline") or ""))
    if rep.get("subline"):
        lines.append(str(rep["subline"]))
    if rep.get("has_paper"):
        paper = rep.get("paper") or {}
        lines.append("Hesap: %s (başlangıçtan %s)" % (
            money(paper.get("balance") or 0.0), signed_money(paper.get("total_pnl") or 0.0)))
    for s in rep.get("message_notes") or []:
        lines.append(str(s))
    lines.append("")
    lines.append("Rapor dosyası bu mesaja ekli (rapor-%s.html)." % str(rep.get("day") or ""))
    if urls.get("html"):
        lines.append("Rapor (grafiklerle): " + urls["html"])
    if urls.get("png"):
        lines.append("Grafik: " + urls["png"])
    # ntfy mesaj sınırı 4096 bayt (Türkçe 2 bayt/karakter) → kısa tut
    text = "\n".join(lines)[:1800]
    return title, text


def rebuild_index(root):
    rep_root = os.path.join(root, "reports")
    try:
        os.makedirs(rep_root, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    entries = []
    try:
        names = sorted(os.listdir(rep_root))
    except Exception:  # noqa: BLE001
        names = []
    for nm in names:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", nm):
            continue
        rj = read_json(os.path.join(rep_root, nm, "rapor.json"), None)
        if not isinstance(rj, dict):
            continue
        p = rj.get("paper") or {}
        pnl = float(p.get("today_pnl") or 0.0)
        entries.append({
            "day": nm,
            "day_label": rj.get("day_label") or nm,
            "headline": rj.get("headline") or "",
            "pnl_txt": signed_money(pnl),
            "tone": "pos" if pnl > 0.004 else ("neg" if pnl < -0.004 else "muted"),
        })
    try:
        sorted_entries = sorted(entries, key=lambda x: x.get("day") or "", reverse=True)
        # dashboard "Günlük Raporlar" listesi bunu okur (reports/list.json)
        write_json(os.path.join(rep_root, "list.json"), sorted_entries)
        with open(os.path.join(rep_root, "index.html"), "w", encoding="utf-8") as f:
            f.write(rv.build_index(sorted_entries))
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- ana akış
def main():
    ap = argparse.ArgumentParser(description="Gün sonu raporu (dashboard'dan bağımsız)")
    ap.add_argument("--day", default="", help="YYYY-MM-DD (varsayılan: bugün, Türkiye saati)")
    ap.add_argument("--schedule", action="store_true", help="günlük zamanlanmış koşu")
    ap.add_argument("--force", action="store_true", help="mesajı yine de gönder")
    ap.add_argument("--no-send", action="store_true", help="sadece dosyaları üret, mesaj gönderme")
    args = ap.parse_args()

    now = int(time.time())
    day = args.day or day_of(now)
    if not args.day:
        tr_h = time.gmtime(now + TZ).tm_hour
        if args.schedule:
            # zamanlanmış rapor her gün: gün bitiyorsa (TR 23:00+) bugünü, aksi hâlde son
            # tamamlanan günü (dün) raporla — cron geç/erken gelse de doğru gün gider
            day = day_of(now) if tr_h >= 23 else day_of(now - 86400)
        elif tr_h < 6:
            # gece yarısından sonra tetiklenen (push / elle) koşu: dünü raporla
            day = day_of(now - 86400)
    try:
        day_bounds(day)
    except Exception:  # noqa: BLE001
        day = day_of(now)

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = read_json(os.path.join(root, "config.json"), {}) or {}
    out_dir = os.path.join(root, "reports", day)
    os.makedirs(out_dir, exist_ok=True)
    old = read_json(os.path.join(out_dir, "rapor.json"), None)
    if not isinstance(old, dict):
        old = {}
    sends = old.get("sends") if isinstance(old.get("sends"), list) else []

    rep = collect(root, cfg, day, now)
    rep["sends"] = sends
    urls = report_urls(cfg, day)

    with open(os.path.join(out_dir, "rapor.html"), "w", encoding="utf-8") as f:
        f.write(rv.build_html(rep, urls))
    with open(os.path.join(out_dir, "rapor.md"), "w", encoding="utf-8") as f:
        f.write(rv.build_md(rep, urls))
    pngs = rv.render_png_charts(rep, out_dir)
    write_json(os.path.join(out_dir, "rapor.json"), rep)
    rebuild_index(root)
    # AI koç notu (isteğe bağlı: AI_API_KEY tanımlıysa günde bir kez sade Türkçe öneri üretir)
    try:
        import ai_coach
        ac = ai_coach.maybe_run(root, cfg, now)
        print("ai koc:", ac.get("ok"), ac.get("skipped") or ac.get("error") or "")
    except Exception as e:  # noqa: BLE001
        print("ai koc hata:", repr(e)[:140])

    kind = "schedule" if args.schedule else ("manual" if args.force else "push")
    should = False
    if not args.no_send:
        if args.force:
            should = True
        elif args.schedule:
            should = not any(s.get("kind") == "schedule" and s.get("ok") for s in sends)
        else:
            should = not any(s.get("ok") for s in sends)

    sent_ok = None
    if should:
        title, text = build_message(rep, urls)
        rep_path = os.path.join(out_dir, "rapor.html")
        fname = "rapor-%s.html" % day
        # rapor dosyasını bildirime EK olarak gönder (dosya telefondaki bildirimde görünür)
        res = ntfy_send_file(cfg, title, text, rep_path, fname, urls["html"])
        if not res.get("ok"):
            # ek gönderilemediyse en azından normal metin mesajı gitsin
            acts = [{"action": "view", "label": "Raporu aç", "url": urls["html"]},
                    {"action": "view", "label": "Grafiğe bak", "url": urls["png"]}]
            res = ntfy_publish(cfg, title, text, priority=3, tags=["bar_chart"],
                               click=urls["html"], actions=acts)
        tr = {"ok": False}
        if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
            tr = telegram_send_file(cfg, rep_path, fname, title + "\n\n" + text[:900])
        sent_ok = bool(res.get("ok")) or bool(tr.get("ok"))
        sends.append({"kind": kind, "at": now, "ok": sent_ok,
                      "file": bool(res.get("file")),
                      "ntfy": bool(res.get("ok")), "telegram": bool(tr.get("ok"))})
        rep["sends"] = sends[-10:]
        write_json(os.path.join(out_dir, "rapor.json"), rep)
        print("mesaj:", "gitti" if sent_ok else "GONDERILEMEDI", "| ntfy:", res.get("ok"),
              res.get("status"), res.get("error") or "", "| dosya eki:", bool(res.get("file")),
              "| telegram:", tr.get("ok"))
    elif not args.no_send:
        print("mesaj: bugün zaten gönderildi (yeniden göndermek için --force)")

    print("== Gün sonu raporu ==")
    print("gün:", day, "|", rep.get("day_label"))
    print("başlık:", rep.get("headline"))
    print("dosyalar:", os.path.join("reports", day), "| png:", ", ".join(pngs) or "yok")
    print("rapor:", urls.get("html"))
    if should and not sent_ok:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
