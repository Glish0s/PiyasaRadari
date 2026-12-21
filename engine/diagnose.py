#!/usr/bin/env python3
"""Tani: son taramanın durumunu okur, hata varsa kırmızı ışık yakar."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    diag = read_json(os.path.join(root, "state", "diagnostics.json"), {}) or {}
    st = diag.get("selftest") or {}
    print("Piyasa Radari tani raporu")
    print("ok:", diag.get("ok"), "| hata sayisi:", len(diag.get("errors") or []),
          "| uyari sayisi:", len(diag.get("warnings") or []),
          "| sure:", diag.get("duration"), "sn")
    src = diag.get("sources") or {}
    if src:
        print(" kaynaklar: tradingview", src.get("tv"), "| binance", src.get("binance"),
              "| yahoo", src.get("market_yahoo"), "| haber", src.get("news"),
              ("(tamam)" if src.get("news_ok") is not False else "(takvim alinamadi)"))
    for e in (diag.get("errors") or [])[:12]:
        print(" HATA:", e)
    for w in (diag.get("warnings") or [])[:12]:
        print(" NOT:", w)
    for c in st.get("checks") or []:
        if not c.get("ok"):
            print(" SELFTEST:", c.get("name"), "|", c.get("extra"))
    for k, v in (diag.get("instruments") or {}).items():
        if not v.get("ok"):
            print(" ENSTRUMAN:", k, "->", v.get("error"))
    for n in (diag.get("notifications") or [])[:8]:
        if not n.get("ok"):
            print(" BILDIRIM:", n.get("kind"), n.get("id"), "->", n.get("err"))
    bad = False
    if not diag:
        print(" TANI dosyasi yok ya da bos.")
        bad = True
    if diag and not diag.get("ok"):
        bad = True
    if st and not st.get("ok", True):
        bad = True
    print("SONUC:", "BASARISIZ" if bad else "BASARILI")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
