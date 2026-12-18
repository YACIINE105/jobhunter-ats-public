/* Standalone Public ATS Checker — CSP-safe DOM renderers (textContent + createElement only). */

const SVG_NS = "http://www.w3.org/2000/svg";

const INLINE_PLACEHOLDER_RE =
  /\[\s*(?:x+%?|n+%?|tbd|metric|insert\s+metric|insert\s+[\w\s]{1,24}|todo|placeholder|number|amount|percentage)\s*\]/i;

let activePreviewStudioCleanup = null;

function cleanupActivePreviewStudioListener() {
  if (typeof activePreviewStudioCleanup === "function") {
    const fn = activePreviewStudioCleanup;
    activePreviewStudioCleanup = null;
    fn();
  }
}

function buildMetricPromptMap(checkData) {
  const map = new Map();
  const prompts = Array.isArray(checkData?.cv_ast?.metric_prompts)
    ? checkData.cv_ast.metric_prompts
    : [];
  for (const mp of prompts) {
    if (mp && mp.id) {
      map.set(String(mp.id), mp);
    }
  }
  return map;
}

function getSharedMetricEdit(checkData, promptId, fallbackMap) {
  if (!promptId) return null;
  if (window.AtsFixStudio && typeof window.AtsFixStudio.getMetricEdit === "function") {
    const val = window.AtsFixStudio.getMetricEdit(checkData, promptId);
    if (typeof val === "string") return val;
  }
  return fallbackMap.has(promptId) ? fallbackMap.get(promptId) : null;
}

function setSharedMetricEdit(checkData, promptId, value, fallbackMap) {
  if (!promptId) return false;
  if (window.AtsFixStudio && typeof window.AtsFixStudio.setMetricEdit === "function") {
    const accepted = window.AtsFixStudio.setMetricEdit(checkData, promptId, value);
    if (!accepted) return false;
  }
  if (value === null || value === undefined) {
    fallbackMap.delete(promptId);
  } else {
    fallbackMap.set(promptId, String(value));
  }
  return true;
}

function clearSharedMetricEdit(checkData, promptId, originalText, fallbackMap) {
  if (!promptId) return;
  if (window.AtsFixStudio && typeof window.AtsFixStudio.undoMetricEdit === "function") {
    window.AtsFixStudio.undoMetricEdit(checkData, promptId);
  } else if (window.AtsFixStudio && typeof window.AtsFixStudio.clearMetricEdit === "function") {
    window.AtsFixStudio.clearMetricEdit(checkData, promptId);
  } else if (window.AtsFixStudio && typeof window.AtsFixStudio.setMetricEdit === "function") {
    window.AtsFixStudio.setMetricEdit(checkData, promptId, originalText);
  }
  fallbackMap.delete(promptId);
}

function formatCandidateOptionLabel(cid, mp, checkData) {
  const fullText = mp && typeof mp.bullet_text === "string" && mp.bullet_text.trim()
    ? mp.bullet_text.trim()
    : String(cid);
  let sectionLabel = mp && mp.section ? String(mp.section).trim() : "";
  let roleLabel = mp && mp.role ? String(mp.role).trim() : "";

  const targetPath = mp && typeof mp.target_path === "string" ? mp.target_path : "";
  const pathMatch = /^(experience|projects)\[(\d+)\]\.bullets\[\d+\]$/i.exec(targetPath);
  if (pathMatch) {
    const secKey = pathMatch[1].toLowerCase();
    const entryIdx = Number(pathMatch[2]);
    if (!sectionLabel) {
      sectionLabel = secKey === "experience" ? "Experience" : "Projects";
    }
    const astEntries = checkData?.cv_ast?.ast?.[secKey];
    const entry = Array.isArray(astEntries) ? astEntries[entryIdx] : null;
    if (entry && !roleLabel) {
      if (secKey === "experience") {
        roleLabel = [entry.title, entry.company].filter(Boolean).join(" @ ");
      } else {
        roleLabel = [entry.name, entry.role].filter(Boolean).join(" — ");
      }
    }
  }

  const prefix = [sectionLabel, roleLabel].filter(Boolean).join(" · ");
  return prefix ? `${prefix}: ${fullText}` : fullText;
}

const LENS_META = [
  { key: "parse", label: "Parseability & Format", weight: "20%" },
  { key: "keyword", label: "Keyword Coverage", weight: "30%" },
  { key: "evidence", label: "Impact & Evidence", weight: "20%" },
  { key: "title", label: "Role & Title Alignment", weight: "15%" },
  { key: "qualifications", label: "Qualifications", weight: "15%" },
];

const TIER_META = [
  { key: "critical", label: "Critical Requirements", weight: 3 },
  { key: "important", label: "Important Skills", weight: 2 },
  { key: "nice_to_have", label: "Nice-to-Have", weight: 1 },
];

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) {
      node.setAttribute(k, String(v));
    }
  }
  if (text !== null && text !== undefined) {
    node.textContent = String(text);
  }
  return node;
}

function setSvgHidden(el, shouldHide) {
  if (!el) return;
  if (shouldHide) {
    el.setAttribute("hidden", "");
  } else {
    el.removeAttribute("hidden");
  }
}

function scoreTone(score) {
  const n = Number(score) || 0;
  if (n >= 75) return "high";
  if (n >= 50) return "mid";
  return "low";
}

function scoreVerdict(score) {
  const n = Number(score) || 0;
  if (n >= 80) return "Strong ATS match";
  if (n >= 65) return "Competitive — minor gaps";
  if (n >= 45) return "Needs targeted tailoring";
  return "High filter risk";
}

function clearNode(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function createStatusChip(status, label, title) {
  const isMatched = status === "matched";
  const chip = el("span", `ats-chip ats-chip--${isMatched ? "matched" : "missing"}`);
  if (title) chip.title = title;
  chip.appendChild(el("span", "ats-sr-only", isMatched ? "Matched: " : "Missing: "));
  const icon = el("span", "", isMatched ? "✓ " : "✕ ");
  icon.setAttribute("aria-hidden", "true");
  chip.appendChild(icon);
  chip.appendChild(document.createTextNode(String(label)));
  return chip;
}

function createClearResultsButton(container) {
  const btn = el("button", "ats-clear-btn", "Clear results");
  btn.type = "button";
  btn.addEventListener("click", () => {
    clearNode(container);
    container.hidden = true;
  });
  return btn;
}

function createScoreRing(score, caption, subtitle) {
  const safeScore = Math.max(0, Math.min(100, Math.round(Number(score) || 0)));
  const tone = scoreTone(safeScore);
  const radius = 52;
  const circumference = 2 * Math.PI * radius;
  const dashOffset = circumference * (1 - safeScore / 100);

  const panel = el("div", "ats-ring-panel");
  const svg = svgEl("svg", {
    class: "ats-ring-svg",
    viewBox: "0 0 128 128",
    role: "img",
    "aria-label": `${caption}: ${safeScore} out of 100`,
  });

  svg.appendChild(
    svgEl("circle", {
      class: "ats-ring-track",
      cx: 64,
      cy: 64,
      r: radius,
      fill: "none",
      "stroke-width": 10,
    })
  );

  svg.appendChild(
    svgEl("circle", {
      class: `ats-ring-progress ats-ring-progress--${tone}`,
      cx: 64,
      cy: 64,
      r: radius,
      fill: "none",
      "stroke-width": 10,
      "stroke-linecap": "round",
      "stroke-dasharray": circumference.toFixed(2),
      "stroke-dashoffset": dashOffset.toFixed(2),
      transform: "rotate(-90 64 64)",
    })
  );

  const textVal = svgEl("text", {
    class: "ats-ring-value",
    x: 64,
    y: 69,
    "text-anchor": "middle",
  });
  textVal.textContent = String(safeScore);
  svg.appendChild(textVal);

  const meta = el("div", "ats-ring-meta");
  meta.appendChild(el("div", "ats-ring-caption", caption));
  meta.appendChild(el("div", "ats-ring-sub", subtitle || scoreVerdict(safeScore)));

  panel.appendChild(svg);
  panel.appendChild(meta);
  return panel;
}

function createLensBar(label, weight, rawVal) {
  const pct = Math.max(0, Math.min(100, Math.round(Number(rawVal) || 0)));
  const tone = scoreTone(pct);
  const row = el("div", "ats-lens-row");

  const head = el("div", "ats-lens-head");
  const nameWrap = el("span", "ats-lens-name", label);
  if (weight) {
    nameWrap.appendChild(el("span", "ats-lens-weight", ` (${weight})`));
  }
  head.appendChild(nameWrap);
  head.appendChild(el("span", "ats-lens-score", `${pct}%`));

  const svg = svgEl("svg", {
    class: "ats-lens-bar-svg",
    viewBox: "0 0 100 8",
    preserveAspectRatio: "none",
    "aria-hidden": "true",
  });
  svg.appendChild(
    svgEl("rect", { class: "ats-lens-bar-bg", x: 0, y: 0, width: 100, height: 8, rx: 4 })
  );
  svg.appendChild(
    svgEl("rect", {
      class: `ats-lens-bar-fill--${tone}`,
      x: 0,
      y: 0,
      width: Math.max(2, pct),
      height: 8,
      rx: 4,
    })
  );

  row.appendChild(head);
  row.appendChild(svg);
  return row;
}

function createBanner(variant, title, badgeText, items) {
  const banner = el("div", `ats-banner ats-banner--${variant}`);
  const head = el("div", "ats-banner-head");
  head.appendChild(el("strong", "ats-banner-title", title));
  if (badgeText) head.appendChild(el("span", "ats-banner-badge", badgeText));
  banner.appendChild(head);

  if (Array.isArray(items) && items.length > 0) {
    const ul = el("ul", "ats-banner-list");
    for (const item of items) {
      ul.appendChild(el("li", "", String(item)));
    }
    banner.appendChild(ul);
  }
  return banner;
}

function renderLegitimacyBanners(legitimacy) {
  const wrap = el("div", "ats-banners");
  const redFlags = Array.isArray(legitimacy?.red_flags) ? legitimacy.red_flags : [];
  const hasInjection = Boolean(legitimacy?.prompt_injection_detected);
  const injPatterns = Array.isArray(legitimacy?.injection_patterns)
    ? legitimacy.injection_patterns
    : [];

  if (hasInjection) {
    wrap.appendChild(
      createBanner(
        "danger",
        "Hidden Prompt-Injection Stripped",
        `${injPatterns.length || 1} pattern(s)`,
        injPatterns.length
          ? injPatterns.map((p) => `Sanitized suspicious pattern: ${p}`)
          : ["Hidden or adversarial instructions were stripped before scoring."]
      )
    );
  }

  if (redFlags.length > 0) {
    wrap.appendChild(
      createBanner(
        "warn",
        "Posting Legitimacy Red Flags",
        `${redFlags.length} signal(s)`,
        redFlags.map((flag) =>
          typeof flag === "string"
            ? flag.replaceAll("_", " ")
            : `${flag.code || "flag"}: ${flag.detail || flag.message || ""}`
        )
      )
    );
  } else if (!hasInjection) {
    wrap.appendChild(
      createBanner(
        "ok",
        "Posting Legitimacy & Injection Check",
        "Clean",
        ["No scam red flags or hidden prompt-injection payloads detected."]
      )
    );
  }
  return wrap;
}

function createDiagnosticsGrid(diag) {
  const grid = el("div", "ats-diag-grid");
  const d = diag || {};
  const tiles = [
    {
      label: "Pages",
      val: String(d.pages ?? 1),
      note: (d.pages ?? 1) <= 2 ? "Ideal length" : "Consider tightening",
      tone: (d.pages ?? 1) <= 2 ? "ok" : "warn",
    },
    {
      label: "Multi-Column",
      val: d.multi_column ? "Detected" : "Single",
      note: d.multi_column ? "Can scramble ATS order" : "Clean reading order",
      tone: d.multi_column ? "warn" : "ok",
    },
    {
      label: "Tables",
      val: String(d.tables ?? 0),
      note: (d.tables ?? 0) > 0 ? "Avoid layout tables" : "No table traps",
      tone: (d.tables ?? 0) > 0 ? "warn" : "ok",
    },
    {
      label: "Images",
      val: String(d.images ?? 0),
      note: (d.images ?? 0) > 0 ? "Text inside images is ignored" : "Text-first PDF",
      tone: (d.images ?? 0) > 0 ? "warn" : "ok",
    },
    {
      label: "Encoding (CID)",
      val: (d.cid_issues ?? 0) > 0 ? `${d.cid_issues} issue(s)` : "Clean",
      note: (d.cid_issues ?? 0) > 0 ? "Font glyph extraction errors" : "All glyphs readable",
      tone: (d.cid_issues ?? 0) > 0 ? "bad" : "ok",
    },
  ];

  for (const t of tiles) {
    const tile = el("div", `ats-diag-tile ats-diag-tile--${t.tone}`);
    tile.appendChild(el("div", "ats-diag-label", t.label));
    tile.appendChild(el("div", "ats-diag-val", t.val));
    tile.appendChild(el("div", "ats-diag-note", t.note));
    grid.appendChild(tile);
  }
  return grid;
}

function createActionPlanCard(items) {
  const card = el("section", "ats-card");
  const head = el("div", "ats-card-header");
  const titleWrap = el("div");
  titleWrap.appendChild(el("h3", "ats-card-title", "Prioritized Action Plan"));
  titleWrap.appendChild(
    el("p", "ats-card-sub", "Concrete edits ranked by ATS impact — copy straight into your notes.")
  );
  head.appendChild(titleWrap);

  const list = Array.isArray(items) ? items.filter(Boolean) : [];
  if (list.length > 0) {
    const copyBtn = el("button", "ats-copy-btn", "Copy Action Plan");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      const text = list.map((item, idx) => `${idx + 1}. ${item}`).join("\n");
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        }
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          copyBtn.textContent = "Copy Action Plan";
        }, 1800);
      } catch {
        copyBtn.textContent = "Copy failed";
      }
    });
    head.appendChild(copyBtn);
  }

  card.appendChild(head);

  if (list.length === 0) {
    card.appendChild(el("p", "ats-empty-note", "No urgent formatting or keyword blockers detected."));
  } else {
    const ol = el("ol", "ats-issues-list");
    for (const item of list) {
      ol.appendChild(el("li", "", String(item)));
    }
    card.appendChild(ol);
  }
  return card;
}

function pluralize(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function fitOverlappingSvgWords(svg) {
  if (!svg || !svg.isConnected) return;
  const nodes = svg.querySelectorAll("text.ats-svg-word");
  if (!nodes.length) return;

  const items = [];
  for (const node of nodes) {
    const x = Number(node.getAttribute("x"));
    const y = Number(node.getAttribute("y"));
    const fontSize = Number(node.getAttribute("font-size"));
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(fontSize) || fontSize <= 0) {
      continue;
    }
    items.push({ node, x, y, fontSize });
  }

  const rows = [];
  for (const item of items) {
    let targetRow = null;
    for (const row of rows) {
      if (Math.abs(item.y - row.y) <= 2.5) {
        targetRow = row;
        break;
      }
    }
    if (targetRow) {
      targetRow.items.push(item);
    } else {
      rows.push({ y: item.y, items: [item] });
    }
  }

  for (const row of rows) {
    if (row.items.length < 2) continue;
    row.items.sort((a, b) => a.x - b.x);
    for (let i = 0; i < row.items.length - 1; i += 1) {
      const curr = row.items[i];
      const next = row.items[i + 1];
      const avail = next.x - curr.x - 1.5;
      if (avail > 4 && typeof curr.node.getComputedTextLength === "function") {
        const len = curr.node.getComputedTextLength();
        if (len > avail) {
          const scaled = Math.max(5.5, (curr.fontSize * avail) / len).toFixed(2);
          curr.node.setAttribute("font-size", scaled);
        }
      }
    }
  }
}

