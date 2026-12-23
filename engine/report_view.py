"""Gün sonu raporu görselleri — HTML rapor (satır içi SVG grafikler), Markdown özet, PNG grafikler.

Sıfır bağımlılık: PNG'ler `snapshot.Canvas` ile, HTML içindeki grafikler satır içi SVG ile
çizilir. Dashboard'dan (web/) bağımsızdır; yalnızca `reports/` klasörüne dosya üretir.
"""
import html
import math

from snapshot import Canvas
from util import fmt_num

# renk ailesi dashboard ile aynı
C_BG = (10, 14, 24)
C_GRID = (28, 38, 62)
C_TINT = (16, 26, 44)
C_WHITE = (229, 231, 235)
C_DIM = (120, 134, 160)
C_GOLD = (245, 185, 66)
C_UP = (34, 197, 94)
C_DN = (239, 68, 68)
C_SOFT = (74, 222, 128)

# 5x7 piksel yazı tipi (PNG grafiklerin başlık/eksen yazıları için; ASCII)
FONT = {
    " ": ["00000"] * 7,
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ",": ["00000", "00000", "00000", "00000", "01100", "00100", "01000"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "/": ["00001", "00010", "00100", "01000", "10000", "00000", "00000"],
    "%": ["11001", "11010", "00100", "00100", "01000", "01011", "10011"],
    "$": ["00100", "01111", "10100", "01110", "00101", "11110", "00100"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "10101", "01010"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
}

_TR_MAP = {"İ": "I", "Ş": "S", "Ğ": "G", "Ü": "U", "Ö": "O", "Ç": "C", "Â": "A", "Û": "U", "Î": "I"}


def _glyph(ch):
    ch = _TR_MAP.get(ch, ch).upper()
    return FONT.get(ch) or FONT[" "]


def _text(cv, x, y, s, color=C_WHITE, scale=1):
    """5x7 bitmap yazı çiz; bitiş x'ini döner."""
    cx = int(round(x))
    cy = int(round(y))
    for ch in str(s):
        g = _glyph(ch)
        for ry, row in enumerate(g):
            for rx, bit in enumerate(row):
                if bit == "1":
                    x0 = cx + rx * scale
                    y0 = cy + ry * scale
                    cv.rect(x0, y0, x0 + scale - 1, y0 + scale - 1, color)
        cx += 6 * scale
    return cx


def _text_w(s, scale=1):
    return max(0, len(str(s)) * 6 * scale - scale)


def _se(s):
    return html.escape(str(s), quote=True)


def _money(x):
    return fmt_num(float(x), 2) + " $"


def _signed_money(x):
    x = float(x)
    s = fmt_num(x, 2)
    if x > 0:
        s = "+" + s
    return s + " $"


def _r_txt(x):
    try:
        x = float(x)
    except Exception:  # noqa: BLE001
        return "—"
    s = fmt_num(x, 2)
    if x > 0:
        s = "+" + s
    return s + "R"


def _ascii(text):
    out = []
    for ch in str(text):
        ch = _TR_MAP.get(ch, ch).upper()
        out.append(ch if ch in FONT else " ")
    return "".join(out)


# ------------------------------------------------------------------ SVG grafikler
def svg_daily_bars(daily, w=440, h=184):
    """Son 14 günün kâr/zarar çubukları (yeşil kâr, kırmızı zarar)."""
    if not daily:
        return '<p class="empty">Henüz grafik için veri yok.</p>'
    vals = [float(d.get("pnl") or 0.0) for d in daily]
    pos = max([0.0] + vals)
    neg = max([0.0] + [-v for v in vals])
    if pos <= 0 and neg <= 0:
        return '<p class="empty">Son 14 günde kâr/zarar yok — hesap aynı kaldı.</p>'
    left, right, top, bottom = 10.0, 10.0, 20.0, 30.0
    cw = w - left - right
    ch = h - top - bottom
    span = pos + neg
    zero = top + pos / span * ch
    n = len(daily)
    slot = cw / max(1, n)
    bw = max(4.0, min(26.0, slot * 0.56))
    out = ['<svg class="chart" viewBox="0 0 %d %d" role="img" aria-label="Son 14 günün kâr zararı">' % (w, h)]
    out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#2a3654" stroke-width="1"/>'
               % (left, zero, w - right, zero))
    for i, d in enumerate(daily):
        v = float(d.get("pnl") or 0.0)
        cx = left + slot * (i + 0.5)
        hgt = abs(v) / span * ch
        if abs(v) > 0 and hgt < 1.5:
            hgt = 1.5
        if v > 0:
            y = zero - hgt
            col = "#22c55e"
        elif v < 0:
            y = zero
            col = "#ef4444"
        else:
            continue
        tip = "%s: %s" % (d.get("label") or d.get("day") or "", _signed_money(v))
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2" fill="%s">'
                   '<title>%s</title></rect>'
                   % (cx - bw / 2.0, y, bw, hgt, col, _se(tip)))
    for i, d in enumerate(daily):
        if i % 2 == 0 or i == n - 1:
            cx = left + slot * (i + 0.5)
            out.append('<text x="%.1f" y="%.1f" text-anchor="middle" class="ax">%s</text>'
                       % (cx, h - 8.0, _se(d.get("label") or "")))
    out.append('</svg>')
    return "".join(out)


