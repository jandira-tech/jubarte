// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

// @ts-check
// The document card jubarte-mcp serves as ui://jubarte/document.html.
// jubarte-app's reader (reader/, with a per-mount picture loader) composes the pages, and the
// desk's stylesheet (desk/styles.css, unchanged) dresses the card. The
// compose/fit/discussions code follows the app's reader/embed.js; only the
// transport differs: the MCP Apps bridge instead of the desk's postMessage.
import { App } from "@modelcontextprotocol/ext-apps";
import { parseJubarte } from "../reader/jubarte.mjs";
import { mountPagination, setPictureLoader } from "../reader/pagination.js";
import { createPictureLoader } from "./pictures.js";
import { discussions } from "../reader/comments.mjs";
import { loadFonts } from "./fonts.js";
import { baseName, errorText, fileSize, linkAction, pickDocument, pickFiles, readerNotices } from "./pick.js";
import "../reader/style.css";
import "../reader/embed.css";
import "./desk/styles.css";
import "./view.css";

/** @type {(id: string) => any} The card's own elements, each of a known kind. */
const $ = (id) => document.getElementById(id);
const VERSION = import.meta.env.JUBARTE_VERSION ?? "";
// The pending frame that lines up the columns' pages (alignColumns).
let aligning = 0;

const fontsReady = loadFonts().catch(() => []);
const app = new App({ name: "jubarte", version: VERSION || "0" }, {}, { autoResize: true });
const primary = document.querySelector('[data-document-column]');
const template = primary.cloneNode(true);