function renderPdfPagesView(
  preview,
  {
    railNoteMap,
    onActivate,
    pinNumById,
    pageLabelPrefix = "Original CV",
    layoutBadge = "Exact layout",
  } = {}
) {
  const pages = Array.isArray(preview?.pages_layout) ? preview.pages_layout : [];
  const rawHints = Array.isArray(preview?.insertion_hints) ? preview.insertion_hints : [];
  const total = pages.length;

  const stack = el("div", "ats-cvp-pages-stack");
  const targetMap = new Map();
  const hlRects = [];
  const pinGroups = [];
  const insertGroups = [];

  const registerTarget = (id, node) => {
    if (!targetMap.has(id)) targetMap.set(id, []);
    targetMap.get(id).push(node);
  };

  const triggerActivate = (id) => {
    if (typeof onActivate === "function") {
      onActivate(id, { scrollPaper: false, scrollRail: true });
    } else if (railNoteMap && railNoteMap.has(id)) {
      const note = railNoteMap.get(id);
      if (note && !note.hidden && typeof note.scrollIntoView === "function") {
        note.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
  };

  let fallbackPin = 1;
  const resolvePin = (id) => {
    if (pinNumById && pinNumById.has(id)) return pinNumById.get(id);
    const num = fallbackPin;
    fallbackPin += 1;
    return num;
  };

  pages.forEach((p, pageIdx) => {
    const pageNo = p?.page_no ?? pageIdx + 1;
    const width = Number(p?.width) || 595;
    const height = Number(p?.height) || 842;

    const pageCard = el("div", "ats-cvp-page-card");
    const pageBar = el("div", "ats-cvp-page-bar");
    pageBar.appendChild(el("span", "", `${pageLabelPrefix} · Page ${pageNo} of ${total}`));
    pageBar.appendChild(el("span", "", layoutBadge));
    pageCard.appendChild(pageBar);

    const svg = svgEl("svg", {
      class: "ats-cvp-page-svg",
      viewBox: `0 0 ${width} ${height}`,
    });

    // 1. White page background
    svg.appendChild(svgEl("rect", { x: 0, y: 0, width, height, fill: "#ffffff" }));

    // 2. Divider rules
    const rules = Array.isArray(p?.rules) ? p.rules : [];
    for (const r of rules) {
      if (!r) continue;
      svg.appendChild(
        svgEl("line", {
          class: "ats-svg-rule",
          x1: Number(r.x0) || 0,
          y1: Number(r.y) || 0,
          x2: Number(r.x1) || 0,
          y2: Number(r.y) || 0,
        })
      );
    }

    // 3. Highlight overlays
    const overlays = Array.isArray(p?.overlays) ? p.overlays : [];
    const normalizedOverlays = overlays.map((ov, ovIdx) => {
      const rawSev = ov?.severity;
      const severity =
        rawSev === "edit" || rawSev === "warn" || rawSev === "good" ? rawSev : "edit";
      const rawRects = Array.isArray(ov?.rects)
        ? ov.rects.filter((r) => r && typeof r === "object")
        : [];
      return {
        ov,
        id: ov?.id ? String(ov.id) : `ov-${pageNo}-${ovIdx}`,
        severity,
        x0: Number(ov?.x0) || 0,
        x1: Number(ov?.x1) || 0,
        top: Number(ov?.top) || 0,
        bottom: Number(ov?.bottom) || 0,
        rects: rawRects,
        title: ov?.title || ov?.label || "",
        suggestion: ov?.suggestion || ov?.reason || "",
      };
    });

    for (const item of normalizedOverlays) {
      const tip = [item.title, item.suggestion].filter(Boolean).join(" — ");
      const hasMultiRects = Array.isArray(item.rects) && item.rects.length > 0;

      if (hasMultiRects) {
        const group = svgEl("g", {
          class: `ats-svg-hl-group ats-svg-hl-group--${item.severity}`,
          "data-item-id": item.id,
          tabindex: 0,
          role: "button",
        });
        group.dataset.itemId = item.id;
        group.dataset.severity = item.severity;
        if (tip) {
          group.appendChild(svgEl("title", {}, tip));
        }

        const childRects = [];
        for (const r of item.rects) {
          const rx0 = Number(r?.x0) || 0;
          const rx1 = Number(r?.x1) || 0;
          const rtop = Number(r?.top) || 0;
          const rbottom = Number(r?.bottom) || 0;
          const rect = svgEl("rect", {
            class: `ats-svg-hl ats-svg-hl--${item.severity}`,
            x: rx0 - 1.5,
            y: rtop - 1,
            width: Math.max(4, rx1 - rx0 + 3),
            height: Math.max(6, rbottom - rtop + 2),
            rx: 2,
          });
          rect.dataset.itemId = item.id;
          rect.dataset.severity = item.severity;
          group.appendChild(rect);
          registerTarget(item.id, rect);
          childRects.push(rect);
        }

        const handleActivate = () => {
          if (
            group.classList.contains("ats-svg-hl--muted") ||
            group.getAttribute("aria-disabled") === "true"
          ) {
            return;
          }
          triggerActivate(item.id);
        };
        group.addEventListener("click", handleActivate);
        group.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            handleActivate();
          }
        });

        svg.appendChild(group);
        registerTarget(item.id, group);
        hlRects.push({ node: group, childRects, severity: item.severity });
      } else {
        const rect = svgEl("rect", {
          class: `ats-svg-hl ats-svg-hl--${item.severity}`,
          x: item.x0 - 1.5,
          y: item.top - 1,
          width: Math.max(4, item.x1 - item.x0 + 3),
          height: Math.max(6, item.bottom - item.top + 2),
          rx: 2,
          tabindex: 0,
          role: "button",
        });
        rect.dataset.itemId = item.id;
        rect.dataset.severity = item.severity;

        if (tip) {
          rect.appendChild(svgEl("title", {}, tip));
        }

        const handleActivate = () => {
          if (
            rect.classList.contains("ats-svg-hl--muted") ||
            rect.getAttribute("aria-disabled") === "true"
          ) {
            return;
          }
          triggerActivate(item.id);
        };
        rect.addEventListener("click", handleActivate);
        rect.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            handleActivate();
          }
        });

        svg.appendChild(rect);
        registerTarget(item.id, rect);
        hlRects.push({ node: rect, childRects: [], severity: item.severity });
      }
    }

    // 4. Original CV words
    const words = Array.isArray(p?.words) ? p.words : [];
    for (const w of words) {
      if (!w) continue;
      let wordText = String(w.t ?? "");
      if (/^\(cid:\d+\)$/.test(wordText.trim())) {
        wordText = "•";
      } else if (/\(cid:\d+\)/.test(wordText)) {
        wordText = wordText.replace(/\(cid:\d+\)/g, "").trim();
        if (!wordText) continue;
      }
      const wordAttrs = {
        class: "ats-svg-word",
        x: Number(w.x0) || 0,
        y: (Number(w.bottom) || 0) - 2,
        "font-size": ((Number(w.s) || 10) * 0.86).toFixed(2),
        "font-weight": w.b ? "700" : "400",
        "font-style": w.i ? "italic" : "normal",
      };
      const textNode = svgEl("text", wordAttrs, wordText);
      svg.appendChild(textNode);
    }

    // 5. Numbered edit pin badges in the left margin
    const pinnedIds = new Set();
    for (const item of normalizedOverlays) {
      if (item.severity !== "edit" && item.severity !== "warn") continue;
      if (pinnedIds.has(item.id)) continue;
      pinnedIds.add(item.id);

      const pinNo = resolvePin(item.id);
      const cx = Math.max(12, item.x0 - 11);
      const cy = (item.top + item.bottom) / 2;

      const pinGroup = svgEl("g", {
        class: "ats-svg-pin-group",
        tabindex: 0,
        role: "button",
      });
      pinGroup.dataset.itemId = item.id;
      pinGroup.dataset.severity = item.severity;
      const pinTip = [item.title, item.suggestion].filter(Boolean).join(" — ");
      if (pinTip) {
        pinGroup.appendChild(svgEl("title", {}, pinTip));
      }
      pinGroup.appendChild(svgEl("circle", { class: "ats-svg-pin-circle", cx, cy, r: 7.5 }));
      pinGroup.appendChild(
        svgEl(
          "text",
          { class: "ats-svg-pin-text", x: cx, y: cy + 3, "text-anchor": "middle" },
          String(pinNo)
        )
      );

      const handlePinActivate = () => {
        if (pinGroup.hasAttribute("hidden")) return;
        triggerActivate(item.id);
      };
      pinGroup.addEventListener("click", handlePinActivate);
      pinGroup.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handlePinActivate();
        }
      });

      svg.appendChild(pinGroup);
      registerTarget(item.id, pinGroup);
      pinGroups.push(pinGroup);
    }

    // 6. Insertion hint overlays for this page
    rawHints.forEach((hint, hintIdx) => {
      if (!hint || hint.page_no !== pageNo) return;
      const y = Number(hint.y);
      if (!Number.isFinite(y)) return;

      const hintId = hint.id ? String(hint.id) : `ins-${hintIdx}`;
      const pinNo = resolvePin(hintId);

      const insGroup = svgEl("g", {
        class: "ats-svg-insert-group",
        tabindex: 0,
        role: "button",
      });
      insGroup.dataset.itemId = hintId;
      insGroup.dataset.severity = "insert";
      const insTip = [hint.title || "Suggested insertion", hint.suggestion]
        .filter(Boolean)
        .join(" — ");
      if (insTip) {
        insGroup.appendChild(svgEl("title", {}, insTip));
      }
      insGroup.appendChild(
        svgEl("line", {
          class: "ats-svg-insert-line",
          x1: 28,
          y1: y,
          x2: width - 28,
          y2: y,
        })
      );
      const pillY = Math.min(height - 12, y);
      const insPill = svgEl("rect", {
        class: "ats-svg-insert-pill",
        x: width - 88,
        y: pillY - 7,
        width: 76,
        height: 14,
        rx: 7,
      });
      insGroup.appendChild(insPill);
      insGroup.appendChild(
        svgEl(
          "text",
          {
            class: "ats-svg-insert-label",
            x: width - 50,
            y: pillY + 2.5,
            "text-anchor": "middle",
          },
          `${pinNo} · INSERT HERE`
        )
      );

      const handleInsActivate = () => {
        if (insGroup.hasAttribute("hidden")) return;
        triggerActivate(hintId);
      };
      insGroup.addEventListener("click", handleInsActivate);
      insGroup.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          handleInsActivate();
        }
      });

      svg.appendChild(insGroup);
      registerTarget(hintId, insGroup);
      registerTarget(hintId, insPill);
      insertGroups.push(insGroup);
    });

    pageCard.appendChild(svg);
    stack.appendChild(pageCard);
    requestAnimationFrame(() => fitOverlappingSvgWords(svg));
  });

  const applyFilter = (mode) => {
    for (const entry of hlRects) {
      const node = entry.node;
      const isGood = entry.severity === "good";
      const mute = (mode === "edit" && isGood) || (mode === "good" && !isGood);
      node.classList.toggle("ats-svg-hl--muted", mute);
      for (const child of entry.childRects) {
        child.classList.toggle("ats-svg-hl--muted", mute);
      }
      if (mute) {
        node.tabIndex = -1;
        node.setAttribute("tabindex", "-1");
        node.setAttribute("aria-disabled", "true");
      } else {
        node.tabIndex = 0;
        node.setAttribute("tabindex", "0");
        node.removeAttribute("aria-disabled");
      }
    }

    const hideEdits = mode === "good";
    for (const pin of pinGroups) {
      setSvgHidden(pin, hideEdits);
      if (hideEdits) {
        pin.setAttribute("aria-hidden", "true");
        pin.setAttribute("tabindex", "-1");
      } else {
        pin.removeAttribute("aria-hidden");
        pin.setAttribute("tabindex", "0");
      }
    }
    for (const ins of insertGroups) {
      setSvgHidden(ins, hideEdits);
      if (hideEdits) {
        ins.setAttribute("aria-hidden", "true");
        ins.setAttribute("tabindex", "-1");
      } else {
        ins.removeAttribute("aria-hidden");
        ins.setAttribute("tabindex", "0");
      }
    }
  };

  return {
    root: stack,
    targetMap,
    hlRects,
    pinGroups,
    insertGroups,
    applyFilter,
  };
}

function createStudioOpenButton(checkData, onBeforeOpen = null) {
  if (!checkData || !checkData.cv_ast) return null;
  const btn = el("button", "pill-btn pill-btn--dark ats-open-studio-btn", "Fix & Download ATS PDF");
  btn.type = "button";
  btn.id = "ats-open-studio-btn";
  btn.addEventListener("click", () => {
    if (typeof onBeforeOpen === "function" && onBeforeOpen() === false) {
      return;
    }
    if (window.AtsFixStudio && typeof window.AtsFixStudio.open === "function") {
      window.AtsFixStudio.open(checkData);
    }
  });
  return btn;
}

