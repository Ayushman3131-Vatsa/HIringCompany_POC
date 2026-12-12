/**
 * Hiring Company ATS POC Frontend
 * Strictly communicates with local /api/poc/* routes; never handles SmartMocksy secrets.
 */

const state = {
  config: null,
  assessments: [],
  invitations: [],
  webhooks: [],
  activeTab: "assign",
  statusFilter: "all",
  refCounter: 1001,
  refInitialized: false,
  returnUrlManuallyEdited: false,
  lastAssignment: null, // { payload, idempotencyKey, initialResponse }
};

// --- Utilities ---

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeHref(url) {
  if (!url || typeof url !== "string") return "#";
  if (url.startsWith("http://") || url.startsWith("https://") || url.startsWith("/")) {
    return url;
  }
  return "#";
}

function formatDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function prettyJson(raw) {
  if (typeof raw === "string") {
    try {
      return JSON.stringify(JSON.parse(raw), null, 2);
    } catch {
      return raw;
    }
  }
  return JSON.stringify(raw, null, 2);
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type === "success" ? "toast-success" : type === "error" ? "toast-error" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4200);
}

async function copyText(text, label = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(`${label} copied to clipboard`, "success");
  } catch {
    showToast("Clipboard copy failed — select and copy manually", "error");
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { Accept: "application/json", ...(options.headers || {}) },
    ...options,
  });
  let body = null;
  const text = await res.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { error: text };
    }
  }
  return { ok: res.ok, status: res.status, body };
}

// --- Config & Header ---

function renderConfig() {
  const cfg = state.config;
  if (!cfg) return;

  const smBadge = document.getElementById("badge-sm-url");
  smBadge.textContent = `SmartMocksy: ${cfg.smartmocksy_base_url}`;

  const keyBadge = document.getElementById("badge-api-key");
  keyBadge.textContent = `API Key: ${cfg.api_key_preview}`;
  keyBadge.className = `badge ${cfg.api_key_configured ? "badge-ok" : "badge-warn"}`;

  const secBadge = document.getElementById("badge-webhook-secret");
  secBadge.textContent = `Webhook Secret: ${cfg.webhook_secret_preview}`;
  secBadge.className = `badge ${cfg.webhook_secret_configured ? "badge-ok" : "badge-warn"}`;

  document.getElementById("webhook-endpoint-url").textContent = cfg.webhook_endpoint_url;
  document.getElementById("toggle-sim-500").checked = Boolean(cfg.simulate_webhook_500);
  document.getElementById("sim-500-banner").classList.toggle("hidden", !cfg.simulate_webhook_500);

  const warnBanner = document.getElementById("config-warning-banner");
  const missing = [];
  if (!cfg.api_key_configured) missing.push("SMARTMOCKSY_API_KEY");
  if (!cfg.webhook_secret_configured) missing.push("SMARTMOCKSY_WEBHOOK_SECRET");
  if (missing.length > 0) {
    warnBanner.innerHTML = `<strong>Configuration needed:</strong> Update <code>${missing.join("</code> and <code>")}</code> in <code>.env</code>, then click <strong>Reload .env</strong>.`;
    warnBanner.classList.remove("hidden");
  } else {
    warnBanner.classList.add("hidden");
  }

  syncDefaultReturnUrl();
}

async function loadConfig() {
  const { ok, body } = await apiJson("/api/poc/config");
  if (ok && body) {
    state.config = body;
    renderConfig();
  }
}

async function reloadEnv() {
  const btn = document.getElementById("btn-reload-env");
  btn.disabled = true;
  try {
    const { ok, body } = await apiJson("/api/poc/config/reload", { method: "POST" });
    if (ok && body) {
      state.config = body;
      renderConfig();
      showToast("Reloaded .env configuration on backend", "success");
      await loadAssessments();
    } else {
      showToast("Failed to reload .env", "error");
    }
  } finally {
    btn.disabled = false;
  }
}

// --- Screen 1: Assessments Dropdown & Assign Form ---