def svg_balance_line(curve, w=440, h=178):
    """Son 30 günün hesap bakiyesi çizgisi."""
    if not curve or len(curve) < 2:
        return '<p class="empty">Çizgi için yeterli gün yok.</p>'
    vals = [float(c.get("balance") or 0.0) for c in curve]
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        pad = max(1.0, abs(hi) * 0.01)
    else:
        pad = (hi - lo) * 0.12
    lo -= pad
    hi += pad
    left, right, top, bottom = 12.0, 12.0, 14.0, 28.0
    cw = w - left - right
    ch = h - top - bottom
    n = len(curve)
    pts = []
    for i, c in enumerate(curve):
        x = left + cw * i / max(1, n - 1)
        y = top + (hi - float(c.get("balance") or 0.0)) / (hi - lo) * ch
        pts.append((x, y))
    base = top + ch
    poly = " ".join("%.1f,%.1f" % p for p in pts)
    area = "%.1f,%.1f %s %.1f,%.1f" % (pts[0][0], base, poly, pts[-1][0], base)
    out = ['<svg class="chart" viewBox="0 0 %d %d" role="img" aria-label="Son 30 günün hesap bakiyesi">' % (w, h)]
    out.append('<polygon points="%s" fill="rgba(74,222,128,0.10)"/>' % area)
    for k in range(3):
        gy = top + ch * k / 2.0
        out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#1c2740" stroke-width="1"/>'
                   % (left, gy, w - right, gy))
    out.append('<polyline points="%s" fill="none" stroke="#4ade80" stroke-width="2" '
               'stroke-linejoin="round" stroke-linecap="round"/>' % poly)
    lx, ly = pts[-1]
    out.append('<circle cx="%.1f" cy="%.1f" r="3.5" fill="#f5b942"><title>%s</title></circle>'
               % (lx, ly, _se(_money(vals[-1]))))
    for i in (0, n // 2, n - 1):
        d = curve[i]
        x = left + cw * i / max(1, n - 1)
        out.append('<text x="%.1f" y="%.1f" text-anchor="middle" class="ax">%s</text>'
                   % (x, h - 8.0, _se(d.get("label") or "")))
    out.append('<text x="%.1f" y="%.1f" text-anchor="end" class="ax">%s</text>'
               % (w - right, top + 4.0, _se(_money(hi - pad))))
    out.append('<text x="%.1f" y="%.1f" text-anchor="end" class="ax">%s</text>'
               % (w - right, top + ch, _se(_money(lo + pad))))
    out.append('</svg>')
    return "".join(out)


def svg_donut(donut, size=126):
    """Kazanan / kaybeden / başabaş halkası."""
    n = int(donut.get("n") or 0)
    if n <= 0:
        return '<p class="empty">Henüz kapanan sinyal yok.</p>'
    wins = int(donut.get("wins") or 0)
    losses = int(donut.get("losses") or 0)
    be = int(donut.get("be") or 0)
    r = 42.0
    c = 2.0 * math.pi * r
    cx = cy = size / 2.0
    out = ['<svg class="donut" viewBox="0 0 %d %d" role="img" aria-label="Kazanan kaybeden oranı">' % (size, size)]
    out.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="none" stroke="#1c2740" stroke-width="13"/>'
               % (cx, cy, r))
    offset = 0.0
    for count, col in ((wins, "#22c55e"), (losses, "#ef4444"), (be, "#64748b")):
        if count <= 0:
            continue
        dash = c * count / n
        out.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="none" stroke="%s" stroke-width="13" '
                   'stroke-dasharray="%.1f %.1f" stroke-dashoffset="%.1f" '
                   'transform="rotate(-90 %.1f %.1f)"><title>%d</title></circle>'
                   % (cx, cy, r, col, dash, c - dash, -offset, cx, cy, count))
        offset += dash
    pct = int(round(100.0 * wins / n))
    out.append('<text x="%.1f" y="%.1f" text-anchor="middle" class="dnum">%%%d</text>' % (cx, cy + 2.0, pct))
    out.append('<text x="%.1f" y="%.1f" text-anchor="middle" class="ax">kazanma</text>' % (cx, cy + 16.0))
    out.append('</svg>')
    return "".join(out)


