"""TradingView grafik WebSocket istemcisi — sıfır bağımlılık (stdlib socket + ssl).

TradingView'ın web grafiğinin kullandığı veri akışından (data.tradingview.com) canlıya yakın
OHLC mumları çeker: kullanıcının TradingView'da gördüğü OANDA / BINANCE / TVC sembollerinin
aynısı. Yahoo'nun ~10-15 dk gecikmesi ve vadeli/spot farkı burada yoktur.

Kullanım:
    from tvws import tv_bars
    bars = tv_bars("OANDA:XAUUSD", "60", 300)      # son ~300 saatlik mum
    bars = tv_bars("BINANCE:BTCUSDT", "D", 400)    # son ~400 günlük mum
resolution: "15" (15 dk), "60" (1 saat), "240" (4 saat), "D" (günlük)
Döner: [{"t": unix, "o": ..., "h": ..., "l": ..., "c": ..., "v": ...}, ...] (zamana göre sıralı)
Hata: TVError (çağıran yedeğe düşer).
"""
import base64
import json
import os
import socket
import ssl
import struct
import time

from util import UA

HOST = "data.tradingview.com"
PATH = "/socket.io/websocket?from=chart%2F&type=chart"


class TVError(Exception):
    pass


class _WS:
    """Küçük WebSocket istemcisi (RFC 6455, sadece metin çerçeveleri)."""

    def __init__(self, timeout=12):
        self.timeout = timeout
        self.buf = b""
        try:
            raw = socket.create_connection((HOST, 443), timeout=timeout)
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
        except Exception as e:  # noqa: BLE001
            raise TVError("bağlanamadı: " + str(e)[:80])
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = ("GET " + PATH + " HTTP/1.1\r\n"
               "Host: " + HOST + "\r\n"
               "Upgrade: websocket\r\n"
               "Connection: Upgrade\r\n"
               "Sec-WebSocket-Key: " + key + "\r\n"
               "Sec-WebSocket-Version: 13\r\n"
               "Origin: https://www.tradingview.com\r\n"
               "User-Agent: " + UA + "\r\n\r\n")
        try:
            self.sock.sendall(req.encode("utf-8"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise TVError("el sıkışma yanıtı yok")
                head += chunk
                if len(head) > 16384:
                    raise TVError("el sıkışma çok uzun")
        except TVError:
            self.close()
            raise
        except Exception as e:  # noqa: BLE001
            self.close()
            raise TVError("el sıkışma: " + str(e)[:80])
        hdr, _, rest = head.partition(b"\r\n\r\n")
        first = hdr.split(b"\r\n")[0]
        if b" 101 " not in first:
            self.close()
            raise TVError("websocket reddedildi: " + first.decode("latin-1")[:80])
        self.buf = rest

    def _send_frame(self, payload, opcode=1):
        mask = os.urandom(4)
        head = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head) + masked)

    def _recv(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise TVError("bağlantı kapandı")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_json(self, obj):
        data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_part_text(data.decode("utf-8"))

    def send_part_text(self, text):
        data = text.encode("utf-8")
        frame = ("~m~" + str(len(data)) + "~m~").encode("ascii") + data
        self._send_frame(frame)

    def recv_message(self):
        """Tek WebSocket mesajı (parçalar birleştirilmiş) döner; kapanışta None."""
        parts = []
        while True:
            hdr = self._recv(2)
            fin = bool(hdr[0] & 0x80)
            opcode = hdr[0] & 0x0F
            masked = bool(hdr[1] & 0x80)
            n = hdr[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv(8))[0]
            mask = self._recv(4) if masked else None
            payload = self._recv(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 8:
                return None
            if opcode == 9:
                self._send_frame(payload, 10)
                continue
            if opcode == 10:
                continue
            parts.append(payload)
            if fin:
                return b"".join(parts)

    def close(self):
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


def _chunks(text):
    """~m~<uzunluk>~m~<veri> parçalarını ayırır (bir çerçevede birden çok olabilir)."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("~m~", i):
            j = text.find("~m~", i + 3)
            if j < 0:
                break
            try:
                ln = int(text[i + 3:j])
            except Exception:  # noqa: BLE001
                break
            k = j + 3
            out.append(text[k:k + ln])
            i = k + ln
        else:
            j = text.find("~m~", i)
            if j < 0:
                if text[i:].strip():
                    out.append(text[i:])
                break
            if j > i:
                out.append(text[i:j])
            i = j
    return out


def _echo(ws, part):
    """~h~ kalp atışını aynen geri yolla (uzunluk bayt cinsinden)."""
    try:
        hb = part.encode("ascii", "ignore")
        ws._send_frame(("~m~" + str(len(hb)) + "~m~").encode("ascii") + hb)
    except Exception:  # noqa: BLE001
        pass


def _series_args(style, cs, sym_id, ser, symbol, resolution, n_bars):
    """create_series argümanları — TradingView protokol varyantları (sırayla denenir).

    tvdatafeed düzeni: [chart, seri, seri, sembol_id, çözünürlük, bar] — 3. arg seri adı,
    4. arg resolve_symbol'da verilen sembol kimliği. (Eski denemelerde sembol kimliği 3.
    argümandaydı → TV "unknown symbol id" diyordu.)"""
    r = str(resolution)
    ri = int(r) if r.isdigit() else r
    if style == 0:
        return [cs, ser, ser, sym_id, r, n_bars]
    if style == 1:
        return [cs, ser, ser, sym_id, ri, n_bars]
    if style == 2:
        return [cs, ser, ser, sym_id, r, n_bars, {"with_volume": True, "with_dividends": False}]
    if style == 3:
        return [cs, ser, ser, sym_id, r, n_bars, ""]
    if style == 4:
        return [cs, ser, ser, symbol, r, n_bars]
    if style == 5:
        return [cs, ser, sym_id, ser, r, n_bars]
    if style == 6:
        return [cs, ser, sym_id, r, n_bars]
    if style == 7:
        return [cs, sym_id, ser, r, n_bars]
    if style == 8:
        return [cs, ser, symbol, ser, r, n_bars]
    if style == 9:
        return [cs, ser, sym_id, "1", r, n_bars]
    if style == 10:
        return [cs, ser, sym_id, ser, r, n_bars, "regular"]
    return [cs, ser, ser, sym_id, r, n_bars]


def _attempt(symbol, resolution, n_bars, style, timeout):
    ws = _WS(timeout=timeout)
    cs = "cs_1"
    ref = "sds_1"
    ser = "s1"
    seen = []
    try:
        ws.send_json({"m": "set_auth_token", "p": ["unauthorized_user_token"]})
        ws.send_json({"m": "chart_create_session", "p": [cs, ""]})
        spec = '={"adjustment":"splits","symbol":"' + symbol + '"}'
        ws.send_json({"m": "resolve_symbol", "p": [cs, ref, spec]})
        # sembolün çözülmesini bekle (symbol_resolved) — sonra seri isteği gönder
        deadline = time.time() + min(4.0, float(timeout))
        resolved = False
        sym_id = ref
        while time.time() < deadline and not resolved:
            raw = ws.recv_message()
            if raw is None:
                raise TVError("bağlantı kapandı (sembol)")
            for part in _chunks(raw.decode("utf-8", "replace")):
                if not part:
                    continue
                if part.startswith("~h~"):
                    _echo(ws, part)
                    continue
                try:
                    js = json.loads(part)
                except Exception:  # noqa: BLE001
                    continue
                m = js.get("m")
                if m:
                    seen.append(str(m))
                if m in ("critical_error", "protocol_error"):
                    raise TVError("resolve: " + str(js.get("p"))[:80])
                if m == "symbol_error":
                    raise TVError("sembol hatası: " + str(js.get("p"))[:80])
                if m == "symbol_resolved":
                    p = js.get("p") or []
                    if len(p) >= 2 and p[1]:
                        sym_id = str(p[1])
                    resolved = True
                    break
        if not resolved:
            raise TVError("sembol çözülmedi (alınan: " + ",".join(seen[-5:]) + ")")
        ws.send_json({"m": "create_series",
                      "p": _series_args(style, cs, sym_id, ser, symbol, resolution, n_bars)})
        deadline = time.time() + float(timeout)
        bars = {}
        done = False
        while time.time() < deadline and not done:
            raw = ws.recv_message()
            if raw is None:
                break
            for part in _chunks(raw.decode("utf-8", "replace")):
                if not part:
                    continue
                if part.startswith("~h~"):
                    _echo(ws, part)
                    continue
                try:
                    js = json.loads(part)
                except Exception:  # noqa: BLE001
                    continue
                m = js.get("m")
                if m:
                    seen.append(str(m))
                if m in ("critical_error", "protocol_error"):
                    raise TVError("style " + str(style) + ": " + str(js.get("p"))[:90])
                if m == "symbol_error":
                    raise TVError("sembol hatası: " + str(js.get("p"))[:80])
                if m == "series_error":
                    raise TVError("seri hatası: " + str(js.get("p"))[:100])
                if m in ("timescale_update", "du"):
                    # TV biçimi: p = [cs, {"sds_1": {"ns": ..., "s": [{"i": 0, "v": [t,o,h,l,c,vol]}]}}]
                    # ya da p = [cs, "sds_1", {"sds_1": {...}}] — her iki biçimde de sözlükteki
                    # serinin "s" listesi (veya doğrudan liste) bar tutar.
                    p = js.get("p") or []
                    for el in p:
                        groups = []
                        if isinstance(el, dict):
                            groups = list(el.values())
                        elif isinstance(el, list):
                            groups = [el]
                        for g in groups:
                            if isinstance(g, dict):
                                arr = g.get("s") or g.get("bars") or []
                            elif isinstance(g, list):
                                arr = g
                            else:
                                continue
                            for it in arr:
                                if not isinstance(it, dict):
                                    continue
                                v = it.get("v")
                                if not isinstance(v, list) or len(v) < 5:
                                    continue
                                try:
                                    t = int(v[0])
                                    o, h, l, c = float(v[1]), float(v[2]), float(v[3]), float(v[4])
                                    vol = float(v[5]) if len(v) > 5 and v[5] is not None else 0.0
                                except Exception:  # noqa: BLE001
                                    continue
                                if o <= 0 or h <= 0 or l <= 0 or c <= 0:
                                    continue
                                bars[t] = {"t": t, "o": o, "h": h, "l": l, "c": c, "v": vol}
                    if len(bars) >= n_bars:
                        done = True
                elif m in ("series_completed", "study_completed") and bars:
                    done = True
        out = [bars[t] for t in sorted(bars)]
        if len(out) < 30:
            raise TVError("az bar (style " + str(style) + ", " + str(len(out)) + " bar; alınan: "
                          + ",".join(seen[-4:]) + ")")
        return out
    finally:
        ws.close()


def tv_bars(symbol, resolution="60", n_bars=300, timeout=12):
    """TradingView'dan OHLC mumları çeker (canlıya yakın; kullanıcının grafiğiyle aynı)."""
    try:
        n_bars = max(30, min(5000, int(n_bars)))
    except Exception:  # noqa: BLE001
        n_bars = 300
    symbol = str(symbol or "").strip()
    if not symbol:
        raise TVError("sembol yok")
    total = time.time() + max(6.0, float(timeout))
    last = None
    for style in range(12):
        left = total - time.time()
        if left < 1.2:
            break
        per = max(1.5, min(5.0, left))
        try:
            return _attempt(symbol, resolution, n_bars, style, per)
        except TVError as e:
            last = e
            msg = str(e)
            # yalnız protokol/argüman hatasında başka düzeni dene; ağ hatasında bırak
            if not ("style " in msg or "unknown symbol id" in msg or "create_series" in msg
                    or "seri" in msg or "az bar" in msg):
                raise
        except Exception as e:  # noqa: BLE001
            raise TVError("veri: " + str(e)[:100])
    if last is not None:
        raise last
    raise TVError("zaman aşımı")


if __name__ == "__main__":
    import sys
    sym = sys.argv[1] if len(sys.argv) > 1 else "OANDA:XAUUSD"
    res = sys.argv[2] if len(sys.argv) > 2 else "60"
    b = tv_bars(sym, res, 50)
    print("bar:", len(b), "| ilk:", b[0], "| son:", b[-1])
