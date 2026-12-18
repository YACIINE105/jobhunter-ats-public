/* Standalone Public ATS Checker — CSP-safe DOM renderers (textContent + createElement only). */

const SVG_NS = "http://www.w3.org/2000/svg";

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

function renderPdfPagesView(preview, { railNoteMap, onActivate, pinNumById } = {}) {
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
    pageBar.appendChild(el("span", "", `Original CV · Page ${pageNo} of ${total}`));
    pageBar.appendChild(el("span", "", "Exact layout"));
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
      return {
        ov,
        id: ov?.id ? String(ov.id) : `ov-${pageNo}-${ovIdx}`,
        severity,
        x0: Number(ov?.x0) || 0,
        x1: Number(ov?.x1) || 0,
        top: Number(ov?.top) || 0,
        bottom: Number(ov?.bottom) || 0,
        title: ov?.title || ov?.label || "",
        suggestion: ov?.suggestion || ov?.reason || "",
      };
    });

    for (const item of normalizedOverlays) {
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

      const tip = [item.title, item.suggestion].filter(Boolean).join(" — ");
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
      hlRects.push(rect);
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
    for (const rect of hlRects) {
      const isGood = rect.dataset.severity === "good";
      const mute = (mode === "edit" && isGood) || (mode === "good" && !isGood);
      rect.classList.toggle("ats-svg-hl--muted", mute);
      if (mute) {
        rect.tabIndex = -1;
        rect.setAttribute("tabindex", "-1");
        rect.setAttribute("aria-disabled", "true");
      } else {
        rect.tabIndex = 0;
        rect.setAttribute("tabindex", "0");
        rect.removeAttribute("aria-disabled");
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

function createStudioOpenButton(checkData) {
  if (!checkData || !checkData.cv_ast) return null;
  const btn = el("button", "pill-btn pill-btn--dark ats-open-studio-btn", "Fix & Download ATS PDF");
  btn.type = "button";
  btn.id = "ats-open-studio-btn";
  btn.addEventListener("click", () => {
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
            severity,
            badgeText: "Edit",
            badgeTone: severity === "warn" ? "edit" : severity,
            pageNo,
            lineNo: ov.line_no,
            section: ov.section || "",
            title: ov.title || ov.label || ov.text || "Edit point",
            suggestion: ov.suggestion || ov.reason || "",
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
            pinNum: hl.pinNum,
            severity: hl.severity,
            badgeText: "Edit",
            badgeTone: hl.severity === "warn" ? "edit" : hl.severity,
            lineNo: hl.lineNo,
            section: hl.section,
            title: hl.title,
            suggestion: hl.suggestion,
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
  const studioBtn = createStudioOpenButton(checkData);
  if (studioBtn) {
    head.appendChild(studioBtn);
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
    const ids = Array.isArray(itemIds) ? itemIds : [itemIds];
    for (const node of activeElements) {
      node.classList.remove("is-active");
    }
    for (const stale of card.querySelectorAll(
      ".ats-cvp-note.is-active, .ats-svg-hl.is-active, .ats-svg-insert-pill.is-active, .ats-cvp-matched-chip.is-active"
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
    paperCol.appendChild(pdfView.root);
  } else {
    const paperWrap = el("div", "ats-cvp-paper-wrap");
    const paper = el("div", "ats-cvp-paper");
    paperWrap.appendChild(paper);
    paperCol.appendChild(paperWrap);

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

  for (const item of railItems) {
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
    const locParts = [];
    if (item.pageNo !== undefined && item.pageNo !== null && item.pageNo !== "") {
      locParts.push(`Page ${item.pageNo}`);
    }
    if (item.lineNo !== undefined && item.lineNo !== null && item.lineNo !== "") {
      locParts.push(`Line ${item.lineNo}`);
    }
    if (item.section) locParts.push(item.section);
    if (locParts.length > 0) {
      noteHead.appendChild(el("span", "ats-cvp-note-loc", locParts.join(" · ")));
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
    btn.addEventListener("click", () => applyFilter(btn.dataset.filter));
  }

  return card;
}

export function renderFullResult(container, data) {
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
  const contactScore = (contact.email ? 50 : 0) + (contact.phone ? 30 : 0) + ((contact.links_count || 0) > 0 ? 20 : 0);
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