// Each document owns its pending reads, projections, paginator and image cache.
function createColumn(column, prefix = "") {
  /** @type {(id: string) => any} */
  const $ = (id) => column.querySelector(`#${prefix}${id}`);
  let generation = 0;
  let view = null;
  /** @type {any} the parsed document, with the card's own fields added */
  let result = null;
  let preview = null;
  let mode = "tracked";
  let input = undefined;
  let listing = null;
  // The open document's previews by view: the engine's tracked, accepted and
  // original reads, each asked for the first time it is shown (#40).
  let docPath = null;
  let previews = new Map();
  // How the reader draws the markdown on screen: "tracked" for an engine view;
  // the button's mode when the card rebuilds it from the tracked view.
  let drawMode = "tracked";
  const pictures = createPictureLoader((request) => app.callServerTool(request));
  const loadPicture = (picture) => preview && docPath ? pictures({
    path: docPath, view: preview.view ?? "tracked", sha256: preview.sha256, id: picture.id,
  }) : null;
  // Preserve the standalone reader API; mounted columns always pass their own loader.
  if (!prefix) setPictureLoader(loadPicture);

  // ---------- states ----------

  function showEmpty(title, text = "", { busy = false, failed = false } = {}) {
    $("empty").hidden = false;
    $("empty").classList.toggle("busy", busy);
    $("empty").classList.toggle("failed", failed);
    $("empty-title").textContent = title;
    $("empty-text").textContent = text;
    // A failed document opened from the list keeps the way back to it (#36).
    $("empty-back").hidden = !(failed && listing);
    $("empty-tracked").hidden = true;
    $("result").hidden = true;
    $("files").hidden = true;
    // The drawer sits outside #result: an empty state retires the previous document's
    // discussions with its pages (#88).
    $("embed-discussions").hidden = true;
    $("threads").replaceChildren();
    $("show-discussions").setAttribute("aria-expanded", "false");
  }

  function clearPages() {
    view?.destroy();
    view = null;
    result = null;
    previews = new Map();
    docPath = null;
    $("pages-mount").replaceChildren();
    $("notices").replaceChildren();
    $("embed-discussions").hidden = true;
    $("show-discussions").setAttribute("aria-expanded", "false");
    $("pages-fit").removeAttribute("aria-busy");
  }

  function fail(title, error) {
    generation++;
    clearPages();
    showEmpty(title, error ? String(error?.message ?? error) : "", { failed: true });
  }

  // ---------- the file list (docx_view launched with {}) ----------

  const DOC_GLYPH =
    '<svg class="docglyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M6 2h9l5 5v15a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1z"/><path d="M15 2v5h5"/></svg>';

  function showFiles(files, truncated) {
    generation++; // a preview still on its way no longer answers anything (#32)
    listing = { files, truncated };
    clearPages();
    $("empty").hidden = true;
    $("result").hidden = true;
    $("files").hidden = false;
    $("files-meta").textContent =
      `${files.length} ${files.length === 1 ? "document" : "documents"}${truncated ? " · first results only" : ""}`;
    const grid = $("files-grid");
    grid.replaceChildren();
    if (!files.length) {
      const li = document.createElement("li");
      li.className = "file";
      // A listing cut short has not shown that none exist (#64).
      li.textContent = truncated
        ? "The search stopped before it found a .docx file. Ask for one by its path."
        : "No .docx files under this folder.";
      grid.append(li);
      return;
    }
    for (const f of files) {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "file";
      button.innerHTML = DOC_GLYPH;
      const label = document.createElement("span");
      label.className = "filelabel";
      const name = document.createElement("span");
      name.className = "filename";
      name.textContent = baseName(f.path);
      const meta = document.createElement("span");
      meta.className = "filemeta submeta";
      meta.textContent = f.path;
      label.append(name, meta);
      button.append(label);
      const size = fileSize(f.size);
      if (size) {
        const sized = document.createElement("span");
        sized.className = "filesize submeta";
        sized.textContent = size;
        button.append(sized);
      }
      button.onclick = () => open(f.path, { fromList: true });
      li.append(button);
      grid.append(li);
    }
  }

  // ---------- the document ----------

  function chip(id, n, label) {
    const el = $(id);
    el.hidden = !n;
    el.textContent = `${n} ${label}`;
  }

  function fit() {
    const viewport = $("pages-mount").querySelector(".premirror-page-viewport");
    if (!viewport) return;
    const width = Number.parseFloat(viewport.style.width);
    const available = $("pages-fit").clientWidth;
    if (!available || !width) return;
    const scale = Math.min(1, available / width);
    $("pages-mount").style.transform = `scale(${scale})`;
    $("pages-mount").style.transformOrigin = "0 0";
    // A page narrower than its column sits in the middle of it (#314).
    $("pages-mount").style.left = `${Math.max(0, (available - width * scale) / 2)}px`;
    $("pages-fit").style.height = `${Number.parseFloat(viewport.style.minHeight) * scale}px`;
    alignColumns();
  }

  function showThreads(id) {
    if (!result) return;
    // Every drawer sits at the card's right edge: one open at a time.
    for (const pane of columns) if (pane.column !== column) pane.closeThreads();
    $("embed-discussions").hidden = false;
    $("show-discussions").setAttribute("aria-expanded", "true");
    const threads = discussions(result);
    $("threads").replaceChildren();
    for (const thread of threads) {
      const article = document.createElement("article");
      article.tabIndex = -1;
      // Resolved is part of what the thread says, not only its colour (#44).
      if (thread.resolved) {
        article.classList.add("resolved");
        article.append(
          Object.assign(document.createElement("span"), {
            className: "thread-status",
            textContent: "Resolved",
          }),
        );
      }
      for (const comment of thread.comments) {
        const by = document.createElement("strong");
        by.textContent = comment.author || "Reviewer";
        const text = document.createElement("p");
        text.textContent = comment.text;
        article.append(by, text);
      }
      $("threads").append(article);
      if (thread.id === id) queueMicrotask(() => article.focus());
    }
    if (!threads.length) $("threads").textContent = "No discussions in this document.";
  }

  async function compose(current) {
    await fontsReady;
    if (document.fonts?.load) {
      await Promise.all([
        document.fonts.load('16px "Source Serif 4"'),
        document.fonts.load('600 26px "Source Serif 4"'),
        document.fonts.load('13px "JetBrains Mono"'),
      ]).catch(() => {});
    }
    if (current !== generation) return;
    view?.destroy();
    // The reader's stylesheet hides and unmarks changes by this (#40).
    $("pages-mount").dataset.mode = drawMode;
    // The view on screen, engine's or rebuilt: what a test waits for.
    $("pages-mount").dataset.view = drawMode === "tracked" ? (preview.view ?? "tracked") : drawMode;
    const source = { path: docPath, view: preview.view ?? "tracked", sha256: preview.sha256 };
    view = mountPagination($("pages-mount"), result, {
      mode: drawMode, onSelect: showThreads,
      pictureLoader: (picture) => pictures({ ...source, id: picture.id }),
    });
    fit();
    const composed = view.composed;
    const pages = composed.layout.pages.length;
    // Each part wraps whole: "sha256" never parts from its digest (#314).
    const parts = [
      `${pages} ${pages === 1 ? "page" : "pages"}`,
      composed.geometry.label,
      preview.sha256 ? `sha256 ${preview.sha256.slice(0, 12)}` : "",
    ].filter(Boolean);
    $("outmeta").replaceChildren(...parts.flatMap((text, i) => {
      const part = document.createElement("span");
      part.className = "meta-part";
      // The separator wraps with the part after it: a line never ends on it (#316).
      part.textContent = i ? `· ${text}` : text;
      return i ? [" ", part] : [part];
    }));
    alignColumns();
    const warnings = [
      drawMode === "tracked"
        ? ""
        : "This view is rebuilt in the card: the engine's own could not be read, so a formatting change or a renumbered list may differ.",
      ...(preview.warnings ?? []),
      ...readerNotices(result.warnings),
      ...composed.warnings,
    ].filter(Boolean);
    $("notices").replaceChildren(
      ...[...new Set(warnings)].map((w) =>
        Object.assign(document.createElement("span"), { textContent: `${w} ` }),
      ),
    );
  }

  function render() {
    const current = ++generation;
    try {
      result = parseJubarte(preview.markdown);
      result.revisionKinds = preview.revision_kinds ?? {};
    } catch (error) {
      fail("This document could not be shown", error);
      return;
    }
    $("empty").hidden = true;
    $("files").hidden = true;
    $("result").hidden = false;
    $("outname").textContent = preview.name || baseName(preview.path);
    const c = preview.counts ?? {};
    chip("chip-ins", c.inserted ?? 0, "Inserted");
    chip("chip-del", c.deleted ?? 0, "Deleted");
    chip("chip-mov", c.moved ?? 0, "Moved");
    chip("chip-fmt", c.formatted ?? 0, "Formatted");
    const threads = discussions(result).length;
    $("show-discussions").hidden = !threads;
    $("discussions-label").textContent = `${threads} ${threads === 1 ? "discussion" : "discussions"}`;
    $("back").hidden = !listing;
    compose(current).catch((error) => {
      if (current === generation) fail("The pages could not be composed", error);
    });
  }

  /**
   * Asks the server for the document behind `path`; a newer request wins.
   * Its callers do not wait for it, so whatever it throws is shown on the
   * card instead of left an unhandled rejection under "Opening…".
   */
  function open(path, { fromList = false } = {}) {
    const current = generation + 1;
    load(path, { fromList }).catch((error) => {
      if (generation === current) fail("The document could not be opened", error);
    });
  }

  async function load(path, { fromList }) {
    const current = ++generation;
    column.dataset.path = path;
    if (!fromList) listing = null;
    clearPages();
    showEmpty("Opening the document…", baseName(path), { busy: true });
    if (!app.getHostCapabilities()?.serverTools) {
      fail(
        "This host does not let the card read documents",
        "The tool's text result above has the document.",
      );
      return;
    }
    /** @type {any} */
    let res;
    try {
      res = await app.callServerTool({ name: "docx_preview", arguments: { path } });
    } catch (error) {
      if (current === generation) fail("The document could not be read", error);
      return;
    }
    if (current !== generation) return;
    if (res?.isError || !res?.structuredContent?.markdown) {
      fail("The document could not be read", errorText(res) || "The server returned no preview.");
      return;
    }
    docPath = path;
    previews = new Map([["tracked", res.structuredContent]]);
    showView(mode);
  }

  /** `show`, with a failure to draw reported on the card instead of lost. */
  function showView(view) {
    show(view).catch((error) => fail("The document could not be drawn", error));
  }

  /** Draws the open document in `view`, asking the server the first time. */
  async function show(view) {
    const have = previews.get(view);
    if (have) {
      // A view still on its way no longer answers anything (#43).
      $("pages-fit").removeAttribute("aria-busy");
      preview = have;
      drawMode = "tracked";
      render();
      return;
    }
    const current = ++generation;
    $("pages-fit").setAttribute("aria-busy", "true");
    /** @type {any} */
    let res = null;
    try {
      res = await app.callServerTool({ name: "docx_preview", arguments: { path: docPath, view } });
    } catch {
      res = null;
    }
    if (current !== generation) return;
    $("pages-fit").removeAttribute("aria-busy");
    const got = res?.structuredContent;
    if (!res?.isError && got?.markdown && got.view === view) {
      previews.set(view, got);
      preview = got;
      drawMode = "tracked";
    } else {
      preview = previews.get("tracked");
      // The note names parent revisions but not their kinds. Only the engine
      // can decide an accepted/original projection of that ancestry safely.
      if (/** @type {any} */ (parseJubarte(preview.markdown)).critic.changes.some((c) => c.parentRevisions?.length)) {
        showEmpty(
          "This view is unavailable",
          "Nested revisions require the engine's preview. Return to Tracked to try again.",
        );
        $("empty-tracked").hidden = false;
        $("empty-tracked").onclick = () =>
          column.querySelector('.view[data-mode="tracked"]').click();
        return;
      }
      drawMode = view;
    }
    render();
  }

  // ---------- the bridge ----------

  const onInput = (params) => {
    generation++; // a new call retires every preview still on its way (#32)
    clearPages();
    input = params?.arguments;
    showEmpty("Working on the document…", "", { busy: true });
  };

  const onResult = (callResult) => {
    if (callResult?.isError) {
      fail("The tool call failed", errorText(callResult));
      return;
    }
    const files = pickFiles(callResult);
    if (files) {
      showFiles(files, !!callResult.structuredContent?.truncated);
      return;
    }
    const path = pickDocument(input, callResult);
    if (path) open(path);
    else {
      generation++;
      clearPages();
      showEmpty("Nothing to show", "This call named no document.");
    }
  };

  // ---------- controls ----------

  for (const button of column.querySelectorAll(".view")) {
    button.onclick = () => {
      mode = button.dataset.mode;
      for (const b of column.querySelectorAll(".view"))
        b.setAttribute("aria-pressed", String(b === button));
      if (previews.size) showView(mode);
    };
  }
  function closeThreads() {
    $("embed-discussions").hidden = true;
    $("show-discussions").setAttribute("aria-expanded", "false");
  }
  $("show-discussions").onclick = () => showThreads();
  $("close-discussions").onclick = () => {
    closeThreads();
    $("show-discussions").focus();
  };
  $("back").onclick = $("empty-back").onclick = () => {
    if (listing) showFiles(listing.files, listing.truncated);
  };

  const observer = new ResizeObserver(fit);
  observer.observe($("pages-fit"));
  // Anything in the column that changes size late (a font arriving, a chip
  // row, a notice) can move its pages: the columns line up again (#314).
  // alignColumns writes the same margins on a second pass, so this settles.
  const heads = new ResizeObserver(() => alignColumns());
  heads.observe(column);
  return {
    column, open, onInput, onResult, fit, closeThreads,
    fail,
    destroy() { generation++; clearPages(); observer.disconnect(); heads.disconnect(); },
  };
}