function createCvPreviewCard(preview, modeLabel = "full", checkData = null) {
  const hasPdfPages = Array.isArray(preview?.pages_layout) && preview.pages_layout.length > 0;
  const hasLines = Array.isArray(preview?.lines) && preview.lines.length > 0;
  if (!preview || (!hasPdfPages && !hasLines)) {
    return null;
  }

  const rawLines = hasLines ? preview.lines : [];
  const rawHints = Array.isArray(preview.insertion_hints) ? preview.insertion_hints : [];

  let computedEditCount = 0;
  let computedMatchedCount = 0;
  const orderedHints = [];
  const railItems = [];
  const pinNumById = new Map();
  const pdfGoodHighlights = [];

  const hintsByLine = new Map();
  const orphanHints = [];
  let normalizedLines = [];

  if (hasPdfPages) {
    const pageNos = new Set(
      preview.pages_layout.map((p, idx) => p?.page_no ?? idx + 1)
    );
    const hintsByPage = new Map();
    const orphanPdfHints = [];
    rawHints.forEach((hint, idx) => {
      if (!hint) return;
      const y = Number(hint.y);
      const entry = {
        id: hint.id ? String(hint.id) : `ins-${idx}`,
        pageNo: hint.page_no,
        y,
        x0: Number(hint.x0) || 0,
        lineNo: hint.target_line_no ?? hint.line_no,
        section: hint.target_section || hint.section || "",
        category: hint.category || "",
        title: hint.title || "Suggested insertion",
        suggestion: hint.suggestion || "",
        severity: "insert",
        pinNum: 0,
      };
      if (pageNos.has(entry.pageNo) && Number.isFinite(entry.y)) {
        if (!hintsByPage.has(entry.pageNo)) hintsByPage.set(entry.pageNo, []);
        hintsByPage.get(entry.pageNo).push(entry);
      } else {
        orphanPdfHints.push(entry);
      }
    });

    let nextPinNum = 1;
    const seenEditIds = new Set();
    preview.pages_layout.forEach((p, pageIdx) => {
      const pageNo = p?.page_no ?? pageIdx + 1;
      const pageOverlays = Array.isArray(p?.overlays) ? p.overlays : [];
      const pageEntries = [];

      pageOverlays.forEach((ov, ovIdx) => {
        if (!ov) return;
        const rawSev = ov.severity;
        const severity =
          rawSev === "edit" || rawSev === "warn" || rawSev === "good" ? rawSev : "edit";
        const id = ov.id ? String(ov.id) : `ov-${pageNo}-${ovIdx}`;
        if (severity === "good") {
          computedMatchedCount += 1;
          pdfGoodHighlights.push({
            id,
            title: ov.title || ov.label || ov.text || "",
            matchText: ov.text || ov.match_text || ov.label || ov.title || "",
          });
          return;
        }
        if (seenEditIds.has(id)) return;
        seenEditIds.add(id);
        computedEditCount += 1;
        pageEntries.push({
          kind: "overlay",
          sortY: Number(ov.top) || 0,
          sortX: Number(ov.x0) || 0,
          order: ovIdx,
          item: {
            id,
            kind: ov.kind || "edit",
            severity,
            badgeText: "Edit",
            badgeTone: severity === "warn" ? "edit" : severity,
            pageNo,
            lineNo: ov.line_no,
            section: ov.section || "",
            title: ov.title || ov.label || ov.text || "Edit point",
            suggestion: ov.suggestion || ov.reason || "",
            originalText:
              ov.original_bullet_text || ov.bullet_text || ov.text || ov.match_text || "",
            metricPromptId: ov.metric_prompt_id ? String(ov.metric_prompt_id) : null,
            metricPromptCandidates: Array.isArray(ov.metric_prompt_candidates)
              ? ov.metric_prompt_candidates.map((c) => String(c))
              : [],
          },
        });
      });

      const pageHints = hintsByPage.get(pageNo) || [];
      pageHints.forEach((hint, hIdx) => {
        computedEditCount += 1;
        pageEntries.push({
          kind: "hint",
          sortY: hint.y,
          sortX: hint.x0,
          order: pageOverlays.length + hIdx,
          hint,
        });
      });

      pageEntries.sort((a, b) => {
        if (a.sortY !== b.sortY) return a.sortY - b.sortY;
        if (a.sortX !== b.sortX) return a.sortX - b.sortX;
        return a.order - b.order;
      });

      for (const entry of pageEntries) {
        const pinNum = nextPinNum;
        nextPinNum += 1;
        if (entry.kind === "overlay") {
          pinNumById.set(entry.item.id, pinNum);
          railItems.push({ ...entry.item, pinNum });
        } else {
          const hint = entry.hint;
          hint.pinNum = pinNum;
          pinNumById.set(hint.id, pinNum);
          orderedHints.push(hint);
          railItems.push({
            id: hint.id,
            pinNum,
            severity: "insert",
            category: hint.category || "",
            badgeText: "Insert",
            badgeTone: "insert",
            pageNo: hint.pageNo,
            lineNo: hint.lineNo,
            section: hint.section,
            title: hint.title,
            suggestion: hint.suggestion,
          });
        }
      }
    });

    for (const hint of orphanPdfHints) {
      computedEditCount += 1;
      hint.pinNum = nextPinNum;
      nextPinNum += 1;
      pinNumById.set(hint.id, hint.pinNum);
      orderedHints.push(hint);
      railItems.push({
        id: hint.id,
        pinNum: hint.pinNum,
        severity: "insert",
        category: hint.category || "",
        badgeText: "Insert",
        badgeTone: "insert",
        pageNo: hint.pageNo,
        lineNo: hint.lineNo,
        section: hint.section,
        title: hint.title,
        suggestion: hint.suggestion,
      });
    }
  } else {
    const lineNos = new Set(rawLines.map((l) => l.line_no));
    rawHints.forEach((hint, idx) => {
      if (!hint) return;
      const entry = {
        id: hint.id ? String(hint.id) : `ins-${idx}`,
        lineNo: hint.target_line_no,
        section: hint.target_section || hint.section || "",
        category: hint.category || "",
        title: hint.title || "Suggested insertion",
        suggestion: hint.suggestion || "",
        severity: "insert",
        pinNum: 0,
      };
      if (lineNos.has(entry.lineNo)) {
        if (!hintsByLine.has(entry.lineNo)) hintsByLine.set(entry.lineNo, []);
        hintsByLine.get(entry.lineNo).push(entry);
      } else {
        orphanHints.push(entry);
      }
    });

    computedEditCount = rawHints.length;

    normalizedLines = rawLines.map((line) => {
      const text = typeof line.text === "string" ? line.text : String(line.text ?? "");
      const rawHighlights = Array.isArray(line.highlights) ? line.highlights : [];
      const sorted = rawHighlights
        .map((hl, idx) => {
          const start = Math.max(0, Math.min(text.length, Number(hl?.start) || 0));
          const end = Math.max(0, Math.min(text.length, Number(hl?.end) || 0));
          const rawSev = hl?.severity;
          const severity =
            rawSev === "edit" || rawSev === "warn" || rawSev === "good" ? rawSev : "edit";
          return {
            id: hl?.id ? String(hl.id) : `hl-${line.line_no}-${idx}`,
            start,
            end,
            severity,
            title: hl?.title || hl?.label || text.slice(start, end),
            suggestion: hl?.suggestion || hl?.reason || "",
            section: hl?.section || line.section || "",
            lineNo: line.line_no,
            matchText: text.slice(start, end),
            originalBulletText: hl?.original_bullet_text ? String(hl.original_bullet_text) : "",
            metricPromptId: hl?.metric_prompt_id ? String(hl.metric_prompt_id) : null,
            metricPromptCandidates: Array.isArray(hl?.metric_prompt_candidates)
              ? hl.metric_prompt_candidates.map((c) => String(c))
              : [],
          };
        })
        .filter((hl) => hl.end > hl.start)
        .sort((a, b) => {
          if (a.start !== b.start) return a.start - b.start;
          const rank = (s) => (s === "edit" ? 0 : s === "warn" ? 1 : 2);
          if (rank(a.severity) !== rank(b.severity)) return rank(a.severity) - rank(b.severity);
          return b.end - a.end;
        });

      const highlights = [];
      let cursor = 0;
      for (const hl of sorted) {
        if (hl.start < cursor) continue;
        highlights.push(hl);
        cursor = hl.end;
        if (hl.severity === "edit" || hl.severity === "warn") {
          computedEditCount += 1;
        } else if (hl.severity === "good") {
          computedMatchedCount += 1;
        }
      }

      return {
        lineNo: line.line_no,
        text,
        section: line.section || "",
        kind: line.kind || "",
        isHeading: line.kind === "heading" || Boolean(line.is_heading),
        isBullet: line.kind === "bullet" || Boolean(line.is_bullet),
        isBlank: line.kind === "blank" || Boolean(line.is_blank) || text.trim().length === 0,
        highlights,
      };
    });

    let nextPinNum = 1;
    for (const line of normalizedLines) {
      for (const hl of line.highlights) {
        if (hl.severity === "edit" || hl.severity === "warn") {
          hl.pinNum = nextPinNum;
          nextPinNum += 1;
          railItems.push({
            id: hl.id,
            kind: "edit",
            pinNum: hl.pinNum,
            severity: hl.severity,
            badgeText: "Edit",
            badgeTone: hl.severity === "warn" ? "edit" : hl.severity,
            lineNo: hl.lineNo,
            section: hl.section,
            title: hl.title,
            suggestion: hl.suggestion,
            originalText: hl.originalBulletText || hl.matchText || line.text || "",
            metricPromptId: hl.metricPromptId || null,
            metricPromptCandidates: Array.isArray(hl.metricPromptCandidates)
              ? hl.metricPromptCandidates
              : [],
          });
        }
      }
      const lineHints = hintsByLine.get(line.lineNo);
      if (lineHints) {
        for (const hint of lineHints) {
          hint.pinNum = nextPinNum;
          nextPinNum += 1;
          orderedHints.push(hint);
          railItems.push({
            id: hint.id,
            pinNum: hint.pinNum,
            severity: "insert",
            category: hint.category || "",
            badgeText: "Insert",
            badgeTone: "insert",
            lineNo: hint.lineNo,
            section: hint.section,
            title: hint.title,
            suggestion: hint.suggestion,
          });
        }
      }
    }
    for (const hint of orphanHints) {
      hint.pinNum = nextPinNum;
      nextPinNum += 1;
      orderedHints.push(hint);
      railItems.push({
        id: hint.id,
        pinNum: hint.pinNum,
        severity: "insert",
        category: hint.category || "",
        badgeText: "Insert",
        badgeTone: "insert",
        lineNo: hint.lineNo,
        section: hint.section,
        title: hint.title,
        suggestion: hint.suggestion,
      });
    }
  }

  const editCount =
    typeof preview.edit_count === "number"
      ? preview.edit_count
      : typeof preview.summary?.edit_count === "number"
        ? preview.summary.edit_count
        : computedEditCount;
  const matchedCount =
    typeof preview.matched_count === "number"
      ? preview.matched_count
      : typeof preview.summary?.matched_count === "number"
        ? preview.summary.matched_count
        : computedMatchedCount;

  const card = el("section", "ats-card ats-cvp-card");

  const head = el("div", "ats-card-header");
  const titleWrap = el("div");
  const cardTitle =
    modeLabel === "cv"
      ? "Annotated CV Preview — CV Self-Check"
      : "Annotated CV Preview — Where to Edit";
  titleWrap.appendChild(el("h3", "ats-card-title", cardTitle));
  const subParts = [pluralize(editCount, "edit point")];
  if (matchedCount > 0) {
    subParts.push(pluralize(matchedCount, "matched skill"));
  }
  titleWrap.appendChild(
    el(
      "p",
      "ats-card-sub",
      `${subParts.join(" · ")} — click any highlight or note to jump to that line.`
    )
  );
  head.appendChild(titleWrap);
  let activeInlineEditor = null;
  const guardBeforeStudioOpen = (localDirtyWarn = null) => {
    if (activeInlineEditor && activeInlineEditor.isDirty()) {
      if (localDirtyWarn) localDirtyWarn.hidden = false;
      activeInlineEditor.showDirtyWarning();
      return false;
    }
    return true;
  };

  const headerActions = el("div", "ats-cvp-header-actions");
  let applyRefreshBtn = null;
  let headerDownloadBtn = null;
  let isRefreshingCv = false;

  if (checkData && checkData.cv_ast) {
    applyRefreshBtn = el(
      "button",
      "pill-btn ats-apply-all-refresh-btn",
      "Apply All Edits & Refresh CV"
    );
    applyRefreshBtn.type = "button";
    applyRefreshBtn.id = "ats-apply-all-refresh-btn";
    headerActions.appendChild(applyRefreshBtn);

    headerDownloadBtn = el(
      "button",
      "pill-btn ats-header-download-btn",
      "Download Edited PDF"
    );
    headerDownloadBtn.type = "button";
    headerDownloadBtn.id = "ats-header-download-btn";
    headerDownloadBtn.hidden = true;
    headerDownloadBtn.addEventListener("click", () => {
      if (window.AtsFixStudio && typeof window.AtsFixStudio.downloadCachedPdf === "function") {
        window.AtsFixStudio.downloadCachedPdf(checkData);
      }
    });
    headerActions.appendChild(headerDownloadBtn);
  }

  const studioBtn = createStudioOpenButton(checkData, () => guardBeforeStudioOpen());
  if (studioBtn) {
    headerActions.appendChild(studioBtn);
  }
  if (headerActions.childNodes.length > 0) {
    head.appendChild(headerActions);
  }
  card.appendChild(head);

  const toolbar = el("div", "ats-cvp-toolbar");
  const filters = el("div", "ats-cvp-filters");
  filters.setAttribute("role", "group");
  filters.setAttribute("aria-label", "Filter CV annotations");

  const filterDefs = [
    { key: "all", label: "All" },
    { key: "edit", label: `Edits Needed (${editCount})` },
  ];
  if (matchedCount > 0) {
    filterDefs.push({ key: "good", label: `Matched (${matchedCount})` });
  }
  const filterBtns = [];
  for (const fd of filterDefs) {
    const btn = el("button", "ats-cvp-filter-btn" + (fd.key === "all" ? " is-active" : ""), fd.label);
    btn.type = "button";
    btn.dataset.filter = fd.key;
    btn.setAttribute("aria-pressed", fd.key === "all" ? "true" : "false");
    filters.appendChild(btn);
    filterBtns.push(btn);
  }
  toolbar.appendChild(filters);

  const legend = el("div", "ats-cvp-legend");
  const legendDefs = [{ cls: "edit", label: "Edit needed" }];
  if (matchedCount > 0) {
    legendDefs.push({ cls: "good", label: "Matched skill" });
  }
  if (orderedHints.length > 0) {
    legendDefs.push({ cls: "insert", label: "Insertion point" });
  }
  for (const ld of legendDefs) {
    const item = el("span", "ats-cvp-legend-item");
    const swatch = el("span", `ats-cvp-swatch ats-cvp-swatch--${ld.cls}`);
    swatch.setAttribute("aria-hidden", "true");
    item.appendChild(swatch);
    item.appendChild(document.createTextNode(ld.label));
    legend.appendChild(item);
  }
  toolbar.appendChild(legend);
  card.appendChild(toolbar);

  const split = el("div", "ats-cvp-split");
  const paperCol = el("div", "ats-cvp-paper-col");
  const rail = el("div", "ats-cvp-rail");

  const refreshErrorEl = el("div", "ats-cvp-refresh-error");
  refreshErrorEl.setAttribute("role", "alert");
  refreshErrorEl.hidden = true;
  paperCol.appendChild(refreshErrorEl);

  const deltaBanner = el("div", "ats-cvp-delta-banner");
  deltaBanner.setAttribute("aria-live", "polite");
  deltaBanner.hidden = true;
  paperCol.appendChild(deltaBanner);

  const modeToggle = el("div", "ats-cvp-mode-toggle");
  modeToggle.setAttribute("role", "group");
  modeToggle.setAttribute("aria-label", "CV preview version");
  modeToggle.hidden = true;

  const origModeBtn = el("button", "ats-cvp-mode-btn is-active", "Original CV");
  origModeBtn.type = "button";
  origModeBtn.setAttribute("aria-pressed", "true");

  const editedModeBtn = el("button", "ats-cvp-mode-btn", "Edited CV (Refreshed)");
  editedModeBtn.type = "button";
  editedModeBtn.setAttribute("aria-pressed", "false");

  modeToggle.appendChild(origModeBtn);
  modeToggle.appendChild(editedModeBtn);
  paperCol.appendChild(modeToggle);

  const origPaperHost = el("div", "ats-cvp-paper-host");
  const editedPaperHost = el("div", "ats-cvp-paper-host");
  editedPaperHost.hidden = true;
  paperCol.appendChild(origPaperHost);
  paperCol.appendChild(editedPaperHost);

  const setPaperMode = (mode) => {
    const showEdited = mode === "edited";
    origPaperHost.hidden = showEdited;
    editedPaperHost.hidden = !showEdited;
    origModeBtn.classList.toggle("is-active", !showEdited);
    origModeBtn.setAttribute("aria-pressed", showEdited ? "false" : "true");
    editedModeBtn.classList.toggle("is-active", showEdited);
    editedModeBtn.setAttribute("aria-pressed", showEdited ? "true" : "false");
  };

  origModeBtn.addEventListener("click", () => setPaperMode("original"));
  editedModeBtn.addEventListener("click", () => setPaperMode("edited"));

  const renderDeltaBanner = (verification) => {
    while (deltaBanner.firstChild) { deltaBanner.removeChild(deltaBanner.firstChild); }
    if (!verification || typeof verification !== "object") {
      deltaBanner.hidden = true;
      return;
    }
    const pickScore = (obj) => {
      if (!obj || typeof obj !== "object") return null;
      for (const v of [obj.overall_score, obj.score, obj.overall]) {
        if (typeof v === "number" && !Number.isNaN(v)) return v;
      }
      return null;
    };
    const beforeScore =
      pickScore(verification.before_scores) ??
      (typeof checkData?.overall_score === "number" ? checkData.overall_score : null) ??
      (typeof checkData?.score === "number" ? checkData.score : null);
    const afterScore = pickScore(verification.after_scores);
    const deltaOverall =
      typeof verification.delta_overall === "number"
        ? verification.delta_overall
        : beforeScore !== null && afterScore !== null
          ? Number((afterScore - beforeScore).toFixed(1))
          : null;

    const scoreBlock = el("div", "ats-cvp-delta-score");
    scoreBlock.appendChild(el("span", "ats-cvp-delta-label", "5-Lens Score"));
    if (afterScore !== null) {
      const scoreText =
        beforeScore !== null
          ? `${Math.round(beforeScore)} → ${Math.round(afterScore)}`
          : `${Math.round(afterScore)}`;
      scoreBlock.appendChild(el("strong", "ats-cvp-delta-val", scoreText));
      if (deltaOverall !== null) {
        const sign = deltaOverall > 0 ? "+" : "";
        const pillCls =
          deltaOverall > 0
            ? "ats-cvp-delta-pill ats-cvp-delta-pill--up"
            : deltaOverall < 0
              ? "ats-cvp-delta-pill ats-cvp-delta-pill--down"
              : "ats-cvp-delta-pill ats-cvp-delta-pill--flat";
        scoreBlock.appendChild(el("span", pillCls, `${sign}${deltaOverall.toFixed(1)}`));
      }
    } else {
      scoreBlock.appendChild(el("strong", "ats-cvp-delta-val", "Refreshed Clean-Room PDF"));
    }
    deltaBanner.appendChild(scoreBlock);

    const badges = el("div", "ats-cvp-delta-badges");
    const cidClean = verification.cid_clean !== false;
    badges.appendChild(
      el(
        "span",
        `ats-cvp-delta-badge ${cidClean ? "ats-cvp-delta-badge--pass" : "ats-cvp-delta-badge--warn"}`,
        cidClean ? "CID-Clean" : "CID Warning"
      )
    );
    if (typeof verification.page_count === "number") {
      badges.appendChild(
        el(
          "span",
          "ats-cvp-delta-badge ats-cvp-delta-badge--neutral",
          pluralize(verification.page_count, "page")
        )
      );
    }
    if (typeof verification.token_retention_pct === "number") {
      badges.appendChild(
        el(
          "span",
          "ats-cvp-delta-badge ats-cvp-delta-badge--neutral",
          `${verification.token_retention_pct.toFixed(1)}% token retention`
        )
      );
    }
    deltaBanner.appendChild(badges);
    deltaBanner.hidden = false;
  };

  const syncHeaderRefreshState = () => {
    if (!applyRefreshBtn) return;
    const studio = window.AtsFixStudio;
    const counts =
      studio && typeof studio.getAppliedSummaryCounts === "function"
        ? studio.getAppliedSummaryCounts(checkData)
        : { bullets: 0, skills: 0, total: 0 };
    if (!isRefreshingCv) {
      applyRefreshBtn.textContent =
        counts.total > 0
          ? `Apply All Edits & Refresh CV (${counts.total})`
          : "Apply All Edits & Refresh CV";
    }
    if (headerDownloadBtn) {
      const session =
        studio && typeof studio.getSession === "function" ? studio.getSession(checkData) : null;
      const hasBlob = Boolean(session && session.cachedBlob);
      headerDownloadBtn.hidden = !hasBlob;
      headerDownloadBtn.disabled = !hasBlob;
    }
  };

  if (applyRefreshBtn) {
    applyRefreshBtn.addEventListener("click", async () => {
      if (isRefreshingCv) return;
      if (!guardBeforeStudioOpen()) return;
      const studio = window.AtsFixStudio;
      if (!studio || typeof studio.buildAndRefreshPreview !== "function") return;

      isRefreshingCv = true;
      applyRefreshBtn.disabled = true;
      applyRefreshBtn.textContent = "Refreshing CV...";
      refreshErrorEl.hidden = true;
      refreshErrorEl.textContent = "";

      try {
        const result = await studio.buildAndRefreshPreview(checkData);
        renderDeltaBanner(result.verification);

        while (editedPaperHost.firstChild) {
          editedPaperHost.removeChild(editedPaperHost.firstChild);
        }
        const editedPages = Array.isArray(result.pages_layout) ? result.pages_layout : [];
        if (editedPages.length > 0) {
          const editedPdfView = renderPdfPagesView(
            { pages_layout: editedPages, insertion_hints: [] },
            { pageLabelPrefix: "Edited CV", layoutBadge: "Clean-Room ATS PDF" }
          );
          editedPaperHost.appendChild(editedPdfView.root);
          modeToggle.hidden = false;
          setPaperMode("edited");
        }
        if (headerDownloadBtn) {
          headerDownloadBtn.hidden = false;
          headerDownloadBtn.disabled = false;
        }
      } catch (err) {
        refreshErrorEl.textContent =
          err && err.message ? err.message : "Could not build refreshed CV PDF. Please try again.";
        refreshErrorEl.hidden = false;
      } finally {
        isRefreshingCv = false;
        applyRefreshBtn.disabled = false;
        syncHeaderRefreshState();
      }
    });
  }

  split.appendChild(paperCol);
  split.appendChild(rail);
  card.appendChild(split);

  const lineElByNo = new Map();
  const targetElByItemId = new Map();
  const noteElByItemId = new Map();
  const itemLineNoById = new Map();
  const markEls = [];
  const inlinePinNumEls = [];
  const insertPinEls = [];
  const noteEls = [];

  let pdfView = null;
  let activeElements = [];
  const activateItem = (itemIds, { scrollPaper = false, scrollRail = false } = {}) => {
    if (scrollPaper && origPaperHost.hidden) {
      setPaperMode("original");
    }
    const ids = Array.isArray(itemIds) ? itemIds : [itemIds];
    for (const node of activeElements) {
      node.classList.remove("is-active");
    }
    for (const stale of card.querySelectorAll(
      ".ats-cvp-note.is-active, .ats-svg-hl.is-active, .ats-svg-hl-group.is-active, .ats-svg-insert-pill.is-active, .ats-cvp-matched-chip.is-active"
    )) {
      stale.classList.remove("is-active");
    }
    activeElements = [];

    let scrolledPaper = false;
    let scrolledRail = false;

    for (const itemId of ids) {
      if (pdfView) {
        const targets = pdfView.targetMap.get(itemId) || [];
        for (const target of targets) {
          target.classList.add("is-active");
          activeElements.push(target);
        }
        if (scrollPaper && !scrolledPaper && targets.length > 0 && typeof targets[0].scrollIntoView === "function") {
          targets[0].scrollIntoView({ behavior: "smooth", block: "center" });
          scrolledPaper = true;
        }
      } else {
        const lineNo = itemLineNoById.get(itemId);
        const lineEl = lineElByNo.get(lineNo);
        const targetEl = targetElByItemId.get(itemId);

        if (lineEl) {
          lineEl.classList.add("is-active");
          activeElements.push(lineEl);
          if (scrollPaper && !scrolledPaper && typeof lineEl.scrollIntoView === "function") {
            lineEl.scrollIntoView({ behavior: "smooth", block: "center" });
            scrolledPaper = true;
          }
        }
        if (targetEl) {
          targetEl.classList.add("is-active");
          activeElements.push(targetEl);
          if (!lineEl && scrollPaper && !scrolledPaper && typeof targetEl.scrollIntoView === "function") {
            targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
            scrolledPaper = true;
          }
        }
      }

      const noteEl = noteElByItemId.get(itemId);
      if (noteEl) {
        noteEl.classList.add("is-active");
        activeElements.push(noteEl);
        if (scrollRail && !scrolledRail && !noteEl.hidden && typeof noteEl.scrollIntoView === "function") {
          noteEl.scrollIntoView({ behavior: "smooth", block: "center" });
          scrolledRail = true;
        }
      }
    }
  };

  const renderInsertPin = (hint) => {
    const pin = el("button", "ats-cvp-insert-pin");
    pin.type = "button";
    pin.dataset.itemId = hint.id;
    pin.dataset.lineNo = String(hint.lineNo ?? "");
    pin.dataset.severity = "insert";
    const topRow = el("span", "ats-cvp-insert-top");
    topRow.appendChild(el("span", "ats-cvp-pin-num", String(hint.pinNum)));
    topRow.appendChild(el("span", "ats-cvp-insert-badge", "INSERT HERE"));
    topRow.appendChild(el("strong", "ats-cvp-insert-title", hint.title));
    pin.appendChild(topRow);
    if (hint.suggestion) {
      pin.appendChild(el("span", "ats-cvp-insert-text", hint.suggestion));
    }
    pin.addEventListener("click", () => {
      activateItem(hint.id, { scrollPaper: false, scrollRail: true });
    });
    targetElByItemId.set(hint.id, pin);
    itemLineNoById.set(hint.id, hint.lineNo);
    insertPinEls.push(pin);
    return pin;
  };

  const editHighlights = [];
  const goodHighlights = hasPdfPages ? pdfGoodHighlights : [];

  if (hasPdfPages) {
    pdfView = renderPdfPagesView(preview, {
      railNoteMap: noteElByItemId,
      onActivate: activateItem,
      pinNumById,
    });
    origPaperHost.appendChild(pdfView.root);
  } else {
    const paperWrap = el("div", "ats-cvp-paper-wrap");
    const paper = el("div", "ats-cvp-paper");
    paperWrap.appendChild(paper);
    origPaperHost.appendChild(paperWrap);

    for (const line of normalizedLines) {
    const hasEdit = line.highlights.some((hl) => hl.severity === "edit" || hl.severity === "warn");
    const lineClasses = ["ats-cvp-line"];
    if (line.isHeading) lineClasses.push("ats-cvp-line--heading");
    if (line.isBullet) lineClasses.push("ats-cvp-line--bullet");
    if (line.isBlank) lineClasses.push("ats-cvp-line--blank");
    if (hasEdit) lineClasses.push("ats-cvp-line--has-edit");

    const lineEl = el("div", lineClasses.join(" "));
    lineEl.dataset.lineNo = String(line.lineNo);
    lineEl.appendChild(el("span", "ats-cvp-lineno", String(line.lineNo)));

    const textEl = el("span", "ats-cvp-linetext");
    if (line.text.length === 0) {
      textEl.appendChild(document.createTextNode("\u00A0"));
    } else if (line.highlights.length === 0) {
      textEl.appendChild(document.createTextNode(line.text));
    } else {
      let cursor = 0;
      for (const hl of line.highlights) {
        if (hl.start > cursor) {
          textEl.appendChild(document.createTextNode(line.text.slice(cursor, hl.start)));
        }
        if ((hl.severity === "edit" || hl.severity === "warn") && hl.pinNum) {
          const pinNumEl = el("span", "ats-cvp-pin-num", String(hl.pinNum));
          pinNumEl.setAttribute("aria-hidden", "true");
          textEl.appendChild(pinNumEl);
          inlinePinNumEls.push(pinNumEl);
        }
        const mark = el("mark", `ats-hl ats-hl--${hl.severity}`, line.text.slice(hl.start, hl.end));
        mark.tabIndex = 0;
        mark.setAttribute("role", "button");
        mark.dataset.itemId = hl.id;
        mark.dataset.severity = hl.severity;
        const tip = [hl.title, hl.suggestion].filter(Boolean).join(" — ");
        if (tip) mark.title = tip;

        const onActivateMark = () => {
          if (
            mark.classList.contains("ats-hl--muted") ||
            mark.getAttribute("aria-disabled") === "true"
          ) {
            return;
          }
          activateItem(hl.id, { scrollPaper: false, scrollRail: true });
        };
        mark.addEventListener("click", onActivateMark);
        mark.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onActivateMark();
          }
        });

        textEl.appendChild(mark);
        targetElByItemId.set(hl.id, mark);
        itemLineNoById.set(hl.id, line.lineNo);
        markEls.push(mark);

        if (hl.severity === "good") {
          goodHighlights.push(hl);
        } else {
          editHighlights.push(hl);
        }
        cursor = hl.end;
      }
      if (cursor < line.text.length) {
        textEl.appendChild(document.createTextNode(line.text.slice(cursor)));
      }
    }

    lineEl.appendChild(textEl);
    paper.appendChild(lineEl);
    lineElByNo.set(line.lineNo, lineEl);

    const lineHints = hintsByLine.get(line.lineNo);
    if (lineHints && lineHints.length > 0) {
      for (const hint of lineHints) {
        paper.appendChild(renderInsertPin(hint));
      }
    }
  }

    for (const hint of orphanHints) {
      paper.appendChild(renderInsertPin(hint));
    }

    if (preview.summary?.truncated) {
      paperCol.appendChild(
        el(
          "div",
          "ats-cvp-trunc-note",
          `Showing first ${preview.lines.length} of ${preview.summary.total_lines} lines.`
        )
      );
    }
  }

  const metricPromptMap = buildMetricPromptMap(checkData);
  const localMetricFallback = new Map();
  const cardSyncCallbacks = [syncHeaderRefreshState];
  syncHeaderRefreshState();
  const cardXyzSyncCallbacks = [];
  const extractedXyzByPromptId = new Map();
  const xyzDraftByPromptId = new Map();
  const activeControllers = new Set();
  const activeTimers = new Set();

  const stopTimer = (timerId) => {
    if (timerId !== null && timerId !== undefined) {
      clearInterval(timerId);
      activeTimers.delete(timerId);
    }
  };

  const startElapsedTimer = (timerEl) => {
    const startedAt = Date.now();
    timerEl.textContent = "0.0s";
    timerEl.hidden = false;
    const id = setInterval(() => {
      const secs = ((Date.now() - startedAt) / 1000).toFixed(1);
      timerEl.textContent = `${secs}s`;
    }, 100);
    activeTimers.add(id);
    return id;
  };

  const XYZ_FIELD_LABELS = {
    x: "Achievement (X)",
    y: "Metric (Y)",
    z: "Method (Z)",
  };

  const getRemainingMissingFields = (promptId) => {
    if (!promptId) return [];
    const extracted = extractedXyzByPromptId.get(promptId);
    if (!extracted || !Array.isArray(extracted.missing)) return [];
    const draft = xyzDraftByPromptId.get(promptId) || extracted;
    return extracted.missing.filter((k) => {
      const v = draft && typeof draft[k] === "string" ? draft[k].trim() : "";
      return !v;
    });
  };

  const formatMissingBadgeText = (missing) => {
    if (!Array.isArray(missing) || missing.length === 0) return "";
    const labels = missing.map((k) => XYZ_FIELD_LABELS[k] || String(k).toUpperCase());
    return `Missing: ${labels.join(", ")}`;
  };

  const getBatchReadyRewriteItems = () => {
    const ready = [];
    for (const [pid, mp] of metricPromptMap.entries()) {
      if (
        window.AtsFixStudio &&
        typeof window.AtsFixStudio.isPromptSkipped === "function" &&
        window.AtsFixStudio.isPromptSkipped(checkData, pid)
      ) {
        continue;
      }
      const draft = xyzDraftByPromptId.get(pid);
      if (!draft) continue;
      const x = String(draft.x || "").trim();
      const y = String(draft.y || "").trim();
      const z = String(draft.z || "").trim();
      if (
        INLINE_PLACEHOLDER_RE.test(x) ||
        INLINE_PLACEHOLDER_RE.test(y) ||
        INLINE_PLACEHOLDER_RE.test(z)
      ) {
        continue;
      }
      const extracted = extractedXyzByPromptId.get(pid);
      let userFilledMissing = false;
      if (extracted && Array.isArray(extracted.missing) && extracted.missing.length > 0) {
        userFilledMissing = extracted.missing.some((k) => {
          const val = k === "x" ? x : k === "y" ? y : z;
          const prev = String(extracted[k] || "").trim();
          return Boolean(val) && val !== prev;
        });
      } else if (x && y) {
        userFilledMissing = true;
      }
      if (!userFilledMissing) continue;
      const sourceBullet =
        mp && typeof mp.bullet_text === "string" && mp.bullet_text.trim()
          ? mp.bullet_text.trim()
          : "";
      ready.push({ id: pid, source_bullet: sourceBullet, x, y, z });
    }
    return ready;
  };

  let batchXyzBar = null;
  let updateBatchReadyState = () => {};

  if (metricPromptMap.size > 0) {
    batchXyzBar = el("div", "ats-batch-xyz-bar");
    const analyzeBtn = el("button", "ats-batch-xyz-btn", "Analyze All Bullets (AI)");
    analyzeBtn.type = "button";
    const enhanceBtn = el(
      "button",
      "ats-batch-xyz-btn ats-batch-xyz-btn--secondary",
      "Enhance Ready Bullets (AI)"
    );
    enhanceBtn.type = "button";
    enhanceBtn.disabled = true;
    const batchCancelBtn = el(
      "button",
      "ats-batch-xyz-btn ats-batch-xyz-btn--cancel",
      "Cancel"
    );
    batchCancelBtn.type = "button";
    batchCancelBtn.hidden = true;
    const batchTimerEl = el("span", "ats-batch-xyz-timer", "0.0s");
    batchTimerEl.hidden = true;
    const batchStatusEl = el("span", "ats-batch-xyz-status");
    batchStatusEl.setAttribute("aria-live", "polite");
    batchStatusEl.hidden = true;

    batchXyzBar.appendChild(analyzeBtn);
    batchXyzBar.appendChild(enhanceBtn);
    batchXyzBar.appendChild(batchCancelBtn);
    batchXyzBar.appendChild(batchTimerEl);
    batchXyzBar.appendChild(batchStatusEl);
    rail.appendChild(batchXyzBar);

    let batchInFlight = false;
    let batchController = null;
    let batchTimerId = null;

    const setBatchStatus = (text, variant) => {
      batchStatusEl.className =
        "ats-batch-xyz-status" + (variant ? ` ats-batch-xyz-status--${variant}` : "");
      batchStatusEl.textContent = text || "";
      batchStatusEl.hidden = !text;
    };

    updateBatchReadyState = () => {
      const readyCount = getBatchReadyRewriteItems().length;
      enhanceBtn.disabled = batchInFlight || readyCount === 0;
      enhanceBtn.textContent =
        readyCount > 0
          ? `Enhance Ready Bullets (AI) (${readyCount})`
          : "Enhance Ready Bullets (AI)";
    };

    const finishBatchOp = () => {
      stopTimer(batchTimerId);
      batchTimerId = null;
      if (batchController) {
        activeControllers.delete(batchController);
        batchController = null;
      }
      batchInFlight = false;
      batchCancelBtn.hidden = true;
      batchTimerEl.hidden = true;
      analyzeBtn.disabled = false;
      updateBatchReadyState();
    };

    batchCancelBtn.addEventListener("click", () => {
      if (batchController) {
        batchController.abort();
      }
    });

    analyzeBtn.addEventListener("click", async () => {
      if (batchInFlight || typeof fetch !== "function") return;
      const bullets = [];
      for (const [pid, mp] of metricPromptMap.entries()) {
        const txt = mp && typeof mp.bullet_text === "string" ? mp.bullet_text.trim() : "";
        if (txt) bullets.push({ id: pid, bullet: txt });
        if (bullets.length >= 32) break;
      }
      if (bullets.length === 0) return;

      batchInFlight = true;
      analyzeBtn.disabled = true;
      enhanceBtn.disabled = true;
      batchCancelBtn.hidden = false;
      batchTimerId = startElapsedTimer(batchTimerEl);
      setBatchStatus("Analyzing bullets (~15–25s)...", "running");

      batchController = typeof AbortController === "function" ? new AbortController() : null;
      if (batchController) activeControllers.add(batchController);

      try {
        const fetchOpts = {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ bullets }),
        };
        if (batchController) fetchOpts.signal = batchController.signal;

        const resp = await fetch("/api/v1/studio/xyz/extract", fetchOpts);
        if (!resp.ok) {
          setBatchStatus("Could not analyze bullets right now.", "error");
          return;
        }
        const data = await resp.json().catch(() => null);
        const items = data && Array.isArray(data.items) ? data.items : [];
        let missingCount = 0;
        for (const row of items) {
          if (!row || !row.id) continue;
          const pid = String(row.id);
          const ex = {
            x: typeof row.x === "string" ? row.x.trim() : "",
            y: typeof row.y === "string" ? row.y.trim() : "",
            z: typeof row.z === "string" ? row.z.trim() : "",
            missing: Array.isArray(row.missing) ? row.missing.map(String) : [],
          };
          if (ex.missing.length > 0) missingCount += 1;
          extractedXyzByPromptId.set(pid, ex);
          const existingDraft = xyzDraftByPromptId.get(pid);
          xyzDraftByPromptId.set(pid, {
            x: existingDraft && existingDraft.x.trim() ? existingDraft.x : ex.x,
            y: existingDraft && existingDraft.y.trim() ? existingDraft.y : ex.y,
            z: existingDraft && existingDraft.z.trim() ? existingDraft.z : ex.z,
          });
        }
        for (const syncXyz of cardXyzSyncCallbacks) {
          syncXyz();
        }
        setBatchStatus(
          missingCount > 0
            ? `Analyzed ${items.length} bullets · ${missingCount} need missing details`
            : `Analyzed ${items.length} bullets`,
          "done"
        );
      } catch (err) {
        if (err && err.name === "AbortError") {
          setBatchStatus("Analysis cancelled.", "");
        } else {
          setBatchStatus("Bullet analysis failed — try again.", "error");
        }
      } finally {
        finishBatchOp();
      }
    });

    enhanceBtn.addEventListener("click", async () => {
      if (batchInFlight || typeof fetch !== "function") return;
      const items = getBatchReadyRewriteItems().slice(0, 32);
      if (items.length === 0) return;

      batchInFlight = true;
      analyzeBtn.disabled = true;
      enhanceBtn.disabled = true;
      batchCancelBtn.hidden = false;
      batchTimerId = startElapsedTimer(batchTimerEl);
      setBatchStatus(
        `Enhancing ${pluralize(items.length, "ready bullet")}...`,
        "running"
      );

      batchController = typeof AbortController === "function" ? new AbortController() : null;
      if (batchController) activeControllers.add(batchController);

      try {
        const fetchOpts = {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items }),
        };
        if (batchController) fetchOpts.signal = batchController.signal;

        const resp = await fetch("/api/v1/studio/xyz/rewrite", fetchOpts);
        if (!resp.ok) {
          setBatchStatus("Could not enhance bullets right now.", "error");
          return;
        }
        const data = await resp.json().catch(() => null);
        const outItems = data && Array.isArray(data.items) ? data.items : [];
        let appliedCount = 0;
        const appliedIds = new Set();
        for (const row of outItems) {
          if (!row || !row.id || row.verified === false) continue;
          const pid = String(row.id);
          const bullet = typeof row.bullet === "string" ? row.bullet.trim() : "";
          if (!bullet || INLINE_PLACEHOLDER_RE.test(bullet)) continue;
          const saved = setSharedMetricEdit(checkData, pid, bullet, localMetricFallback);
          if (saved) {
            appliedCount += 1;
            appliedIds.add(pid);
            if (window.AtsFixStudio && typeof window.AtsFixStudio.skipMetricPrompt === "function") {
              window.AtsFixStudio.skipMetricPrompt(checkData, pid, false);
            }
          }
        }
        if (activeInlineEditor && activeInlineEditor.promptId && appliedIds.has(activeInlineEditor.promptId)) {
          activeInlineEditor.close();
        }
        for (const syncFn of cardSyncCallbacks) {
          syncFn();
        }
        for (const syncXyz of cardXyzSyncCallbacks) {
          syncXyz();
        }
        setBatchStatus(
          appliedCount > 0
            ? `Enhanced & applied ${pluralize(appliedCount, "bullet")}`
            : "No verified enhancements returned.",
          appliedCount > 0 ? "done" : "error"
        );
      } catch (err) {
        if (err && err.name === "AbortError") {
          setBatchStatus("Enhancement cancelled.", "");
        } else {
          setBatchStatus("Bullet enhancement failed — try again.", "error");
        }
      } finally {
        finishBatchOp();
      }
    });
  }

  const clearDirtyWarnings = () => {
    for (const banner of rail.querySelectorAll(".ats-inline-dirty-warn")) {
      banner.hidden = true;
    }
  };

  const buildLocText = (item) => {
    const locParts = [];
    if (item.pageNo !== undefined && item.pageNo !== null && item.pageNo !== "") {
      locParts.push(`Page ${item.pageNo}`);
    }
    if (item.lineNo !== undefined && item.lineNo !== null && item.lineNo !== "") {
      locParts.push(`Line ${item.lineNo}`);
    }
    if (item.section) locParts.push(item.section);
    return locParts.join(" · ");
  };

  const optInSkillsList = Array.isArray(checkData?.cv_ast?.opt_in_skills)
    ? checkData.cv_ast.opt_in_skills.map((s) => String(s || "").trim()).filter(Boolean)
    : [];

  const isMissingKeywordsInsertItem = (item) => {
    if (item.severity !== "insert" || optInSkillsList.length === 0) return false;
    if (item.category === "missing_placement") return true;
    return /missing\s+(?:jd\s+)?(?:keyword|skill)/i.test(String(item.title || ""));
  };

  for (const item of railItems) {
    const isEditCard = item.kind === "edit";
    if (!isEditCard && isMissingKeywordsInsertItem(item)) {
      const insertArticle = el("article", "ats-cvp-note ats-cvp-note--insert");
      insertArticle.dataset.itemId = item.id;
      insertArticle.dataset.severity = item.severity;
      insertArticle.dataset.lineNo = String(item.lineNo ?? "");

      const navBtn = el("button", "ats-cvp-note-nav");
      navBtn.type = "button";
      const noteHead = el("span", "ats-cvp-note-head");
      if (item.pinNum) {
        noteHead.appendChild(el("span", "ats-cvp-pin-num", String(item.pinNum)));
      }
      const insertBadge = el(
        "span",
        "ats-cvp-note-badge ats-cvp-note-badge--insert",
        item.badgeText || "Insert"
      );
      noteHead.appendChild(insertBadge);
      const locText = buildLocText(item);
      if (locText) {
        noteHead.appendChild(el("span", "ats-cvp-note-loc", locText));
      }
      navBtn.appendChild(noteHead);
      if (item.title) {
        navBtn.appendChild(el("span", "ats-cvp-note-title", item.title));
      }
      if (item.suggestion) {
        navBtn.appendChild(el("span", "ats-cvp-note-body", item.suggestion));
      }
      navBtn.addEventListener("click", () => {
        activateItem(item.id, { scrollPaper: true, scrollRail: false });
      });
      insertArticle.appendChild(navBtn);

      const cardActions = el("div", "ats-inline-card-actions");
      const addSkillsToggle = el(
        "button",
        "ats-inline-action-btn ats-inline-action-btn--edit",
        "Add Skills →"
      );
      addSkillsToggle.type = "button";
      addSkillsToggle.setAttribute("aria-expanded", "false");
      cardActions.appendChild(addSkillsToggle);

      const insertBuildShortcut = el(
        "button",
        "ats-inline-action-btn ats-inline-build-btn",
        "Review & build PDF"
      );
      insertBuildShortcut.type = "button";
      insertBuildShortcut.hidden = true;
      insertBuildShortcut.addEventListener("click", () => {
        if (window.AtsFixStudio && typeof window.AtsFixStudio.open === "function") {
          window.AtsFixStudio.open(checkData);
        }
      });
      cardActions.appendChild(insertBuildShortcut);

      const appliedSkillsBox = el("div", "ats-inline-applied-preview");
      appliedSkillsBox.hidden = true;
      const appliedSkillsLabel = el("span", "ats-inline-applied-label", "APPLIED SKILLS");
      const appliedSkillsText = el("span", "ats-inline-applied-text", "");
      appliedSkillsBox.appendChild(appliedSkillsLabel);
      appliedSkillsBox.appendChild(appliedSkillsText);
      insertArticle.appendChild(appliedSkillsBox);
      insertArticle.appendChild(cardActions);

      const insertPanel = el("div", "ats-inline-insert-panel");
      insertPanel.hidden = true;
      insertArticle.appendChild(insertPanel);

      const existingGroups = Array.isArray(checkData?.cv_ast?.ast?.skill_groups)
        ? checkData.cv_ast.ast.skill_groups
        : Array.isArray(checkData?.cv_ast?.skill_groups)
          ? checkData.cv_ast.skill_groups
          : [];
      const existingGroupNames = existingGroups
        .map((g) => String(g?.category || "").trim())
        .filter(Boolean);
      const existingGroupSet = new Set(existingGroupNames.map((n) => n.toLowerCase()));

      const selectedSkills = new Set();
      const draftPlacements = new Map();
      let isApplied = false;
      let placeInFlight = false;
      let placeController = null;
      let placeTimerId = null;

      const chipsWrap = el("div", "ats-inline-insert-chips");
      const placeActions = el("div", "ats-inline-insert-actions");
      const placeAiBtn = el("button", "ats-batch-xyz-btn", "Place in Right Categories (AI)");
      placeAiBtn.type = "button";
      placeAiBtn.disabled = true;
      const placeCancelBtn = el(
        "button",
        "ats-batch-xyz-btn ats-batch-xyz-btn--cancel",
        "Cancel"
      );
      placeCancelBtn.type = "button";
      placeCancelBtn.hidden = true;
      const placeTimerEl = el("span", "ats-batch-xyz-timer", "0.0s");
      placeTimerEl.hidden = true;
      const placeStatusEl = el("span", "ats-batch-xyz-status");
      placeStatusEl.setAttribute("aria-live", "polite");
      placeStatusEl.hidden = true;
      placeActions.appendChild(placeAiBtn);
      placeActions.appendChild(placeCancelBtn);
      placeActions.appendChild(placeTimerEl);
      placeActions.appendChild(placeStatusEl);

      const previewList = el("div", "ats-inline-insert-preview-list");
      previewList.hidden = true;

      const applyRow = el("div", "ats-inline-insert-actions");
      const applyCategoriesBtn = el(
        "button",
        "ats-inline-insert-apply-btn",
        "Apply categories"
      );
      applyCategoriesBtn.type = "button";
      applyCategoriesBtn.hidden = true;
      applyCategoriesBtn.disabled = true;
      applyRow.appendChild(applyCategoriesBtn);

      const setPlaceStatus = (text, variant) => {
        placeStatusEl.className =
          "ats-batch-xyz-status" + (variant ? ` ats-batch-xyz-status--${variant}` : "");
        placeStatusEl.textContent = text || "";
        placeStatusEl.hidden = !text;
      };

      const syncInsertCardBadge = () => {
        let appliedCount = 0;
        if (
          window.AtsFixStudio &&
          typeof window.AtsFixStudio.getAppliedSkillPlacements === "function"
        ) {
          const applied = window.AtsFixStudio.getAppliedSkillPlacements(checkData);
          appliedCount = Array.isArray(applied) ? applied.length : 0;
        }
        const showApplied = isApplied || appliedCount > 0;
        insertBadge.classList.remove(
          "ats-cvp-note-badge--insert",
          "ats-inline-status--edited"
        );
        if (showApplied) {
          insertBadge.textContent = "Applied";
          insertBadge.classList.add("ats-inline-status--edited");
          insertArticle.classList.add("is-edited");
        } else {
          insertBadge.textContent = item.badgeText || "Insert";
          insertBadge.classList.add("ats-cvp-note-badge--insert");
          insertArticle.classList.remove("is-edited");
        }
      };
      cardSyncCallbacks.push(syncInsertCardBadge);

      const renderPlacementPreview = () => {
        clearNode(previewList);
        const activeList = [];
        for (const sk of selectedSkills) {
          const p = draftPlacements.get(sk);
          if (p) activeList.push(p);
        }
        if (activeList.length === 0) {
          previewList.hidden = true;
          applyCategoriesBtn.hidden = true;
          applyCategoriesBtn.disabled = true;
          return;
        }
        previewList.hidden = false;
        applyCategoriesBtn.hidden = false;
        applyCategoriesBtn.disabled = false;

        for (const placement of activeList) {
          const row = el("div", "ats-inline-insert-preview-row");
          row.appendChild(
            el("span", "ats-inline-insert-preview-skill", `${placement.skill} →`)
          );

          const catWrap = el("span", "ats-inline-insert-preview-cat");
          const sel = el("select", "ats-inline-select");
          sel.setAttribute("aria-label", `Category for ${placement.skill}`);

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
            optCategories.push({
              name: "Additional Skills",
              isNew: !existingGroupSet.has("additional skills"),
            });
          }
          for (const optCat of optCategories) {
            const opt = el("option", null, optCat.name);
            opt.value = optCat.name;
            if (optCat.name.toLowerCase() === placement.category.toLowerCase()) {
              opt.selected = true;
            }
            sel.appendChild(opt);
          }
          const customOpt = el("option", null, "Custom category...");
          customOpt.value = "__custom__";
          sel.appendChild(customOpt);

          const customInput = el("input", "ats-inline-xyz-input");
          customInput.type = "text";
          customInput.maxLength = 32;
          customInput.placeholder = "New category name";
          customInput.setAttribute("aria-label", `Custom category for ${placement.skill}`);
          customInput.hidden = true;

          const newBadge = el("span", "ats-inline-insert-new-badge", "New");
          newBadge.hidden = !placement.is_new_category;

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
            draftPlacements.set(placement.skill, placement);
            newBadge.hidden = !isNew;
          });

          customInput.addEventListener("input", () => {
            const typed = customInput.value.trim();
            if (!typed) return;
            const isNew = !existingGroupSet.has(typed.toLowerCase());
            placement.category = typed;
            placement.is_new_category = isNew;
            draftPlacements.set(placement.skill, placement);
            newBadge.hidden = !isNew;
          });

          catWrap.appendChild(sel);
          catWrap.appendChild(customInput);
          catWrap.appendChild(newBadge);
          row.appendChild(catWrap);
          previewList.appendChild(row);
        }
      };

      for (const skill of optInSkillsList) {
        const chipLabel = el("label", "ats-inline-insert-chip");
        const cb = el("input");
        cb.type = "checkbox";
        cb.checked = false;
        cb.value = skill;
        cb.addEventListener("change", () => {
          if (cb.checked) {
            selectedSkills.add(skill);
            chipLabel.classList.add("is-selected");
          } else {
            selectedSkills.delete(skill);
            draftPlacements.delete(skill);
            chipLabel.classList.remove("is-selected");
          }
          placeAiBtn.disabled = placeInFlight || selectedSkills.size === 0;
          renderPlacementPreview();
        });
        chipLabel.appendChild(cb);
        chipLabel.appendChild(document.createTextNode(skill));
        chipsWrap.appendChild(chipLabel);
      }

      const finishPlaceOp = () => {
        stopTimer(placeTimerId);
        placeTimerId = null;
        if (placeController) {
          activeControllers.delete(placeController);
          placeController = null;
        }
        placeInFlight = false;
        placeCancelBtn.hidden = true;
        placeTimerEl.hidden = true;
        placeAiBtn.disabled = selectedSkills.size === 0;
      };

      placeCancelBtn.addEventListener("click", () => {
        if (placeController) placeController.abort();
      });

      placeAiBtn.addEventListener("click", async () => {
        const chosenSkills = Array.from(selectedSkills);
        if (placeInFlight || chosenSkills.length === 0) return;

        const applyFallbackPlacements = () => {
          const fallbackCat = existingGroupNames[0] || "Additional Skills";
          const isNew = !existingGroupSet.has(fallbackCat.toLowerCase());
          for (const sk of chosenSkills) {
            if (!draftPlacements.has(sk)) {
              draftPlacements.set(sk, {
                skill: sk,
                category: fallbackCat,
                is_new_category: isNew,
              });
            }
          }
          renderPlacementPreview();
        };

        if (typeof fetch !== "function") {
          applyFallbackPlacements();
          setPlaceStatus("Placed locally — review and apply.", "done");
          return;
        }

        placeInFlight = true;
        placeAiBtn.disabled = true;
        placeCancelBtn.hidden = false;
        placeTimerId = startElapsedTimer(placeTimerEl);
        setPlaceStatus("Placing skills in right categories...", "running");

        placeController = typeof AbortController === "function" ? new AbortController() : null;
        if (placeController) activeControllers.add(placeController);

        try {
          const fetchOpts = {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              skills: chosenSkills,
              existing_groups: existingGroups,
            }),
          };
          if (placeController) fetchOpts.signal = placeController.signal;

          const resp = await fetch("/api/v1/studio/skills/place", fetchOpts);
          if (!resp.ok) {
            applyFallbackPlacements();
            setPlaceStatus("Placed with default categories — review below.", "done");
            return;
          }
          const data = await resp.json().catch(() => null);
          const placements = data && Array.isArray(data.placements) ? data.placements : [];
          if (placements.length === 0) {
            applyFallbackPlacements();
            setPlaceStatus("Placed with default categories — review below.", "done");
            return;
          }
          for (const p of placements) {
            if (!p || typeof p.skill !== "string" || typeof p.category !== "string") continue;
            const sk = p.skill.trim();
            const cat = p.category.trim();
            if (!sk || !cat) continue;
            draftPlacements.set(sk, {
              skill: sk,
              category: cat,
              is_new_category: Boolean(p.is_new_category),
            });
          }
          renderPlacementPreview();
          setPlaceStatus(
            data && data.source === "freeai"
              ? "Categorized with AI — review and apply."
              : "Categorized — review and apply.",
            "done"
          );
        } catch (err) {
          if (err && err.name === "AbortError") {
            setPlaceStatus("Skill placement cancelled.", "");
          } else {
            applyFallbackPlacements();
            setPlaceStatus("Placed locally — review and apply.", "done");
          }
        } finally {
          finishPlaceOp();
        }
      });

      const renderAppliedSkillsSummary = (placements) => {
        if (!Array.isArray(placements) || placements.length === 0) {
          appliedSkillsBox.hidden = true;
          insertBuildShortcut.hidden = true;
          addSkillsToggle.textContent = "Add Skills →";
          return;
        }
        const byCat = new Map();
        for (const p of placements) {
          const cat = String(p?.category || "Additional Skills").trim();
          const sk = String(p?.skill || "").trim();
          if (!sk) continue;
          if (!byCat.has(cat)) byCat.set(cat, []);
          byCat.get(cat).push(sk);
        }
        const summaryParts = [];
        for (const [cat, skillsList] of byCat.entries()) {
          summaryParts.push(`${cat}: ${skillsList.join(", ")}`);
        }
        appliedSkillsText.textContent = summaryParts.join(" · ");
        appliedSkillsBox.hidden = false;
        insertBuildShortcut.hidden = false;
        addSkillsToggle.textContent = "Edit skills";
      };

      applyCategoriesBtn.addEventListener("click", () => {
        const placementsToApply = [];
        for (const sk of selectedSkills) {
          const p = draftPlacements.get(sk);
          if (p && p.category && p.category.trim()) {
            placementsToApply.push({
              skill: p.skill,
              category: p.category.trim(),
              is_new_category: Boolean(p.is_new_category),
            });
          }
        }
        if (placementsToApply.length === 0) return;
        let appliedOk = false;
        if (
          window.AtsFixStudio &&
          typeof window.AtsFixStudio.applySkillPlacements === "function"
        ) {
          const appliedCount = window.AtsFixStudio.applySkillPlacements(
            checkData,
            placementsToApply
          );
          if (appliedCount > 0) {
            isApplied = true;
            appliedOk = true;
            setPlaceStatus(
              `Applied ${pluralize(appliedCount, "skill")} to CV categories.`,
              "done"
            );
            syncInsertCardBadge();
          }
        } else {
          isApplied = true;
          appliedOk = true;
          setPlaceStatus(
            `Applied ${pluralize(placementsToApply.length, "skill")}.`,
            "done"
          );
          syncInsertCardBadge();
        }
        if (appliedOk) {
          renderAppliedSkillsSummary(placementsToApply);
          insertPanel.hidden = true;
          addSkillsToggle.setAttribute("aria-expanded", "false");
          insertBuildShortcut.focus();
        }
      });

      insertPanel.appendChild(chipsWrap);
      insertPanel.appendChild(placeActions);
      insertPanel.appendChild(previewList);
      insertPanel.appendChild(applyRow);

      addSkillsToggle.addEventListener("click", () => {
        const nextOpen = insertPanel.hidden;
        insertPanel.hidden = !nextOpen;
        addSkillsToggle.setAttribute("aria-expanded", nextOpen ? "true" : "false");
        if (nextOpen) {
          activateItem(item.id, { scrollPaper: true, scrollRail: false });
        }
      });

      syncInsertCardBadge();
      rail.appendChild(insertArticle);
      noteElByItemId.set(item.id, insertArticle);
      noteEls.push(insertArticle);
      continue;
    }
    if (!isEditCard) {
      const noteBtn = el("button", `ats-cvp-note ats-cvp-note--${item.badgeTone}`);
      noteBtn.type = "button";
      noteBtn.dataset.itemId = item.id;
      noteBtn.dataset.severity = item.severity;
      noteBtn.dataset.lineNo = String(item.lineNo ?? "");

      const noteHead = el("span", "ats-cvp-note-head");
      if (item.pinNum) {
        noteHead.appendChild(el("span", "ats-cvp-pin-num", String(item.pinNum)));
      }
      noteHead.appendChild(
        el("span", `ats-cvp-note-badge ats-cvp-note-badge--${item.badgeTone}`, item.badgeText)
      );
      const locText = buildLocText(item);
      if (locText) {
        noteHead.appendChild(el("span", "ats-cvp-note-loc", locText));
      }
      noteBtn.appendChild(noteHead);

      if (item.title) {
        noteBtn.appendChild(el("span", "ats-cvp-note-title", item.title));
      }
      if (item.suggestion) {
        noteBtn.appendChild(el("span", "ats-cvp-note-body", item.suggestion));
      }

      noteBtn.addEventListener("click", () => {
        activateItem(item.id, { scrollPaper: true, scrollRail: false });
      });

      rail.appendChild(noteBtn);
      noteElByItemId.set(item.id, noteBtn);
      noteEls.push(noteBtn);
      continue;
    }

    // Semantic <article> card with inline editor & XYZ Q&A for edit overlays
    const article = el("article", "ats-cvp-note ats-cvp-note--edit");
    article.dataset.itemId = item.id;
    article.dataset.severity = item.severity;
    article.dataset.lineNo = String(item.lineNo ?? "");

    const candidateIds = Array.isArray(item.metricPromptCandidates)
      ? item.metricPromptCandidates.filter(Boolean)
      : [];
    let selectedPromptId = item.metricPromptId || null;
    const isAmbiguousCandidates = !item.metricPromptId && candidateIds.length > 0;
    const hasInlineBinding = Boolean(item.metricPromptId) || candidateIds.length > 0;
    let isSkipped = false;

    const resolveOriginalText = (pid) => {
      if (pid && metricPromptMap.has(pid)) {
        const mp = metricPromptMap.get(pid);
        if (mp && typeof mp.bullet_text === "string" && mp.bullet_text.trim()) {
          return mp.bullet_text;
        }
      }
      return item.originalText || item.title || "";
    };

    const getActivePromptKey = () => selectedPromptId || null;

    const getCurrentEditedText = () => {
      const key = getActivePromptKey();
      if (!key) return null;
      const stored = getSharedMetricEdit(checkData, key, localMetricFallback);
      if (typeof stored !== "string") return null;
      const trimmed = stored.trim();
      const orig = resolveOriginalText(key).trim();
      if (!trimmed || trimmed === orig) return null;
      return stored;
    };

    const navBtn = el("button", "ats-cvp-note-nav");
    navBtn.type = "button";
    const noteHead = el("span", "ats-cvp-note-head");
    if (item.pinNum) {
      noteHead.appendChild(el("span", "ats-cvp-pin-num", String(item.pinNum)));
    }
    const statusPill = el(
      "span",
      "ats-cvp-note-badge ats-cvp-note-badge--edit ats-inline-status ats-inline-status--needed",
      "Edit Needed"
    );
    noteHead.appendChild(statusPill);
    const locText = buildLocText(item);
    if (locText) {
      noteHead.appendChild(el("span", "ats-cvp-note-loc", locText));
    }
    navBtn.appendChild(noteHead);

    if (item.title) {
      navBtn.appendChild(el("span", "ats-cvp-note-title", item.title));
    }
    if (item.suggestion) {
      navBtn.appendChild(el("span", "ats-cvp-note-body", item.suggestion));
    }
    navBtn.addEventListener("click", () => {
      activateItem(item.id, { scrollPaper: true, scrollRail: false });
    });
    article.appendChild(navBtn);

    const missingBadge = el("span", "ats-inline-missing-badge");
    missingBadge.hidden = true;
    article.appendChild(missingBadge);

    // Applied replacement preview block
    const appliedPreview = el("div", "ats-inline-applied-preview");
    appliedPreview.hidden = true;
    appliedPreview.appendChild(el("span", "ats-inline-applied-label", "Applied replacement"));
    const appliedTextEl = el("p", "ats-inline-applied-text");
    appliedPreview.appendChild(appliedTextEl);
    article.appendChild(appliedPreview);

    // Dirty-draft warning banner (shown if another card has unsaved changes)
    const dirtyWarn = el(
      "div",
      "ats-inline-dirty-warn",
      "Apply or discard your current draft first."
    );
    dirtyWarn.setAttribute("role", "alert");
    dirtyWarn.hidden = true;
    article.appendChild(dirtyWarn);

    // Action strip: Edit (or Edit in Fix Studio fallback), Undo, Skip + Review & build PDF shortcut
    const actions = el("div", "ats-inline-card-actions");
    let editBtn = null;
    if (hasInlineBinding) {
      editBtn = el("button", "ats-inline-action-btn ats-inline-action-btn--edit", "Edit");
      editBtn.type = "button";
      editBtn.setAttribute("aria-expanded", "false");
      actions.appendChild(editBtn);
    } else if (checkData && checkData.cv_ast) {
      const fallbackStudioBtn = el(
        "button",
        "ats-inline-action-btn ats-inline-action-btn--edit ats-inline-action-btn--studio-fallback",
        "Edit in Fix Studio"
      );
      fallbackStudioBtn.type = "button";
      fallbackStudioBtn.addEventListener("click", () => {
        if (!guardBeforeStudioOpen(dirtyWarn)) return;
        if (window.AtsFixStudio && typeof window.AtsFixStudio.open === "function") {
          window.AtsFixStudio.open(checkData);
        }
      });
      actions.appendChild(fallbackStudioBtn);
    }
    const undoBtn = el("button", "ats-inline-action-btn ats-inline-action-btn--undo", "Undo");
    undoBtn.type = "button";
    undoBtn.hidden = true;
    const skipBtn = el("button", "ats-inline-action-btn ats-inline-action-btn--skip", "Skip");
    skipBtn.type = "button";
    const buildShortcutBtn = el(
      "button",
      "ats-inline-build-btn",
      "Review & build PDF"
    );
    buildShortcutBtn.type = "button";
    buildShortcutBtn.hidden = true;
    buildShortcutBtn.addEventListener("click", () => {
      if (!guardBeforeStudioOpen(dirtyWarn)) return;
      if (window.AtsFixStudio && typeof window.AtsFixStudio.open === "function") {
        window.AtsFixStudio.open(checkData);
      }
    });

    actions.appendChild(undoBtn);
    actions.appendChild(skipBtn);
    actions.appendChild(buildShortcutBtn);
    article.appendChild(actions);

    const editorHost = el("div", "ats-inline-editor-host");
    editorHost.hidden = true;
    article.appendChild(editorHost);

    const syncCardStatus = () => {
      const key = getActivePromptKey();
      if (
        key &&
        window.AtsFixStudio &&
        typeof window.AtsFixStudio.isPromptSkipped === "function"
      ) {
        isSkipped = Boolean(window.AtsFixStudio.isPromptSkipped(checkData, key));
      }
      const editedText = getCurrentEditedText();
      statusPill.classList.remove(
        "ats-cvp-note-badge--edit",
        "ats-inline-status--needed",
        "ats-inline-status--edited",
        "ats-inline-status--skipped"
      );
      article.classList.remove("is-edited", "is-skipped");

      if (editedText) {
        statusPill.textContent = "Edited";
        statusPill.classList.add("ats-inline-status--edited");
        article.classList.add("is-edited");
        appliedTextEl.textContent = editedText;
        appliedPreview.hidden = false;
        undoBtn.hidden = false;
        skipBtn.hidden = true;
        buildShortcutBtn.hidden = !(checkData && checkData.cv_ast);
        if (editBtn) editBtn.textContent = "Edit";
        isSkipped = false;
      } else if (isSkipped) {
        statusPill.textContent = "Skipped";
        statusPill.classList.add("ats-inline-status--skipped");
        article.classList.add("is-skipped");
        appliedPreview.hidden = true;
        undoBtn.hidden = true;
        skipBtn.hidden = false;
        buildShortcutBtn.hidden = true;
        skipBtn.textContent = "Unskip";
      } else {
        statusPill.textContent = "Edit Needed";
        statusPill.classList.add("ats-cvp-note-badge--edit", "ats-inline-status--needed");
        appliedPreview.hidden = true;
        undoBtn.hidden = true;
        skipBtn.hidden = false;
        buildShortcutBtn.hidden = true;
        skipBtn.textContent = "Skip";
      }
    };
    cardSyncCallbacks.push(syncCardStatus);

    let openEditorXyzInputs = null;
    let openEditorTargetKey = () => getActivePromptKey();

    const syncCardXyzMeta = () => {
      const key = getActivePromptKey();
      const editedText = getCurrentEditedText();
      const remaining = key && !editedText ? getRemainingMissingFields(key) : [];
      if (remaining.length > 0) {
        missingBadge.textContent = formatMissingBadgeText(remaining);
        missingBadge.hidden = false;
      } else {
        missingBadge.textContent = "";
        missingBadge.hidden = true;
      }
      if (openEditorXyzInputs) {
        const activeKey = openEditorTargetKey();
        const draft = activeKey ? xyzDraftByPromptId.get(activeKey) : null;
        if (draft) {
          for (const fk of ["x", "y", "z"]) {
            if (openEditorXyzInputs[fk] && !openEditorXyzInputs[fk].value.trim() && draft[fk]) {
              openEditorXyzInputs[fk].value = draft[fk];
            }
          }
        }
      }
    };
    cardXyzSyncCallbacks.push(syncCardXyzMeta);
    cardSyncCallbacks.push(syncCardXyzMeta);

    const closeThisEditor = ({ restoreFocus = false } = {}) => {
      openEditorXyzInputs = null;
      clearNode(editorHost);
      editorHost.hidden = true;
      article.classList.remove("is-editing");
      if (editBtn) editBtn.setAttribute("aria-expanded", "false");
      clearDirtyWarnings();
      if (activeInlineEditor && activeInlineEditor.itemId === item.id) {
        activeInlineEditor = null;
      }
      if (restoreFocus && editBtn && typeof editBtn.focus === "function") {
        editBtn.focus();
      }
    };

    const openThisEditor = () => {
      if (!hasInlineBinding) return;
      if (activeInlineEditor && activeInlineEditor.itemId === item.id) {
        const existingTa = editorHost.querySelector(".ats-inline-textarea");
        if (existingTa && typeof existingTa.focus === "function") existingTa.focus();
        return;
      }
      if (activeInlineEditor) {
        if (activeInlineEditor.isDirty()) {
          dirtyWarn.hidden = false;
          activeInlineEditor.showDirtyWarning();
          return;
        }
        activeInlineEditor.close();
      }

      clearDirtyWarnings();
      clearNode(editorHost);
      editorHost.hidden = false;
      article.classList.add("is-editing");
      if (editBtn) editBtn.setAttribute("aria-expanded", "true");
      activateItem(item.id, { scrollPaper: true, scrollRail: false });

      const editorPanel = el("div", "ats-inline-editor");
      const initialDraftTargetId = selectedPromptId;
      let draftTargetId = selectedPromptId;

      // Candidate chooser when backend reports multiple ambiguous metric_prompt_candidates
      let candidateSelect = null;
      if (isAmbiguousCandidates) {
        const selectWrap = el("div", "ats-inline-field");
        const selectId = `ats-inline-cand-${item.id}`;
        const selectLbl = el(
          "label",
          "ats-inline-field-label",
          "Choose the exact bullet to edit"
        );
        selectLbl.setAttribute("for", selectId);
        candidateSelect = el("select", "ats-inline-select");
        candidateSelect.id = selectId;
        const blankOpt = el("option", null, "Select a bullet...");
        blankOpt.value = "";
        candidateSelect.appendChild(blankOpt);
        for (const cid of candidateIds) {
          const mp = metricPromptMap.get(cid);
          const labelText = formatCandidateOptionLabel(cid, mp, checkData);
          const opt = el("option", null, labelText);
          opt.value = cid;
          if (draftTargetId === cid) opt.selected = true;
          candidateSelect.appendChild(opt);
        }
        selectWrap.appendChild(selectLbl);
        selectWrap.appendChild(candidateSelect);
        editorPanel.appendChild(selectWrap);
      }

      // Main bullet textarea
      const taWrap = el("div", "ats-inline-field");
      const taId = `ats-inline-ta-${item.id}`;
      const taLbl = el("label", "ats-inline-field-label", "Replacement bullet");
      taLbl.setAttribute("for", taId);
      const textarea = el("textarea", "ats-inline-textarea");
      textarea.id = taId;
      textarea.rows = 3;

      const loadInitialValueForKey = (key) => {
        if (!key) return "";
        const existing = getSharedMetricEdit(checkData, key, localMetricFallback);
        if (typeof existing === "string" && existing.trim()) return existing;
        return resolveOriginalText(key);
      };

      const initialDraftValue = loadInitialValueForKey(initialDraftTargetId);
      let currentCandidateBaseValue = initialDraftValue;
      textarea.value = initialDraftValue;

      const placeholderWarn = el(
        "p",
        "ats-inline-placeholder-warn",
        "Placeholder token detected (e.g. [XX%] or [TBD]). Replace it with a real metric or remove it."
      );
      placeholderWarn.setAttribute("role", "alert");
      placeholderWarn.hidden = true;

      taWrap.appendChild(taLbl);
      taWrap.appendChild(textarea);
      taWrap.appendChild(placeholderWarn);
      editorPanel.appendChild(taWrap);

      // Guide me (XYZ) toggle & 3-input Q&A box
      const xyzToggleBtn = el("button", "ats-inline-xyz-toggle", "Guide me (XYZ)");
      xyzToggleBtn.type = "button";
      xyzToggleBtn.setAttribute("aria-expanded", "false");
      editorPanel.appendChild(xyzToggleBtn);

      const xyzBox = el("div", "ats-inline-xyz-box");
      xyzBox.hidden = true;

      const xyzFields = [
        {
          key: "x",
          label: "What did you achieve? (X)",
          placeholder: "e.g. Reduced checkout drop-off",
        },
        {
          key: "y",
          label: "What measured result can you cite? (Y — e.g. by 18%, 500 sessions)",
          placeholder: "e.g. by 18% across 500 weekly sessions",
        },
        {
          key: "z",
          label: "How did you do it? (Z — tool or method)",
          placeholder: "e.g. streamlining form validation in React",
        },
      ];
      const xyzInputs = {};
      const xyzErrors = {};
      const clearXyzFieldError = (key) => {
        if (xyzErrors[key]) {
          xyzErrors[key].textContent = "";
          xyzErrors[key].hidden = true;
        }
        if (xyzInputs[key]) {
          xyzInputs[key].classList.remove("is-invalid");
        }
      };
      const clearAllXyzErrors = () => {
        clearXyzFieldError("x");
        clearXyzFieldError("y");
        clearXyzFieldError("z");
      };
      const setXyzFieldError = (key, message) => {
        const targetKey = xyzErrors[key] ? key : "x";
        xyzErrors[targetKey].textContent = message;
        xyzErrors[targetKey].hidden = false;
        xyzInputs[targetKey].classList.add("is-invalid");
      };

      for (const f of xyzFields) {
        const row = el("div", "ats-inline-xyz-row");
        const inputId = `ats-inline-xyz-${item.id}-${f.key}`;
        const lbl = el("label", "ats-inline-field-label", f.label);
        lbl.setAttribute("for", inputId);
        const inp = el("input", "ats-inline-xyz-input");
        inp.type = "text";
        inp.id = inputId;
        inp.placeholder = f.placeholder;
        const errEl = el("p", "ats-inline-xyz-error");
        errEl.setAttribute("role", "alert");
        errEl.hidden = true;
        inp.addEventListener("input", () => {
          clearDirtyWarnings();
          clearXyzFieldError(f.key);
          if (draftTargetId) {
            const prev = xyzDraftByPromptId.get(draftTargetId) || { x: "", y: "", z: "" };
            xyzDraftByPromptId.set(draftTargetId, {
              ...prev,
              [f.key]: inp.value,
            });
            syncCardXyzMeta();
            updateBatchReadyState();
          }
        });
        xyzInputs[f.key] = inp;
        xyzErrors[f.key] = errEl;
        row.appendChild(lbl);
        row.appendChild(inp);
        row.appendChild(errEl);
        xyzBox.appendChild(row);
      }

      const prefillXyzInputsForKey = (key) => {
        const stored = key ? xyzDraftByPromptId.get(key) || extractedXyzByPromptId.get(key) : null;
        xyzInputs.x.value = stored && typeof stored.x === "string" ? stored.x : "";
        xyzInputs.y.value = stored && typeof stored.y === "string" ? stored.y : "";
        xyzInputs.z.value = stored && typeof stored.z === "string" ? stored.z : "";
      };
      prefillXyzInputsForKey(draftTargetId);
      const initialXyzSnapshot = {
        x: xyzInputs.x.value,
        y: xyzInputs.y.value,
        z: xyzInputs.z.value,
      };
      openEditorXyzInputs = xyzInputs;
      openEditorTargetKey = () => draftTargetId;

      const xyzFooter = el("div", "ats-inline-xyz-footer");
      const formatXyzBtn = el("button", "ats-inline-xyz-format-btn", "Format XYZ Draft");
      formatXyzBtn.type = "button";
      const xyzStatusBadge = el("span", "ats-inline-xyz-badge");
      xyzStatusBadge.setAttribute("aria-live", "polite");
      xyzStatusBadge.hidden = true;
      xyzFooter.appendChild(formatXyzBtn);
      xyzFooter.appendChild(xyzStatusBadge);
      xyzBox.appendChild(xyzFooter);
      editorPanel.appendChild(xyzBox);

      xyzToggleBtn.addEventListener("click", () => {
        const nextOpen = xyzBox.hidden;
        xyzBox.hidden = !nextOpen;
        xyzToggleBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
        if (nextOpen && xyzInputs.x && typeof xyzInputs.x.focus === "function") {
          xyzInputs.x.focus();
        }
      });

      // Sticky action row: Apply Replacement + Cancel
      const editorActions = el("div", "ats-inline-editor-actions");
      const applyBtn = el("button", "ats-inline-apply-btn", "Apply Replacement");
      applyBtn.type = "button";
      const cancelBtn = el("button", "ats-inline-cancel-btn", "Cancel");
      cancelBtn.type = "button";
      editorActions.appendChild(applyBtn);
      editorActions.appendChild(cancelBtn);
      editorPanel.appendChild(editorActions);

      const hasXyzInput = () =>
        xyzInputs.x.value !== initialXyzSnapshot.x ||
        xyzInputs.y.value !== initialXyzSnapshot.y ||
        xyzInputs.z.value !== initialXyzSnapshot.z;

      const isDraftDirty = () =>
        textarea.value !== initialDraftValue ||
        draftTargetId !== initialDraftTargetId ||
        hasXyzInput();

      const validateDraft = () => {
        const val = textarea.value;
        const hasPlaceholder = INLINE_PLACEHOLDER_RE.test(val);
        placeholderWarn.hidden = !hasPlaceholder;
        textarea.classList.toggle("is-invalid", hasPlaceholder);
        const missingTarget = !draftTargetId;
        applyBtn.disabled = hasPlaceholder || missingTarget || val.trim().length === 0;
      };

      textarea.addEventListener("input", () => {
        clearDirtyWarnings();
        validateDraft();
      });

      if (candidateSelect) {
        candidateSelect.addEventListener("change", () => {
          if (textarea.value !== currentCandidateBaseValue || hasXyzInput()) {
            candidateSelect.value = draftTargetId || "";
            dirtyWarn.hidden = false;
            if (typeof dirtyWarn.scrollIntoView === "function") {
              dirtyWarn.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
            return;
          }
          draftTargetId = candidateSelect.value || null;
          currentCandidateBaseValue = loadInitialValueForKey(draftTargetId);
          textarea.value = currentCandidateBaseValue;
          prefillXyzInputsForKey(draftTargetId);
          initialXyzSnapshot.x = xyzInputs.x.value;
          initialXyzSnapshot.y = xyzInputs.y.value;
          initialXyzSnapshot.z = xyzInputs.z.value;
          clearDirtyWarnings();
          validateDraft();
        });
      }

      const setXyzStatusBadge = (text, variant) => {
        xyzStatusBadge.className = "ats-inline-xyz-badge" + (variant ? " ats-inline-xyz-badge--" + variant : "");
        xyzStatusBadge.textContent = text || "";
        xyzStatusBadge.hidden = !text;
      };

      let xyzRequestSeq = 0;
      formatXyzBtn.addEventListener("click", async () => {
        clearAllXyzErrors();
        setXyzStatusBadge("", "");
        const payload = {
          x: xyzInputs.x.value,
          y: xyzInputs.y.value,
          z: xyzInputs.z.value,
        };
        const studio = window.AtsFixStudio;
        let localDraft = "";

        if (studio && typeof studio.formatXyzBulletDetailed === "function") {
          const res = studio.formatXyzBulletDetailed(payload) || {};
          const formatted =
            typeof res.text === "string" ? res.text : typeof res.bullet === "string" ? res.bullet : "";
          if (!formatted) {
            let firstBad = null;
            const fieldErrs = res.fieldErrors || res.errors;
            if (fieldErrs && typeof fieldErrs === "object") {
              for (const fk of ["x", "y", "z"]) {
                if (fieldErrs[fk]) {
                  setXyzFieldError(fk, String(fieldErrs[fk]));
                  if (!firstBad) firstBad = fk;
                }
              }
            } else {
              const fk = res.field && xyzInputs[res.field] ? res.field : "x";
              setXyzFieldError(fk, String(res.error || "Complete the achievement field without placeholders."));
              firstBad = fk;
            }
            if (firstBad && xyzInputs[firstBad] && typeof xyzInputs[firstBad].focus === "function") {
              xyzInputs[firstBad].focus();
            }
            return;
          }
          localDraft = formatted;
        } else {
          let firstBad = null;
          for (const fk of ["x", "y", "z"]) {
            if (INLINE_PLACEHOLDER_RE.test(payload[fk])) {
              setXyzFieldError(fk, "Placeholder token detected. Enter a real value or remove it.");
              if (!firstBad) firstBad = fk;
            }
          }
          if (!payload.x.trim()) {
            setXyzFieldError("x", "Describe what you achieved (X) before formatting.");
            if (!firstBad) firstBad = "x";
          }
          if (firstBad) {
            if (xyzInputs[firstBad] && typeof xyzInputs[firstBad].focus === "function") {
              xyzInputs[firstBad].focus();
            }
            return;
          }

          if (studio && typeof studio.formatXyzBullet === "function") {
            const formatted = studio.formatXyzBullet(payload);
            if (!formatted) {
              setXyzFieldError("x", "Enter a concrete achievement without placeholder tokens.");
              if (typeof xyzInputs.x.focus === "function") xyzInputs.x.focus();
              return;
            }
            localDraft = formatted;
          } else {
            setXyzFieldError("x", "XYZ formatter is unavailable. Edit the replacement bullet directly.");
            return;
          }
        }

        textarea.value = localDraft;
        clearDirtyWarnings();
        validateDraft();

        if (!checkData || !checkData.freeai_enabled || typeof fetch !== "function") {
          setXyzStatusBadge("Formatted locally", "local");
          textarea.focus();
          return;
        }

        const seq = ++xyzRequestSeq;
        const sourceBullet =
          (draftTargetId ? resolveOriginalText(draftTargetId) : "") || currentCandidateBaseValue || localDraft;
        formatXyzBtn.disabled = true;
        formatXyzBtn.textContent = "Formatting with FreeAI...";
        setXyzStatusBadge("Formatting with FreeAI...", "pending");

        const controller = typeof AbortController === "function" ? new AbortController() : null;
        const timeoutId = controller ? setTimeout(() => controller.abort(), 12000) : null;

        try {
          const fetchOpts = {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              source_bullet: sourceBullet,
              x: payload.x,
              y: payload.y,
              z: payload.z,
            }),
          };
          if (controller) fetchOpts.signal = controller.signal;

          const resp = await fetch("/api/v1/studio/xyz", fetchOpts);
          if (seq !== xyzRequestSeq) return;
          if (resp.ok) {
            const data = await resp.json().catch(() => null);
            const aiBullet = data && typeof data.bullet === "string" ? data.bullet.trim() : "";
            if (aiBullet && !INLINE_PLACEHOLDER_RE.test(aiBullet)) {
              textarea.value = aiBullet;
              const isAi = data.source === "freeai";
              setXyzStatusBadge(
                isAi ? "Formatted with FreeAI (verified)" : "Formatted locally",
                isAi ? "freeai" : "local"
              );
            } else {
              textarea.value = localDraft;
              setXyzStatusBadge("Formatted locally", "local");
            }
          } else {
            textarea.value = localDraft;
            setXyzStatusBadge("Formatted locally", "local");
          }
        } catch (_err) {
          if (seq !== xyzRequestSeq) return;
          textarea.value = localDraft;
          setXyzStatusBadge("Formatted locally", "local");
        } finally {
          if (timeoutId) clearTimeout(timeoutId);
          if (seq === xyzRequestSeq) {
            formatXyzBtn.disabled = false;
            formatXyzBtn.textContent = "Format XYZ Draft";
            clearDirtyWarnings();
            validateDraft();
            textarea.focus();
          }
        }
      });

      applyBtn.addEventListener("click", () => {
        const key = draftTargetId;
        const val = textarea.value.trim();
        if (!key || !val || INLINE_PLACEHOLDER_RE.test(val)) {
          validateDraft();
          return;
        }
        const saved = setSharedMetricEdit(checkData, key, val, localMetricFallback);
        if (!saved) {
          placeholderWarn.textContent = "Unable to map this edit to a valid CV bullet target.";
          placeholderWarn.hidden = false;
          return;
        }
        selectedPromptId = key;
        isSkipped = false;
        if (window.AtsFixStudio && typeof window.AtsFixStudio.skipMetricPrompt === "function") {
          window.AtsFixStudio.skipMetricPrompt(checkData, key, false);
        }
        closeThisEditor({ restoreFocus: true });
        syncCardStatus();
      });

      cancelBtn.addEventListener("click", () => {
        closeThisEditor({ restoreFocus: true });
      });

      validateDraft();
      editorHost.appendChild(editorPanel);

      activeInlineEditor = {
        itemId: item.id,
        promptId: draftTargetId,
        isDirty: isDraftDirty,
        showDirtyWarning: () => {
          dirtyWarn.hidden = false;
          if (typeof dirtyWarn.scrollIntoView === "function") {
            dirtyWarn.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
        },
        close: () => closeThisEditor({ restoreFocus: false }),
      };

      if (typeof editorPanel.scrollIntoView === "function") {
        editorPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }

      if (candidateSelect && !draftTargetId) {
        candidateSelect.focus();
      } else {
        textarea.focus();
      }
    };

    if (editBtn) {
      editBtn.addEventListener("click", openThisEditor);
    }

    undoBtn.addEventListener("click", () => {
      if (activeInlineEditor && activeInlineEditor.isDirty()) {
        dirtyWarn.hidden = false;
        activeInlineEditor.showDirtyWarning();
        return;
      }
      const key = getActivePromptKey();
      if (key) {
        clearSharedMetricEdit(checkData, key, resolveOriginalText(key), localMetricFallback);
      }
      isSkipped = false;
      if (activeInlineEditor && activeInlineEditor.itemId === item.id) {
        closeThisEditor({ restoreFocus: false });
      }
      syncCardStatus();
    });

    skipBtn.addEventListener("click", () => {
      if (activeInlineEditor && activeInlineEditor.isDirty()) {
        dirtyWarn.hidden = false;
        activeInlineEditor.showDirtyWarning();
        return;
      }
      if (activeInlineEditor && activeInlineEditor.itemId === item.id) {
        closeThisEditor({ restoreFocus: false });
      }
      isSkipped = !isSkipped;
      const key = getActivePromptKey();
      if (key && window.AtsFixStudio && typeof window.AtsFixStudio.skipMetricPrompt === "function") {
        window.AtsFixStudio.skipMetricPrompt(checkData, key, isSkipped);
      }
      syncCardStatus();
    });

    syncCardStatus();
    syncCardXyzMeta();
    rail.appendChild(article);
    noteElByItemId.set(item.id, article);
    noteEls.push(article);
  }

  if (matchedCount > 0 && goodHighlights.length > 0) {
    const grouped = new Map();
    for (const hl of goodHighlights) {
      const rawLabel = (hl.title || hl.matchText || "")
        .replace(/^matched jd skill:\s*/i, "")
        .trim();
      const label = rawLabel || hl.matchText || "Skill";
      const key = label.toLowerCase();
      if (!grouped.has(key)) {
        grouped.set(key, { label, count: 0, firstId: hl.id, ids: [] });
      }
      const entry = grouped.get(key);
      entry.count += 1;
      entry.ids.push(hl.id);
    }

    const matchedCard = el("div", "ats-cvp-matched-summary ats-cvp-note-group ats-cvp-note--good");
    matchedCard.dataset.severity = "good";

    const mHead = el("div", "ats-cvp-note-head");
    mHead.appendChild(el("span", "ats-cvp-note-badge ats-cvp-note-badge--good", "Matched"));
    mHead.appendChild(
      el("span", "ats-cvp-note-loc", `Matched JD Skills (${grouped.size} unique)`)
    );
    matchedCard.appendChild(mHead);

    const chipList = el("div", "ats-cvp-matched-chips");
    for (const grp of grouped.values()) {
      const chipText = grp.count > 1 ? `${grp.label} ×${grp.count}` : grp.label;
      const chipBtn = el("button", "ats-cvp-matched-chip", chipText);
      chipBtn.type = "button";
      chipBtn.dataset.itemId = grp.firstId;
      chipBtn.addEventListener("click", () => {
        activateItem(grp.ids, { scrollPaper: true, scrollRail: false });
      });
      chipList.appendChild(chipBtn);
      for (const id of grp.ids) {
        noteElByItemId.set(id, chipBtn);
      }
    }
    matchedCard.appendChild(chipList);
    rail.appendChild(matchedCard);
    noteEls.push(matchedCard);
  }

  const emptyRailNote = el("p", "ats-empty-note", "No annotations match this filter.");
  emptyRailNote.hidden = noteEls.length > 0;
  rail.appendChild(emptyRailNote);

  const applyFilter = (mode) => {
    for (const btn of filterBtns) {
      const active = btn.dataset.filter === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }

    let visibleNotes = 0;
    if (batchXyzBar) {
      batchXyzBar.hidden = mode === "good";
    }
    for (const note of noteEls) {
      const sev = note.dataset.severity;
      const hide =
        (mode === "edit" && sev === "good") || (mode === "good" && sev !== "good");
      note.hidden = hide;
      if (!hide) visibleNotes += 1;
    }
    emptyRailNote.hidden = visibleNotes > 0;

    if (pdfView) {
      pdfView.applyFilter(mode);
    } else {
      for (const mark of markEls) {
        const isGood = mark.dataset.severity === "good";
        const mute = (mode === "edit" && isGood) || (mode === "good" && !isGood);
        mark.classList.toggle("ats-hl--muted", mute);
        if (mute) {
          mark.tabIndex = -1;
          mark.setAttribute("aria-disabled", "true");
        } else {
          mark.tabIndex = 0;
          mark.removeAttribute("aria-disabled");
        }
      }

      for (const pinNumEl of inlinePinNumEls) {
        pinNumEl.hidden = mode === "good";
      }

      for (const pin of insertPinEls) {
        pin.hidden = mode === "good";
      }
    }
  };

  for (const btn of filterBtns) {
    btn.addEventListener("click", () => {
      if (activeInlineEditor && activeInlineEditor.isDirty()) {
        activeInlineEditor.showDirtyWarning();
        return;
      }
      if (activeInlineEditor) {
        activeInlineEditor.close();
      }
      applyFilter(btn.dataset.filter);
    });
  }

  cleanupActivePreviewStudioListener();
  if (checkData && typeof document !== "undefined") {
    let wasConnected = false;
    const onStudioStateChange = (evt) => {
      if (card.isConnected) {
        wasConnected = true;
      } else if (wasConnected) {
        cleanupActivePreviewStudioListener();
        return;
      }
      if (!evt || !evt.detail || evt.detail.checkData !== checkData) return;
      for (const syncFn of cardSyncCallbacks) {
        syncFn();
      }
    };
    document.addEventListener("ats-studio-state-change", onStudioStateChange);
    activePreviewStudioCleanup = () => {
      document.removeEventListener("ats-studio-state-change", onStudioStateChange);
      for (const ctrl of activeControllers) {
        try {
          ctrl.abort();
        } catch (_err) {
          // ignore abort errors during teardown
        }
      }
      activeControllers.clear();
      for (const tid of activeTimers) {
        clearInterval(tid);
      }
      activeTimers.clear();
    };
  }

  return card;
}