function formatAssessmentOption(item) {
  const title = item.title || `Assessment ${item.id}`;
  const role = item.role_title || "General Role";
  const diff = item.difficulty || "Standard";
  const qCount = item.question_count ?? "?";
  const coding = item.coding_enabled ? "Yes" : "No";
  return `${title} — ${role} (${diff}, ${qCount} Qs, Coding: ${coding})`;
}

function renderAssessmentMeta() {
  const select = document.getElementById("assessment-select");
  const metaEl = document.getElementById("assessment-meta");
  const selected = state.assessments.find((a) => String(a.id) === select.value);

  if (!selected) {
    metaEl.classList.add("hidden");
    metaEl.innerHTML = "";
    return;
  }

  const chips = [
    `ID: ${selected.id}`,
    `Role: ${selected.role_title || "—"}`,
    `Difficulty: ${selected.difficulty || "—"}`,
    `Questions: ${selected.question_count ?? "—"}`,
    `Coding: ${selected.coding_enabled ? "Yes" : "No"}`,
    `Voice: ${selected.voice_enabled ? "Yes" : "No"}`,
    `Default Expiry: ${selected.default_expiry_hours ?? 48}h`,
  ];
  metaEl.innerHTML = chips.map((c) => `<span class="chip">${escapeHtml(c)}</span>`).join("");
  metaEl.classList.remove("hidden");
}

async function loadAssessments() {
  const select = document.getElementById("assessment-select");
  const errEl = document.getElementById("assessments-error");
  const emptyEl = document.getElementById("assessments-empty");
  const btn = document.getElementById("btn-refresh-assessments");

  btn.disabled = true;
  errEl.classList.add("hidden");
  emptyEl.classList.add("hidden");

  const prevValue = select.value;
  select.innerHTML = `<option value="">Loading assessments…</option>`;

  try {
    const { ok, status, body } = await apiJson("/api/poc/assessments?limit=100");
    if (!ok) {
      state.assessments = [];
      select.innerHTML = `<option value="">Failed to load assessments</option>`;
      const msg = body?.error || `Request failed with HTTP ${status}`;
      errEl.innerHTML = `<strong>HTTP ${escapeHtml(status)}:</strong> ${escapeHtml(msg)}`;
      errEl.classList.remove("hidden");
      renderAssessmentMeta();
      return;
    }

    const items = Array.isArray(body?.data) ? body.data : [];
    state.assessments = items;

    if (items.length === 0) {
      select.innerHTML = `<option value="">No approved assessments available</option>`;
      emptyEl.classList.remove("hidden");
      renderAssessmentMeta();
      return;
    }

    select.innerHTML = items
      .map(
        (item) =>
          `<option value="${escapeHtml(item.id)}">${escapeHtml(formatAssessmentOption(item))}</option>`
      )
      .join("");

    if (prevValue && items.some((a) => String(a.id) === prevValue)) {
      select.value = prevValue;
    }
    renderAssessmentMeta();
  } finally {
    btn.disabled = false;
  }
}

function syncDefaultReturnUrl() {
  if (state.returnUrlManuallyEdited) return;
  const base = state.config?.poc_base_url || window.location.origin;
  const ref = document.getElementById("external-ref-id").value.trim();
  const suffix = ref ? `?ref=${encodeURIComponent(ref)}` : "";
  document.getElementById("return-url").value = `${base.replace(/\/$/, "")}/thanks${suffix}`;
}

function bumpCandidateRef() {
  state.refCounter += 1;
  document.getElementById("external-ref-id").value = `CAND-${state.refCounter}`;
  state.returnUrlManuallyEdited = false;
  syncDefaultReturnUrl();
}

function renderAssignmentBanner(resp) {
  const banner = document.getElementById("assign-result");
  document.getElementById("res-invitation-id").textContent = resp.invitation_id || "—";
  document.getElementById("res-status").textContent = `${resp.status || "sent"}${
    resp.email_sent ? " (email sent)" : " (email skipped)"
  }`;
  document.getElementById("res-expires-at").textContent = formatDateTime(resp.expires_at);
  document.getElementById("res-idempotency-key").textContent = resp.idempotency_key || "—";

  const inviteUrl = resp.invite_url || "";
  const linkEl = document.getElementById("res-invite-url");
  const openBtn = document.getElementById("btn-open-res-url");
  linkEl.textContent = inviteUrl || "No invite URL returned";
  linkEl.href = safeHref(inviteUrl);
  openBtn.href = safeHref(inviteUrl);

  document.getElementById("idempotency-result").classList.add("hidden");
  banner.classList.remove("hidden");
}

