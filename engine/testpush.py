#!/usr/bin/env python3
"""Test bildirimi — GitHub Actions'tan elle tetiklenir (Actions → Piyasa Radari Test Bildirimi).

Tarayıcı sayfası ntfy.sh'ye yayın yapamaz (ntfy.sh başka sitelerin tarayıcıdan
yayınlamasını engelliyor); bu yüzden test bildirimi motorun çalıştığı sunucudan
(GitHub Actions) gönderilir — canlı bildirimlerle aynı yol.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json
import notify


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = read_json(os.path.join(root, "config.json"), {}) or {}
    now = int(time.time())
    title = "Piyasa Radarı test"
    text = ("Bildirim testi başarılı · " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now)) + "\n"
            "A/A+ sinyaller, kâğıt hesap olayları ve motor hata bildirimleri bu kanala düşer.\n"
            f"Konu: {(cfg.get('ntfy_server') or 'https://ntfy.sh').rstrip('/')}/{cfg.get('ntfy_topic')}")
    res = notify.ntfy_publish(cfg, title, text, priority=3, tags=["bell"],
                              click=cfg.get("dashboard_url"))
    print("ntfy:", res)
    ok = bool(res.get("ok"))
    if cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"):
        tr = notify.telegram_send(cfg, title + "\n\n" + text)
        print("telegram:", tr)
        ok = ok or bool(tr.get("ok"))
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
