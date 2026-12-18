/* Standalone Public ATS Checker — Slide-Over Fix Studio Drawer (strict 'self' CSP). */
(function () {
  "use strict";

  const BUILD_ENDPOINT = "/api/v1/pdf/build";
  const ROLE_ENDPOINT = "/api/v1/studio/role";
  const SKILLS_PLACE_ENDPOINT = "/api/v1/studio/skills/place";
  const DOWNLOAD_FILENAME = "ats-optimized-cv.pdf";
  const MAX_SUMMARY_CHARS = 3000;
  const MAX_SKILLS = 80;
  const MAX_ADDITIONAL = 40;
  const MAX_LINKS = 10;
  const MAX_INLINE_LINKS = 64;
  const MAX_INLINE_ANCHOR_CHARS = 240;
  const MAX_INLINE_URL_CHARS = 500;
  const CONTROL_AND_BIDI_RE =
    /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;
  const URL_CONTROL_RE = /[\x00-\x1f\x7f-\x9f]/;
  const MAILBOX_RE = /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/;
  const WORD_CHAR_RE = /[\p{L}\p{N}_]/u;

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
  let stateChangeHandler = null;

  const sessionStore = new WeakMap();

  function dispatchStudioStateChange(checkData, detail) {
    if (typeof document === "undefined" || typeof CustomEvent !== "function") return;
    document.dispatchEvent(
      new CustomEvent("ats-studio-state-change", {
        bubbles: true,
        detail: Object.assign({ checkData }, detail || {}),
      })
    );
  }

  function getSession(checkData) {
    if (!checkData || typeof checkData !== "object") return null;
    if (sessionStore.has(checkData)) return sessionStore.get(checkData);

    const cvAstBundle = checkData.cv_ast && typeof checkData.cv_ast === "object"
      ? checkData.cv_ast
      : {};
    const baseAst = cvAstBundle.ast && typeof cvAstBundle.ast === "object"
      ? cvAstBundle.ast
      : {};
    const safeFixes = Array.isArray(cvAstBundle.safe_fixes) ? cvAstBundle.safe_fixes : [];
    const metricPrompts = Array.isArray(cvAstBundle.metric_prompts)
      ? cvAstBundle.metric_prompts
      : [];
    const unclassifiedBlocks = Array.isArray(baseAst.unclassified_blocks)
      ? baseAst.unclassified_blocks
      : [];

    const rawHeader = baseAst.header && typeof baseAst.header === "object" ? baseAst.header : {};
    const rawProjects = Array.isArray(baseAst.projects) ? baseAst.projects : [];
    const session = {
      headline: String(rawHeader.headline || ""),
      links: Array.isArray(rawHeader.links)
        ? rawHeader.links.map(normalizeSafeUrl).filter(Boolean).slice(0, MAX_LINKS)
        : [],
      inlineLinks: normalizeInlineLinks(baseAst.inline_links),
      projectUrls: rawProjects.map((p) => normalizeSafeUrl(p?.url)),
      suggestedRole: typeof checkData.jd_title === "string" ? checkData.jd_title.trim() : "",
      suggestedHeadline:
        typeof checkData.headline_alignment?.suggested_headline === "string"
          ? checkData.headline_alignment.suggested_headline.trim()
          : "",
      headlineAligned: Boolean(checkData.headline_alignment?.aligned),
      safeFixEnabled: new Map(),
      metricEdits: new Map(),
      metricOriginals: new Map(),
      metricPromptsById: new Map(),
      skippedPrompts: new Set(),
      selectedSkills: new Set(),
      skillPlacements: new Map(),
      skillPlacementSource: "",
      rescueDecisions: new Map(),
      density: "standard",
      pageSize: "A4",
      accentHex: ACCENT_PRESETS[0].hex,
      cachedBlob: null,
      cachedVerification: null,
      editedPagesLayout: null,
      cachedFilename: DOWNLOAD_FILENAME,
      version: 0,
      building: false,
    };

    for (const fix of safeFixes) {
      session.safeFixEnabled.set(fix.id, true);
    }
    for (const mp of metricPrompts) {
      const text = String(mp.bullet_text || "");
      session.metricPromptsById.set(mp.id, mp);
      session.metricEdits.set(mp.id, text);
      session.metricOriginals.set(mp.id, text);
    }
    for (const blk of unclassifiedBlocks) {
      const suggested = blk.suggested_section;
      const defaultDest =
        suggested === "summary" || suggested === "skills" ? suggested : "additional";
      session.rescueDecisions.set(blk.id, defaultDest);
    }

    sessionStore.set(checkData, session);
    return session;
  }

  function getMetricPrompt(checkData, id) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return null;
    return session.metricPromptsById.get(id) || null;
  }

  function getAllMetricPrompts(checkData) {
    const session = getSession(checkData);
    if (!session) return [];
    return Array.from(session.metricPromptsById.values());
  }

  function getMetricEdit(checkData, id) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return "";
    if (session.metricEdits.has(id)) return session.metricEdits.get(id);
    return session.metricOriginals.get(id) || "";
  }

  function setMetricEdit(checkData, id, text) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return false;
    const prompt = session.metricPromptsById.get(id);
    if (!prompt) return false;
    const baseAst = checkData?.cv_ast?.ast;
    if (!hasValidBulletPath(baseAst, prompt.target_path)) return false;
    const nextText = text === undefined || text === null ? "" : String(text);
    session.metricEdits.set(id, nextText);
    session.version += 1;
    session.cachedBlob = null;
    session.cachedVerification = null;
    session.editedPagesLayout = null;
    dispatchStudioStateChange(checkData, { type: "metric-edit", id, text: nextText });
    return true;
  }

  function undoMetricEdit(checkData, id) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return "";
    if (!session.metricPromptsById.has(id)) return "";
    const original = session.metricOriginals.has(id) ? session.metricOriginals.get(id) : "";
    session.metricEdits.set(id, original);
    session.version += 1;
    session.cachedBlob = null;
    session.cachedVerification = null;
    session.editedPagesLayout = null;
    dispatchStudioStateChange(checkData, { type: "metric-undo", id, text: original });
    return original;
  }

  function skipMetricPrompt(checkData, id, skipped) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return false;
    if (!session.metricPromptsById.has(id)) return false;
    const flag = skipped === undefined ? true : Boolean(skipped);
    if (flag) {
      session.skippedPrompts.add(id);
    } else {
      session.skippedPrompts.delete(id);
    }
    session.version += 1;
    session.cachedBlob = null;
    session.cachedVerification = null;
    session.editedPagesLayout = null;
    dispatchStudioStateChange(checkData, { type: "metric-skip", id, skipped: flag });
    return flag;
  }

  function isPromptSkipped(checkData, id) {
    const session = getSession(checkData);
    if (!session || id === undefined || id === null) return false;
    return session.skippedPrompts.has(id);
  }

  function applySkillPlacements(checkData, placements) {
    const session = getSession(checkData);
    if (!session || !Array.isArray(placements)) return 0;
    const applied = [];
    for (const p of placements) {
      if (!p || typeof p.skill !== "string" || typeof p.category !== "string") continue;
      const skill = p.skill.trim();
      const category = p.category.trim();
      if (!skill || !category) continue;
      const entry = {
        skill,
        category,
        is_new_category: Boolean(p.is_new_category),
      };
      session.selectedSkills.add(skill);
      session.skillPlacements.set(skill, entry);
      applied.push(entry);
    }
    if (applied.length === 0) return 0;
    session.version += 1;
    session.cachedBlob = null;
    session.cachedVerification = null;
    session.editedPagesLayout = null;
    dispatchStudioStateChange(checkData, { type: "skill-placements", placements: applied });
    return applied.length;
  }

  function getAppliedSummaryCounts(checkData) {
    const session = getSession(checkData);
    if (!session) return { bullets: 0, skills: 0, total: 0 };
    let bullets = 0;
    for (const [id, editedVal] of session.metricEdits.entries()) {
      const edited = String(editedVal || "").trim();
      const orig = String(session.metricOriginals.get(id) || "").trim();
      if (edited && edited !== orig) {
        bullets += 1;
      }
    }
    const skills = session.skillPlacements.size;
    return { bullets, skills, total: bullets + skills };
  }

  function decodeBase64ToPdfBlob(base64Str) {
    const binStr = atob(String(base64Str || ""));
    const len = binStr.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i += 1) {
      bytes[i] = binStr.charCodeAt(i);
    }
    return new Blob([bytes], { type: "application/pdf" });
  }

  function assembleBuildPayload(checkData) {
    const state = getSession(checkData);
    if (!state) {
      throw new Error("No CV data available to build.");
    }
    const cvAstBundle =
      checkData?.cv_ast && typeof checkData.cv_ast === "object" ? checkData.cv_ast : {};
    const baseAst =
      cvAstBundle.ast && typeof cvAstBundle.ast === "object" ? cvAstBundle.ast : {};
    const safeFixes = Array.isArray(cvAstBundle.safe_fixes) ? cvAstBundle.safe_fixes : [];
    const metricPrompts = Array.isArray(cvAstBundle.metric_prompts)
      ? cvAstBundle.metric_prompts
      : [];
    const unclassifiedBlocks = Array.isArray(baseAst.unclassified_blocks)
      ? baseAst.unclassified_blocks
      : [];

    const ast = sanitizeAstForBuild(baseAst);
    ast.header.headline = String(state.headline || "").trim();
    if (ast.header.links.length === 0 && Array.isArray(state.links) && state.links.length > 0) {
      ast.header.links = state.links.slice();
    }
    if (Array.isArray(state.projectUrls)) {
      for (let i = 0; i < ast.projects.length; i += 1) {
        if (!ast.projects[i].url && state.projectUrls[i]) {
          ast.projects[i].url = state.projectUrls[i];
        }
      }
    }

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
      if (edited && edited !== orig) {
        if (!setBulletByPath(ast, mp.target_path, edited)) {
          throw new Error("Applied edit could not be serialized to a valid CV bullet target.");
        }
      }
    }

    // Append opt-in skills to flat ast.skills and categorized ast.skill_groups
    const seenSkills = new Set(ast.skills.map((s) => s.toLowerCase()));
    const groupsByLow = new Map();
    for (const grp of ast.skill_groups) {
      groupsByLow.set(grp.category.toLowerCase(), grp);
    }
    for (const skill of state.selectedSkills) {
      const key = skill.toLowerCase();
      if (!seenSkills.has(key) && ast.skills.length < MAX_SKILLS) {
        seenSkills.add(key);
        ast.skills.push(skill);
      }
      const placement = state.skillPlacements.get(skill);
      const targetCat =
        placement && typeof placement.category === "string" && placement.category.trim()
          ? placement.category.trim()
          : ast.skill_groups.length > 0
            ? "Additional Skills"
            : "";
      if (targetCat) {
        const catLow = targetCat.toLowerCase();
        let grp = groupsByLow.get(catLow);
        if (!grp) {
          grp = { category: targetCat, items: [] };
          ast.skill_groups.push(grp);
          groupsByLow.set(catLow, grp);
        }
        const existsInGrp = grp.items.some((it) => it.toLowerCase() === key);
        if (!existsInGrp) {
          grp.items.push(skill);
        }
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

    // Preserve validated inline_links (restoring from snapshot if dropped),
    // then keep only entries that uniquely match the final edited/rescued AST text.
    const candidateInlineLinks =
      Array.isArray(ast.inline_links) && ast.inline_links.length > 0
        ? ast.inline_links
        : Array.isArray(state.inlineLinks)
          ? state.inlineLinks
          : [];
    ast.inline_links = filterInlineLinksForAst(candidateInlineLinks, ast);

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

  async function buildAndRefreshPreview(checkData) {
    const session = getSession(checkData);
    if (!session) {
      throw new Error("No CV data available to build.");
    }
    if (session.building) {
      throw new Error("A PDF build is already in progress. Please wait.");
    }

    for (const [id, val] of session.metricEdits.entries()) {
      const edited = String(val || "").trim();
      const orig = String(session.metricOriginals.get(id) || "").trim();
      if (edited && edited !== orig && PLACEHOLDER_RE.test(edited)) {
        throw new Error(
          "Replace or remove placeholder tokens like [XX%] or [TBD] before building your PDF."
        );
      }
    }

    const buildVersion = session.version;
    session.building = true;
    try {
      const payload = assembleBuildPayload(checkData);
      const res = await fetch(BUILD_ENDPOINT + "?response_format=json", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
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
        throw new Error(extractErrorMessage(res.status, errPayload));
      }

      const data = await res.json();
      const blob = decodeBase64ToPdfBlob(data && data.pdf_base64);
      const verification =
        data && data.verification && typeof data.verification === "object"
          ? data.verification
          : null;
      const pagesLayout = Array.isArray(data && data.pages_layout) ? data.pages_layout : [];
      const filename =
        data && typeof data.filename === "string" && data.filename.trim()
          ? data.filename.trim()
          : DOWNLOAD_FILENAME;

      if (session.version === buildVersion) {
        session.cachedBlob = blob;
        session.cachedVerification = verification;
        session.editedPagesLayout = pagesLayout;
        session.cachedFilename = filename;
        dispatchStudioStateChange(checkData, {
          type: "pdf-built",
          verification,
          pages_layout: pagesLayout,
          filename,
        });
      }

      return { verification, pages_layout: pagesLayout, blob, filename };
    } catch (err) {
      if (err instanceof Error) throw err;
      throw new Error("Network error while building the PDF. Please check your connection and retry.");
    } finally {
      session.building = false;
    }
  }

  function downloadCachedPdf(checkData) {
    const session = getSession(checkData);
    if (!session || !session.cachedBlob) return false;
    const url = URL.createObjectURL(session.cachedBlob);
    const link = document.createElement("a");
    link.href = url;
    link.download = session.cachedFilename || DOWNLOAD_FILENAME;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return true;
  }

  function getAppliedSkillPlacements(checkData) {
    const session = getSession(checkData);
    if (!session) return [];
    const out = [];
    for (const skill of session.selectedSkills) {
      const p = session.skillPlacements.get(skill);
      if (p && typeof p.category === "string" && p.category.trim()) {
        out.push({
          skill: p.skill,
          category: p.category,
          is_new_category: Boolean(p.is_new_category),
        });
      }
    }
    return out;
  }

  function cleanXyzSegment(val) {
    if (val === undefined || val === null) return "";
    return String(val)
      .replace(/\s+/g, " ")
      .trim()
      .replace(/[\s.,;:!?—–-]+$/, "")
      .trim();
  }

  function formatXyzBulletDetailed(parts) {
    const input = parts && typeof parts === "object" ? parts : {};
    const rawX = input.x === undefined || input.x === null ? "" : String(input.x);
    const rawY = input.y === undefined || input.y === null ? "" : String(input.y);
    const rawZ = input.z === undefined || input.z === null ? "" : String(input.z);

    if (PLACEHOLDER_RE.test(rawX)) {
      return { text: "", error: "Replace placeholder tokens like [XX%] or [TBD] with real text.", field: "x" };
    }
    if (PLACEHOLDER_RE.test(rawY)) {
      return { text: "", error: "Replace placeholder tokens like [XX%] or [TBD] with your real measurement.", field: "y" };
    }
    if (PLACEHOLDER_RE.test(rawZ)) {
      return { text: "", error: "Replace placeholder tokens like [XX%] or [TBD] with your real method.", field: "z" };
    }

    let x = cleanXyzSegment(rawX);
    if (!x) {
      return { text: "", error: "Enter what you achieved (X) before formatting.", field: "x" };
    }

    const y = cleanXyzSegment(rawY);
    const z = cleanXyzSegment(rawZ).replace(/^(?:by|using|through|via)\s+/i, "").trim();

    if (y && /^(?:by|as measured by)\b/i.test(y)) {
      x = x.replace(/\s+(?:by|with|via)$/i, "").trim();
    }

    let sentence = "";
    if (y) {
      if (/^(?:by|as measured by)\b/i.test(y)) {
        sentence = z ? x + " " + y + ", achieved by " + z : x + " " + y;
      } else {
        sentence = z ? x + " (" + y + ") by " + z : x + " — " + y;
      }
    } else {
      sentence = z ? x + " by " + z : x;
    }

    sentence = sentence.replace(/\bby\s+by\b/gi, "by").replace(/\s+/g, " ").replace(/[\s.]+$/, "");
    if (!sentence) {
      return { text: "", error: "Enter what you achieved (X) before formatting.", field: "x" };
    }
    return {
      text: sentence.charAt(0).toUpperCase() + sentence.slice(1) + ".",
      error: "",
      field: "",
    };
  }

  function formatXyzBullet(parts) {
    return formatXyzBulletDetailed(parts).text;
  }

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

  function normalizeSafeUrl(raw) {
    if (typeof raw !== "string") return "";
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > MAX_INLINE_URL_CHARS) return "";
    if (URL_CONTROL_RE.test(trimmed) || /\s/.test(trimmed)) return "";
    try {
      const parsed = new URL(trimmed);
      const proto = (parsed.protocol || "").toLowerCase();
      if (proto === "http:" || proto === "https:") {
        const host = parsed.hostname || "";
        if (!host || /\s/.test(host) || host.startsWith(".") || host.endsWith(".") || host.includes("..")) {
          return "";
        }
        return trimmed;
      }
      if (proto === "mailto:") {
        if (parsed.host || parsed.hostname) return "";
        const mailbox = String(parsed.pathname || "").trim();
        return mailbox && MAILBOX_RE.test(mailbox) ? trimmed : "";
      }
      return "";
    } catch (_err) {
      return "";
    }
  }

  function normalizeInlineLinks(rawLinks) {
    if (!Array.isArray(rawLinks)) return [];
    const ordered = [];
    const seenByAnchor = new Map();
    const conflicted = new Set();
    for (const item of rawLinks) {
      if (!item || typeof item !== "object") continue;
      if (typeof item.anchor !== "string" || typeof item.url !== "string") continue;
      const anchor = item.anchor
        .replace(CONTROL_AND_BIDI_RE, "")
        .replace(/[\r\n\t]+/g, " ")
        .trim();
      const url = normalizeSafeUrl(item.url);
      if (!anchor || anchor.length > MAX_INLINE_ANCHOR_CHARS) continue;
      if (!url || url.length > MAX_INLINE_URL_CHARS) continue;
      if (conflicted.has(anchor)) continue;
      if (seenByAnchor.has(anchor)) {
        if (seenByAnchor.get(anchor) !== url) {
          conflicted.add(anchor);
          for (let i = ordered.length - 1; i >= 0; i -= 1) {
            if (ordered[i].anchor === anchor) ordered.splice(i, 1);
          }
        }
        continue;
      }
      seenByAnchor.set(anchor, url);
      ordered.push({ anchor, url });
    }
    return ordered.slice(0, MAX_INLINE_LINKS);
  }

  function escapeRegExp(str) {
    return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function buildAnchorRegex(anchor) {
    const tokens = anchor.split(/\s+/).filter(Boolean).map(escapeRegExp);
    if (tokens.length === 0) return null;
    return new RegExp(tokens.join("\\s+"), "g");
  }

  function collectRenderedBodyTexts(ast) {
    const texts = [];
    if (!ast || typeof ast !== "object") return texts;

    if (typeof ast.summary === "string" && ast.summary.trim()) {
      for (const line of ast.summary.split(/\r?\n/)) {
        const t = line.trim();
        if (t) texts.push(t);
      }
    }

    if (Array.isArray(ast.experience)) {
      for (const r of ast.experience) {
        if (!r || typeof r !== "object") continue;
        const primary = r.title || r.company || "Role";
        if (primary) texts.push(String(primary));
        const subParts = [];
        if (r.title && r.company) subParts.push(String(r.company));
        if (r.location) subParts.push(String(r.location));
        if (subParts.length > 0) texts.push(subParts.join(" — "));
        if (Array.isArray(r.bullets)) {
          for (const b of r.bullets) {
            if (b) texts.push(String(b));
          }
        }
      }
    }

    if (Array.isArray(ast.projects)) {
      for (const p of ast.projects) {
        if (!p || typeof p !== "object") continue;
        const safeProjUrl = normalizeSafeUrl(p.url);
        if (!safeProjUrl) {
          const primary = p.name || p.role || "Project";
          if (primary) texts.push(String(primary));
        }
        const subParts = [];
        if (p.role && p.name) subParts.push(String(p.role));
        if (Array.isArray(p.tech_stack) && p.tech_stack.length > 0) {
          subParts.push("Tech: " + p.tech_stack.join(", "));
        }
        if (safeProjUrl) {
          subParts.push(safeProjUrl.replace(/^https?:\/\//i, "").replace(/\/+$/, "") || safeProjUrl);
        }
        if (subParts.length > 0) texts.push(subParts.join(" | "));
        if (Array.isArray(p.bullets)) {
          for (const b of p.bullets) {
            if (b) texts.push(String(b));
          }
        }
      }
    }

    const validGroups = Array.isArray(ast.skill_groups)
      ? ast.skill_groups.filter((g) => g && g.category && Array.isArray(g.items) && g.items.length > 0)
      : [];
    if (validGroups.length > 0) {
      for (const g of validGroups) {
        texts.push(String(g.category) + ": " + g.items.join(", "));
      }
    } else if (Array.isArray(ast.skills) && ast.skills.length > 0) {
      texts.push(ast.skills.join(", "));
    }

    if (Array.isArray(ast.education)) {
      for (const e of ast.education) {
        if (!e || typeof e !== "object") continue;
        const primary = e.degree || e.institution || "Education";
        if (primary) texts.push(String(primary));
        const subParts = [];
        if (e.degree && e.institution) subParts.push(String(e.institution));
        if (e.location) subParts.push(String(e.location));
        if (subParts.length > 0) texts.push(subParts.join(" — "));
        if (Array.isArray(e.details)) {
          for (const d of e.details) {
            if (d) texts.push(String(d));
          }
        }
      }
    }

    if (Array.isArray(ast.certifications)) {
      for (const c of ast.certifications) {
        if (c) texts.push(String(c));
      }
    }
    if (Array.isArray(ast.additional)) {
      for (const a of ast.additional) {
        if (a) texts.push(String(a));
      }
    }
    if (Array.isArray(ast.unclassified_blocks)) {
      for (const blk of ast.unclassified_blocks) {
        const t = String(blk?.text || "").trim();
        if (t) texts.push(t);
      }
    }
    return texts;
  }

  function filterInlineLinksForAst(rawLinks, ast) {
    const normalized = normalizeInlineLinks(rawLinks);
    if (normalized.length === 0) return [];
    const texts = collectRenderedBodyTexts(ast);
    if (texts.length === 0) return [];

    const claimed = texts.map(() => []);
    const ranked = normalized.map((entry, idx) => ({ entry, idx }));
    ranked.sort((a, b) => {
      if (b.entry.anchor.length !== a.entry.anchor.length) {
        return b.entry.anchor.length - a.entry.anchor.length;
      }
      return a.idx - b.idx;
    });

    const kept = [];
    for (const item of ranked) {
      const re = buildAnchorRegex(item.entry.anchor);
      if (!re) continue;
      let hitTextIdx = -1;
      let hitStart = -1;
      let hitEnd = -1;
      let matchCount = 0;

      for (let ti = 0; ti < texts.length && matchCount <= 1; ti += 1) {
        const text = texts[ti];
        const occupied = claimed[ti];
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(text)) !== null) {
          const start = m.index;
          const end = start + m[0].length;
          if (m[0].length === 0) {
            re.lastIndex += 1;
            continue;
          }
          const prevOk = start === 0 || !WORD_CHAR_RE.test(text[start - 1]);
          const nextOk = end === text.length || !WORD_CHAR_RE.test(text[end]);
          if (!prevOk || !nextOk) continue;
          let overlaps = false;
          for (let oi = 0; oi < occupied.length; oi += 1) {
            if (start < occupied[oi][1] && end > occupied[oi][0]) {
              overlaps = true;
              break;
            }
          }
          if (overlaps) continue;
          matchCount += 1;
          if (matchCount === 1) {
            hitTextIdx = ti;
            hitStart = start;
            hitEnd = end;
          } else {
            break;
          }
        }
      }

      if (matchCount === 1 && hitTextIdx >= 0) {
        claimed[hitTextIdx].push([hitStart, hitEnd]);
        kept.push(item);
      }
    }

    kept.sort((a, b) => a.idx - b.idx);
    return kept.map((item) => item.entry).slice(0, MAX_INLINE_LINKS);
  }

  function createSafeAnchor(rawUrl, className, text) {
    const safeUrl = normalizeSafeUrl(rawUrl);
    if (!safeUrl) {
      return el("span", className, text !== undefined && text !== null ? String(text) : "");
    }
    const anchor = el("a", className, text !== undefined && text !== null ? String(text) : safeUrl);
    anchor.href = safeUrl;
    if (/^https?:/i.test(safeUrl)) {
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    }
    return anchor;
  }

  function getPreservedLinksSummary(checkData) {
    const session = getSession(checkData);
    const fallbackHeader = session && Array.isArray(session.links) ? session.links : [];
    const fallbackProjectUrls =
      session && Array.isArray(session.projectUrls) ? session.projectUrls : [];
    const fallbackInline =
      session && Array.isArray(session.inlineLinks) ? session.inlineLinks : [];
    let finalAst = null;
    try {
      finalAst = assembleBuildPayload(checkData).ast;
    } catch (_err) {
      const baseAst = checkData?.cv_ast?.ast || {};
      finalAst = sanitizeAstForBuild(baseAst);
      if (finalAst.header.links.length === 0 && fallbackHeader.length > 0) {
        finalAst.header.links = fallbackHeader.slice();
      }
      for (let i = 0; i < finalAst.projects.length; i += 1) {
        if (!finalAst.projects[i].url && fallbackProjectUrls[i]) {
          finalAst.projects[i].url = fallbackProjectUrls[i];
        }
      }
      const candidateInline =
        finalAst.inline_links.length > 0 ? finalAst.inline_links : fallbackInline;
      finalAst.inline_links = filterInlineLinksForAst(candidateInline, finalAst);
    }

    const headerLinks = Array.isArray(finalAst.header?.links) ? finalAst.header.links : [];
    const projectLinks = [];
    const projects = Array.isArray(finalAst.projects) ? finalAst.projects : [];
    for (let i = 0; i < projects.length; i += 1) {
      const proj = projects[i];
      if (proj && proj.url) {
        projectLinks.push({
          label: proj.name || "Project " + (i + 1),
          url: proj.url,
        });
      }
    }
    const inlineLinks = Array.isArray(finalAst.inline_links) ? finalAst.inline_links : [];
    return {
      header: finalAst.header || {},
      headerLinks,
      projectLinks,
      inlineLinks,
      totalCount: headerLinks.length + projectLinks.length + inlineLinks.length,
    };
  }

  function renderPreservedLinksSection(linksSection, checkData) {
    clearNode(linksSection);
    const summary = getPreservedLinksSummary(checkData);
    const totalPreservedLinks = summary.totalCount;
    const contactSummaryParts = [
      summary.header.email,
      summary.header.phone,
      summary.header.location,
    ]
      .map((v) => String(v || "").trim())
      .filter(Boolean);

    const linksHead = el("div", "ats-studio-section-head");
    linksHead.appendChild(
      el("h3", "ats-studio-section-title", "Contact & Preserved Links (" + totalPreservedLinks + ")")
    );
    linksHead.appendChild(
      el(
        "p",
        "ats-studio-section-desc",
        "Embedded and inline links from your uploaded CV are preserved in the rebuilt ATS PDF."
      )
    );
    linksSection.appendChild(linksHead);

    if (contactSummaryParts.length > 0) {
      linksSection.appendChild(el("p", "ats-studio-fix-diff", contactSummaryParts.join(" · ")));
    }

    if (totalPreservedLinks === 0) {
      linksSection.appendChild(
        el("p", "ats-studio-empty", "No embedded or inline links detected in your uploaded CV.")
      );
      return summary;
    }

    const linksList = el("div", "ats-studio-fix-list");
    for (const linkUrl of summary.headerLinks) {
      const row = el("div", "ats-studio-fix-item");
      const copy = el("div", "ats-studio-fix-copy");
      copy.appendChild(el("span", "ats-studio-fix-reason", "Header link"));
      copy.appendChild(createSafeAnchor(linkUrl, "ats-studio-fix-diff", linkUrl));
      row.appendChild(copy);
      linksList.appendChild(row);
    }
    for (const projLink of summary.projectLinks) {
      const row = el("div", "ats-studio-fix-item");
      const copy = el("div", "ats-studio-fix-copy");
      copy.appendChild(el("span", "ats-studio-fix-reason", "Project: " + projLink.label));
      copy.appendChild(createSafeAnchor(projLink.url, "ats-studio-fix-diff", projLink.url));
      row.appendChild(copy);
      linksList.appendChild(row);
    }
    for (const inlineLink of summary.inlineLinks) {
      const row = el("div", "ats-studio-fix-item");
      const copy = el("div", "ats-studio-fix-copy");
      copy.appendChild(el("span", "ats-studio-fix-reason", "Inline: " + inlineLink.anchor));
      copy.appendChild(createSafeAnchor(inlineLink.url, "ats-studio-fix-diff", inlineLink.url));
      row.appendChild(copy);
      linksList.appendChild(row);
    }
    linksSection.appendChild(linksList);
    return summary;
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
        ? rawHeader.links.map(normalizeSafeUrl).filter(Boolean).slice(0, MAX_LINKS)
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
          url: normalizeSafeUrl(p?.url),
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
      skill_groups: Array.isArray(src.skill_groups)
        ? src.skill_groups
            .map((g) => ({
              category: String(g?.category || "").trim(),
              items: Array.isArray(g?.items)
                ? g.items.map((it) => String(it || "").trim()).filter(Boolean)
                : [],
            }))
            .filter((g) => g.category && g.items.length > 0)
        : [],
      education,
      certifications: Array.isArray(src.certifications)
        ? src.certifications.map((c) => String(c || "").trim()).filter(Boolean)
        : [],
      additional: Array.isArray(src.additional)
        ? src.additional.map((a) => String(a || "").trim()).filter(Boolean)
        : [],
      inline_links: normalizeInlineLinks(src.inline_links),
      unclassified_blocks: [],
    };
  }

  function hasValidBulletPath(ast, targetPath) {
    if (!ast || typeof ast !== "object") return false;
    const match = BULLET_PATH_RE.exec(String(targetPath || ""));
    if (!match) return false;
    const sec = match[1];
    const entryIdx = Number(match[2]);
    const bulletIdx = Number(match[3]);
    const list = ast[sec];
    if (!Array.isArray(list) || !list[entryIdx]) return false;
    const bullets = list[entryIdx].bullets;
    return Array.isArray(bullets) && bulletIdx >= 0 && bulletIdx < bullets.length;
  }

  function setBulletByPath(ast, targetPath, nextText) {
    if (!hasValidBulletPath(ast, targetPath)) return false;
    const match = BULLET_PATH_RE.exec(String(targetPath || ""));
    const sec = match[1];
    const entryIdx = Number(match[2]);
    const bulletIdx = Number(match[3]);
    const bullets = ast[sec][entryIdx].bullets;
    const cleaned = String(nextText || "").trim();
    if (!cleaned) return false;
    bullets[bulletIdx] = cleaned;
    return true;
  }

  function closeDrawer() {
    if (!backdropEl) return;
    backdropEl.hidden = true;
    document.body.classList.remove("ats-studio-open");
    if (keydownHandler) {
      document.removeEventListener("keydown", keydownHandler);
      keydownHandler = null;
    }
    if (stateChangeHandler) {
      document.removeEventListener("ats-studio-state-change", stateChangeHandler);
      stateChangeHandler = null;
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

    const state = getSession(checkData);
    if (!state) return;

    if (keydownHandler) {
      document.removeEventListener("keydown", keydownHandler);
      keydownHandler = null;
    }
    if (stateChangeHandler) {
      document.removeEventListener("ats-studio-state-change", stateChangeHandler);
      stateChangeHandler = null;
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
      state.version += 1;
      state.cachedBlob = null;
      state.cachedVerification = null;
      state.editedPagesLayout = null;
      if (downloadBtn) downloadBtn.disabled = true;
      clearNode(proofCard);
      proofCard.hidden = true;
      dispatchStudioStateChange(checkData, { type: "cache-invalidated" });
    }

    function showError(msg) {
      errorBanner.textContent = msg;
      errorBanner.hidden = false;
    }

    function clearError() {
      errorBanner.textContent = "";
      errorBanner.hidden = true;
    }

    // 2. Collapsible Amber Rescue Tray (Zero-Drop unclassified_blocks[])
    if (unclassifiedBlocks.length > 0) {
      const rescueDetails = el("details", "ats-studio-rescue-details");
      rescueDetails.open = false;
      const rescueSummary = el(
        "summary",
        "ats-studio-rescue-summary",
        "Unclassified Content Rescue (" + unclassifiedBlocks.length + ") — Click to review"
      );
      rescueDetails.appendChild(rescueSummary);

      const rescueSection = el("section", "ats-studio-rescue-tray");
      const rescueHead = el("div", "ats-studio-section-head");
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
      rescueDetails.appendChild(rescueSection);
      body.appendChild(rescueDetails);
    }

    const getJdText = () => {
      let jdText = typeof checkData?.jd_text === "string" ? checkData.jd_text.trim() : "";
      if (!jdText) {
        const fullJdEl = document.getElementById("full-jd-text");
        const jdOnlyEl = document.getElementById("jd-only-text");
        jdText =
          (fullJdEl && typeof fullJdEl.value === "string" ? fullJdEl.value.trim() : "") ||
          (jdOnlyEl && typeof jdOnlyEl.value === "string" ? jdOnlyEl.value.trim() : "");
      }
      return jdText;
    };

    // 2.5 Headline / Target Role Alignment Card (above Safe Fixes)
    const headlineSection = el("section", "ats-studio-section ats-studio-headline-card");
    const headlineHead = el("div", "ats-studio-section-head");
    headlineHead.appendChild(el("h3", "ats-studio-section-title", "Target Role & Headline"));
    headlineHead.appendChild(
      el(
        "p",
        "ats-studio-section-desc",
        "Keep your CV headline aligned with the target role for stronger recruiter and ATS relevance."
      )
    );
    headlineSection.appendChild(headlineHead);

    const headlineField = el("div", "ats-studio-headline-field");
    const headlineLbl = el("label", "ats-studio-field-label", "CV Headline");
    headlineLbl.setAttribute("for", "ats-studio-headline-input");
    const headlineInput = el("input", "ats-studio-input");
    headlineInput.type = "text";
    headlineInput.id = "ats-studio-headline-input";
    headlineInput.maxLength = 160;
    headlineInput.placeholder = "e.g. Senior Backend Engineer";
    headlineInput.value = state.headline;
    headlineInput.addEventListener("input", () => {
      state.headline = headlineInput.value;
      invalidateBuildCache();
    });
    headlineField.appendChild(headlineLbl);
    headlineField.appendChild(headlineInput);
    headlineSection.appendChild(headlineField);

    const cleanRole = state.suggestedRole || (typeof checkData?.jd_title === "string" ? checkData.jd_title.trim() : "");
    const showAlignAction = Boolean(cleanRole && !state.headlineAligned);
    const showFreeAiRole = Boolean(checkData && checkData.freeai_enabled);

    if (showAlignAction || showFreeAiRole) {
      const roleRow = el("div", "ats-studio-role-row");
      const rolePill = el("span", "ats-studio-role-pill", cleanRole ? "Target role: " + cleanRole : "");
      rolePill.hidden = !cleanRole;
      roleRow.appendChild(rolePill);

      const roleActions = el("div", "ats-studio-role-actions");
      let alignBtn = null;
      if (showAlignAction) {
        alignBtn = el("button", "ats-studio-role-btn", "Align Headline");
        alignBtn.type = "button";
        alignBtn.addEventListener("click", () => {
          const targetVal = state.suggestedHeadline || state.suggestedRole || cleanRole;
          if (!targetVal) return;
          headlineInput.value = targetVal;
          state.headline = targetVal;
          state.headlineAligned = true;
          invalidateBuildCache();
          headlineInput.focus();
        });
        roleActions.appendChild(alignBtn);
      }

      const roleStatus = el("span", "ats-studio-role-status");
      roleStatus.setAttribute("aria-live", "polite");
      roleStatus.hidden = true;

      if (showFreeAiRole) {
        const suggestBtn = el("button", "ats-studio-role-btn ats-studio-role-btn--ai", "Suggest with FreeAI");
        suggestBtn.type = "button";
        suggestBtn.addEventListener("click", async () => {
          const jdText = getJdText();
          if (!jdText) {
            roleStatus.textContent = "Add a job description first to suggest a role.";
            roleStatus.hidden = false;
            return;
          }
          suggestBtn.disabled = true;
          suggestBtn.textContent = "Suggesting...";
          roleStatus.textContent = "";
          roleStatus.hidden = true;
          try {
            const resp = await fetch(ROLE_ENDPOINT, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                jd_text: jdText,
                cv_headline: state.headline,
              }),
            });
            if (!resp.ok) {
              roleStatus.textContent = "Could not fetch FreeAI suggestion — edit headline directly.";
              roleStatus.hidden = false;
              return;
            }
            const data = await resp.json().catch(() => null);
            const nextRole = data && typeof data.role === "string" ? data.role.trim() : "";
            const nextHeadline =
              (data && typeof data.suggested_headline === "string" ? data.suggested_headline.trim() : "") ||
              nextRole;
            if (nextRole) {
              state.suggestedRole = nextRole;
              rolePill.textContent = "Target role: " + nextRole;
              rolePill.hidden = false;
            }
            if (nextHeadline) {
              state.suggestedHeadline = nextHeadline;
              headlineInput.value = nextHeadline;
              state.headline = nextHeadline;
              invalidateBuildCache();
              roleStatus.textContent =
                data && data.source === "freeai" ? "Suggested with FreeAI" : "Suggested locally";
              roleStatus.hidden = false;
            } else {
              roleStatus.textContent = "No clearer title found — edit headline directly.";
              roleStatus.hidden = false;
            }
          } catch (_err) {
            roleStatus.textContent = "Network issue — edit headline directly above.";
            roleStatus.hidden = false;
          } finally {
            suggestBtn.disabled = false;
            suggestBtn.textContent = "Suggest with FreeAI";
          }
        });
        roleActions.appendChild(suggestBtn);
      }

      roleRow.appendChild(roleActions);
      headlineSection.appendChild(roleRow);
      headlineSection.appendChild(roleStatus);
    }
    body.appendChild(headlineSection);

    // 2.6 Contact & Preserved Links (derived from final filtered build payload)
    const linksSection = el("section", "ats-studio-section");
    const refreshPreservedLinks = () => {
      renderPreservedLinksSection(linksSection, checkData);
    };
    refreshPreservedLinks();
    body.appendChild(linksSection);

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
      toggleAllCb.checked = safeFixes.every((f) => state.safeFixEnabled.get(f.id) !== false);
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
        cb.checked = state.safeFixEnabled.get(fix.id) !== false;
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
        textarea.value = getMetricEdit(checkData, mp.id);

        const warn = el(
          "p",
          "ats-studio-placeholder-warn",
          "Placeholder token detected (e.g. [XX%] or [TBD]). Enter a real metric or remove it."
        );
        const initialInvalid = PLACEHOLDER_RE.test(textarea.value);
        warn.hidden = !initialInvalid;
        textarea.classList.toggle("is-invalid", initialInvalid);
        placeholderWarnMap.set(mp.id, { textarea, warn });

        textarea.addEventListener("input", () => {
          const val = textarea.value;
          const hasPlaceholder = PLACEHOLDER_RE.test(val);
          warn.hidden = !hasPlaceholder;
          textarea.classList.toggle("is-invalid", hasPlaceholder);
          setMetricEdit(checkData, mp.id, val);
          if (downloadBtn) downloadBtn.disabled = true;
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
      const existingGroupNames = Array.isArray(baseAst.skill_groups)
        ? baseAst.skill_groups
            .map((g) => String(g?.category || "").trim())
            .filter(Boolean)
        : [];
      const existingGroupSet = new Set(existingGroupNames.map((n) => n.toLowerCase()));

      const chipWrap = el("div", "ats-studio-skill-chips");
      const placeRow = el("div", "ats-studio-skill-place-row");
      const placeBtn = el("button", "ats-studio-place-skills-btn", "Place in Right Categories");
      placeBtn.type = "button";
      placeBtn.disabled = state.selectedSkills.size === 0;
      const placeStatus = el("span", "ats-studio-skill-place-status");
      placeStatus.setAttribute("aria-live", "polite");
      placeStatus.hidden = true;
      placeRow.appendChild(placeBtn);
      placeRow.appendChild(placeStatus);

      const placementsBox = el("div", "ats-studio-skill-placements");
      placementsBox.hidden = true;

      const renderSkillPlacements = () => {
        clearNode(placementsBox);
        const activePlaced = [];
        for (const sk of state.selectedSkills) {
          const p = state.skillPlacements.get(sk);
          if (p) activePlaced.push(p);
        }
        if (activePlaced.length === 0) {
          placementsBox.hidden = true;
          return;
        }
        placementsBox.hidden = false;
        const headText =
          state.skillPlacementSource === "freeai"
            ? "Category placements (FreeAI — adjust if needed)"
            : "Category placements (adjust if needed)";
        placementsBox.appendChild(el("p", "ats-studio-skill-placements-title", headText));

        const list = el("div", "ats-studio-skill-placement-list");
        for (const placement of activePlaced) {
          const row = el("div", "ats-studio-skill-placement-row");
          const formatLabel = (cat, isNew) =>
            placement.skill + " → " + cat + (isNew ? " (New)" : "");
          const labelEl = el(
            "span",
            "ats-studio-skill-placement-label",
            formatLabel(placement.category, placement.is_new_category)
          );

          const controls = el("div", "ats-studio-skill-placement-controls");
          const sel = el("select", "ats-studio-select ats-studio-skill-cat-select");
          sel.setAttribute("aria-label", "Category for " + placement.skill);

          const optCategories = [];
          const seenCats = new Set();
          for (const gName of existingGroupNames) {
            const low = gName.toLowerCase();
            if (!seenCats.has(low)) {
              seenCats.add(low);
              optCategories.push({ name: gName, isNew: false });
            }
          }
          if (placement.category && !seenCats.has(placement.category.toLowerCase())) {
            seenCats.add(placement.category.toLowerCase());
            optCategories.push({ name: placement.category, isNew: true });
          }
          if (!seenCats.has("additional skills")) {
            seenCats.add("additional skills");
            optCategories.push({ name: "Additional Skills", isNew: !existingGroupSet.has("additional skills") });
          }

          for (const optCat of optCategories) {
            const o = el("option", "", optCat.name + (optCat.isNew ? " (New)" : ""));
            o.value = optCat.name;
            if (optCat.name.toLowerCase() === placement.category.toLowerCase()) {
              o.selected = true;
            }
            sel.appendChild(o);
          }
          const customOpt = el("option", "", "Custom category...");
          customOpt.value = "__custom__";
          sel.appendChild(customOpt);

          const customInput = el("input", "ats-studio-input ats-studio-skill-cat-input");
          customInput.type = "text";
          customInput.maxLength = 32;
          customInput.placeholder = "New category name";
          customInput.setAttribute("aria-label", "Custom category for " + placement.skill);
          customInput.hidden = true;

          sel.addEventListener("change", () => {
            if (sel.value === "__custom__") {
              customInput.hidden = false;
              customInput.value = placement.category;
              customInput.focus();
              return;
            }
            customInput.hidden = true;
            const chosen = sel.value.trim() || "Additional Skills";
            const isNew = !existingGroupSet.has(chosen.toLowerCase());
            placement.category = chosen;
            placement.is_new_category = isNew;
            state.skillPlacements.set(placement.skill, placement);
            labelEl.textContent = formatLabel(chosen, isNew);
            invalidateBuildCache();
          });

          customInput.addEventListener("input", () => {
            const typed = customInput.value.trim();
            if (!typed) return;
            const isNew = !existingGroupSet.has(typed.toLowerCase());
            placement.category = typed;
            placement.is_new_category = isNew;
            state.skillPlacements.set(placement.skill, placement);
            labelEl.textContent = formatLabel(typed, isNew);
            invalidateBuildCache();
          });

          controls.appendChild(sel);
          controls.appendChild(customInput);
          row.appendChild(labelEl);
          row.appendChild(controls);
          list.appendChild(row);
        }
        placementsBox.appendChild(list);
      };

      for (const skill of optInSkills) {
        const isSelected = state.selectedSkills.has(skill);
        const chip = el(
          "button",
          "ats-studio-skill-chip" + (isSelected ? " is-selected" : ""),
          (isSelected ? "✓ " : "+ ") + skill
        );
        chip.type = "button";
        chip.setAttribute("aria-pressed", isSelected ? "true" : "false");
        chip.addEventListener("click", () => {
          if (state.selectedSkills.has(skill)) {
            state.selectedSkills.delete(skill);
            state.skillPlacements.delete(skill);
            chip.classList.remove("is-selected");
            chip.setAttribute("aria-pressed", "false");
            chip.textContent = "+ " + skill;
          } else {
            state.selectedSkills.add(skill);
            chip.classList.add("is-selected");
            chip.setAttribute("aria-pressed", "true");
            chip.textContent = "✓ " + skill;
          }
          placeBtn.disabled = state.selectedSkills.size === 0;
          renderSkillPlacements();
          invalidateBuildCache();
        });
        chipWrap.appendChild(chip);
      }

      placeBtn.addEventListener("click", async () => {
        const chosenSkills = Array.from(state.selectedSkills);
        if (chosenSkills.length === 0) return;
        placeBtn.disabled = true;
        placeBtn.textContent = "Placing skills...";
        placeStatus.textContent = "";
        placeStatus.hidden = true;

        const applyFallbackPlacements = () => {
          const fallbackCat = existingGroupNames[0] || "Additional Skills";
          const isNew = !existingGroupSet.has(fallbackCat.toLowerCase());
          for (const sk of chosenSkills) {
            if (!state.skillPlacements.has(sk)) {
              state.skillPlacements.set(sk, {
                skill: sk,
                category: fallbackCat,
                is_new_category: isNew,
              });
            }
          }
          state.skillPlacementSource = "deterministic";
          renderSkillPlacements();
          invalidateBuildCache();
        };

        try {
          const resp = await fetch(SKILLS_PLACE_ENDPOINT, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              skills: chosenSkills,
              existing_groups: Array.isArray(baseAst.skill_groups) ? baseAst.skill_groups : [],
            }),
          });
          if (!resp.ok) {
            applyFallbackPlacements();
            placeStatus.textContent = "Placed with default categories — adjust below if needed.";
            placeStatus.hidden = false;
            return;
          }
          const data = await resp.json().catch(() => null);
          const placements = data && Array.isArray(data.placements) ? data.placements : [];
          if (placements.length === 0) {
            applyFallbackPlacements();
            return;
          }
          for (const p of placements) {
            if (!p || typeof p.skill !== "string" || typeof p.category !== "string") continue;
            const sk = p.skill.trim();
            const cat = p.category.trim();
            if (!sk || !cat) continue;
            state.skillPlacements.set(sk, {
              skill: sk,
              category: cat,
              is_new_category: Boolean(p.is_new_category),
            });
          }
          state.skillPlacementSource = typeof data.source === "string" ? data.source : "";
          renderSkillPlacements();
          invalidateBuildCache();
        } catch (_err) {
          applyFallbackPlacements();
          placeStatus.textContent = "Placed locally — adjust categories below if needed.";
          placeStatus.hidden = false;
        } finally {
          placeBtn.disabled = state.selectedSkills.size === 0;
          placeBtn.textContent = "Place in Right Categories";
        }
      });

      skillsSection.appendChild(chipWrap);
      skillsSection.appendChild(placeRow);
      skillsSection.appendChild(placementsBox);
      renderSkillPlacements();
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
    downloadBtn.disabled = !state.cachedBlob;

    function assembleRequestPayload() {
      return assembleBuildPayload(checkData);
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

      const buildVersion = state.version;
      state.building = true;
      buildBtn.disabled = true;
      buildBtn.textContent = "Building & Verifying...";
      downloadBtn.disabled = true;
      state.cachedBlob = null;
      state.cachedVerification = null;
      clearNode(proofCard);
      proofCard.hidden = true;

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

        if (state.version !== buildVersion) {
          return;
        }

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
        if (state.version !== buildVersion) {
          return;
        }
        state.cachedBlob = pdfBlob;
        state.cachedVerification = verification;
        downloadBtn.disabled = false;
        dispatchStudioStateChange(checkData, { type: "pdf-built", verification });

        renderProofCard(proofCard, verification, checkData);
        proofCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (_netErr) {
        if (state.version === buildVersion) {
          showError("Network error while building the PDF. Please check your connection and retry.");
        }
      } finally {
        state.building = false;
        buildBtn.disabled = false;
        buildBtn.textContent = "Build & verify";
      }
    });

    downloadBtn.addEventListener("click", () => {
      downloadCachedPdf(checkData);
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
        return;
      }
      if (evt.key === "Tab" && drawerEl) {
        const focusables = Array.from(
          drawerEl.querySelectorAll(
            'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'
          )
        ).filter((node) => node.offsetParent !== null);
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (evt.shiftKey && (document.activeElement === first || document.activeElement === drawerEl)) {
          evt.preventDefault();
          last.focus();
        } else if (!evt.shiftKey && document.activeElement === last) {
          evt.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", keydownHandler);
    stateChangeHandler = (evt) => {
      const detail = evt && evt.detail ? evt.detail : null;
      if (!detail || detail.checkData !== checkData) return;
      if (!state.cachedBlob) {
        if (downloadBtn) downloadBtn.disabled = true;
        clearNode(proofCard);
        proofCard.hidden = true;
      }
      if (
        detail.type === "metric-edit" ||
        detail.type === "metric-undo" ||
        detail.type === "cache-invalidated"
      ) {
        refreshPreservedLinks();
      }
      if (detail.id !== undefined && placeholderWarnMap.has(detail.id)) {
        const refs = placeholderWarnMap.get(detail.id);
        const currentVal = getMetricEdit(checkData, detail.id);
        if (refs.textarea.value !== currentVal) {
          refs.textarea.value = currentVal;
        }
        const hasPlaceholder = PLACEHOLDER_RE.test(currentVal);
        refs.warn.hidden = !hasPlaceholder;
        refs.textarea.classList.toggle("is-invalid", hasPlaceholder);
      }
    };
    document.addEventListener("ats-studio-state-change", stateChangeHandler);
    drawerEl.focus();
  }

  window.AtsFixStudio = {
    open: openStudio,
    close: closeDrawer,
    getSession,
    getMetricPrompt,
    getAllMetricPrompts,
    getMetricEdit,
    setMetricEdit,
    undoMetricEdit,
    skipMetricPrompt,
    isPromptSkipped,
    applySkillPlacements,
    getAppliedSkillPlacements,
    getAppliedSummaryCounts,
    buildAndRefreshPreview,
    assembleBuildPayload,
    getPreservedLinksSummary,
    renderPreservedLinksSection,
    sanitizeAstForBuild,
    downloadCachedPdf,
    formatXyzBullet,
    formatXyzBulletDetailed,
  };
})();