async function handleAssignSubmit(event) {
  event.preventDefault();
  const errEl = document.getElementById("assign-error");
  errEl.classList.add("hidden");

  const assessmentId = document.getElementById("assessment-select").value;
  const candidateName = document.getElementById("candidate-name").value.trim();
  const candidateEmail = document.getElementById("candidate-email").value.trim();
  const externalRefId = document.getElementById("external-ref-id").value.trim();
  const jobReqId = document.getElementById("job-req-id").value.trim();
  const expiryRaw = document.getElementById("expiry-hours").value.trim();
  const returnUrl = document.getElementById("return-url").value.trim();
  const sendEmail = document.getElementById("send-email").checked;

  if (!assessmentId) {
    errEl.textContent = "Please select an approved SmartMocksy assessment first.";
    errEl.classList.remove("hidden");
    return;
  }
  if (!candidateEmail) {
    errEl.textContent = "Candidate Email is required.";
    errEl.classList.remove("hidden");
    return;
  }

  const expiryParsed = expiryRaw ? Number.parseInt(expiryRaw, 10) : null;
  if (expiryRaw && (Number.isNaN(expiryParsed) || expiryParsed < 1)) {
    errEl.textContent = "Link Validity (hours) must be a positive whole number.";
    errEl.classList.remove("hidden");
    return;
  }

  const selectedAssessment = state.assessments.find((a) => String(a.id) === assessmentId);
  const payload = {
    assessment_id: assessmentId,
    assessment_title: selectedAssessment?.title || null,
    candidate_email: candidateEmail,
    candidate_name: candidateName || null,
    external_ref_id: externalRefId || null,
    metadata: jobReqId ? { job_req_id: jobReqId } : null,
    expiry_hours: expiryParsed,
    send_email: sendEmail,
    return_url: returnUrl || null,
  };

  const submitBtn = document.getElementById("btn-submit-invite");
  submitBtn.disabled = true;
  try {
    const { ok, status, body } = await apiJson("/api/poc/invitations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!ok) {
      const msg = body?.error || `Invitation creation failed (HTTP ${status})`;
      errEl.innerHTML = `<strong>HTTP ${escapeHtml(status)}:</strong> ${escapeHtml(msg)}`;
      errEl.classList.remove("hidden");
      return;
    }

    state.lastAssignment = {
      payload,
      idempotencyKey: body.idempotency_key,
      initialResponse: body,
    };
    renderAssignmentBanner(body);
    showToast(`Invitation ${body.invitation_id} created`, "success");
    bumpCandidateRef();
    await loadInvitations();
  } finally {
    submitBtn.disabled = false;
  }
}

async function handleIdempotentRetry() {
  if (!state.lastAssignment) return;
  const btn = document.getElementById("btn-idempotent-retry");
  const panel = document.getElementById("idempotency-result");
  btn.disabled = true;

  try {
    const retryPayload = {
      ...state.lastAssignment.payload,
      idempotency_key: state.lastAssignment.idempotencyKey,
    };
    const { ok, status, body } = await apiJson("/api/poc/invitations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(retryPayload),
    });

    if (!ok) {
      panel.innerHTML = `<strong style="color: var(--danger);">Retry failed (HTTP ${escapeHtml(status)}):</strong> ${escapeHtml(body?.error || "Unknown error")}`;
      panel.classList.remove("hidden");
      return;
    }

    const origId = state.lastAssignment.initialResponse.invitation_id;
    const retryId = body.invitation_id;
    const sameId = origId === retryId;
    const replayedHeader = body.idempotent_replayed_header ?? String(Boolean(body.idempotent_replayed));

    panel.innerHTML = `
      <div style="font-weight: 700; margin-bottom: 6px; color: ${sameId ? "var(--success)" : "var(--danger)"};">
        ${sameId ? "✅ Idempotent Retry Verified — Identical Invitation Returned" : "❌ Unexpected Invitation ID Mismatch"}
      </div>
      <div>
        <strong>Original ID:</strong> <code>${escapeHtml(origId)}</code> &nbsp;|&nbsp;
        <strong>Retry ID:</strong> <code>${escapeHtml(retryId)}</code> &nbsp;|&nbsp;
        <strong>HTTP Status:</strong> <code>${escapeHtml(body.upstream_status ?? status)}</code> &nbsp;|&nbsp;
        <strong>Idempotent-Replayed:</strong> <code>${escapeHtml(replayedHeader)}</code> &nbsp;|&nbsp;
        <strong>reused:</strong> <code>${escapeHtml(String(Boolean(body.reused)))}</code>
      </div>
    `;
    panel.classList.remove("hidden");
    showToast("Idempotent retry completed", "success");
    await loadInvitations();
  } finally {
    btn.disabled = false;
  }
}

