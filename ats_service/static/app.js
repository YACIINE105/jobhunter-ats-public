import {
  renderFullResult,
  renderJdResult,
  renderCvResult,
  renderError,
} from "./render.js";

const MAX_FILE_BYTES = 2 * 1024 * 1024;
const ALLOWED_EXTENSIONS = new Set([".pdf", ".docx", ".txt"]);
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getExtension(filename) {
  const idx = filename.lastIndexOf(".");
  return idx === -1 ? "" : filename.slice(idx).toLowerCase();
}

function validateFile(file) {
  if (!file) return "Please select a file.";
  const ext = getExtension(file.name || "");
  if (!ALLOWED_EXTENSIONS.has(ext)) {
    return "Unsupported file type. Upload a parseable .pdf, .docx, or .txt file.";
  }
  if (file.size <= 0) {
    return "The selected file is empty.";
  }
  if (file.size > MAX_FILE_BYTES) {
    return `File exceeds the 2 MB limit (${formatBytes(file.size)}).`;
  }
  return null;
}

function showInlineError(errorEl, message) {
  if (!errorEl) return;
  errorEl.textContent = message;
  errorEl.hidden = false;
}

function clearInlineError(errorEl) {
  if (!errorEl) return;
  errorEl.textContent = "";
  errorEl.hidden = true;
}

function setButtonLoading(btn, loading, loadingLabel) {
  if (!btn) return;
  if (loading) {
    if (!btn.dataset.originalLabel) {
      btn.dataset.originalLabel = btn.textContent || "";
    }
    btn.disabled = true;
    btn.classList.add("is-loading");
    btn.textContent = loadingLabel;
  } else {
    btn.disabled = false;
    btn.classList.remove("is-loading");
    if (btn.dataset.originalLabel) {
      btn.textContent = btn.dataset.originalLabel;
    }
  }
}

function revealResults(resultsRoot) {
  resultsRoot.hidden = false;
  resultsRoot.scrollIntoView({ behavior: "smooth", block: "start" });
}

function showLoadingCard(resultsRoot, statusText) {
  if (!resultsRoot) return;
  while (resultsRoot.firstChild) resultsRoot.removeChild(resultsRoot.firstChild);
  const mount = document.createElement("div");
  mount.className = "container ats-results-mount";
  const card = document.createElement("section");
  card.className = "ats-card ats-loading-card";
  card.setAttribute("role", "status");
  const spinner = document.createElement("span");
  spinner.className = "ats-spinner";
  spinner.setAttribute("aria-hidden", "true");
  const label = document.createElement("span");
  label.textContent = statusText;
  card.appendChild(spinner);
  card.appendChild(label);
  mount.appendChild(card);
  resultsRoot.appendChild(mount);
  resultsRoot.hidden = false;
}

async function parseErrorResponse(res) {
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }

  if (payload && typeof payload === "object") {
    if (payload.code || payload.message) {
      return {
        code: String(payload.code || `HTTP_${res.status}`),
        message: String(payload.message || res.statusText || "Request failed."),
      };
    }
    if (typeof payload.detail === "string") {
      return { code: `HTTP_${res.status}`, message: payload.detail };
    }
    if (Array.isArray(payload.detail) && payload.detail.length > 0) {
      const first = payload.detail[0];
      const msg = first && typeof first === "object" && first.msg ? first.msg : String(first);
      return { code: `HTTP_${res.status}`, message: msg };
    }
  }

  return {
    code: `HTTP_${res.status}`,
    message: res.statusText || "Request failed. Please try again.",
  };
}

