(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    snapshot: null,
    results: null,
    selectedField: "serial",
    resultFilter: "all",
    pollTimer: null,
    cameraStream: null,
    cameraRaf: null,
    lastCameraCode: "",
    lastCameraAt: 0,
  };

  // ---- Audio + Haptic Feedback ------------------------------------
  let audioCtx = null;
  function beep(ok = true) {
    try {
      if (navigator.vibrate) navigator.vibrate(ok ? 35 : [60, 40, 60]);
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = ok ? "sine" : "sawtooth";
      osc.frequency.value = ok ? 1046 : 240;
      gain.gain.value = 0.08;
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start();
      osc.stop(audioCtx.currentTime + (ok ? 0.09 : 0.18));
    } catch (_) {}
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
  function initTheme() {
    const saved = localStorage.getItem("tf_theme") || "light";
    document.documentElement.setAttribute("data-theme", saved);
    $("themeToggle").textContent = saved === "dark" ? "☀" : "🌙";
  }

  $("themeToggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("tf_theme", next);
    $("themeToggle").textContent = next === "dark" ? "☀" : "🌙";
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
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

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

    // Tray Banner
    $("trayNextText").textContent = `TRAY ${snap.batch.next_tray} · ตัวที่ ${snap.batch.next_slot}`;
    $("batchCountNum").textContent = String(snap.batch.count);
    $("batchSourceTag").textContent = snap.batch.source || "ชุดใหม่";
    $("batchListMeta").textContent = `${snap.batch.count} ตัว`;
    $("runBatchSummary").textContent = `${snap.batch.count} ตัวในชุด`;

    // Tray Switcher
    const trayWrap = $("traySegmented");
    const sizes = snap.settings.tray_sizes || { PCB: 24, Radome: 18 };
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
      listEl.innerHTML = `<div class="empty-state">ยังไม่มีรายการ — สแกนบาร์โค้ด วางเลข หรืออัปโหลดไฟล์ .txt เพื่อเริ่มต้น</div>`;
    } else {
      listEl.innerHTML = snap.batch.items
        .slice()
        .reverse()
        .map(
          (item) => `
          <div class="serial-row">
            <div class="serial-left">
              <span class="slot-tag">T${item.tray}-${String(item.slot).padStart(2, "0")}</span>
              <span class="serial-code">${escapeHtml(item.number)}</span>
            </div>
            <span class="badge ${item.status}">${BADGE_TH[item.status] || item.status}</span>
          </div>`
        )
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

    // Settings Form (only overwrite when not focused)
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

    // Manage polling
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
  async function submitScan(rawValue) {
    const val = String(rawValue || "").trim();
    if (!val) return;
    try {
      const res = await api("/api/batch/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: val }),
      });
      beep(true);
      toast(`บันทึก TRAY ${res.tray} ตัวที่ ${res.slot}`, "ok");
      $("scanInput").value = "";
      await refreshState();
    } catch (err) {
      beep(false);
      toast(err.message, "err");
    }
  }

  $("btnScanAdd").addEventListener("click", () => submitScan($("scanInput").value));
  $("scanInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitScan($("scanInput").value);
    }
  });

  $("btnUndo").addEventListener("click", async () => {
    try {
      const res = await api("/api/batch/undo", { method: "POST" });
      toast(`ลบ ${res.removed} ออกแล้ว`, "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnBatchClear").addEventListener("click", async () => {
    if (!confirm("เริ่มชุดรายการใหม่ใช่ไหม? (ข้อมูลเก่าในฐานข้อมูลยังไม่หาย)")) return;
    await api("/api/batch/clear", { method: "POST" });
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

  // ---- Universal Camera Scanner (Android Chrome + iPhone Safari + Photo Capture) ----
  let html5Scanner = null;
  let cameraOpen = false;

  async function stopCamera() {
    cameraOpen = false;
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
    $("btnCamera").textContent = "📷 กล้องสด";
  }

  $("btnCameraClose").addEventListener("click", () => stopCamera());

  $("btnCamera").addEventListener("click", async () => {
    if (cameraOpen) {
      await stopCamera();
      return;
    }

    const isSecure =
      window.isSecureContext ||
      location.hostname === "localhost" ||
      location.hostname === "127.0.0.1";

    if (!isSecure || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      $("cameraHint").innerHTML =
        "<strong>เปิดกล้องสดไม่ได้เพราะเชื่อมผ่าน HTTP ธรรมดา</strong><br/>" +
        "• วิธีที่ 1 (ใช้ได้ทันที): กดปุ่ม <strong>📸 ถ่ายรูปสแกน</strong> ด้านบนแทน<br/>" +
        "• วิธีที่ 2 (สแกนสดต่อเนื่อง): บน PC ให้รัน <code>python web_server.py --https</code> แล้วเปิดลิงก์ <code>https://...</code> บนมือถือ";
      $("cameraBox").classList.add("open");
      toast("ต้องใช้ HTTPS สำหรับกล้องสด หรือใช้ปุ่ม 'ถ่ายรูปสแกน' แทนได้ทันที", "err");
      return;
    }

    if (typeof window.Html5Qrcode === "undefined") {
      toast("โหลดตัวอ่านบาร์โค้ดไม่สำเร็จ กรุณารีเฟรชหน้าเว็บ", "err");
      return;
    }

    try {
      $("cameraBox").classList.add("open");
      $("cameraHint").textContent = "กำลังเปิดกล้องหลัง... กรุณากดอนุญาต (Allow) หากเบราว์เซอร์ถาม";
      $("btnCamera").textContent = "⏹ ปิดกล้อง";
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
          fps: 10,
          qrbox: { width: 260, height: 140 },
          aspectRatio: 1.333,
          formatsToSupport: formats,
        },
        async (decodedText) => {
          const val = String(decodedText || "").trim();
          const now = Date.now();
          if (val && (val !== state.lastCameraCode || now - state.lastCameraAt > 2200)) {
            state.lastCameraCode = val;
            state.lastCameraAt = now;
            await submitScan(val);
          }
        },
        () => {}
      );
      $("cameraHint").textContent = "เล็งบาร์โค้ด / QR / DataMatrix ในกรอบ — ระบบจะบันทึกอัตโนมัติ";
    } catch (err) {
      await stopCamera();
      $("cameraHint").textContent = `เปิดกล้องไม่สำเร็จ: ${err?.message || err} (ลองใช้ปุ่ม 📸 ถ่ายรูปสแกน แทนได้)`;
      $("cameraBox").classList.add("open");
      toast("เปิดกล้องสดไม่ได้ — ลองใช้ปุ่ม 'ถ่ายรูปสแกน' แทน", "err");
    }
  });

  // ถ่ายรูปสแกนด้วยกล้องระบบ (ทำงานได้ทั้ง Android และ iPhone แม้เปิดผ่าน HTTP ธรรมดา!)
  $("photoScanInput").addEventListener("change", async (e) => {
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
        beep(false);
        toast("อ่านบาร์โค้ดจากรูปไม่เจอ — ลองถ่ายใกล้ขึ้นและให้โฟกัสชัด", "err");
        return;
      }
      await submitScan(decoded);
    } catch (err) {
      beep(false);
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

  $("btnStartSearch").addEventListener("click", async () => {
    try {
      const res = await api("/api/search/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          field: state.selectedField,
          research_mode: $("researchModeSelect").value,
          headless_search: $("headlessToggle").checked,
        }),
      });
      toast(res.started ? `เริ่มค้นหา ${res.pending} รายการ` : res.message, "ok");
      await refreshState();
    } catch (err) {
      toast(err.message, "err");
    }
  });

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

    if (state.resultFilter === "missing") {
      const items = data.missing || [];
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
        const oddTag = s.is_odd ? `<span class="badge fail">TRACKING ไม่ตรง</span>` : "";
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

  // Boot
  initTheme();
  refreshState();
})();