// --- Screen 2: Candidates & Live Results ---

function renderScoresCell(inv) {
  const scores = inv.scores;
  if (!scores) {
    return `<span class="cell-sub">Pending evaluation</span>`;
  }

  const gen = scores.general;
  const coding = scores.coding;

  let genText = "—";
  if (gen) {
    if (gen.score !== undefined && gen.score !== null) {
      genText = `${gen.score}%${gen.band ? ` (${gen.band})` : ""}`;
    } else if (gen.status) {
      genText = gen.status;
    }
  }

  let codingText = "N/A";
  if (coding) {
    if (coding.score !== undefined && coding.score !== null) {
      codingText = `${coding.score}%${coding.band ? ` (${coding.band})` : ""}`;
    } else if (coding.status && coding.status !== "not_applicable") {
      codingText = coding.status;
    }
  }

  const incompleteBadge = scores.incomplete_judgments
    ? `<div class="cell-sub" style="color: var(--warning); font-weight: 600;">⚠ Incomplete judgments</div>`
    : "";

  return `
    <div class="score-row">
      <span class="score-label">General Q&amp;A:</span>
      <span class="score-val">${escapeHtml(genText)}</span>
    </div>
    <div class="score-row">
      <span class="score-label">Coding:</span>
      <span class="score-val">${escapeHtml(codingText)}</span>
    </div>
    ${incompleteBadge}
  `;
}

function renderProctoringCell(inv) {
  const p = inv.proctoring;
  if (!p) return `<span class="cell-sub">—</span>`;

  const level = (p.integrity_level || "unknown").toLowerCase();
  const levelClass =
    level === "high" ? "badge-ok" : level === "medium" ? "badge-warn" : level === "low" ? "badge-danger" : "";

  const idLabel =
    p.identity_verified === true
      ? "ID ✅"
      : p.identity_verified === false
        ? "ID ❌"
        : "ID —";
  const nameLabel =
    p.name_match === true
      ? "Name ✅"
      : p.name_match === false
        ? "Name ❌"
        : "Name —";

  return `
    <div class="proctor-stack">
      <div><span class="badge ${levelClass}">${escapeHtml(p.integrity_level || "unknown")}</span></div>
      <div>Violations: <strong>${escapeHtml(p.total_violations ?? 0)}</strong></div>
      <div class="cell-sub">${escapeHtml(idLabel)} · ${escapeHtml(nameLabel)}</div>
    </div>
  `;
}

