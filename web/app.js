(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    snapshot: null,
    results: null,
    selectedField: "serial",
    resultFilter: "all",
    resultQuery: "",
    pollTimer: null,
    lastCameraCode: "",
    lastCameraAt: 0,
    lastScannedSerial: "",
    soundEnabled: localStorage.getItem("tf_sound") !== "off",
    torchOn: false,
  };

  // ---- Audio (Unlocked on User Gesture) + Strong Haptic Feedback ----
  let audioCtx = null;

  function unlockAudio() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      // เล่นเสียงเงียบ 1 sample เพื่อปลดล็อกเสียงบน iOS Safari
      const buf = audioCtx.createBuffer(1, 1, 22050);
      const src = audioCtx.createBufferSource();
      src.buffer = buf;
      src.connect(audioCtx.destination);
      src.start(0);
    } catch (_) {}
  }

  function playTone(freq, startOffset, duration, type = "sine", volume = 0.22) {
    if (!audioCtx) return;
    const now = audioCtx.currentTime + startOffset;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, now);
    gain.gain.setValueAtTime(0.001, now);
    gain.gain.linearRampToValueAtTime(volume, now + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.001, now + duration);
    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start(now);
    osc.stop(now + duration + 0.02);
  }

  function feedbackScan(kind = "ok") {
    // สั่นแจ้งเตือน (Android / อุปกรณ์ที่รองรับ Vibration API)
    try {
      if (navigator.vibrate) {
        if (kind === "tray_full") {
          navigator.vibrate([60, 40, 60, 40, 140]);
        } else if (kind === "ok") {
          navigator.vibrate(55);
        } else {
          navigator.vibrate([100, 50, 100]);
        }
      }
    } catch (_) {}

    if (!state.soundEnabled) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});

      if (kind === "tray_full") {
        // เสียงครบถาด (4 โน้ตสดใส)
        playTone(1046, 0.0, 0.1, "sine", 0.22);
        playTone(1318, 0.09, 0.1, "sine", 0.22);
        playTone(1568, 0.18, 0.1, "sine", 0.22);
        playTone(2093, 0.27, 0.22, "triangle", 0.24);
      } else if (kind === "ok") {
        // เสียงบี๊บเครื่องสแกนบาร์โค้ด 2 โทนคมชัด
        playTone(1480, 0.0, 0.075, "triangle", 0.25);
        playTone(2093, 0.065, 0.11, "sine", 0.25);
      } else {
        // เสียงเตือนซ้ำ / ผิดพลาด 2 จังหวะต่ำ
        playTone(280, 0.0, 0.11, "sawtooth", 0.18);
        playTone(190, 0.13, 0.16, "sawtooth", 0.18);
      }
    } catch (_) {}
  }

  function updateSoundUI() {
    const on = state.soundEnabled;
    $("soundToggleTop").style.opacity = on ? "1" : "0.45";
    const camBtn = $("btnCamSound");
    if (camBtn) {
      camBtn.textContent = on ? "เสียง: เปิด" : "เสียง: ปิด";
      camBtn.classList.toggle("on", on);
    }
  }

  function toggleSound() {
    unlockAudio();
    state.soundEnabled = !state.soundEnabled;
    localStorage.setItem("tf_sound", state.soundEnabled ? "on" : "off");
    updateSoundUI();
    if (state.soundEnabled) feedbackScan("ok");
    toast(state.soundEnabled ? "เปิดเสียงสแกนแล้ว" : "ปิดเสียงสแกนแล้ว");
  }

  $("soundToggleTop").addEventListener("click", toggleSound);
  $("btnCamSound").addEventListener("click", toggleSound);

  // Flash overlay inside camera + banner pulse
  let flashTimer = null;
  function showCameraFlash(ok, badgeText, codeText) {
    const overlay = $("scanFlashOverlay");
    const camBox = $("cameraBox");
    if (!overlay) return;
    $("scanFlashBadge").textContent = badgeText;
    $("scanFlashCode").textContent = codeText || "";
    overlay.classList.remove("show-ok", "show-err");
    void overlay.offsetWidth;
    overlay.classList.add(ok ? "show-ok" : "show-err");
    if (!ok) {
      camBox.classList.remove("shake-err");
      void camBox.offsetWidth;
      camBox.classList.add("shake-err");
    }
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => {
      overlay.classList.remove("show-ok", "show-err");
    }, ok ? 850 : 1200);
  }

  let toastTimer = null;
  function toast(msg, type = "") {
    const el = $("toast");
    el.textContent = msg;
    el.className = `toast show ${type}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---- Theme & Service Worker -------------------------------------
  const MOON_SVG = `<svg class="svg-ico" viewBox="0 0 24 24"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`;
  const SUN_SVG = `<svg class="svg-ico" viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>`;

  function initTheme() {
    const saved = localStorage.getItem("tf_theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    $("themeToggle").innerHTML = saved === "dark" ? SUN_SVG : MOON_SVG;
  }

  $("themeToggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("tf_theme", next);
    $("themeToggle").innerHTML = next === "dark" ? SUN_SVG : MOON_SVG;
  });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/static/sw.js").catch(() => {});
  }

  // ---- Navigation -------------------------------------------------
  function switchTab(name) {
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
    const panel = $(`tab-${name}`);
    if (panel) panel.classList.add("active");
    const btn = document.querySelector(`.nav-btn[data-tab="${name}"]`);
    if (btn) btn.classList.add("active");
    if (name !== "scan") stopCamera();
    if (name === "report") loadResults();
    if (name === "auto") refreshAutoState();
    if (name === "workorder") refreshWorkOrderAll();
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  $("btnGoToRun").addEventListener("click", () => switchTab("run"));

  // ---- Render State Snapshot --------------------------------------
  const BADGE_TH = {
    new: "ใหม่",
    done: "เดิม",
    fail: "Fail",
    not_found: "ไม่พบ",
    error: "พลาด",
  };

  function renderSnapshot(snap) {
    state.snapshot = snap;
    const isMock = snap.auth.mode === "mock";
    $("topbarSub").textContent = `LAN: ${snap.app.lan_ip} · WBS: ${(snap.settings.wbs_filter || []).join(", ") || "ทั้งหมด"}`;

    const chip = $("modeChip");
    chip.textContent = isMock ? "Mock" : snap.auth.logged_in ? snap.auth.username : "Chrome";
    chip.className = `mode-chip ${isMock ? "mock" : "live"}`;

    // Tray Banner + Tray Fill Meter
    const sizes = snap.settings.tray_sizes || { PCB: 24, Radome: 18 };
    const traySize = sizes[snap.settings.tray] || 24;
    const count = snap.batch.count || 0;
    const inCurrentTray = count === 0 ? 0 : ((count - 1) % traySize) + 1;
    const currentTrayNum = count === 0 ? 1 : Math.floor((count - 1) / traySize) + 1;
    const trayPct = Math.round((inCurrentTray / traySize) * 100);

    $("trayNextText").textContent = `TRAY ${snap.batch.next_tray} · ตัวที่ ${snap.batch.next_slot}`;
    $("batchCountNum").textContent = String(count);
    $("trayMeterText").textContent = `TRAY ${currentTrayNum}: ${inCurrentTray} / ${traySize} ตัว (${snap.settings.tray})`;
    $("trayMeterPct").textContent = `${trayPct}%`;
    $("trayMeterFill").style.width = `${trayPct}%`;
    $("trayQuickCta").classList.toggle("hidden", count === 0);
    $("trayQuickHint").textContent = `พร้อมค้นหา ${count} รายการในระบบ MES`;

    $("batchSourceTag").textContent = snap.batch.source || "ชุดใหม่";
    $("batchListMeta").textContent = `${count} ตัว`;
    $("runBatchSummary").textContent = `${count} ตัวในชุด`;
    if ($("autoBatchTag")) $("autoBatchTag").textContent = `${count} Serial จากแท็บสแกน`;
    if ($("autoRunningDot")) $("autoRunningDot").classList.toggle("show", Boolean(snap.auto_running));

    // Tray Switcher
    const trayWrap = $("traySegmented");
    trayWrap.innerHTML = Object.entries(sizes)
      .map(([name, n]) => {
        const active = name === snap.settings.tray ? "active" : "";
        return `<button type="button" class="${active}" data-tray="${escapeHtml(name)}">${escapeHtml(name)} (${n})</button>`;
      })
      .join("");
    trayWrap.querySelectorAll("button").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          const updated = await api("/api/settings", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tray: b.dataset.tray }),
          });
          renderSnapshot(updated);
        } catch (err) {
          toast(err.message, "err");
        }
      });
    });

    // Batch List
    const listEl = $("batchList");
    if (!snap.batch.items.length) {
      listEl.innerHTML = `<div class="empty-state">ยังไม่มีรายการ — กด "เปิดกล้องสแกนสด" วางเลข หรืออัปโหลด .txt เพื่อเริ่มต้น</div>`;
    } else {
      listEl.innerHTML = snap.batch.items
        .slice()
        .reverse()
        .map((item) => {
          const latestCls = item.number === state.lastScannedSerial ? "latest-hit" : "";
          return `
          <div class="serial-row ${latestCls}">
            <div class="serial-left">
              <span class="slot-tag">T${item.tray}-${String(item.slot).padStart(2, "0")}</span>
              <span class="serial-code">${escapeHtml(item.number)}</span>
            </div>
            <span class="badge ${item.status}">${BADGE_TH[item.status] || item.status}</span>
          </div>`;
        })
        .join("");
    }

    // Run Controls & Job Status
    const job = snap.job;
    $("runningDot").classList.toggle("show", Boolean(job.running));
    $("btnStartSearch").disabled = Boolean(job.running);
    $("btnStopSearch").disabled = !job.running;
    $("jobMessage").textContent = job.message || "พร้อมใช้งาน";
    const pct = job.total > 0 ? Math.round((job.done / job.total) * 100) : 0;
    $("jobPercent").textContent = `${pct}%`;
    $("jobProgressFill").style.width = `${pct}%`;
    $("statOk").textContent = String(job.ok || 0);
    $("statNotFound").textContent = String(job.not_found || 0);
    $("statFailed").textContent = String(job.failed || 0);

    const logEl = $("logFeed");
    if (!job.logs || !job.logs.length) {
      logEl.textContent = "ยังไม่มีบันทึกการทำงาน";
    } else {
      logEl.innerHTML = job.logs
        .map((l) => `<div class="log-line ${l.level}">[${l.time}] ${escapeHtml(l.message)}</div>`)
        .join("");
      logEl.scrollTop = logEl.scrollHeight;
    }

    // KPIs
    renderKpis(snap.kpis);

    // Process dropdown
    const procSel = $("exportProcessSelect");
    const prevProc = procSel.value;
    procSel.innerHTML =
      `<option value="">ทุก PROCESS (เต็ม)</option>` +
      (snap.processes || [])
        .map((p) => `<option value="${escapeHtml(p)}">เจาะดู: ${escapeHtml(p)}</option>`)
        .join("");
    if ([...procSel.options].some((o) => o.value === prevProc)) procSel.value = prevProc;

    // Settings Form
    const activeEl = document.activeElement;
    if (activeEl?.id !== "loginUser") $("loginUser").value = snap.auth.username || "";
    const authTag = $("authStatusTag");
    if (isMock) {
      authTag.textContent = "โหมดทดสอบ (Mock)";
      authTag.className = "badge warn";
    } else if (snap.auth.logged_in) {
      authTag.textContent = `ล็อกอินแล้ว: ${snap.auth.username}`;
      authTag.className = "badge pass";
    } else {
      authTag.textContent = "ยังไม่ล็อกอิน";
      authTag.className = "badge warn";
    }

    const setIfIdle = (id, val) => {
      if (document.activeElement?.id !== id) $(id).value = val;
    };
    setIfIdle("cfgUrl", snap.settings.trace_url || "");
    setIfIdle("cfgWbs", (snap.settings.wbs_filter || []).join(", "));
    setIfIdle("cfgDays", snap.settings.days_back ?? 180);
    setIfIdle("cfgDelay", snap.settings.delay_seconds ?? 0.5);
    setIfIdle("cfgRetries", snap.settings.max_retries ?? 2);
    setIfIdle("cfgTimeout", snap.settings.timeout_seconds ?? 30);
    setIfIdle(
      "cfgTrays",
      Object.entries(sizes)
        .map(([k, v]) => `${k}=${v}`)
        .join(", ")
    );
    $("headlessToggle").checked = Boolean(snap.settings.headless_search);
    $("researchModeSelect").value = snap.settings.research_mode || "new";
    state.selectedField = snap.settings.search_field || "serial";
    document.querySelectorAll("#fieldSegmented button").forEach((b) => {
      b.classList.toggle("active", b.dataset.field === state.selectedField);
    });

    const ds = snap.db_stats || {};
    $("dbStatsTag").textContent = `สำเร็จ ${ds.searched || 0} · ไม่พบ ${ds.not_found || 0} · ${ds.models || 0} Model`;

    if (job.running && !state.pollTimer) {
      state.pollTimer = setInterval(pollJob, 900);
    } else if (!job.running && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      loadResults();
    }
  }

  function renderKpis(k) {
    if (!k) return;
    $("kpiSerials").textContent = (k.serials || 0).toLocaleString();
    $("kpiModels").textContent = `${k.models || 0} Model · ${k.trackings || 0} Tracking`;
    $("kpiFpy").textContent = k.serials ? `${(k.fpy * 100).toFixed(1)}%` : "-";
    $("kpiPassCount").textContent = `ผ่านรอบแรก ${(k.pass_serials || 0).toLocaleString()} ตัว`;
    $("kpiFail").textContent = (k.fail_serials || 0).toLocaleString();
    $("kpiFailEvents").textContent = `Fail สะสม ${(k.fail_events || 0).toLocaleString()} ครั้ง`;
    const alerts = (k.odd_count || 0) + (k.missing_count || 0);
    $("kpiAlerts").textContent = alerts.toLocaleString();
    $("kpiAlertDetail").textContent = `หลุดชุด ${k.odd_count || 0} · ไม่พบ ${k.missing_count || 0}`;
    $("btnQuickRecheckFail").classList.toggle("hidden", !(k.fail_serials > 0 && state.snapshot?.batch?.count > 0));
  }

  async function refreshState() {
    try {
      const snap = await api("/api/state");
      renderSnapshot(snap);
    } catch (err) {
      toast(`เชื่อมต่อเซิร์ฟเวอร์ไม่ได้: ${err.message}`, "err");
    }
  }

  async function pollJob() {
    try {
      const snap = await api("/api/search/status");
      renderSnapshot(snap);
    } catch (_) {}
  }

  // ---- Scan & Batch Actions ---------------------------------------
  let lastLiveScanResult = null;

  async function runLiveWebScan(val, fromCamera = false) {
    const card = $("liveScanCard");
    const badge = $("liveScanBadge");
    const snEl = $("liveScanSerial");
    const metaEl = $("liveScanMeta");
    const noteEl = $("liveScanNote");
    const histBtn = $("btnLiveOpenHistory");
    if (card) {
      card.classList.remove("hidden");
      card.style.background = "#f0f9ff";
      card.style.borderColor = "#bae6fd";
      badge.textContent = "🔄 กำลังค้นหาและเปิดหน้าเว็บ MES...";
      snEl.textContent = val;
      metaEl.textContent = "";
      noteEl.textContent = "";
      histBtn.classList.add("hidden");
    }
    try {
      const res = await api("/api/realtime/open-web", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: val, field: "serial", open_web: true }),
      });
      lastLiveScanResult = res;
      const found = !!res.found;
      const verdict = res.verdict || (found ? "PASS" : "NOT_FOUND");
      feedbackScan(found && verdict === "PASS" ? "ok" : "warn");
      if (card) {
        if (!found) {
          card.style.background = "#fffbeb";
          card.style.borderColor = "#fde68a";
          badge.textContent = "⚠ ไม่พบข้อมูล";
        } else if (verdict === "FAIL") {
          card.style.background = "#fef2f2";
          card.style.borderColor = "#fecaca";
          badge.textContent = `❌ FAIL (สะสม ${res.fail_count || 0} ครั้ง)`;
        } else {
          card.style.background = "#ecfdf5";
          card.style.borderColor = "#a7f3d0";
          badge.textContent = "✅ PASS";
        }
        snEl.textContent = val;
        metaEl.textContent = found
          ? `Model: ${res.model || "-"} · Tracking: ${res.tracking || "-"} · ล่าสุด: ${res.latest_process || "-"} (${res.process_count || 0} Process)`
          : (res.note || "ไม่พบข้อมูลในระบบ");
        noteEl.textContent = res.web_opened
          ? "🌐 เปิดหน้าเว็บ MES บน Chrome จอคอมแล้ว"
          : (res.source === "mock" ? "🧪 โหมดทดสอบ (Mock)" : "");
        if (found && res.item) {
          histBtn.classList.remove("hidden");
        }
      }
      if (fromCamera) {
        showCameraFlash(found && verdict === "PASS", `${verdict} · เปิดเว็บแล้ว`, val);
      } else {
        toast(`${val}: ${verdict}`, found && verdict === "PASS" ? "ok" : "err");
      }
      $("scanInput").value = "";
      if (!fromCamera) $("scanInput").focus();
    } catch (err) {
      feedbackScan("err");
      if (card) {
        card.style.background = "#fef2f2";
        card.style.borderColor = "#fecaca";
        badge.textContent = "❌ เปิดเว็บไม่สำเร็จ";
        noteEl.textContent = err.message;
      }
      toast(err.message, "err");
    }
  }

  if ($("btnLiveOpenPc")) {
    $("btnLiveOpenPc").addEventListener("click", () => {
      if (lastLiveScanResult?.value) {
        runLiveWebScan(lastLiveScanResult.value, false);
      }
    });
  }
  if ($("btnLiveOpenHistory")) {
    $("btnLiveOpenHistory").addEventListener("click", () => {
      if (lastLiveScanResult?.item && typeof openHistorySheet === "function") {
        openHistorySheet(lastLiveScanResult.item);
      }
    });
  }
  if ($("chkLiveWebScan")) {
    $("chkLiveWebScan").addEventListener("change", (e) => {
      const btn = $("btnScanAdd");
      if (btn) btn.textContent = e.target.checked ? "เปิดเว็บ" : "เพิ่ม";
    });
  }

  async function submitScan(rawValue, fromCamera = false) {
    const val = String(rawValue || "").trim();
    if (!val) return;
    if ($("chkLiveWebScan")?.checked) {
      return runLiveWebScan(val, fromCamera);
    }
    try {
      const res = await api("/api/batch/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: val }),
      });
      state.lastScannedSerial = val;

      const sizes = state.snapshot?.settings?.tray_sizes || { PCB: 24, Radome: 18 };
      const traySize = sizes[state.snapshot?.settings?.tray] || 24;
      const trayFull = res.slot === traySize;

      feedbackScan(trayFull ? "tray_full" : "ok");
      const banner = $("trayBanner");
      banner.classList.remove("pulse-ok");
      void banner.offsetWidth;
      banner.classList.add("pulse-ok");

      if (fromCamera) {
        showCameraFlash(
          true,
          trayFull ? `ครบถาด TRAY ${res.tray} แล้ว! (${res.slot}/${traySize})` : `บันทึก TRAY ${res.tray} · ตัวที่ ${res.slot}`,
          val
        );
      }
      toast(
        trayFull ? `ครบถาด TRAY ${res.tray} (${traySize} ตัว) แล้ว!` : `บันทึก TRAY ${res.tray} ตัวที่ ${res.slot}`,
        "ok"
      );
      $("scanInput").value = "";
      await refreshState();
    } catch (err) {
      feedbackScan("err");
      if (fromCamera) {
        showCameraFlash(false, err.message, val);
      }
      toast(err.message, "err");
    }
  }

  $("btnScanAdd").addEventListener("click", () => {
    unlockAudio();
    submitScan($("scanInput").value, false);
  });
  $("scanInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      unlockAudio();
      submitScan($("scanInput").value, false);
    }
  });

  $("btnUndo").addEventListener("click", async () => {
    try {
      const res = await api("/api/batch/undo", { method: "POST" });
      state.lastScannedSerial = "";
      toast(`ลบ ${res.removed} ออกแล้ว`, "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnBatchClear").addEventListener("click", async () => {
    if (!confirm("เริ่มชุดรายการใหม่ใช่ไหม? (ข้อมูลเก่าในฐานข้อมูลยังไม่หาย)")) return;
    await api("/api/batch/clear", { method: "POST" });
    state.lastScannedSerial = "";
    toast("เริ่มชุดใหม่แล้ว");
    await refreshState();
  });

  // Paste sheet
  $("btnOpenPaste").addEventListener("click", () => {
    $("pasteTextarea").value = "";
    $("pasteSheet").classList.add("open");
    $("pasteTextarea").focus();
  });
  $("btnClosePaste").addEventListener("click", () => $("pasteSheet").classList.remove("open"));
  $("pasteSheet").addEventListener("click", (e) => {
    if (e.target === $("pasteSheet")) $("pasteSheet").classList.remove("open");
  });
  $("btnApplyPaste").addEventListener("click", async () => {
    try {
      const res = await api("/api/batch/paste", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: $("pasteTextarea").value }),
      });
      $("pasteSheet").classList.remove("open");
      toast(`นำเข้า ${res.count} เลข (ตัดซ้ำ ${res.duplicates})`, "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Upload .txt
  $("fileUploadInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api("/api/batch/upload", { method: "POST", body: fd });
      toast(`อัปโหลด ${res.count} เลขเรียบร้อย`, "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ---- Pro Camera Scanner (Android Chrome + iPhone Safari + Torch + Beep + Vibrate) ----
  let html5Scanner = null;
  let cameraOpen = false;
  const CAM_BTN_OPEN_HTML = `<svg class="svg-ico" viewBox="0 0 24 24"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg><span>เปิดกล้องสแกนสด</span>`;
  const CAM_BTN_CLOSE_HTML = `<svg class="svg-ico" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/></svg><span>ปิดกล้อง</span>`;

  async function stopCamera() {
    cameraOpen = false;
    state.torchOn = false;
    $("btnCamTorch").classList.add("hidden");
    $("btnCamTorch").classList.remove("on");
    $("scanLaserWrap").classList.add("hidden");
    if (html5Scanner) {
      try {
        if (html5Scanner.isScanning) {
          await html5Scanner.stop();
        }
        await html5Scanner.clear();
      } catch (_) {}
      html5Scanner = null;
    }
    $("cameraBox").classList.remove("open");
    $("btnCamera").classList.remove("active");
    $("btnCamera").innerHTML = CAM_BTN_OPEN_HTML;
  }

  $("btnCameraClose").addEventListener("click", () => stopCamera());

  $("btnCamTorch").addEventListener("click", async () => {
    if (!html5Scanner || !cameraOpen) return;
    try {
      state.torchOn = !state.torchOn;
      await html5Scanner.applyVideoConstraints({
        advanced: [{ torch: state.torchOn }],
      });
      $("btnCamTorch").classList.toggle("on", state.torchOn);
      $("btnCamTorch").textContent = state.torchOn ? "ไฟฉาย: เปิด" : "ไฟฉาย";
    } catch (_) {
      state.torchOn = false;
      toast("เครื่องนี้ไม่รองรับการเปิดไฟฉายผ่านเบราว์เซอร์", "err");
    }
  });

  $("btnCamera").addEventListener("click", async () => {
    unlockAudio(); // ปลดล็อกเสียงบี๊บทันทีในจังหวะแตะปุ่ม!
    if (cameraOpen) {
      await stopCamera();
      return;
    }

    const isSecure =
      window.isSecureContext ||
      location.hostname === "localhost" ||
      location.hostname === "127.0.0.1";

    if (!isSecure || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      $("camStatusText").textContent = "ต้องการ HTTPS";
      $("cameraHint").innerHTML =
        "<strong>เปิดกล้องสดไม่ได้เพราะเชื่อมผ่าน HTTP ธรรมดา</strong><br/>" +
        "• ใช้ปุ่ม <strong>ถ่ายรูปสแกน</strong> ด้านบนได้ทันที<br/>" +
        "• หรือรันบน PC ด้วย <code>python web_server.py --https</code> แล้วเปิดลิงก์ <code>https://...</code>";
      $("cameraBox").classList.add("open");
      toast("ต้องเปิดผ่าน HTTPS สำหรับกล้องสด (หรือกด 'ถ่ายรูปสแกน' แทนได้)", "err");
      return;
    }

    if (typeof window.Html5Qrcode === "undefined") {
      toast("โหลดตัวอ่านบาร์โค้ดไม่สำเร็จ กรุณารีเฟรชหน้าเว็บ", "err");
      return;
    }

    try {
      $("cameraBox").classList.add("open");
      $("camStatusText").textContent = "กำลังเปิดกล้อง...";
      $("cameraHint").textContent = "กรุณากดอนุญาต (Allow) เพื่อเปิดกล้องหลังสำหรับสแกนบาร์โค้ด";
      $("btnCamera").classList.add("active");
      $("btnCamera").innerHTML = CAM_BTN_CLOSE_HTML;
      cameraOpen = true;

      html5Scanner = new window.Html5Qrcode("qrReader", { verbose: false });
      const formats = window.Html5QrcodeSupportedFormats
        ? [
            window.Html5QrcodeSupportedFormats.CODE_128,
            window.Html5QrcodeSupportedFormats.CODE_39,
            window.Html5QrcodeSupportedFormats.QR_CODE,
            window.Html5QrcodeSupportedFormats.DATA_MATRIX,
            window.Html5QrcodeSupportedFormats.EAN_13,
            window.Html5QrcodeSupportedFormats.EAN_8,
            window.Html5QrcodeSupportedFormats.PDF_417,
            window.Html5QrcodeSupportedFormats.ITF,
          ]
        : undefined;

      await html5Scanner.start(
        { facingMode: "environment" },
        {
          fps: 12,
          qrbox: { width: 265, height: 135 },
          aspectRatio: 1.333,
          formatsToSupport: formats,
        },
        async (decodedText) => {
          const val = String(decodedText || "").trim();
          const now = Date.now();
          if (val && (val !== state.lastCameraCode || now - state.lastCameraAt > 2000)) {
            state.lastCameraCode = val;
            state.lastCameraAt = now;
            await submitScan(val, true);
          }
        },
        () => {}
      );

      $("camStatusText").textContent = "พร้อมสแกน";
      $("scanLaserWrap").classList.remove("hidden");
      $("cameraHint").textContent = "เล็งบาร์โค้ด / QR / DataMatrix ในกรอบ — สแกนติดจะมีเสียงบี๊บ + จอสั่น + แถบเขียวทันที";

      // เช็คว่ากล้องรองรับไฟฉายหรือไม่
      try {
        const caps = html5Scanner.getRunningTrackCameraCapabilities?.();
        if (caps && caps.torchFeature && caps.torchFeature().isSupported()) {
          $("btnCamTorch").classList.remove("hidden");
        }
      } catch (_) {}
    } catch (err) {
      await stopCamera();
      $("camStatusText").textContent = "เปิดกล้องไม่สำเร็จ";
      $("cameraHint").textContent = `เปิดกล้องไม่สำเร็จ: ${err?.message || err} (ลองใช้ปุ่ม 'ถ่ายรูปสแกน' แทนได้)`;
      $("cameraBox").classList.add("open");
      toast("เปิดกล้องสดไม่ได้ — ลองใช้ปุ่ม 'ถ่ายรูปสแกน' แทน", "err");
    }
  });

  // ถ่ายรูปสแกนด้วยกล้องระบบ (ทำงานได้ทั้ง Android/iPhone แม้ผ่าน HTTP)
  $("photoScanInput").addEventListener("change", async (e) => {
    unlockAudio();
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    toast("กำลังอ่านบาร์โค้ดจากรูปถ่าย...");
    try {
      let decoded = "";
      if ("BarcodeDetector" in window) {
        try {
          const bmp = await createImageBitmap(file);
          const det = new window.BarcodeDetector({
            formats: ["code_128", "code_39", "qr_code", "data_matrix", "ean_13", "ean_8", "pdf417"],
          });
          const found = await det.detect(bmp);
          if (found.length) decoded = (found[0].rawValue || "").trim();
        } catch (_) {}
      }
      if (!decoded && typeof window.Html5Qrcode !== "undefined") {
        const tmpId = "photoDecodeHidden";
        let host = $(tmpId);
        if (!host) {
          host = document.createElement("div");
          host.id = tmpId;
          host.className = "hidden";
          document.body.appendChild(host);
        }
        const reader = new window.Html5Qrcode(tmpId, { verbose: false });
        try {
          decoded = String(await reader.scanFile(file, false)).trim();
        } finally {
          try {
            reader.clear();
          } catch (_) {}
        }
      }
      if (!decoded) {
        feedbackScan("err");
        toast("อ่านบาร์โค้ดจากรูปไม่เจอ — ลองถ่ายใกล้ขึ้นและให้โฟกัสชัด", "err");
        return;
      }
      await submitScan(decoded, false);
    } catch (_) {
      feedbackScan("err");
      toast("อ่านบาร์โค้ดจากรูปไม่เจอ — ลองถ่ายให้ชัดและแสงพอ", "err");
    }
  });

  // ---- Search Run Actions -----------------------------------------
  document.querySelectorAll("#fieldSegmented button").forEach((b) => {
    b.addEventListener("click", () => {
      state.selectedField = b.dataset.field;
      document.querySelectorAll("#fieldSegmented button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
    });
  });

  async function triggerSearch(overrideMode = null) {
    try {
      const res = await api("/api/search/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          field: state.selectedField,
          research_mode: overrideMode || $("researchModeSelect").value,
          headless_search: $("headlessToggle").checked,
        }),
      });
      toast(res.started ? `เริ่มค้นหา ${res.pending} รายการ` : res.message, "ok");
      await refreshState();
      if (overrideMode) switchTab("run");
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("btnStartSearch").addEventListener("click", () => triggerSearch(null));
  $("btnQuickRecheckFail").addEventListener("click", () => triggerSearch("fail"));

  $("btnStopSearch").addEventListener("click", async () => {
    try {
      await api("/api/search/stop", { method: "POST" });
      toast("กำลังหยุดการค้นหา...");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ---- Results & Exports ------------------------------------------
  async function loadResults() {
    const scope = $("exportScopeSelect").value;
    try {
      const data = await api(`/api/results?scope=${encodeURIComponent(scope)}`);
      state.results = data;
      renderKpis(data.kpis);
      renderResultsList();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function renderResultsList() {
    const data = state.results;
    const wrap = $("resultsList");
    if (!data) return;
    const q = state.resultQuery.trim().toLowerCase();

    if (state.resultFilter === "missing") {
      let items = data.missing || [];
      if (q) items = items.filter((m) => String(m.number).toLowerCase().includes(q));
      $("resultsCountTag").textContent = `${items.length} รายการ`;
      if (!items.length) {
        wrap.innerHTML = `<div class="empty-state">ไม่มีรายการที่ไม่พบข้อมูลหรือผิดพลาด</div>`;
        return;
      }
      wrap.innerHTML = items
        .map(
          (m) => `
          <div class="result-card">
            <div class="result-card-top">
              <span class="serial-code">${escapeHtml(m.number)}</span>
              <span class="badge warn">${escapeHtml(m.status)}</span>
            </div>
            <div class="result-meta">
              ${m.tray ? `<span>TRAY ${m.tray} ตัวที่ ${m.slot}</span>` : ""}
              <span>${escapeHtml(m.note || "ไม่พบในระบบ")}</span>
            </div>
          </div>`
        )
        .join("");
      return;
    }

    let items = data.serials || [];
    if (state.resultFilter === "fail") items = items.filter((s) => s.ever_failed);
    if (state.resultFilter === "odd") items = items.filter((s) => s.is_odd);
    if (q) {
      items = items.filter(
        (s) =>
          String(s.serial).toLowerCase().includes(q) ||
          String(s.model).toLowerCase().includes(q) ||
          String(s.tracking).toLowerCase().includes(q)
      );
    }
    $("resultsCountTag").textContent = `${items.length} รายการ · แตะเพื่อดู History`;

    if (!items.length) {
      wrap.innerHTML = `<div class="empty-state">ไม่พบรายการตามตัวกรองนี้</div>`;
      return;
    }
    wrap.innerHTML = items
      .map((s) => {
        const statusBadge = s.latest_fail
          ? `<span class="badge fail">ยัง Fail</span>`
          : s.ever_failed
          ? `<span class="badge warn">เคย Fail → Pass</span>`
          : `<span class="badge pass">Pass</span>`;
        const oddTag = s.is_odd ? `<span class="badge fail">หลุดชุด</span>` : "";
        return `
          <div class="result-card" data-sn="${escapeHtml(s.serial)}">
            <div class="result-card-top">
              <span class="serial-code">${escapeHtml(s.serial)}</span>
              <div style="display:flex;gap:4px;">${oddTag}${statusBadge}</div>
            </div>
            <div class="result-meta">
              ${s.tray ? `<span>T${s.tray}-${String(s.slot).padStart(2, "0")}</span>` : ""}
              <span>MODEL: ${escapeHtml(s.model || "-")}</span>
              <span>TRK: ${escapeHtml(s.tracking || "-")}</span>
              <span>${s.history_count} ครั้ง</span>
            </div>
          </div>`;
      })
      .join("");

    wrap.querySelectorAll(".result-card[data-sn]").forEach((card) => {
      card.addEventListener("click", () => {
        const sn = card.dataset.sn;
        const item = (data.serials || []).find((x) => x.serial === sn);
        if (item) openHistorySheet(item);
      });
    });
  }

  function openHistorySheet(item) {
    $("historyTitle").textContent = item.serial;
    $("historySub").textContent =
      (item.tray ? `TRAY ${item.tray} ตัวที่ ${item.slot} · ` : "") +
      `MODEL ${item.model || "-"} · TRACKING ${item.tracking || "-"}`;
    const list = $("historyList");
    if (!item.processes || !item.processes.length) {
      list.innerHTML = `<div class="empty-state">ยังไม่มีประวัติ History S/N</div>`;
    } else {
      list.innerHTML = item.processes
        .map((p) => {
          const cls = p.latest.toLowerCase() === "pass" ? "pass" : p.latest.toLowerCase() === "fail" ? "fail" : "warn";
          return `
            <div class="proc-item">
              <div class="proc-item-head">
                <span>${escapeHtml(p.process)} (${p.entries} ครั้ง)</span>
                <span class="badge ${cls}">${escapeHtml(p.latest)}</span>
              </div>
              <div class="proc-seq">${escapeHtml(p.sequence)}</div>
              ${p.symptom || p.station ? `<div class="proc-extra">${p.symptom ? `อาการ: ${escapeHtml(p.symptom)} · ` : ""}Station: ${escapeHtml(p.station || "-")}</div>` : ""}
            </div>`;
        })
        .join("");
    }
    $("historySheet").classList.add("open");
  }

  $("btnCloseHistory").addEventListener("click", () => $("historySheet").classList.remove("open"));
  $("historySheet").addEventListener("click", (e) => {
    if (e.target === $("historySheet")) $("historySheet").classList.remove("open");
  });

  $("resultSearchInput").addEventListener("input", (e) => {
    state.resultQuery = e.target.value || "";
    renderResultsList();
  });

  document.querySelectorAll("#resultFilterSeg button").forEach((b) => {
    b.addEventListener("click", () => {
      state.resultFilter = b.dataset.filter;
      document.querySelectorAll("#resultFilterSeg button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      renderResultsList();
    });
  });

  $("exportScopeSelect").addEventListener("change", loadResults);
  $("btnRefreshResults").addEventListener("click", loadResults);

  $("btnDownloadExcel").addEventListener("click", () => {
    const scope = $("exportScopeSelect").value;
    const proc = $("exportProcessSelect").value;
    window.location.href = `/api/export/excel?scope=${encodeURIComponent(scope)}&process=${encodeURIComponent(proc)}`;
  });
  $("btnDownloadCsv").addEventListener("click", () => {
    const scope = $("exportScopeSelect").value;
    window.location.href = `/api/export/csv?scope=${encodeURIComponent(scope)}`;
  });
  $("btnDownloadSerials").addEventListener("click", () => {
    const scope = $("exportScopeSelect").value;
    window.location.href = `/api/export/serials?scope=${encodeURIComponent(scope)}`;
  });

  // ---- Auth & Settings --------------------------------------------
  $("btnLoginMes").addEventListener("click", async () => {
    const btn = $("btnLoginMes");
    btn.disabled = true;
    btn.textContent = "กำลังตรวจสอบ...";
    try {
      await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: $("loginUser").value.trim(),
          password: $("loginPass").value,
          mock_mode: false,
        }),
      });
      $("loginPass").value = "";
      toast("เข้าสู่ระบบ MES สำเร็จ", "ok");
      await refreshState();
    } catch (err) {
      toast(`เข้าสู่ระบบไม่สำเร็จ: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "เข้าสู่ระบบจริง";
    }
  });

  $("btnUseMock").addEventListener("click", async () => {
    try {
      await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mock_mode: true }),
      });
      toast("เปลี่ยนเป็นโหมดทดสอบ (Mock) แล้ว", "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnSaveSettings").addEventListener("click", async () => {
    try {
      const updated = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          trace_url: $("cfgUrl").value.trim(),
          wbs_filter: $("cfgWbs").value,
          days_back: Number($("cfgDays").value),
          delay_seconds: Number($("cfgDelay").value),
          max_retries: Number($("cfgRetries").value),
          timeout_seconds: Number($("cfgTimeout").value),
          tray_sizes: $("cfgTrays").value,
        }),
      });
      renderSnapshot(updated);
      toast("บันทึกการตั้งค่าแล้ว", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnClearDb").addEventListener("click", async () => {
    if (!confirm("ต้องการสำรองฐานข้อมูลไว้ใน Backups แล้วล้าง tracking.db ใช่ไหม?")) return;
    try {
      const res = await api("/api/db/clear", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ backup: true }),
      });
      toast(`ล้าง DB แล้ว (สำรอง: ${res.backup})`, "ok");
      await refreshState();
      await loadResults();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ---- Auto SIIX (4 โหมด) -----------------------------------------
  const autoState = {
    mode: "trace",
    optionsLoaded: false,
    pollTimer: null,
  };

  function setAutoMode(mode) {
    autoState.mode = mode;
    document.querySelectorAll("#autoModeSeg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.amode === mode);
    });
    $("autoFormTrace").classList.toggle("hidden", mode !== "trace");
    $("autoFormRework").classList.toggle("hidden", mode !== "rework");
    $("autoFormCancel").classList.toggle("hidden", mode !== "cancel");
    $("autoFormAnalysis").classList.toggle("hidden", mode !== "analysis");
  }

  document.querySelectorAll("#autoModeSeg button").forEach((b) => {
    b.addEventListener("click", () => setAutoMode(b.dataset.amode));
  });

  function fillSelect(el, items, defaultVal) {
    el.innerHTML = items
      .map((v) => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`)
      .join("");
    if (defaultVal && items.includes(defaultVal)) {
      el.value = defaultVal;
    }
  }

  function renderAutoState(data) {
    if (!data) return;
    if (!autoState.optionsLoaded) {
      const procs = [data.proc_from_web, ...(data.default_processes || [])];
      fillSelect($("autoTraceJudge"), procs, data.proc_from_web);
      fillSelect($("autoCancelProc"), procs, data.proc_from_web);
      fillSelect($("autoRwDefect"), data.defect_options || [], data.default_defect);
      fillSelect($("autoRwAction"), data.action_options || [], data.default_action);
      if (data.default_error_msg) $("autoRwErr").value = data.default_error_msg;
      autoState.optionsLoaded = true;
    }

    $("autoBatchTag").textContent = `${data.batch_count || 0} Serial จากแท็บสแกน`;
    const job = data.job || {};
    const running = Boolean(job.running);
    $("autoRunningDot").classList.toggle("show", running);
    $("btnAutoStart").disabled = running;
    $("btnAutoStop").disabled = !running;
    $("btnAutoEmergency").disabled = !running;

    const total = job.total || 0;
    const done = job.done || 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : running ? 15 : 0;
    $("autoPercent").textContent = `${pct}%`;
    $("autoProgressFill").style.width = `${pct}%`;
    $("autoMessage").textContent = job.message || "พร้อมใช้งาน";

    const logs = job.logs || [];
    const feed = $("autoLogFeed");
    if (!logs.length) {
      feed.innerHTML = "ยังไม่มีบันทึกการทำงาน Auto SIIX";
    } else {
      feed.innerHTML = logs
        .map(
          (l) =>
            `<div class="log-line ${escapeHtml(l.level || "info")}">[${escapeHtml(l.time)}] ${escapeHtml(l.message)}</div>`
        )
        .join("");
      feed.scrollTop = feed.scrollHeight;
    }

    const files = data.files || [];
    const filesWrap = $("autoFilesList");
    if (!files.length) {
      filesWrap.innerHTML = `<div class="empty-state">ยังไม่มีไฟล์ผลลัพธ์จาก Auto SIIX</div>`;
    } else {
      filesWrap.innerHTML = files
        .map((f) => {
          const kb = f.size >= 1024 ? `${(f.size / 1024).toFixed(1)} KB` : `${f.size} B`;
          const href = `/api/auto/file/${encodeURIComponent(f.name)}`;
          return `
            <div class="auto-file-row">
              <div>
                <div class="auto-file-name">${escapeHtml(f.name)}</div>
                <div class="auto-file-meta">${escapeHtml(f.mtime)} · ${kb}</div>
              </div>
              <a class="btn btn-outline btn-sm" href="${href}" download="${escapeHtml(f.name)}">โหลด</a>
            </div>`;
        })
        .join("");
    }

    if (running && !autoState.pollTimer) {
      autoState.pollTimer = setInterval(refreshAutoState, 900);
    } else if (!running && autoState.pollTimer) {
      clearInterval(autoState.pollTimer);
      autoState.pollTimer = null;
    }
  }

  async function refreshAutoState() {
    try {
      const data = await api("/api/auto/state");
      renderAutoState(data);
    } catch (_) {}
  }

  $("btnRefreshAuto").addEventListener("click", refreshAutoState);

  const autoScanQueue = [];
  const autoScanSelected = new Set();

  function renderAutoScanChips() {
    const wrap = $("autoScanChips");
    const clrBtn = $("btnAutoQueueClear");
    const startBtn = $("btnAutoStart");
    if (!wrap) return;
    wrap.innerHTML = "";
    if (clrBtn) clrBtn.classList.toggle("hidden", autoScanQueue.length === 0);
    autoScanQueue.forEach((sn) => {
      const checked = autoScanSelected.has(sn);
      const chip = document.createElement("label");
      chip.style.cssText =
        "display:inline-flex;align-items:center;gap:6px;padding:5px 9px;border-radius:99px;font-size:12px;font-family:monospace;font-weight:700;cursor:pointer;border:1px solid " +
        (checked ? "#0284c7" : "#cbd5e1") +
        ";background:" +
        (checked ? "#e0f2fe" : "#f8fafc") +
        ";color:" +
        (checked ? "#0369a1" : "#64748b") +
        ";";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = checked;
      cb.addEventListener("change", () => {
        if (cb.checked) autoScanSelected.add(sn);
        else autoScanSelected.delete(sn);
        renderAutoScanChips();
      });
      const txt = document.createElement("span");
      txt.textContent = sn;
      const del = document.createElement("button");
      del.type = "button";
      del.textContent = "×";
      del.style.cssText = "border:none;background:transparent;color:#dc2626;font-weight:700;cursor:pointer;padding:0 2px;font-size:14px;";
      del.addEventListener("click", (ev) => {
        ev.preventDefault();
        const idx = autoScanQueue.indexOf(sn);
        if (idx >= 0) autoScanQueue.splice(idx, 1);
        autoScanSelected.delete(sn);
        renderAutoScanChips();
      });
      chip.append(cb, txt, del);
      wrap.appendChild(chip);
    });
    const selCount = autoScanQueue.filter((s) => autoScanSelected.has(s)).length;
    if (startBtn) {
      startBtn.textContent = autoScanQueue.length ? `▶ เริ่มทำงาน (${selCount} ตัว)` : "▶ เริ่มทำงาน";
    }
  }

  function addAutoScanValue(raw) {
    const items = String(raw || "")
      .split(/[\r\n,;]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!items.length) return;
    let added = 0;
    items.forEach((sn) => {
      if (!autoScanQueue.includes(sn)) {
        autoScanQueue.push(sn);
        autoScanSelected.add(sn);
        added++;
      }
    });
    if ($("autoScanInput")) $("autoScanInput").value = "";
    renderAutoScanChips();
    toast(added > 0 ? `เพิ่ม ${added} Serial เข้าคิว Auto แล้ว` : "Serial ซ้ำกับในคิวแล้ว", added > 0 ? "ok" : "err");
  }

  if ($("btnAutoScanAdd")) {
    $("btnAutoScanAdd").addEventListener("click", () => addAutoScanValue($("autoScanInput")?.value));
  }
  if ($("autoScanInput")) {
    $("autoScanInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addAutoScanValue($("autoScanInput").value);
      }
    });
  }
  if ($("btnAutoQueueClear")) {
    $("btnAutoQueueClear").addEventListener("click", () => {
      autoScanQueue.length = 0;
      autoScanSelected.clear();
      renderAutoScanChips();
    });
  }

  $("btnAutoStart").addEventListener("click", async () => {
    try {
      const chosenSerials = autoScanQueue.filter((s) => autoScanSelected.has(s));
      if (autoScanQueue.length > 0 && chosenSerials.length === 0) {
        toast("กรุณาติ๊กเลือกอย่างน้อย 1 Serial หรือกดล้างคิว", "err");
        return;
      }
      let endpoint = "";
      let body = {};
      if (autoState.mode === "trace") {
        endpoint = "/api/auto/trace-record";
        body = {
          tracking: $("autoTraceTracking").value.trim(),
          judge: $("autoTraceJudge").value,
          verify: $("autoTraceVerify").checked,
        };
      } else if (autoState.mode === "rework") {
        endpoint = "/api/auto/rework";
        body = {
          error_msg: $("autoRwErr").value.trim(),
          position: $("autoRwPos").value.trim(),
          defect: $("autoRwDefect").value,
          action: $("autoRwAction").value,
        };
      } else if (autoState.mode === "cancel") {
        endpoint = "/api/auto/cancel-sn";
        body = {
          start_process: $("autoCancelProc").value,
          cancel_mode: $("autoCancelMode").value,
          try_next: $("autoCancelTryNext").checked,
          stop_after_one: $("autoCancelStopOne").checked,
        };
      } else {
        endpoint = "/api/auto/analysis";
        body = {};
      }
      if (chosenSerials.length > 0) {
        body.serials = chosenSerials;
      }
      const res = await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      toast(`เริ่มโหมด ${res.mode} (${res.total} Serial)`, "ok");
      await refreshAutoState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnAutoStop").addEventListener("click", async () => {
    try {
      await api("/api/auto/stop", { method: "POST" });
      toast("สั่งหยุดแล้ว (จะหยุดหลังทำตัวปัจจุบันเสร็จ)");
      await refreshAutoState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnAutoEmergency").addEventListener("click", async () => {
    try {
      await api("/api/auto/emergency-stop", { method: "POST" });
      toast("สั่งหยุดฉุกเฉินทันที!", "err");
      await refreshAutoState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ---- Work Order (#2): Fetch / Export / Search / Summary ----------
  const woState = {
    view: "summary", // 'summary' | 'search'
    table: "summary", // 'summary' | 'details'
    pollTimer: null,
    lastSearch: null,
  };

  function setWoView(view) {
    woState.view = view;
    $("woViewSummary").classList.toggle("hidden", view !== "summary");
    $("woViewSearch").classList.toggle("hidden", view !== "search");
    $("btnWoPageSummary").className = view === "summary" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
    $("btnWoPageSearch").className = view === "search" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
  }

  function setWoTable(table) {
    woState.table = table;
    $("btnWoTabSummary").className = table === "summary" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
    $("btnWoTabDetails").className = table === "details" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
    if (woState.lastSearch) renderWoSearchResults(woState.lastSearch);
  }

  function woFilterParams() {
    const wbs = ($("woWbsInput").value || "").trim();
    const process = ($("woProcSelect").value || "").trim();
    const tracking = ($("woTrackingInput").value || "").trim();
    const q = ($("woSearchQuery").value || "").trim();
    return { wbs, process, tracking, q };
  }

  function updateWoExportLinks() {
    const { wbs, process, tracking, q } = woFilterParams();
    const qs = new URLSearchParams();
    if (wbs) qs.set("wbs", wbs);
    if (process) qs.set("process", process);
    if (tracking) qs.set("tracking_no", tracking);
    if (q) qs.set("q", q);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    $("btnWoExportCsv").href = `/api/work-orders/export/csv${suffix}`;
    $("btnWoExportXlsx").href = `/api/work-orders/export/excel${suffix}`;
  }

  function renderWoSummary(data) {
    const kpi = data.kpi || {};
    $("woKpiTracking").textContent = Number(kpi.total_tracking_nos || 0).toLocaleString();
    $("woKpiQty").textContent = Number(kpi.total_quantity || 0).toLocaleString();
    $("woKpiBalOk").textContent = Number(kpi.total_balance_ok || 0).toLocaleString();
    $("woKpiBalNg").textContent = Number(kpi.total_balance_ng || 0).toLocaleString();
    $("woKpiMeta").textContent =
      `Material: ${kpi.total_materials || 0} · Process: ${kpi.total_processes || 0} · Lots: ${kpi.total_lots || 0}` +
      (kpi.last_updated ? ` · อัปเดต: ${kpi.last_updated}` : "");

    const procs = data.by_process || [];
    if (!procs.length) {
      $("woByProcessList").innerHTML = `<div class="empty-state">ยังไม่มีข้อมูล Work Order — กด "ดึงข้อมูล &amp; Export" หรือนำเข้า CSV</div>`;
    } else {
      $("woByProcessList").innerHTML = procs
        .map(
          (p) => `
          <div class="list-item wo-proc-row" data-proc="${escapeHtml(p.process)}" style="cursor:pointer;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <strong>${escapeHtml(p.process)}</strong>
              <span class="mono" style="font-weight:700;">${Number(p.quantity || 0).toLocaleString()} (${p.share_pct}%)</span>
            </div>
            <div style="height:6px;background:var(--border);border-radius:99px;overflow:hidden;margin:6px 0;">
              <div style="height:100%;width:${Math.min(100, p.share_pct || 0)}%;background:var(--primary);"></div>
            </div>
            <div class="card-sub">
              Tracking: ${p.tracking_count} · Lots: ${p.lots} · Balance OK: <span style="color:var(--ok);">${Number(p.balance_ok || 0).toLocaleString()}</span> · NG: <span style="color:var(--err);">${Number(p.balance_ng || 0).toLocaleString()}</span>
            </div>
          </div>`
        )
        .join("");
      document.querySelectorAll(".wo-proc-row").forEach((el) => {
        el.addEventListener("click", () => {
          $("woProcSelect").value = el.dataset.proc || "";
          setWoView("search");
          refreshWorkOrderAll();
        });
      });
    }

    const trks = data.by_tracking || [];
    if (!trks.length) {
      $("woByTrackingList").innerHTML = `<div class="empty-state">ยังไม่มีข้อมูล Tracking No</div>`;
    } else {
      $("woByTrackingList").innerHTML = trks
        .map(
          (t) => `
          <div class="list-item">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span class="mono" style="font-weight:700;">${escapeHtml(t.tracking_no)}</span>
              <span class="badge">${escapeHtml(t.wbs)}</span>
            </div>
            <div class="card-sub" style="margin-top:4px;">
              Material: ${escapeHtml(t.material || "-")} ${t.material_desc ? `(${escapeHtml(t.material_desc)})` : ""}
            </div>
            <div class="card-sub">
              Process: ${t.process_count} · Lots: ${t.total_lots} · Qty: <strong>${Number(t.total_quantity || 0).toLocaleString()}</strong> · OK: ${Number(t.balance_ok || 0).toLocaleString()} / NG: ${Number(t.balance_ng || 0).toLocaleString()}
            </div>
          </div>`
        )
        .join("");
    }
  }

  function renderWoSearchResults(data) {
    woState.lastSearch = data;
    const isSum = woState.table === "summary";
    const rows = isSum ? data.summary_rows || [] : data.details_rows || [];
    const total = isSum ? data.summary_total || 0 : data.details_total || 0;
    $("woSearchCount").textContent = `${rows.length} / ${total} แถว`;

    if (!rows.length) {
      $("woSearchResultsList").innerHTML = `<div class="empty-state">ไม่พบข้อมูลที่ตรงกับเงื่อนไข</div>`;
      return;
    }

    if (isSum) {
      $("woSearchResultsList").innerHTML = rows
        .map(
          (r) => `
          <div class="list-item">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span class="mono" style="font-weight:700;">${escapeHtml(r.tracking_no)} · ${escapeHtml(r.process)}</span>
              <span class="badge ok">${Number(r.quantity || 0).toLocaleString()}</span>
            </div>
            <div class="card-sub" style="margin-top:4px;">
              WBS: ${escapeHtml(r.wbs)} · Material: ${escapeHtml(r.material || "-")} (${escapeHtml(r.material_desc || "-")})
            </div>
            <div class="card-sub">Lots: ${r.lots} · Updated: ${escapeHtml(r.updated_date || "-")}</div>
          </div>`
        )
        .join("");
    } else {
      $("woSearchResultsList").innerHTML = rows
        .map(
          (r) => `
          <div class="list-item">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span class="mono" style="font-weight:700;">${escapeHtml(r.tracking_no)} · ${escapeHtml(r.process)}</span>
              <span class="badge ${r.balance_ng > 0 ? "warn" : "ok"}">${escapeHtml(r.balance)}</span>
            </div>
            <div class="card-sub" style="margin-top:4px;">
              WBS: ${escapeHtml(r.wbs)} · Lot: <span class="mono">${escapeHtml(r.lot)}</span> · Updated: ${escapeHtml(r.updated_date || "-")}
            </div>
          </div>`
        )
        .join("");
    }
  }

  async function refreshWorkOrderAll() {
    updateWoExportLinks();
    const { wbs, process, tracking, q } = woFilterParams();
    const qsSum = new URLSearchParams();
    if (wbs) qsSum.set("wbs", wbs);
    if (process) qsSum.set("process", process);
    if (tracking) qsSum.set("tracking_no", tracking);

    const qsSearch = new URLSearchParams(qsSum);
    if (q) qsSearch.set("q", q);

    try {
      const [sumData, searchData] = await Promise.all([
        api(`/api/work-orders/summary?${qsSum.toString()}`),
        api(`/api/work-orders?${qsSearch.toString()}`),
      ]);
      renderWoSummary(sumData);
      renderWoSearchResults(searchData);
      if (searchData.job) {
        $("woStatusMsg").textContent = searchData.job.message || "พร้อมใช้งาน";
        $("woJobBadge").textContent = searchData.job.running ? "กำลังดึง..." : "พร้อมใช้งาน";
        $("woJobBadge").className = searchData.job.running ? "badge warn" : "badge ok";
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  $("btnWoPageSummary").addEventListener("click", () => setWoView("summary"));
  $("btnWoPageSearch").addEventListener("click", () => setWoView("search"));
  $("btnWoTabSummary").addEventListener("click", () => setWoTable("summary"));
  $("btnWoTabDetails").addEventListener("click", () => setWoTable("details"));
  $("btnWoRefreshSum").addEventListener("click", refreshWorkOrderAll);
  $("btnWoSearchDo").addEventListener("click", refreshWorkOrderAll);
  $("woWbsInput").addEventListener("change", refreshWorkOrderAll);
  $("woProcSelect").addEventListener("change", refreshWorkOrderAll);
  $("woSearchQuery").addEventListener("keydown", (e) => {
    if (e.key === "Enter") refreshWorkOrderAll();
  });

  $("btnWoFetch").addEventListener("click", async () => {
    const { wbs, process, tracking } = woFilterParams();
    try {
      await api("/api/work-orders/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wbs: wbs || "IEE", process, tracking_no: tracking }),
      });
      toast("เริ่มดึงข้อมูล Work Order แล้ว", "ok");
      if (woState.pollTimer) clearInterval(woState.pollTimer);
      woState.pollTimer = setInterval(async () => {
        try {
          const st = await api("/api/work-orders/fetch/status");
          $("woStatusMsg").textContent = st.message || "";
          $("woJobBadge").textContent = st.running ? "กำลังดึง..." : "เสร็จสิ้น";
          $("woJobBadge").className = st.running ? "badge warn" : "badge ok";
          if (!st.running) {
            clearInterval(woState.pollTimer);
            woState.pollTimer = null;
            await refreshWorkOrderAll();
          }
        } catch (_) {}
      }, 1000);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("woImportFile").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const wbs = ($("woWbsInput").value || "IEE").trim() || "IEE";
    try {
      const res = await fetch(`/api/work-orders/import?wbs=${encodeURIComponent(wbs)}`, {
        method: "POST",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "นำเข้าไม่สำเร็จ");
      toast(`นำเข้าสำเร็จ (Summary ${data.summary_imported} · Details ${data.details_imported})`, "ok");
      await refreshWorkOrderAll();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      e.target.value = "";
    }
  });

  // Boot
  initTheme();
  updateSoundUI();
  refreshState();
  refreshAutoState();
})();
