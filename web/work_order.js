(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    page: "summary", // 'summary' | 'search'
    table: "summary", // 'summary' | 'details'
    pageNum: 1,
    pageSize: 10,
    summaryRows: [],
    detailsRows: [],
    pollTimer: null,
  };

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, kind = "") {
    const el = $("toast");
    el.textContent = msg;
    el.className = `toast show ${kind}`;
    setTimeout(() => { el.className = "toast"; }, 3000);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  // Theme
  function initTheme() {
    const t = localStorage.getItem("tf_theme") || "light";
    document.documentElement.setAttribute("data-theme", t);
  }
  $("btnTheme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", cur);
    localStorage.setItem("tf_theme", cur);
  });

  // Page switching
  function setPage(p) {
    state.page = p;
    $("pageSummary").classList.toggle("hidden", p !== "summary");
    $("pageSearch").classList.toggle("hidden", p !== "search");
    $("tabBtnSummary").classList.toggle("active", p === "summary");
    $("tabBtnSearch").classList.toggle("active", p === "search");
  }
  $("tabBtnSummary").addEventListener("click", () => setPage("summary"));
  $("tabBtnSearch").addEventListener("click", () => setPage("search"));

  function setTable(t) {
    state.table = t;
    state.pageNum = 1;
    $("btnTableSummary").className = t === "summary" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
    $("btnTableDetails").className = t === "details" ? "btn btn-primary btn-sm" : "btn btn-outline btn-sm";
    renderSearchTable();
  }
  $("btnTableSummary").addEventListener("click", () => setTable("summary"));
  $("btnTableDetails").addEventListener("click", () => setTable("details"));

  function filters() {
    return {
      wbs: ($("fWbs").value || "").trim(),
      process: ($("fProcess").value || "").trim(),
      tracking_no: ($("fTracking").value || "").trim(),
      q: ($("fQuery").value || "").trim(),
    };
  }

  function updateExportLinks() {
    const { wbs, process, tracking_no, q } = filters();
    const qs = new URLSearchParams();
    if (wbs) qs.set("wbs", wbs);
    if (process) qs.set("process", process);
    if (tracking_no) qs.set("tracking_no", tracking_no);
    if (q) qs.set("q", q);
    const s = qs.toString() ? `?${qs.toString()}` : "";
    $("btnExportCsv").href = `/api/work-orders/export/csv${s}`;
    $("btnExportXlsx").href = `/api/work-orders/export/excel${s}`;
  }

  function renderSummary(data) {
    const kpi = data.kpi || {};
    $("kpiTracking").textContent = Number(kpi.total_tracking_nos || 0).toLocaleString();
    $("kpiMaterial").textContent = Number(kpi.total_materials || 0).toLocaleString();
    $("kpiQty").textContent = Number(kpi.total_quantity || 0).toLocaleString();
    $("kpiOk").textContent = Number(kpi.total_balance_ok || 0).toLocaleString();
    $("kpiNg").textContent = Number(kpi.total_balance_ng || 0).toLocaleString();
    $("summaryLastUpdated").textContent = kpi.last_updated ? `อัปเดตล่าสุด: ${kpi.last_updated}` : "ยังไม่มีข้อมูล";

    const procs = data.by_process || [];
    if (!procs.length) {
      $("processChart").innerHTML = `<div class="card-sub">ยังไม่มีข้อมูล — กด "⚡ ดึงข้อมูล &amp; Export" หรือ "📂 นำเข้า CSV/XLSX"</div>`;
      $("processSummaryBody").innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--sub);">ไม่มีข้อมูล</td></tr>`;
    } else {
      const maxQty = Math.max(...procs.map((p) => Number(p.quantity || 0)), 1);
      $("processChart").innerHTML = procs
        .map((p) => {
          const pctBar = Math.round((Number(p.quantity || 0) / maxQty) * 100);
          return `
            <div class="bar-row" data-proc="${esc(p.process)}">
              <div class="bar-top">
                <span>${esc(p.process)}</span>
                <span class="mono">${Number(p.quantity || 0).toLocaleString()} (${p.share_pct}%)</span>
              </div>
              <div class="bar-track"><div class="bar-fill" style="width:${pctBar}%;"></div></div>
            </div>`;
        })
        .join("");

      $("processSummaryBody").innerHTML = procs
        .map(
          (p) => `
          <tr class="proc-click" data-proc="${esc(p.process)}" style="cursor:pointer;">
            <td><strong>${esc(p.process)}</strong></td>
            <td class="mono">${p.tracking_count}</td>
            <td class="mono">${p.lots}</td>
            <td class="mono"><strong>${Number(p.quantity || 0).toLocaleString()}</strong></td>
            <td class="mono" style="color:var(--ok);">${Number(p.balance_ok || 0).toLocaleString()}</td>
            <td class="mono" style="color:var(--err);">${Number(p.balance_ng || 0).toLocaleString()}</td>
            <td class="mono">${p.share_pct}%</td>
          </tr>`
        )
        .join("");

      document.querySelectorAll(".bar-row, .proc-click").forEach((el) => {
        el.addEventListener("click", () => {
          $("fProcess").value = el.dataset.proc || "";
          setPage("search");
          loadAll();
        });
      });
    }

    const trks = data.by_tracking || [];
    if (!trks.length) {
      $("trackingSummaryBody").innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--sub);">ไม่มีข้อมูล</td></tr>`;
    } else {
      $("trackingSummaryBody").innerHTML = trks
        .map(
          (t) => `
          <tr>
            <td><span class="badge">${esc(t.wbs)}</span></td>
            <td class="mono"><strong>${esc(t.tracking_no)}</strong></td>
            <td class="mono">${esc(t.material || "-")}</td>
            <td>${esc(t.material_desc || "-")}</td>
            <td class="mono">${t.process_count}</td>
            <td class="mono">${t.total_lots}</td>
            <td class="mono"><strong>${Number(t.total_quantity || 0).toLocaleString()}</strong></td>
            <td class="mono">${Number(t.balance_ok || 0).toLocaleString()} / <span style="color:var(--err);">${Number(t.balance_ng || 0).toLocaleString()}</span></td>
            <td class="mono">${esc(t.updated_date || "-")}</td>
          </tr>`
        )
        .join("");
    }
  }

  function renderSearchTable() {
    const isSum = state.table === "summary";
    const rows = isSum ? state.summaryRows : state.detailsRows;
    const total = rows.length;
    const pages = Math.max(1, Math.ceil(total / state.pageSize));
    if (state.pageNum > pages) state.pageNum = pages;
    const start = (state.pageNum - 1) * state.pageSize;
    const slice = rows.slice(start, start + state.pageSize);

    $("searchMeta").textContent = `พบ ${total.toLocaleString()} แถว`;
    $("pageInfo").textContent = `${state.pageNum} / ${pages}`;
    $("btnPrevPage").disabled = state.pageNum <= 1;
    $("btnNextPage").disabled = state.pageNum >= pages;

    if (isSum) {
      $("searchThead").innerHTML = `
        <tr>
          <th>WBS</th><th>Material</th><th>Material Description</th>
          <th>Tracking No</th><th>Process</th><th>Lots</th><th>Quantity</th><th>Updated Date</th>
        </tr>`;
      $("searchTbody").innerHTML = slice.length
        ? slice
            .map(
              (r) => `
              <tr>
                <td><span class="badge">${esc(r.wbs)}</span></td>
                <td class="mono">${esc(r.material)}</td>
                <td>${esc(r.material_desc)}</td>
                <td class="mono"><strong>${esc(r.tracking_no)}</strong></td>
                <td>${esc(r.process)}</td>
                <td class="mono">${r.lots}</td>
                <td class="mono" style="color:var(--ok);font-weight:700;">${Number(r.quantity || 0).toLocaleString()}</td>
                <td class="mono">${esc(r.updated_date)}</td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="8" style="text-align:center;color:var(--sub);">ไม่พบข้อมูล</td></tr>`;
    } else {
      $("searchThead").innerHTML = `
        <tr>
          <th>WBS</th><th>Tracking No</th><th>Process</th><th>Lot</th><th>Balance</th><th>Updated Date</th>
        </tr>`;
      $("searchTbody").innerHTML = slice.length
        ? slice
            .map(
              (r) => `
              <tr>
                <td><span class="badge">${esc(r.wbs)}</span></td>
                <td class="mono"><strong>${esc(r.tracking_no)}</strong></td>
                <td>${esc(r.process)}</td>
                <td class="mono">${esc(r.lot)}</td>
                <td class="mono"><span class="badge ${r.balance_ng > 0 ? "warn" : "ok"}">${esc(r.balance)}</span></td>
                <td class="mono">${esc(r.updated_date)}</td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="6" style="text-align:center;color:var(--sub);">ไม่พบข้อมูล</td></tr>`;
    }
  }

  async function loadAll() {
    updateExportLinks();
    const { wbs, process, tracking_no, q } = filters();
    const qsSum = new URLSearchParams();
    if (wbs) qsSum.set("wbs", wbs);
    if (process) qsSum.set("process", process);
    if (tracking_no) qsSum.set("tracking_no", tracking_no);

    const qsSearch = new URLSearchParams(qsSum);
    if (q) qsSearch.set("q", q);
    qsSearch.set("limit", "2000");

    try {
      const [sumData, searchData] = await Promise.all([
        api(`/api/work-orders/summary?${qsSum.toString()}`),
        api(`/api/work-orders?${qsSearch.toString()}`),
      ]);
      state.summaryRows = searchData.summary_rows || [];
      state.detailsRows = searchData.details_rows || [];
      renderSummary(sumData);
      renderSearchTable();
      if (searchData.job) {
        $("jobStatusText").textContent = searchData.job.message || "พร้อมใช้งาน";
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function loadSyncStatus() {
    try {
      const s = await api("/api/work-orders/sync");
      $("syncEnabled").checked = !!s.enabled;
      $("syncInterval").value = String(s.interval_minutes || 15);
      $("syncPill").textContent = s.enabled ? `Auto-Sync: ทุก ${s.interval_minutes} นาที` : "Auto-Sync: ปิด";
      $("syncMeta").textContent =
        `${s.last_status || "ปิดใช้งาน"}` +
        (s.last_run_at ? ` · ล่าสุด ${s.last_run_at}` : "") +
        (s.next_run_at ? ` · รอบถัดไป ${s.next_run_at}` : "");
    } catch (_) {}
  }

  $("btnSaveSync").addEventListener("click", async () => {
    const { wbs, process, tracking_no } = filters();
    try {
      const s = await api("/api/work-orders/sync", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled: $("syncEnabled").checked,
          interval_minutes: Number($("syncInterval").value || 15),
          wbs: wbs || "IEE",
          process,
          tracking_no,
        }),
      });
      toast(s.enabled ? `เปิด Auto-Sync ทุก ${s.interval_minutes} นาทีแล้ว` : "ปิด Auto-Sync แล้ว", "ok");
      await loadSyncStatus();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("btnFetch").addEventListener("click", async () => {
    const { wbs, process, tracking_no } = filters();
    try {
      await api("/api/work-orders/fetch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wbs: wbs || "IEE", process, tracking_no }),
      });
      toast("กำลังดึงข้อมูล & Export จาก 10.0.210.9...", "ok");
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = setInterval(async () => {
        try {
          const st = await api("/api/work-orders/fetch/status");
          $("jobStatusText").textContent = st.message || "";
          if (!st.running) {
            clearInterval(state.pollTimer);
            state.pollTimer = null;
            await loadAll();
            toast("ดึงข้อมูลเสร็จสิ้น", "ok");
          }
        } catch (_) {}
      }, 1000);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("fileImport").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const wbs = ($("fWbs").value || "IEE").trim() || "IEE";
    try {
      const res = await fetch(`/api/work-orders/import?wbs=${encodeURIComponent(wbs)}`, { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "นำเข้าไม่สำเร็จ");
      toast(`นำเข้าสำเร็จ (Summary ${data.summary_imported} · Details ${data.details_imported})`, "ok");
      await loadAll();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      e.target.value = "";
    }
  });

  $("fWbs").addEventListener("change", () => { state.pageNum = 1; loadAll(); });
  $("fProcess").addEventListener("change", () => { state.pageNum = 1; loadAll(); });
  $("fTracking").addEventListener("input", () => { state.pageNum = 1; loadAll(); });
  $("fQuery").addEventListener("input", () => { state.pageNum = 1; loadAll(); });
  $("pageSize").addEventListener("change", (e) => {
    state.pageSize = Number(e.target.value || 10);
    state.pageNum = 1;
    renderSearchTable();
  });
  $("btnPrevPage").addEventListener("click", () => {
    if (state.pageNum > 1) { state.pageNum -= 1; renderSearchTable(); }
  });
  $("btnNextPage").addEventListener("click", () => {
    state.pageNum += 1;
    renderSearchTable();
  });

  initTheme();
  loadAll();
  loadSyncStatus();
})();
