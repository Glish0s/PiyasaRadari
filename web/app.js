/* Piyasa Radarı — istemci uygulaması (tek dosya, bağımlılıksız) */
(function () {
  "use strict";

  var CFG = window.RADAR_CONFIG || {};
  var BRANCHES = CFG.branches && CFG.branches.length ? CFG.branches : ["main"];
  var OWNER = CFG.owner || "Glish0s";
  var REPO = CFG.repo || "PiyasaRadari";

  var state = {
    signals: null,
    perf: null,
    backtest: null,
    paper: null,
    resFilter: "",
    selected: null,
    chartSymbol: null,
    sseKey: null,
    sse: null,
    loading: false,
    lastFetchAt: 0,
    newCount: 0,
    settingsInit: false,
    view: "home",
    sec: "signals",
    reports: null,
    liveId: null,
    photoData: null,
  };

  /* ---------- TP/SL olan işlem listede kalmasın (otomatik kalksın) ----------
     Açık sayılan durumlar: giriş bekliyor / pozisyon açık / TP1-2 alındı (kalan sürüyor).
     SL, FULL (TP1 hedefi kapandı), TP3, EXPIRED, INVALID, MISSED → kapalı. */
  var OPEN_STATUS = ["ACTIVE", "FILLED", "TP1", "TP2"];

  function paperClosedIds() {
    var pp = state.paper || {};
    var out = {};
    (pp.trades || []).forEach(function (t) {
      if (t && t.closed && t.signal_id) out[t.signal_id] = true;
    });
    return out;
  }

  function openSignals(list) {
    var closed = paperClosedIds();
    return (list || []).filter(function (s) {
      if (OPEN_STATUS.indexOf(String((s && s.status) || "")) < 0) return false;
      // kâğıt işlemi kapanmışsa (TP/SL) sinyal de aktif listede görünmesin
      return !(s && s.id && closed[s.id]);
    });
  }

  function openPaperTrades(list) {
    return (list || []).filter(function (t) {
      return t && !t.closed && OPEN_STATUS.indexOf(String(t.status || "")) >= 0;
    });
  }

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.from((root || document).querySelectorAll(sel)); }
  function qs(sel) { return document.querySelector(sel); }

  function esc(x) {
    return String(x == null ? "" : x).replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]) || c;
    });
  }

  /* ---------- biçimlendirme ---------- */
  function fmt(x, dec) {
    if (x === null || x === undefined || x === "" || isNaN(Number(x))) return "—";
    var d = Math.max(0, Math.min(8, Number(dec) || 0));
    try {
      return Number(x).toLocaleString("tr-TR", { minimumFractionDigits: d, maximumFractionDigits: d });
    } catch (e) { return Number(x).toFixed(d); }
  }
  function fmtR(x) {
    if (x === null || x === undefined || isNaN(Number(x))) return "—";
    return (Number(x) > 0 ? "+" : "") + Number(x).toFixed(2) + "R";
  }
  function fmtPct(x, dec) {
    if (x === null || x === undefined || isNaN(Number(x))) return "—";
    return Number(x).toFixed(dec === undefined ? 0 : dec) + "%";
  }
  function relTime(ts) {
    if (!ts) return "—";
    var s = Math.floor(Date.now() / 1000 - Number(ts));
    if (s < 0) return "az sonra";
    if (s < 60) return s + " sn önce";
    if (s < 3600) return Math.floor(s / 60) + " dk önce";
    if (s < 86400) return Math.floor(s / 3600) + " sa önce";
    return Math.floor(s / 86400) + " gün önce";
  }
  function clockTR(ts) {
    if (!ts) return "—";
    try {
      return new Date(Number(ts) * 1000).toLocaleString("tr-TR", {
        timeZone: "Europe/Istanbul", hour12: false, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit"
      });
    } catch (e) { return new Date(Number(ts) * 1000).toLocaleString("tr-TR"); }
  }
  function countdown(until) {
    var s = Math.floor(Number(until) - Date.now() / 1000);
    if (!s || s <= 0) return "süre doldu";
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
    if (h > 0) return h + " sa " + String(m).padStart(2, "0") + " dk";
    return m + " dk " + String(ss).padStart(2, "0") + " sn";
  }
  function untilText(ts) {
    var s = Math.floor(Number(ts) - Date.now() / 1000);
    if (s <= 0) return "geçti";
    if (s < 3600) return Math.max(1, Math.floor(s / 60)) + " dk sonra";
    if (s < 86400) return Math.floor(s / 3600) + " sa " + Math.floor((s % 3600) / 60) + " dk sonra";
    return Math.floor(s / 86400) + " gün sonra";
  }

  /* ---------- veri ---------- */
  function fetchState(name) {
    var urls = [];
    var i;
    for (i = 0; i < BRANCHES.length; i++) {
      urls.push("https://raw.githubusercontent.com/" + OWNER + "/" + REPO + "/" + BRANCHES[i] + "/state/" + name + "?t=" + Date.now());
    }
    for (i = 0; i < BRANCHES.length; i++) {
      urls.push("https://cdn.jsdelivr.net/gh/" + OWNER + "/" + REPO + "@" + BRANCHES[i] + "/state/" + name + "?t=" + Date.now());
    }
    var chain = Promise.reject(new Error("veri alınamadı"));
    urls.forEach(function (u) {
      chain = chain.catch(function () {
        return fetch(u, { cache: "no-store" }).then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.text().then(function (t) { return JSON.parse(t); });
        });
      });
    });
    return chain;
  }

  /* ---------- günlük raporlar ---------- */
  function reportsBase() {
    return "https://raw.githack.com/" + OWNER + "/" + REPO + "/" + (BRANCHES[0] || "main") + "/reports/";
  }

  function fetchReports() {
    var urls = [];
    var i;
    for (i = 0; i < BRANCHES.length; i++) {
      urls.push("https://raw.githubusercontent.com/" + OWNER + "/" + REPO + "/" + BRANCHES[i] + "/reports/list.json?t=" + Date.now());
    }
    for (i = 0; i < BRANCHES.length; i++) {
      urls.push("https://cdn.jsdelivr.net/gh/" + OWNER + "/" + REPO + "@" + BRANCHES[i] + "/reports/list.json?t=" + Date.now());
    }
    var chain = Promise.reject(new Error("rapor listesi yok"));
    urls.forEach(function (u) {
      chain = chain.catch(function () {
        return fetch(u, { cache: "no-store" }).then(function (r) {
          if (!r.ok) throw new Error("HTTP " + r.status);
          return r.json();
        });
      });
    });
    return chain;
  }

  function loadReports() {
    var el = qs("#reports-list");
    if (!el) return;
    if (!state.reports) {
      el.innerHTML = '<div class="report-empty">Raporlar yükleniyor…</div>';
    }
    fetchReports().then(function (data) {
      var list = Array.isArray(data) ? data : (data && Array.isArray(data.reports) ? data.reports : []);
      state.reports = list;
      renderReports();
    }).catch(function () {
      if (state.reports && state.reports.length) { renderReports(); return; }
      el.innerHTML = '<div class="report-empty">Henüz günlük rapor yok.<br>Motor her gün 23:50\'de (TR) raporu hazırlar; rapor gelince ntfy\'den <b>"Günün raporu geldi"</b> mesajı düşer. İlk rapor için Actions → <b>Gun Sonu Raporu</b> → Run workflow.</div>';
    });
  }

  function renderReports() {
    var el = qs("#reports-list");
    var hint = qs("#reports-hint");
    if (!el) return;
    var list = state.reports || [];
    if (!list.length) {
      el.innerHTML = '<div class="report-empty">Henüz günlük rapor yok.<br>Motor her gün 23:50\'de (TR) raporu hazırlar; rapor gelince ntfy\'den <b>"Günün raporu geldi"</b> mesajı düşer. İlk rapor için Actions → <b>Gun Sonu Raporu</b> → Run workflow.</div>';
      if (hint) hint.textContent = "her gün 23:50'de";
      return;
    }
    if (hint) hint.textContent = list.length + " rapor · en yeni üstte";
    el.innerHTML = list.map(function (r) {
      var day = String((r && r.day) || "");
      var tone = String((r && r.tone) || "muted");
      var url = reportsBase() + encodeURIComponent(day) + "/rapor.html";
      return '<a class="report-item ' + esc(tone) + '" href="' + esc(url) + '" target="_blank" rel="noopener">' +
        '<div class="ri-main"><div class="ri-day">' + esc((r && r.day_label) || day) + '</div>' +
        '<div class="ri-head">' + esc((r && r.headline) || "") + '</div></div>' +
        '<div class="ri-pnl ' + esc(tone) + '">' + esc((r && r.pnl_txt) || "") + '</div></a>';
    }).join("");
  }

  /* ---------- menü (üç çizgi çekmecesi) ---------- */
  function openDrawer() {
    var d = qs("#drawer"), o = qs("#drawer-overlay"), b = qs("#btn-menu");
    if (d) d.classList.add("open");
    if (o) o.classList.remove("hidden");
    if (b) { b.classList.add("on"); b.setAttribute("aria-expanded", "true"); }
  }

  function closeDrawer() {
    var d = qs("#drawer"), o = qs("#drawer-overlay"), b = qs("#btn-menu");
    if (d) d.classList.remove("open");
    if (o) o.classList.add("hidden");
    if (b) { b.classList.remove("on"); b.setAttribute("aria-expanded", "false"); }
  }

  function setView(name, sec) {
    state.view = name === "reports" ? "reports" : "home";
    if (state.view === "home") state.sec = sec || state.sec || "signals";
    var home = qs("#view-home"), rep = qs("#view-reports");
    if (home) home.classList.toggle("hidden", state.view !== "home");
    if (rep) rep.classList.toggle("hidden", state.view !== "reports");
    if (state.view === "home") setSection(state.sec);
    $$(".drawer-item").forEach(function (b) {
      var on = state.view === "reports"
        ? b.getAttribute("data-view") === "reports"
        : (b.getAttribute("data-view") === "home"
           && (b.getAttribute("data-sec") || "signals") === state.sec);
      b.classList.toggle("on", on);
    });
    closeDrawer();
    if (state.view === "reports") loadReports();
    try { window.scrollTo(0, 0); } catch (e) { /* yoksay */ }
  }

  /* Ana ekran bölümleri menüye ayrıştırıldı: seçilen bölüm görünür, diğerleri gizli */
  function setSection(sec) {
    state.sec = sec || "signals";
    $$("#view-home section[data-sec]").forEach(function (s) {
      s.classList.toggle("hidden", s.getAttribute("data-sec") !== state.sec);
    });
  }

  function refresh(manual) {
    if (state.loading) return;
    state.loading = true;
    Promise.all([
      fetchState("signals.json"),
      fetchState("performance.json").catch(function () { return null; }),
      fetchState("backtest.json").catch(function () { return null; }),
      fetchState("paper.json").catch(function () { return null; }),
    ]).then(function (arr) {
      state.signals = arr[0];
      if (arr[1]) state.perf = arr[1];
      if (arr[2]) state.backtest = arr[2];
      if (arr[3]) state.paper = arr[3];
      state.lastFetchAt = Date.now();
      render();
      if (manual) toast("Yenilendi", "Son tarama: " + clockTR(arr[0].updated), "ok");
    }).catch(function (e) {
      var b = qs("#banner");
      b.classList.remove("hidden");
      b.innerHTML = "Veri alınamadı (" + esc(e && e.message || e) + "). Depo adresini <b>web/config.js</b> içinden kontrol et: " +
        "<code>" + esc(OWNER + "/" + REPO) + "</code>.";
      if (manual) toast("Yenilenemedi", String(e && e.message || e), "bad");
    }).then(function () {
      state.loading = false;
    });
  }

  /* TP/SL olunca işlem panelden otomatik kalksın: sayfa öne gelince, dokununca,
     odaklanınca ya da internet dönünce hemen tazele (çok sık istek olmasın diye en az 6 sn). */
  function refreshIfStale(minAgeMs) {
    if (state.loading) return;
    if (Date.now() - (state.lastFetchAt || 0) < (minAgeMs || 6000)) return;
    refresh();
  }

  /* ---------- bileşenler ---------- */
  function scoreRing(score, grade) {
    var R = 24, C = 2 * Math.PI * R;
    var pct = Math.max(0, Math.min(1, Number(score) / 100 || 0));
    var col = grade === "A+" ? "#e8b44a" : grade === "A" ? "#22c55e" : grade === "B" ? "#38bdf8" : "#94a3b8";
    return '<div class="ring" title="Skor ' + esc(score) + '/100">' +
      '<svg viewBox="0 0 60 60" width="60" height="60">' +
      '<circle cx="30" cy="30" r="' + R + '" class="ring-bg"/>' +
      '<circle cx="30" cy="30" r="' + R + '" class="ring-fg" stroke="' + col + '" stroke-dasharray="' + C.toFixed(1) + '" stroke-dashoffset="' + (C * (1 - pct)).toFixed(1) + '" transform="rotate(-90 30 30)"/>' +
      '</svg><div class="ring-txt"><b>' + Math.round(Number(score) || 0) + '</b><span>' + esc(grade) + '</span></div></div>';
  }

  function ladderHTML(sig) {
    var dec = Number(sig.decimals) || 2;
    var d = Number(sig.dir) > 0 ? 1 : -1;
    var tps = Array.isArray(sig.tps) ? sig.tps : [];
    if (!tps.length) return "";
    var sl = Number(sig.sl);
    var end = Number(tps[tps.length - 1].price);
    var span = Math.abs(end - sl) || 1;
    function prog(pr) {
      var v = d > 0 ? (Number(pr) - sl) / span : (sl - Number(pr)) / span;
      return Math.max(0, Math.min(100, v * 100));
    }
    var items = [
      { cls: "sl", lab: "SL", price: sl, pos: prog(sl) },
      { cls: "entry", lab: sig.entry_type === "limit" ? "Limit" : "Giriş", price: sig.entry, pos: prog(sig.entry) }
    ];
    tps.forEach(function (t, i) {
      items.push({ cls: "tp", lab: t.label || ("TP" + (i + 1)), price: t.price, pos: prog(t.price) });
    });
    items.sort(function (a, b) { return a.pos - b.pos; });
    // Etiketler kırpılmasın / üst üste binmesin: kenardaki etiket içe hizalanır
    // (SL %0'da sola taşıp "338,76" gibi kesiliyordu), çakışanlar alt satıra (lane) iner.
    var W = 20;   // etiket genişliği (~64px, yüzde olarak)
    var lanes = [null, null, null];
    var dots = "";
    var infos = "";
    items.forEach(function (it) {
      var al = it.pos < 10 ? "start" : (it.pos > 90 ? "end" : "mid");
      var x0 = al === "start" ? it.pos : (al === "end" ? it.pos - W : it.pos - W / 2);
      var x1 = x0 + W;
      var lane = 0;
      while (lane < lanes.length - 1 && lanes[lane] !== null && x0 < lanes[lane][1] - 1.5) lane++;
      lanes[lane] = [x0, x1];
      dots += '<span class="ld-dot ' + it.cls + '" style="left:' + it.pos.toFixed(1) + '%"></span>';
      infos += '<div class="ld-info ' + al + ' lane' + lane + '" style="left:' + it.pos.toFixed(1) + '%">' +
        '<span class="ld-lab">' + esc(it.lab) + '</span><span class="ld-px">' + fmt(it.price, dec) + '</span></div>';
    });
    var zone = "";
    if (sig.entry_type === "limit" && Array.isArray(sig.entry_zone) && sig.entry_zone.length === 2) {
      var a = prog(Math.min(Number(sig.entry_zone[0]), Number(sig.entry_zone[1])));
      var b = prog(Math.max(Number(sig.entry_zone[0]), Number(sig.entry_zone[1])));
      if (b - a > 1) zone = '<div class="ld-zone" style="left:' + a.toFixed(1) + '%;width:' + (b - a).toFixed(1) + '%"></div>';
    }
    var extra = lanes[2] !== null ? " three" : (lanes[1] !== null ? " two" : "");
    return '<div class="ladder' + extra + '">' + zone + '<div class="ld-track"></div>' + dots + infos + '</div>';
  }

  function localSettings() {
    try {
      var a = Number(localStorage.getItem("radar_account"));
      var r = Number(localStorage.getItem("radar_risk"));
      return { account: a > 0 ? a : null, risk: r > 0 ? r : null };
    } catch (e) { return { account: null, risk: null }; }
  }

  function signalCard(sig) {
    var d = Number(sig.dir) > 0 ? 1 : -1;
    var dec = Number(sig.decimals) || 2;
    var side = d > 0 ? "AL" : "SAT";
    var isPlus = sig.grade === "A+";
    var isA = sig.grade === "A";
    var tps = Array.isArray(sig.tps) ? sig.tps : [];
    var ls = localSettings();
    var pv = Number(sig.point_value) || 1;
    // JPY kotasyonlu paritede (USDJPY) 1 lot = 100.000 USD; kâr/zarar JPY → USD'ye fiyata
    // bölünerek çevrilir (motorun `pnl_div: "price"` kuralı). Yerel hesap lotu da bu yüzden
    // fiyata bölünmüş `pv` ile hesaplanır (yoksa USDJPY'de lot 160 kat küçük çıkıyordu).
    var pvEff = pv;
    if (String(sig.pnl_div || "") === "price") {
      var pxRef = Number(sig.market_entry || sig.entry) || 0;
      if (pxRef > 0) pvEff = pv / pxRef;
    }
    var riskDist = Number(sig.risk) || Math.abs(Number(sig.entry) - Number(sig.sl));
    var lots = Number(sig.lots) || 0;
    var riskUsd = Number(sig.risk_usd) || 0;
    if (ls.account && riskDist > 0) {
      var rp = ls.risk || 1;
      riskUsd = ls.account * rp / 100;
      lots = riskUsd / (riskDist * pvEff);
      lots = Math.floor(lots * 100) / 100;
      if (lots < 0.01) lots = 0.01;
    }
    var stTxt = (state.signals && state.signals.status_text) || {};
    var statusChip = "";
    if (sig.status && sig.status !== "ACTIVE") {
      var lab = stTxt[sig.status] || sig.status;
      statusChip = '<span class="chip ' + (sig.status === "SL" ? "bad" : "good") + '">' + esc(lab) + '</span>';
    }
    var zoneRow = "";
    if (sig.entry_type === "limit" && Array.isArray(sig.entry_zone) && sig.entry_zone.length === 2) {
      zoneRow = '<div class="muted small" style="margin-top:3px">Bölge ' + fmt(sig.entry_zone[0], dec) +
        '–' + fmt(sig.entry_zone[1], dec) + '</div>';
    }
    var grid = [];
    grid.push('<div class="pg"><div class="k">Giriş</div><div class="v">' + fmt(sig.entry, dec) +
      '<span class="muted small"> ' + esc(sig.entry_type || "") + '</span></div>' + zoneRow + '</div>');
    var curSlNote = "";
    if (sig.cur_sl != null && fmt(sig.cur_sl, dec) !== fmt(sig.sl, dec)) {
      var beNow = sig.be_moved || fmt(sig.cur_sl, dec) === fmt(sig.entry, dec);
      curSlNote = '<div class="muted small">güncel: ' + fmt(sig.cur_sl, dec) +
        (beNow ? ' · başabaş' : '') + '</div>';
    }
    grid.push('<div class="pg sl"><div class="k">SL</div><div class="v">' + fmt(sig.sl, dec) + '</div>' + curSlNote + '</div>');
    grid.push('<div class="pg"><div class="k">Risk</div><div class="v">' + fmt(sig.risk, dec) +
      ' <span class="muted small">(' + (Number(sig.entry) ? fmtPct(Number(sig.risk) / Number(sig.entry) * 100, 2) : "—") + ')</span></div></div>');
    tps.forEach(function (t) {
      grid.push('<div class="pg tp"><div class="k">' + esc(t.label) + ' · ' + fmtR(t.r) + '</div><div class="v">' + fmt(t.price, dec) + '</div></div>');
    });
    grid.push('<div class="pg"><div class="k">R:R (TP2)</div><div class="v">1:' + Number(sig.rr2 || 0).toFixed(2) + '</div></div>');
    grid.push('<div class="pg"><div class="k">Pozisyon</div><div class="v">' + fmt(lots, 2) + ' lot <span class="muted small">/ ' + fmt(riskUsd, 0) + '$</span></div></div>');
    var reasons = (sig.reasons || []).slice(0, 5).map(function (r) {
      return '<span class="chip good">' + esc(r) + '</span>';
    }).join("");
    var advice = (sig.advice || []).map(function (a) { return '<li>' + esc(a) + '</li>'; }).join("");
    var scen = (sig.scenarios || []).slice(1).map(function (s) { return '<li>' + esc(s) + '</li>'; }).join("");
    var warns = (sig.warnings || []).length
      ? '<div class="note warn" style="margin-top:8px"><div class="note-title">Uyarılar</div>' + (sig.warnings || []).map(esc).join(" · ") + '</div>' : "";
    return '<article class="card ' + (isPlus ? "plus" : (isA ? "a" : "")) + '">' +
      '<div class="card-head"><div class="card-title">' +
      '<div class="card-name">' + esc(sig.name || sig.instrument) +
      ' <span class="dir-pill ' + (d > 0 ? "long" : "short") + '">' + (d > 0 ? "▲" : "▼") + ' ' + side + '</span> ' + statusChip + '</div>' +
      '<div class="card-meta">' + esc(sig.grade) + ' · Skor ' + Math.round(Number(sig.score) || 0) + '/100 · ' + esc(sig.setup_label || sig.setup || "") + '</div>' +
      (sig.ai_prob != null ? '<div class="card-meta">AI olasılık: %' + Math.round(Number(sig.ai_prob) * 100) + ' (yerel model)</div>' : '') +
      '<div class="card-id">' + esc(sig.instrument || "") + (sig.source ? " · kaynak: " + esc(sig.source) : "") +
      ' · açılış: ' + clockTR(sig.created_at) + '</div></div>' + scoreRing(sig.score, sig.grade) + '</div>' +
      ladderHTML(sig) +
      '<div class="plan-grid">' + grid.join("") + '</div>' +
      '<div class="card-notes">' +
      (sig.control_snap_url ? '<div class="snap-wrap"><img class="snap" src="' + esc(sig.control_snap_url) + '" alt="Kontrol grafiği — açılıştan itibaren" loading="lazy">' +
        '<div class="snap-legend"><span class="lg lg-e">▲ Giriş</span><span class="lg lg-s">✕ SL</span><span class="lg lg-t">● TP1/2/3</span><span class="lg lg-v">┆ Açılış</span><span class="muted small">açılıştan itibaren — her taramada tazelenir</span></div></div>' : "") +
      (sig.flow && sig.flow.vol_ok ? '<div class="note flow"><div class="note-title">Order flow</div>' +
        'VWAP ' + fmt(sig.flow.vwap, dec) + ' · POC ' + fmt(sig.flow.poc, dec) + ' · VAH ' + fmt(sig.flow.vah, dec) + ' · VAL ' + fmt(sig.flow.val, dec) +
        (sig.flow.rvol != null ? ' · RVOL ' + Number(sig.flow.rvol).toFixed(1) : "") +
        (sig.flow.sweep_bull ? ' · <b>dip süpürmesi (stop avı)</b>' : (sig.flow.sweep_bear ? ' · <b>zirve süpürmesi (stop avı)</b>' : "")) +
        '</div>' : "") +
      '<div class="note cancel"><div class="note-title">İptal koşulu</div>' + esc(sig.invalidate_text || "—") + '</div>' +
      (advice ? '<div class="note advice"><div class="note-title">Tavsiyeler</div><ul>' + advice + '</ul></div>' : "") +
      (scen ? '<div class="note warn"><div class="note-title">Olası ters tepme senaryoları</div><ul>' + scen + '</ul></div>' : "") +
      (reasons ? '<div class="note"><div class="note-title">Gerekçeler (konfluens)</div><div class="chips">' + reasons + '</div></div>' : "") +
      '</div>' + warns +
      '<div class="card-foot">' + (sig.status === "TP1"
        ? '<span class="countdown">SL girişte — TP2/TP3 bekleniyor</span>'
        : sig.status === "TP2"
        ? '<span class="countdown">SL TP1\'de — TP3 bekleniyor</span>'
        : sig.status === "FILLED"
        ? '<span class="countdown">açık — TP veya stop bekleniyor</span>'
        : '<span class="countdown" data-until="' + (Number(sig.expires_at) || 0) + '">kalan: ' + countdown(sig.expires_at) + '</span>') +
      '<span class="riskline">Toplam açık risk: %' + fmt(portfolioTotal(), 1) + ' / limit %' + fmt(portfolioLimit(), 1) + '</span>' +
      '<button class="btn" data-tv="' + esc(sig.tv || "") + '">Grafiği aç</button></div>' +
      '</article>';
  }

  function portfolioSigPct(sig) {
    var rp = Number(sig && sig.risk_pct);
    if (rp > 0) return rp;
    var st = state.signals || {};
    var p = st.portfolio || {};
    return Number(p.risk_percent) || Number(st.risk_percent) || 1;
  }
  function portfolioTotal() {
    var st = state.signals || {};
    var p = st.portfolio || {};
    if (p.open_risk != null) return Number(p.open_risk);
    return (st.active_signals || []).reduce(function (a, s) { return a + portfolioSigPct(s); }, 0);
  }
  function portfolioLimit() {
    var st = state.signals || {};
    var p = st.portfolio || {};
    return Number(p.limit != null ? p.limit : 3);
  }

  /* ---------- render ---------- */
  function statCard(k, v, sub, cls) {
    return '<div class="stat"><div class="k">' + esc(k) + '</div><div class="v ' + (cls || "") + '">' +
      esc(v) + ' <small>' + esc(sub || "") + '</small></div></div>';
  }

  function renderStatus() {
    var st = state.signals;
    var pill = qs("#pill-status");
    if (!st) { pill.className = "pill pill-muted"; pill.textContent = "veri yok"; return; }
    var eng = st.engine || "";
    if (eng === "ok") { pill.className = "pill pill-ok"; pill.textContent = "motor çalışıyor"; }
    else if (eng === "waiting" || !st.updated) { pill.className = "pill pill-warn"; pill.textContent = "ilk tarama bekleniyor"; }
    else { pill.className = "pill pill-warn"; pill.textContent = "kısmen çalışıyor"; }
    qs("#scan-time").textContent = "son tarama: " + (st.updated ? clockTR(st.updated) + " · " + relTime(st.updated) : "—");
    var src = st.sources || {};
    var bits = [];
    if (src.tv !== undefined) {
      bits.push("TradingView " + (Number(src.tv) || "—"));
      if (Number(src.binance)) bits.push("Binance " + Number(src.binance));
      if (Number(src.market_yahoo)) bits.push("Yahoo " + Number(src.market_yahoo));
    } else {
      // eski durum dosyası: enstrümanların gerçek kaynağından say
      var cnt = {};
      (st.watch || []).forEach(function (w) { if (w && w.source) cnt[w.source] = (cnt[w.source] || 0) + 1; });
      if (cnt.tradingview) bits.push("TradingView " + cnt.tradingview);
      if (cnt.binance) bits.push("Binance " + cnt.binance);
      if (cnt.yahoo) bits.push("Yahoo " + cnt.yahoo);
    }
    if (src.dxy) bits.push("DXY ✓");
    if (src.vix) bits.push("VIX ✓");
    if (src.tnx) bits.push("TNX ✓");
    bits.push(src.news_ok === false ? "haber —" : "haber ✓");
    qs("#data-src").textContent = bits.join(" · ");
  }

  function renderBanner() {
    var st = state.signals || {};
    var el = qs("#banner");
    if (!st.updated) {
      el.classList.remove("hidden");
      el.innerHTML = "Motor henüz ilk taramasını yapmadı. GitHub'da <b>Actions → Piyasa Radari → Run workflow</b> ile başlatabilirsin (ilk tarama 1–2 dakika).";
    } else if (st.engine && st.engine !== "ok") {
      el.classList.remove("hidden");
      el.innerHTML = "Son taramada bazı veri kaynakları hata verdi; motor yedek kaynaklarla devam etti. Ayrıntı: <code>state/diagnostics.json</code>.";
    } else {
      el.classList.add("hidden");
      el.innerHTML = "";
    }
  }

  function renderStats() {
    var st = state.signals || {};
    var active = openSignals(st.active_signals || []);
    var watch = st.watch || [];
    var perf = state.perf || {};
    var stats = perf.stats || {};
    var aplus = watch.filter(function (w) { return w.grade === "A+" || w.grade === "A"; }).length;
    var n = Number(stats.n) || 0;
    qs("#stats").innerHTML = [
      statCard("Aktif sinyal", active.length, "izlemde", ""),
      statCard("A+/A kurulum", aplus, "tarayıcıda", aplus ? "gold" : ""),
      statCard("Kazanma oranı", n ? fmtPct(Number(stats.win_rate) * 100, 0) : "—", n + " kapanış", n ? (Number(stats.win_rate) >= 0.5 ? "pos" : "neg") : ""),
      statCard("Toplam R", n ? fmtR(stats.r_sum) : "—", "ort " + (n ? fmtR(stats.avg_r) : "—"), n ? (Number(stats.r_sum) >= 0 ? "pos" : "neg") : ""),
    ].join("");
  }

  function renderSignals() {
    var st = state.signals || {};
    // STOP/TP olmuş (terminal) sinyaller aktif listede görünmesin — eski durum dosyasında
    // kalmış olsa bile ya da kâğıt işlemi kapanmışsa panelden otomatik kalksın
    var active = openSignals(st.active_signals || []);
    var el = qs("#signals");
    var watch = st.watch || [];
    var plus = watch.filter(function (w) { return w.grade === "A+" || w.grade === "A"; }).length;
    qs("#signals-hint").textContent = active.length ? active.length + " aktif" : (plus ? plus + " A/A+ kurulum tarayıcıda" : "tarama sürüyor");
    var thr0 = Number((watch[0] || {}).threshold) || 70;
    if (!active.length) {
      el.innerHTML = '<div class="empty"><b>Aktif sinyal yok.</b><br>Motor 7/24 tarıyor; skor ' +
        thr0 + '+ ve kapılar geçilince (A/A+) burada belirir ve bildirim gider. Aşağıdaki tarayıcıdan en yakın kurulumlara bakabilirsin.</div>';
      return;
    }
    el.innerHTML = active.map(signalCard).join("");
  }

  function dirArrow(v) {
    return Number(v) > 0 ? '<span class="t-up">▲</span>' : Number(v) < 0 ? '<span class="t-dn">▼</span>' : '<span class="t-flat">•</span>';
  }

  function renderBreakouts() {
    var el = qs("#breakouts");
    if (!el) return;
    var list = (state.signals || {}).breakouts || [];
    if (!list.length) {
      el.innerHTML = '<div class="empty">Şu an sıkışmada bekleyen enstrüman yok. Bir enstrüman dar bantta sıkışıp kritik seviyeye yaklaşınca burada görünür; hazırlık bildirimi de gider. Kırılım hacimle tetiklenince sinyal olarak açılabilir.</div>';
      return;
    }
    el.innerHTML = list.map(function (b) {
      var dec = Number(b.decimals) || 2;
      var dirTxt = Number(b.dir) > 0 ? "AL yönü" : (Number(b.dir) < 0 ? "SAT yönü" : "iki yön");
      var kutu = fmt(b.lower, dec) + " – " + fmt(b.upper, dec);
      var tetik;
      if (Number(b.dir) > 0 && b.target_up != null) {
        tetik = fmt(b.upper, dec) + " üzeri H1 kapanış → hedef " + fmt(b.target_up, dec);
      } else if (Number(b.dir) < 0 && b.target_down != null) {
        tetik = fmt(b.lower, dec) + " altı H1 kapanış → hedef " + fmt(b.target_down, dec);
      } else {
        tetik = "yukarı " + fmt(b.upper, dec) + " üzeri · aşağı " + fmt(b.lower, dec) + " altı";
      }
      var why = (b.why || []).slice(0, 3).join(" · ");
      return '<div class="log-item"><b>' + esc(b.name) + '</b> <span class="chip">' + esc(dirTxt) +
        '</span> · sıkışma puanı ' + Math.round(Number(b.score) || 0) + '/100' +
        (b.triggered ? ' <span class="chip on">kırılım tetiklendi</span>' : '') +
        '<br>Kutu: ' + esc(kutu) + ' · Tetik: ' + esc(tetik) +
        (why ? '<br><span class="muted">' + esc(why) + '</span>' : '') + '</div>';
    }).join("");
  }

  function renderScanner() {
    var el = qs("#scanner");
    var rows = (state.signals && state.signals.watch) || [];
    if (!rows.length) {
      el.innerHTML = '<tbody><tr><td colspan="12" class="muted">Tarama bekleniyor…</td></tr></tbody>';
      return;
    }
    var head = "<thead><tr><th>Enstrüman</th><th>Fiyat</th><th>Skor</th><th>Yön</th><th>D1</th><th>H4</th><th>H1</th><th>M30</th><th>M15</th><th>RSI</th><th>ADX</th><th>Kurgu</th></tr></thead><tbody>";
    var body = rows.map(function (r) {
      var dec = Number(r.decimals) || 2;
      var sel = state.selected === r.tv ? " sel" : "";
      var dirTxt = r.grade === "C" ? "NÖTR" : (Number(r.dir) > 0 ? "AL" : "SAT");
      return '<tr class="' + sel + '" data-tv="' + esc(r.tv) + '" data-id="' + esc(r.id) + '">' +
        '<td><span class="t-name">' + esc(r.name) + '</span>' +
        (r.stale ? ' <span class="chip">kapalı</span>' : "") +
        (r.blackout ? ' <span class="chip bad">haber</span>' : "") +
        (r.news_wait ? ' <span class="chip">teyit bekliyor</span>' : "") + '</td>' +
        '<td>' + fmt(r.price, dec) + '</td>' +
        '<td><b>' + Math.round(Number(r.score) || 0) + '</b> ' + esc(r.grade) + '</td>' +
        '<td>' + dirTxt + '</td>' +
        '<td>' + dirArrow(r.tf && r.tf.D1) + '</td>' +
        '<td>' + dirArrow(r.tf && r.tf.H4) + '</td>' +
        '<td>' + dirArrow(r.tf && r.tf.H1) + '</td>' +
        '<td>' + dirArrow(r.tf && r.tf.M30) + '</td>' +
        '<td>' + dirArrow(r.tf && r.tf.M15) + '</td>' +
        '<td>' + fmt(r.rsi, 0) + '</td>' +
        '<td>' + fmt(r.adx, 0) + '</td>' +
        '<td class="muted">' + esc(r.setup || "") + '</td>' +
        '</tr>';
    }).join("");
    el.innerHTML = head + body + "</tbody>";
  }

  /* ---------- anlık analiz: seçilen enstrüman + grafik fotoğrafı yorumu ----------
     Yalnız kullanıcı "Analiz Et" / "Grafiği Yorumla" düğmesine bastığında çalışır.
     Enstrüman analizi son taramanın verisinden (signals.json) hesaplanır — ücretsiz,
     anahtar istemez. Fotoğraf yorumu isteğe bağlı bir görsel yapay zekâ anahtarıyla
     (Gemini ücretsiz / OpenAI) doğrudan tarayıcıdan çağrılır; anahtar cihazda saklanır. */
  function lsGet(k) {
    try { return localStorage.getItem(k) || ""; } catch (e) { return ""; }
  }
  function lsSet(k, v) {
    try { localStorage.setItem(k, v); } catch (e) { /* yoksay */ }
  }

  function liveRowById(id) {
    var rows = (state.signals && state.signals.watch) || [];
    for (var i = 0; i < rows.length; i++) {
      if (rows[i] && rows[i].id === id) return rows[i];
    }
    return null;
  }

  function liveSelectedRow() {
    var el = qs("#live-inst");
    var id = state.liveId || (el && el.value) || "";
    return liveRowById(id);
  }

  function renderLiveSelect() {
    var el = qs("#live-inst");
    if (!el) return;
    var rows = (state.signals && state.signals.watch) || [];
    if (!rows.length) return;
    var want = state.liveId || el.value || "";
    var html = rows.map(function (r) {
      return '<option value="' + esc(r.id) + '">' + esc(r.name || r.id) + " (" + esc(r.id) + ")</option>";
    }).join("");
    if (el.getAttribute("data-opts") !== html) {
      el.innerHTML = html;
      el.setAttribute("data-opts", html);
    }
    var ok = rows.some(function (r) { return r.id === want; });
    var pick = ok ? want : rows[0].id;
    if (el.value !== pick) el.value = pick;
    state.liveId = pick;
  }

  function initLiveAI() {
    var vc = CFG.aiVision || {};
    var prov = lsGet("radar_ai_provider") || vc.provider || "gemini";
    var pr = qs("#ai-provider");
    if (pr) pr.value = prov === "openai" ? "openai" : "gemini";
    var k = qs("#ai-key");
    if (k) k.value = lsGet("radar_ai_key");
    renderAiHelp();
  }

  function renderAiHelp() {
    var el = qs("#ai-help");
    if (!el) return;
    var pr = qs("#ai-provider");
    var p = (pr && pr.value) || "gemini";
    if (p === "openai") {
      el.innerHTML = 'OpenAI anahtarı kullanılır (<a href="https://platform.openai.com/api-keys" target="_blank" rel="noopener">platform.openai.com/api-keys</a>); ' +
        'hesabındaki kredi harcanır. Anahtar bu cihazda saklanır, panele/depoya yazılmaz.';
    } else {
      el.innerHTML = 'Ücretsiz Gemini anahtarı: <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener">aistudio.google.com/apikey</a> ' +
        '(Google hesabı yeter, kart gerekmez; günlük ücretsiz kotası vardır). Anahtar bu cihazda saklanır, panele/depoya yazılmaz.';
    }
  }

  function saveAiKey() {
    var pr = qs("#ai-provider");
    var p = (pr && pr.value) || "gemini";
    var k = (((qs("#ai-key") || {}).value) || "").trim();
    lsSet("radar_ai_provider", p);
    lsSet("radar_ai_key", k);
    renderAiHelp();
    toast("Kaydedildi", k ? "Görsel yapay zekâ ayarı bu cihazda saklandı." : "Anahtar temizlendi.", "ok");
  }

  function readImageFile(file) {
    return new Promise(function (resolve, reject) {
      var fr = new FileReader();
      fr.onerror = function () { reject(new Error("Dosya okunamadı")); };
      fr.onload = function () {
        var src = String(fr.result || "");
        var img = new Image();
        img.onerror = function () { reject(new Error("Resim açılamadı (desteklenmeyen biçim olabilir)")); };
        img.onload = function () {
          var w = img.naturalWidth || img.width || 0;
          var h = img.naturalHeight || img.height || 0;
          if (!w || !h) { reject(new Error("Resim boyutu okunamadı")); return; }
          var maxSide = 1600;
          var sc = Math.min(1, maxSide / Math.max(w, h));
          var cw = Math.max(1, Math.round(w * sc));
          var ch = Math.max(1, Math.round(h * sc));
          try {
            var cv = document.createElement("canvas");
            cv.width = cw; cv.height = ch;
            var ctx = cv.getContext("2d");
            ctx.fillStyle = "#0b1220";
            ctx.fillRect(0, 0, cw, ch);
            ctx.drawImage(img, 0, 0, cw, ch);
            var out = cv.toDataURL("image/jpeg", 0.9);
            resolve({
              dataUrl: out, mime: "image/jpeg", b64: out.split(",")[1] || "",
              w: cw, h: ch, bytes: Math.round((out.length - 22) * 3 / 4)
            });
          } catch (e) {
            var b64 = src.split(",")[1] || "";
            resolve({ dataUrl: src, mime: file.type || "image/jpeg", b64: b64, w: w, h: h, bytes: file.size || 0 });
          }
        };
        img.src = src;
      };
      fr.readAsDataURL(file);
    });
  }

  function onPhotoPick(ev) {
    var f = ev.target.files && ev.target.files[0];
    if (!f) return;
    var out = qs("#live-photo-out");
    if (out) out.innerHTML = "";
    if (f.type && !/^image\//.test(f.type)) {
      toast("Resim değil", "PNG/JPG bir grafik ekran görüntüsü seç.", "warn");
      return;
    }
    readImageFile(f).then(function (res) {
      state.photoData = res;
      var prev = qs("#live-photo-prev");
      if (prev) {
        prev.classList.remove("hidden");
        prev.innerHTML = '<img src="' + res.dataUrl + '" alt="Seçilen grafik">' +
          '<div class="meta">' + esc(f.name || "grafik") + " · " + res.w + "×" + res.h + " px · " +
          Math.max(1, Math.round(res.bytes / 1024)) + " KB</div>";
      }
    }).catch(function (e) {
      toast("Fotoğraf okunamadı", String((e && e.message) || e), "warn");
    });
  }

  function clearPhoto() {
    state.photoData = null;
    var ph = qs("#live-photo");
    if (ph) ph.value = "";
    var prev = qs("#live-photo-prev");
    if (prev) { prev.classList.add("hidden"); prev.innerHTML = ""; }
    var out = qs("#live-photo-out");
    if (out) out.innerHTML = "";
  }

  function visionFetch(url, opts) {
    return fetch(url, opts).then(function (r) {
      return r.text().then(function (t) {
        var d = null;
        try { d = JSON.parse(t); } catch (e) { /* yoksay */ }
        if (!r.ok) {
          var m = d && d.error ? (d.error.message || (typeof d.error === "string" ? d.error : "")) : "";
          throw new Error(String(m || t || ("HTTP " + r.status)).slice(0, 300));
        }
        if (!d) throw new Error("Yanıt okunamadı (JSON değil)");
        return d;
      });
    });
  }

  function callVisionGemini(key, mime, b64, prompt) {
    var vc = CFG.aiVision || {};
    var model = vc.geminiModel || "gemini-2.5-flash";
    var url = "https://generativelanguage.googleapis.com/v1beta/models/" + encodeURIComponent(model) +
      ":generateContent?key=" + encodeURIComponent(key);
    var body = {
      contents: [{ role: "user", parts: [{ text: prompt }, { inline_data: { mime_type: mime, data: b64 } }] }],
      generationConfig: { temperature: 0.2, maxOutputTokens: 1200 }
    };
    return visionFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (d) {
      var cand = (d.candidates || [])[0] || {};
      var parts = (cand.content && cand.content.parts) || [];
      var txt = parts.filter(function (p) { return p && p.text && !p.thought; })
        .map(function (p) { return p.text; }).join("").trim();
      if (!txt) txt = parts.map(function (p) { return (p && p.text) || ""; }).join("").trim();
      if (!txt) {
        var why = (d.promptFeedback && d.promptFeedback.blockReason) || cand.finishReason || "boş yanıt";
        throw new Error("Model yanıt vermedi (" + why + ")");
      }
      return txt;
    });
  }

  function callVisionOpenAI(key, dataUrl, prompt) {
    var vc = CFG.aiVision || {};
    var base = String(vc.openaiBaseUrl || "https://api.openai.com/v1").replace(/\/+$/, "");
    var model = vc.openaiModel || "gpt-4o-mini";
    var body = {
      model: model, temperature: 0.2, max_tokens: 1200,
      messages: [
        { role: "system", content: "Sen sade Türkçe konuşan bir teknik analiz eğitmenisin. Grafikteki çizimleri ve mantığını açıklarsın; kesin kâr vaadi vermezsin." },
        { role: "user", content: [
          { type: "text", text: prompt },
          { type: "image_url", image_url: { url: dataUrl } }
        ] }
      ]
    };
    return visionFetch(base + "/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": "Bearer " + key },
      body: JSON.stringify(body)
    }).then(function (d) {
      var t = (d.choices && d.choices[0] && d.choices[0].message && d.choices[0].message.content) || "";
      t = String(t).trim();
      if (!t) throw new Error("Model boş yanıt döndürdü");
      return t;
    });
  }

  function liveContextText(row) {
    if (!row) return "seçili enstrüman için sistem verisi yok.";
    var dec = Number(row.decimals) || 2;
    var parts = [];
    parts.push("Enstrüman: " + (row.name || row.id) + " (" + row.id + ")");
    parts.push("Anlık fiyat: " + fmt(row.price, dec));
    parts.push("Yön/skor: " + (String(row.grade) === "C" ? "NÖTR" : (Number(row.dir) > 0 ? "AL" : "SAT")) +
      " · skor " + Math.round(Number(row.score) || 0) + "/100 · not " + (row.grade || "—") +
      " · kurgu: " + (row.setup || "—"));
    var tf = row.tf || {};
    parts.push("Zaman dilimleri: " + ["D1", "H4", "H1", "M30", "M15"].map(function (k) {
      var v = Number(tf[k]) || 0;
      return k + " " + (v > 0 ? "yukarı" : (v < 0 ? "aşağı" : "yatay"));
    }).join(", "));
    if (row.supports && row.supports.length) {
      parts.push("Destekler: " + row.supports.map(function (x) { return fmt(x, dec); }).join(", "));
    }
    if (row.resistance && row.resistance.length) {
      parts.push("Dirençler: " + row.resistance.map(function (x) { return fmt(x, dec); }).join(", "));
    }
    var bo = row.breakout || {};
    if (bo.upper != null || bo.lower != null) {
      parts.push("Kırılım kutusu: " + fmt(bo.lower, dec) + " – " + fmt(bo.upper, dec) +
        " · sıkışma puanı " + Math.round(Number(bo.score) || 0) + "/100" + (bo.ready ? " (hazır)" : "") +
        " · yukarı hedef " + fmt(bo.target_up, dec) + " · aşağı hedef " + fmt(bo.target_down, dec));
    }
    var pb = row.plan_brief || {};
    if (pb.entry != null) {
      parts.push("Motorun planı: giriş " + fmt(pb.entry, dec) + " (" + (pb.entry_type || "") + "), stop " +
        fmt(pb.sl, dec) + ", TP2 " + fmt(pb.tp2, dec) + ", R:R 1:" + (Number(pb.rr2) || 0).toFixed(2));
    }
    parts.push("A+ için eksikler: " + ((row.needs || []).join("; ") || "yok"));
    return parts.join("\n");
  }

  function chartPrompt(row) {
    return "Kullanıcı bir işlem grafiğinin ekran görüntüsünü yükledi. Sade, anlaşılır Türkçe yaz; kısa maddeler kullan; kesin kâr vaadi verme.\n\n" +
      "Görevlerin:\n" +
      "1) Görselde okunabilen bilgileri söyle: enstrüman adı, zaman dilimi (örn. H1, M15, 1D), fiyat etiketleri, varsa indikatörler (RSI, MACD, hacim vb.). Okunmayanı uydurma; 'okunamıyor' de.\n" +
      "2) Grafikte çizilmiş öğeleri tek tek incele ve MANTIĞINI açıkla: yatay destek/direnç çizgileri, yükselen/alçalan trend çizgileri, kanallar, dikdörtgen kutular, oklar, işaretlenmiş seviyeler, fibonacci, üçgen/bayrak gibi formasyonlar, indikatör seviyeleri. Her biri için 'ne çizilmiş, neden oraya çizilmiş olabilir, fiyat ona gelince ne beklenir' diye yaz.\n" +
      "3) Fiyatın genel resmi: yükseliş/düşüş/yatay eğilim, son mumlarda alıcı mı satıcı mı baskın, önemli destek ve direnç seviyeleri (görselde okunuyorsa sayılarıyla).\n" +
      "4) Koşullu senaryolar: en az 1, en fazla 3 tane 'şu seviyenin üstünde kalırsa yukarı (long), hedef ..., stop ...' ve 'şu seviyenin altına inerse aşağı (short), hedef ..., stop ...' biçiminde senaryo yaz. Sayıları görselden al; görselde yoksa yaklaşık olduğunu belirt.\n" +
      "5) Aşağıda, panelde seçili olan enstrümanın sistem verisi var. Grafik başka bir enstrümanın olabilir: grafikte enstrüman/zaman dilimi yazıyorsa onu esas al; sistem verisiyle aynı enstrüman mı diye kontrol et. Grafikteki çizimler bu veriyle çelişiyorsa kısaca söyle; uyumluysa da söyle. Bu veriyi grafikte olmayan şeyler uydurmak için değil, karşılaştırma için kullan.\n" +
      "6) Sonunda tek satır yaz: 'Yatırım tavsiyesi değildir.'\n\n" +
      "Sistemin o anki verisi:\n" + liveContextText(row);
  }

  function analyzePhoto() {
    var out = qs("#live-photo-out");
    if (!out) return;
    if (!state.photoData) {
      out.innerHTML = '<div class="empty">Önce bir grafik fotoğrafı seç (PNG/JPG ekran görüntüsü).</div>';
      return;
    }
    var pr = qs("#ai-provider");
    var prov = (pr && pr.value) || "gemini";
    var key = ((((qs("#ai-key") || {}).value) || "").trim()) || lsGet("radar_ai_key");
    if (!key) {
      out.innerHTML = '<div class="empty">Grafiği yorumlamak için bir yapay zekâ anahtarı gerekli. Yukarıdaki alana anahtarı yapıştırıp <b>Anahtarı Kaydet</b> düğmesine bas. ' +
        'Ücretsiz Gemini anahtarı: <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener">aistudio.google.com/apikey</a></div>';
      return;
    }
    lsSet("radar_ai_provider", prov);
    lsSet("radar_ai_key", key);
    var btn = qs("#btn-photo-analyze");
    if (btn) { btn.disabled = true; btn.textContent = "Yorumlanıyor…"; }
    out.innerHTML = '<div class="log-item">Grafik inceleniyor… (10–25 sn sürebilir)</div>';
    var left = liveSelectedRow();
    var prompt = chartPrompt(left);
    var p = prov === "openai"
      ? callVisionOpenAI(key, state.photoData.dataUrl, prompt)
      : callVisionGemini(key, state.photoData.mime, state.photoData.b64, prompt);
    p.then(function (txt) {
      var vc = CFG.aiVision || {};
      var model = prov === "openai" ? (vc.openaiModel || "gpt-4o-mini") : (vc.geminiModel || "gemini-2.5-flash");
      out.innerHTML = '<div class="live-sec live-ai-out"><h3>Grafik yorumu</h3>' +
        '<div class="log-item" style="white-space:pre-wrap">' + esc(txt).replace(/\n/g, "<br>") + "</div>" +
        '<p class="muted small" style="margin-top:6px">Model: ' + esc(model) + " · " +
        esc(prov === "openai" ? "OpenAI" : "Gemini") +
        " · Çizimler yanlış okunabilir; kritik seviyeleri grafikte kendin doğrula. Yatırım tavsiyesi değildir.</p></div>";
    }).catch(function (e) {
      var msg = String((e && e.message) || e || "bilinmeyen hata");
      var hint = "";
      if (/Failed to fetch|NetworkError|Load failed|Network request failed/i.test(msg)) {
        hint = " İnterneti ve anahtarın doğru yapıştırıldığını kontrol et; sağlayıcı bu cihazdan erişimi engelliyorsa öbür sağlayıcıyı dene.";
      }
      out.innerHTML = '<div class="note warn"><div class="note-title">Yorumlanamadı</div>' + esc(msg) + esc(hint) + "</div>";
    }).then(function () {
      if (btn) { btn.disabled = false; btn.textContent = "Grafiği Yorumla"; }
    });
  }

  function analysisNow() {
    var out = qs("#live-result");
    if (!out) return;
    var el = qs("#live-inst");
    if (el && el.value) state.liveId = el.value;
    if (!state.liveId) {
      out.innerHTML = '<div class="empty">Enstrüman listesi yükleniyor… bir saniye sonra tekrar dene.</div>';
      return;
    }
    var btn = qs("#btn-live-analyze");
    if (btn) { btn.disabled = true; btn.textContent = "Analiz ediliyor…"; }
    out.innerHTML = '<div class="log-item">Analiz hazırlanıyor… son tarama verisi çekiliyor.</div>';
    fetchState("signals.json").then(function (st) {
      if (st && st.watch) { state.signals = st; state.lastFetchAt = Date.now(); }
    }).catch(function () { /* eski veriyle devam */ }).then(function () {
      if (btn) { btn.disabled = false; btn.textContent = "Analiz Et"; }
      safe("durum", renderStatus);
      safe("istatistik", renderStats);
      safe("sinyaller", renderSignals);
      safe("tarayici", renderScanner);
      safe("kirilim nobetcisi", renderBreakouts);
      renderLiveSelect();
      renderLiveReport();
    });
  }

  function renderLiveReport() {
    var el = qs("#live-result");
    if (!el) return;
    var st = state.signals || {};
    var r = liveSelectedRow();
    if (!r) {
      el.innerHTML = '<div class="empty">Enstrüman verisi bulunamadı. Veriler yüklenince tekrar dene.</div>';
      return;
    }
    var dec = Number(r.decimals) || 2;
    var side = String(r.grade || "") === "C" ? "NÖTR" : (Number(r.dir) > 0 ? "AL" : "SAT");
    var sideCls = String(r.grade || "") === "C" ? "" : (Number(r.dir) > 0 ? "long" : "short");
    var sideHtml = sideCls
      ? '<span class="dir-pill ' + sideCls + '">' + esc(side) + "</span>"
      : '<span class="chip">NÖTR</span>';
    var sc = Math.round(Number(r.score) || 0);
    var thr = Number(r.threshold) || 100;
    var tf = r.tf || {};
    var tfHtml = ["D1", "H4", "H1", "M30", "M15"].map(function (k) {
      var v = Number(tf[k]) || 0;
      var lab = v > 0 ? "yukarı" : (v < 0 ? "aşağı" : "yatay");
      return '<span class="chip">' + k + " " + dirArrow(v) + " " + lab + "</span>";
    }).join("");
    var chips = [];
    if (r.stale) chips.push('<span class="chip">piyasa kapalı</span>');
    if (r.blackout) chips.push('<span class="chip bad">haber penceresi</span>');
    if (r.news_wait) chips.push('<span class="chip">haber sonrası teyit bekliyor</span>');
    if (r.source) chips.push('<span class="chip">kaynak: ' + esc(r.source === "tradingview" ? "TradingView" : r.source) + "</span>");
    var act = (st.active_signals || []).filter(function (s) { return s && s.instrument === r.id; });
    if (act.length) chips.push('<span class="chip good">aktif sinyal: ' + esc(act[0].dir_label || "") + "</span>");

    var price = Number(r.price) || 0;
    function lvRow(lvl, kind) {
      var pct = price ? (Number(lvl) - price) / price * 100 : 0;
      return '<div class="row ' + kind + '"><span>' + (kind === "res" ? "Direnç" : "Destek") +
        "</span><b>" + fmt(lvl, dec) + '</b><span class="muted">' + (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%</span></div>";
    }
    var supHtml = (r.supports || []).length
      ? (r.supports || []).map(function (x) { return lvRow(x, "sup"); }).join("")
      : '<div class="row muted">Yakın destek yok</div>';
    var resHtml = (r.resistance || []).length
      ? (r.resistance || []).map(function (x) { return lvRow(x, "res"); }).join("")
      : '<div class="row muted">Yakın direnç yok</div>';

    var bo = r.breakout || {};
    var hasBo = bo.upper != null && bo.lower != null;
    var boHtml = "";
    if (hasBo) {
      var boScore = Math.round(Number(bo.score) || 0);
      var boState = bo.triggered ? "tetiklendi" : (bo.ready ? "hazır (bildirim gitti)" : "hazır değil");
      boHtml += '<div class="live-kv" style="margin-bottom:8px">' +
        '<div class="kv">Kutu alt<b>' + fmt(bo.lower, dec) + "</b></div>" +
        '<div class="kv">Kutu üst<b>' + fmt(bo.upper, dec) + "</b></div>" +
        '<div class="kv">Sıkışma puanı<b>' + boScore + "/100</b></div>" +
        '<div class="kv">Durum<b>' + boState + "</b></div>" +
        "</div>";
      boHtml += '<div class="live-scen">' +
        '<div class="sc long"><b>Yukarı kırılım → LONG senaryosu</b>H1 kapanışı <b>' + fmt(bo.upper, dec) +
        "</b> üzerinde gerçekleşir ve hacim artarsa (sıkışma puanı 40+): hedef <b>" + fmt(bo.target_up, dec) +
        "</b>, stop kutu altı <b>" + fmt(bo.lower, dec) + "</b>.</div>" +
        '<div class="sc short"><b>Aşağı kırılım → SHORT senaryosu</b>H1 kapanışı <b>' + fmt(bo.lower, dec) +
        "</b> altına iner ve hacim artarsa (sıkışma puanı 40+): hedef <b>" + fmt(bo.target_down, dec) +
        "</b>, stop kutu üstü <b>" + fmt(bo.upper, dec) + "</b>.</div>" +
        "</div>";
      if (bo.why && bo.why.length) {
        boHtml += '<div class="chips" style="margin-top:6px">' + bo.why.map(function (w) {
          return '<span class="chip">' + esc(w) + "</span>";
        }).join("") + "</div>";
      }
      if (bo.dir) {
        boHtml += '<p class="muted small" style="margin-top:6px">Nöbetçi yön eğilimi: <b>' +
          (Number(bo.dir) > 0 ? "AL" : "SAT") + "</b> (D1/H4 uyumundan).</p>";
      }
      if (!bo.ready && !bo.triggered) {
        boHtml += '<p class="muted small" style="margin-top:4px">Sıkışma puanı ' + boScore +
          "/100: hazır bildirimi için 55 gerekir; Kırılım Nöbetçisi bu enstrümanı şu an izlemiyor. Kutu seviyeleri yine de takip edilebilir.</p>";
      }
    } else {
      var r1 = (r.resistance || [])[0];
      var s1 = (r.supports || [])[0];
      boHtml += '<p class="muted small">Kırılım kutusu verisi bu taramada yok. ' +
        (r1 != null ? "Direnç <b>" + fmt(r1, dec) + "</b> üzeri long, " : "") +
        (s1 != null ? "destek <b>" + fmt(s1, dec) + "</b> altı short izlenebilir." : "Yakın seviye yok.") + "</p>";
    }

    var pb = r.plan_brief || {};
    var planHtml = "";
    if (pb.entry != null) {
      planHtml = '<div class="live-kv">' +
        '<div class="kv">Motor yönü<b>' + esc(side) + "</b></div>" +
        '<div class="kv">Giriş<b>' + fmt(pb.entry, dec) + "</b></div>" +
        '<div class="kv">Giriş tipi<b>' + esc(pb.entry_type === "limit" ? "limit" : "piyasa") + "</b></div>" +
        '<div class="kv">Stop<b>' + fmt(pb.sl, dec) + "</b></div>" +
        '<div class="kv">TP2<b>' + fmt(pb.tp2, dec) + "</b></div>" +
        '<div class="kv">R:R (TP2)<b>1:' + (Number(pb.rr2) || 0).toFixed(2) + "</b></div>" +
        "</div>";
      planHtml += '<p class="muted small" style="margin-top:6px">Bu, motorun ' + esc(r.id) + " için hesapladığı aday plandır. " +
        (String(r.grade) === "A" || String(r.grade) === "A+"
          ? "Not A/A+ olduğu için sinyal açılabilir (yukarıda aktif sinyal yoksa henüz açılmamış olabilir)."
          : "Not " + esc(r.grade || "—") + " olduğu için henüz sinyal değil; bildirim eşiği A.") + "</p>";
    }

    var needsHtml = "";
    if ((r.needs || []).length) {
      needsHtml = '<div class="live-sec"><h3>Eksik kalanlar (A+ için)</h3><div class="chips">' +
        (r.needs || []).map(function (n) { return '<span class="chip">' + esc(n) + "</span>"; }).join("") + "</div></div>";
    }

    var fl = r.flow || {};
    var flowHtml = "";
    if (fl && fl.vol_ok) {
      flowHtml = '<div class="live-sec"><h3>Order flow (hacim)</h3><div class="live-kv">' +
        (fl.vwap != null ? '<div class="kv">VWAP<b>' + fmt(fl.vwap, dec) + "</b></div>" : "") +
        (fl.poc != null ? '<div class="kv">POC<b>' + fmt(fl.poc, dec) + "</b></div>" : "") +
        (fl.rvol != null ? '<div class="kv">RVOL<b>' + Number(fl.rvol).toFixed(2) + "</b></div>" : "") +
        "</div>" +
        (fl.sweep_bull ? '<p class="muted small" style="margin-top:6px">Dip süpürmesi (stop avı) görülmüş.</p>'
          : (fl.sweep_bear ? '<p class="muted small" style="margin-top:6px">Zirve süpürmesi (stop avı) görülmüş.</p>' : "")) +
        "</div>";
    }

    var newsHtml = "";
    if ((r.news_soon || []).length) {
      newsHtml = '<div class="live-sec"><h3>Yaklaşan haberler</h3><div class="news">' +
        (r.news_soon || []).slice(0, 4).map(function (e) {
          return '<div class="news-item ' + (e.impact === "high" ? "high" : "") + '"><span class="ccy">' +
            esc(e.country || "") + '</span><span class="ttl" title="' + esc(e.title) + '">' + esc(e.title) +
            '</span><span class="when">' + clockTR(e.t) + " · " + untilText(e.t) + "</span></div>";
        }).join("") + "</div></div>";
    }

    var warnHtml = (r.warnings || []).length
      ? '<div class="note warn" style="margin-bottom:10px"><div class="note-title">Uyarılar</div>' +
        (r.warnings || []).map(esc).join(" · ") + "</div>"
      : "";

    var html = "";
    html += '<div class="live-sec">' +
      '<div class="live-head">' +
      '<div style="flex:1 1 auto;min-width:0">' +
      '<div class="card-name">' + esc(r.name || r.id) + " " + sideHtml + "</div>" +
      '<div class="card-id">' + esc(r.id) + (r.tv ? " · " + esc(r.tv) : "") +
      " · son tarama " + clockTR(st.updated) + " (" + relTime(st.updated) + ")</div>" +
      "</div>" +
      '<div class="live-price">' + fmt(r.price, dec) + "</div>" +
      "</div>" +
      '<div class="chips" style="margin-top:8px">' +
      '<span class="chip ' + (String(r.grade) === "A" || String(r.grade) === "A+" ? "good" : "") + '">skor ' +
      sc + "/" + thr + " · " + esc(r.grade || "—") + "</span>" +
      (r.setup ? '<span class="chip">' + esc(r.setup) + "</span>" : "") + chips.join("") +
      "</div>" +
      '<div class="live-kv" style="margin-top:8px">' +
      (r.rsi != null ? '<div class="kv">RSI (H4)<b>' + fmt(r.rsi, 1) + "</b></div>" : "") +
      (r.adx != null ? '<div class="kv">ADX (H4)<b>' + fmt(r.adx, 1) + "</b></div>" : "") +
      (r.atr_pct != null ? '<div class="kv">ATR<b>%' + fmt(r.atr_pct, 1) + "</b></div>" : "") +
      "</div>" +
      '<div class="live-tf" style="margin-top:8px">' + tfHtml + "</div>" +
      '<div class="btn-row" style="margin-top:10px"><button class="btn ghost" type="button" data-live-chart="' +
      esc(r.tv || "") + '">Grafiği aç</button></div>' +
      "</div>";
    html += '<div class="live-two">' +
      '<div class="live-sec"><h3>Destekler</h3><div class="live-lv">' + supHtml + "</div></div>" +
      '<div class="live-sec"><h3>Dirençler</h3><div class="live-lv">' + resHtml + "</div></div>" +
      "</div>";
    html += '<div class="live-sec"><h3>Kırılım senaryoları</h3>' + boHtml + "</div>";
    if (planHtml) html += '<div class="live-sec"><h3>Motorun planı</h3>' + planHtml + "</div>";
    html += needsHtml + flowHtml + newsHtml + warnHtml;
    html += '<p class="muted small" style="margin:2px 2px 0">Bu analiz son taramanın verisiyle, düğmeye bastığın anda hesaplandı. ' +
      "Yatırım tavsiyesi değildir; tek analize güvenip işlem açma, seviyeleri grafikte doğrula.</p>";
    el.innerHTML = html;
  }

  function drawEquity(eq) {
    var canvas = qs("#equity");
    if (!canvas) return;
    var dpr = window.devicePixelRatio || 1;
    var W = canvas.clientWidth || 320;
    var H = canvas.clientHeight || 120;
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    if (!eq || eq.length < 2) {
      ctx.fillStyle = "#64748b";
      ctx.font = "12px system-ui, sans-serif";
      ctx.fillText("Henüz kapanmış sinyal yok — ilk sonuçta R eğrisi burada belirir.", 10, H / 2);
      return;
    }
    var vals = eq.map(function (e) { return Number(e.cum_r) || 0; });
    var lo = Math.min.apply(null, vals.concat([0]));
    var hi = Math.max.apply(null, vals.concat([0]));
    var pad = Math.max(0.5, (hi - lo) * 0.1);
    lo -= pad; hi += pad;
    function x(i) { return 8 + (W - 16) * i / (vals.length - 1); }
    function y(v) { return H - 8 - (H - 16) * (v - lo) / (hi - lo); }
    ctx.strokeStyle = "rgba(148,163,184,.25)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(8, y(0)); ctx.lineTo(W - 8, y(0)); ctx.stroke();
    ctx.setLineDash([]);
    var grad = ctx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, "rgba(232,180,74,.35)");
    grad.addColorStop(1, "rgba(232,180,74,0)");
    ctx.beginPath();
    ctx.moveTo(x(0), y(vals[0]));
    vals.forEach(function (v, i) { ctx.lineTo(x(i), y(v)); });
    ctx.lineTo(x(vals.length - 1), y(0));
    ctx.lineTo(x(0), y(0));
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(x(0), y(vals[0]));
    vals.forEach(function (v, i) { ctx.lineTo(x(i), y(v)); });
    ctx.strokeStyle = "#e8b44a";
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.fillText(hi.toFixed(1) + "R", 10, 12);
    ctx.fillText(lo.toFixed(1) + "R", 10, H - 2);
    var li = vals.length - 1;
    ctx.fillStyle = vals[li] >= 0 ? "#22c55e" : "#ef4444";
    ctx.beginPath();
    ctx.arc(x(li), y(vals[li]), 3.5, 0, Math.PI * 2);
    ctx.fill();
  }

  function miniTable(title, obj) {
    var keys = Object.keys(obj || {});
    if (!keys.length) return '<div class="panel"><div class="panel-head">' + esc(title) + '</div><div class="empty">Veri yok</div></div>';
    var rows = keys.sort(function (a, b) { return (Number((obj[b] || {}).n) || 0) - (Number((obj[a] || {}).n) || 0); }).map(function (k) {
      var b = obj[k] || {};
      var n = Number(b.n) || 0;
      return '<tr><td>' + esc(k) + '</td><td>' + n + '</td>' +
        '<td class="' + (Number(b.win_rate) >= 0.5 ? "pos" : "neg") + '">' + (n ? fmtPct(Number(b.win_rate) * 100, 0) : "—") + '</td>' +
        '<td class="' + (Number(b.avg_r) >= 0 ? "pos" : "neg") + '">' + (n ? fmtR(b.avg_r) : "—") + '</td>' +
        '<td>' + (b.profit_factor != null ? Number(b.profit_factor).toFixed(2) : "—") + '</td></tr>';
    }).join("");
    return '<div class="panel"><div class="panel-head">' + esc(title) + '</div>' +
      '<div class="table-wrap" style="border:0"><table class="mini-table"><thead><tr><th>Kategori</th><th>N</th><th>Kazanma</th><th>Ort R</th><th>PF</th></tr></thead><tbody>' +
      rows + '</tbody></table></div></div>';
  }

  function renderPerf() {
    var perf = state.perf || {};
    var st = perf.stats || {};
    var n = Number(st.n) || 0;
    var counts = perf.counts || {};
    qs("#perf-hint").textContent = n ? (counts.closed || 0) + " kapanış · " + (counts.signals_total || 0) + " toplam sinyal" : "henüz kapanış yok";
    qs("#perf-stats").innerHTML = [
      statCard("Kapanış", n, "işlem", ""),
      statCard("Kazanma", n ? fmtPct(Number(st.win_rate) * 100, 0) : "—", (Number(st.wins) || 0) + "K / " + (Number(st.losses) || 0) + "L", n ? (Number(st.win_rate) >= 0.5 ? "pos" : "neg") : ""),
      statCard("Ort. R", n ? fmtR(st.avg_r) : "—", "R kazancı", n ? (Number(st.avg_r) >= 0 ? "pos" : "neg") : ""),
      statCard("Kâr faktörü", st.profit_factor != null ? Number(st.profit_factor).toFixed(2) : "—", "brüt", st.profit_factor != null ? (Number(st.profit_factor) >= 1 ? "pos" : "neg") : ""),
    ].join("");
    drawEquity(perf.equity || []);
    var eq = perf.equity || [];
    if (eq.length) {
      var lastR = Number(eq[eq.length - 1].cum_r) || 0;
      qs("#equity-hint").textContent = (lastR >= 0 ? "+" : "") + lastR.toFixed(2) + "R kümülatif";
    } else {
      qs("#equity-hint").textContent = "";
    }
    qs("#perf-tables").innerHTML = miniTable("Enstrümana göre", perf.by_instrument || {}) + miniTable("Kurguya göre", perf.by_setup || {});
    var shd = (state.signals || {}).shadow || {};
    var shN = Number(shd.n) || 0;
    var shEl = qs("#shadow-stats");
    if (shEl) {
      shEl.innerHTML = [
        statCard("Gölge kapanış", shN, "aday", ""),
        statCard("Kazanma", shN ? fmtPct(Number(shd.win_rate) * 100, 0) : "—", (Number(shd.wins) || 0) + "K / " + (Number(shd.losses) || 0) + "L", shN ? (Number(shd.win_rate) >= 0.5 ? "pos" : "neg") : ""),
        statCard("Ort. R", shN ? fmtR(shd.avg_r) : "—", "toplam " + (shN ? fmtR(shd.r_sum) : "—"), shN ? (Number(shd.avg_r) >= 0 ? "pos" : "neg") : ""),
        statCard("Açık gölge", Number(shd.open) || 0, "izleniyor", ""),
      ].join("");
    }
    var shNote = qs("#shadow-note");
    if (shNote) {
      shNote.textContent = shN
        ? "Sinyale dönüşmeyen adaylar canlı işlem gibi sanal izlenir; kapananlar enstrüman eşik öğrenmesine katılır (n≥5). Bildirim gitmez."
        : "Henüz kapanmış gölge yok. Sinyale dönüşmeyen A/A+ adaylar burada sanal izlenir; kapanınca enstrüman eşik öğrenmesine katılır.";
    }
    var ai = (state.signals || {}).ai || {};
    var aiEl = qs("#ai-stats");
    if (aiEl) {
      var aiN = Number(ai.n) || 0;
      aiEl.innerHTML = [
        statCard("AI modeli", ai.ready ? "Hazır" : "Öğreniyor", aiN + " kapanış", ai.ready ? "pos" : ""),
        statCard("Doğruluk", ai.acc != null ? fmtPct(Number(ai.acc) * 100, 0) : "—", "son %30 test",
          ai.acc != null && Number(ai.acc) >= Number(ai.base_rate || 0.5) ? "pos" : ""),
        statCard("Temel oran", ai.base_rate != null ? fmtPct(Number(ai.base_rate) * 100, 0) : "—", "kazanma payı", ""),
        statCard("AI koç", (state.signals || {}).ai_coach ? "Not hazır" : "—", "günlük yorum", ""),
      ].join("");
    }
    var coachEl = qs("#ai-coach");
    if (coachEl) {
      var coach = (state.signals || {}).ai_coach;
      if (coach && coach.text) {
        coachEl.innerHTML = '<div class="log-item"><b>' + esc(relTime(coach.t)) + '</b> · ' +
          esc(coach.model || "AI") + '<br>' + esc(coach.text).replace(/\n/g, "<br>") +
          '<br><span class="muted">Yatırım tavsiyesi değildir; önerileri onaylayarak uygula.</span></div>';
      } else {
        coachEl.textContent = "AI koç notu henüz yok. Yerel koç (ücretsiz) kısa süre içinde ilk notu yazar; not günde bir kez tazelenir. Dil modeli notu isteğe bağlıdır (AI_API_KEY).";
      }
    }
    var w = perf.weights || {};
    var wkeys = Object.keys(w);
    var wchips = wkeys.map(function (k) {
      return '<span class="wchip">' + esc(k) + ' <b>' + Number(w[k]).toFixed(2) + '</b></span>';
    }).join("");
    var thr = perf.thresholds || {};
    var thrTxt = "skor eşiği: " + (thr.global != null ? esc(thr.global) : "—") + "/100";
    var per = thr.per_instrument || {};
    var perKeys = Object.keys(per);
    if (perKeys.length) {
      thrTxt += " · özel: " + perKeys.map(function (k) { return esc(k) + " " + esc(per[k]); }).join(", ");
    }
    var log = (perf.log || []).slice(-25).reverse();
    if (state.resFilter) {
      log = (perf.log || []).filter(function (l) { return l.instrument === state.resFilter; }).slice(-25).reverse();
    }
    var logHTML = log.length
      ? log.map(function (l) {
        return '<div class="log-item" title="' + esc(l.id || "") + '"><b>' + relTime(l.t) + '</b>' +
          (l.instrument ? ' · <span class="chip">' + esc(l.instrument) + '</span>' : "") +
          ' · ' + esc(l.text) + '</div>';
      }).join("")
      : '<div class="empty">Henüz öğrenme kaydı yok. İlk sinyal kapandığında motor ağırlıkları günceller.</div>';
    if (wchips) {
      logHTML += '<div class="log-item"><b>' + thrTxt + '</b><div class="wbar">' + wchips + '</div></div>';
    }
    qs("#perf-log").innerHTML = logHTML;
    renderResults(perf);
  }

  var SEQ_TR = { FILLED: "Giriş", TP1: "TP1", TP2: "TP2", TP3: "TP3", SL: "Stop",
    FULL: "Hedef", EXPIRED: "Süre doldu", MISSED: "Kaçtı", INVALID: "İptal" };

  function resSeries(perf) {
    var list = (perf.history || []).slice();
    if (state.resFilter) list = list.filter(function (h) { return h.instrument === state.resFilter; });
    return list;
  }

  function renderResults(perf) {
    perf = perf || state.perf || {};
    var sel = qs("#res-filter");
    if (!sel) return;
    var hist = perf.history || [];
    var keys = {};
    hist.forEach(function (h) { if (h.instrument) keys[h.instrument] = true; });
    var cur = state.resFilter || "";
    sel.innerHTML = '<option value="">Tümü</option>' + Object.keys(keys).sort().map(function (k) {
      return '<option value="' + esc(k) + '"' + (k === cur ? " selected" : "") + '>' + esc(k) + '</option>';
    }).join("");
    var list = resSeries(perf).slice().reverse();
    var el = qs("#res-list");
    if (!el) return;
    if (!list.length) {
      el.innerHTML = '<div class="empty">Henüz kapanmış sinyal yok. İlk sonuçta burada görünür (yön, giriş → çıkış, R, MFE/MAE, süre).</div>';
      return;
    }
    el.innerHTML = list.map(function (h) {
      var dec = Number(h.decimals) || 2;
      var r = Number(h.r) || 0;
      var dur = Math.max(0, (Number(h.closed_at) || 0) - (Number(h.created_at) || 0)) / 3600;
      var seq = String(h.seq || "");
      var seqTxt = seq ? seq.split(">").map(function (k) { return SEQ_TR[k] || k; }).join(" → ") : "";
      var snapU = h.result_snap_url || "";
      var stTxt = String(h.status || "");
      var stCls = stTxt === "SL" ? "bad" : "good";
      if (stTxt === "SL" && r > 0.05) {
        // TP1 alındı, kalan başabaş (veya kilitli) stoptan kapandı → kâr yazması normal
        stTxt = "TP1 → Stop";
        stCls = "";
      }
      var verify = seq
        ? '<div class="res-verify"><span class="chip good">sıra</span> ' + esc(seqTxt) +
          ' <span class="muted">· motor böyle gördü, grafikle karşılaştır</span></div>'
        : (snapU
          ? '<div class="res-verify"><span class="chip">grafik</span> <span class="muted">sıra kaydı yok — sonuç grafiğinden kontrol et</span></div>'
          : '<div class="res-verify"><span class="chip">eski</span> <span class="muted">sıra/grafik kaydı yok — bundan sonraki kapanışlarda otomatik eklenir</span></div>');
      var snapHTML = snapU
        ? '<a class="res-snap-link" href="' + esc(snapU) + '" target="_blank" rel="noopener">' +
          '<img class="res-snap" src="' + esc(snapU) + '" alt="sonuç grafiği ' + esc(h.name || h.instrument) + '" loading="lazy"></a>'
        : "";
      return '<div class="res-item ' + (r > 0 ? "win" : (r < 0 ? "loss" : "be")) + '">' +
        '<span class="dir-pill ' + (Number(h.dir) > 0 ? "long" : "short") + '">' + (Number(h.dir) > 0 ? "▲" : "▼") + '</span>' +
        '<span class="res-name">' + esc(h.name || h.instrument) + '</span>' +
        '<span class="chip">' + esc(h.grade || "") + '</span>' +
        '<span class="res-px">' + fmt(h.entry, dec) + ' → ' + fmt(h.exit != null ? h.exit : h.sl, dec) + '</span>' +
        '<span class="chip ' + stCls + '">' + esc(stTxt) + '</span>' +
        '<span class="res-r ' + (r > 0 ? "pos" : (r < 0 ? "neg" : "")) + '">' + fmtR(r) + '</span>' +
        '<span class="res-mfe muted">MFE ' + fmtR(h.mf_r) + ' · MAE ' + fmtR(h.ma_r) + '</span>' +
        '<span class="muted">' + dur.toFixed(1) + ' sa</span>' +
        verify + snapHTML +
        '</div>';
    }).join("");
    if (state.resFilter) {
      var eq = [];
      var cum = 0;
      resSeries(perf).forEach(function (h) {
        cum += Number(h.r) || 0;
        eq.push({ t: h.closed_at, cum_r: cum });
      });
      drawEquity(eq);
      var eh = qs("#equity-hint");
      if (eh) eh.textContent = "filtre: " + state.resFilter + " · " + eq.length + " kapanış";
    }
  }

  function money(x) {
    if (x === null || x === undefined || isNaN(Number(x))) return "—";
    return fmt(x, 2) + " $";
  }
  function signedMoney(x) {
    var n = Number(x) || 0;
    return (n > 0 ? "+" : "") + fmt(n, 2) + " $";
  }

  /* ---------- kâğıt hesap (5000$ · 0.01 lot) ---------- */
  function renderPaper() {
    var pp = state.paper || {};
    var a = pp.account || null;
    var stt = pp.stats || {};
    var hintEl = qs("#paper-hint");
    var statsEl = qs("#paper-stats");
    var openEl = qs("#paper-open");
    var evEl = qs("#paper-events");
    var trEl = qs("#paper-trades");
    if (!statsEl) return;
    if (!a) {
      statsEl.innerHTML = '<div class="empty">Kâğıt hesap henüz yok. Motor bir kez çalıştığında ' +
        '5000$ · 0.01 lot XAUUSD hesabı burada başlar (Actions → <b>Piyasa Radari</b>).</div>';
      if (openEl) openEl.innerHTML = "";
      if (evEl) evEl.innerHTML = "";
      if (trEl) trEl.innerHTML = "";
      return;
    }
    var start = Number(a.start) || 0;
    var bal = Number(a.balance) || 0;
    var eq = Number(a.equity) || 0;
    var pnl = Number(stt.pnl) || 0;
    var flt = Number(a.float) || 0;
    var n = Number(stt.n) || 0;
    var pct = start ? (pnl / start * 100) : 0;
    if (hintEl) {
      hintEl.textContent = "başlangıç " + money(start) + " · " + fmt(a.lots, 2) + " lot · " +
        (a.symbols || []).join(", ") + " · güncelleme " + relTime(pp.updated);
    }
    statsEl.innerHTML = [
      statCard("Bakiye", money(bal), "kâğıt hesap", pnl >= 0 ? "pos" : "neg"),
      statCard("Özkaynak", money(eq), "yüzen " + signedMoney(flt), flt >= 0 ? "pos" : "neg"),
      statCard("Kâr / zarar", signedMoney(pnl), "başlangıca göre %" + fmt(pct, 2), pnl >= 0 ? "pos" : "neg"),
      statCard("Kapanan işlem", n, (Number(stt.wins) || 0) + "K / " + (Number(stt.losses) || 0) +
        "L / " + (Number(stt.be) || 0) + "BE", pnl >= 0 ? "pos" : "neg"),
    ].join("");

    var open = openPaperTrades(pp.open || []);
    if (openEl) {
      openEl.innerHTML = open.length ? open.map(function (t) {
        var dec = Number(t.decimals) || 2;
        var f = Number(t.float_usd) || 0;
        var g = ['<div class="pg"><div class="k">Giriş</div><div class="v">' + fmt(t.entry, dec) + '</div></div>'];
        g.push('<div class="pg sl"><div class="k">SL</div><div class="v">' + fmt(t.sl, dec) + '</div></div>');
        (t.tps || []).forEach(function (tp) {
          g.push('<div class="pg tp"><div class="k">' + esc(tp.label) + ' · %' +
            Math.round((Number(tp.portion) || 0) * 100) + ' · ' + fmtR(tp.r) + '</div><div class="v">' +
            fmt(tp.price, dec) + '</div></div>');
        });
        g.push('<div class="pg"><div class="k">Son fiyat</div><div class="v">' +
          (t.cur_price != null ? fmt(t.cur_price, dec) : "—") + '</div></div>');
        g.push('<div class="pg"><div class="k">Yüzen</div><div class="v ' + (f >= 0 ? "pos" : "neg") + '">' +
          signedMoney(f) + '</div></div>');
        var por = Array.isArray(t.portions) ? t.portions : [0.3, 0.4, 0.3];
        var nz = por.slice(0, 3).filter(function (p) { return (Number(p) || 0) > 0.0001; }).length;
        var payTxt = nz > 1
          ? "kısmi paylar sanal (%" + por.slice(0, 3).map(function (p) {
              return Math.round((Number(p) || 0) * 100);
            }).join("/%") + ")"
          : "tek hedef: tüm pozisyon TP1'de kapanır";
        return '<div class="card">' +
          '<div class="card-head"><div><div class="card-meta">' + esc(t.grade || "") + ' · ' +
          esc(t.setup || "") + ' · skor ' + Math.round(Number(t.score) || 0) + '/100</div>' +
          '<div class="card-id">' + esc(t.instrument) + ' · ' + esc(t.dir_label) + ' · ' +
          fmt(t.lots, 2) + ' lot · açılış ' + clockTR(t.created_at) + '</div></div>' +
          '<span class="dir-pill ' + (Number(t.dir) > 0 ? "long" : "short") + '">' +
          (Number(t.dir) > 0 ? "▲ AL" : "▼ SAT") + '</span></div>' +
          '<div class="plan-grid">' + g.join("") + '</div>' +
          '<div class="card-notes"><div class="muted small">Durum: ' + esc(t.status || "") +
          ' · risk ' + money(t.risk_usd) + ' · 1 lot = ' + fmt(t.point_value, 0) +
          ' birim · ' + payTxt + '</div></div>' +
          '</div>';
      }).join("") : '<div class="empty">Açık kâğıt işlem yok — motor kâğıt hesap için yeni bir ' +
        (a.symbols || []).join(", ") + ' sinyali bekliyor (not: piyasa kapalıyken sinyal üretilmez).</div>';
    }

    var evs = (pp.events || []).slice().reverse();
    if (evEl) {
      evEl.innerHTML = evs.length ? evs.map(function (e) {
        var pn = Number(e.pnl) || 0;
        var cls = e.kind === "SL" ? "bad" : (e.kind === "TP1" || e.kind === "TP2" || e.kind === "TP3" ||
          e.kind === "FILLED" ? "good" : "");
        return '<div class="log-item"><b>' + clockTR(e.t) + '</b> · <span class="chip ' + cls + '">' +
          esc(e.kind || "") + '</span>' +
          (e.instrument ? ' <span class="chip">' + esc(e.instrument) + '</span>' : "") +
          (e.price != null ? ' @ ' + fmt(e.price, 2) : "") +
          (pn ? ' · <span class="' + (pn >= 0 ? "pos" : "neg") + '">' + signedMoney(pn) + '</span>' : "") +
          '<div class="muted small">' + esc(e.text || "") + '</div></div>';
      }).join("") : '<div class="empty">Henüz kâğıt işlem olayı yok. İlk sinyal geldiğinde giriş dolumu, ' +
        'TP1/TP2/TP3 ve SL olayları burada ve push bildiriminde görünür.</div>';
    }

    var tr = (pp.trades || []).slice().reverse();
    if (trEl) {
      trEl.innerHTML = tr.length ? tr.map(function (t) {
        var dec = Number(t.decimals) || 2;
        var pn = Number(t.pnl) || 0;
        var r = Number(t.r) || 0;
        return '<div class="res-item ' + (pn > 0 ? "win" : (pn < 0 ? "loss" : "be")) + '">' +
          '<span class="dir-pill ' + (Number(t.dir) > 0 ? "long" : "short") + '">' +
          (Number(t.dir) > 0 ? "▲" : "▼") + '</span>' +
          '<span class="res-name">' + esc(t.instrument) + ' · ' + esc(t.dir_label) + '</span>' +
          '<span class="chip">' + esc(t.grade || "") + '</span>' +
          '<span class="res-px">' + fmt(t.entry, dec) + ' → ' +
          fmt(t.exit != null ? t.exit : t.sl, dec) + '</span>' +
          '<span class="chip ' + (t.status === "SL" ? "bad" : "good") + '">' + esc(t.status || "") + '</span>' +
          '<span class="res-r ' + (pn > 0 ? "pos" : (pn < 0 ? "neg" : "")) + '">' + signedMoney(pn) + '</span>' +
          '<span class="muted small">' + fmtR(r) + ' · ' + fmt(t.duration_h, 1) + ' sa</span>' +
          '</div>';
      }).join("") : '<div class="empty">Henüz kapanan kâğıt işlem yok.</div>';
    }
  }

  /* ---------- kayıp raporları (otopsi) ---------- */
  function renderPostmortems() {
    var st = state.signals || {};
    var pms = st.postmortems || [];
    var lrn = st.learning || {};
    var hint = qs("#pm-hint");
    var el = qs("#postmortems");
    var gl = qs("#pm-guards");
    if (hint) {
      hint.textContent = pms.length
        ? pms.length + " rapor · " + (Number(lrn.losses) || 0) + " kayıp incelendi"
        : "kayıp yok";
    }
    if (el) {
      if (!pms.length) {
        el.innerHTML = '<div class="empty">Henüz stop olan sinyal yok. Stop olunca motor o anın barlarını, ' +
          'haber takvimini, Google News ve Reddit başlıklarını okuyup burada kanıtlı rapor çıkarır ' +
          've çıkan kuralı canlı taramaya uygular.</div>';
      } else {
        el.innerHTML = pms.map(function (p) {
          var dec = Number(p.decimals) || 2;
          var r = Number(p.r) || 0;
          var isLong = Number(p.dir) > 0;
          var causes = (p.causes || []).map(function (c) {
            return '<li><b>' + esc(c.label || "") + '</b> — ' + esc(c.detail || "") + '</li>';
          }).join("");
          var lessons = (p.lessons || []).map(function (s) { return '<li>' + esc(s) + '</li>'; }).join("");
          var news = (p.news || []).map(function (h) {
            return '<div class="log-item"><b>' + clockTR(h.t) + '</b> · ' + esc(h.title || "") +
              (h.source ? ' <span class="chip">' + esc(h.source) + '</span>' : "") + '</div>';
          }).join("");
          var forums = (p.forums || []).map(function (h) {
            return '<div class="log-item"><b>' + clockTR(h.t) + '</b> · ' +
              esc(h.sub || "forum") + ' · ' + esc(h.title || "") + '</div>';
          }).join("");
          var guards = (p.guards || []).map(function (g) {
            return '<li>' + esc(g.why || "") + '</li>';
          }).join("");
          var cf = ((p.metrics || {}).counterfactual || []).filter(function (x) {
            return x && x.survives && x.tp1_bar;
          })[0];
          var cfTxt = cf ? ("Geniş SL testi: " + Number(cf.sl_r).toFixed(2) + "R stop hayatta kalır, TP1'i " +
            cf.tp1_bar + " barda görürdü.") : "";
          var mr = p.metrics || {};
          var extra = [];
          if (mr.risk_atr != null) extra.push("risk " + Number(mr.risk_atr).toFixed(2) + " ATR");
          if (mr.adv3_r != null) extra.push("3 saatte " + Number(mr.adv3_r).toFixed(2) + "R aleyhte");
          if (mr.stopbar_atr != null) extra.push("stop barı " + Number(mr.stopbar_atr).toFixed(2) + " ATR");
          if (mr.day_chg_pct != null) extra.push("gün " + fmtPct(mr.day_chg_pct, 2));
          return '<article class="card">' +
            '<div class="card-head"><div class="card-title">' +
            '<div class="card-name">' + esc(p.name || p.instrument) +
            ' <span class="dir-pill ' + (isLong ? "long" : "short") + '">' + (isLong ? "▲ AL" : "▼ SAT") + '</span> ' +
            '<span class="chip bad">STOP</span></div>' +
            '<div class="card-meta">' + esc(p.grade || "") + ' · Skor ' + Math.round(Number(p.score) || 0) +
            '/100 · ' + esc(p.setup_label || p.setup || "") + '</div>' +
            '<div class="card-id">' + esc(p.instrument || "") + ' · giriş ' + clockTR(p.t_in) +
            ' → stop ' + clockTR(p.t_out) + '</div></div>' +
            '<div class="res-r ' + (r < 0 ? "neg" : "pos") + '" style="font-size:20px;font-weight:700">' +
            fmtR(r) + '</div></div>' +
            '<div class="plan-grid">' +
            '<div class="pg"><div class="k">Giriş</div><div class="v">' + fmt(p.entry, dec) + '</div></div>' +
            '<div class="pg sl"><div class="k">Stop</div><div class="v">' + fmt(p.exit != null ? p.exit : p.sl, dec) + '</div></div>' +
            '<div class="pg"><div class="k">SL seviyesi</div><div class="v">' + fmt(p.sl, dec) + '</div></div>' +
            '</div>' +
            '<div class="card-notes">' +
            (extra.length ? '<div class="note"><div class="note-title">Ölçüm</div>' + esc(extra.join(" · ")) + '</div>' : "") +
            (causes ? '<div class="note warn"><div class="note-title">Neden (kanıt)</div><ul>' + causes + '</ul></div>' : "") +
            (cfTxt ? '<div class="note"><div class="note-title">Geniş SL ölçümü</div>' + esc(cfTxt) + '</div>' : "") +
            (lessons ? '<div class="note"><div class="note-title">Ders</div><ul>' + lessons + '</ul></div>' : "") +
            (guards ? '<div class="note advice"><div class="note-title">Uygulanan kural</div><ul>' + guards + '</ul></div>' : "") +
            ((news || forums) ? '<div class="note"><div class="note-title">İnternet araştırması (o saatlerin başlıkları)</div>' +
              news + forums + '</div>' : "") +
            '</div></article>';
        }).join("");
      }
    }
    if (gl) {
      var gs = lrn.guards || [];
      gl.innerHTML = gs.length ? gs.map(function (g) {
        return '<div class="log-item"><b>' + esc(g.instrument || "") + ' ' +
          (Number(g.dir) > 0 ? "LONG" : "SHORT") + '</b> · ' + esc(g.why || "") +
          ' · bitiş ' + clockTR(g.until) + '</div>';
      }).join("") : '<div class="empty">Aktif öğrenme kuralı yok. Her kayıp raporu kural üretir; ' +
        'süresi dolunca kendiliğinden kalkar.</div>';
    }
  }

  function fmtMoney(x) {
    if (x === null || x === undefined || isNaN(Number(x))) return "—";
    var n = Number(x);
    return (n > 0 ? "+" : "") + fmt(n, 2) + " $";
  }

  function renderBacktest() {
    var bt = state.backtest;
    var el = qs("#backtest");
    if (!el) return;
    if (!bt) {
      el.innerHTML = '<div class="empty">Geçmiş test henüz çalışmadı. Actions → <b>Piyasa Radari Backtest</b> → Run workflow ile başlat.</div>';
      return;
    }
    function card(title, s) {
      if (!s || !s.n) {
        return '<div class="bt-card"><div class="k">' + esc(title) + '</div><div class="v muted">sinyal yok</div></div>';
      }
      var few = s.n < 20 ? ' · <span class="muted">az örnek</span>' : '';
      return '<div class="bt-card"><div class="k">' + esc(title) + ' · ' + s.n + ' sinyal' + few + '</div>' +
        '<div class="v ' + (Number(s.r_sum) >= 0 ? "pos" : "neg") + '">' + fmtR(s.r_sum) +
        ' <small>ort ' + fmtR(s.avg_r) + ' · ' + fmtMoney(s.usd_sum) + ' (0.01 lot)</small></div>' +
        '<div class="bt-sub">Kazanma %' + Math.round((Number(s.win_rate) || 0) * 100) + ' · ' + s.wins + 'K/' + s.losses + 'L' +
        ' · K/Z ' + (s.wl_ratio != null ? Number(s.wl_ratio).toFixed(2) : "—") +
        ' · PF ' + (s.profit_factor != null ? Number(s.profit_factor).toFixed(2) : "—") +
        ' · maxDD ' + fmtR(s.max_dd_r) + '</div>' +
        '<div class="bt-sub muted">$ ort ' + fmtMoney(s.avg_usd) + ' · K ort ' + fmtMoney(s.avg_win_usd) + ' · Z ort ' + fmtMoney(-Math.abs(Number(s.avg_loss_usd) || 0)) +
        (s.after_loss ? ' · kayıp sonrası: n ' + s.after_loss.n + ' · %' + Math.round((Number(s.after_loss.win_rate) || 0) * 100) +
          ' · ort ' + fmtMoney(s.after_loss.avg_usd) : "") + '</div></div>';
    }
    var pol = bt.policy_paper || {};
    var pkeys = Object.keys(pol);
    var polHtml = "";
    if (pkeys.length) {
      var prow = pkeys.map(function (k) {
        var v = (pol[k] || {}).val || {};
        var t = (pol[k] || {}).test || {};
        var tr = (pol[k] || {}).train || {};
        function c(s, f) { return f(s); }
        return '<tr' + (k === bt.policy_best_val ? ' style="font-weight:700"' : "") + '><td>' + esc(k) +
          '</td><td>' + c(tr, function (s) { return fmtMoney(s.avg_usd); }) +
          '</td><td class="' + (Number(v.avg_usd) >= 0 ? "pos" : "neg") + '">' + fmtMoney(v.avg_usd) +
          '</td><td>' + (v.n ? '%' + Math.round(v.win_rate * 100) : "—") +
          '</td><td>' + (v.wl_ratio != null ? Number(v.wl_ratio).toFixed(2) : "—") +
          '</td><td class="' + (Number(t.avg_usd) >= 0 ? "pos" : "neg") + '">' + fmtMoney(t.avg_usd) +
          '</td><td>' + (t.n ? '%' + Math.round(t.win_rate * 100) : "—") +
          '</td><td>' + (t.wl_ratio != null ? Number(t.wl_ratio).toFixed(2) : "—") + '</td></tr>';
      }).join("");
      polHtml = '<div class="panel"><div class="panel-head">Çıkış politikası taraması — XAUUSD 0.01 lot ' +
        '<span class="muted">seçim YALNIZ doğrulama: ' + esc(bt.policy_best_val || "—") + '</span></div>' +
        '<div class="table-wrap" style="border:0"><table class="mini-table"><thead><tr><th>Politika</th><th>Eğit. $</th>' +
        '<th>Doğr. $</th><th>Doğr. %</th><th>Doğr. K/Z</th><th>Test $</th><th>Test %</th><th>Test K/Z</th></tr></thead>' +
        '<tbody>' + prow + '</tbody></table></div></div>';
    }
    var notes = (bt.notes || []).map(function (n) { return '<li>' + esc(n) + '</li>'; }).join("");
    var errs = (bt.errors || []).slice(0, 6).map(function (e) { return '<li class="neg">' + esc(e) + '</li>'; }).join("");
    var per = bt.by_instrument || {};
    var rows = Object.keys(per).sort(function (a, b) { return (Number((per[b] || {}).usd_sum) || 0) - (Number((per[a] || {}).usd_sum) || 0); }).map(function (k) {
      var s = per[k] || {};
      var nr = Number(s.n) || 0;
      return '<tr><td>' + esc(k) + '</td><td>' + nr + '</td>' +
        '<td class="' + (Number(s.win_rate) >= 0.5 ? "pos" : "neg") + '">' + (nr ? fmtPct(Number(s.win_rate) * 100, 0) : "—") + '</td>' +
        '<td class="' + (Number(s.usd_sum) >= 0 ? "pos" : "neg") + '">' + fmtMoney(s.usd_sum) + '</td>' +
        '<td>' + fmtMoney(s.avg_usd) + '</td>' +
        '<td>' + (s.wl_ratio != null ? Number(s.wl_ratio).toFixed(2) : "—") + '</td>' +
        '<td>' + (s.profit_factor != null ? Number(s.profit_factor).toFixed(2) : "—") + '</td></tr>';
    }).join("");
    el.innerHTML = '<div class="bt-grid">' + card("Eğitim (ilk %50)", bt.train) +
      card("Doğrulama (%50–70)", bt.val) + card("Test (son %30)", bt.test) + '</div>' +
      '<div class="muted small">Tüm sonuçlar NET: işlem başına grup maliyeti (spread+komisyon) düşülmüştür; $ değerleri sabit ' +
      (bt.lots_fixed != null ? bt.lots_fixed : 0.01) + ' lot iledir. Bölme walk-forward; politika seçimi yalnız doğrulamada yapılır, test sonucu dürüsttür.</div>' +
      polHtml +
      '<div class="panel"><div class="panel-head">Enstrümana göre <span class="muted">tüm dönem</span></div>' +
      (rows ? '<div class="table-wrap" style="border:0"><table class="mini-table"><thead><tr><th>Enstrüman</th><th>N</th><th>Kazanma</th>' +
        '<th>Net $</th><th>Ort $</th><th>K/Z</th><th>PF</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
            : '<div class="empty">Sinyal yok</div>') + '</div>' +
      '<div class="panel"><div class="panel-head">Notlar</div><ul class="bt-notes">' + notes + errs + '</ul>' +
      '<div class="muted small">Son test: ' + relTime(bt.updated) + ' · süre ' + (bt.duration != null ? bt.duration + " sn" : "—") + '</div></div>';
  }

  function renderRegime() {
    var st = state.signals || {};
    var r = st.market_regime || {};
    var dxy = (r.dxy === null || r.dxy === undefined) ? "—" : Number(r.dxy).toFixed(3);
    var dxyCls = Number(r.dxy_dir) > 0 ? "t-up" : Number(r.dxy_dir) < 0 ? "t-dn" : "t-flat";
    var dxyTxt = Number(r.dxy_dir) > 0 ? "▲ yukarı" : Number(r.dxy_dir) < 0 ? "▼ aşağı" : "• yatay";
    var vix = "—";
    var vixCls = "";
    if (r.vix !== null && r.vix !== undefined) {
      vix = Number(r.vix).toFixed(1);
      if (r.vix_chg !== null && r.vix_chg !== undefined) {
        var ch = Number(r.vix_chg);
        vix += ' <small class="' + (ch > 0 ? "neg" : "pos") + '">' + (ch > 0 ? "+" : "") + ch.toFixed(1) + '%</small>';
      }
      if (Number(r.vix) > 25) vixCls = "neg"; else if (Number(r.vix) < 18) vixCls = "pos";
    }
    var tnx = (r.tnx === null || r.tnx === undefined) ? "—" : Number(r.tnx).toFixed(2) + "%";
    qs("#regime").innerHTML = [
      '<div class="pg"><div class="k">Dolar Endeksi (DXY)</div><div class="v">' + dxy + ' <small class="' + dxyCls + '">' + dxyTxt + '</small></div></div>',
      '<div class="pg"><div class="k">VIX (korku)</div><div class="v ' + vixCls + '">' + vix + '</div></div>',
      '<div class="pg"><div class="k">ABD 10Y faiz</div><div class="v">' + tnx + '</div></div>',
      '<div class="pg"><div class="k">Risk rejimi</div><div class="v">' + esc(r.risk || "—") + '</div></div>',
    ].join("");
  }

  function renderNews() {
    var st = state.signals || {};
    var news = st.news || [];
    var el = qs("#news");
    var nowS = Date.now() / 1000;
    var next = null;
    for (var i = 0; i < news.length; i++) {
      if (Number(news[i].t) > nowS) { next = news[i]; break; }
    }
    var top = "";
    if (next) {
      top = '<div class="news-next"><span class="ccy">SONRAKİ</span>' +
        '<span class="ttl">' + esc(next.title) + ' (' + esc(next.country || "") + ')</span>' +
        '<span class="when" data-until="' + Number(next.t) + '">' + clockTR(next.t) + '</span></div>';
    }
    if (!news.length) {
      el.innerHTML = top + '<div class="empty">24 saat içinde yüksek etkili haber yok ya da takvim henüz alınamadı.</div>';
      return;
    }
    el.innerHTML = top + news.map(function (e) {
      var dt = Number(e.t) - Date.now() / 1000;
      var soon = dt <= 3600 && dt >= -900;
      var high = e.impact === "high";
      return '<div class="news-item ' + (high ? "high" : "") + ' ' + (soon ? "soon" : "") + '">' +
        '<span class="ccy">' + esc(e.country || "") + '</span>' +
        '<span class="ttl" title="' + esc(e.title) + '">' + esc(e.title) + '</span>' +
        '<span class="when">' + clockTR(e.t) + ' · ' + untilText(e.t) + '</span></div>';
    }).join("");
  }

  function renderChartChips() {
    var rows = (state.signals && state.signals.watch) || [];
    var el = qs("#tv-symbols");
    var seen = {};
    var list = [];
    rows.forEach(function (r) {
      if (r.tv && !seen[r.tv]) { seen[r.tv] = true; list.push({ tv: r.tv, label: r.name || r.id }); }
    });
    if (!list.length) { el.innerHTML = ""; return; }
    el.innerHTML = list.map(function (x) {
      return '<button class="chip ' + (state.selected === x.tv ? "on" : "") + '" data-tv="' + esc(x.tv) + '">' + esc(x.label) + '</button>';
    }).join("");
  }

  function updateCountdowns() {
    $$("[data-until]").forEach(function (el) {
      var until = Number(el.getAttribute("data-until"));
      if (!until) return;
      el.textContent = "kalan: " + countdown(until);
    });
  }

  function safe(name, fn) {
    try { fn(); } catch (e) {
      if (window.console && console.warn) console.warn(name, e);
    }
  }

  function render() {
    var st = state.signals;
    if (!st) return;
    safe("durum", renderStatus);
    safe("uyari", renderBanner);
    safe("istatistik", renderStats);
    safe("sinyaller", renderSignals);
    safe("tarayici", renderScanner);
    safe("kirilim nobetcisi", renderBreakouts);
    safe("anlik analiz", renderLiveSelect);
    safe("performans", renderPerf);
    safe("kagit", renderPaper);
    safe("kayip raporlari", renderPostmortems);
    safe("rejim", renderRegime);
    safe("haber", renderNews);
    safe("gecmis test", renderBacktest);
    if (!state.selected) {
      var rows = st.watch || [];
      var xau = rows.filter(function (r) { return r.id === "XAUUSD"; })[0];
      state.selected = (xau && xau.tv) || (rows[0] && rows[0].tv) || CFG.defaultSymbol || null;
    }
    renderChartChips();
    if (!state.settingsInit) { state.settingsInit = true; initSettings(); }
    var nt = st.ntfy || {};
    var key = (nt.server || "https://ntfy.sh") + "|" + (nt.topic || "");
    if (nt.topic && state.sseKey !== key) { state.sseKey = key; connectNtfy(); }
    if (state.selected && !state.chartSymbol) showChart(state.selected);
    var disc = qs("#foot-disclaimer");
    if (disc && st.disclaimer) disc.textContent = st.disclaimer;
    var fl = qs("#foot-links");
    if (fl && fl.getAttribute("data-ver") !== "30") {
      fl.setAttribute("data-ver", "30");
      fl.innerHTML = '<a href="https://github.com/' + OWNER + '/' + REPO + '#readme" target="_blank" rel="noopener">Nasıl çalışır?</a> · ' +
        '<a href="https://github.com/' + OWNER + '/' + REPO + '/actions" target="_blank" rel="noopener">Tarama geçmişi</a> · ' +
        'sürüm 30';
    }
  }

  /* ---------- TradingView ---------- */
  var tvPromise = null;
  function ensureTV() {
    if (window.TradingView && window.TradingView.widget) return Promise.resolve();
    if (tvPromise) return tvPromise;
    tvPromise = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = "https://s3.tradingview.com/tv.js";
      s.async = true;
      s.onload = function () { resolve(); };
      s.onerror = function () { tvPromise = null; reject(new Error("TradingView script yüklenemedi")); };
      document.head.appendChild(s);
    });
    return tvPromise;
  }

  function showChart(symbol) {
    if (!symbol) return;
    state.selected = symbol;
    renderChartChips();
    renderScanner();
    var el = qs("#tv-chart");
    el.innerHTML = '<div class="tv-loading">Grafik yükleniyor…</div>';
    ensureTV().then(function () {
      el.innerHTML = "";
      try {
        new window.TradingView.widget({
          container_id: "tv-chart",
          symbol: symbol,
          interval: "60",
          timezone: "Europe/Istanbul",
          theme: "dark",
          style: "1",
          locale: "tr",
          enable_publishing: false,
          hide_side_toolbar: false,
          allow_symbol_change: true,
          autosize: true,
          backgroundColor: "#0b0f19",
          gridColor: "rgba(148,163,184,0.06)",
          studies: ["MASimple@tv-basicstudies", "RSI@tv-basicstudies"],
        });
        state.chartSymbol = symbol;
      } catch (e) {
        el.innerHTML = '<div class="tv-fail">Grafik oluşturulamadı: ' + esc(String((e && e.message) || e)) + '</div>';
      }
    }).catch(function (e) {
      el.innerHTML = '<div class="tv-fail">TradingView yüklenemedi (' + esc(String((e && e.message) || e)) +
        '). <a href="https://www.tradingview.com/chart/?symbol=' + encodeURIComponent(symbol) +
        '" target="_blank" rel="noopener">TradingView\'da aç</a></div>';
    });
  }

  /* ---------- bildirimler ---------- */
  function toast(title, body, cls) {
    var el = document.createElement("div");
    el.className = "toast " + (cls || "");
    el.innerHTML = "<b>" + esc(title) + "</b>" + esc(body || "");
    var box = qs("#toasts");
    box.appendChild(el);
    while (box.children.length > 4) box.removeChild(box.firstChild);
    setTimeout(function () {
      el.style.opacity = "0";
      el.style.transition = "opacity .4s";
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 450);
    }, 6500);
  }

  function notify(title, body) {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    try {
      new Notification(String(title).slice(0, 80), { body: String(body || "").slice(0, 240), tag: "piyasa-radari" });
    } catch (e) { /* yoksay */ }
  }

  function askNotif() {
    var btn = qs("#btn-bell");
    if (!("Notification" in window)) {
      toast("Tarayıcı bildirimi yok", "Arka plan bildirimi için ntfy uygulamasına abone ol.", "warn");
      return;
    }
    if (Notification.permission === "granted") {
      btn.classList.add("on");
      toast("Bildirimler açık", "Bu cihazda tarayıcı bildirimleri zaten açık.", "ok");
      return;
    }
    Notification.requestPermission().then(function (p) {
      if (p === "granted") {
        btn.classList.add("on");
        notify("Piyasa Radarı", "Bildirimler açık. A+ sinyalde haber vereceğim.");
        toast("Bildirimler açıldı", "A+ sinyalde bu cihazda haber vereceğim.", "ok");
      } else {
        toast("Bildirim izni verilmedi", "Uygulama açıkken bildirim için izin ver ya da ntfy kullan.", "warn");
      }
    });
  }

  function connectNtfy() {
    var st = state.signals || {};
    var nt = st.ntfy || {};
    if (!nt.topic || typeof EventSource === "undefined") return;
    if (state.sse) { try { state.sse.close(); } catch (e) { /* yoksay */ } }
    var server = (nt.server || "https://ntfy.sh").replace(/\/$/, "");
    var url = server + "/" + encodeURIComponent(nt.topic) + "/sse";
    try {
      var es = new EventSource(url);
      state.sse = es;
      es.onmessage = function (ev) {
        var m;
        try { m = JSON.parse(ev.data); } catch (e) { return; }
        if (!m || m.event !== "message") return;
        var title = m.title || "Piyasa Radarı";
        var body = String(m.message || "");
        toast(title, body.split("\n")[0], "ok");
        notify(title, body);
        state.newCount++;
        document.title = "(" + state.newCount + ") Piyasa Radarı";
        setTimeout(function () { refresh(); }, 18000);
        setTimeout(function () { refresh(); }, 60000);
      };
    } catch (e) { /* yoksay */ }
  }

  /* ---------- ayarlar ---------- */
  function initSettings() {
    var ls = localSettings();
    var st = state.signals || {};
    var acc = qs("#in-account");
    var rsk = qs("#in-risk");
    if (acc) acc.value = ls.account || st.account || 10000;
    if (rsk) rsk.value = ls.risk || st.risk_percent || 1;
    renderNtfyBox();
    try {
      if ("Notification" in window && Notification.permission === "granted") qs("#btn-bell").classList.add("on");
    } catch (e) { /* yoksay */ }
  }

  function renderNtfyBox() {
    var st = state.signals || {};
    var nt = st.ntfy || {};
    var server = (nt.server || "https://ntfy.sh").replace(/\/$/, "");
    var topic = nt.topic || "";
    var box = qs("#ntfy-box");
    if (!topic) { box.innerHTML = "ntfy konusu ayarlı değil (config.json → ntfy_topic)."; return; }
    box.innerHTML = '<div>Telefondan anında bildirim için <b>ntfy</b> uygulamasında şu konuya abone ol:</div>' +
      '<div class="mono">' + esc(topic) + '</div>' +
      '<div><a href="' + esc(server + "/" + topic) + '" target="_blank" rel="noopener">' + esc(server + "/" + topic) + '</a></div>' +
      '<div class="muted small">Bildirimler ntfy uygulamasına düşer; bu tarayıcı sayfası ntfy.sh\'yi doğrudan okuyup yazamaz (ntfy.sh başka sitelerin tarayıcıdan yayınlamasını engelliyor). Konu herkese açık bir kanaldır; özel tutmak için config.json içinden değiştir.</div>' +
      '<div class="muted small"><b>Bildirim testi:</b> üstteki düğme GitHub Actions\'ta "Piyasa Radari Test Bildirimi" sayfasını açar → <b>Run workflow</b>\'a bas, test push\'u birkaç saniyede gelir.</div>';
  }

  function saveSettings() {
    var a = Number(qs("#in-account").value);
    var r = Number(qs("#in-risk").value);
    if (!(a > 0) || !(r > 0) || r > 10) {
      toast("Geçersiz değer", "Hesap > 0 ve risk %0,1–10 arası olmalı.", "warn");
      return;
    }
    try {
      localStorage.setItem("radar_account", String(a));
      localStorage.setItem("radar_risk", String(r));
    } catch (e) { /* yoksay */ }
    state.settingsInit = true;
    render();
    toast("Kaydedildi", "Lot hesapları " + a + "$ hesap ve %" + r + " riskle güncellendi.", "ok");
  }

  function testWorkflowUrl() {
    return "https://github.com/" + OWNER + "/" + REPO + "/actions/workflows/test_push.yml";
  }

  function testPush() {
    // ntfy.sh başka sitelerin tarayıcıdan yayınlamasını engeller (403/CORS) →
    // test bildirimi motorun sunucusundan (GitHub Actions) gönderilir.
    var url = testWorkflowUrl();
    try {
      window.open(url, "_blank", "noopener");
    } catch (e) { /* yoksay */ }
    toast("Run workflow'a bas", "GitHub'da 'Run workflow' → test bildirimi birkaç saniyede gelir.", "ok");
    notify("Piyasa Radarı test", "GitHub'da Run workflow'a bas → test bildirimi gelir.");
  }

  /* ---------- bağlama ---------- */
  function bind() {
    qs("#btn-refresh").addEventListener("click", function () {
      refresh(true);
      if (state.view === "reports") loadReports();
    });
    qs("#btn-bell").addEventListener("click", askNotif);
    var mb = qs("#btn-menu");
    if (mb) mb.addEventListener("click", function () {
      var d = qs("#drawer");
      if (d && d.classList.contains("open")) closeDrawer(); else openDrawer();
    });
    var dc = qs("#btn-drawer-close");
    if (dc) dc.addEventListener("click", closeDrawer);
    var ov = qs("#drawer-overlay");
    if (ov) ov.addEventListener("click", closeDrawer);
    $$(".drawer-item").forEach(function (b) {
      b.addEventListener("click", function () {
        setView(b.getAttribute("data-view"), b.getAttribute("data-sec"));
      });
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeDrawer();
    });
    qs("#btn-save").addEventListener("click", saveSettings);
    qs("#btn-test-push").addEventListener("click", testPush);
    qs("#signals").addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("[data-tv]") : null;
      if (!b) return;
      var tv = b.getAttribute("data-tv");
      if (!tv) return;
      showChart(tv);
      var chart = qs("#tv-chart");
      if (chart && chart.scrollIntoView) chart.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    qs("#scanner").addEventListener("click", function (ev) {
      var tr = ev.target.closest ? ev.target.closest("tr[data-tv]") : null;
      if (!tr) return;
      showChart(tr.getAttribute("data-tv"));
      var chart = qs("#tv-chart");
      if (chart && chart.scrollIntoView) chart.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    qs("#tv-symbols").addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("[data-tv]") : null;
      if (!b) return;
      showChart(b.getAttribute("data-tv"));
    });
    var rf = qs("#res-filter");
    if (rf) {
      rf.addEventListener("change", function () {
        state.resFilter = rf.value || "";
        renderPerf();
      });
    }
    var li = qs("#live-inst");
    if (li) li.addEventListener("change", function () { state.liveId = li.value || null; });
    var lbtn = qs("#btn-live-analyze");
    if (lbtn) lbtn.addEventListener("click", analysisNow);
    var lclr = qs("#btn-live-clear");
    if (lclr) lclr.addEventListener("click", function () {
      var el = qs("#live-result");
      if (el) el.innerHTML = "";
    });
    var lr = qs("#live-result");
    if (lr) lr.addEventListener("click", function (ev) {
      var b = ev.target.closest ? ev.target.closest("[data-live-chart]") : null;
      if (!b) return;
      var tv = b.getAttribute("data-live-chart");
      if (!tv) return;
      setView("home", "chart");
      showChart(tv);
    });
    var ph = qs("#live-photo");
    if (ph) ph.addEventListener("change", onPhotoPick);
    var pbtn = qs("#btn-photo-analyze");
    if (pbtn) pbtn.addEventListener("click", analyzePhoto);
    var pclr = qs("#btn-photo-clear");
    if (pclr) pclr.addEventListener("click", clearPhoto);
    var asave = qs("#btn-ai-save");
    if (asave) asave.addEventListener("click", saveAiKey);
    var aprev = qs("#ai-provider");
    if (aprev) aprev.addEventListener("change", renderAiHelp);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) refreshIfStale(2000);
    });
    ["focus", "pageshow", "online"].forEach(function (ev) {
      window.addEventListener(ev, function () { refreshIfStale(3000); });
    });
    ["touchstart", "pointerdown", "scroll"].forEach(function (ev) {
      document.addEventListener(ev, function () { refreshIfStale(8000); }, { passive: true });
    });
    window.addEventListener("resize", function () {
      if (state.perf) drawEquity(state.perf.equity || []);
    });
    var fl = qs("#foot-links");
    if (fl) {
      fl.innerHTML = '<a href="https://github.com/' + esc(OWNER) + '/' + esc(REPO) + '#readme" target="_blank" rel="noopener">Nasıl çalışır?</a> · ' +
        '<a href="https://github.com/' + esc(OWNER) + '/' + esc(REPO) + '/actions" target="_blank" rel="noopener">Tarama geçmişi</a>';
    }
  }

  function init() {
    bind();
    initLiveAI();
    setSection(state.sec);
    refresh();
    // TP/SL olunca panel kendiliğinden tazelensin: 20 sn'de bir + sayfa öne gelince/dokununca
    setInterval(function () { refreshIfStale(9000); }, Math.max(15, Number(CFG.refreshSeconds) || 20) * 1000);
    setInterval(updateCountdowns, 1000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
