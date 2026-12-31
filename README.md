# Piyasa Radarı — 7/24 A+ Sinyal Motoru

Altın (XAUUSD), Gümüş (XAGUSD), Nasdaq 100 (US100), US SPX 500 Index CFD / S&P 500 (US500), Dow 30 (US30),
Euro/Dolar (EURUSD), Sterlin/Dolar (GBPUSD), Dolar/Yen (USDJPY), Avustralya Doları (AUDUSD) ve
Ham Petrol (USOIL) için **7 gün 24 saat** çalışan, **gerçek piyasa verisiyle** beslenen, çoklu
zaman dilimi konfluens
puanlaması yapan, **A+ kalitesine ulaşan kurulumda anında telefonuna bildirim gönderen**,
TP/SL/giriş/iptal/ters tepme senaryolarını raporlayan ve **her kapanan sinyalden öğrenen**
kural bazlı bir analiz sistemidir. Dolar Endeksi (DXY) **sadece analiz/bağlam** için taranır
(`config.analysis_only`), DXY'den işlem açılmaz. BTCUSD ve ETHUSD sistemden kaldırıldı.

> Yatırım tavsiyesi değildir. Sistem kural bazlı olasılık analizi üretir; emir ve risk kararı sana aittir.

---

## 1. Nasıl çalışır (büyük resim)

```
GitHub Actions (her 10 dk) ──► engine/main.py
                                 │
     ┌───────────────────────────┼─────────────────────────────┐
     ▼                           ▼                             ▼
 Veri kaynakları          Puanlama motoru               Durum & öğrenme
 (Yahoo + yedekler)        D1/H4/H1/M30/M15 konfluens  state/signals.json
     │                     sert kapılar → A+/A/B/C        state/performance.json
     │                           │                        state/history.jsonl
     │                           ▼                        state/diagnostics.json
     │                     plan: giriş/SL/TP1-3                 │
     │                     iptal + ters tepme                   │
     ▼                                                          ▼
 ntfy.sh push ──────────────► telefon bildirimi ◄──── dashboard (web/index.html)
                                                         TradingView grafik
```

- **Tarama döngüsü** GitHub Actions üzerinde `engine/main.py` çalıştırır (her 10 dakikada bir).
  Her çalışmada tüm enstrümanlar için yeniden analiz yapılır, aktif sinyaller ilerletilir,
  yeni A+ sinyal varsa bildirim gider ve durum dosyaları depoya geri commit edilir.
- **Motor** sıfır bağımlılıklıdır (sadece Python standart kütüphanesi). İlk adımda kendi
  kendini test eder (`engine/selftest.py`), sonra tarama yapar.
- **Dashboard** (`web/index.html`) sadece statiktir: durumu GitHub'daki `state/` dosyalarından
  okur, TradingView grafiğini gömer ve ntfy konusunu dinleyerek bildirimleri anında gösterir.

---

## 2. Veri kaynakları (gerçek veri)

| Kaynak | Ne sağlar | Rol |
|---|---|---|
| **TradingView** (`engine/tvws.py` WebSocket + `tv_quote` anlık fiyat) | OANDA/BINANCE/TVC sembollerinin H1 + D1 mumları ve 15 dk barları (M15 → M30), anlık fiyat (scanner) | **Önce TradingView denenir**; WebSocket `resolve_symbol` ile sembolü çözer, `create_series` reddedilirse ("unknown symbol id") **Yahoo'ya düşülür**; anlık fiyat her taramada kullanılır (aşağıya bak) |
| **Binance** (kline API) | BTC/ETH saatlik + günlük + 15 dk | Kripto veri kaynağı (BTCUSD/ETHUSD sistemden kaldırıldı; kaynak kodda destek olarak durur) |
| **Yahoo Finance chart API** | D1 (2 yıl) + H1 (3 ay) + 15 dk OHLCV, anlık fiyat | **Yedek** (gecikmeli ~10-15 dk; çerezli oturum, query1 + query2, tempolu + 429 yeniden deneme) |
| **Twelve Data** (isteğe bağlı ücretsiz anahtar) | XAU/USD, XAG/USD, NDX, SPX, DJI, FX, BTC/USD, ETH/USD, WTI, DXY için H1 + D1 + 15 dk | TradingView + Yahoo da olmazsa yedek (`config.json → twelvedata_key`) |
| **Coinbase Exchange API** | BTC/ETH saatlik + günlük; **PAXG-USD = altın tokeni** (24/7, H1 + günlük) | **Altın yedeği** (+ kripto desteği) |
| **gold-api.com** | Canlı XAU / XAG spot fiyat | Altın & gümüş **yedek kaynak baz düzeltmesi** — yalnız vadeli/proxy kaynakta (Yahoo vb.); TradingView verisi olduğu gibi kullanılır |
| **Frankfurter (ECB)** | Günlük döviz kurları | FX yedeği (düşük çözünürlük modu) |
| **Stooq** | Günlük OHLC CSV | Son çare yedek (düşük çözünürlük modu) |
| **TradingView ekonomik takvimi** → **Forex Factory haftalık JSON** (yedek) → son yanıt önbelleği | Bu haftanın yüksek/orta etkili haberleri | Haber penceresi (TradingView birincil; yedekler devreye girerse tarama hata sayılmaz) |
| **TradingView** (dashboard) | Grafikler | Görsel grafik |

**Yedek zinciri:** Kripto → Binance (TradingView BINANCE ile aynı) → Coinbase. Kripto dışı →
TradingView (canlıya yakın, kullanıcının grafiği) → Yahoo (gecikmeli) → Twelve Data (anahtar
varsa) → Coinbase (PAXG) → Frankfurter (FX) → Stooq (günlük). TradingView WebSocket art arda 2
hatada o tarama için atlanır (`warnings`: "tradingview: ...") ve Yahoo zinciri devreye girer.
H1 verisi hiçbir kaynaktan gelmezse motor **düşük çözünürlük moduna** geçer: günlük barlardan
yön/plan üretir, `warnings` içine "H1 verisi yok" yazar ve **A+ verilmez** (en fazla A). Yani
veri kalitesi düştüğünde sistem bunu gizlemez, söyler.

