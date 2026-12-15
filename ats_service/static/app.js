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

function initTabs(resultsRoot, onTabSwitch) {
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

  function activateTab(targetTab, focusTab = false) {
    if (typeof onTabSwitch === "function") onTabSwitch();
    for (const tab of tabs) {
      const isSelected = tab === targetTab;
      tab.setAttribute("aria-selected", String(isSelected));
      tab.tabIndex = isSelected ? 0 : -1;
      const panel = panels[tab.id];
      if (panel) panel.hidden = !isSelected;
    }
    if (resultsRoot) {
      while (resultsRoot.firstChild) resultsRoot.removeChild(resultsRoot.firstChild);
      resultsRoot.hidden = true;
    }
    if (focusTab && targetTab) targetTab.focus();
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

  const initiallySelected = tabs.find((t) => t.getAttribute("aria-selected") === "true") || tabs[0];
  if (initiallySelected) activateTab(initiallySelected, false);
}

function initApp() {
  const resultsRoot = document.getElementById("results-root");
  let activeController = null;

  function abortActiveCheck() {
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
  }

  function startCheckRequest() {
    abortActiveCheck();
    activeController = new AbortController();
    return activeController;
  }

  initTabs(resultsRoot, abortActiveCheck);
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
      }

      const controller = startCheckRequest();
      setButtonLoading(fullSubmit, true, "Scoring 5 Lenses...");
      showLoadingCard(resultsRoot, "Scoring your CV across 5 ATS lenses...");
      try {
        const res = await fetch("/api/v1/check/full", {
          method: "POST",
          body: fd,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (!res.ok) {
          const errObj = await parseErrorResponse(res);
          if (controller.signal.aborted) return;
          renderError(resultsRoot, errObj, () => fullCvCtrl.switchToPaste());
        } else {
          const data = await res.json();
          if (controller.signal.aborted) return;
          renderFullResult(resultsRoot, data);
        }
        revealResults(resultsRoot);
      } catch (err) {
        if (err && err.name === "AbortError") return;
        renderError(
          resultsRoot,
          { code: "ERR_NETWORK", message: "Could not reach the ATS service. Please try again." },
          () => fullCvCtrl.switchToPaste()
        );
        revealResults(resultsRoot);
      } finally {
        if (activeController === controller) activeController = null;
        setButtonLoading(fullSubmit, false);
      }
    });
  }

  // Tab 2: JD Analyzer
  const jdForm = document.getElementById("jd-form");
  const jdTitle = document.getElementById("jd-title");
  const jdCompany = document.getElementById("jd-company");
  const jdOnlyText = document.getElementById("jd-only-text");
  const jdError = document.getElementById("jd-error");
  const jdSubmit = document.getElementById("jd-submit");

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

      const controller = startCheckRequest();
      setButtonLoading(jdSubmit, true, "Analyzing JD...");
      showLoadingCard(resultsRoot, "Analyzing job description requirements...");
      try {
        const res = await fetch("/api/v1/check/jd", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            jd_text: jd,
            title: jdTitle ? jdTitle.value.trim() : "",
            company: jdCompany ? jdCompany.value.trim() : "",
          }),
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (!res.ok) {
          const errObj = await parseErrorResponse(res);
          if (controller.signal.aborted) return;
          renderError(resultsRoot, errObj);
        } else {
          const data = await res.json();
          if (controller.signal.aborted) return;
          renderJdResult(resultsRoot, data);
        }
        revealResults(resultsRoot);
      } catch (err) {
        if (err && err.name === "AbortError") return;
        renderError(resultsRoot, {
          code: "ERR_NETWORK",
          message: "Could not reach the ATS service. Please try again.",
        });
        revealResults(resultsRoot);
      } finally {
        if (activeController === controller) activeController = null;
        setButtonLoading(jdSubmit, false);
      }
    });
  }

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

  if (cvForm) {
    cvForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      clearInlineError(cvError);

      const fd = new FormData();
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
      }

      const controller = startCheckRequest();
      setButtonLoading(cvSubmit, true, "Auditing CV...");
      showLoadingCard(resultsRoot, "Auditing CV parsability and readiness...");
      try {
        const res = await fetch("/api/v1/check/cv", {
          method: "POST",
          body: fd,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (!res.ok) {
          const errObj = await parseErrorResponse(res);
          if (controller.signal.aborted) return;
          renderError(resultsRoot, errObj, () => cvOnlyCtrl.switchToPaste());
        } else {
          const data = await res.json();
          if (controller.signal.aborted) return;
          renderCvResult(resultsRoot, data);
        }
        revealResults(resultsRoot);
      } catch (err) {
        if (err && err.name === "AbortError") return;
        renderError(
          resultsRoot,
          { code: "ERR_NETWORK", message: "Could not reach the ATS service. Please try again." },
          () => cvOnlyCtrl.switchToPaste()
        );
        revealResults(resultsRoot);
      } finally {
        if (activeController === controller) activeController = null;
        setButtonLoading(cvSubmit, false);
      }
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