function createCvInputController({
  dropzone,
  fileInput,
  filePill,
  fileClear,
  pasteToggle,
  textArea,
  errorEl,
}) {
  let selectedFile = null;
  let pasteMode = false;

  const pillName = filePill ? filePill.querySelector(".ats-file-pill-name") : null;
  const pillSize = filePill ? filePill.querySelector(".ats-file-pill-size") : null;

  function syncModeUi() {
    if (pasteToggle) {
      pasteToggle.setAttribute("aria-pressed", String(pasteMode));
      pasteToggle.classList.toggle("is-active", pasteMode);
      pasteToggle.textContent = pasteMode ? "Upload file" : "Paste CV text";
    }
    if (pasteMode) {
      if (dropzone) dropzone.hidden = true;
      if (filePill) filePill.hidden = true;
      if (textArea) textArea.hidden = false;
    } else {
      if (textArea) textArea.hidden = true;
      if (dropzone) dropzone.hidden = false;
      if (filePill) filePill.hidden = !selectedFile;
    }
  }

  function setFile(file) {
    clearInlineError(errorEl);
    const err = validateFile(file);
    if (err) {
      selectedFile = null;
      if (fileInput) fileInput.value = "";
      if (filePill) filePill.hidden = true;
      showInlineError(errorEl, err);
      return false;
    }
    selectedFile = file;
    if (pillName) pillName.textContent = file.name;
    if (pillSize) pillSize.textContent = formatBytes(file.size);
    if (filePill && !pasteMode) filePill.hidden = false;
    return true;
  }

  function clearFile() {
    selectedFile = null;
    if (fileInput) fileInput.value = "";
    if (filePill) filePill.hidden = true;
    clearInlineError(errorEl);
  }

  function setPasteMode(enabled, focusText = false) {
    pasteMode = Boolean(enabled);
    clearInlineError(errorEl);
    syncModeUi();
    if (pasteMode && focusText && textArea) {
      textArea.focus();
      textArea.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  if (fileInput) {
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (file) setFile(file);
    });
  }

  if (fileClear) {
    fileClear.addEventListener("click", () => clearFile());
  }

  if (dropzone) {
    const onDragOver = (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.add("is-dragover");
    };
    const onDragLeave = (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove("is-dragover");
    };
    dropzone.addEventListener("dragenter", onDragOver);
    dropzone.addEventListener("dragover", onDragOver);
    dropzone.addEventListener("dragleave", onDragLeave);
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove("is-dragover");
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (file) setFile(file);
    });
  }

  if (pasteToggle) {
    pasteToggle.addEventListener("click", () => {
      setPasteMode(!pasteMode, !pasteMode);
    });
  }

  syncModeUi();

  return {
    isPasteMode: () => pasteMode,
    getFile: () => selectedFile,
    getText: () => (textArea ? textArea.value.trim() : ""),
    switchToPaste: () => setPasteMode(true, true),
  };
}

function focusResultHeading(container) {
  if (!container) return;
  const heading = container.querySelector(".ats-card-title, h1, h2, h3");
  if (!heading) return;
  if (!heading.hasAttribute("tabindex")) {
    heading.setAttribute("tabindex", "-1");
  }
  heading.focus({ preventScroll: true });
}

function getModeLabel(mode) {
  if (mode === "jd") return "JD Analyzer";
  if (mode === "cv") return "CV Self-Check";
  return "Full ATS Check";
}

function formatDiscardMessage(state, reason) {
  const parts = [];
  if (state.dirtyDraft) parts.push("unsaved draft edits");
  if (state.appliedCount > 0) {
    parts.push(`${state.appliedCount} applied ${state.appliedCount === 1 ? "change" : "changes"}`);
  }
  const detail = parts.join(" and ") || "current edits";
  if (reason === "switch") {
    return `Switching modes will discard ${detail}. Continue?`;
  }
  if (reason === "clear") {
    return `Clearing results will discard ${detail}. Continue?`;
  }
  if (reason === "replace-changed") {
    return `Your edits changed while the new check was running. Replacing results will discard ${detail}. Continue?`;
  }
  return `Running a new check will discard ${detail}. Continue?`;
}

function initTabs(tabs, panels, initiallySelected, onTabSwitch) {
  let currentTab = initiallySelected || tabs[0] || null;

  function applyTabUi(targetTab, focusTab = false) {
    currentTab = targetTab;
    for (const tab of tabs) {
      const isSelected = tab === targetTab;
      tab.setAttribute("aria-selected", String(isSelected));
      tab.tabIndex = isSelected ? 0 : -1;
      const panel = panels[tab.id];
      if (panel) panel.hidden = !isSelected;
    }
    if (focusTab && targetTab) targetTab.focus();
  }

  function activateTab(targetTab, focusTab = false) {
    if (!targetTab || targetTab === currentTab) return;
    if (typeof onTabSwitch === "function") {
      const allowed = onTabSwitch(targetTab, currentTab);
      if (allowed === false) return;
    }
    applyTabUi(targetTab, focusTab);
  }

  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => activateTab(tab, false));
    tab.addEventListener("keydown", (e) => {
      let nextIdx = null;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = tabs.length - 1;
      if (nextIdx !== null) {
        e.preventDefault();
        activateTab(tabs[nextIdx], true);
      }
    });
  });

  if (currentTab) applyTabUi(currentTab, false);

  return {
    getActiveTab: () => currentTab,
    getActiveMode: () => (currentTab && currentTab.dataset ? currentTab.dataset.mode : "full"),
  };
}