export function renderFullResult(container, data) {
  cleanupActivePreviewStudioListener();
  clearNode(container);
  const mount = el("div", "container ats-results-mount");

  const topCard = el("section", "ats-card");
  const topHead = el("div", "ats-card-header");
  const titleBox = el("div");
  titleBox.appendChild(el("h2", "ats-card-title", "ATS Compatibility Report"));
  titleBox.appendChild(
    el(
      "p",
      "ats-card-sub",
      `Profile: ${(data?.ats_profile || "generic").toUpperCase()} · Deterministic 5-lens audit ($0 LLM)`
    )
  );
  topHead.appendChild(titleBox);
  topHead.appendChild(createClearResultsButton(container));
  topCard.appendChild(topHead);

  const scoreGrid = el("div", "ats-score-grid");
  scoreGrid.appendChild(createScoreRing(data?.overall_score ?? 0, "Overall ATS Score"));

  const lensesList = el("div", "ats-lenses-list");
  const lenses = data?.lenses || {};
  for (const meta of LENS_META) {
    lensesList.appendChild(createLensBar(meta.label, meta.weight, lenses[meta.key] ?? 0));
  }
  scoreGrid.appendChild(lensesList);
  topCard.appendChild(scoreGrid);
  mount.appendChild(topCard);

  const bannersWrap = renderLegitimacyBanners(data?.legitimacy);
  const knockouts = Array.isArray(data?.knockouts) ? data.knockouts : [];
  if (knockouts.length > 0) {
    bannersWrap.prepend(
      createBanner("danger", "Knockout / Eligibility Alerts", `${knockouts.length} alert(s)`, knockouts)
    );
  }
  mount.appendChild(bannersWrap);

  const tiersCard = el("section", "ats-card");
  const tiersHead = el("div", "ats-card-header");
  const thBox = el("div");
  thBox.appendChild(el("h3", "ats-card-title", "JD-First Requirement Breakdown"));
  thBox.appendChild(
    el("p", "ats-card-sub", "Requirements classified independently of your CV into Critical, Important, and Nice-to-Have.")
  );
  tiersHead.appendChild(thBox);
  tiersCard.appendChild(tiersHead);

  const tiersData = data?.tiers || {};
  let anyTierChip = false;
  for (const tm of TIER_META) {
    const bucket = tiersData[tm.key] || { matched: [], missing: [] };
    const matched = Array.isArray(bucket.matched) ? bucket.matched : [];
    const missing = Array.isArray(bucket.missing) ? bucket.missing : [];
    if (matched.length === 0 && missing.length === 0) continue;
    anyTierChip = true;

    const group = el("div", "ats-tier-head");
    group.appendChild(el("h4", "ats-tier-title", tm.label));
    group.appendChild(
      el("span", "ats-tier-count", `${matched.length}/${matched.length + missing.length} matched`)
    );
    tiersCard.appendChild(group);

    const chips = el("div", "ats-chip-list");
    for (const kw of matched) {
      chips.appendChild(createStatusChip("matched", kw));
    }
    for (const kw of missing) {
      chips.appendChild(createStatusChip("missing", kw, "Missing from CV"));
    }
    tiersCard.appendChild(chips);
  }
  if (!anyTierChip) {
    tiersCard.appendChild(el("p", "ats-empty-note", "No structured requirement tokens detected in this job description."));
  }
  mount.appendChild(tiersCard);

  const previewCard = createCvPreviewCard(data?.cv_preview, "full", data);
  if (previewCard) {
    mount.appendChild(previewCard);
  } else if (data?.cv_ast) {
    const fallbackCard = el("section", "ats-card ats-studio-cta-card");
    const fbHead = el("div", "ats-card-header");
    const fbTitle = el("div");
    fbTitle.appendChild(el("h3", "ats-card-title", "Clean-Room ATS PDF Builder"));
    fbTitle.appendChild(
      el("p", "ats-card-sub", "Rebuild your CV into an unbroken, single-column ATS-safe PDF.")
    );
    fbHead.appendChild(fbTitle);
    const fbBtn = createStudioOpenButton(data);
    if (fbBtn) fbHead.appendChild(fbBtn);
    fallbackCard.appendChild(fbHead);
    mount.appendChild(fallbackCard);
  }

  const diagCard = el("section", "ats-card");
  const diagHead = el("div", "ats-card-header");
  const dhBox = el("div");
  dhBox.appendChild(el("h3", "ats-card-title", "Document Parsability & Layout Traps"));
  dhBox.appendChild(el("p", "ats-card-sub", "Checked inside an isolated memory sandbox without OCR."));
  diagHead.appendChild(dhBox);
  diagCard.appendChild(diagHead);
  diagCard.appendChild(createDiagnosticsGrid(data?.diagnostics));
  mount.appendChild(diagCard);

  mount.appendChild(createActionPlanCard(data?.action_plan));
  container.appendChild(mount);
}