def svg_instruments(rows, w=440):
    """Enstrümana göre toplam R (yatay çubuklar)."""
    rows = [r for r in (rows or []) if r.get("n")]
    if not rows:
        return '<p class="empty">Henüz enstrüman sonucu yok.</p>'
    rows = rows[:7]
    row_h = 28.0
    top = 8.0
    h = top * 2 + row_h * len(rows)
    left = 92.0
    right = w - 64.0
    mid = (left + right) / 2.0
    half = (right - left) / 2.0
    mx = max([abs(float(r.get("r_sum") or 0.0)) for r in rows] + [1e-9])
    out = ['<svg class="chart" viewBox="0 0 %d %d" role="img" aria-label="Enstrümana göre sonuç">' % (w, h)]
    out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#2a3654" stroke-width="1"/>'
               % (mid, top - 4.0, mid, h - top + 4.0))
    for i, r in enumerate(rows):
        cy = top + row_h * i + row_h / 2.0
        val = float(r.get("r_sum") or 0.0)
        blen = max(2.0, abs(val) / mx * (half - 4.0)) if abs(val) > 1e-9 else 0.0
        col = "#22c55e" if val > 0 else ("#ef4444" if val < 0 else "#64748b")
        out.append('<text x="0" y="%.1f" class="ilabel">%s</text>'
                   % (cy + 3.0, _se(r.get("name") or r.get("id") or "")))
        if blen > 0:
            x0 = mid if val > 0 else mid - blen
            tip = "%s · %s · %d sinyal" % (r.get("name") or r.get("id"), _r_txt(val), int(r.get("n") or 0))
            out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="10" rx="3" fill="%s">'
                       '<title>%s</title></rect>'
                       % (x0, cy - 5.0, blen, col, _se(tip)))
        out.append('<text x="%.1f" y="%.1f" class="axs">%s</text>'
                   % (w - 58.0, cy + 3.0, _se(_r_txt(val))))
    out.append('</svg>')
    return "".join(out)