function initApp() {
  const resultsRoot = document.getElementById("results-root");
  const statusLive = document.getElementById("ats-status-live");
  const workbenchInputs = document.getElementById("ats-workbench-inputs");
  const summaryBar = document.getElementById("ats-input-summary-bar");
  const summaryMode = document.getElementById("ats-summary-mode");
  const summarySource = document.getElementById("ats-summary-source");
  const summaryTarget = document.getElementById("ats-summary-target");
  const changeInputBtn = document.getElementById("ats-change-input-btn");

  const tabs = [
    document.getElementById("tab-full"),
    document.getElementById("tab-jd"),
    document.getElementById("tab-cv"),
  ].filter(Boolean);

  const panels = {
    "tab-full": document.getElementById("panel-full"),
    "tab-jd": document.getElementById("panel-jd"),
    "tab-cv": document.getElementById("panel-cv"),
  };

  let activeController = null;
  let latestRequestToken = 0;
  let currentCheckData = null;
  let hasMountedResult = false;
  let resultsMutationSeq = 0;
  let announceTimer = null;

  function announceStatus(message) {
    if (!statusLive) return;
    const text = String(message || "").trim();
    if (!text) return;
    if (announceTimer) {
      clearTimeout(announceTimer);
      announceTimer = null;
    }
    if (statusLive.textContent === text) {
      statusLive.textContent = "";
      announceTimer = setTimeout(() => {
        statusLive.textContent = text;
        announceTimer = null;
      }, 20);
    } else {
      statusLive.textContent = text;
    }
  }

  function getStudioVersion(checkData) {
    const studio = window.AtsFixStudio;
    if (!studio || !checkData || typeof studio.getBuildState !== "function") return null;
    try {
      const bs = studio.getBuildState(checkData);
      if (!bs || bs.version === undefined || bs.version === null) return null;
      const num = Number(bs.version);
      return Number.isFinite(num) ? num : String(bs.version);
    } catch {
      return null;
    }
  }

  function getSessionGuardState() {
    let dirtyDraft = false;
    try {
      if (window.AtsRender && typeof window.AtsRender.hasDirtyDraft === "function") {
        dirtyDraft = Boolean(window.AtsRender.hasDirtyDraft());
      }
    } catch {
      dirtyDraft = false;
    }

    let appliedCount = 0;
    const studio = window.AtsFixStudio;
    if (studio && currentCheckData) {
      try {
        if (typeof studio.getAppliedSummaryCounts === "function") {
          const counts = studio.getAppliedSummaryCounts(currentCheckData);
          if (counts && typeof counts.total === "number" && Number.isFinite(counts.total)) {
            appliedCount = Math.max(appliedCount, counts.total);
          }
        }
      } catch {
        // ignore studio read errors
      }
      try {
        if (typeof studio.getBuildState === "function") {
          const bs = studio.getBuildState(currentCheckData);
          if (bs) {
            const bsPending = Number(bs.pendingCount ?? bs.pending_count ?? 0);
            const bsApplied = Number(bs.appliedCount ?? bs.applied_count ?? 0);
            if (Number.isFinite(bsPending) && bsPending > 0) {
              appliedCount = Math.max(appliedCount, bsPending);
            }
            if (Number.isFinite(bsApplied) && bsApplied > 0) {
              appliedCount = Math.max(appliedCount, bsApplied);
            }
          }
        }
      } catch {
        // ignore studio read errors
      }
    }

    return {
      dirtyDraft,
      appliedCount,
      hasWork: dirtyDraft || appliedCount > 0,
    };
  }

  function confirmDiscard(reason) {
    const state = getSessionGuardState();
    if (!state.hasWork) return true;
    return window.confirm(formatDiscardMessage(state, reason));
  }

  function captureSessionSnapshot() {
    const state = getSessionGuardState();
    return {
      hadMountedResult: hasMountedResult,
      sessionRef: currentCheckData,
      dirtyDraft: state.dirtyDraft,
      appliedCount: state.appliedCount,
      version: getStudioVersion(currentCheckData),
      mutationSeq: resultsMutationSeq,
    };
  }

  function didEditsChangeSince(snapshot) {
    if (!snapshot || !snapshot.hadMountedResult || !hasMountedResult) return false;
    const now = getSessionGuardState();
    if (!now.hasWork) return false;
    const nowVersion = getStudioVersion(currentCheckData);
    if (now.dirtyDraft && !snapshot.dirtyDraft) return true;
    if (now.appliedCount !== snapshot.appliedCount) return true;
    if (nowVersion !== null && snapshot.version !== null && nowVersion !== snapshot.version) {
      return true;
    }
    if (resultsMutationSeq !== snapshot.mutationSeq) return true;
    return false;
  }

  function abortActiveCheck() {
    latestRequestToken += 1;
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
  }

  function startCheckRequest() {
    abortActiveCheck();
    const token = latestRequestToken;
    const controller = new AbortController();
    activeController = controller;
    return { controller, token };
  }

  function disposeActiveResults() {
    try {
      if (window.AtsRender && typeof window.AtsRender.disposePreview === "function") {
        window.AtsRender.disposePreview();
      }
    } catch {
      // ignore preview disposal errors during transition
    }
    currentCheckData = null;
    hasMountedResult = false;
    if (resultsRoot) {
      while (resultsRoot.firstChild) resultsRoot.removeChild(resultsRoot.firstChild);
      resultsRoot.hidden = true;
    }
  }

  function setInputsExpanded(expanded) {
    if (workbenchInputs) workbenchInputs.hidden = !expanded;
    if (changeInputBtn) {
      changeInputBtn.setAttribute("aria-expanded", String(Boolean(expanded)));
      changeInputBtn.textContent = expanded ? "Hide inputs" : "Change CV / JD";
    }
  }

  function collapseInputsWithSummary(mode, sourceLabel, targetLabel) {
    if (summaryMode) summaryMode.textContent = getModeLabel(mode);
    if (summarySource) summarySource.textContent = sourceLabel || "Submitted input";
    if (summaryTarget) {
      const cleanTarget = String(targetLabel || "").trim();
      summaryTarget.textContent = cleanTarget;
      summaryTarget.hidden = !cleanTarget;
    }
    if (summaryBar) summaryBar.hidden = false;
    setInputsExpanded(false);
  }

  function resetSummaryBar() {
    if (summaryBar) summaryBar.hidden = true;
    if (summarySource) summarySource.textContent = "";
    if (summaryTarget) {
      summaryTarget.textContent = "";
      summaryTarget.hidden = true;
    }
    setInputsExpanded(true);
  }

  function focusActiveForm(mode) {
    if (mode === "jd") {
      const el = document.getElementById("jd-only-text") || document.getElementById("jd-form");
      if (el) {
        if (!el.matches("input, textarea, select, button") && !el.hasAttribute("tabindex")) {
          el.setAttribute("tabindex", "-1");
        }
        el.focus();
      }
      return;
    }
    if (mode === "cv") {
      const el =
        (cvOnlyCtrl && cvOnlyCtrl.isPasteMode()
          ? document.getElementById("cv-only-text")
          : document.getElementById("cv-file")) || document.getElementById("cv-form");
      if (el) el.focus();
      return;
    }
    const el =
      (fullCvCtrl && fullCvCtrl.isPasteMode()
        ? document.getElementById("full-cv-text")
        : document.getElementById("full-file")) ||
      document.getElementById("full-jd-text") ||
      document.getElementById("full-form");
    if (el) el.focus();
  }

  function handleClearResults() {
    if (!confirmDiscard("clear")) {
      announceStatus("Clear cancelled. Current edits kept.");
      return;
    }
    abortActiveCheck();
    disposeActiveResults();
    resetSummaryBar();
    announceStatus("Results cleared.");
    focusActiveForm(tabCtrl.getActiveMode());
  }

  if (resultsRoot) {
    resultsRoot.addEventListener("input", () => {
      resultsMutationSeq += 1;
    });
    resultsRoot.addEventListener(
      "click",
      (e) => {
        const clearBtn = e.target && e.target.closest ? e.target.closest(".ats-clear-btn") : null;
        if (!clearBtn) return;
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        handleClearResults();
      },
      true
    );
  }

  document.addEventListener("ats-studio-state-change", () => {
    resultsMutationSeq += 1;
  });

  const initiallySelected = tabs.find((t) => t.getAttribute("aria-selected") === "true") || tabs[0];
  const tabCtrl = initTabs(tabs, panels, initiallySelected, (nextTab) => {
    if (!confirmDiscard("switch")) {
      announceStatus("Mode switch cancelled. Current edits kept.");
      return false;
    }
    abortActiveCheck();
    disposeActiveResults();
    resetSummaryBar();
    const nextMode = nextTab && nextTab.dataset ? nextTab.dataset.mode : "full";
    announceStatus(`Switched to ${getModeLabel(nextMode)}.`);
    return true;
  });

  if (!resultsRoot) return;

  // Tab 1: Full ATS Check
  const fullForm = document.getElementById("full-form");
  const fullError = document.getElementById("full-error");
  const fullSubmit = document.getElementById("full-submit");
  const fullJdText = document.getElementById("full-jd-text");
  const fullProfile = document.getElementById("full-ats-profile");

  const fullCvCtrl = createCvInputController({
    dropzone: document.getElementById("full-dropzone"),
    fileInput: document.getElementById("full-file"),
    filePill: document.getElementById("full-file-pill"),
    fileClear: document.getElementById("full-file-clear"),
    pasteToggle: document.getElementById("full-paste-toggle"),
    textArea: document.getElementById("full-cv-text"),
    errorEl: fullError,
  });

  // Tab 2: JD Analyzer
  const jdForm = document.getElementById("jd-form");
  const jdTitle = document.getElementById("jd-title");
  const jdCompany = document.getElementById("jd-company");
  const jdOnlyText = document.getElementById("jd-only-text");
  const jdError = document.getElementById("jd-error");
  const jdSubmit = document.getElementById("jd-submit");

  // Tab 3: CV Self-Check
  const cvForm = document.getElementById("cv-form");
  const cvError = document.getElementById("cv-error");
  const cvSubmit = document.getElementById("cv-submit");

  const cvOnlyCtrl = createCvInputController({
    dropzone: document.getElementById("cv-dropzone"),
    fileInput: document.getElementById("cv-file"),
    filePill: document.getElementById("cv-file-pill"),
    fileClear: document.getElementById("cv-file-clear"),
    pasteToggle: document.getElementById("cv-paste-toggle"),
    textArea: document.getElementById("cv-only-text"),
    errorEl: cvError,
  });

  if (changeInputBtn) {
    changeInputBtn.addEventListener("click", () => {
      const willExpand = Boolean(workbenchInputs && workbenchInputs.hidden);
      setInputsExpanded(willExpand);
      if (willExpand) {
        focusActiveForm(tabCtrl.getActiveMode());
      } else {
        changeInputBtn.focus();
      }
    });
  }

  async function runCheck({
    mode,
    url,
    fetchOptions,
    submittedJd,
    submitBtn,
    errorEl,
    loadingLabel,
    loadingStatus,
    renderSuccess,
    buildSummary,
    buildAnnouncement,
    onSwitchToPaste,
  }) {
    if (!confirmDiscard("replace")) {
      announceStatus("New check cancelled. Current edits kept.");
      return;
    }

    const snapshot = captureSessionSnapshot();
    const { controller, token } = startCheckRequest();
    const keepExistingMounted = hasMountedResult;

    setButtonLoading(submitBtn, true, loadingLabel);
    announceStatus(loadingStatus);
    if (!keepExistingMounted) {
      showLoadingCard(resultsRoot, loadingStatus);
    }

    try {
      const res = await fetch(url, {
        ...fetchOptions,
        signal: controller.signal,
      });
      if (controller.signal.aborted || token !== latestRequestToken) return;

      if (!res.ok) {
        const errObj = await parseErrorResponse(res);
        if (controller.signal.aborted || token !== latestRequestToken) return;
        if (keepExistingMounted && hasMountedResult) {
          showInlineError(errorEl, errObj.message);
          announceStatus(`Check failed. Current results kept. ${errObj.message}`);
        } else {
          renderError(resultsRoot, errObj, onSwitchToPaste);
          revealResults(resultsRoot);
          focusResultHeading(resultsRoot);
          announceStatus(errObj.message);
        }
        return;
      }

      const data = await res.json();
      if (controller.signal.aborted || token !== latestRequestToken) return;

      if (didEditsChangeSince(snapshot)) {
        const confirmed = window.confirm(
          formatDiscardMessage(getSessionGuardState(), "replace-changed")
        );
        if (!confirmed || controller.signal.aborted || token !== latestRequestToken) {
          announceStatus("Replacement cancelled. Current edits kept.");
          return;
        }
      }

      disposeActiveResults();
      if (data && typeof data === "object") {
        if (typeof submittedJd === "string") {
          data.jd_text = submittedJd;
        } else if (mode === "cv") {
          data.jd_text = "";
        }
        data._check_mode = mode;
      }
      renderSuccess(resultsRoot, data);
      currentCheckData = data;
      hasMountedResult = true;

      const summary = buildSummary(data);
      collapseInputsWithSummary(mode, summary.source, summary.target);
      revealResults(resultsRoot);
      focusResultHeading(resultsRoot);
      announceStatus(buildAnnouncement(data));
    } catch (err) {
      if ((err && err.name === "AbortError") || token !== latestRequestToken) return;
      const errObj = {
        code: "ERR_NETWORK",
        message: "Could not reach the ATS service. Please try again.",
      };
      if (keepExistingMounted && hasMountedResult) {
        showInlineError(errorEl, errObj.message);
        announceStatus(`Check failed. Current results kept. ${errObj.message}`);
      } else {
        renderError(resultsRoot, errObj, onSwitchToPaste);
        revealResults(resultsRoot);
        focusResultHeading(resultsRoot);
        announceStatus(errObj.message);
      }
    } finally {
      if (activeController === controller) activeController = null;
      setButtonLoading(submitBtn, false);
    }
  }

  if (fullForm) {
    fullForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearInlineError(fullError);

      const jd = fullJdText ? fullJdText.value.trim() : "";
      if (!jd) {
        showInlineError(fullError, "Please paste the job description before running the check.");
        if (fullJdText) fullJdText.focus();
        return;
      }

      const fd = new FormData();
      fd.append("jd_text", jd);
      fd.append("ats_profile", fullProfile ? fullProfile.value : "generic");

      let sourceLabel = "Pasted CV";
      if (fullCvCtrl.isPasteMode()) {
        const cvText = fullCvCtrl.getText();
        if (!cvText) {
          showInlineError(fullError, "Please paste your CV text or switch to file upload.");
          return;
        }
        fd.append("cv_text", cvText);
      } else {
        const file = fullCvCtrl.getFile();
        if (!file) {
          showInlineError(fullError, "Please upload a CV (.pdf, .docx, .txt) or paste CV text.");
          return;
        }
        fd.append("cv_file", file);
        sourceLabel = file.name || "Uploaded CV";
      }

      const profileLabel =
        fullProfile && fullProfile.selectedOptions && fullProfile.selectedOptions[0]
          ? fullProfile.selectedOptions[0].textContent.trim()
          : "";

      await runCheck({
        mode: "full",
        url: "/api/v1/check/full",
        fetchOptions: { method: "POST", body: fd },
        submittedJd: jd,
        submitBtn: fullSubmit,
        errorEl: fullError,
        loadingLabel: "Scoring 5 Lenses...",
        loadingStatus: "Scoring your CV across 5 ATS lenses...",
        renderSuccess: renderFullResult,
        buildSummary: (data) => {
          const role = String(
            (data && (data.target_title || data.title || (data.jd && data.jd.title))) || ""
          ).trim();
          const target = [role, profileLabel].filter(Boolean).join(" · ");
          return { source: sourceLabel, target };
        },
        buildAnnouncement: (data) => {
          const rawScore = data && (data.score ?? data.overall_score);
          if (typeof rawScore === "number" && Number.isFinite(rawScore)) {
            return `Full ATS check complete. Score ${Math.round(rawScore)} out of 100.`;
          }
          return "Full ATS check complete.";
        },
        onSwitchToPaste: () => fullCvCtrl.switchToPaste(),
      });
    });
  }

  if (jdForm) {
    jdForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearInlineError(jdError);

      const jd = jdOnlyText ? jdOnlyText.value.trim() : "";
      if (!jd) {
        showInlineError(jdError, "Please paste a job description to analyze.");
        if (jdOnlyText) jdOnlyText.focus();
        return;
      }

      const titleVal = jdTitle ? jdTitle.value.trim() : "";
      const companyVal = jdCompany ? jdCompany.value.trim() : "";

      await runCheck({
        mode: "jd",
        url: "/api/v1/check/jd",
        fetchOptions: {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            jd_text: jd,
            title: titleVal,
            company: companyVal,
          }),
        },
        submitBtn: jdSubmit,
        errorEl: jdError,
        loadingLabel: "Analyzing JD...",
        loadingStatus: "Analyzing job description requirements...",
        renderSuccess: renderJdResult,
        buildSummary: (data) => {
          const role = String((data && data.title) || titleVal || "").trim();
          const company = String((data && data.company) || companyVal || "").trim();
          return {
            source: role || "Pasted job description",
            target: company,
          };
        },
        buildAnnouncement: () => "Job description analysis complete.",
      });
    });
  }

  if (cvForm) {
    cvForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearInlineError(cvError);

      const fd = new FormData();
      let sourceLabel = "Pasted CV";
      if (cvOnlyCtrl.isPasteMode()) {
        const cvText = cvOnlyCtrl.getText();
        if (!cvText) {
          showInlineError(cvError, "Please paste your CV text or switch to file upload.");
          return;
        }
        fd.append("cv_text", cvText);
      } else {
        const file = cvOnlyCtrl.getFile();
        if (!file) {
          showInlineError(cvError, "Please upload a CV (.pdf, .docx, .txt) or paste CV text.");
          return;
        }
        fd.append("cv_file", file);
        sourceLabel = file.name || "Uploaded CV";
      }

      await runCheck({
        mode: "cv",
        url: "/api/v1/check/cv",
        fetchOptions: { method: "POST", body: fd },
        submittedJd: "",
        submitBtn: cvSubmit,
        errorEl: cvError,
        loadingLabel: "Auditing CV...",
        loadingStatus: "Auditing CV parseability and readiness...",
        renderSuccess: renderCvResult,
        buildSummary: () => ({ source: sourceLabel, target: "Parseability audit" }),
        buildAnnouncement: () => "CV self-check complete.",
        onSwitchToPaste: () => cvOnlyCtrl.switchToPaste(),
      });
    });
  }

  // Waitlist form
  const waitlistForm = document.getElementById("waitlist-form");
  const waitlistEmail = document.getElementById("waitlist-email");
  const waitlistStatus = document.getElementById("waitlist-status");
  const waitlistBtn = waitlistForm ? waitlistForm.querySelector("button[type='submit']") : null;

  if (waitlistForm) {
    waitlistForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (waitlistStatus) {
        waitlistStatus.hidden = true;
        waitlistStatus.classList.remove("is-error");
      }

      const email = waitlistEmail ? waitlistEmail.value.trim() : "";
      if (!email || !EMAIL_RE.test(email)) {
        if (waitlistStatus) {
          waitlistStatus.textContent = "Please enter a valid email address.";
          waitlistStatus.classList.add("is-error");
          waitlistStatus.hidden = false;
        }
        if (waitlistEmail) waitlistEmail.focus();
        return;
      }

      setButtonLoading(waitlistBtn, true, "Joining...");
      try {
        const res = await fetch("/api/v1/waitlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email }),
        });
        if (!res.ok) {
          const errObj = await parseErrorResponse(res);
          if (waitlistStatus) {
            waitlistStatus.textContent = errObj.message;
            waitlistStatus.classList.add("is-error");
            waitlistStatus.hidden = false;
          }
        } else {
          const data = await res.json();
          if (waitlistStatus) {
            waitlistStatus.textContent = data.message || "You're on the early-access waitlist.";
            waitlistStatus.classList.remove("is-error");
            waitlistStatus.hidden = false;
          }
          if (waitlistEmail) waitlistEmail.value = "";
        }
      } catch {
        if (waitlistStatus) {
          waitlistStatus.textContent = "Network error. Please try again.";
          waitlistStatus.classList.add("is-error");
          waitlistStatus.hidden = false;
        }
      } finally {
        setButtonLoading(waitlistBtn, false);
      }
    });
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initApp);
} else {
  initApp();
}