export function renderJdResult(container, data) {
  clearNode(container);
  const mount = el("div", "container ats-results-mount");

  const headerCard = el("section", "ats-card");
  const head = el("div", "ats-card-header");
  const titleWrap = el("div");
  const headingText = [data?.title, data?.company].filter(Boolean).join(" — ") || "Job Description Audit";
  titleWrap.appendChild(el("h2", "ats-card-title", headingText));
  const stats = data?.summary_stats || {};
  titleWrap.appendChild(
    el(
      "p",
      "ats-card-sub",
      `${stats.total_requirements ?? 0} extracted requirements (${stats.critical_count ?? 0} critical, ${stats.important_count ?? 0} important, ${stats.nice_to_have_count ?? 0} nice-to-have)`
    )
  );
  head.appendChild(titleWrap);
  head.appendChild(createClearResultsButton(container));
  headerCard.appendChild(head);

  const selfScoreBar = el("div", "ats-self-score-bar");
  const selfScoreLabel = el("strong", "", "Live Self-Match Estimate: 0%");
  const selfScoreNote = el("span", "ats-card-sub", "Tick the skills you already have below to calculate your weighted readiness.");
  selfScoreBar.appendChild(selfScoreLabel);
  selfScoreBar.appendChild(selfScoreNote);
  headerCard.appendChild(selfScoreBar);
  mount.appendChild(headerCard);

  const banners = renderLegitimacyBanners(data?.legitimacy);
  const ko = data?.knockouts || {};
  const koItems = [];
  if (ko.min_years) koItems.push(`Experience floor: ${ko.min_years}+ years`);
  if (ko.education) koItems.push(`Education requirement: ${ko.education}`);
  if (ko.work_authorization) koItems.push(`Work authorization / clearance: ${ko.work_authorization}`);
  if (Array.isArray(ko.certifications) && ko.certifications.length) {
    koItems.push(`Certifications: ${ko.certifications.join(", ")}`);
  }
  if (koItems.length > 0) {
    banners.prepend(createBanner("warn", "Detected Eligibility & Knockout Filters", `${koItems.length} filter(s)`, koItems));
  }
  mount.appendChild(banners);

  const checklistCard = el("section", "ats-card");
  const clHead = el("div", "ats-card-header");
  const clBox = el("div");
  clBox.appendChild(el("h3", "ats-card-title", "Interactive Requirement Self-Checklist"));
  clBox.appendChild(el("p", "ats-card-sub", "No CV uploaded — tick the requirements you match for an instant weighted estimate."));
  clHead.appendChild(clBox);
  checklistCard.appendChild(clHead);

  const checkboxes = [];
  const updateSelfScore = () => {
    let totalW = 0;
    let earnedW = 0;
    for (const entry of checkboxes) {
      totalW += entry.weight;
      if (entry.input.checked) earnedW += entry.weight;
    }
    const pct = totalW > 0 ? Math.round((earnedW / totalW) * 100) : 0;
    selfScoreLabel.textContent = `Live Self-Match Estimate: ${pct}%`;
  };

  const tiers = data?.tiers || {};
  for (const tm of TIER_META) {
    const items = Array.isArray(tiers[tm.key]) ? tiers[tm.key] : [];
    if (items.length === 0) continue;
    const subHead = el("div", "ats-tier-head");
    subHead.appendChild(el("h4", "ats-tier-title", tm.label));
    subHead.appendChild(el("span", "ats-tier-count", String(items.length)));
    checklistCard.appendChild(subHead);

    const grid = el("div", "ats-checklist");
    for (const skill of items) {
      const lbl = el("label", "ats-check-item");
      const cb = el("input", "ats-check-input");
      cb.type = "checkbox";
      cb.addEventListener("change", updateSelfScore);
      lbl.appendChild(cb);
      lbl.appendChild(el("span", "", String(skill)));
      grid.appendChild(lbl);
      checkboxes.push({ input: cb, weight: tm.weight });
    }
    checklistCard.appendChild(grid);
  }

  if (checkboxes.length === 0) {
    checklistCard.appendChild(el("p", "ats-empty-note", "No explicit skill keywords extracted — paste the full requirements section for a deeper breakdown."));
  }
  mount.appendChild(checklistCard);
  container.appendChild(mount);
}