# ------------------------------------------------------------------ HTML rapor
PAGE_CSS = """
*{box-sizing:border-box}
html{color-scheme:dark}
body{margin:0;background:#070b14;color:#e5e7eb;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;line-height:1.45;-webkit-font-smoothing:antialiased}
main{max-width:520px;margin:0 auto;padding:22px 16px 40px}
a{color:#f5b942;text-decoration:none}
.kicker{font-size:11px;letter-spacing:.14em;color:#f5b942;font-weight:700;text-transform:uppercase}
h1{font-size:23px;margin:4px 0 8px;letter-spacing:-.01em}
.verdict{font-size:19px;font-weight:700;margin:8px 0 2px;line-height:1.3}
.sub{color:#93a0b8;font-size:13.5px}
.cards{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:18px 0 4px}
.card{background:#0f1628;border:1px solid #1c2740;border-radius:14px;padding:12px 12px 11px}
.cl{font-size:11px;color:#7f8daa;letter-spacing:.04em;text-transform:uppercase}
.cval{font-size:21px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.cval.pos{color:#4ade80}.cval.neg{color:#f87171}
.cs{font-size:11.5px;color:#8b98b3;margin-top:3px}
.panel{background:#0c1322;border:1px solid #19233a;border-radius:16px;padding:14px 14px 12px;margin-top:14px}
.panel h2{font-size:13.5px;font-weight:700;color:#cfd9ec;margin:0 0 10px;letter-spacing:.01em;display:flex;align-items:center;gap:7px}
.panel h2::before{content:"";width:6px;height:6px;border-radius:50%;background:#f5b942;display:inline-block}
ul.plain{margin:0;padding:0 0 0 18px}
ul.plain li{margin:6px 0;font-size:14px;color:#dbe2f0}
ul.notes{margin:0;padding:0;list-style:none}
ul.notes li{font-size:13.5px;color:#dbe2f0;padding:7px 0;border-top:1px solid #162038;display:flex;gap:8px}
ul.notes li:first-child{border-top:0;padding-top:0}
.nt{color:#7f8daa;font-size:12px;white-space:nowrap;margin-left:auto;padding-left:8px}
.chart{width:100%;height:auto;display:block;margin-top:2px}
.donut{width:126px;height:126px;flex:0 0 126px}
.ax{fill:#7888a8;font-size:9px;font-family:-apple-system,Arial,sans-serif}
.axs{fill:#93a0b8;font-size:10px;font-family:-apple-system,Arial,sans-serif;text-anchor:end}
.ilabel{fill:#dbe2f0;font-size:12px;font-weight:600;font-family:-apple-system,Arial,sans-serif}
.dnum{fill:#e5e7eb;font-size:20px;font-weight:700;font-family:-apple-system,Arial,sans-serif}
.caption{font-size:12px;color:#7888a8;margin-top:7px}
.legend{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px;font-size:13px;color:#cfd9ec}
.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px}
.donut-row{display:flex;align-items:center;gap:16px}
.tbl{width:100%;border-collapse:collapse}
.tbl th{font-size:11px;color:#7f8daa;text-align:left;font-weight:600;padding:0 0 6px;text-transform:uppercase;letter-spacing:.03em}
.tbl td{font-size:13.5px;padding:8px 0;border-top:1px solid #162038;vertical-align:top}
.tbl td.r,.tbl th.r{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.tiny{font-size:11px;color:#7f8daa;margin-top:1px}
.pos{color:#4ade80}.neg{color:#f87171}.muted{color:#93a0b8}
.empty{font-size:13px;color:#8b98b3;margin:4px 0}
footer{margin-top:20px;font-size:11.5px;color:#6f7d99;line-height:1.55}
footer p{margin:0 0 6px}
.fixes{margin:0;padding:0;list-style:none}
.fixes li{padding:9px 0;border-top:1px solid #162038}
.fixes li:first-child{border-top:0;padding-top:2px}
.fx-p{font-size:13.5px;color:#dbe2f0;line-height:1.45}
.fx-k{display:inline-block;font-size:9.5px;font-weight:700;padding:1px 6px;border-radius:999px;margin-right:6px;background:rgba(239,68,68,.14);color:#fca5a5;text-transform:uppercase;letter-spacing:.04em;vertical-align:1px}
.fx-s{font-size:12.5px;color:#93a0b8;line-height:1.5;margin-top:4px}
.fx-s b{color:#cbd5e1;font-weight:600}
.okline{font-size:13px;color:#4ade80;margin:0}
"""


def _page(title, body):
    return ("<!doctype html>\n<html lang=\"tr\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            "<title>" + _se(title) + "</title>\n<style>" + PAGE_CSS + "</style>\n</head>\n"
            "<body>\n<main>\n" + body + "\n</main>\n</body>\n</html>\n")