function renderCandidatesTable() {
  const tbody = document.getElementById("candidates-tbody");
  document.getElementById("count-candidates").textContent = String(state.invitations.length);

  const filtered =
    state.statusFilter === "all"
      ? state.invitations
      : state.invitations.filter((inv) => inv.status === state.statusFilter);

  if (filtered.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="7" class="empty-state">
          <strong>No matching invitations</strong>
          ${
            state.invitations.length === 0
              ? "Assign a candidate in the <em>Assign Assessment</em> tab to begin."
              : "Try switching the status filter above."
          }
        </td>
      </tr>
    `;
    return;
  }

  tbody.innerHTML = filtered
    .map((inv) => {
      const canCancel = inv.status === "sent";
      const canReport = Boolean(inv.evaluation_ready || inv.status === "completed");
      const signedUrl = inv.report?.download_url || null;
      const jobReq = inv.metadata?.job_req_id;
      const creditNote =
        inv.status === "cancelled" && inv.credit_released !== null
          ? `<div class="cell-sub">Credit released: <strong>${inv.credit_released ? "Yes" : "No"}</strong>${
              inv.credit_state ? ` (${escapeHtml(inv.credit_state)})` : ""
            }</div>`
          : "";
      const durationNote =
        inv.duration_minutes !== null && inv.duration_minutes !== undefined
          ? `<div class="cell-sub">${escapeHtml(inv.duration_minutes)} min</div>`
          : "";

      return `
        <tr>
          <td>
            <div class="cell-title">${escapeHtml(inv.candidate_name || "Unnamed Candidate")}</div>
            <div class="cell-sub">${escapeHtml(inv.candidate_email || "—")}</div>
            <div style="margin-top: 4px; display: flex; gap: 4px; flex-wrap: wrap;">
              ${inv.external_ref_id ? `<span class="chip mono">${escapeHtml(inv.external_ref_id)}</span>` : ""}
              ${jobReq ? `<span class="chip">${escapeHtml(jobReq)}</span>` : ""}
            </div>
          </td>
          <td>
            <div class="cell-title">${escapeHtml(inv.assessment_title || "SmartMocksy Assessment")}</div>
            <div class="cell-sub mono">${escapeHtml(inv.assessment_id || "—")}</div>
          </td>
          <td>
            <div class="mono" style="font-weight: 600;">${escapeHtml(inv.invitation_id)}</div>
            ${
              inv.invite_url
                ? `<div style="margin-top: 6px; display: flex; gap: 6px; flex-wrap: wrap;">
                    <button class="btn btn-xs" type="button" data-action="copy-url" data-url="${escapeHtml(inv.invite_url)}">Copy URL</button>
                    <a class="btn btn-xs" href="${escapeHtml(safeHref(inv.invite_url))}" target="_blank" rel="noopener noreferrer">Open ↗</a>
                  </div>`
                : ""
            }
          </td>
          <td>
            <span class="status-pill status-${escapeHtml(inv.status || "sent")}">${escapeHtml(inv.status || "sent")}</span>
            ${durationNote}
            ${creditNote}
          </td>
          <td>${renderScoresCell(inv)}</td>
          <td>${renderProctoringCell(inv)}</td>
          <td>
            <div class="actions-stack">
              <button class="btn btn-xs" type="button" data-action="sync" data-id="${escapeHtml(inv.invitation_id)}">
                Sync Status
              </button>
              <button class="btn btn-xs btn-danger" type="button" data-action="cancel" data-id="${escapeHtml(inv.invitation_id)}" ${
                canCancel ? "" : "disabled"
              }>
                Cancel Invite
              </button>
              <button class="btn btn-xs" type="button" data-action="pdf-api" data-id="${escapeHtml(inv.invitation_id)}" ${
                canReport ? "" : "disabled"
              }>
                PDF (API Pull)
              </button>
              ${
                signedUrl
                  ? `<a class="btn btn-xs" href="${escapeHtml(safeHref(signedUrl))}" target="_blank" rel="noopener noreferrer" title="Expires: ${escapeHtml(inv.report?.download_url_expires_at || "short-lived")}">PDF (Signed URL) ↗</a>`
                  : `<button class="btn btn-xs" type="button" disabled title="Available once webhook or sync delivers a signed report URL">PDF (Signed URL)</button>`
              }
              <button class="btn btn-xs" type="button" data-action="json-report" data-id="${escapeHtml(inv.invitation_id)}" ${
                canReport ? "" : "disabled"
              }>
                View JSON Scorecard
              </button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function loadInvitations() {
  const { ok, body } = await apiJson("/api/poc/invitations");
  if (ok && Array.isArray(body?.data)) {
    state.invitations = body.data;
    if (!state.refInitialized) {
      let maxNum = 1000;
      for (const inv of state.invitations) {
        const match = /^CAND-(\d+)$/i.exec(inv.external_ref_id || "");
        if (match) {
          const num = Number.parseInt(match[1], 10);
          if (num > maxNum) maxNum = num;
        }
      }
      state.refCounter = maxNum + 1;
      document.getElementById("external-ref-id").value = `CAND-${state.refCounter}`;
      syncDefaultReturnUrl();
      state.refInitialized = true;
    }
    renderCandidatesTable();
  }
}

async function syncInvitation(invitationId) {
  const { ok, status, body } = await apiJson(`/api/poc/invitations/${encodeURIComponent(invitationId)}/sync`, {
    method: "POST",
  });
  if (!ok) {
    showToast(`Sync failed (HTTP ${status}): ${body?.error || "Unknown error"}`, "error");
    return;
  }
  showToast(`Synced ${invitationId} (status: ${body?.invitation?.status || "updated"})`, "success");
  await loadInvitations();
}

async function cancelInvitation(invitationId) {
  const { ok, status, body } = await apiJson(`/api/poc/invitations/${encodeURIComponent(invitationId)}/cancel`, {
    method: "POST",
  });
  if (!ok) {
    showToast(`Cancel failed (HTTP ${status}): ${body?.error || "Unknown error"}`, "error");
    return;
  }
  const creditMsg =
    body?.credit_released !== undefined
      ? ` · credit_released=${body.credit_released} (${body.credit_state || "updated"})`
      : "";
  showToast(`Cancelled ${invitationId}${creditMsg}`, "success");
  await loadInvitations();
}

async function downloadPdfViaApi(invitationId) {
  const url = `/api/poc/invitations/${encodeURIComponent(invitationId)}/report`;
  const res = await fetch(url);
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const errBody = await res.json();
      if (errBody?.error) msg = `${msg}: ${errBody.error}`;
    } catch {
      // ignore non-json error
    }
    showToast(`PDF download failed (${msg})`, "error");
    return;
  }
  const blob = await res.blob();
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = blobUrl;
  a.download = `${invitationId}-report.pdf`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
  showToast(`Downloaded PDF report for ${invitationId}`, "success");
}

