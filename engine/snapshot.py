"""Sinyal grafiği: H1 mumları + giriş/SL/TP seviyeleri → PNG (sıfır bağımlılık).

Görsel işaretleri (metin yerine sembol):
  - Giriş: beyaz çizgi + beyaz üçgen (sağda)
  - SL: kırmızı kesik çizgi + kırmızı X
  - TP1 / TP2 / TP3: yeşil kesik çizgi + sırasıyla 1 / 2 / 3 yeşil nokta
  - Açılış: gri kesik dikey çizgi (since verildiyse; işlemin başladığı an)
Dashboard'daki lejant bu sembolleri açıklar; bildirim metninde seviyeler sayıyla yazılıdır.

`since` / `until`: açık işlemin kontrol grafiği ve kapanmış işlemin sonuç grafiği yalnız
işlemin kendi penceresini çizer (en az 12 mum kalacak şekilde öncesinden bağlam eklenir).
Böylece sinyalden önceki fitillerin SL çizgisini kesmesi "stop oldu" gibi görünmez; eskiden
120 saatlik grafikte stop çizgisi tüm geçmişe çiziliyordu.
"""
import os
import struct
import zlib

W = 640
H = 360
C_BG = (10, 14, 24)
C_GRID = (22, 30, 48)
C_UP = (34, 197, 94)
C_DN = (239, 68, 68)
C_WHITE = (229, 231, 235)
C_RED = (239, 68, 68)
C_GREEN = (74, 222, 128)
C_DIM = (100, 116, 139)
C_SLATE = (148, 163, 184)


class Canvas:
    def __init__(self, w=W, h=H):
        self.w = w
        self.h = h
        buf = bytearray(w * h * 3)
        r, g, b = C_BG
        for i in range(w * h):
            j = i * 3
            buf[j] = r
            buf[j + 1] = g
            buf[j + 2] = b
        self.buf = buf

    def px(self, x, y, c):
        xi = int(round(x))
        yi = int(round(y))
        if 0 <= xi < self.w and 0 <= yi < self.h:
            j = (yi * self.w + xi) * 3
            self.buf[j] = c[0]
            self.buf[j + 1] = c[1]
            self.buf[j + 2] = c[2]

    def rect(self, x0, y0, x1, y1, c):
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        for yy in range(int(round(y0)), int(round(y1)) + 1):
            for xx in range(int(round(x0)), int(round(x1)) + 1):
                self.px(xx, yy, c)

    def line(self, x0, y0, x1, y1, c, dash=False):
        x0 = int(round(x0))
        y0 = int(round(y0))
        x1 = int(round(x1))
        y1 = int(round(y1))
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        k = 0
        while True:
            if not dash or ((k // 6) % 2 == 0):
                self.px(x0, y0, c)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy
            k += 1
            if k > 4000:
                break

    def png(self):
        raw = bytearray()
        row = self.w * 3
        for y in range(self.h):
            raw.append(0)
            raw.extend(self.buf[y * row:(y + 1) * row])

        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))

        out = b"\x89PNG\r\n\x1a\n"
        out += chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
        out += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        out += chunk(b"IEND", b"")
        return out


def render_signal(sig, h1_bars, path, n_bars=120, since=None, until=None):
    """Sinyal kartı görselini çiz; başarılıysa True döner.

    `since` (işlem başlangıcı) / `until` (kapanış) verilirse grafik o pencereye kırpılır;
    en az 12 mum görünsün diye gerekiyorsa öncesinden bağlam eklenir. `since` grafikte
    görünüyorsa dikey kesik çizgiyle "açılış" işaretlenir."""
    try:
        bars = (h1_bars or [])[-n_bars:]
        if len(bars) < 10:
            return False
        since_i = int(since) if since else None
        until_i = int(until) if until else None
        if since_i or until_i:
            idx = [i for i, b in enumerate(bars)
                   if (since_i is None or int(b["t"]) + 3600 > since_i)
                   and (until_i is None or int(b["t"]) < until_i)]
            if idx:
                i0, i1 = idx[0], idx[-1]
                cut = bars[i0:i1 + 1]
                need = max(0, 12 - len(cut))
                if need:
                    cut = bars[max(0, i0 - need):i0] + cut
                bars = cut
            else:
                bars = bars[-12:]
        if len(bars) < 2:
            return False
        cv = Canvas()
        for gy in range(30, H, 40):
            cv.line(0, gy, W - 1, gy, C_GRID)
        tps = sig.get("tps") or []
        levels = [float(sig["entry"]), float(sig["sl"])]
        for t in tps:
            levels.append(float(t["price"]))
        hi = max([b["h"] for b in bars] + levels)
        lo = min([b["l"] for b in bars] + levels)
        pad = max((hi - lo) * 0.06, 1e-9)
        hi += pad
        lo -= pad
        top, bot = 20.0, H - 20.0
        left, right = 14.0, W - 170.0

        def py(p):
            return top + (hi - p) / (hi - lo) * (bot - top)

        n = len(bars)
        step = (right - left) / max(1, n - 1)
        bw = max(2.0, step * 0.62)
        for i, b in enumerate(bars):
            x = left + i * step
            up = b["c"] >= b["o"]
            col = C_UP if up else C_DN
            cv.line(x, py(b["h"]), x, py(b["l"]), col)
            y0 = py(max(b["o"], b["c"]))
            y1 = py(min(b["o"], b["c"]))
            if y1 - y0 < 1.0:
                y1 = y0 + 1.0
            cv.rect(x - bw / 2.0, y0, x + bw / 2.0, y1, col)
        # işlem başlangıcı (açılış) dikey çizgisi
        if since_i and bars:
            i_open = (since_i - int(bars[0]["t"])) / 3600.0
            if -0.5 <= i_open <= n - 0.5:
                xo = left + max(0.0, min(float(n - 1), i_open)) * step
                cv.line(xo, top, xo, bot, C_SLATE, dash=True)
        mx = W - 150
        ey = py(float(sig["entry"]))
        cv.line(6, ey, W - 6, ey, C_WHITE)
        cv.line(mx, ey - 7, mx, ey + 7, C_WHITE)
        cv.line(mx, ey - 7, mx + 9, ey, C_WHITE)
        cv.line(mx, ey + 7, mx + 9, ey, C_WHITE)
        cv.line(mx + 9, ey - 7, mx + 9, ey + 7, C_WHITE)
        sy = py(float(sig["sl"]))
        cv.line(6, sy, W - 6, sy, C_RED, dash=True)
        cv.line(mx, sy - 6, mx + 11, sy + 6, C_RED)
        cv.line(mx, sy + 6, mx + 11, sy - 6, C_RED)
        for k, t in enumerate(tps):
            ty = py(float(t["price"]))
            cv.line(6, ty, W - 6, ty, C_GREEN, dash=True)
            for d in range(k + 1):
                x0 = mx + d * 13
                cv.rect(x0, ty - 3, x0 + 7, ty + 3, C_GREEN)
        if any((b.get("v") or 0) > 0 for b in bars):
            vols = [(b.get("v") or 0.0) for b in bars]
            vmax = max(vols) or 1.0
            for i, v in enumerate(vols):
                x = left + i * step
                hgt = 26.0 * (v / vmax)
                if hgt > 0.5:
                    cv.rect(x - bw / 2.0, H - 6 - hgt, x + bw / 2.0, H - 6, C_DIM)
        data = cv.png()
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return True
    except Exception:  # noqa: BLE001
        return False