**Dürüstlük notları (önemli):**
- **Birincil veri TradingView'dır**: `engine/tvws.py` kullanıcının grafikte gördüğü
  sembollerin (OANDA:XAUUSD, OANDA:NAS100USD, TVC:DXY …) H1 + D1 mumlarını TradingView grafik
  WebSocket'inden ister: bağlanır, `resolve_symbol` ile sembolü çözer (`symbol_resolved` gelir),
  sonra `create_series` gönderir (kabul edilen düzen: stil 3, 7 argüman; yanıt `du` /
  `timescale_update` içindeki `s` listesindeki `v` barlarından okunur). TradingView WebSocket art
  arda 2 hatada o tarama için atlanır (`warnings`: "tradingview: ...") ve Yahoo zinciri devreye
  girer; o da olmazsa Twelve Data → Coinbase → Frankfurter → Stooq yedekleri denenir. Kripto ise
  **Binance kline** ile (TradingView'daki BINANCE grafiğiyle aynı borsa) canlıya yakın gelir.
- **Yahoo yedeği** (TradingView çalışmadığında; gecikmeli ~10-15 dk): XAUUSD/XAGUSD COMEX vadeli
  (GC=F / SI=F) serisinden hesaplanır ve **canlı spot fiyatla baz farkı otomatik düzeltilir**
  (spot − kaynak son fiyat, tüm OHLC'ye eklenir; baz farkı %3'ten büyükse düzeltme yapılmaz ve
  uyarı eklenir), US100/US500/US30 vadeli (NQ=F / ES=F / YM=F) olur. TradingView anlık fiyatı
  (`tv_quote`, scanner) her taramada ayrıca kullanılır — kullanıcının gördüğü anlık fiyat buradan
  gelir (mumlar zaten TradingView'dan geldiyse bu istek başarısız olsa da uyarı yazılmaz).
- **Canlı H1 için en kolay yol (öneri)**: Twelve Data'da **10 saniyede ücretsiz anahtar** alıp
  `config.json → twelvedata_key` alanına yaz — o zaman Yahoo/TV olmasa da tüm enstrümanlarda gerçek
  H1 + 15 dk verisi gelir (dol/TP/SL anında işlenir). Exness'in herkese açık REST fiyat API'si yok
  (hesap/terminal arkasında); bu yüzden doğrudan bağlanamadık.
- **İnce yol (15 dk) ile simülasyon**: açık sinyaller aynı kaynağın 15 dakikalık barlarıyla
  ilerletilir (`sources.fine_bars`: Binance 15m / TradingView 15 / Coinbase 900 / Yahoo 15m).
  **Baz düzeltmesi ince barlara kaynağına göre uygulanır**: taramanın barları (ör. Yahoo vadeli)
  spot fiyata kaydırıldıysa, ince barlar da **aynı kaynaktan** geldiyse aynı miktarda kaydırılır;
  farklı kaynaktan (ör. TradingView spot 15 dk) geldiyse kaydırılmaz (`fine_bars(offset=...)`).
  (Eskiden kaydırma yalnız `source == yahoo` iken yapılıyordu → TV'in spot 15 dk barına vadeli
  farkı ekleniyor, TV kaynaklı taramada ise hiç eklenmiyordu.)
  **TradingView kaynaklı taramada baz düzeltmesi uygulanmaz** (barlar ve anlık fiyat aynı
  beslemedir; gold-api spot farkı her taramada oynadığı için geçmişi kaydırmak sabit sinyal
  seviyelerini kaydırıyordu — 31 Ara 2026 XAUUSD'de TP'ye değmeden "TP oldu" hatası bunu yaptı).
  Spot baz düzeltmesi artık yalnız yedek/vadeli kaynakta (`source != "tradingview"`) çalışır ve
  anlık fiyat referansı da aynı çerçeveye çekilir. Altın/gümüş/endekslerde TradingView sembolleri
  kullanıcının brokerına göre seçili (XAUUSD/XAGUSD/US500 → TICKMILL:...).
  Sinyal, karar anından sonraki ilk 15 dk barından itibaren izlenir (eskiden karar saatindeki H1
  barı tamamen atlanıyordu → sinyal/TP/SL geç görünüyordu); bir H1 mumu hem TP'ye hem SL'ye değse
  bile hangisinin önce vurulduğu 15 dk yolundan belirlenir. Aynı bar içinde hâlâ çakışma varsa
  açılışa (giriş barında girişe) yakın olan seviye önce sayılır — **eskiden her zaman SL
  sayılıyordu ve TP'ye ulaşmış işlem "stop oldu" görünüyordu**; artık TP önce işlenir. Bir bar
  TP1→TP2→TP3 hepsine değmiş ve giriş de o barda dolmuşsa girişten sonraki sıra da buna göre
  belirlenir; `INVALID` artık yalnız girişe hiç değmeden bozulursa yazılır (aynı barda giriş
  dolduysa işlem açılmış sayılır).
- Her taramada TradingView'ın anlık fiyatı (`tv_quote`) son kapanmış barın ardından düz bir kontrol
  olarak da işlenir: limit dolumu / TP / SL aynı taramada yakalanır (bar kapanışı beklenmez).
- Hafta sonu piyasa kapalıyken (kripto hariç) yeni sinyal üretilmez; "piyasa kapalı" uyarısı düşülür.
- Haber takvimi **TradingView ekonomik takviminden** gelir (canlı ve geçmiş test aynı kaynak; `newscal`,
  14 günlük parçalar `state/news_calendar.json`); ±15 dk yüksek etkili haber
  penceresinde yeni sinyal açılmaz ve A+ kapısı kapanır. Ayrıca **yüksek etkili haberden önceki
  `news_pre_minutes` (varsayılan 60) dakika içinde yeni sinyal açılmaz** (haber öncesi giriş yok) ve
  haberden sonra ilk H1 mumu yönü teyit edene kadar sinyal "haber sonrası teyit bekliyor" olur.
  Takvim sırası: TradingView (`newscal`) → Forex Factory haftalık JSON (yalnız TradingView
  alınamazsa, 10 dakikada bir denenir — GitHub sunucularına 403/429 verebiliyor) → son başarılı
  Forex Factory yanıtının önbelleği (`state/ff_calendar_cache.json`, en fazla 2 gün). Yedek takvim
  çalıştığında **uyarı yazılmaz** (raporun "Hatalar ve çözümü" bölümünde her gün aynı uyarı
  çıkmaz); `state/diagnostics.json → warnings` yalnız iki canlı kaynak da olmayıp son önbellek
  kullanıldığında ya da hiçbiri alınamadığında dolar (panelde "haber —").
- **Yahoo'nun bot koruması, GitHub sunucusu (Azure) IP'lerinden `urllib` isteklerine 429
  "Too Many Requests" döndürebilir.** İş akışı bu yüzden taramadan önce `curl_cffi` adlı küçük
  yardımcı paketi kurmayı dener (`pip install curl_cffi`; kurulamazsa motor yine `urllib` ile
  çalışır). curl_cffi, istekleri Chrome tarayıcısı gibi (TLS parmak izi + çerez) gönderir ve
  Yahoo 429'unu büyük ölçüde çözer. Ayrıca motor her zaman çerez ısıtma, istekler arası ~1,1 sn
  tempo, 429'da bekleme, query2 yedek host'u ve art arda 3 hatada devre kesici uygular; o anda
  diğer kaynaklar devreye girer. `state/diagnostics.json` içindeki `instruments → warnings`
  hangi kaynağın kullanıldığını ve nedenini gösterir.
- **Stooq** GitHub IP'lerinden sık sık CSV yerine başka bir yanıt döndürür ("beklenmeyen yanıt");
  bu yüzden yalnızca son çare yedeğidir.
- Twelve Data'da **10 saniyede ücretsiz anahtar** alıp `config.json → twelvedata_key` alanına
  yazarsan Yahoo'nun 429 yediği anlarda bile tüm enstrümanlar için gerçek H1 verisi gelir. Anahtar
  opsiyoneldir; sistem anahtarsız da çalışır.
- Hiçbir kaynak %100 kesintisiz değildir; bir kaynak hata verirse diğerine düşülür ve
  `state/diagnostics.json` içinde neden görünür.

---

## 3. A+ sinyal nasıl puanlanıyor

Puan **0–100**'dür ve iki yön (LONG/SHORT) ayrı ayrı değerlendirilip yüksek olan seçilir.
Her faktör kendi ağırlığıyla katkı verir; ağırlıklar öğrenmeyle güncellenir (bkz. §6).

| Faktör | Maks | Neye bakar |
|---|---|---|
| Trend uyumu (D1/H4/H1/M30/M15) | 27 | D1 EMA50/EMA200, D1 fiyat-EMA200/50, D1 yapısı; H4 EMA20/50 + fiyat + yapı; H1 EMA20/50; M30 EMA20/50; M15 EMA20/50 |
| Piyasa yapısı | 17 | H4 BOS (yapı kırılımı), H4 swing yapısı (HH/HL – LH/LL), H1 yapısı, M30 swing yapısı, M15 yapısı |
| Momentum | 15 | RSI(H4) sağlıklı bandı, MACD(H4) histogram dönüşü, Stochastic(H1) aşırı bölgeden dönüş, RSI(M30), RSI(M15) |
| Oynaklık / ADX | 10 | ADX(H4) trend gücü, ADX(M30) trend gücü, ATR(H1) yüzdelik rejimi (sıkışma/zirve) |
| Seviye konfluensi | 12 | En yakın destek/direnç (dokunuş sayısı), Fibonacci 0.382–0.618 değer bölgesi, yuvarlak seviye, önceki gün H/L, hafta açılışı |
| Mum onayı | 15 | H1 yutan/çekiç/kayan yıldız, H4 kapanış konumu, H1 daha yüksek dip / daha düşük zirve, M30 yönlü kapanış, M15 yönlü kapanış |
| Seans zamanlaması | 4 | Londra+NY ortası 4, aktif seans 3, Asya 1, rollover 1 |
| Risk/ödül | 10 | TP2'ye R:R ≥ 2.5 → 10; ≥ 2.0 → 8; ≥ 1.6 → 5; ≥ 1.3 → 2 |
| Kross-piyasa rejimi | 4 | DXY ters korelasyonu (altın, gümüş, FX, kripto, petrol), DXY trendi, endekslerde VIX rejimi, haber penceresi |
| RSI ayrışması | 5 | H4/H1 ters ayrışma → ceza; destekleyen ayrışma → tam puan |
| Order flow (hacim/CVD/VWAP) | 12 | CVD eğimi (alıcı/satıcı kontrolü), CVD/fiyat ayrışması (birikim–dağıtım), RVOL + yönlü kapanış, absorpsiyon (yüksek hacim + dar gövde + fitil reddi), VWAP kontrolü. FX'te hacim olmadığından aralık proxy'si kullanılır (faktör en fazla 6/12) |
| Likidite & dengesizlik | 10 | Likidite süpürmesi (stop avı) son 24 saat, FVG (dengesizlik) bölgesi, order block (kurumsal emir bloğu) bölgesi, işlem aralığında prim/iskonto |

**Not:** R:R faktörü, işlem planı (giriş/SL/TP) hesaplandıktan sonra puanlanır; plan hesaplayıcı SL'den
daha yakın bir direnç varsa TP2'yi gerçek dirence taşır ve R:R buna göre hesaplanır.

### Sert kapılar (A+ için hepsi gerekli)

1. D1 trendi işlem yönüyle uyumlu
2. H4 trendi işlem yönüyle uyumlu
3. R:R (TP2) ≥ 1:1.8
4. H4'te ters RSI ayrışması yok
5. Haber penceresinde değil (yüksek etkili ±15 dk, orta etkili ±5 dk)
6. **Haber sonrası H1 teyidi**: yüksek etkili haberden sonra en az 5 dk geçmiş ve haberden sonra
   kapanan son H1 mumu işlem yönünde olmalı (değilse "haber sonrası teyit bekliyor")
7. Rollover penceresinde değil (21:00–01:00 UTC)
8. ATR yüzdelik rejimi aşırı zirvede değil (< %97)
9. Veri kalitesi tam: D1 ≥ 180, H4 ≥ 50, H1 ≥ 100, M30 ≥ 50, M15 ≥ 100 bar
10. Piyasa açık / veri taze (H1 son mum 3 saatten eski değil; kripto hariç)
11. Puan eşiği aşıldı (varsayılan 70/100; geçmiş testle kalibre edildi, öğrenmeyle 60–85 arasında uyarlanır)

### Notlar

- **A+**: puan ≥ eşik (varsayılan 70) **ve** yukarıdaki kapıların tamamı
- **A**: puan ≥ eşik − 22 (varsayılan 48) ve **D1 veya H4 uyumu** + R:R ≥ 1.8 + haber penceresi yok + haber sonrası teyit tamam. (D1 uyumu tek başına şart değil: D1 trendinin tersine H4 dönüşü de A olabilir — yoksa D1 tek yönlüyken ör. düşüş piyasasında yalnızca short sinyal açılır, buy neredeyse hiç gelmezdi.)
- **B**: puan ≥ eşik − 30 (varsayılan 40)
- **C**: diğer (dashboard'da "NÖTR" gösterilir)

**Bildirim** hem **A+** hem **A** sinyalde gider (config `notify_min_grade`: `"A"`). A+ bildirimi
acil (yüksek öncelik), A bildirimi normal önceliklidir; B/C yalnızca izleme listesindedir. A+ veya A
olması için eksikler ("Eksikler" / `needs`) tarayıcıda yazar.

---

## 4. İşlem planı, iptal ve "ters tepme"

Her sinyal için motor şunları üretir:

- **Giriş**: piyasa (mevcut fiyat) veya **limit** (değer bölgesi: H4 EMA20 / fib 0.382–0.618 /
  destek-direnç yakını / **VWAP, POC, değer alanı kenarı, FVG, order block**). Limit girişte bölge
  `entry_zone` olarak verilir; fiyat bölgeden uzaksa "kovalama" tavsiyesi düşülür.
  **Konfluens girişi (nokta atışı)**: adaylar ağırlıklıdır (destek/direnç 2.0 · POC 2.0 · VWAP 1.5 ·
  VAL/VAH 1.5 · OB 1.5 · H4 EMA20 1.4 · fib 1.2 · FVG 1.2); 0.25 ATR içindeki adaylar aynı bölge
  sayılır ve ağırlıkları toplanır; en güçlü bölge `ağırlık / (1 + 0.6 × fiyat uzaklığı ATR)` ile
  seçilir (0.9 ATR'den uzak aday alınmaz — `fresh_filter` 1.0 ATR üstünü "geç kalmış" sayar). Aynı
  yerde EMA + fib + seviye + VWAP/POC birleşiyorsa giriş oraya konur; mum o seviyeye dokununca dolar.
- **Kurgu tipi**: BREAKOUT (H4 BOS), PULLBACK (değer bölgesi), MOMENTUM, REVERSAL,
  **SWEEP** (likidite süpürmesi / stop avı sonrası geri dönüş), **OB** (order block geri testi).
- **SL**: girişin ters tarafındaki **gerçek seviyenin ötesine** konur — son 12 bar ucu, H1/H4
  swing dip-zirveleri, destek/direnç kümeleri ve önceki gün ucu adayları arasından girişe en
  yakın yapısal seviye (`seviye ∓ 0.15–0.20 ATR` tampon; en az 0.55 ATR uzak). Eskiden 0.9 ATR'ye
  zorlanıyor / 2.6 ATR'ye kırpılıyordu → SL seviyeden kopuk, keyfi bir yerde kalabiliyordu.
- **Giriş**: konfluens bölgesindeki gerçek seviyeye konur (limit) ya da fiyat seviyedeyse
  piyasadan girilir; gerçek seviye yoksa uydurma 0.45 ATR limiti konmaz, piyasa girişi olur.
- **TP1/TP2/TP3 — nokta atışı hedefler**: sabit R çarpanı yerine **gerçek seviyeye** oturtulur
  (`scoring.plan_for → snap_target`). Seviyeler `C["levels"]`: D1/H4/H1 swing kümeleri + VWAP/POC/
  VAH/VAL/FVG/OB — fiyatın gerçekten tepki verdiği yerler. Bantlar: TP1 `0.6–1.6 × tp1_r`
  (tercih `exits.tp1_r`, şu an 0,5R → 0,3–0,8R), TP2 `max(1.9, 0.75 × tp2_r) – 1.45 × tp2_r`
  (şu an 1,9–2,9R; `rr2 ≥ 1.8` kapısı korunur), TP3 `max(TP2 + 0.7R, 0.75 × tp3_r) – 1.4 × tp3_r`
  (şu an 2,6–4,5R). Seçim: tercih edilen R'ye yakınlık − 0.06 × seviye gücü (dokunuş/konfluens,
  en çok 3). Bantta seviye yoksa sabit R (entry ± R × risk) kullanılır. Hedef seviyenin tam
  kendisine konur (mum o seviyeye dokununca TP dolar); sıralama zorlanır (TP1 < TP2 < TP3, arada
  en az 0.6R). Paylar `exits.portions`'tan gelir (varsayılan ve şu an **[0.3, 0.4, 0.3]** →
  TP1'de %30, TP2'de %40, TP3'te %30 kapanır; TP1 kuralı aşağıda). **Çıkış ayarı imzası `exits_key`** (tp1/tp2/tp3 R +
  paylar) sinyale yazılır: `main._replan` eski sinyalleri yalnızca ayar değiştiğinde sabit R'ye göre
  yeniden hizalar; ayar aynıysa seviyeye oturtulmuş hedefler her taramada sıfırlanmaz. Eski ölçüm
  (TP1 = 0,2R, 6. çalıştırma, son 2 yıl, haber filtreli): kazanma oranı %80,9 (eğitim) / %80,7
  (test); 0,3R'de %73,8/%76,1; 0,8R'de %55,3/%54,8. **Kazanma oranı TP1 geometrisiyle yükselir
  ama kazançlar küçülür; spread/komisyon (`cost_r` = 0,03R) TP1 = 0,2R'nin +0,06R'lik kısmını
  +0,03R'ye indirir.**
- **İptal koşulu**: `invalidate_text` — "H1 kapanış [invalid] altında/üzerinde olursa kurgu iptal".
  Iptal seviyesi son swing ± 0.10 ATR'dır; SL'den önce gelir (SL %0.35 ATR, iptal %0.10 ATR).
- **Pozisyon**: `risk% × hesap / (risk × point_value)` lot (2 ondalık, min 0.01). Kartta hesap/risk
  ayarlarını değiştirince lot anında yeniden hesaplanır.
- **Yönetim kuralı (simülasyonda aynen uygulanır, tüm enstrümanlar)**: paylar `exits.portions`'tan
  gelir — %30/%40/%30.
  - **TP1 kuralı**: fitil TP1'e değip mum TP1'in gerisinde kapandıysa (reddedilme = kırılım riski)
    pozisyonun tamamı TP1'den kapatılır (`FULL`, `tp1_exit="close"`); bildirim "🎯 TP1 geldi —
    işlemi kapatın · ... · Kırılım riski var: TP1 geldi, işlemi kapatın." olur.
  - Mum TP1'i koruyorsa (`tp1_exit="wait"`): TP1'de %30 kâr alınır, **SL girişe çekilir**, kalan
    %70 TP2/TP3'e beklenir. Bildirim: "🎯 Hedef TP1 oldu · ... · SL'yi girişe çekin, beklemeye devam
    edin. / SL (giriş): ... · TP2 ... · TP3 ...". Böylece TP1'den hemen sonra yeni bir sinyal
    açılmaz (pozisyon kalanıyla açık kalır); TP2'de %40 kapanır + SL TP1'e çekilir; TP3'te kalan
    kapanır. TP1 sonrası SL girişe gelirse olay "Başabaş stop — TP1 kârı kilitli" olarak bildirilir.
  - Eski erken başabaş kilidi (`be_at_r`/`be_lock_r`) kapatıldı (`be_at_r=0`): SL ancak TP1
    gerçekleşince girişe çekilir, TP1'e varmadan +0.1R'de kesilme olmaz. SL önce kontrol edilir
    (muhafazakâr). `[1.0, 0.0, 0.0]` ayarlanırsa tüm pozisyon TP1'de kapanır (eski tek hedef).
  - TP1 kuralında TA geri çekilme yoktur: kırılım riski kararı mumun TP1 kapanışına göredir.
- **Ters tepme senaryoları**:
  - H1 kapanışı iptal seviyesinin ötesinde → kurgu iptal, işlem açma.
  - H4 kapanışı EMA50'nin ters tarafında → trend zayıfladı, TP1'de kısmi kâr al.
  - DXY'nin H4 kapanışı EMA50 üzerine (dolar güçleniyor) → USD ters korelasyonlu enstrümanlarda baskı.
  - VIX eşiğin üzerine çıkarsa endeks long'larını kapat.
- **Geçerlilik**: 12 saat (config `signal_valid_hours`) **yalnızca girişi dolmamış (bekleyen
  limit) sinyal** için — süre dolunca `EXPIRED` olur (`r` yok, istatistiğe girmez). **Girişi dolmuş
  pozisyon TP veya stop olana kadar açıktır**; süreyle kapanmaz (eskiden 12 saatte `EXPIRED`
  sayılıyordu → kullanıcının açık işlemi sürerken bot sinyali kapatıp yeni "işlem aç" bildirimi
  gönderiyordu; sabit R dışı EXPIRED sonuçlar öğrenme/istatistiği bozuyordu).
- **Açık işlem varken aynı enstrümanda yeni sinyal açılmaz**: bir enstrümanda açık sinyal
  (`ACTIVE/FILLED/TP1/TP2`) varsa — yön fark etmez — o enstrüman için yeni sinyal oluşturulup
  bildirim gitmez; tanı dosyasında "açık işlem var (TP/SL bekleniyor)" olarak düşer. Pozisyon
  TP veya stop olunca enstrüman yeniden sinyale açılır.
- **Kaçırıldı / Geçersiz**: giriş dolmadan TP1 görüldüyse "MISSED"; iptal seviyesi girişten önce
  kırıldıysa "INVALID". İkisi de istatistiğe dahil edilmez.

---

## 5. Dashboard

`web/index.html` — telefon için tasarlanmış koyu temalı terminal:

- **Menü (sol üstteki üç çizgi)**: çekmece açılır → bölümler (Anasayfa, Anlık Analiz, Kâğıt Hesap…) ya da **Günlük Raporlar**.
  Günlük Raporlar `reports/list.json`'u okur, her günün raporunu listeler (kâr/zarar rengiyle);
  bir güne dokununca o günün raporu (grafiklerle) açılır. Rapor gelince ntfy'den
  "📊 Günün raporu geldi — incelemek için basın" mesajı düşer.
- **Anlık Analiz** (menü → ⚡ Anlık Analiz): seçtiğin enstrüman için **yalnız "Analiz Et" düğmesine
  basınca** en son taramanın verisiyle anlık rapor çıkarır: fiyat, yön/skor/not, zaman dilimi
  eğilimleri, RSI/ADX/ATR, yakın destek/direnç seviyeleri (fiyata uzaklık %), Kırılım Nöbetçisi
  kutusu ve "kutu üstü kapanış → LONG / kutu altı kapanış → SHORT" hedefli-stoplu senaryolar,
  motorun aday planı (giriş/stop/TP2/R:R), eksik kalan A+ koşulları, order flow ve yaklaşan
  haberler. Arka planda kendiliğinden çalışmaz; ek ücret/anahtar istemez (`signals.json → watch`
  içindeki `breakout` özeti kullanılır).
  **Grafik fotoğrafı yorumu**: yüklediğin grafik ekran görüntüsünü sade Türkçeyle yorumlar;
  çizilmiş yatay seviyeler, trend çizgileri, kanallar, kutular, oklar ve formasyonların mantığını
  anlatır, koşullu long/short senaryoları çıkarır ve sistemin o anki verisiyle karşılaştırır.
  Görsel yorum için cihazda saklanan isteğe bağlı bir yapay zekâ anahtarı gerekir: **Google
  Gemini** (ücretsiz anahtar: https://aistudio.google.com/apikey — kart gerekmez, günlük ücretsiz
  kota) varsayılandır; OpenAI da seçilebilir (kendi anahtarın/mevcut kredin). Anahtar yalnız
  tarayıcının localStorage'ında tutulur, panele/depoya yazılmaz; model adları
  `web/config.js → aiVision` içinden değişir. Yatırım tavsiyesi değildir; çizimler yanlış okunabilir.
- **Kâğıt hesap**: 5000$ · 0.01 lot XAUUSD simülasyonu — bakiye/özkaynak/kâr-zarar kartları, açık
  kâğıt işlem, olay günlüğü (giriş doldu, TP1/2/3, SL, süre doldu) ve kapanan kâğıt işlemler.
- **Aktif sinyaller**: skor halkası, yön/not, R-merdiveni (SL → Giriş → TP1/TP2/TP3 görsel
  yol haritası), giriş/SL/TP/R:R/lot/risk kartları, **kontrol grafiği** (işlemin açılışından
  itibaren H1 mumları; ▲ giriş · ✕ SL · ● TP1/2/3 · ┆ açılış), **order flow** kutusu
  (VWAP/POC/VAH/VAL/RVOL/süpürme), **iptal
  koşulu**, **tavsiyeler**, **olası ters tepme senaryoları**, gerekçe çipleri, toplam açık risk /
  limit satırı, geçerlilik geri sayımı. A+ kartı altın, A kartı yeşil çerçeveli.
- **Tarayıcı**: 11 enstrümanın (10 işlem + DXY analiz) fiyat, skor, yön, D1/H4/H1/M30/M15 trend okları, RSI, ADX, kurgu tipi;
  "kapalı", "haber", "teyit bekliyor" rozetleri. Satıra dokun → grafik o enstrümana geçer.
- **Grafik**: TradingView'ın resmî widget'ı (gerçek veri), TR arayüz, saatlik mum, EMA + RSI.
- **Performans**: kazanma oranı, ortalama R, kâr faktörü, R eğrisi (canvas), enstrümana/kurguya
  göre tablo, **Sonuçlar** (kapanan her sinyal: yön, giriş → çıkış, durum, R, MFE/MAE, süre;
  enstrüman filtresi seçilince R eğrisi ve öğrenme günlüğü de filtrelenir), motor ağırlıkları,
  öğrenme günlüğü.
- **Geçmiş Test**: walk-forward backtest sonucu — eğitim (ilk %70) ve test (son %30) kartları,
  enstrümana göre R tablosu ve notlar (bkz. §12).
- **Haberler & Rejim**: DXY / VIX / ABD 10Y / risk rejimi, **sonraki haber sayacı** ve 24 saatteki
  yüksek etkili haberler.
- **Ayarlar**: hesap büyüklüğü ve risk % (cihazda saklanır, lot hesabı anında değişir),
  bildirim testi, ntfy konusuna abone linki.
- **Bildirim**: zil düğmesi tarayıcı bildirim izni ister; ntfy konusu SSE ile dinlenir, yeni
  bildirim gelince sayfa anında yenilenir.

**Nasıl açılır:**
1. Bu sohbetin projesinde **Run (▶)** düğmesine bas → önizleme açılır (web/index.html).
2. İnternette her yerden açmak için (telefon tarayıcısı dahil):
   **https://raw.githack.com/Glish0s/PiyasaRadari/main/web/index.html**
   (depo adın farklıysa `web/config.js` içindeki `owner/repo` alanını güncelle).
3. İstersen kalıcı kısa adres: GitHub → **Settings → Pages → Source: Deploy from a branch →
   main / (root) → Save** → birkaç dakika sonra **https://glish0s.github.io/PiyasaRadari/**
   (kök `index.html` otomatik olarak `web/index.html`'e yönlendirir). Bu adres bildirimlerdeki
   "aç" bağlantısı için de kullanılabilir (`config.json → dashboard_url`).
4. Not: `cdn.jsdelivr.net` HTML dosyalarını `text/plain` olarak servis eder (kaynak kodu görünür);
   bu yüzden dashboard için raw.githack veya GitHub Pages kullan.

---

## 6. Bildirimler (telefonuna anında push)

Motor yeni A+ sinyal yayınladığında ve sinyal olaylarında (giriş doldu / TP1 / TP2 / TP3 / SL /
süre doldu / geçersiz) **ntfy.sh** üzerinden push gider. ntfy **ücretsizdir, hesap açmak gerekmez**.

Kurulum (2 dakika):
1. Telefonuna **ntfy** uygulamasını kur (App Store'da "ntfy" — ntfy.sh resmî uygulaması).
2. Uygulamada **+ (Abone ol / Subscribe)** → konu adı: `config.json` içindeki `ntfy_topic`
   (varsayılan: `piyasa-radari-g7x2m9q4`).
3. **Bildirim testi**: ntfy.sh başka sitelerin tarayıcı sayfalarından yayın yapmasına izin vermez
   (403/CORS) — bu yüzden dashboard'daki "Bildirim testi" düğmesi GitHub Actions'ta
   **Piyasa Radari Test Bildirimi** iş akışını açar; **Run workflow**'a basınca test bildirimi birkaç
   saniyede telefonuna düşer (motorun canlı bildirimleriyle aynı yol). Actions → **Piyasa Radari
   Test Bildirimi** → Run workflow doğrudan da kullanılabilir.
4. Motor ilk A/A+ sinyalini ürettiğinde bildirim otomatik gelir.

- **Safari'de eski sayfa görünüyorsa**: Safari/CDN önbelleği eski `app.js`/`index.html`'i gösterebilir;
  adresi `…/web/index.html?v=30` ile aç ya da sayfayı yenile. Altbilgide "sürüm 30" yazmalı.
- **Dashboard'da veri yok / eski görünüyorsa**: sayfa veriyi `raw.githubusercontent.com`'dan çeker;
  Safari'de "İçerik Engelleyicileri" kapat, sayfayı yenile (⟳) veya `?v=30` ile aç.

- Konu herkese açıktır (rastgele son ekli olsa da); özel tutmak istersen `config.json` içindeki
  `ntfy_topic` değerini başka bir rastgele kelimeyle değiştir ve ntfy uygulamasında yeni konuya abone ol.
- **Telegram** da opsiyonel olarak desteklenir: `config.json` içindeki `telegram_bot_token` ve
  `telegram_chat_id` doldurulursa aynı mesaj Telegram'a da gider.

Bildirim içeriği: yön, skor, kurgu, giriş (ve bölge), SL, TP1/TP2/TP3, R:R, lot ve risk ($),
iptal koşulu, geçerlilik süresi, tavsiye ve gerekçeler.

### Gün sonu raporu (dashboard'dan bağımsız)

`engine/daily_report.py` + `engine/report_view.py` + `.github/workflows/gunluk_rapor.yml`:
her gün Türkiye saati **23:50**'de `state/` verilerinden **aşırı sade** bir gün
sonu raporu üretir ve telefonuna **mesaj** olarak gönderir (ntfy + varsa Telegram).
**Tetikleme**: GitHub cron'u saatlerce gecikebildiği için raporu asıl olarak sürekli dönen
radar nöbetçisi (`engine/watch.py`) TR 23:50–05:59 arasında `daily_report.py --schedule` ile
çalıştırır (rapor o gün için bir kez gönderilmişse tekrar tetiklenmez); zamanlanmış yedek koşu
00:30 TR'dedir. `--schedule` her zaman doğru günü seçer: TR 23:00+ ise bugün, değilse son
tamamlanan gün (dün) — cron geç kalıp gece yarısından sonra çalışsa bile rapor doğru güne gider.
Dashboard'a yazmaz; raporlar kendi klasöründe yaşar (dashboard yalnızca sol üstteki menüden
**Günlük Raporlar** seçilince `reports/list.json`'u okuyup listeler):

- `reports/<YYYY-MM-DD>/rapor.html` — telefon için sade rapor: büyük özet kartları, "Bugün ne
  oldu?" maddeleri, **hatalar ve çözümü** (sorun nerede, nasıl düzeltilir), **son 14 günün
  kâr/zarar çubukları**, **hesabın son 30 günü çizgisi**, **sinyal karnesi** (kazanan/kaybeden
  halkası + enstrümana göre çubuklar), **bugün kapanan işlemler** (her satırda **açılış ve
  kapanış saati** TR saatiyle — işlem önceki gün açıldıysa gün de yazılır — sonuç, kâr/zarar $ ve R;
  başabaş stopuyla kârla kapananlar "başabaş stopu — kârla kapandı" görünür) ve "Yarın için"
  notları (geçici korumalar + yaklaşan önemli haberler).
- `reports/<YYYY-MM-DD>/grafik-gunluk.png`, `grafik-hesap.png` — aynı grafiklerin PNG hali
  (sıfır bağımlılık, `snapshot.Canvas`).
- `reports/<YYYY-MM-DD>/rapor.md` — sade yazı özeti; `rapor.json` — veri + gönderim kaydı.
- `reports/index.html` — tüm günlerin arşivi; `reports/list.json` — dashboard'un
  **Günlük Raporlar** listesi (gün, başlık, kâr/zarar, renk; en yeni üstte).

Mesaj başlığı **"📊 Günün raporu geldi"** olur; metin "incelemek için basın" diye başlar,
arkasından aşırı sade özet gelir (dashboard'a bakmadan okunur): "Bugün kâğıt hesap 7,34 $
kaybetti. 2 işlem kapandı: 2 zararlı...", hesap bakiyesi ve rapordaki grafik bağlantısı.
**Rapor dosyası (`rapor-<gün>.html`) mesajın ekinde gelir** (ntfy eki PUT ile yüklenir;
uygulamada bildirimin ekinden açılır/indirilir; ntfy eki ~3 saat sonra silinir — bildirime
dokununca rapor da açılır). Telegram doldurulduysa aynı dosya `sendDocument` ile belge olarak
gider. Rapor linki `raw.githack.com/<owner>/<repo>/main/reports/<gün>/rapor.html`, PNG linki
`raw.githubusercontent.com/.../reports/<gün>/grafik-gunluk.png` olur (`config.json → snap_base`,
`repo_url`). Ek gönderilemezse otomatik olarak normal metin mesajına düşer.

- **Hatalar ve çözümü** paneli: `state/diagnostics.json`'daki sorunlar (motor hataları, kendi
  kendini test, veri kaynağı/eksik veri, bildirim gitmemesi) aşırı sade yazılır; her birinin
  altında **Çözüm:** satırı ne yapılacağını söyler (ör. "Yahoo 429 → bir şey yapmana gerek yok,
  sonraki taramada düzelir; sık olursa config.json → twelvedata_key"). Normal notlar (TV fiyat
  farkı, spot baz düzeltmesi) listeye girmez. Sorun yoksa "✓ Her şey yolunda" yazar. Mesajda
  sorun varsa kısa bir "Sorun: N tane · ... (çözümü raporda)" satırı da düşer; yalnız küçük
  uyarı varsa "Not: N küçük uyarı var (çözümü raporda)" yazar.

- Zamanlanmış koşu günde bir kez mesaj atar (`--schedule`); aynı gün ikinci kez göndermez.
  Elle: Actions → **Gun Sonu Raporu** → Run workflow (`--force`, her zaman gönderir). Kod yolu
  (push) tetiklendiğinde o gün henüz gönderilmediyse bir örnek rapor gönderir.
- Deneme: `python3 engine/daily_report.py --day 2026-02-21 --no-send` (yalnız dosya üretir).
  Rapor klasörü iş akışı tarafından commit'lenir (`rapor: gun sonu <gün>`).

---

## 7. GitHub Actions kurulumu (24/7 tarama)

Depo oluşturup dosyaları push ettikten sonra:

1. GitHub'da deponun **Actions** sekmesine git → iş akışı **Piyasa Radari**'yi aç →
   **Run workflow** ile ilk taramayı elle başlat (ilk tarama ~1–2 dk).
2. İş akışı `engine/selftest.py` → `engine/main.py` → durumu commit → `engine/diagnose.py`
   sırasıyla çalışır. Hata varsa iş kırmızı görünür ve `state/diagnostics.json` içinde neden yazar.
3. Varsayılan zamanlama **her 10 dakika**dır (`*/10 * * * *`).
   - **Public depo**: Actions dakikaları ücretsizdir → 10 dk güvenle kalır (günde 144 tarama).
   - **Private depo**: aylık 2.000 ücretsiz dakika var; 10 dk'lık cron ~4.300 dk/ay yer →
     private depoda `*/30 * * * *` (~1.440 dk/ay) daha güvenli.
   - **Önemli (ölçüldü)**: GitHub'ın zamanlayıcısı public depolarda cron'u seyrek tetikliyor
     (bu depoda gözlem: `*/10` yazmasına rağmen koşular ~3 saatte bir geldi; 20 Aralık 2026'da
     zamanlanmış koşular 17:50, 20:40, 23:34, 02:17, 08:18 UTC — arada 6 saat boşluk oldu).
     Bu yüzden koşu (zamanlanmış ya da push'dan gelen ilk koşu) bir **nöbetçi döngüsü**
     çalıştırır (`engine/watch.py`): koşu ~5 sa 20 dk ayakta kalır, her dakikada bir
     `engine/main.py`'yi koşar ve durumu commit eder.
   - **Devir (kesintisiz döngü)**: döngü bitince kendini devreder — `engine/watch.py` GitHub API
     ile `workflow_dispatch` açar (`radar.yml`; `permissions: actions: write` + `GITHUB_TOKEN`).
     Yeni koşu 5 sa 20 dk daha döner; zincir böylece sürer. Tekilleştirme kontrolü eski koşunun
     **nöbetçi adımının hâlâ çalışıp çalışmadığına** bakar (`_watch_running`): devreden koşunun
     artık bitiş adımları (durumu kaydet / tanı) sürdüğü için yeni döngüyü engellemez. Cron'un
     saatlerce gecikmesi artık taramayı durdurmaz (eskiden döngü bitince sonraki cron'a kadar —
     saatlerce — tarama olmuyordu; 22 Aralık sabahı son tarama 08:59 UTC'de kalmıştı). Devir
     isteği başarısız olursa sonraki cron yine başlatır (o da döngü açar).
   - Push / elle tetiklenen koşular kendi grubunda anında tek tarama yapar.
   - **Tekilleştirme**: bizden önce başlamış başka bir nöbetçi koşu hâlâ sürüyorsa (GitHub API,
     `GITHUB_TOKEN` ile) uzun döngü açılmaz — tek tur atılıp çıkılır. Böylece her push yeni bir
     nöbetçi doğurmaz; yalnız en eski nöbetçi döngü açık kalır ve kodu her turda `sync_origin()`
     ile tazelediğinden sonraki tarama yeni kodla döner. Eski koşunun nöbetçi adımı bitmişse
     (devir anındaki bitiş adımları) döngü sayılmaz.
   - Nöbetçi, başka bir tarama son 55 saniye içinde yaptıysa o turu atlar (iki tarama aynı anda
     durum yazıp işlemi çift saymasın diye).
   - 10 dk'nın kazancı **gecikme**: H1 mumu kapanır kapanmaz (30 dk'lık düzende ortalama 15 dk
     sonra) motor cevap verir; haber penceresi (±15 dk), haber sonrası teyit (5 dk) ve kâğıt hesap
     olayları (giriş doldu / TP1 / SL) çok daha isabetli yakalanır. Analiz yine kapanmış H1
     mumlarıyla yapıldığı için sinyal *kalitesi* değişmez, sadece zamanında ulaşır.
4. Durum commit'leri her taramada `state/` altına yazılır (`state: tarama <zaman>` mesajıyla).
   `state/history.jsonl` sinyal geçmişinin kalıcı kaydıdır.
5. İlk taramadan sonra dashboard'da "motor çalışıyor" görünür; A+ sinyaller geldikçe
   "Aktif Sinyaller" bölümü dolar.
6. Her tarama `state/` içine küçük bir commit ekler (dashboard'un taze veri okuyabilmesi için).
   **10 dk'lık düzende bu günde ~144 commit demektir**; dosyalar küçük ve git delta sıkıştırması
   kullandığı için artış sınırlıdır (tahmini ayda birkaç MB) ama depo boyutu büyürse cron'u
   seyreltebilir (`*/15` veya `*/30 * * * *`) — sinyaller 12 saat geçerli olduğundan çok seyrek
   tarama da çalışır.
7. Kota/rate limit notu: her tarama ~11 enstrüman için Yahoo'dan H1+D1 çeker (aralarında ~1,1 sn
   tempo, çerez ısıtma, 429 beklemesi, yedek kaynak zinciri var). 10 dk = günde ~144 tarama; Yahoo
   bir gün 429 vermeye başlarsa motor yedeklere düşer ve gerekirse cron'u `*/15`/`*/30` yapmak yeterli.

> Depo **public** olmalı ki dashboard tarayıcıdan token'sız veri okuyabilsin. Özel tutmak istersen
> dashboard'un veri kaynağını kendi sunucunla değiştirmen gerekir.

---

## 8. Kendini geliştirme

Motor her kapanan sinyalde sonucu (R) `state/history.jsonl`'a ve `state/performance.json`'a işler:

- **İstatistik**: genel, enstrüman, kurgu tipi ve not bazında n, kazanma oranı, ortalama R, kâr faktörü.
- **R eğrisi**: kümülatif R (equity) — dashboard canvas'ta çizilir.
- **Ağırlık öğrenimi**: her faktörün katkı payı (`factor_shares`) ve sonuç R'ye göre
  `w ← w · exp(lr · R · (pay − ortalama pay))`, [0.55, 1.7] aralığında sınırlı.
  İyi sonuç veren faktörün ağırlığı artar, kötü sonuç verenin düşer.
- **Eşik uyarlaması**: kazanma oranına göre değil **net beklentiye (avg R)** göre, kademe
  sayacıyla (`thresholds.meta`): genel eşik her **25 yeni kapanışta** en fazla ±1 oynar
  (beklenti < −0,02R ise artar, > +0,15R ise azalır; 62–85 arası). Enstrüman eşiği her
  **10 yeni kapanışta** ±1 oynar (beklenti < −0,03R ise artar, > +0,15R ise azalır; 62–88
  arası). Sayaç toplam `n % N`'e bağlı değildir: gölge katkısı veya atlanan kapanışlar
  kademeyi kaydırmaz; eşik enstrümanın kendi beklentisine göre öğrenilir.
- **Gölge takip** (`engine/shadow.py`, `state/shadow.json`): sinyale dönüşmeyen A/A+
  adaylar (korelasyon, portföy riski, aynı enstrümanda açık işlem, kalite kapısı,
  maksimum aktif sinyal vb.) kullanıcıya bildirim gitmeden **sanal işlem** gibi izlenir —
  canlı sinyalle aynı simülasyon (15 dk ince yollar, TP1 kırılım kuralı, kısmi çıkışlar).
  Aynı enstrüman+yönde bir açık gölge; aynı enstrüman+yön+kurgu 12 saat içinde tekrar
  açılmaz; en fazla 12 açık, son 60 kapanış tutulur. Gerçek sinyal açılan enstrümandaki
  gölge sessizce düşer. Kapanan gölgelerin enstrüman istatistiği (n ≥ 5 ise) enstrüman
  eşik öğrenmesine katılır; panelde **Performans → Gölge takip** özeti görünür.
- **Geçmiş test tohumu**: ilk açılışta (canlı kapanış < 30 ve henüz tohumlanmadıysa)
  `state/backtest.json` içindeki `weights_train_end` / `thresholds_train_end` bir kez
  uygulanır — ağırlıklar [0.55, 1.7], genel eşik [60, 85], enstrüman eşikleri [60, 90]
  aralığına sıkıştırılır; öğrenme sıfırdan değil, geçmiş testin bitirdiği yerden başlar
  (`performance.json → seeded_from_backtest` ve öğrenme günlüğüne "geçmiş test tohumu" notu).
- **Günlük**: her güncelleme `performance.json → log` altına Türkçe özet düşer (dashboard'da
  "Öğrenme günlüğü").
- **Kayıp otopsisi (her STOP'ta)**: stop olan her sinyal için motor o anın verisini ve interneti
  araştırır, raporu `state/postmortems.json`'a yazar ve çıkardığı kuralı `state/learning.json`
  içindeki korumalarla canlı taramaya uygular (aşağıda "Kayıp otopsisi" bölümü).
- **Not**: istatistikler ancak sinyaller kapanmaya başladıkça anlamlanır; ilk günlerde
  "henüz kapanış yok" görmen normaldir. Öğrenme, gerçek sonuçlara göre kademeli çalışır.

---

## 9. Ayarlar

### `watchlist.json` — enstrümanlar (ekle/çıkar/değiştir)

Her satır bir enstrümandır:

| Alan | Anlamı |
|---|---|
| `id` | Kısa kod (XAUUSD, US100...) |
| `name_tr` | Görünen ad |
| `tv` | TradingView sembolü (grafikte açılır) |
| `yahoo` | Yahoo sembolü (ana veri) — vadeli/endeks/FX kodu |
| `td` | Twelve Data sembolü (opsiyonel anahtar varsa H1 yedeği) |
| `spot` | Baz düzeltmesi için spot sembolü (`XAU` / `XAG` → gold-api; yalnız TradingView dışı yedek kaynakta uygulanır) |
| `alt` | Yedek zinciri: `coinbase` (+ `symbol`), `frankfurter` (`base`/`quote`), `stooq` |
| `point_value` | 1 lotta 1.00 fiyat hareketinin USD karşılığı (broker'ına göre düzelt) |
| `decimals` | Fiyat ondalığı |
| `group` | `metal` / `index` / `fx` / `crypto` / `energy` / `dollar` (korelasyon ve rejim için) |
| `usd_inverse` | Dolar ters korelasyonu (altın, gümüş, EURUSD, GBPUSD, AUDUSD, kripto, petrol) |
| `news_ccy` | Haber penceresinde dikkate alınacak para birimleri |

Örnek ekleme: `{"id":"SILVER...", ...}` — mevcut satırı kopyala, alanları değiştir.
`point_value` / `decimals` broker'ının sözleşme büyüklüğüne göre ayarlanmalıdır (lot hesabı buna bağlı).

### `config.json` — motor ayarları

| Alan | Varsayılan | Anlamı |
|---|---|---|
| `account_size` | 10000 | Varsayılan hesap ($) — lot hesabı |
| `risk_percent` | 1.0 | İşlem başı risk (%) |
| `notify_min_grade` | "A" | Bildirim için en düşük not — **"A" = hem A+ hem A bildirilir** ("A+" yaparsan yalnızca A+) |
| `max_active_signals` | 6 | Aynı anda en fazla aktif sinyal |
| `max_portfolio_risk` | 3.0 | Açık sinyallerin toplam risk üst sınırı (%) — kalkan lotu buna göre küçültür |
| `analysis_only` | ["DXY"] | Yalnız analiz edilir (tarayıcı/bağlam), işlem sinyali açılmaz |
| `signal_valid_hours` | 12 | Bekleyen (girişi dolmamış) sinyalin geçerlilik süresi (saat); dolmuş pozisyon TP/SL'ye kadar açık |
| `loss_cooldown_hours` | 2 | Stopla −1R kaybedilen enstrüman + aynı yönde yeni sinyal bekleme süresi (saat; 0 = kapalı). Kazanan yön ve ters yön etkilenmez |
| `day_max_stops` | 2 | Aynı gün (TR) bir enstrüman bu kadar stopla −1R kaybederse o gün kapanana kadar o enstrümana yeni sinyal açılmaz (0 = kapalı) |
| `day_max_loss_usd` | 20 | Tek işlemde 0,01 lot kâğıt karşılığı bu kadar $ veya fazla kayıp olursa enstrüman o gün kilitlenir (0 = kapalı) |
| `breakout.min_score` | 55 | Kırılım Nöbetçisi "hazır" sayılmak için gereken sıkışma puanı (0–100; altındaysa yalnız izlenir) |
| `breakout.trigger_min` | 40 | Sıkışma kırılımının KIRILIM kurgusu sayılması için gereken en düşük sıkışma puanı |
| `ai.enabled` | true | Yerel yapay zekâ modeli (kazanma olasılığı) açık/kapalı |
| `ai.min_samples` | 40 | Modelin eğitilip "hazır" sayılması için gereken kapanmış işlem sayısı |
| `ai.retrain_every` | 5 | Kaç yeni kapanışta bir modelin yeniden eğitileceği |
| `ai.min_prob` | 0.35 | AI kazanma olasılığı bunun altındaysa yeni sinyal açılmaz (0 = kapalı) |
| `ai_coach.enabled` | false | Dil modeli notu (ücretli olabilir) — kapalıyken ücretsiz **yerel koç** yazar |
| `ai_coach.base_url` / `model` | https://api.openai.com/v1 · gpt-4o-mini | İsteğe bağlı dil modeli uç noktası ve modeli (yalnız `enabled: true` iken çağrılır) |
| `ai_coach.api_key` | boş | İsteğe bağlı anahtar — tercihen GitHub Actions secret `AI_API_KEY` kullan (dosyaya yazma) |
| `news_blackout_minutes` | 15 | Yüksek etkili haber çevresi (±dk) |
| `news_medium_minutes` | 5 | Orta etkili haber çevresi (±dk) |
| `news_pre_minutes` | 60 | Yüksek etkili haberden **önce** yeni sinyal açılmayan süre (dk) |
| `news_warn_hours` | 3 | "Yaklaşan haber" uyarısı (saat) |
| `tp1_r` | 0.2 | İlk kâr al (TP1) seviyesi, R cinsinden (0,2 = SL'nin 1/5'i; kısmi kâr + başabaş) |
| `cost_r` | 0.03 | **Yalnız geçmiş testte** `tp1_sweep` net sütunu için işlem başına maliyet (R) |
| `paper.enabled` | true | Kâğıt hesap simülasyonu açık/kapalı |
| `paper.account_size` | 5000 | Kâğıt hesap başlangıç bakiyesi ($) |
| `paper.lots` | 0.01 | Kâğıt işlemlerin sabit lotu |
| `paper.symbols` | ["XAUUSD"] | Kâğıt hesaba alınacak enstrümanlar |
| `paper.leverage` | 100 | Panelde gösterilen kaldıraç notu (1:100) |
| `paper.notify_signals` | false | Yeni sinyal açıldığında ayrıca "kâğıt sinyal" bildirimi gönder |
| `learning_rate` | 0.06 | Ağırlık öğrenme hızı |
| `min_score_a_plus` | 70 | A+ puan eşiği (geçmiş testle kalibre edildi; A = eşik−22, B = eşik−30) |
| `snapshots` | true | Sinyal anı grafiğini (PNG) üret (`state/snaps/`) |
| `snap_base` | raw.githubusercontent... | Görsel/bağlantı tabanı (repo adın değişirse güncelle) |
| `ntfy_topic` | `piyasa-radari-...` | Push konusu (ntfy uygulamasında buna abone ol) |
| `twelvedata_key` | boş | Opsiyonel **ücretsiz** Twelve Data anahtarı (Yahoo 429 yediğinde gerçek H1 yedeği) |
| `telegram_bot_token` / `telegram_chat_id` | boş | Opsiyonel Telegram |
| `quality.skip_setups` | ["BREAKOUT","PULLBACK","REVERSAL","OB"] | Bu kurgular yalnızca `skip_setups_except_grade` (A+) notuyla açılır — geçmiş test ve canlıda negatif çıkan kurgular (watch'ta görünmeye devam eder) |
| `quality.skip_setups_except_grade` | "A+" | Atlanan kurguların açılabileceği en düşük not |
| `quality.max_entry_atr` | 1.0 | Limit giriş fiyattan bu kadar ATR'dan uzaksa sinyal açılmaz (geç sinyal) |
| `quality.max_data_age_min` | 135 | 24 saat açık piyasada son kapanmış H1 mum bu kadar dakikadan eskiyse sinyal açılmaz |
| `quality.a_bar_by_instrument` | {"XAUUSD": 58} | Enstrümana özel A notu puan çubuğu (XAUUSD daha sık sinyal versin diye hafif gevşek) |

---

## 10. Tani ve sorun giderme

- `state/diagnostics.json`: son taramanın hataları, selftest sonuçları, enstrüman başına kaynak ve
  uyarılar, bildirim sonuçları.
- `engine/diagnose.py`: bu dosyayı okur; hata varsa iş akışını kırmızı yapar.
- `engine/selftest.py`: ağ olmadan motoru sentetik veriyle test eder (gösterge aralıkları, plan
  yönleri, TP sıralaması, simülasyon).
- Sık görülen durumlar:
  - **"ilk tarama bekleniyor"**: Actions → Run workflow ile başlat.
  - **"veri alınamadı"**: kaynak geçici olarak yanıt vermemiştir; sonraki taramada düzelir;
    diagnostics'te hangi kaynağın hata verdiği yazar.
  - **"A+ sinyal yok"**: piyasa koşulları A+ kriterlerini karşılamıyordur; tarayıcıda en yakın
    kurulumların eksikleri (`needs`) yazar.
  - **Grafik yüklenmedi**: TradingView script'i engellenmiş olabilir; sayfadaki "TradingView'da aç"
    bağlantısı yeni sekmede açar.
  - **Bildirim gelmiyor**: ntfy uygulamasında konu adının birebir aynı olduğundan emin ol; dashboard'daki
    "Bildirim testi" düğmesi Actions'taki **Piyasa Radari Test Bildirimi** sayfasını açar → Run workflow
    ile test bildirimi motorun sunucusundan gönderilir (tarayıcı ntfy.sh'ye yayın yapamaz).
  - **Yahoo 429 / kaynak yedeği**: `diagnostics → instruments → <sembol> → warnings` içinde
    "yahoo: HTTP 429" görürsen o taramada Yahoo geçici olarak limitlenmiştir; motor otomatik olarak
    Twelve Data (anahtar varsa) → Coinbase (kripto/PAXG) → Frankfurter/Stooq → günlük mod sırasıyla
    devam eder. Kalıcı çözüm için Twelve Data'dan ücretsiz anahtar alıp `twelvedata_key` alanına yaz.
  - **"Düşük çözünürlük" uyarısı**: H1 verisi yok, günlük barlarla analiz yapıldı; A+ verilmez.
  - **İş akışı "Motor selftest" adımında kırmızı**: `state/diagnostics.json → selftest` hangi testin
    düştüğünü söyler.

---

## 11. Dosya yapısı

```
config.json                  motor + dashboard ayarları
watchlist.json               enstrüman listesi (düzenlenebilir)
engine/
  util.py                    HTTP/JSON, kapanmış mum, sayı biçimi
  indicators.py              EMA, RSI, ATR, ADX, MACD, Stochastic, Bollinger, yüzdelik
  structure.py               swing'ler, BOS, S/R kümeleri, fibonacci, mum formasyonları, ayrışma
  orderflow.py               CVD, VWAP, hacim profili (POC/VAH/VAL), RVOL, absorpsiyon,
                             likidite süpürmesi, FVG, order block, prim/iskonto
  breakout.py                Kırılım Nöbetçisi: sıkışma (Bollinger/ATR/kutu) ölçümü + kırılım tetiği
  ai.py                      yerel yapay zekâ modeli: kapanan işlemlerden kazanma olasılığı (lojistik regresyon)
  ai_coach.py                AI koç: günlük özeti dil modeline yorumlatır (AI_API_KEY varsa; yoksa sessiz)
  snapshot.py                sinyal anı grafiği (PNG, sıfır bağımlılık)
  tvws.py                    TradingView grafik WebSocket: canlıya yakın H1/D1/15m mumları
  sources.py                 veri kaynakları + yedek zincir + spot baz düzeltmesi + 15 dk ince barlar
  newscal.py                 haber takvimi (TradingView, canlı + geçmiş test ortak, 14 günlük parçalar, state/news_calendar.json)
  paper.py                   kâğıt hesap (5000$ · 0.01 lot): sinyal olaylarını birebir işler, $ P&L, bildirim
  postmortem.py              kayıp otopsisi: o anın barları + haber takvimi + Google News +
                             TradingView Fikirleri (topluluk akışı), geniş SL ölçümü, kural
                             başlıkları, geniş SL ölçümü, sebepler ve öğrenme kuralı (guard)
  scoring.py                 faktörler (flow + liquidity dahil), A+/A kapıları, plan, iptal,
                             ters tepme, haber sonrası teyit, tavsiye
  state.py                   sinyal simülasyonu, performans, sonuç geçmişi, ağırlık/eşik öğrenimi
  shadow.py                  gölge takip: sinyale dönüşmeyen adayları sanal izler (öğrenmeye katkı)
  notify.py                  ntfy (eylem düğmeleri) + Telegram, sinyal/olay/hata raporu (Türkçe)
  report_view.py             gün sonu raporu çizimi (HTML + satır içi SVG, Markdown, PNG)
  daily_report.py            gün sonu raporu: topla → reports/<gün>/ yaz → mesaj gönder (dashboard'sız)
  main.py                    orkestrasyon (tek tarama) + portföy risk kalkanı + görsel + hata bildirimi
  verify.py                  grafik doğrulama (5 dk): açık sinyalleri baştan ölç/tazele, kapananı düzelt
  watch.py                   nöbetçi: ~5,5 saat ayakta kalıp her dakika main.py koşar (cron az tetikliyor)
  backtest.py                walk-forward geçmiş test (son ~2 yıl)
  compare_live.py            canlı dönem karşılaştırması: eski sonuçlar yerine mevcut sistem olsaydı
  selftest.py                ağsız kendi kendini test
  diagnose.py                tani raporu
.github/workflows/radar.yml     cron + nöbetçi döngü + tarama + durum commit + tani
.github/workflows/backtest.yml  geçmiş test (elle + haftada bir)
.github/workflows/gunluk_rapor.yml  gün sonu raporu (asıl: radar nöbetçisi 23:50 TR; yedek cron 00:30 TR) + mesaj + reports/ commit
web/
  index.html, app.css, app.js, config.js   dashboard (TradingView + ntfy SSE + sonuçlar + backtest)
state/
  signals.json               aktif sinyaller + tarayıcı + haber/rejim + portföy (dashboard kaynağı)
  performance.json           istatistik + R eğrisi + ağırlıklar + öğrenme günlüğü + sonuç geçmişi
  shadow.json                gölge takip: açık/kapanmış sanal adaylar (bildirim yok)
  postmortems.json           her stop için kayıp otopsisi (kanıt, başlıklar, geniş SL ölçümü, kural)
  learning.json              kayıplardan çıkan korumalar (süreli) + sebep sayaçları
  history.jsonl              kapanmış sinyaller (kalıcı geçmiş)
  diagnostics.json           son taramanın tanısı
  backtest.json              walk-forward geçmiş test sonucu
  ai_model.json              yerel yapay zekâ modeli (ağırlıklar, n, doğruluk)
  ai_coach.json              AI koç notu (dil modeli; anahtar varsa)
  breakout_alerts.json       günlük kırılım hazırlığı bildirimleri (tekrar göndermemek için)
  snaps/<sinyal>.png         sinyal anı grafiği (son 120 H1 mumu, giriş/SL/TP işaretli)
  snaps/<sinyal>-kontrol.png açık işlem grafiği (açılıştan itibaren, her taramada tazelenir)
  snaps/<sinyal>-sonuc.png   kapanmış işlem grafiği (açılış → kapanış penceresi)
reports/                       gün sonu raporları (dashboard'dan bağımsız)
  <YYYY-MM-DD>/rapor.html       sade rapor + grafikler (satır içi SVG)
  <YYYY-MM-DD>/rapor.md         sade yazı özeti
  <YYYY-MM-DD>/rapor.json       veri + gönderim kaydı
  <YYYY-MM-DD>/grafik-gunluk.png son 14 gün kâr/zarar (PNG)
  <YYYY-MM-DD>/grafik-hesap.png son 30 gün hesap bakiyesi (PNG)
  index.html                    tüm günlerin arşivi (en yeni üstte)
  list.json                     dashboard "Günlük Raporlar" listesi (gün/başlık/kâr-zarar/renk)
index.html                   kök yönlendirme → web/index.html
```

---

## 12. Order flow (büyük oyuncu izi), A bildirimleri, risk kalkanı, haber teyidi, görsel ve geçmiş test

### Order flow — büyük oyuncuların izini sürmek

Gerçek emir defteri (L2) ve footprint verisi ücretsiz/anahtarsız gelmediği için tüm ölçümler
tamamlanmış H1/H4 mumlarının OHLCV'sinden türetilir (`engine/orderflow.py`) ve puanlamaya iki yeni
faktör olarak girer:

- **CVD (kümülatif hacim deltası)**: bar delta proxy'si = hacim × (2×kapanış konumu − 1).
  CVD eğimi işlem yönündeyse alıcı/satıcı kontrolü senin tarafında; CVD fiyatla ayrışırsa
  (fiyat daha düşük dip ↔ CVD daha yüksek dip) birikim (akümülasyon), tersi dağıtım okunur.
- **RVOL**: son kapanmış barın hacmi, önceki 20 barın ortalamasına göre → yönlü kapanışla birlikte
  kurumsal hacim teyidi.
- **Absorpsiyon**: RVOL ≥ 1.8 + dar gövde + yönlü fitil reddi → büyük oyuncunun seviyeyi emdiği yer.
- **VWAP (oturum)**: UTC gününe göre sıfırlanır; fiyatın kontrol tarafı ve VWAP'a yakınlık giriş
  bölgesini belirler.
- **Hacim profili**: POC (kontrol noktası), VAH / VAL (değer alanı %70) — gerçek "kurumsal" seviyeler;
  giriş bölgesi ve TP adayları olarak plana girer, watch satırlarında destek/direnç olarak görünür.
- **Likidite süpürmesi (stop avı)**: fitille swing seviyesini kırıp geri kapanma (son 24 saat).
- **FVG (dengesizlik)** ve **Order block** (displacement öncesi ters mum) bölgeleri; tazelik ve
  fiyata uzaklığı puanlanır; kurgu tipi **SWEEP** / **OB** olarak seçilebilir.
- **Prim / iskonto**: işlem aralığının (120 bar) 50% equilibrium'u; long iskontoda, short primde ek
  puan alır.

**Dürüstlük:** FX paritelerinde Yahoo hacmi 0'dır → o enstrümanlarda "aralık ağırlıklı proxy"
kullanılır ve faktör en fazla 6/12 sayılır; watch satırındaki uyarı bunu söyler. Altın, gümüş, endeks,
petrol (vadeli) ve kriptoda hacim gerçek olduğu için tam puanlanır.

### A ve A+ bildirimleri

`config.json → notify_min_grade` artık **"A"**: A+ kadar **A** sinyaller de bildirim gönderir
(A+ yüksek öncelik + acil etiketi; A normal öncelik + zil). B/C yalnızca tarayıcıda görünür.
A sinyalin kapıları: puan ≥ eşik − 10, D1 **veya** H4 uyumu, R:R ≥ 1.8, haber penceresi yok,
haber sonrası teyit tamam (D1'in tersine H4 dönüşü de A olur). B çubuğu eşik − 16. (M15/M30
puanları eklendikten sonra skor dağılımı yukarı kaydı; eski `eşik − 22` çok düşüktü — backtest
bantları: 50–59 negatif, 65+ pozitif → A çubuğu yükseltildi.) Enstrümana özel A çubuğu
`quality.a_bar_by_instrument` ile ayarlanabilir (şu an XAUUSD 58: altın son günlerde 53–61
bandında kalıp hiç sinyal üretmiyordu; diğer enstrümanlarda çubuk değişmedi). Öğrenme artık
**her enstrümanın kendi beklentisine göre 10 işlemde bir** eşiğini uyarlar (eskiden 20 işlem).
Canlı ve geçmiş testte negatif çıkan **REVERSAL ve OB** de `quality.skip_setups` listesine
eklendi: bu kurgular artık yalnızca A+ ile açılır (BREAKOUT ve PULLBACK gibi; watch'ta
görünmeye devam eder). Gerekçe: canlıda REVERSAL 5 işlem −0,59R, OB 4 işlem −0,18R; geçmiş
testte de ikisi negatif, SWEEP ise tek tutarlı pozitif kurgu.

### Geç kalmış sinyal kapısı (tazelik) ve simülasyon başlangıcı

Sinyal, karar verildiği anda hâlâ geçerli mi diye bakılır (`engine/main.py → fresh_filter`):

- **Fiyat TP1'i zaten geçmişse** sinyal açılmaz (long'da fiyat ≥ TP1, short'ta fiyat ≤ TP1) —
  "kaçırılmış" olarak doğacak sinyal hiç gönderilmez. **Limit girişte** bu, "limit giriş
  dolmadan TP1 görüldü" demektir: motor böyle bir sinyali ilk barda `MISSED` sayar (giriş
  dolmadan TP1'e giden kurgu) — tanı dosyasında "geç kalmış: limit giriş dolmadan TP1 görüldü"
  yazar.
- **Limit giriş fiyattan çok uzaksa** (`config.quality.max_entry_atr`, varsayılan 1.0 ATR) sinyal
  açılmaz: giriş için 1 ATR'den büyük geri çekilme beklemek "geç sinyal" olur.
- **Veri bayatsa** (24 saat açık piyasada son kapanmış H1 mum `quality.max_data_age_min`,
  varsayılan 135 dk'dan eskiyse) sinyal açılmaz.
- **Geçmiş test de aynı kapıyı uygular**: `engine/backtest.py` `fresh_filter`'ı karar anındaki
  fiyatla çağırır; elenen sinyaller `fresh_skips` (tp1 / atr / stale) sayaçlarında toplanır —
  canlı ile backtest aynı kuralı uygular.
- **Simülasyon oluşturulduğu andan başlar**: yeni sinyalin `last_bar_t` değeri `created_at`'tır;
  sinyalden önce kapanmış bir barın fitiliyle geçmişe dönük dolum/TP yazılmaz. TradingView anlık
  fiyatından eklenen sanal bar yalnız o anı temsil eder ve sonra sayaç geri alınır; böylece saat
  kapanınca o saatin gerçek barı (kendi fitiliyle) bir kez işlenir.
- Kripto enstrümanları (BTCUSD, ETHUSD) sistemden kaldırıldı; DXY yalnız analiz edilir
  (`config.analysis_only`). Binance kaynağı kodda destek olarak durur.

### Portföy risk kalkanı

`config.json → max_portfolio_risk` (varsayılan %3). Yeni sinyal açılmadan önce açık sinyallerin
`risk_pct` toplamı hesaplanır:

- kalan risk < işlem riskinin %25'i → sinyal açılmaz, tarayıcıda not düşülür ("portföy risk limiti dolu — izleme"),
- kalan risk işlem riskinden az → lot otomatik küçültülür (risk_usd de düşer), kartta ve tavsiyede yazar,
- sinyal kartında "Toplam açık risk: %x / limit %y" satırı, `signals.json → portfolio` içinde özet.

### TP1 kuralı (tüm enstrümanlar)

TP1'e ulaşıldığında iki yol vardır (motor 15 dk barlarıyla bunu kendisi uygular, `state.py`):

- **Hedef tuttu** (mum TP1'in doğru tarafında kapandı): kısmi kâr alınır (%30), **SL girişe
  çekilir**, kalan pozisyon TP2/TP3'e beklenir (`status=TP1`, `tp1_exit="wait"`). Bildirim:
  "🎯 Hedef TP1 oldu — SL'yi girişe çekin, beklemeye devam edin." Panelde durum "Hedef TP1 oldu —
  SL girişte, beklemeye devam", SL hücresinde "güncel: [giriş] · başabaş" görünür.
- **Kırılım riski** (fitil TP1'e değdi ama mum TP1'in gerisinde kapandı — reddedilme): tüm
  pozisyon TP1'den kapatılır (`status=FULL`, `tp1_exit="close"`). Bildirim: "🎯 TP1 geldi —
  işlemi kapatın · ... · Kırılım riski var: TP1 geldi, işlemi kapatın." Panelde "TP1 geldi —
  işlem kapatıldı".

TP1'de pozisyon kısmen açık kaldığı için aynı enstrümanda hemen yeni sinyal açılmaz (açık işlem
kuralı); kırılım kapanışından sonra ise yeni sinyal ancak kurulum yeniden kalite kapılarını
geçerse gelir. **Stopla −1R kaybedilen enstrüman + yönde** ise `loss_cooldown_hours` (varsayılan
2 saat) boyunca yeni sinyal açılmaz: aynı yöne hemen "intikam girişi" olmasın diye; kazanan yön,
ters yön ve diğer enstrümanlar serbesttir (genel bir cooldown değildir). Ayrıca **günlük
enstrüman kilidi** vardır: aynı gün (TR) bir enstrüman `day_max_stops` (varsayılan 2) kez stop
olursa ya da tek işlemde `day_max_loss_usd` (varsayılan 20$, 0,01 lot kâğıt karşılığı — rapordaki
dolar) veya fazla kaybettirirse o gün kapanana kadar (TR 00:00 / 21:00 UTC) o enstrümana yeni
sinyal açılmaz; kilit gün sonunda kendiliğinden kalkar. Kâğıt hesapta da TP1 %30 kâr yazar, SL
girişe çekilir; kırılım kapanışında %100 TP1'den kapanır; canlıdaki bu kurallar geçmiş testte
ve `live_compare` replay'inde de aynen uygulanır.

### Yapay zekâ: yerel öğrenme modeli + AI koç

İki katman vardır; ikisi de isteğe bağlı kapatılabilir.

1. **Yerel model (`engine/ai.py`, anahtar gerektirmez):** kapanan her sinyalden (faktör
   puanları, skor, not, kurgu, yön, R:R → sonuç) küçük bir lojistik regresyon öğrenir;
   `ai.retrain_every` (5) yeni kapanışta bir geçmişin tamamından yeniden eğitilir ve
   doğruluğu zaman sıralı son %30 ile ölçülür (`state/ai_model.json`). Her aday sinyal
   için kazanma olasılığı (`ai_prob`) hesaplanır: kartta ve bildirimde "AI olasılık %X"
   yazar; `ai.min_prob` (0.35) altındaki aday sinyal açılmaz. Model kendini sürekli
   besler: yeni kapanış → yeniden eğitim → daha isabetli olasılık.
2. **AI koç (`engine/ai_coach.py`) — varsayılan: ücretsiz yerel koç:** performans, kurgu/
   enstrüman kırılımı, gölge takip, geçmiş test ve yerel model doğruluğundan sade Türkçe
   4–7 maddelik not üretir; internet/API/anahtar gerektirmez (günde bir kez tazelenir,
   panelde **Performans → Yapay zekâ**). **İsteğe bağlı dil modeli** (`ai_coach.enabled:
   true` + `AI_API_KEY` GitHub secret'ı): OpenAI uyumlu bir uç noktaya özet gönderip
   notu yazdırır; ücret doğurabilecek tek parça budur ve **varsayılan kapalıdır**; hata
   olursa yerel nota düşer. Sistemin geri kalanı ücretsizdir: GitHub Actions (public
   depo, sınırsız), veri (TradingView/Yahoo), haber takvimi, ntfy, Telegram, paneller,
   backtest, gölge takip, yerel AI modeli ve Kırılım Nöbetçisi hep ücretsiz çalışır.
   Yatırım tavsiyesi değildir.

### Kırılım Nöbetçisi (ani kırılımları önceden fark etme)

`engine/breakout.py`: her taramada her enstrüman için **sıkışma** ölçülür (0–100 puan):
Bollinger bant genişliği dip seviyede mi, ATR daralıyor mu, son 12 mum dar bir "kutu"da mı,
fiyat kritik seviyeye (kutu kenarı, önceki gün ucu, yuvarlak seviye, destek/direnç) yakın mı;
ek iz olarak hacim kuruması ve CVD birikimi/dağılımı. Yön eğilimi D1/H4 uyumundan gelir.

- **Hazırlık (işlem değil):** sıkışma puanı `breakout.min_score` (55) üstündeyse enstrüman
  `signals.json → breakouts` listesine düşer ve dashboard'da **Tarayıcı → Kırılım Nöbetçisi**
  panelinde görünür: kutu (destek–direnç), tetik seviyesi ve ölçülmüş hareket hedefi yazar.
  Aynı enstrüman+yön için günde bir kez "⏳ Kırılım hazırlığı" bildirimi gider
  (`state/breakout_alerts.json`).
- **Tetik (KIRILIM kurgusu):** son kapanmış H1 mumu kutuyu gövdesiyle (≥ 0,5 ATR) ve hacimle
  (RVOL ≥ 1,2) aşarsa ve sıkışma puanı `breakout.trigger_min` (40) üstündeyse plan kurgusu
  **KIRILIM** ("Sıkışma kırılımı (hacimli çıkış)") olur. Bu kurgu `skip_setups` filtresine
  takılmaz (BREAKOUT/PULLBACK/REVERSAL/OB yalnızca A+ ile açılırken sıkışma kırılımı normal
  A notuyla açılabilir); not/kapı kuralları (D1/H4 uyumu, R:R, haber) aynen işler.
- **Sınır:** hazırlık bildirimi yatırım tavsiyesi değildir; kırılım teyit edilmeden sinyal
  açılmaz. Sıkışma her zaman patlamaz — bazen yatay devam eder, bu yüzden puan bir olasılıktır.

### Haber penceresi ve haber sonrası teyit

- Yüksek etkili haber ±15 dk, **orta etkili haber ±5 dk** penceresinde yeni sinyal açılmaz.
- Yüksek etkili haberden sonra en az **5 dk** beklenir; ardından **haber anından sonra kapanmış son H1
  mumunun yönü** işlem yönüyle aynı olana kadar sinyal "**haber sonrası teyit bekliyor**" durumunda
  kalır (tarayıcıda "teyit bekliyor" rozeti, A+/A kapısı olarak "Haber sonrası H1 teyidi").
- Dashboard'da "SONRAKİ haber" sayacı ve haber listesi.

### Sinyal ve kontrol grafiği (PNG)

| A/A+ sinyal açılınca `engine/snapshot.py` son 120 H1 mumunu çizer (sıfır bağımlılık, kendi PNG
yazıcısı): giriş beyaz çizgi + ▲, SL kırmızı kesik çizgi + ✕, TP1/2/3 yeşil kesik çizgi + 1/2/3 nokta,
altta hacim çubukları. Görsel `state/snaps/<id>.png` olarak repoya eklenir; bildirimde
"Grafiği gör" eylem düğmesi ve bağlantı bulunur.

- **Kontrol grafiği** (`<id>-kontrol.png`, `control_snap_url`): açık işlem için her taramada
  tazelenir ve **yalnız işlemin açılışından itibaren** çizilir (`since=filled_at/created_at`; en az
  12 mum kalacak şekilde öncesinden bağlam eklenir). Açılış anı gri kesik dikey çizgiyle (┆)
  işaretlenir. Sinyalden önceki fitiller SL çizgisini kesip yanlış "stop oldu" izlenimi vermez.
- **Sonuç grafiği** (`<id>-sonuc.png`): kapanmış işlemde açılış → kapanış penceresi çizilir
  (`since=created_at`, `until=closed_at`).
- **Güncel stop** (`cur_sl`): motor açık pozisyonun güncel stopunu (başabaş / kısmi kâr kilidi /
  trailing) sinyalde tutar; kartta SL hücresinde plan SL'sinden farklıysa "güncel: … · başabaş"
  olarak yazar (kontrol grafiği ve R-merdiveni plan SL'sini gösterir).

### Geçmiş test (walk-forward backtest)

`engine/backtest.py` + `.github/workflows/backtest.yml`: son ~2 yılın 1h + 1d gerçek verisiyle motor
**2 saatlik adımlarla** baştan sona tekrar oynatılır (eskiden günlük adımdı = günde 1 karar; canlı her
dakika taradığı için 2 yılda yalnız ~46 sinyal kalıyor, eğitim/doğrulama kartları 2-3 işleme düşüp
gürültü oluyordu; 2 saatlik adım + aynı enstrümanda açık sinyal varken analiz atlama örneklemi
büyütür ve canlıya yaklaştırır). Sinyaller canlıdaki gibi (giriş/SL/TP1-3/iptal, kısmi
çıkışlar) simüle edilir; **girişi dolmuş sinyal süre dolunca kapanmaz** — TP veya stop olana kadar
sonraki barlarla (veri sonuna kadar) izlenir (`sim_full`); yalnızca dolmamış limit sinyal `expires_at`ta
EXPIRED olur ve istatistiğe girmez. İlk **%70 eğitim** (ağırlık/eşik öğrenir), son **%30 test**
(kurallar dondurulmuş). Sonuç `state/backtest.json` içine yazılır ve dashboard'daki **Geçmiş Test**
bölümünde eğitim/test kartları, enstrümana göre R tablosu ve notlar olarak görünür. Kartlarda ana
sayı **toplam R**'dir (sistem kalitesi); 0,01 lot sabit $ sonucu yanında yazar — $ altın/gümüş gibi
puan değeri büyük enstrümanlardan güçlü etkilenir. 20 işlemden az kartlarda "az örnek" ibaresi görünür.
Elle başlatma:
Actions → **Piyasa Radari Backtest** → Run workflow (haftada bir Pazar 05:20 UTC de çalışır).

**Canlı dönem karşılaştırması (`live_compare`)**: geçmiş test her koşuda ayrıca canlı botun ilk
sinyalinden bugüne kadarki günleri **mevcut kurallarla** (güncel `config.json`: yapısal giriş/SL,
TP1 kırılım kuralı, `skip_setups`, `analysis_only`, haber kapıları, portföy risk kalkanı) saatlik
adımlarla yeniden oynatır (`engine/compare_live.py`) ve sonucu `state/backtest.json →
live_compare` altına yazar: eski gerçek sonuç (`state/performance.json` eşit ağırlıklı R ve
`state/paper.json` 0,01 lot kâğıt hesap) ile yeni replay'in karşılaştırması (n, kazanma, ort R,
net/brüt $, enstrüman ve kurgu kırılımı, atlanan sinyaller). Amaç: "o günlerde eski sistem yerine
şu anki kurallar olsaydı ne kazanırdık?" sorusunu gerçek fiyat geçmişiyle yanıtlamak.

Yaklaşıklıklar (sonuç dosyasındaki `notes` içinde de yazar): spread/komisyon/kayma yok (yalnız
`tp1_sweep` içindeki `win_rate_net`/`avg_r_net` sütunları `cost_r` = 0,03R maliyet düşer); **haber
takvimi vardır** — TradingView ekonomik takvimi (`engine/newscal.py`, 14 günlük parçalar hâlinde
`state/news_calendar.json` önbelleği; yüksek/orta etkili olaylar, yüksek = importance 1, orta = 0).
Forex Factory'nin geçmiş sayfaları GitHub (Azure) IP'lerine 403/429 verdiği için hem geçmiş test hem
canlı motor bu takvimi birincil kullanır (Forex Factory haftalık JSON'u yedek). VIX ve ABD 10Y geçmişi
yok (DXY geçmişi dahil); sinyal başına risk %1 sabit; adımlar 2 saat (canlıda 10 dakikada bir).

### Hata düzeltme döngüsü — geçmiş testte ne bulundu, ne düzeltildi

**1. çalıştırma** (eşik 85, eski ölçek): 2 yılda yalnız 1 sinyal → eşik 70'e çekildi.

**2. çalıştırma** (eşik 70; 6.722 adım, 552 sinyal): eğitim 265 sinyal — kazanma %52,1, ort +0,06R,
PF 1,18; test 287 sinyal — kazanma %53,7, ort +0,09R, PF 1,30, maxDD −12,1R. Sistem spread'siz
pozitif beklentiyle çalışıyor ama zayıf.

Hatanın kaynağı (kırılımlar):
- **Kurgu**: PULLBACK n=67 → %47,8, ort −0,04R (PF 0,89); BREAKOUT n=80 → %45,0, −0,01R (PF 0,97);
  MOMENTUM n=83 → %56,6, +0,21R (PF 1,66); REVERSAL n=28 → %60,7, +0,18R; OB n=29 → %58,6, +0,13R;
  SWEEP n=265 → %54,0, +0,08R. → **kaybeden iki kurgu: PULLBACK ve BREAKOUT**.
- **Not**: A+ (tüm kapılar) %51,9 / +0,02R — A'dan (%53,3 / +0,10R) **kötü**.
- **Eşik uyarlaması** 12/8 örnekle her kapanışta çalıştığı için eşik 70→60'a düşmüş, enstrüman
  eşikleri 61–72'ye dağılmış (gürültülü).
- **Enstrüman**: US30 n=27 → %37, −0,07R; US500 n=24 → %45,8, −0,05R; GBPUSD n=45 → %48,9, −0,05R
  negatif; en iyiler USDJPY +0,19R (PF 2,04), EURUSD +0,17R, BTCUSD +0,15R, XAGUSD +0,14R.

Düzeltmeler (2. → 3. çalıştırma):
1. `config.quality.skip_setups`: **BREAKOUT ve PULLBACK artık yalnızca A+ ile açılıyor** (watch'da
   görünmeye devam eder).
2. Eşik uyarlaması seyreltildi: genel eşik 25 kapanışta bir, enstrüman eşiği 20 kapanışta bir ve ±1
   (aralık 62–85 / 62–90) → eşik artık gürültüyle çökmez.
3. Backtest'e **hata teşhisi** eklendi (`state/backtest.json → diag`): faktör başına kazanan/kaybeden
   ortalaması (`factors`), MFE/MAE (`mfe_mae`), skor bantları (`bands`), kaybeden sinyaller
   (`losers` — faktör puanlarıyla) ve elenen kurgu sayısı (`filtered`).

**3. çalıştırma** (filtre açık, eşik 70; 475 sinyal açıldı, 300'ü sayıldı): eğitim 140 sinyal — kazanma
%50,0, ort +0,01R, PF 1,04, maxDD −6,8R; test 160 sinyal — kazanma %50,0, ort +0,05R, PF 1,14,
maxDD −16,1R. **Kurgu filtresi tek başına sonucu iyileştirmedi, test tarafı 2. çalıştırmadan kötüleşti.**
Teşhisin gösterdikleri:
- **Puan, kapılardan sonra çok az ayırt edici**: bantlar 55 → %50,6 / +0,05R; 60 → %50,0 / +0,02R;
  65 → %48,5 / +0,03R; 70 → %56,2 / +0,19R (n=16). Skor yükseldikçe kazanma oranı tekdüze artmıyor.
- **A+ artık nadir ve iyi**: n=11 → %54,5 / +0,15R (PF 1,65); A n=289 → %49,8 / +0,03R. 2. çalıştırmada
  A+ kötüydü çünkü eşik 60'a düşünce "her kapıyı geçen ortalama kurulum" olmuştu — sıkı eşik doğru.
- **Sorunlu faktörler** (kazanan–kaybeden ortalaması farkı): trend +0,42, structure +0,71, momentum
  +0,19, volatility +0,34 iyi; **level −0,36, flow −0,41, liquidity −0,27, regime −0,12** negatif —
  flow/liquidity/level puanı yüksek olan sinyal daha çok kaybediyor.
- **Zaman aşımı**: 300 sinyalin 179'u EXPIRED, 114'ü SL, yalnız 7'si TP3. Kaybedenlerin en iyi anı
  ortalama yalnız +0,21R (kazananlarda +1,09R) → sinyaller geç kalıyor / yön doğru ama hedefe
  ulaşmadan sönüyor; SL çok dar değil.
- **Kurgu filtresi küçük örnekli**: filtreden sonra BREAKOUT n=4, PULLBACK n=1, REVERSAL n=10 (%30,
  −0,33R) → REVERSAL da güvenilmez; MOMENTUM n=47 → −0,10R (2. çalıştırmadaki +0,21R ile çelişiyor).

Düzeltmeler (3. → 4. çalıştırma):
4. Faktör ağırlıkları veriye göre ayarlandı (`DEFAULT_WEIGHTS`): structure 1,10 · volatility 1,10 ·
   trend 1,05 · momentum 1,05 · level 0,80 · liquidity 0,80 · flow 0,75 · regime 0,90 (diğerleri 1,0).
   Öğrenme bu ağırlıklardan başlar; `flow`/`liquidity`/`level` puanı artık toplamı daha az şişirir
   (seviyeler plan/teyit için kullanılmaya devam eder).
5. A/B barları geri çekildi: **A = eşik−22 (48), B = eşik−30 (40)** → A sınıfı yine bol sinyal alır,
   A+ yalnızca tüm kapılar + eşik üstü olarak seçici kalır.
6. **4. çalıştırma** (ağırlıklar + A = eşik−22; 748 sinyal sayıldı, 380 kurgu elendi): eğitim 371 —
   kazanma %53,4, ort +0,09R, PF 1,27, maxDD −11,8R; test 377 — kazanma %52,3, ort +0,094R, PF 1,28,
   maxDD −17,5R. **Beklenti 2. çalıştırmayla aynı seviyeye döndü (test ort +0,094R en yüksek), eğitim
   tarafı iyileşti; ama kazanma oranı 2. çalıştırmanın %53,7'sinin altında kaldı ve test çekilmesi
   büyük.** Teşhis:
   - **A+ artık gerçekten seçici ve işe yarıyor**: n=18 → %61,1 / +0,28R (PF 2,19, maxDD −1R);
     A n=730 → %52,6 / +0,09R (PF 1,26). 3. çalıştırmanın bulgusu doğrulandı.
   - **Faktör farkları küçüldü** (ağırlık düzeltmesi sonrası): structure +0,40, trend +0,19,
     volatility +0,17, session +0,15, rr +0,09, liquidity +0,05, momentum +0,05; **negative kalanlar**:
     candle −0,40, flow −0,16, level −0,14, regime −0,11, div −0,04. Hiçbir faktör artık güçlü ayırt
     edici değil → skor bantları da tekdüze değil (45→%57/+0,17R, 50→%51/+0,06R, 55→%56/+0,15R,
     60→%47/−0,03R, 65→%53/+0,11R, 70→%64/+0,25R). **Skor eşiğiyle oynamak gürültüyle oynamak.**
   - **Asıl kayıp kaynağı**: 748 sinyalin 404'ü EXPIRED, 323'ü SL, yalnız 21'i TP3. Kaybedenlerin en
     iyi anı (MFE) ortalama **+0,21R** — yani fiyat kaybeden işlemlerde neredeyse hiç kâra geçmiyor;
     TP1 (1R) neredeyse hiç görülmeden SL geliyor. Kazananlarda MAE −0,27R → SL dar değil, **TP1 uzak**.
   - Kurgu kırılımı (n küçük): REVERSAL n=79 → %57 / +0,24R (PF 1,76); MOMENTUM n=163 → %51,5 /
     +0,08R; OB n=65 → %57 / +0,09R; SWEEP n=434 → %51,6 / +0,06R; BREAKOUT n=6, PULLBACK n=1.
7. **Çıkış geometrisi düzeltildi (5. çalıştırma)**: TP1 artık **0,8R** (`plan_for`), TP2/TP3 aynı.
   TP1 %30 kısmi kâr + SL başabaşa çekilir (mevcut kural), yani 0,8R'ye değen işlem artık kâğıt
   üstünde +0,24R ile kapanır ve kalan %70 başabaş stopla bedava koşar.

   **5. çalıştırma sonucu** (732 sinyal): eğitim 371 — kazanma %55,4 (önce %53,4), ort +0,085R,
   PF 1,26, maxDD −10,8R; test 377 — **kazanma %57,2 (önce %52,3), ort +0,110R (önce +0,094R),
   PF 1,37 (önce 1,28), maxDD −12,2R (önce −17,5R)**. Eğitimde de kazanma oranı yükseldi → etki
   gerçek, test gürültüsü değil. A+ n=20 → %70 / +0,35R (PF 2,64); A n=712 → %55,9 / +0,09R.
   Durum kırılımı (yeni `diag.by_status`): EXPIRED 369 (245'i kârlı, ort +0,46R), SL 343 (147'si
   TP1 sonrası başabaş, ort −0,41R), TP3 20 (ort +2,06R). `diag.sl_stage`: SL'lerin 196'sı hiç TP1
   görmeden, 128'i TP1 sonrası başabaşta, 19'u TP2 sonrası.
8. **Durum**: hedef (test kazanma oranı %55+, ort R ≥ +0,10R) **tutuldu**; skor eşiği/ağırlıklara
   dokunulmadı (bantlar hâlâ gürültülü: 60 → %46, −0,04R).

**6. çalıştırma** (haber takvimi açık + TP1 taraması, 665 sinyal, 10.002 haber olayı / 1.119
yüksek etkili): haber kapıları 35 sinyali bekletti (`news_skips`: blackout 28, confirm_wait 7).
TP1 taraması (aynı sinyaller, yalnız TP1 çarpanı değişir; parantez içi `cost_r` = 0,03R
düşülmüş net kazanma oranı):

| TP1 | Eğitim kazanma / ort R / PF | Test kazanma / ort R / PF |
|-----|------------------------------|----------------------------|
| 0,20R | %80,8 / +0,073 / 1,44 (net %20) | %80,4 / +0,080 / 1,49 (net %20) |
| 0,25R | %76,3 / +0,061 / 1,30 (net %23) | %78,4 / +0,099 / 1,55 (net %21) |
| 0,30R | %73,7 / +0,061 / 1,27 (net %73) | %76,3 / +0,110 / 1,59 (net %76) |
| 0,50R | %62,7 / +0,072 / 1,25 | %66,8 / +0,107 / 1,41 |
| 0,80R | %54,8 / +0,062 / 1,18 | %59,1 / +0,122 / 1,39 |
| 1,00R | %52,6 / +0,079 / 1,22 | %55,6 / +0,124 / 1,37 |

9. **TP1 = 0,2R seçildi** (`config.tp1_r`). Son koşu: **eğitim 320 sinyal — kazanma %80,9,
ort +0,079R, PF 1,49, maxDD −5,6R; test 347 sinyal — kazanma %80,7, ort +0,067R, PF 1,41,
maxDD −6,0R** (A n=584 → PF 1,55; A+ n=83). Yani hedef (%80+) tutuldu, ama iki uyarıyla:
   - **Kazanma oranı geometriyle yükseliyor, beklenti aynı kalıyor**: 0,2R'de ortalama R +0,067–0,079
     (0,8R'de +0,062–0,122) — kâr faktörü 1,41–1,49 (0,8R'de 1,18–1,39). Yani kazanma oranı
     yükselirken işlem başına kazanç küçülüyor; TP1 = 0,2R'de kısmi kâr 0,3×0,2 = 0,06R.
   - **Maliyet duyarlılığı**: `cost_r` = 0,03R düşülünce TP1 = 0,2R'nin +0,06R'lik "başabaş stop"
     kazançları +0,03R'ye iner ve `r > 0,05` barajına göre "kazanma" sayılmaz (net kazanma %20
     görünür; ortalama R net +0,049/+0,037 hâlâ pozitif). 0,3R'de aynı maliyetle net kazanma
     %73–76 kalır — gerçek spread'de daha dayanıklı. Gerçek spread/komisyon enstrümana göre
     0,02–0,15R arasındadır; bu yüzden kazanma oranı hedefini maliyetsiz (brüt) ölçmek yanıltıcıdır.
10. **Not**: haber filtresi tek başına kazanma oranını yükseltmedi (aynı TP1'de haberli koşu
    %59,1'e karşı habersiz %60,8 test; fark gürültü düzeyinde) — asıl etki TP1 geometrisinden geldi;
    haber verisi artık geçmiş testte var ve `news_skips` ile raporlanıyor.
11. **Canlı eşik hatası düzeltildi**: `state/performance.json` ilk sürümden kalma **eşik 85** ve
    eksik ağırlık listesiyle (flow/liquidity yok) duruyordu; bu yüzden canlı motor A+ için skor ≥85
    istiyor, neredeyse hiç sinyal üretmiyordu (geçmiş test eşiği 70'te kalibre edilmişti). Artık hiç
    kapanış yoksa (`stats.n = 0`, `log` boş) motor ağırlık ve eşiği config.json +
    `DEFAULT_WEIGHTS`'tan alır (eşik 70), böylece canlı skorlama geçmiş testle aynı olur.
12. **Dürüst $ ölçümü**: tüm sonuçlar artık **NET** — işlem başına grup maliyeti (spread+komisyon:
    metal 0,03R · index 0,02R · fx 0,08R · crypto 0,05R · energy 0,04R · dollar 0,03R, `config.costs`)
    düşülür ve $ değerleri **0,01 lot** sabit hesaplanır (`risk_usd_fixed`; USDJPY JPY→USD çevrilir).
    Bölme **%50 eğitim / %20 doğrulama / %30 test**; çıkış politikası (TP1 0,2–1,0R, trailing, sabit
    $ hedef) yalnız doğrulama sonuçlarına göre seçilir (`policy_best_val`), test hiç dokunulmadan
    raporlanır — pencere sonrası karar yok (hindsight yok). **Bulgu**: XAUUSD'de 0,01 lotla 1R ≈ 35–70 $
    (SL ≈ 1 ATR H1) → işlem başına 5–20 $ ortalama için net 0,1–0,4R ortalama gerekir. TP1 0,2–0,3R
    politikaları kazanma oranını %80'e çıkarır ama K/Z 0,17–0,22 olur (kazanç ~5 $, kayıp ~35–45 $) →
    "kaybettiğinden fazla kazan" kuralını sağlamaz; TP1 1R'de K/Z 1,06–1,08, PF ~1,1, ort +0,5 $/işlem
    kalır. XAUUSD doğrulama örneklemi küçük (n ≈ 16–18) — sonuç gürültülü, tek politika seçilemedi.
13. **Geri alma (TP1 1,0R + 48 saat denemesi kötüydü)**: o koşuda eğitim −13,7R / %47, test
    +30,8R / %56 çıktı (eskiden %74–79). Sebep: TP1 1,0R kazanma oranını düşürdü, 48 saat geçerlilik
    sinyalleri uzatıp sonucu bozdu, maliyet tahminleri gerçekçiden ağırdı (altın spread'i SL'ye göre
    ~0,01R, 0,03R değil). Düzeltme: **TP1 0,2R · TP2 2R · TP3 3,2R · geçerlilik 12 saat**; maliyetler
    gerçekçi (metal 0,015 · index 0,01 · fx 0,04 · crypto 0,02 · energy 0,02 · dollar 0,02); kazanma/kayıp
    **NET sonuca göre** (maliyet sonrası pozitif = kazanç). Panelde "sürüm 8" yazmalı — eski sayfa
    (sürüm 6/7) önbellekten gelirse başlıklar eski ("ilk %70") görünür; `?v=8` ile aç.

### Kâğıt hesap (5000$ · 0.01 lot simülasyonu)

`engine/paper.py` + `state/paper.json`: motorun sinyalleri **kâğıt hesaba** dönüşür — `config.paper`
ile açılır (`enabled: true`, `account_size: 5000`, `lots: 0.01`, `symbols: ["XAUUSD"]`,
`leverage: 100`).

- **Olaylar birebir canlı sinyalden gelir**: kâğıt hesap kendi başına mum okumaz; sinyalin
  `state/signals.json` içindeki durumunu izler (giriş doldu → `FILLED`, TP1/TP2/TP3, SL, süre
  dolumu, iptal, kaçırıldı) — aynı fiyat, aynı sıra.
- **Para matematiği**: P&L = (çıkış − giriş) × yön × lot × sözleşme büyüklüğü
  (XAUUSD `point_value` = 100 → 0.01 lot = 1 ons). **Ters kotasyonlu paritede** (USDJPY → JPY)
  P&L fiyat farkı × fiyat → **fiyata bölünür** (`watchlist.json → pnl_div: "price"`, backtest'le
  aynı kural; 0.01 lot 25 pip SL = −1,55 $, −250 $ değil; lot hesabı da USD riskine göre).
  Eski kayıtlarda JPY sayılmış USDJPY işlemleri ilk taramada bir kez düzeltilir
  (`usd_div_fixed`). Kısmi çıkışlar motorun `exits.portions` ayarıyla uygulanır (varsayılan ve
  şu an **%30 / %40 / %30**: TP1'de %30 kâr yazar, SL girişe çekilir; TP2'de %40; TP3'te kalan;
  TP1'de kırılım riski varsa %100 TP1'den kapanır; 0.01
  lotun %30'u = 0.003 lot, broker'da 0.01 altı lot yoktur, bu yüzden kısmi paylar **sanal**
  hesaplanır ve panelde yazar). Bildirim başlığı/metni paya göre yazılır: "TP1 (%30) — SL girişe
  çekildi" ya da kırılım kapanışında "TP1 (%100) — işlem kapatıldı (kırılım riski)".
- **Bildirim**: hesap başladığında ve her olayda (giriş doldu / TP1 / TP2 / TP3 / SL / süre doldu /
  iptal) ntfy'ye "📄 Kâğıt: ..." başlıklı push gider (işlem sonucu $, bakiye, özkaynak). Yeni sinyal
  bildirimi ayrıca normal akıştan gelir (`notify_signals: false` ile kâğıt tarafında tekrarlanmaz).
- **Dashboard**: "Kâğıt Hesap" bölümü — bakiye, özkaynak (yüzen kâr dahil), kâr/zarar ve başlangıca
  göre yüzde, kapanan işlem sayısı (K/L/BE), açık kâğıt işlem kartı (giriş/SL/TP1-3/son fiyat/yüzen),
  olay günlüğü ve kapanan işlemler listesi.
- **TP/SL olunca panelden kalkar (otomatik)**: sinyal TP/SL olunca motor onu aynı taramada
  `active_signals`'tan çıkarır, kâğıt işlem `open`'dan `trades`'e geçer; dashboard 20 sn'de bir +
  sayfa öne gelince / odaklanınca / dokununca tazelenir — kart ve açık işlem kendiliğinden kaybolur
  (elle ⟳ gerekmez). Kart filtresi iki kez bakar: durum `SL / FULL / TP3 / EXPIRED / INVALID /
  MISSED` ise ya da kâğıt işlem kapanmışsa (`paper.trades`) sinyal aktif listede görünmez;
  "Aktif sinyal" sayacı da aynı filtreyi kullanır.
- Başlangıç: hesap ilk kez `state/paper.json` oluşturulduğunda `START` olayıyla başlar (bu repo
  için: 5000$ · 0.01 lot · XAUUSD, 1:100 kaldıraç notuyla). Piyasa kapalıyken sinyal üretilmediği
  için ilk kâğıt işlem, motorun bir sonraki A/A+ XAUUSD sinyalinde açılır.

### Motor hata bildirimi

Tarama kısmen başarısız olursa (`diagnostics.ok = false` veya 3+ hata) ntfy'den "**Piyasa Radarı:
motor hatası**" bildirimi gider (ilk 5 hata özeti) — motor sessiz kalmaz.

### Sonuç ekranı

Kapanan her sinyal `performance.json → history` içine yazılır (yön, giriş, SL, çıkış, durum, R,
MFE/MAE, süre, not, kurgu, risk %, ayrıca **sıra** ve **sonuç grafiği**). Dashboard'daki
**Sonuçlar** panelinde liste halinde görünür; enstrüman filtresi seçilince liste, R eğrisi
(filtrelenmiş R'lerden yeniden çizilir) ve öğrenme günlüğü de filtrelenir; günlük kayıtları sinyal
`id`'siyle ilişkilendirilir.

**Doğrulama (sistem doğru mu, yanlış mı?)** — her kapanan sinyalin altında:
- **Sıra**: motorun gördüğü olay sırası (ör. `Giriş → TP1 → Stop`) — TP1 stop'tan önce miymiş,
  yoksa stop ilk mi gelmiş, doğrudan görünür (`seq` alanı).
- **Sonuç grafiği**: kapanan sinyalin H1 mumları açılış → kapanış penceresinde giriş/SL/TP1-3
  çizgileriyle PNG'ye çizilir (`state/snaps/<sinyal>-sonuc.png`, `result_snap_url`); kartta küçük
  görsel, dokununca büyük hâli açılır — kullanıcı kendi TradingView grafiğiyle karşılaştırıp kararı
  doğrulayabilir.
- Grafik/sıra kaydı olmayan eski kapanışlar için motor geriye dönük grafik çizmeyi dener (barlar
  son ~110 H1 barı içindeyse; TP seviyeleri eski kayıtta yoksa giriş/SL + çıkış ayarından türetilir
  — yaklaşıktır). Yine de kayıt yoksa kartta "eski" rozeti görünür.

### 1 dakikalık grafik doğrulama (canlı + düzeltme)

Tarama artık **her dakika** döner (`engine/watch.py` adım 60 sn; nöbetçi koşu ~5,5 saat):
- **Açık sinyal doğrulaması** (`verify.replay_open`): her taramada açık sinyal **karar
  anından itibaren** TradingView anlık fiyatı + 15 dk barlarla baştan ölçülür: dolum, TP1-3,
  SL, MFE/MAE ve en iyi fiyat tazelenir. Panelde eksik kalan seviye (ör. fiyat TP1'e değmiş
  ama sinyal hâlâ "Pozisyon açık" görünüyor) yakalanırsa sinyal güncellenir ve yeni olay
  (`🎯 Hedef TP1 oldu` / `🛑 STOP oldu` …) bildirilir; kapanan sinyalin sonuç grafiği çizilir.
  Piyasa girişli sinyaller doğuştan "Pozisyon açık" (`FILLED`) sayılır.
- **Açık sinyal kontrol grafiği**: her taramada `state/snaps/<sinyal>-kontrol.png` tazelenir
  (`control_snap_url`; sinyal kartında "açılıştan itibaren — her taramada tazelenir", açılış
  anı ┆ dikey çizgiyle). TradingView anlık fiyatı + 15 dk barlar giriş/SL/TP1-3 seviyeleriyle
  kıyaslanır. Görsel aynı veriden çizildiği için değişmediyse commit'e girmez.
- **Kapanmış sinyal düzeltmesi** (`engine/verify.py`): son ~36 saatte kapanmış sinyaller
  (history.jsonl) 15 dk yoluyla **baştan** simüle edilir — fiyat önce TP'ye mi SL'ye mi değmiş?
  Kayıtlı sonuç farklıysa (ör. "SL" yazılmış ama önce TP'ye değmişse) kayıt düzeltilir:
  `history.jsonl` + `performance.history` güncellenir (`corrected` alanı, eski/yeni), sonuç grafiği
  yeniden çizilir, istatistikler (`state.recompute_perf`) yeniden kurulur ve "✏️ Sonuç düzeltildi"
  bildirimi gider (kayıt başına bir kez). TP seviyeleri eski kayıtta yoksa giriş/SL + çıkış
  ayarından türetilir (yaklaşık); öğrenme ağırlıkları yeniden eğitilmez.
- **Nöbetçi dayanıklılığı** (`engine/watch.py`): döngü başında ağaç `origin/main`e eşlenir
  (takılı kalmış rebase/birleştirme iptal edilir, `state/` altındaki sahipsiz dosyalar temizlenir);
  push çakışırsa rebase yerine `merge -X ours` yapılır — çakışan durum dosyalarında **bu taramanın**
  (en yeni) durumu kalır. Push / elle tetiklenen koşu da nöbetçi döngüsünü (5 sa 20 dk) bırakır:
  deploy sonrası 1 dk tarama kesintisiz sürer. Bizden önce başlamış bir nöbetçi hâlâ sürüyorsa
  uzun döngü açılmaz (tek tur atılıp çıkılır) — iki nöbetçi aynı anda tarama yapmaz; en eski
  nöbetçi her turda kodu `sync_origin()` ile tazeler. Döngü bitince `dispatch_next()` ile
  sıradaki nöbetçi istenir (`workflow_dispatch`) — zincir kırılmaz, cron gecikse
  bile tarama her dakika döner.
- **Veri TradingView (canlıya yakın)**: H1/D1 `tvws` WebSocket (tvdatafeed düzeni:
  `create_series [chart, seri, seri, sembol, çözünürlük, bar]`), 15 dk barlar yine TradingView
  (önce), anlık fiyat TradingView scanner; Yahoo yalnız **yedek** (gecikmesi yüzünden yanlış
  "kaçtı" bildirimleri oluyordu).
- **Kısa bildirimler**: yeni sinyal → başlık "A+ SİNYAL · Gümüş / Dolar SHORT", altında
  `Giriş … (limit) · SL …` ve `TP1 … · TP2 … · TP3 …`. Olaylar da aynı düzende: başlık
  `🎯 TP1 · XAGUSD SHORT`, altında sonuç satırı (`+0,50R · çıkış …`; giriş dolunca
  `Giriş … · SL …`; stop `−1,00R · çıkış …`; kaçtı `Girişe değmeden TP1 göründü`; iptal
  `Kurgu bozuldu`; süre doldu `… · süre doldu`) ve **her olayda `TP1 … · TP2 … · TP3 …`
  satırı**. Kâğıt bildirimleri de işlem satırının altında TP1-3'ü yazar. Başlıktaki emoji ile
  ntfy etiketinin emojisi üst üste gelmesin diye olay/kâğıt bildirimleri etiketsiz gider
  (tek emoji: "✅ Giriş doldu", "🎯 TP1", "📄 Kâğıt: TP1 …"). Kâğıt "giriş doldu" (`FILLED`)
  bildirimi gitmez (`paper.notify_filled`, varsayılan kapalı). Düz canlı fiyat örneğiyle
  (bar yolu değil) INVALID/MISSED kesinleşmez — yolu 15 dk barlar söyler.
- **Dashboard bölümleri menüde**: ☰ → Anasayfa (özet + Aktif Sinyaller), Anlık Analiz, Kâğıt Hesap,
  Kayıp Raporları, Tarayıcı, Grafik, Performans, Geçmiş Test, Haberler & Rejim, Ayarlar & Bildirim,
  Günlük Raporlar (sürüm 30).

### Kayıp otopsisi — her STOP'ta internet araştırması + kural

Bir sinyal **SL** ile kapandığında motor o kaybı kendi başına inceler (`engine/postmortem.py`):

1. **O anın gerçek verisi**: enstrümanın H1 barları (Yahoo, 1 ay), D1 trendi (EMA50/EMA200),
   H4 trendi, giriş anındaki ATR/RSI/ADX, DXY'nin aynı penceredeki değişimi ve TradingView
   ekonomik takvimi (`state/news_calendar.json`) işlem penceresi ±30 dk için.
2. **Ölçüm**: stop barı kaç ATR, son 3 saatte kaç R aleyhte gidilmiş, gün başından beri yüzde
   kaç hareket, stop sonrası fiyat kaç barda girişin kâr tarafına döndü, en fazla kaç R daha
   aleyhte gitti.
3. **İnternet**: Google News RSS (İngilizce + Türkçe, son 2 gün) ve TradingView Fikirleri akışı
   (`tradingview.com/feed/?symbol=<sembol>` — aynı sembolde traderların o saatlerdeki fikirleri)
   okunur; başlıklarda sıkışma / tasfiye / haber izi aranır. Reddit RSS'i GitHub sunucularına
   kapalı olduğu için (404/403) topluluk akışı TradingView'den alınır. Hiçbir başlık uydurulmaz;
   raporda kaynağı ve saatiyle yazılır.
4. **Geniş SL ölçümü**: "SL 1,25R / 1,5R / 2,0R olsaydı ne olurdu?" sorusu **gerçek sonraki
   barlarla** yanıtlanır: hayatta kalıyor mu, TP1'i kaç barda görüyor?
5. **Rapor + bildirim**: `state/postmortems.json`'a yazılır, ntfy'ye "🩺 Kayıp raporu" gider;
   dashboard'daki **Kayıp Raporları** bölümünde kanıtlarıyla görünür.
6. **Kural**: rapordan süreli bir koruma doğar (`state/learning.json`):
   - sıkışma/tasfiye kaybı → aynı enstrüman + aynı yöne yeni sinyalde skor eşiği **+6** (24 sa),
   - trende karşı ani momentum kaybı → **+8** (24 sa),
   - haber şoku → **+5** (12 sa),
   - D1 trendine karşı SWEEP/REVERSAL stopu → o kurgu **12 sa kapatılır**.
   Korumalar `guard_check` ile her yeni sinyal adayına uygulanır; süresi dolunca kendiliğinden
   kalkar, dashboard'da "Öğrenme kuralları" listesinde görünür.
7. Stop sonrası yeterli bar henüz yoksa rapor "eksik" işaretlenir; sonraki taramalarda taze
   barlarla sessizce güncellenir (stop avı / trend dönüşü ayrımı bu güncellemede netleşir) ve
   "🩺 Kayıp raporu güncellendi" bildirimi **yalnız rapor tamamlanınca (kayıp başına 1 kez)**
   gider — her taramada değil (eskiden her denemede gidiyordu → bildirim spamı).
8. Raporun `r` değeri güncellemede korunur (güncelleme sırasında kaybolup panelde +0,00R
   görünmesi düzeltildi). Grafik doğrulama (15 dk yolu) bir kaydı sonradan düzelttiyse
   (ör. SL → TP1/FULL), stop raporu arşivlenir (`phase: corrected`): dashboard listesinden
   kalkar, o rapordan doğan korumalar ve sebep sayacı geri alınır — kayıp olarak sayılmaz.

---

## 13. Fikirler (sonraki adımlar)

- Sinyal anı grafiğine sayısal seviye etiketleri (fiyat metinleri) eklemek (küçük bitmap font).
- Geçmiş test sonuçlarını aylık R eğrisi grafiği ve takvim ısı haritasıyla göstermek.
- Kâr faktörü / drawdown'a göre otomatik pozisyon boyutu küçültme.
- Telegram botu ile "stop taşı", "erken kapat" komutları.