const main = createColumn(primary);
let columns = [main];
let paths = [];
let count = 1;
let swapped = false;

function resetColumns() {
  for (const pane of columns) if (pane !== main) {
    pane.destroy();
    pane.column.remove();
  }
  columns = [main];
  paths = [];
  count = 1;
  swapped = false;
  main.column.hidden = false;
  delete main.column.dataset.path;
  updateLayout();
}

// Same ordering as the desk's besides(): last document stays on the right.
function updateLayout() {
  const besides = swapped ? columns.slice(0, -1).reverse() : columns.slice(0, -1);
  const shown = [...besides.slice(0, count - 1), main];
  const container = $("document-columns");
  for (const pane of columns) {
    pane.column.hidden = !shown.includes(pane);
    if (pane.column.hidden) pane.closeThreads();
  }
  // Actual DOM order follows reading and keyboard order, not just CSS order.
  for (const pane of [...shown, ...columns.filter(p => !shown.includes(p))]) container.append(pane.column);
  for (const n of [1, 2, 3]) {
    const button = $(n === 1 ? "view-single" : `view-${n}`);
    button.disabled = n > Math.max(1, paths.length);
    button.setAttribute("aria-pressed", String(n === count));
  }
  $("view-swap").disabled = count === 1 || paths.length < 3;
  $("view-swap").setAttribute("aria-pressed", String(swapped));
  // Layouts mean something only with two documents or more (#314).
  /** @type {HTMLElement} */ (document.querySelector(".column-controls")).hidden = paths.length < 2;
  for (const pane of shown) pane.fit();
  alignColumns();
}