export function renderCvResult(container, data) {
  cleanupActivePreviewStudioListener();
  clearNode(container);
  const mount = el("div", "container ats-results-mount");

  const topCard = el("section", "ats-card");
  const head = el("div", "ats-card-header");
  const titleBox = el("div");
  titleBox.appendChild(el("h2", "ats-card-title", "CV-Only ATS Readiness Audit"));
  titleBox.appendChild(
    el("p", "ats-card-sub", data?.parsable ? "Parseable text layer verified — no OCR required." : "Parsability issues detected.")
  );
  head.appendChild(titleBox);
  head.appendChild(createClearResultsButton(container));
  topCard.appendChild(head);

  const scoreGrid = el("div", "ats-score-grid");
  scoreGrid.appendChild(
    createScoreRing(data?.readiness_score ?? 0, "ATS Readiness Score", data?.parsable ? "Machine-readable CV" : "Needs re-export")
  );

  const md = data?.metric_density || {};
  const summaryCol = el("div", "ats-lenses-list");
  summaryCol.appendChild(
    createLensBar(
      `Quantified Bullets (${md.quantified_bullets ?? 0}/${md.total_bullets ?? 0})`,
      "Impact",
      Math.round((Number(md.ratio) || 0) * 100)
    )
  );
  const contact = data?.diagnostics?.contact_fields || {};
  const astLinksCount = Array.isArray(data?.cv_ast?.ast?.header?.links)
    ? data.cv_ast.ast.header.links.length
    : 0;
  const linksCount = Math.max(Number(contact.links_count) || 0, astLinksCount);
  const contactScore = (contact.email ? 50 : 0) + (contact.phone ? 30 : 0) + (linksCount > 0 ? 20 : 0);
  summaryCol.appendChild(createLensBar("Contact & Profile Links", "Header", contactScore));
  scoreGrid.appendChild(summaryCol);
  topCard.appendChild(scoreGrid);
  mount.appendChild(topCard);

  const sectionsCard = el("section", "ats-card");
  const secHead = el("div", "ats-card-header");
  const sBox = el("div");
  sBox.appendChild(el("h3", "ats-card-title", "Standard ATS Sections"));
  sBox.appendChild(el("p", "ats-card-sub", "Recognizable headings help parsers map your timeline cleanly."));
  secHead.appendChild(sBox);
  sectionsCard.appendChild(secHead);

  const chipList = el("div", "ats-chip-list");
  for (const s of data?.sections_found || []) {
    chipList.appendChild(createStatusChip("matched", s));
  }
  for (const s of data?.sections_missing || []) {
    chipList.appendChild(createStatusChip("missing", s, "Missing from CV"));
  }
  sectionsCard.appendChild(chipList);
  mount.appendChild(sectionsCard);

  const previewCard = createCvPreviewCard(data?.cv_preview, "cv", data);
  if (previewCard) {
    mount.appendChild(previewCard);
  } else if (data?.cv_ast) {
    const fallbackCard = el("section", "ats-card ats-studio-cta-card");
    const fbHead = el("div", "ats-card-header");
    const fbTitle = el("div");
    fbTitle.appendChild(el("h3", "ats-card-title", "Clean-Room ATS PDF Builder"));
    fbTitle.appendChild(
      el("p", "ats-card-sub", "Rebuild your CV into an unbroken, single-column ATS-safe PDF.")
    );
    fbHead.appendChild(fbTitle);
    const fbBtn = createStudioOpenButton(data);
    if (fbBtn) fbHead.appendChild(fbBtn);
    fallbackCard.appendChild(fbHead);
    mount.appendChild(fallbackCard);
  }

  const diagCard = el("section", "ats-card");
  const diagHead = el("div", "ats-card-header");
  const dBox = el("div");
  dBox.appendChild(el("h3", "ats-card-title", "Layout & Extraction Diagnostics"));
  dBox.appendChild(el("p", "ats-card-sub", "Single-column, text-based exports score highest across Greenhouse, Lever, and Workday."));
  diagHead.appendChild(dBox);
  diagCard.appendChild(diagHead);
  diagCard.appendChild(createDiagnosticsGrid(data?.diagnostics));
  mount.appendChild(diagCard);

  mount.appendChild(createActionPlanCard(data?.action_plan));
  container.appendChild(mount);
}