def build_html(rep, urls=None):
    urls = urls or {}
    day_label = _se(rep.get("day_label") or rep.get("day") or "")
    cards = []
    for c in rep.get("cards") or []:
        cards.append(
            '<div class="card"><div class="cl">' + _se(c.get("label") or "") + '</div>'
            '<div class="cval ' + _se(c.get("tone") or "") + '">' + _se(c.get("value") or "") + '</div>'
            '<div class="cs">' + _se(c.get("sub") or "") + '</div></div>')
    cards_html = '<div class="cards">' + "".join(cards) + '</div>' if cards else ""

    lines_html = "".join("<li>" + _se(s) + "</li>" for s in (rep.get("lines") or []))
    if not lines_html:
        lines_html = "<li>Bugün sessiz bir gündü.</li>"

    # bugün kapanan işlemler
    trades = rep.get("today_trades") or []
    if trades:
        rows = []
        for t in trades:
            tone = t.get("tone") or "muted"
            times = ""
            if t.get("open_txt") or t.get("close_txt"):
                times = ("<div class=\"tiny\">Açılış " + _se(t.get("open_txt") or "—") +
                         " · Kapanış " + _se(t.get("close_txt") or "—") + "</div>")
            rows.append(
                "<tr><td><b>" + _se(t.get("name") or t.get("id") or "") + "</b>"
                "<div class=\"tiny\">" + _se(t.get("id") or "") + " · " + _se(t.get("side") or "") + "</div>"
                + times + "</td>"
                "<td class=\"" + tone + "\">" + _se(t.get("result") or "") + "</td>"
                "<td class=\"r " + tone + "\">" + _se(t.get("pnl_txt") or "") +
                "<div class=\"tiny\">" + _se(t.get("r_txt") or "") + "</div></td></tr>")
        trades_html = ('<table class="tbl"><thead><tr><th>İşlem</th><th>Sonuç</th>'
                       '<th class="r">Kâr / Zarar</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table>")
    else:
        trades_html = '<p class="empty">Bugün kapanan işlem yok.</p>'

    # sinyal karnesi
    donut = rep.get("donut") or {}
    sig_stats = rep.get("signal_stats") or {}
    donut_html = svg_donut(donut)
    legend_html = ""
    if int(donut.get("n") or 0) > 0:
        legend_html = (
            '<ul class="legend">'
            '<li><i style="background:#22c55e"></i>Kârlı: <b>' + str(int(donut.get("wins") or 0)) + '</b></li>'
            '<li><i style="background:#ef4444"></i>Zararlı: <b>' + str(int(donut.get("losses") or 0)) + '</b></li>'
            '<li><i style="background:#64748b"></i>Başabaş: <b>' + str(int(donut.get("be") or 0)) + '</b></li>'
            '</ul>')
    stats_sentence = ""
    if int(sig_stats.get("n") or 0) > 0:
        stats_sentence = (
            '<p class="caption">Tüm zamanlar: ' + str(int(sig_stats.get("n") or 0)) + ' sinyal kapandı · '
            'kazanma %' + str(int(round(float(sig_stats.get("win_rate") or 0.0) * 100))) + ' · '
            'ortalama ' + _se(_r_txt(sig_stats.get("avg_r") or 0.0)) + ' · '
            'toplam ' + _se(_r_txt(sig_stats.get("r_sum") or 0.0)) + '</p>')
    instr_html = svg_instruments(rep.get("instruments") or [])

    # yarın için
    notes = []
    for n in rep.get("tomorrow_notes") or []:
        notes.append('<li><span>' + _se(n) + '</span></li>')
    for h in rep.get("tomorrow_news") or []:
        notes.append('<li><span>' + _se(h.get("title") or "") + '</span>'
                     '<span class="nt">' + _se(h.get("when") or "") + ' · ' + _se(h.get("where") or "") + '</span></li>')
    notes_html = ('<ul class="notes">' + "".join(notes) + "</ul>") if notes else \
        '<p class="empty">Yeni bir uyarı ya da önemli haber yok.</p>'

    # kartlar / bölümler
    body = []
    body.append('<header>'
                '<div class="kicker">Piyasa Radarı · Gün Sonu</div>'
                '<h1>' + day_label + '</h1>'
                '<p class="verdict">' + _se(rep.get("headline") or "") + '</p>'
                '<div class="sub">' + _se(rep.get("subline") or "") + '</div>'
                '</header>')
    body.append(cards_html)
    body.append('<section class="panel"><h2>Bugün ne oldu?</h2>'
                '<ul class="plain">' + lines_html + '</ul></section>')
    probs = rep.get("problems") or []
    if probs:
        pitems = []
        for p in probs:
            pitems.append(
                '<li><div class="fx-p"><span class="fx-k">' + _se(p.get("kind") or "Sorun") + '</span>'
                + _se(p.get("what") or "") + '</div>'
                '<div class="fx-s"><b>Çözüm:</b> ' + _se(p.get("fix") or "") + '</div></li>')
        probs_html = ('<ul class="fixes">' + "".join(pitems) + '</ul>'
                      '<div class="caption">Sorunlar son taramanın tanısına (state/diagnostics.json) göre yazılır.</div>')
    else:
        probs_html = '<p class="okline">✓ Her şey yolunda — motor, veri ve bildirimlerde sorun yok.</p>'
    body.append('<section class="panel"><h2>Hatalar ve çözümü</h2>' + probs_html + '</section>')
    body.append('<section class="panel"><h2>Son 14 günün kârı / zararı</h2>'
                + svg_daily_bars(rep.get("daily") or []) +
                '<div class="caption">Yeşil çubuk kâr, kırmızı çubuk zarar (dolar).</div></section>')
    body.append('<section class="panel"><h2>Hesabın son 30 günü</h2>'
                + svg_balance_line(rep.get("curve") or []) +
                '<div class="caption">Kâğıt hesabın gün sonu bakiyesi.</div></section>')
    body.append('<section class="panel"><h2>Sinyal karnesi</h2>'
                '<div class="donut-row">' + donut_html + legend_html + '</div>'
                + stats_sentence + instr_html +
                '<div class="caption">Enstrümana göre toplam sonuç (R = riske edilen paranın katı).</div>'
                '</section>')
    body.append('<section class="panel"><h2>Bugün kapanan işlemler</h2>' + trades_html + '</section>')
    body.append('<section class="panel"><h2>Yarın için</h2>' + notes_html + '</section>')

    foot = ['<p><b>R nedir?</b> 1R, işlemde riske ettiğin paradır. +1R kazanmak, riske ettiğin kadar '
            'kazanmak demek; -1R kaybetmek, riske ettiğini kaybetmek demek.</p>',
            '<p>Bu rapor her gün otomatik hazırlanır ve dashboard’dan bağımsızdır. '
            'Yatırım tavsiyesi değildir.</p>']
    if urls.get("index_rel"):
        foot.append('<p><a href="' + _se(urls["index_rel"]) + '">Tüm günlerin raporları →</a></p>')
    body.append('<footer>' + "".join(foot) + '</footer>')
    return _page("Gün Sonu Raporu · " + (rep.get("day_label") or rep.get("day") or ""), "\n".join(body))


# ------------------------------------------------------------------ Markdown özet
def build_md(rep, urls=None):
    urls = urls or {}
    out = ["# Gün Sonu Raporu — " + str(rep.get("day_label") or rep.get("day") or ""), ""]
    out.append("**" + str(rep.get("headline") or "") + "**")
    if rep.get("subline"):
        out.append(str(rep["subline"]))
    out.append("")
    for c in rep.get("cards") or []:
        out.append("- **" + str(c.get("label") or "") + ":** " + str(c.get("value") or "") +
                   (" (" + str(c.get("sub") or "") + ")" if c.get("sub") else ""))
    out.append("")
    out.append("## Bugün ne oldu?")
    for s in rep.get("lines") or []:
        out.append("- " + str(s))
    out.append("")
    out.append("## Hatalar ve çözümü")
    probs = rep.get("problems") or []
    if probs:
        for p in probs:
            out.append("- **" + str(p.get("kind") or "Sorun") + ":** " + str(p.get("what") or ""))
            out.append("  - Çözüm: " + str(p.get("fix") or ""))
    else:
        out.append("- Sorun yok — motor, veri ve bildirimlerde her şey yolunda.")
    out.append("")
    trades = rep.get("today_trades") or []
    out.append("## Bugün kapanan işlemler")
    if trades:
        out.append("")
        out.append("| İşlem | Yön | Açılış | Kapanış | Sonuç | Kâr/Zarar |")
        out.append("|---|---|---|---|---|---|")
        for t in trades:
            out.append("| " + str(t.get("name") or t.get("id") or "") + " | " + str(t.get("side") or "") +
                       " | " + str(t.get("open_txt") or "—") + " | " + str(t.get("close_txt") or "—") +
                       " | " + str(t.get("result") or "") + " | " + str(t.get("pnl_txt") or "") +
                       " (" + str(t.get("r_txt") or "") + ") |")
    else:
        out.append("")
        out.append("Bugün kapanan işlem yok.")
    out.append("")
    out.append("## Yarın için")
    notes = list(rep.get("tomorrow_notes") or [])
    for h in rep.get("tomorrow_news") or []:
        notes.append(str(h.get("when") or "") + " · " + str(h.get("where") or "") + " · " + str(h.get("title") or ""))
    if notes:
        for n in notes:
            out.append("- " + str(n))
    else:
        out.append("- Yeni bir uyarı ya da önemli haber yok.")
    out.append("")
    if urls.get("html"):
        out.append("Rapor (grafiklerle): " + str(urls["html"]))
    out.append("")
    out.append("_R nedir? 1R = işlemde riske ettiğin para. Yatırım tavsiyesi değildir._")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ arşiv sayfası
def build_index(entries):
    """reports/index.html — tüm günlerin listesi (yeni gün üstte)."""
    rows = []
    for e in sorted(entries, key=lambda x: x.get("day") or "", reverse=True):
        day = str(e.get("day") or "")
        tone = e.get("tone") or "muted"
        val = _se(e.get("pnl_txt") or "")
        rows.append(
            '<a class="day" href="' + _se(day) + '/rapor.html">'
            '<div><div class="dl">' + _se(e.get("day_label") or day) + '</div>'
            '<div class="dh">' + _se(e.get("headline") or "") + '</div></div>'
            '<div class="dv ' + _se(tone) + '">' + val + '</div></a>')
    body = ('<header><div class="kicker">Piyasa Radarı · Gün Sonu</div>'
            '<h1>Günlük Raporlar</h1>'
            '<div class="sub">Her günün sade özeti ve grafikleri. En yeni en üstte.</div></header>'
            '<section class="panel">' + ("".join(rows) if rows else
                                          '<p class="empty">Henüz rapor yok.</p>') + '</section>'
            '<footer><p>Yatırım tavsiyesi değildir.</p></footer>')
    extra = ("<style>.day{display:flex;justify-content:space-between;align-items:center;gap:10px;"
             "padding:11px 0;border-top:1px solid #162038;color:inherit}"
             ".day:first-child{border-top:0;padding-top:2px}"
             ".dl{font-size:14px;font-weight:700;color:#e5e7eb}"
             ".dh{font-size:12px;color:#8b98b3;margin-top:2px}"
             ".dv{font-size:14px;font-weight:700;white-space:nowrap;font-variant-numeric:tabular-nums}"
             "</style>")
    return _page("Günlük Raporlar", extra + body)


# ------------------------------------------------------------------ PNG grafikler
def png_daily(rep, path):
    cv = Canvas(640, 360)
    _text(cv, 22, 18, "SON 14 GUN KAR / ZARAR", C_WHITE, 2)
    today_pnl = float((rep.get("paper") or {}).get("today_pnl") or 0.0)
    col = C_SOFT if today_pnl >= 0 else C_DN
    _text(cv, 22, 44, "BUGUN: " + _ascii(_signed_money(today_pnl)), col, 1)
    daily = rep.get("daily") or []
    vals = [float(d.get("pnl") or 0.0) for d in daily]
    pos = max([0.0] + vals)
    neg = max([0.0] + [-v for v in vals])
    if not daily or (pos <= 0 and neg <= 0):
        _text(cv, 22, 176, "SON 14 GUNDE KAR / ZARAR YOK", C_DIM, 2)
    else:
        left, right, top, bot = 26.0, 614.0, 82.0, 300.0
        span = pos + neg
        ch = bot - top
        zero = top + pos / span * ch
        cv.line(left, zero, right, zero, C_GRID)
        n = len(daily)
        slot = (right - left) / max(1, n)
        bw = max(6.0, min(30.0, slot * 0.54))
        for i, d in enumerate(daily):
            v = float(d.get("pnl") or 0.0)
            cx = left + slot * (i + 0.5)
            hgt = abs(v) / span * ch
            if abs(v) > 0 and hgt < 2.0:
                hgt = 2.0
            if v > 0:
                cv.rect(cx - bw / 2.0, zero - hgt, cx + bw / 2.0, zero - 1.0, C_UP)
            elif v < 0:
                cv.rect(cx - bw / 2.0, zero + 1.0, cx + bw / 2.0, zero + hgt, C_DN)
            lab = str(d.get("label") or "")
            if i % 2 == 0 or i == n - 1:
                _text(cv, cx - _text_w(lab) / 2.0, bot + 18.0, lab, C_DIM, 1)
    with open(path, "wb") as f:
        f.write(cv.png())
    return True


def png_curve(rep, path):
    cv = Canvas(640, 360)
    _text(cv, 22, 18, "HESAP SON 30 GUN", C_WHITE, 2)
    bal = float((rep.get("paper") or {}).get("balance") or 0.0)
    _text(cv, 22, 44, "SON BAKIYE: " + _ascii(_money(bal)), C_GOLD, 1)
    curve = rep.get("curve") or []
    if len(curve) < 2:
        _text(cv, 22, 176, "YETERLI VERI YOK", C_DIM, 2)
    else:
        vals = [float(c.get("balance") or 0.0) for c in curve]
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            pad = max(1.0, abs(hi) * 0.01)
        else:
            pad = (hi - lo) * 0.12
        lo -= pad
        hi += pad
        left, right, top, bot = 84.0, 620.0, 84.0, 300.0
        cw = right - left
        ch = bot - top
        for k in range(4):
            gy = top + ch * k / 3.0
            cv.line(left, gy, right, gy, C_GRID)
            v = hi - (hi - lo) * k / 3.0
            lab = _ascii(fmt_num(v, 2))
            _text(cv, left - 8.0 - _text_w(lab), gy - 3.0, lab, C_DIM, 1)
        n = len(curve)
        pts = []
        for i, c in enumerate(curve):
            x = left + cw * i / max(1, n - 1)
            y = top + (hi - float(c.get("balance") or 0.0)) / (hi - lo) * ch
            pts.append((x, y))
        # alan tonu (çizginin altı koyu)
        for i in range(1, n):
            x0, y0 = pts[i - 1]
            x1, y1 = pts[i]
            steps = max(1, int(abs(x1 - x0)))
            for s in range(steps):
                t = s / float(steps)
                xi = int(round(x0 + (x1 - x0) * t))
                yi = int(round(y0 + (y1 - y0) * t))
                cv.line(xi, yi, xi, bot, C_TINT)
        for i in range(1, n):
            cv.line(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1], C_SOFT)
        lx, ly = pts[-1]
        cv.rect(lx - 3, ly - 3, lx + 3, ly + 3, C_GOLD)
        for i in (0, n // 2, n - 1):
            lab = str(curve[i].get("label") or "")
            x = left + cw * i / max(1, n - 1)
            _text(cv, x - _text_w(lab) / 2.0, bot + 18.0, lab, C_DIM, 1)
    with open(path, "wb") as f:
        f.write(cv.png())
    return True


def render_png_charts(rep, out_dir):
    """rapor klasörüne grafik-gunluk.png ve grafik-hesap.png yazar."""
    import os
    out = []
    p1 = os.path.join(out_dir, "grafik-gunluk.png")
    p2 = os.path.join(out_dir, "grafik-hesap.png")
    try:
        png_daily(rep, p1)
        out.append("grafik-gunluk.png")
    except Exception:  # noqa: BLE001
        pass
    try:
        png_curve(rep, p2)
        out.append("grafik-hesap.png")
    except Exception:  # noqa: BLE001
        pass
    return out