function setLayout(n, swap = swapped) {
  count = n;
  swapped = swap;
  updateLayout();
  if (count > 1) {
    // A host can refuse fullscreen: the responsive columns still work inline.
    app.requestDisplayMode?.({ mode: "fullscreen" }).catch(() => {});
  }
}
for (const n of [1, 2, 3]) $(n === 1 ? "view-single" : `view-${n}`).onclick = () => setLayout(n);
$("view-swap").onclick = () => setLayout(count, !swapped);

app.ontoolinput = (params) => {
  resetColumns();
  main.onInput(params);
};
app.ontoolresult = (callResult) => {
  const candidates = callResult?.structuredContent?.paths;
  if (!callResult?.isError && !pickFiles(callResult) && Array.isArray(candidates) &&
      candidates.length >= 1 && candidates.length <= 3 && candidates.every(p => typeof p === "string" && p)) {
    resetColumns();
    paths = [...candidates];
    for (let i = 0; i < paths.length - 1; i++) {
      const column = /** @type {HTMLElement} */ (template.cloneNode(true));
      const prefix = `column-${i}-`;
      for (const element of column.querySelectorAll('[id]')) element.id = prefix + element.id;
      $("document-columns").append(column);
      const pane = createColumn(column, prefix);
      columns.splice(columns.length - 1, 0, pane);
      pane.open(paths[i]);
    }
    main.open(paths.at(-1));
    setLayout(paths.length);
  } else {
    resetColumns();
    main.onResult(callResult);
  }
};
app.ontoolcancelled = () => {
  resetColumns();
  main.fail("The tool call was cancelled");
};
function fit() {
  for (const pane of columns) if (!pane.column.hidden) pane.fit();
  alignColumns();
}