function openScorecardModal(invitationId, scorecard) {
  const modal = document.getElementById("scorecard-modal");
  const title = document.getElementById("scorecard-modal-title");
  const body = document.getElementById("scorecard-modal-body");

  title.textContent = `JSON Scorecard — ${invitationId}`;

  const root = scorecard?.data && typeof scorecard.data === "object" ? scorecard.data : scorecard;
  const scores = root?.scores || root || {};
  const gen = scores?.general;
  const coding = scores?.coding;
  const strengths = Array.isArray(scores?.top_strengths)
    ? scores.top_strengths
    : Array.isArray(root?.top_strengths)
      ? root.top_strengths
      : [];
  const improvements = Array.isArray(scores?.top_improvements)
    ? scores.top_improvements
    : Array.isArray(root?.top_improvements)
      ? root.top_improvements
      : [];

  body.innerHTML = `
    <div class="scorecard-grid">
      <div class="scorecard-box">
        <h4>General Q&amp;A</h4>
        <div class="big-score">${gen?.score !== undefined && gen?.score !== null ? `${escapeHtml(gen.score)}%` : "—"}</div>
        <div class="cell-sub">
          Band: <strong>${escapeHtml(gen?.band || "—")}</strong> ·
          Questions: ${escapeHtml(gen?.evaluated_questions ?? "—")}/${escapeHtml(gen?.total_questions ?? "—")}
        </div>
      </div>
      <div class="scorecard-box">
        <h4>Coding</h4>
        <div class="big-score">${coding?.score !== undefined && coding?.score !== null ? `${escapeHtml(coding.score)}%` : "N/A"}</div>
        <div class="cell-sub">
          Band: <strong>${escapeHtml(coding?.band || "—")}</strong> ·
          Questions: ${escapeHtml(coding?.evaluated_questions ?? "—")}/${escapeHtml(coding?.total_questions ?? "—")}
        </div>
      </div>
    </div>

    ${
      strengths.length > 0
        ? `<strong>Top Strengths</strong>
           <ul class="bullet-list">${strengths.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>`
        : ""
    }

    ${
      improvements.length > 0
        ? `<strong>Top Improvements</strong>
           <ul class="bullet-list">${improvements.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul>`
        : ""
    }

    <details open>
      <summary style="cursor: pointer; font-weight: 600; font-size: 13px;">Raw JSON Scorecard</summary>
      <pre class="json-pre" style="max-width: 100%;">${escapeHtml(prettyJson(scorecard))}</pre>
    </details>
  `;

  modal.classList.remove("hidden");
}

async function viewJsonScorecard(invitationId) {
  const { ok, status, body } = await apiJson(
    `/api/poc/invitations/${encodeURIComponent(invitationId)}/report?format=json`
  );
  if (!ok) {
    showToast(`JSON scorecard failed (HTTP ${status}): ${body?.error || "Unknown error"}`, "error");
    return;
  }
  openScorecardModal(invitationId, body);
}

// --- Screen 3: Live Webhook Inspector ---

function renderWebhooksTable() {
  const tbody = document.getElementById("webhooks-tbody");
  document.getElementById("count-webhooks").textContent = String(state.webhooks.length);

  if (state.webhooks.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="6" class="empty-state">
          <strong>No webhook deliveries received yet</strong>
          Configure the webhook URL above in SmartMocksy (<code>/recruiter/integrations</code>) and click <strong>Send Test Ping</strong>.
        </td>
      </tr>
    `;
    return;
  }

  tbody.innerHTML = state.webhooks
    .map((ev) => {
      const sigBadge = ev.signature_valid
        ? `<span class="badge badge-ok">✅ Valid</span>`
        : `<span class="badge badge-danger">❌ Invalid</span>`;

      let statusBadge = "";
      if (ev.http_status === 500) {
        statusBadge = `<span class="badge badge-warn">Simulated 500</span>`;
      } else if (ev.http_status === 401) {
        statusBadge = `<span class="badge badge-danger">Rejected (401)</span>`;
      } else if (ev.http_status >= 400) {
        statusBadge = `<span class="badge badge-danger">Error (${escapeHtml(ev.http_status)})</span>`;
      } else if (ev.is_duplicate) {
        statusBadge = `<span class="badge">Ignored (Duplicate)</span>`;
      } else {
        statusBadge = `<span class="badge badge-ok">Processed (200)</span>`;
      }

      const reasonLine = ev.error_reason
        ? `<div class="cell-sub" style="color: var(--danger);">${escapeHtml(ev.error_reason)}</div>`
        : "";

      return `
        <tr>
          <td style="white-space: nowrap;" title="${escapeHtml(ev.received_at)}">
            ${escapeHtml(formatDateTime(ev.received_at))}
          </td>
          <td class="mono">${escapeHtml(ev.event_id || "—")}</td>
          <td>
            <span class="badge badge-info">${escapeHtml(ev.event_type || "unknown")}</span>
            ${ev.invitation_id ? `<div class="cell-sub mono">${escapeHtml(ev.invitation_id)}</div>` : ""}
          </td>
          <td>${sigBadge}</td>
          <td>
            ${statusBadge}
            ${reasonLine}
          </td>
          <td>
            <details class="payload-details">
              <summary>Inspect JSON</summary>
              <pre class="json-pre">${escapeHtml(prettyJson(ev.raw_payload))}</pre>
            </details>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function loadWebhooks() {
  const { ok, body } = await apiJson("/api/poc/webhooks?limit=100");
  if (ok && Array.isArray(body?.data)) {
    state.webhooks = body.data;
    renderWebhooksTable();
  }
}

async function toggleSimulate500(enabled) {
  const { ok, body } = await apiJson("/api/poc/webhooks/simulate-failure", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  if (ok && body) {
    if (state.config) state.config.simulate_webhook_500 = body.simulate_webhook_500;
    document.getElementById("sim-500-banner").classList.toggle("hidden", !body.simulate_webhook_500);
    showToast(
      body.simulate_webhook_500
        ? "Webhook receiver will now return HTTP 500 (test mode)"
        : "Webhook receiver restored to normal mode",
      body.simulate_webhook_500 ? "error" : "success"
    );
  }
}

// --- Real-Time SSE Updates ---

function connectSSE() {
  const sseBadge = document.getElementById("badge-sse");
  const source = new EventSource("/api/poc/events");

  source.onopen = () => {
    sseBadge.className = "badge badge-ok";
    sseBadge.innerHTML = `<span class="dot"></span> Live`;
  };

  source.onerror = () => {
    sseBadge.className = "badge badge-warn";
    sseBadge.innerHTML = `<span class="dot"></span> Reconnecting…`;
  };

  source.addEventListener("webhook_received", async (evt) => {
    await loadWebhooks();
    try {
      const parsed = JSON.parse(evt.data);
      const d = parsed?.delivery;
      if (d) {
        const label = d.signature_valid
          ? d.is_duplicate
            ? `Duplicate webhook ignored: ${d.event_type}`
            : `Webhook received: ${d.event_type}`
          : `Rejected invalid webhook (${d.http_status})`;
        showToast(label, d.signature_valid && d.http_status === 200 ? "success" : "error");
      }
    } catch {
      // ignore parse errors
    }
  });

  source.addEventListener("invitation_updated", async () => {
    await loadInvitations();
  });

  source.addEventListener("config_updated", (evt) => {
    try {
      state.config = JSON.parse(evt.data);
      renderConfig();
    } catch {
      // ignore
    }
  });
}

// --- Navigation & Event Binding ---

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `panel-${tabName}`);
  });
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("btn-reload-env").addEventListener("click", reloadEnv);
  document.getElementById("btn-refresh-assessments").addEventListener("click", loadAssessments);
  document.getElementById("assessment-select").addEventListener("change", renderAssessmentMeta);

  document.getElementById("external-ref-id").addEventListener("input", syncDefaultReturnUrl);
  document.getElementById("return-url").addEventListener("input", () => {
    state.returnUrlManuallyEdited = true;
  });

  document.getElementById("assign-form").addEventListener("submit", handleAssignSubmit);
  document.getElementById("btn-reset-form").addEventListener("click", () => {
    document.getElementById("candidate-name").value = "";
    document.getElementById("candidate-email").value = "";
    document.getElementById("expiry-hours").value = "";
    document.getElementById("send-email").checked = false;
    state.returnUrlManuallyEdited = false;
    syncDefaultReturnUrl();
    document.getElementById("assign-error").classList.add("hidden");
  });

  document.getElementById("btn-copy-res-url").addEventListener("click", () => {
    const url = document.getElementById("res-invite-url").textContent.trim();
    if (url && url !== "—") copyText(url, "Invite URL");
  });

  document.getElementById("btn-idempotent-retry").addEventListener("click", handleIdempotentRetry);

  document.getElementById("btn-refresh-candidates").addEventListener("click", loadInvitations);
  document.getElementById("status-filter-pills").addEventListener("click", (e) => {
    const btn = e.target.closest(".filter-pill");
    if (!btn) return;
    state.statusFilter = btn.dataset.filter;
    document.querySelectorAll(".filter-pill").forEach((p) => {
      p.classList.toggle("active", p === btn);
    });
    renderCandidatesTable();
  });

  document.getElementById("candidates-tbody").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.action;
    const id = btn.dataset.id;

    if (action === "copy-url") {
      copyText(btn.dataset.url || "", "Invite URL");
      return;
    }

    btn.disabled = true;
    try {
      if (action === "sync") await syncInvitation(id);
      else if (action === "cancel") await cancelInvitation(id);
      else if (action === "pdf-api") await downloadPdfViaApi(id);
      else if (action === "json-report") await viewJsonScorecard(id);
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btn-refresh-webhooks").addEventListener("click", loadWebhooks);
  document.getElementById("btn-copy-webhook-url").addEventListener("click", () => {
    const url = document.getElementById("webhook-endpoint-url").textContent.trim();
    copyText(url, "Webhook URL");
  });
  document.getElementById("toggle-sim-500").addEventListener("change", (e) => {
    toggleSimulate500(e.target.checked);
  });

  const modal = document.getElementById("scorecard-modal");
  document.getElementById("btn-close-scorecard").addEventListener("click", () => {
    modal.classList.add("hidden");
  });
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") modal.classList.add("hidden");
  });
}

async function init() {
  bindEvents();
  await loadConfig();
  await Promise.all([loadAssessments(), loadInvitations(), loadWebhooks()]);
  connectSSE();
}

init();
