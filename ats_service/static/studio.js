/* Standalone Public ATS Checker — Slide-Over Fix Studio Drawer (strict 'self' CSP). */
(function () {
  "use strict";

  const BUILD_ENDPOINT = "/api/v1/pdf/build";
  const DOWNLOAD_FILENAME = "ats-optimized-cv.pdf";
  const MAX_SUMMARY_CHARS = 3000;
  const MAX_SKILLS = 80;
  const MAX_ADDITIONAL = 40;

  const PLACEHOLDER_RE =
    /\[\s*(?:x+%?|n+%?|tbd|metric|insert\s+metric|insert\s+[\w\s]{1,24}|todo|placeholder|number|amount|percentage)\s*\]/i;

  const BULLET_PATH_RE = /^(experience|projects)\[(\d+)\]\.bullets\[(\d+)\]$/;

  const ACCENT_PRESETS = [
    { hex: "#1e3a5f", label: "Navy", cls: "ats-studio-swatch--navy" },
    { hex: "#0f4c5c", label: "Teal", cls: "ats-studio-swatch--teal" },
    { hex: "#1f2937", label: "Slate", cls: "ats-studio-swatch--slate" },
    { hex: "#3730a3", label: "Indigo", cls: "ats-studio-swatch--indigo" },
  ];

  const DENSITY_OPTIONS = [
    { value: "compact", label: "Compact" },
    { value: "standard", label: "Standard" },
    { value: "comfortable", label: "Comfortable" },
  ];

  const PAGE_SIZE_OPTIONS = [
    { value: "A4", label: "A4" },
    { value: "Letter", label: "Letter" },
  ];

  const LENS_LABELS = {
    parse: "Parseability",
    keyword: "Keywords",
    evidence: "Impact & Evidence",
    title: "Role Alignment",
    qualifications: "Qualifications",
  };

  let backdropEl = null;
  let drawerEl = null;
  let triggerEl = null;
  let keydownHandler = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function parseVerificationHeader(rawHeader) {
    if (!rawHeader) return null;
    try {
      return JSON.parse(rawHeader);
    } catch (_err) {
      try {
        return JSON.parse(decodeURIComponent(rawHeader));
      } catch (_err2) {
        return null;
      }
    }
  }

  function formatDelta(val) {
    if (typeof val !== "number" || Number.isNaN(val)) return "";
    if (val > 0) return "+" + val.toFixed(1);
    if (val < 0) return val.toFixed(1);
    return "0.0";
  }

  function getScoreNumber(scoreObj) {
    if (!scoreObj || typeof scoreObj !== "object") return null;
    const candidates = [scoreObj.overall_score, scoreObj.score, scoreObj.overall];
    for (const c of candidates) {
      if (typeof c === "number" && !Number.isNaN(c)) return c;
    }
    return null;
  }

  function getLensesMap(scoreObj) {
    if (!scoreObj || typeof scoreObj !== "object") return null;
    if (scoreObj.lenses && typeof scoreObj.lenses === "object") return scoreObj.lenses;
    return null;
  }

  function sanitizeAstForBuild(rawAst) {
    const src = rawAst && typeof rawAst === "object" ? rawAst : {};
    const rawHeader = src.header && typeof src.header === "object" ? src.header : {};
    const header = {
      full_name: String(rawHeader.full_name || ""),
      headline: String(rawHeader.headline || ""),
      email: String(rawHeader.email || ""),
      phone: String(rawHeader.phone || ""),
      location: String(rawHeader.location || ""),
      links: Array.isArray(rawHeader.links)
        ? rawHeader.links.map((x) => String(x || "").trim()).filter(Boolean)
        : [],
    };

    const experience = Array.isArray(src.experience)
      ? src.experience.map((r) => ({
          title: String(r?.title || ""),
          company: String(r?.company || ""),
          location: String(r?.location || ""),
          dates: String(r?.dates || ""),
          bullets: Array.isArray(r?.bullets)
            ? r.bullets.map((b) => String(b || "").trim()).filter(Boolean)
            : [],
        }))
      : [];

    const projects = Array.isArray(src.projects)
      ? src.projects.map((p) => ({
          name: String(p?.name || ""),
          role: String(p?.role || ""),
          dates: String(p?.dates || ""),
          url: String(p?.url || ""),
          tech_stack: Array.isArray(p?.tech_stack)
            ? p.tech_stack.map((t) => String(t || "").trim()).filter(Boolean)
            : [],
          bullets: Array.isArray(p?.bullets)
            ? p.bullets.map((b) => String(b || "").trim()).filter(Boolean)
            : [],
        }))
      : [];

    const education = Array.isArray(src.education)
      ? src.education.map((e) => ({
          degree: String(e?.degree || ""),
          institution: String(e?.institution || ""),
          location: String(e?.location || ""),
          dates: String(e?.dates || ""),
          details: Array.isArray(e?.details)
            ? e.details.map((d) => String(d || "").trim()).filter(Boolean)
            : [],
        }))
      : [];

    return {
      header,
      summary: String(src.summary || ""),
      experience,
      projects,
      skills: Array.isArray(src.skills)
        ? src.skills.map((s) => String(s || "").trim()).filter(Boolean)
        : [],
      education,
      certifications: Array.isArray(src.certifications)
        ? src.certifications.map((c) => String(c || "").trim()).filter(Boolean)
        : [],
      additional: Array.isArray(src.additional)
        ? src.additional.map((a) => String(a || "").trim()).filter(Boolean)
        : [],
      unclassified_blocks: [],
    };
  }

  function setBulletByPath(ast, targetPath, nextText) {
    const match = BULLET_PATH_RE.exec(String(targetPath || ""));
    if (!match) return;
    const sec = match[1];
    const entryIdx = Number(match[2]);
    const bulletIdx = Number(match[3]);
    const list = ast[sec];
    if (!Array.isArray(list) || !list[entryIdx]) return;
    const bullets = list[entryIdx].bullets;
    if (!Array.isArray(bullets) || bulletIdx < 0 || bulletIdx >= bullets.length) return;
    const cleaned = String(nextText || "").trim();
    if (cleaned) {
      bullets[bulletIdx] = cleaned;
    }
  }

  function closeDrawer() {
    if (!backdropEl) return;
    backdropEl.hidden = true;
    document.body.classList.remove("ats-studio-open");
    if (keydownHandler) {
      document.removeEventListener("keydown", keydownHandler);
      keydownHandler = null;
    }
    if (triggerEl && typeof triggerEl.focus === "function") {
      triggerEl.focus();
    }
    triggerEl = null;
  }

  function ensureDrawerShell() {
    if (backdropEl && drawerEl) return;
    backdropEl = el("div", "ats-studio-backdrop");
    backdropEl.hidden = true;

    drawerEl = el("div", "ats-studio-drawer");
    drawerEl.id = "ats-fix-studio-drawer";
    drawerEl.setAttribute("role", "dialog");
    drawerEl.setAttribute("aria-modal", "true");
    drawerEl.setAttribute("aria-labelledby", "ats-studio-title");
    drawerEl.tabIndex = -1;

    backdropEl.addEventListener("click", (evt) => {
      if (evt.target === backdropEl) {
        closeDrawer();
      }
    });

    backdropEl.appendChild(drawerEl);
    document.body.appendChild(backdropEl);
  }

  function extractErrorMessage(status, payload) {
    if (status === 429) {
      return "Rate limit reached. Please wait a moment before rebuilding your PDF.";
    }
    if (status === 503) {
      return "The PDF builder is temporarily busy. Please try again in a few seconds.";
    }
    if (payload && typeof payload === "object") {
      if (
        Array.isArray(payload.errors) &&
        payload.errors.length > 0 &&
        payload.errors[0] &&
        typeof payload.errors[0].msg === "string" &&
        payload.errors[0].msg.trim()
      ) {
        return payload.errors[0].msg.trim();
      }
      if (typeof payload.message === "string" && payload.message.trim()) {
        return payload.message.trim();
      }
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        return payload.detail.trim();
      }
      if (Array.isArray(payload.detail) && payload.detail.length > 0) {
        const first = payload.detail[0];
        if (first && typeof first.msg === "string") {
          return first.msg;
        }
      }
    }
    if (status === 422) {
      return "Validation failed. Remove any placeholder tokens like [XX%] or [TBD] and try again.";
    }
    return "Could not build the ATS PDF. Please try again.";
  }

  function renderProofCard(container, verification, checkData) {
    clearNode(container);
    if (!verification || typeof verification !== "object") {
      container.hidden = true;
      return;
    }

    const head = el("div", "ats-studio-proof-head");
    head.appendChild(el("strong", "ats-studio-proof-title", "Verified Clean-Room PDF"));

    const badges = el("div", "ats-studio-proof-badges");
    const cidClean = verification.cid_clean !== false;
    badges.appendChild(
      el(
        "span",
        "ats-studio-badge " + (cidClean ? "ats-studio-badge--pass" : "ats-studio-badge--warn"),
        cidClean ? "CID-Clean" : "CID Warning"
      )
    );

    if (typeof verification.page_count === "number") {
      const pagesLabel =
        verification.page_count === 1 ? "1 page" : verification.page_count + " pages";
      badges.appendChild(el("span", "ats-studio-badge ats-studio-badge--neutral", pagesLabel));
    }

    if (typeof verification.token_retention_pct === "number") {
      badges.appendChild(
        el(
          "span",
          "ats-studio-badge ats-studio-badge--neutral",
          verification.token_retention_pct.toFixed(1) + "% tokens kept"
        )
      );
    }

    head.appendChild(badges);
    container.appendChild(head);

    const beforeScore =
      getScoreNumber(verification.before_scores) ??
      (typeof checkData?.score === "number" ? checkData.score : null) ??
      (typeof checkData?.overall_score === "number" ? checkData.overall_score : null);
    const afterScore = getScoreNumber(verification.after_scores);
    const deltaOverall =
      typeof verification.delta_overall === "number"
        ? verification.delta_overall
        : beforeScore !== null && afterScore !== null
          ? Number((afterScore - beforeScore).toFixed(1))
          : null;

    if (afterScore !== null) {
      const scoreRow = el("div", "ats-studio-score-delta");
      scoreRow.appendChild(el("span", "ats-studio-score-label", "5-Lens ATS Score:"));
      const scoreText =
        beforeScore !== null
          ? Math.round(beforeScore) + " -> " + Math.round(afterScore)
          : String(Math.round(afterScore));
      scoreRow.appendChild(el("strong", "ats-studio-score-val", scoreText));
      if (deltaOverall !== null) {
        const deltaCls =
          deltaOverall > 0
            ? "ats-studio-delta ats-studio-delta--up"
            : deltaOverall < 0
              ? "ats-studio-delta ats-studio-delta--down"
              : "ats-studio-delta";
        scoreRow.appendChild(el("span", deltaCls, formatDelta(deltaOverall)));
      }
      container.appendChild(scoreRow);
    }

    const afterLenses = getLensesMap(verification.after_scores);
    const deltaLenses = verification.delta_lenses && typeof verification.delta_lenses === "object"
      ? verification.delta_lenses
      : null;

    if (afterLenses) {
      const grid = el("div", "ats-studio-lens-grid");
      for (const [key, label] of Object.entries(LENS_LABELS)) {
        if (typeof afterLenses[key] !== "number") continue;
        const item = el("div", "ats-studio-lens-item");
        item.appendChild(el("span", "ats-studio-lens-name", label));
        let valText = Math.round(afterLenses[key]) + "%";
        if (deltaLenses && typeof deltaLenses[key] === "number" && deltaLenses[key] !== 0) {
          valText += " (" + formatDelta(deltaLenses[key]) + ")";
        }
        item.appendChild(el("span", "ats-studio-lens-val", valText));
        grid.appendChild(item);
      }
      if (grid.childNodes.length > 0) {
        container.appendChild(grid);
      }
    }

    const warnings = Array.isArray(verification.warnings) ? verification.warnings : [];
    if (warnings.length > 0) {
      const warnList = el("ul", "ats-studio-warn-list");
      for (const w of warnings) {
        warnList.appendChild(el("li", "", String(w)));
      }
      container.appendChild(warnList);
    }

    container.hidden = false;
  }

  function openStudio(checkData) {
    if (!checkData || !checkData.cv_ast) return;

    ensureDrawerShell();
    triggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;

    const cvAstBundle = checkData.cv_ast;
    const baseAst = deepClone(cvAstBundle.ast || {});
    const safeFixes = Array.isArray(cvAstBundle.safe_fixes) ? cvAstBundle.safe_fixes : [];
    const metricPrompts = Array.isArray(cvAstBundle.metric_prompts) ? cvAstBundle.metric_prompts : [];
    const optInSkills = Array.isArray(cvAstBundle.opt_in_skills) ? cvAstBundle.opt_in_skills : [];
    const unclassifiedBlocks = Array.isArray(baseAst.unclassified_blocks)
      ? baseAst.unclassified_blocks
      : [];

    const state = {
      safeFixEnabled: new Map(),
      metricEdits: new Map(),
      metricOriginals: new Map(),
      selectedSkills: new Set(),
      rescueDecisions: new Map(),
      density: "standard",
      pageSize: "A4",
      accentHex: ACCENT_PRESETS[0].hex,
      cachedBlob: null,
      building: false,
    };

    for (const fix of safeFixes) {
      state.safeFixEnabled.set(fix.id, true);
    }
    for (const mp of metricPrompts) {
      const text = String(mp.bullet_text || "");
      state.metricEdits.set(mp.id, text);
      state.metricOriginals.set(mp.id, text);
    }
    for (const blk of unclassifiedBlocks) {
      const suggested = blk.suggested_section;
      const defaultDest =
        suggested === "summary" || suggested === "skills" ? suggested : "additional";
      state.rescueDecisions.set(blk.id, defaultDest);
    }

    clearNode(drawerEl);

    // Header
    const header = el("div", "ats-studio-header");
    const headCopy = el("div");
    const title = el("h2", "ats-studio-title", "Fix Studio — Clean ATS PDF");
    title.id = "ats-studio-title";
    headCopy.appendChild(title);
    headCopy.appendChild(
      el("p", "ats-studio-subtitle", "Review deterministic fixes, edit bullets honestly, then build & verify.")
    );
    header.appendChild(headCopy);

    const closeBtn = el("button", "ats-studio-close-btn", "Close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close Fix Studio");
    closeBtn.addEventListener("click", closeDrawer);
    header.appendChild(closeBtn);
    drawerEl.appendChild(header);

    // Scrollable body
    const body = el("div", "ats-studio-body");

    // 1. Transparent Framing Banner
    const banner = el("div", "ats-studio-banner");
    banner.setAttribute("role", "note");
    banner.appendChild(
      el(
        "p",
        "ats-studio-banner-text",
        "ATS-Optimized Clean PDF — rebuilds your CV into an unbroken, single-column ATS-safe PDF while preserving your content."
      )
    );
    body.appendChild(banner);

    const errorBanner = el("div", "ats-studio-error");
    errorBanner.setAttribute("role", "alert");
    errorBanner.hidden = true;

    const proofCard = el("section", "ats-studio-proof-card");
    proofCard.setAttribute("aria-live", "polite");
    proofCard.hidden = true;

    let downloadBtn = null;
    let buildBtn = null;

    function invalidateBuildCache() {
      if (state.cachedBlob) {
        state.cachedBlob = null;
        if (downloadBtn) downloadBtn.disabled = true;
      }
    }

    function showError(msg) {
      errorBanner.textContent = msg;
      errorBanner.hidden = false;
    }

    function clearError() {
      errorBanner.textContent = "";
      errorBanner.hidden = true;
    }

    // 2. Pinned Amber Rescue Tray (Zero-Drop unclassified_blocks[])
    if (unclassifiedBlocks.length > 0) {
      const rescueSection = el("section", "ats-studio-rescue-tray");
      const rescueHead = el("div", "ats-studio-section-head");
      rescueHead.appendChild(
        el(
          "h3",
          "ats-studio-section-title",
          "Unclassified Content Rescue (" + unclassifiedBlocks.length + ")"
        )
      );
      rescueHead.appendChild(
        el(
          "p",
          "ats-studio-section-desc",
          "Nothing from your CV is silently dropped. Choose where to place each rescued line."
        )
      );
      rescueSection.appendChild(rescueHead);

      const rescueList = el("div", "ats-studio-rescue-list");
      for (const blk of unclassifiedBlocks) {
        const item = el("div", "ats-studio-rescue-item");
        item.appendChild(el("p", "ats-studio-rescue-text", blk.text));

        const controls = el("div", "ats-studio-rescue-controls");
        const selId = "ats-rescue-" + blk.id;
        const lbl = el("label", "ats-studio-field-label", "Placement");
        lbl.setAttribute("for", selId);

        const select = el("select", "ats-studio-select");
        select.id = selId;
        const opts = [
          { value: "additional", label: "Keep in Additional Info" },
          { value: "summary", label: "Move to Summary" },
          { value: "skills", label: "Move to Skills" },
          { value: "dismiss", label: "Dismiss (do not include)" },
        ];
        const currentVal = state.rescueDecisions.get(blk.id) || "additional";
        for (const o of opts) {
          const optEl = el("option", "", o.label);
          optEl.value = o.value;
          if (o.value === currentVal) optEl.selected = true;
          select.appendChild(optEl);
        }
        select.addEventListener("change", () => {
          state.rescueDecisions.set(blk.id, select.value);
          invalidateBuildCache();
        });

        controls.appendChild(lbl);
        controls.appendChild(select);
        item.appendChild(controls);
        rescueList.appendChild(item);
      }
      rescueSection.appendChild(rescueList);
      body.appendChild(rescueSection);
    }

    // 3. 1-Click Safe Auto-Fixes
    const fixesSection = el("section", "ats-studio-section");
    const fixesHead = el("div", "ats-studio-section-head ats-studio-section-head--row");
    const fixesTitleWrap = el("div");
    fixesTitleWrap.appendChild(
      el("h3", "ats-studio-section-title", "Safe Auto-Fixes (" + safeFixes.length + ")")
    );
    fixesTitleWrap.appendChild(
      el(
        "p",
        "ats-studio-section-desc",
        "Lossless ATS cleanup (glyphs, standard headings, direct verbs)."
      )
    );
    fixesHead.appendChild(fixesTitleWrap);

    const fixCheckboxes = [];
    if (safeFixes.length > 0) {
      const toggleAllLabel = el("label", "ats-studio-toggle-all");
      const toggleAllCb = el("input", "ats-studio-checkbox");
      toggleAllCb.type = "checkbox";
      toggleAllCb.checked = true;
      toggleAllCb.addEventListener("change", () => {
        const checked = toggleAllCb.checked;
        for (const entry of fixCheckboxes) {
          entry.cb.checked = checked;
          state.safeFixEnabled.set(entry.id, checked);
        }
        invalidateBuildCache();
      });
      toggleAllLabel.appendChild(toggleAllCb);
      toggleAllLabel.appendChild(el("span", "", "Apply All Safe Fixes"));
      fixesHead.appendChild(toggleAllLabel);
    }
    fixesSection.appendChild(fixesHead);

    if (safeFixes.length === 0) {
      fixesSection.appendChild(
        el("p", "ats-studio-empty", "No mechanical formatting or weak-verb issues detected.")
      );
    } else {
      const fixList = el("div", "ats-studio-fix-list");
      for (const fix of safeFixes) {
        const row = el("label", "ats-studio-fix-item");
        const cb = el("input", "ats-studio-checkbox");
        cb.type = "checkbox";
        cb.checked = true;
        cb.addEventListener("change", () => {
          state.safeFixEnabled.set(fix.id, cb.checked);
          invalidateBuildCache();
        });
        fixCheckboxes.push({ id: fix.id, cb });

        const copy = el("div", "ats-studio-fix-copy");
        copy.appendChild(el("span", "ats-studio-fix-reason", fix.reason || fix.kind));
        if (fix.before && fix.after && fix.before !== fix.after) {
          copy.appendChild(
            el("span", "ats-studio-fix-diff", fix.before + " -> " + fix.after)
          );
        }
        row.appendChild(cb);
        row.appendChild(copy);
        fixList.appendChild(row);
      }
      fixesSection.appendChild(fixList);
    }
    body.appendChild(fixesSection);

    // 4. Honest Metric Prompts
    const metricSection = el("section", "ats-studio-section");
    const metricHead = el("div", "ats-studio-section-head");
    metricHead.appendChild(
      el("h3", "ats-studio-section-title", "Honest Metric Prompts (" + metricPrompts.length + ")")
    );
    metricHead.appendChild(
      el(
        "p",
        "ats-studio-section-desc",
        "Optionally strengthen unquantified bullets with real results you achieved. Never use placeholders like [XX%] or [TBD]."
      )
    );
    metricSection.appendChild(metricHead);

    const placeholderWarnMap = new Map();
    if (metricPrompts.length === 0) {
      metricSection.appendChild(
        el("p", "ats-studio-empty", "Your experience and project bullets already contain concrete metrics.")
      );
    } else {
      const metricList = el("div", "ats-studio-metric-list");
      for (const mp of metricPrompts) {
        const item = el("div", "ats-studio-metric-item");
        const inputId = "ats-metric-" + mp.id;
        const lbl = el(
          "label",
          "ats-studio-field-label",
          mp.prompt || "Add a real, verifiable metric if applicable."
        );
        lbl.setAttribute("for", inputId);

        const textarea = el("textarea", "ats-studio-textarea");
        textarea.id = inputId;
        textarea.rows = 2;
        textarea.value = state.metricEdits.get(mp.id) || "";

        const warn = el(
          "p",
          "ats-studio-placeholder-warn",
          "Placeholder token detected (e.g. [XX%] or [TBD]). Enter a real metric or remove it."
        );
        warn.hidden = true;
        placeholderWarnMap.set(mp.id, { textarea, warn });

        textarea.addEventListener("input", () => {
          const val = textarea.value;
          state.metricEdits.set(mp.id, val);
          const hasPlaceholder = PLACEHOLDER_RE.test(val);
          warn.hidden = !hasPlaceholder;
          textarea.classList.toggle("is-invalid", hasPlaceholder);
          invalidateBuildCache();
        });

        item.appendChild(lbl);
        item.appendChild(textarea);
        item.appendChild(warn);
        metricList.appendChild(item);
      }
      metricSection.appendChild(metricList);
    }
    body.appendChild(metricSection);

    // 5. Opt-In Missing JD Skills
    const skillsSection = el("section", "ats-studio-section");
    const skillsHead = el("div", "ats-studio-section-head");
    skillsHead.appendChild(
      el("h3", "ats-studio-section-title", "Opt-In Missing JD Skills (" + optInSkills.length + ")")
    );
    skillsHead.appendChild(
      el(
        "p",
        "ats-studio-section-desc",
        "Unchecked by default. Select ONLY skills you genuinely have to append them to your Skills section."
      )
    );
    skillsSection.appendChild(skillsHead);

    if (optInSkills.length === 0) {
      skillsSection.appendChild(
        el("p", "ats-studio-empty", "No missing job-description skills to add.")
      );
    } else {
      const chipWrap = el("div", "ats-studio-skill-chips");
      for (const skill of optInSkills) {
        const chip = el("button", "ats-studio-skill-chip", "+ " + skill);
        chip.type = "button";
        chip.setAttribute("aria-pressed", "false");
        chip.addEventListener("click", () => {
          if (state.selectedSkills.has(skill)) {
            state.selectedSkills.delete(skill);
            chip.classList.remove("is-selected");
            chip.setAttribute("aria-pressed", "false");
            chip.textContent = "+ " + skill;
          } else {
            state.selectedSkills.add(skill);
            chip.classList.add("is-selected");
            chip.setAttribute("aria-pressed", "true");
            chip.textContent = "✓ " + skill;
          }
          invalidateBuildCache();
        });
        chipWrap.appendChild(chip);
      }
      skillsSection.appendChild(chipWrap);
    }
    body.appendChild(skillsSection);

    // 6. Template Controls (Density, Page Size, Accent Presets)
    const ctrlSection = el("section", "ats-studio-section");
    const ctrlHead = el("div", "ats-studio-section-head");
    ctrlHead.appendChild(el("h3", "ats-studio-section-title", "Layout & Template Controls"));
    ctrlHead.appendChild(
      el("p", "ats-studio-section-desc", "Single-column ATS-safe typography and spacing.")
    );
    ctrlSection.appendChild(ctrlHead);

    const ctrlGrid = el("div", "ats-studio-controls-grid");

    // Density
    const densityGroup = el("div", "ats-studio-control-group");
    densityGroup.appendChild(el("span", "ats-studio-field-label", "Density"));
    const densityBtns = el("div", "ats-studio-seg-group");
    densityBtns.setAttribute("role", "group");
    densityBtns.setAttribute("aria-label", "PDF density");
    const densityBtnNodes = [];
    for (const opt of DENSITY_OPTIONS) {
      const btn = el(
        "button",
        "ats-studio-seg-btn" + (opt.value === state.density ? " is-active" : ""),
        opt.label
      );
      btn.type = "button";
      btn.setAttribute("aria-pressed", opt.value === state.density ? "true" : "false");
      btn.addEventListener("click", () => {
        state.density = opt.value;
        for (const item of densityBtnNodes) {
          const active = item.value === state.density;
          item.node.classList.toggle("is-active", active);
          item.node.setAttribute("aria-pressed", active ? "true" : "false");
        }
        invalidateBuildCache();
      });
      densityBtns.appendChild(btn);
      densityBtnNodes.push({ value: opt.value, node: btn });
    }
    densityGroup.appendChild(densityBtns);
    ctrlGrid.appendChild(densityGroup);

    // Page Size
    const pageGroup = el("div", "ats-studio-control-group");
    pageGroup.appendChild(el("span", "ats-studio-field-label", "Page Size"));
    const pageBtns = el("div", "ats-studio-seg-group");
    pageBtns.setAttribute("role", "group");
    pageBtns.setAttribute("aria-label", "PDF page size");
    const pageBtnNodes = [];
    for (const opt of PAGE_SIZE_OPTIONS) {
      const btn = el(
        "button",
        "ats-studio-seg-btn" + (opt.value === state.pageSize ? " is-active" : ""),
        opt.label
      );
      btn.type = "button";
      btn.setAttribute("aria-pressed", opt.value === state.pageSize ? "true" : "false");
      btn.addEventListener("click", () => {
        state.pageSize = opt.value;
        for (const item of pageBtnNodes) {
          const active = item.value === state.pageSize;
          item.node.classList.toggle("is-active", active);
          item.node.setAttribute("aria-pressed", active ? "true" : "false");
        }
        invalidateBuildCache();
      });
      pageBtns.appendChild(btn);
      pageBtnNodes.push({ value: opt.value, node: btn });
    }
    pageGroup.appendChild(pageBtns);
    ctrlGrid.appendChild(pageGroup);

    // Accent Presets (CSS classes only)
    const accentGroup = el("div", "ats-studio-control-group");
    accentGroup.appendChild(el("span", "ats-studio-field-label", "Accent Color"));
    const swatchWrap = el("div", "ats-studio-swatches");
    swatchWrap.setAttribute("role", "group");
    swatchWrap.setAttribute("aria-label", "Accent color presets");
    const swatchNodes = [];
    for (const preset of ACCENT_PRESETS) {
      const btn = el(
        "button",
        "ats-studio-swatch " +
          preset.cls +
          (preset.hex === state.accentHex ? " is-active" : "")
      );
      btn.type = "button";
      btn.setAttribute("aria-label", preset.label + " (" + preset.hex + ")");
      btn.setAttribute("aria-pressed", preset.hex === state.accentHex ? "true" : "false");
      btn.addEventListener("click", () => {
        state.accentHex = preset.hex;
        for (const item of swatchNodes) {
          const active = item.hex === state.accentHex;
          item.node.classList.toggle("is-active", active);
          item.node.setAttribute("aria-pressed", active ? "true" : "false");
        }
        invalidateBuildCache();
      });
      swatchWrap.appendChild(btn);
      swatchNodes.push({ hex: preset.hex, node: btn });
    }
    accentGroup.appendChild(swatchWrap);
    ctrlGrid.appendChild(accentGroup);

    ctrlSection.appendChild(ctrlGrid);
    body.appendChild(ctrlSection);

    body.appendChild(errorBanner);
    body.appendChild(proofCard);
    drawerEl.appendChild(body);

    // Footer actions
    const footer = el("div", "ats-studio-footer");
    buildBtn = el("button", "pill-btn pill-btn--dark ats-studio-build-btn", "Build & Verify Clean ATS PDF");
    buildBtn.type = "button";

    downloadBtn = el("button", "pill-btn ats-studio-download-btn", "Download Edited PDF");
    downloadBtn.type = "button";
    downloadBtn.disabled = true;

    function assembleRequestPayload() {
      const ast = sanitizeAstForBuild(baseAst);

      // Apply checked weak_verb safe fixes first
      for (const fix of safeFixes) {
        if (!state.safeFixEnabled.get(fix.id)) continue;
        if (fix.kind === "weak_verb" && fix.target_path && fix.after) {
          setBulletByPath(ast, fix.target_path, fix.after);
        }
      }

      // Apply explicit user metric edits (user edits take precedence)
      for (const mp of metricPrompts) {
        const edited = String(state.metricEdits.get(mp.id) || "").trim();
        const orig = String(state.metricOriginals.get(mp.id) || "").trim();
        if (edited && edited !== orig && mp.target_path) {
          setBulletByPath(ast, mp.target_path, edited);
        }
      }

      // Append opt-in skills ONLY to ast.skills
      const seenSkills = new Set(ast.skills.map((s) => s.toLowerCase()));
      for (const skill of state.selectedSkills) {
        const key = skill.toLowerCase();
        if (!seenSkills.has(key) && ast.skills.length < MAX_SKILLS) {
          seenSkills.add(key);
          ast.skills.push(skill);
        }
      }

      // Apply rescue tray decisions for unclassified_blocks[]
      for (const blk of unclassifiedBlocks) {
        const decision = state.rescueDecisions.get(blk.id) || "additional";
        const text = String(blk.text || "").trim();
        if (!text || decision === "dismiss") continue;

        if (decision === "summary") {
          const joined = ast.summary ? ast.summary + " " + text : text;
          ast.summary = joined.slice(0, MAX_SUMMARY_CHARS);
        } else if (decision === "skills") {
          const parts = text
            .split(/[,|•;]+/)
            .map((p) => p.trim())
            .filter((p) => p && p.length <= 120);
          for (const part of parts) {
            const key = part.toLowerCase();
            if (!seenSkills.has(key) && ast.skills.length < MAX_SKILLS) {
              seenSkills.add(key);
              ast.skills.push(part);
            }
          }
        } else if (ast.additional.length < MAX_ADDITIONAL) {
          ast.additional.push(text.slice(0, 500));
        }
      }

      const payload = {
        ast,
        style: {
          accent_hex: state.accentHex,
          density: state.density,
          page_size: state.pageSize,
        },
        template: "classic",
        filename: DOWNLOAD_FILENAME,
        ats_profile:
          typeof checkData?.ats_profile === "string" && checkData.ats_profile.trim()
            ? checkData.ats_profile.trim()
            : "generic",
      };

      const beforeScores = {};
      if (typeof checkData?.overall_score === "number") {
        beforeScores.overall_score = checkData.overall_score;
      } else if (typeof checkData?.score === "number") {
        beforeScores.overall_score = checkData.score;
      }
      if (checkData?.lenses && typeof checkData.lenses === "object") {
        beforeScores.lenses = checkData.lenses;
      }
      if (Object.keys(beforeScores).length > 0) {
        payload.before_scores = beforeScores;
      }

      let jdText = typeof checkData?.jd_text === "string" ? checkData.jd_text.trim() : "";
      if (!jdText) {
        const fullJdEl = document.getElementById("full-jd-text");
        const jdOnlyEl = document.getElementById("jd-only-text");
        jdText =
          (fullJdEl && typeof fullJdEl.value === "string" ? fullJdEl.value.trim() : "") ||
          (jdOnlyEl && typeof jdOnlyEl.value === "string" ? jdOnlyEl.value.trim() : "");
      }
      if (jdText) {
        payload.jd_text = jdText;
      }

      return payload;
    }

    buildBtn.addEventListener("click", async () => {
      if (state.building) return;
      clearError();

      // Block client-side if any metric input contains unfilled placeholder tokens
      for (const [id, refs] of placeholderWarnMap.entries()) {
        const val = String(state.metricEdits.get(id) || "");
        if (PLACEHOLDER_RE.test(val)) {
          refs.warn.hidden = false;
          refs.textarea.classList.add("is-invalid");
          refs.textarea.focus();
          showError(
            "Replace or remove placeholder tokens like [XX%] or [TBD] before building your PDF."
          );
          return;
        }
      }

      state.building = true;
      buildBtn.disabled = true;
      buildBtn.textContent = "Building & Verifying...";
      downloadBtn.disabled = true;
      state.cachedBlob = null;

      try {
        const payload = assembleRequestPayload();
        const res = await fetch(BUILD_ENDPOINT, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "application/pdf, application/json",
          },
          body: JSON.stringify(payload),
        });

        if (!res.ok) {
          let errPayload = null;
          try {
            errPayload = await res.json();
          } catch (_e) {
            errPayload = null;
          }
          showError(extractErrorMessage(res.status, errPayload));
          return;
        }

        const verification = parseVerificationHeader(res.headers.get("X-ATS-Verification"));
        const pdfBlob = await res.blob();
        state.cachedBlob = pdfBlob;
        downloadBtn.disabled = false;

        renderProofCard(proofCard, verification, checkData);
        proofCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (_netErr) {
        showError("Network error while building the PDF. Please check your connection and retry.");
      } finally {
        state.building = false;
        buildBtn.disabled = false;
        buildBtn.textContent = "Build & Verify Clean ATS PDF";
      }
    });

    downloadBtn.addEventListener("click", () => {
      if (!state.cachedBlob) return;
      const url = URL.createObjectURL(state.cachedBlob);
      const link = document.createElement("a");
      link.href = url;
      link.download = DOWNLOAD_FILENAME;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });

    footer.appendChild(buildBtn);
    footer.appendChild(downloadBtn);
    drawerEl.appendChild(footer);

    // Show drawer & bind Escape
    backdropEl.hidden = false;
    document.body.classList.add("ats-studio-open");
    keydownHandler = (evt) => {
      if (evt.key === "Escape") {
        evt.preventDefault();
        closeDrawer();
      }
    };
    document.addEventListener("keydown", keydownHandler);
    drawerEl.focus();
  }

  window.AtsFixStudio = {
    open: openStudio,
    close: closeDrawer,
  };
})();