// Columns side by side start their pages at one height, whatever each
// head holds (a chip row, a wrapped title): the shorter heads take the
// difference above their pages (#314). Stacked columns keep their own.
function alignColumns() {
  if (aligning) return;
  aligning = (globalThis.requestAnimationFrame ?? setTimeout)(() => {
    aligning = 0;
    const shown = columns.filter((pane) => !pane.column.hidden);
    const fits = shown.map((pane) => pane.column.querySelector('[id$="pages-fit"]'));
    for (const el of fits) el.style.removeProperty("--align");
    // Columns that wrap (two on a row, one below) are aligned row by row.
    /** @type {Map<number, HTMLElement[]>} */
    const rows = new Map();
    shown.forEach((pane, i) => {
      // A column showing its empty or failed state hides its result: that
      // box measures 0 wherever the card is scrolled, so it takes no part (#318).
      if (fits[i].closest("[hidden]")) return;
      const row = Math.round(pane.column.getBoundingClientRect().top);
      rows.set(row, [...(rows.get(row) ?? []), fits[i]]);
    });
    for (const row of rows.values()) {
      if (row.length < 2) continue;
      const tops = row.map((el) => el.getBoundingClientRect().top);
      const lowest = Math.max(...tops);
      row.forEach((el, i) => el.style.setProperty("--align", `${lowest - tops[i]}px`));
    }
  });
}
app.onhostcontextchanged = (ctx) => applyHostContext(ctx);
function applyHostContext(ctx) {
  if (!ctx) return;
  if (ctx.theme === "dark" || ctx.theme === "light") document.documentElement.style.colorScheme = ctx.theme;
  if (ctx.containerDimensions) document.body.classList.toggle("fixed", typeof ctx.containerDimensions.height === "number");
  // A host's notch, rounded corners or overlaid controls (#314).
  const inset = ctx.safeAreaInsets;
  if (inset) for (const side of ["top", "right", "bottom", "left"])
    document.body.style.setProperty(`--safe-${side}`, `${Math.max(0, Number(inset[side]) || 0)}px`);
  fit();
}

// A link in a column resolves anchors inside that document only.
document.addEventListener("click", (event) => {
  const a = /** @type {Element | null} */ (event.target)?.closest?.("a[href]");
  if (!a) return;
  event.preventDefault();
  const action = linkAction(a.getAttribute("href"));
  if (action.kind === "anchor")
    (a.closest('[data-document-column]') ?? document).querySelector(`[id="${CSS.escape(action.id)}"]`)?.scrollIntoView({ block: "center" });
  else if (action.kind === "external") app.openLink({ url: action.url }).catch(() => {});
});
window.addEventListener("resize", fit);
// FontFaceSet.ready only ever resolves (CSS Font Loading Module); nothing to catch.
void document.fonts?.ready.then(alignColumns);
$("appbar-ver").textContent = VERSION ? `v${VERSION}` : "";
try {
  await app.connect();
  applyHostContext(app.getHostContext());
} catch (error) {
  main.fail("Could not connect to the host", error);
}