export function renderError(container, err, onSwitchToPaste) {
  clearNode(container);
  const mount = el("div", "container ats-results-mount");
  const code = String(err?.code || "ERR_REQUEST_FAILED");
  const message = String(err?.message || "Something went wrong while running the ATS check.");

  if (code === "ERR_SCANNED_PDF_NO_OCR") {
    const card = el("section", "ats-remediation-card");
    card.appendChild(el("h3", "ats-remediation-title", "Scanned or Image-Only PDF Detected (No OCR)"));
    card.appendChild(
      el(
        "p",
        "ats-remediation-body",
        "This public ATS checker only inspects machine-readable text layers (just like real enterprise ATS parsers). Re-export your CV as a selectable text PDF or paste the text directly:"
      )
    );
    const steps = el("ol", "ats-remediation-steps");
    steps.appendChild(el("li", "", "Google Docs: File -> Download -> PDF Document (.pdf)"));
    steps.appendChild(el("li", "", "Microsoft Word: File -> Save As -> PDF (Best for electronic distribution)"));
    steps.appendChild(el("li", "", "Canva: Share -> Download -> PDF Standard (do NOT flatten PDF)"));
    card.appendChild(steps);

    if (typeof onSwitchToPaste === "function") {
      const actions = el("div", "ats-remediation-actions");
      const btn = el("button", "pill-btn pill-btn--dark", "Paste CV text instead");
      btn.type = "button";
      btn.addEventListener("click", () => onSwitchToPaste());
      actions.appendChild(btn);
      card.appendChild(actions);
    }
    mount.appendChild(card);
    container.appendChild(mount);
    return;
  }

  const wrap = el("div", "ats-banners");
  wrap.appendChild(createBanner("danger", "Check Rejected", code, [message]));
  mount.appendChild(wrap);
  container.appendChild(mount);
}
