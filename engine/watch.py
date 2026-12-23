#!/usr/bin/env python3
"""Nöbetçi: 5 dakikalık tarama döngüsü (GitHub Actions zamanlayıcısı seyrek çalışıyor).

GitHub Actions cron'u public depolarda dakikalar değil saatler arayla tetikleyebiliyor
(gözlem: ~3 saatte bir). Bu yüzden zamanlanmış her koşu bu betiği çalıştırır: koşu
~5,5 saat ayakta kalır, her **dakikada bir** `engine/main.py`'yi koşar ve durumu
commit edip push eder. Koşu bitmeden yeni bir zamanlama gelirse concurrency grubu
onu sıraya alır → tarama her dakika döner: her turda TradingView anlık fiyatı + 15 dk
barlar TP1-3/SL seviyeleriyle kıyaslanır (grafik görüntüsü `state/snaps/<sinyal>-kontrol.png`
tazelenir) ve kapanan sinyaller 15 dk yoluyla baştan ölçülüp yanlış kayıt düzeltilir
(`engine/verify.py`).

Başka bir tarama (ör. push tetikli koşu) çok yeni yaptıysa (son tarama < 55 sn önce)
o tur atlanır: iki tarama aynı anda durum yazıp işlemi çift saymasın. Bizden önce
başlamış başka bir nöbetçi koşu hâlâ sürüyorsa (GitHub API) uzun döngü açılmaz —
tek tur atılıp çıkılır; böylece iki nöbetçi aynı anda tarama yapmaz (her push yeni
bir 5 sa 20 dk döngü açıp taramaları çoğaltmaz). Eski bir nöbetçi farklı adımla
(ör. 5 dk) çalışıyorsa: döngü açan taraf her turda `sync_origin()` ile kodu
tazelediğinden yeni nöbetçi onun yanında 1 dakikalık taramaya devam eder.

Gün sonu raporu: nöbetçi her gün TR 23:50'de (veya gece yarısından sonra henüz
gönderilmediyse) `engine/daily_report.py --schedule` çalıştırır — GitHub cron'u
saatlerce gecikse bile günlük rapor zamanında gider (gönderildiyse tekrar tetiklenmez).
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from util import read_json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEP = 60                                 # 1 dakika (grafik her dakikada okunur — canlı veri)
MIN_GAP = 55                              # son tarama bundan yeniyse bu tur atlanır (dakikada tek tarama)
DEFAULT_SECONDS = 5 * 3600 + 20 * 60     # 5 sa 20 dk (koşu sınırı 6 sa)


def _run(args, timeout=None):
    try:
        p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or ""), (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, "", repr(e)


def git(*args):
    return _run(["git"] + list(args), timeout=120)


def last_scan_age(now):
    st = read_json(os.path.join(ROOT, "state", "signals.json"), {}) or {}
    try:
        return int(now) - int(st.get("updated") or 0)
    except Exception:  # noqa: BLE001
        return 10 ** 9


def sync_origin():
    """Uzakla eşitle: takılı kalmış rebase/birleştirmeyi iptal et, ağacı uzakla eşle.

    Durum dosyaları her taramada yeniden yazıldığı için yerelde kalmış eski commit'ler
    önemsiz: rebase çakışıp takıldıysa iptal edilir, `state/` altındaki sahipsiz dosyalar
    temizlenir, ağaç `origin/main`e çekilir (kod da taze olur). Push tetikli bir tarama
    aynı anda durumu yazdıysa çakışma kilitli kalmaz."""
    git("rebase", "--abort")
    git("merge", "--abort")
    git("fetch", "origin", "main")
    rc, out, err = git("reset", "--hard", "origin/main")
    if rc != 0:
        print("sync hata:", (out + err)[-200:], flush=True)
    git("clean", "-fd", "state")
    return rc == 0


def commit_state(now):
    """state/ değiştiyse commit edip push eder.

    Başka bir tarama (push tetikli koşu) aynı anda durumu yazdıysa rebase çakışabilir:
    o zaman rebase iptal edilir, `origin/main` bizim taranan durumumuzla birleştirilir
    (`-X ours`: çakışan state dosyalarında bu taramanın durumu kalır) ve push edilir."""
    git("add", "state/", "reports/")
    rc, _out, _err = git("diff", "--cached", "--quiet")
    if rc == 0:
        return False
    msg = "state: tarama " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    rc, out, err = git("commit", "-m", msg)
    if rc != 0:
        print("commit hata:", (out + err)[-300:], flush=True)
        return False
    for _try in range(2):
        rc, out, err = git("pull", "--rebase", "--autostash", "origin", "main")
        if rc != 0:
            git("rebase", "--abort")
            git("fetch", "origin", "main")
            rc, out, err = git("merge", "-X", "ours", "--no-edit", "origin/main")
            if rc != 0:
                git("merge", "--abort")
                print("birlestirme hata:", (out + err)[-300:], flush=True)
                return False
        rc, out, err = git("push")
        if rc == 0:
            return True
        print("push hata:", (out + err)[-300:], flush=True)
        time.sleep(5)
    return False


def _gh_api(api):
    """GitHub API GET (GITHUB_TOKEN varsa yetkili). Hata → None."""
    try:
        from util import get_json
        tok = os.environ.get("GITHUB_TOKEN") or ""
        kw = {}
        if tok:
            kw = {"headers": {"Authorization": "Bearer " + tok,
                              "Accept": "application/vnd.github+json"}}
        return get_json(api, timeout=12, retries=0, **kw)
    except Exception:  # noqa: BLE001
        return None


def _watch_running(repo, run_id):
    """Koşunun nöbetçi (tarama) adımı hâlâ çalışıyor mu?

    Koşu bitmiş olabilir ama son adımları (durumu kaydet / tanı) sürüyor olabilir — o koşu
    artık tarama yapmıyor sayılır. API yanıt vermezse False (eski döngü sayılmaz)."""
    d = _gh_api("https://api.github.com/repos/%s/actions/runs/%d/jobs?per_page=5"
                % (repo, run_id))
    if not isinstance(d, dict):
        return False
    for j in d.get("jobs") or []:
        for s in j.get("steps") or []:
            nm = str(s.get("name") or "").lower()
            if "tarama" in nm and "nobet" in nm and s.get("status") == "in_progress":
                return True
    return False


def other_older_loop():
    """Bizden önce başlamış, hâlâ tarama yapan başka bir nöbetçi koşu var mı?

    GitHub API'den bakılır: `radar.yml` iş akışının çalışan koşuları arasında bizimkinden
    (GITHUB_RUN_ID) küçük kimlikli ve **nöbetçi adımı hâlâ çalışan** koşu varsa o daha önce
    başlamıştır → uzun nöbet döngüsü açılmaz (tek tur atılıp çıkılır; iki döngü aynı anda
    tarama yapıp sinyalleri çift üretmesin). Bitiş adımlarındaki (durumu kaydet / tanı) ya
    da döngüsünü yeni devretmiş koşu sayılmaz — devir koşusu bu sayede döngüyü sürdürür.
    API yanıt vermezse False (döngü normal açılır)."""
    try:
        rid = int(os.environ.get("GITHUB_RUN_ID") or 0)
    except Exception:  # noqa: BLE001
        rid = 0
    if not rid:
        return False
    cfg = read_json(os.path.join(ROOT, "config.json"), {}) or {}
    url = str(cfg.get("repo_url") or "")
    parts = [p for p in url.replace(":", "/").split("/") if p]
    if len(parts) < 2:
        return False
    repo = "%s/%s" % (parts[-2], parts[-1])
    d = _gh_api("https://api.github.com/repos/%s/actions/runs?status=in_progress&per_page=50"
                % repo)
    if not isinstance(d, dict):
        return False
    for r in d.get("workflow_runs") or []:
        if not str(r.get("path") or "").endswith("radar.yml"):
            continue
        try:
            old_id = int(r.get("id") or 0)
        except Exception:  # noqa: BLE001
            continue
        if not (0 < old_id < rid):
            continue
        if _watch_running(repo, old_id):
            return True
    return False


def dispatch_next():
    """Sıradaki nöbetçiyi başlat — döngü bitince kendini devreder (workflow_dispatch).

    GitHub cron'u bu depoda saatlerce gecikebiliyor (gözlem: 4-6 sa); nöbetçi döngüsü de
    5 sa 20 dk sürdüğü için döngü bitince arada saatlerce tarama boşluğu oluyordu (son
    tarama 1 saat önce kalıyordu). Döngü bitmeden yeni bir koşu istenir (`workflow_dispatch`;
    `permissions: actions: write` + GITHUB_TOKEN). Bu koşu bizim bitiş adımlarımızı eski
    döngü saymaz → 5 sa 20 dk daha döner; zincir böyle sürer, tarama her dakika döner.
    Token yoksa / API hata verirse False döner (sonraki cron yine başlatır). Döner: True/False."""
    tok = os.environ.get("GITHUB_TOKEN") or ""
    if not tok:
        return False
    cfg = read_json(os.path.join(ROOT, "config.json"), {}) or {}
    url = str(cfg.get("repo_url") or "")
    parts = [p for p in url.replace(":", "/").split("/") if p]
    if len(parts) < 2:
        return False
    api = ("https://api.github.com/repos/%s/%s/actions/workflows/radar.yml/dispatches"
           % (parts[-2], parts[-1]))
    body = {"ref": "main"}
    try:
        from util import post_json
        code, txt = post_json(api, body, headers={
            "Authorization": "Bearer " + tok,
            "Accept": "application/vnd.github+json"}, timeout=15)
    except Exception as e:  # noqa: BLE001
        print("devir hata:", repr(e)[:160], flush=True)
        return False
    ok = 200 <= int(code) < 300
    if ok:
        print("devir: siradaki nobetci istendi", flush=True)
    else:
        print("devir hata:", code, str(txt)[:200], flush=True)
    return ok


REPORT_TZ = 3 * 3600   # Türkiye saati (rapor günü/saati TR'ye göre)


def _report_sent(day):
    """O günün raporu başarıyla gönderilmiş mi? (reports/<gün>/rapor.json → sends)"""
    rj = read_json(os.path.join(ROOT, "reports", day, "rapor.json"), None) or {}
    for s in rj.get("sends") or []:
        if isinstance(s, dict) and s.get("ok"):
            return True
    return False


def report_day_due(now):
    """Gün sonu raporu zamanı mı? TR 23:50–05:59: 23:xx'te bugün, sonrasında dün.

    GitHub cron'u saatlerce gecikebildiği için raporu sürekli dönen radar nöbetçisi
    tetikler (daily_report.py --schedule); gönderim zaten yapılmışsa None döner."""
    g = time.gmtime(int(now) + REPORT_TZ)
    if g.tm_hour == 23:
        if g.tm_min < 50:
            return None
        day = time.strftime("%Y-%m-%d", g)
    elif g.tm_hour < 6:
        day = time.strftime("%Y-%m-%d", time.gmtime(int(now) + REPORT_TZ - 86400))
    else:
        return None
    if _report_sent(day):
        return None
    return day


def main():
    now = int(time.time())
    solo = other_older_loop()
    dur = STEP if solo else int(os.environ.get("RADAR_WATCH_SECONDS") or DEFAULT_SECONDS)
    end = now + max(STEP, dur)
    print("nobetci basladi: %s | sure %d dk | adim %d dk%s"
          % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), dur // 60, STEP // 60,
             " | tek tur (baska nobetci suruyor)" if solo else ""),
          flush=True)
    git("config", "user.name", "piyasa-radari-bot")
    git("config", "user.email", "bot@users.noreply.github.com")
    phase = now % STEP   # kendi fazımız: iki nöbetçi (itme + zamanlama) aynı saniyede taramasın
    scans = 0
    skips = 0
    rep_try = 0
    while int(time.time()) < end:
        t0 = int(time.time())
        sync_origin()
        # gün sonu raporu: TR 23:50'de (veya gece yarısından sonra henüz gönderilmediyse)
        # — cron gecikse bile rapor her gün gider (gönderim yapıldıysa tekrar tetiklenmez)
        try:
            rep_day = report_day_due(t0)
            if rep_day and (t0 - rep_try) >= 300:
                rep_try = t0
                rc, out, err = _run([sys.executable,
                                     os.path.join(ROOT, "engine", "daily_report.py"), "--schedule"],
                                    timeout=420)
                rtail = [x for x in (out or "").strip().splitlines() if x.strip()]
                print("[%s] gun sonu raporu %s rc=%s | %s"
                      % (time.strftime("%H:%M:%SZ", time.gmtime(t0)), rep_day, rc,
                         " | ".join(rtail[-3:])[:300]), flush=True)
                if rc != 0 and (err or "").strip():
                    print("  stderr:", (err or "").strip()[-300:], flush=True)
                commit_state(int(time.time()))
        except Exception as e:  # noqa: BLE001
            print("gun sonu raporu hata:", repr(e)[:160], flush=True)
        age = last_scan_age(t0)
        if age >= MIN_GAP:
            rc, out, err = _run([sys.executable, os.path.join(ROOT, "engine", "main.py")],
                                timeout=900)
            tail = [x for x in (out or "").strip().splitlines() if x.strip()]
            print("[%s] tarama rc=%s | %s"
                  % (time.strftime("%H:%M:%SZ", time.gmtime(t0)), rc,
                     " | ".join(tail[-3:])[:400]), flush=True)
            if rc != 0 and (err or "").strip():
                print("  stderr:", (err or "").strip()[-300:], flush=True)
            scans += 1
            commit_state(int(time.time()))
        else:
            print("[%s] atla: son tarama %d sn once" % (
                time.strftime("%H:%M:%SZ", time.gmtime(t0)), int(age)), flush=True)
            skips += 1
        nxt = ((int(time.time()) - phase) // STEP + 1) * STEP + phase
        if nxt > end:
            break
        time.sleep(max(5, nxt - int(time.time())))
    print("nobetci bitti: tarama %d | atlama %d" % (scans, skips), flush=True)
    # Döngüyü sürdür: cron'u beklemeden sıradaki nöbetçiyi başlat (kesintisiz 1 dk tarama).
    # Tek tur (solo) koşusu devretmez — onun yanında zaten dönen bir nöbetçi var.
    if not solo:
        try:
            dispatch_next()
        except Exception as e:  # noqa: BLE001
            print("devir hata:", repr(e)[:160], flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
