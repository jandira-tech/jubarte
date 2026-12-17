// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

import {
  parseSpacing,
  takeSpacing,
  cellSpacingAttrs,
  rounded,
  rustTrim,
  rustTrimEnd,
} from "./spacing.mjs";
import YAML from "yaml";
import { resolvePageGeometry } from "./page-geometry.mjs";
import { unwrapHtmlComment } from "./html-comments.mjs";
import { fromMarkdown } from "mdast-util-from-markdown";

/**
 * Lossless reader for Jubarte's YAML legend and agent-view ID lines.
 * This describes document intent; it does not lay out pages or write DOCX.
 * All offsets are UTF-16 offsets in the original source, as in MDAST.
 */
const own = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
// The first id Rust's `table_style` returns, kept off the enumerable entries so
// `Object.keys` on the null-prototype legend stays exactly the legend's entries.
const FIRST_TABLE_ID = Symbol("firstTableId");
const mapping = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const blank = (value) => value.replace(/[^\r\n]/g, " ");
const POINT_TOKEN = /^((?:\d+(?:\.\d*)?|\.\d+))pt$/;
/**
 * A run style's `WORDS NNpt`: `[value, words, number]`, the shape
 * `value.match(/^(.*?)\s+(NUMBER)pt$/)` gives, or null. Scanned from the end:
 * the lazy prefix against `\s+` backtracks over every split. The words end
 * where the whitespace before the last token starts, and hold no line break.
 * @param {string} value
 */
function splitPointSize(value) {
  let end = value.length;
  while (end > 0 && !/\s/.test(value[end - 1])) end--;
  const token = end > 0 ? POINT_TOKEN.exec(value.slice(end)) : null;
  if (!token) return null;
  let start = end;
  while (start > 0 && /\s/.test(value[start - 1])) start--;
  const words = value.slice(0, start);
  return /[\n\r\u2028\u2029]/.test(words) ? null : [value, words, token[1]];
}
const STORY = "(?:footnotes|endnotes|header\\d+|footer\\d+)";
const PARAGRAPH = `(?:${STORY}\\.)?p\\d+`;
const KNOWN_HEADER_KEYS = new Set([
  "title",
  "author",
  "source",
  "view",
  "track_changes",
  "revisions",
  "comments",
  "authors",
  "body",
  "page",
  "styles",
  "headers",
  "footers",
  "sections",
  "range",
  "date",
]);
const ALIGNMENTS = ["left", "center", "right", "justify"];
const setOwn = (object, key, value) =>
  Object.defineProperty(object, key, {
    value,
    enumerable: true,
    writable: true,
    configurable: true,
  });
const DATE_PATTERN = /\b\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))?\b/g;

function warn(warnings, code, message, range, detail) {
  warnings.push({
    code,
    message,
    ...(range ? { range } : {}),
    ...(detail === undefined ? {} : { detail }),
  });
}

/** Split only outside quotes/brackets; preserve every clause's original text. */
export function splitClauses(value, separator = ",") {
  const result = [];
  let start = 0;
  let quote = null;
  let depth = 0;
  for (let i = 0; i < value.length; i++) {
    const c = value[i];
    if (quote) {
      if (c === "\\" && quote === '"') i++;
      else if (c === '"') quote = null;
    } else if (c === '"') quote = c;
    else if ("([{".includes(c)) depth++;
    else if (")]}".includes(c)) depth = Math.max(0, depth - 1);
    else if (c === separator && depth === 0) {
      result.push(value.slice(start, i));
      start = i + 1;
    }
  }
  result.push(value.slice(start));
  return result;
}

function paragraphIdentity(id) {
  const match = id.match(new RegExp(`^(?:(${STORY})\\.)?p(\\d+)$`));
  if (!match) return null;
  const story = match[1] || "body";
  const index = Number(match[2]);
  return { id, story, index, canonicalId: `${story}:p:${index}` };
}

function paragraphRange(raw) {
  const match = raw.match(/^(p(\d+))(?:-p?(\d+))?$/);
  return match ? { raw, start: Number(match[2]), end: Number(match[3] ?? match[2]) } : null;
}

function decodeLabel(value) {
  // Jubarte escapes only quotation marks and backslashes in list labels.
  return value.replace(/\\(["\\])/g, "$1");
}

function parseTags(value, defaultStory, warnings, range) {
  return splitClauses(value, ";").map((part) => {
    const raw = part.trim();
    const match = raw.match(
      new RegExp(
        `^(?:(${STORY})\\.)?(?:r|#)(\\d+(?:\\+\\d+)*)\\s+@(\\?\\?|[\\p{L}\\p{N}_-]+)(?:\\s+(.+))?$`,
        "u",
      ),
    );
    if (!match) {
      warn(
        warnings,
        "unknown-revision-tag",
        `Unrecognized revision tag is preserved: ${raw}`,
        range,
      );
      return { raw, known: false };
    }
    const story = match[1] || defaultStory;
    const revisionIds = match[2].split("+").map(Number);
    return {
      raw,
      known: true,
      story,
      revisionIds,
      canonicalIds: revisionIds.map((id) => `${story}:rev:${id}`),
      author: match[3],
      ...(match[4] ? { timestamp: match[4] } : {}),
    };
  });
}

function parseCommentIds(value, warnings, range, defaultStory = "body") {
  const tokens = value.trim().split(/[\s;+]+/);
  const comments = [];
  let story = defaultStory;
  for (const token of tokens) {
    const match = token.match(new RegExp(`^(?:(${STORY})\\.)?#?c?(\\d+)$`));
    if (!match) {
      warn(warnings, "unknown-comment-id", `Unrecognized comment ID is preserved: ${token}`, range);
      comments.push({ raw: token, known: false });
    } else {
      story = match[1] || story;
      comments.push({
        raw: token,
        known: true,
        id: `c${match[2]}`,
        index: Number(match[2]),
        story,
        canonicalId: `${story}:comment:${match[2]}`,
      });
    }
  }
  return comments;
}

function parseCellGroups(value) {
  const flat = value.match(/^(p\d+(?:-p?\d+)?)\s+by\s+row$/i);
  if (flat) return { order: "row", paragraphRange: paragraphRange(flat[1]) };
  const groups = [];
  // `r1 p5 p6` names each cell of a row; the engine's `t0.row1 p5-p11` names the row's
  // paragraphs as one range when its cells do not hold one paragraph each (agent.rs cells).
  const pattern = /(?:r|t\d+\.row)(\d+)\s+((?:p\d+(?:-p?\d+)?(?:\s+|$))+)/g;
  let cursor = 0;
  let match;
  while ((match = pattern.exec(value))) {
    if (value.slice(cursor, match.index).trim()) return null;
    groups.push({
      row: Number(match[1]),
      paragraphRanges: match[2].trim().split(/\s+/).map(paragraphRange),
    });
    cursor = pattern.lastIndex;
  }
  return groups.length && !value.slice(cursor).trim() ? { order: "row", rows: groups } : null;
}

function parseMerges(value) {
  const merges = [];
  const pattern =
    /t(\d+)\.(?:row|r)(\d+)\.(?:cell|c)(\d+)(?:\s+across\s+(\d+))?(?:\s+down\s+(\d+))?/g;
  let cursor = 0;
  let match;
  while ((match = pattern.exec(value))) {
    if (value.slice(cursor, match.index).replace(/[;\s]+/g, "")) return null;
    if (!match[4] && !match[5]) return null;
    merges.push({
      raw: match[0],
      tableId: `t${match[1]}`,
      row: Number(match[2]),
      cell: Number(match[3]),
      across: Number(match[4] ?? 1),
      down: Number(match[5] ?? 1),
    });
    cursor = pattern.lastIndex;
  }
  return merges.length && !value.slice(cursor).trim() ? merges : null;
}

function parseClause(raw, context) {
  const { warnings, range, story } = context;
  let value = raw.trim();
  const base = { raw, value };
  const scoped = value.match(new RegExp(`^(.*?)\\s+in\\s+(${PARAGRAPH})$`));
  const scope = scoped ? paragraphIdentity(scoped[2]) : null;
  if (scope) value = scoped[1];
  const scopedBase = { ...base, ...(scope ? { paragraphId: scope.id, scope } : {}) };
  let match;
  if (ALIGNMENTS.includes(value)) return { ...scopedBase, type: "alignment", alignment: value };
  if (
    (match = value.match(/^(first-line|hanging|left|right)\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+))in$/))
  ) {
    return { ...scopedBase, type: "indent", kind: match[1], inches: Number(match[2]) };
  }
  if ((match = value.match(/^num\s+"((?:[^"\\]|\\.)*)"$/s)))
    return {
      ...scopedBase,
      type: "numbering",
      label: decodeLabel(match[1]),
      encodedLabel: match[1],
    };
  if (value === "bullet") return { ...scopedBase, type: "bullet" };
  if ((match = value.match(/^level\s+(\d+)$/)))
    return { ...scopedBase, type: "level", level: Number(match[1]) };
  if (["page-break", "section-break", "empty"].includes(value))
    return { ...scopedBase, type: value };
  // A page break inserted or deleted with tracking: the tracked view still breaks there, as Word does
  // with markup shown (#131); the tags name its revision.
  if ((match = value.match(/^page-break-(ins|del)\s+(\S.*|.)$/s))) {
    return {
      ...scopedBase,
      type: "page-break",
      change: match[1],
      tagSource: match[2],
      tags: parseTags(match[2], scope?.story || story, warnings, range),
    };
  }
  if ((match = value.match(/^(break-ins|break-del|fmt|rev)\s+(\S.*|.)$/s))) {
    return {
      ...scopedBase,
      type: match[1],
      tagSource: match[2],
      tags: parseTags(match[2], scope?.story || story, warnings, range),
    };
  }
  if ((match = value.match(/^(comments|in)\s+(\S.*|.)$/s)))
    return {
      ...scopedBase,
      type: match[1],
      comments: parseCommentIds(match[2], warnings, range, scope?.story || story),
    };
  if ((match = value.match(/^cells\s+(\S.*|.)$/s))) {
    const cells = parseCellGroups(match[1]);
    if (cells) return { ...scopedBase, type: "cells", ...cells };
  }
  const NUM = "(\\d+(?:\\.\\d*)?|\\.\\d+)";
  if ((match = value.match(new RegExp(`^size\\s+${NUM}pt$`))))
    return { ...scopedBase, type: "size", points: Number(match[1]) };
  // Spacing (#101): `before 6pt`, `before auto`, `line 8.65pt exact`, `contextual spacing`.
  const spacing = parseSpacing(value);
  if (spacing) return { ...scopedBase, type: "spacing", spacing };
  // A table line's cell group: `p8-p38 line 8.65pt exact size 9pt mark style`
  // (from_docx cell_spacings), the cells' spacing and their size.
  if ((match = value.match(/^p(\d+)(?:-p(\d+))?\s+(\S.*|.)$/s))) {
    const taken = takeSpacing(match[3]);
    const size = taken.rest.match(new RegExp(`^size\\s+${NUM}pt(?:\\s+mark\\s+style)?$`));
    if (taken.spacing && (size || !taken.rest))
      return {
        ...scopedBase,
        type: "cell-format",
        from: Number(match[1]),
        to: Number(match[2] ?? match[1]),
        spacing: taken.spacing,
        points: size ? Number(size[1]) : null,
      };
  }
  // A table line sizes its cells' paragraphs: `p153-p249 size 10pt`, among
  // the space-joined words the engine writes for a cell group
  // (`p8-p38 line 8.65pt exact size 9pt mark style`; from_docx cell_spacings).
  if (
    (match = value.match(
      new RegExp(`^p(\\d+)(?:-p(\\d+))?\\s+(?:.*\\s)?size\\s+${NUM}pt(?:\\s+mark\\s+style)?$`),
    ))
  ) {
    return {
      ...scopedBase,
      type: "cell-size",
      from: Number(match[1]),
      to: Number(match[2] ?? match[1]),
      points: Number(match[3]),
    };
  }
  if (value === "mark style") return { ...scopedBase, type: "mark-style" };
  // A table line's style (`style MediumShading1-Accent1`, agent.rs; quoted when it holds a space), #124.
  if ((match = value.match(/^style\s+("(?:[^"\\]|\\.)*"|\S+)$/))) {
    return {
      ...scopedBase,
      type: "table-style",
      styleId: match[1].startsWith('"') ? decodeLabel(match[1].slice(1, -1)) : match[1],
    };
  }
  if ((match = value.match(/^widths\s+((?:(?:\d+(?:\.\d*)?|\.\d+)in\s*)+)$/))) {
    return {
      ...scopedBase,
      type: "widths",
      inches: match[1]
        .trim()
        .split(/\s+/)
        .map((w) => Number(w.slice(0, -2))),
    };
  }
  if (/^header\s*row\s+repeats$/i.test(value))
    return { ...scopedBase, type: "header-row", repeats: true };
  // `cant-split t0.row1 t0.row3`: the rows Word keeps on one page (w:cantSplit, #71).
  if ((match = value.match(/^cant-split\s+((?:t\d+\.row\d+\s*)+)$/))) {
    return {
      ...scopedBase,
      type: "cant-split",
      rows: match[1]
        .trim()
        .split(/\s+/)
        .map((id) => Number(id.split(".row")[1])),
    };
  }
  if ((match = value.match(/^merged\s+(?:cells\s+)?(\S.*|.)$/s))) {
    const merges = parseMerges(match[1]);
    if (merges) return { ...scopedBase, type: "merged", merges };
  }
  warn(
    warnings,
    "unknown-directive-clause",
    `Unrecognized ID-line clause is preserved: ${raw.trim()}`,
    range,
  );
  return { ...base, type: "unknown", known: false };
}

function looksLikeClause(value) {
  return /^(?:left|center|right|justify|first-line|hanging|num|bullet|level|page-break-ins|page-break-del|page-break|section-break|break-ins|break-del|fmt|rev|comments|in|empty|size|mark|before|after|line)(?:\s|$)/.test(
    value,
  );
}

function normalizeDirective(directive) {
  const properties = { indents: {}, revisions: [], comments: [], openComments: [], unknown: [] };
  const scoped = [];
  for (const clause of directive.clauses) {
    if (clause.paragraphId) {
      scoped.push(clause);
      continue;
    }
    switch (clause.type) {
      case "alignment":
        properties.alignment = clause.alignment;
        break;
      case "indent":
        properties.indents[clause.kind] = clause.inches;
        break;
      case "numbering":
        properties.numbering = { kind: "numbered", label: clause.label };
        break;
      case "bullet":
        properties.numbering = { kind: "bullet" };
        break;
      case "level":
        properties.level = clause.level;
        break;
      case "page-break":
        properties.pageBreak = true;
        if (clause.change) {
          properties.pageBreakChange = { change: clause.change, tags: [...clause.tags] };
          properties.revisions.push(clause);
        }
        break;
      case "section-break":
        properties.sectionBreak = true;
        break;
      case "empty":
        properties.empty = true;
        break;
      case "break-ins":
      case "break-del":
      case "fmt":
      case "rev":
        properties.revisions.push(clause);
        break;
      case "comments":
        properties.comments.push(...clause.comments);
        break;
      case "in":
        properties.openComments.push(...clause.comments);
        break;
      case "cells":
        properties.cells = clause;
        break;
      case "size":
        properties.fontSizePt = clause.points;
        break;
      case "cell-size":
        (properties.cellSizes ??= []).push({
          from: clause.from,
          to: clause.to,
          points: clause.points,
        });
        break;
      case "spacing":
        properties.spacing = { ...properties.spacing, ...clause.spacing };
        break;
      case "cell-format":
        (properties.cellSpacings ??= []).push({
          from: clause.from,
          to: clause.to,
          spacing: clause.spacing,
        });
        if (clause.points != null)
          (properties.cellSizes ??= []).push({
            from: clause.from,
            to: clause.to,
            points: clause.points,
          });
        break;
      case "widths":
        properties.columnWidthsIn = clause.inches;
        break;
      case "table-style":
        properties.tableStyle = clause.styleId;
        break;
      case "header-row":
        properties.headerRowRepeats = true;
        break;
      case "cant-split":
        properties.cantSplitRows = [...(properties.cantSplitRows || []), ...clause.rows];
        break;
      case "merged":
        properties.merges = [...(properties.merges || []), ...clause.merges];
        break;
      case "unknown":
        properties.unknown.push(clause.raw);
        break;
    }
  }
  directive.properties = properties;
  directive.scopedClauses = scoped;
  // Convenient presentation aliases; clauses remain the lossless authority.
  Object.assign(directive, properties);
  return directive;
}

/** Parse one ID-line comment. `null` means it is ordinary literal content. */
export function parseDirective(raw, options = {}) {
  const warnings = options.warnings || [];
  const range = options.range || {
    start: options.offset || 0,
    end: (options.offset || 0) + raw.length,
  };
  const inner = unwrapHtmlComment(raw);
  const content = inner.replace(/\s+/g, (run) => (run.includes("\n") ? " " : run));
  const base = { raw, content: inner, range, start: range.start, end: range.end, clauses: [] };
  let match;
  if ((match = content.match(/^page\s+(\d+)\s+of\s+(\d+)$/i))) {
    const page = Number(match[1]);
    const total = Number(match[2]);
    if (page < 1 || total < page)
      warn(
        warnings,
        "invalid-page-marker",
        `Page marker ${page} of ${total} is inconsistent.`,
        range,
      );
    return {
      ...base,
      type: "page",
      page,
      total,
      provenance: "source-marker",
      layoutVerified: false,
    };
  }
  match = content.match(
    new RegExp(`^((?:(${STORY})\\.)?p(\\d+))(?:-p(\\d+))?(?:(?:\\s*,\\s*|\\s+)([\\s\\S]*))?$`),
  );
  if (match) {
    const id = match[1];
    const story = match[2] || "body";
    const index = Number(match[3]);
    const endIndex = Number(match[4] ?? match[3]);
    const pieces = splitClauses(match[5] || "");
    let first = pieces.shift()?.trim() || "";
    let style = null;
    if (first && !looksLikeClause(first)) {
      const styleMatch = first.match(/^("(?:[^"\\]|\\.)*"|\S+)(?:\s+(\S[\s\S]*|))?$/);
      if (styleMatch) {
        style = styleMatch[1].startsWith('"')
          ? decodeLabel(styleMatch[1].slice(1, -1))
          : styleMatch[1];
        first = styleMatch[2] || "";
      }
    }
    const directive = {
      ...base,
      type: "paragraph",
      id,
      story,
      index,
      endIndex,
      canonicalId: `${story}:p:${index}`,
      style,
    };
    directive.clauses = [first, ...pieces]
      .filter((value) => value.trim())
      .map((value) => parseClause(value, { warnings, range, story }));
    if (endIndex < index)
      warn(
        warnings,
        "reversed-paragraph-range",
        `Paragraph range ${id}-p${endIndex} runs backwards.`,
        range,
      );
    if (endIndex !== index && !directive.clauses.some((clause) => clause.type === "empty"))
      warn(
        warnings,
        "paragraph-range-not-empty",
        "Paragraph ID ranges are defined for empty paragraphs; this range is preserved.",
        range,
      );
    return normalizeDirective(directive);
  }
  match = content.match(/^t(\d+)(?:\s+(\S[\s\S]*|))?$/);
  if (!match) return null;
  const pieces = splitClauses(match[2] || "");
  const first = pieces.shift()?.trim() || "";
  const dimensions = first.match(
    /^(?:(left|center|right|justify)\s+)?(\d+)\s*[x×]\s*(\d+)(?:\s+(\S[\s\S]*|))?$/i,
  );
  const directive = {
    ...base,
    type: "table",
    id: `t${match[1]}`,
    story: "body",
    index: Number(match[1]),
    canonicalId: `body:table:${match[1]}`,
  };
  if (dimensions) {
    directive.rows = Number(dimensions[2]);
    directive.columns = Number(dimensions[3]);
    if (dimensions[1])
      directive.clauses.push({
        type: "alignment",
        raw: dimensions[1],
        value: dimensions[1],
        alignment: dimensions[1],
      });
    if (dimensions[4]) pieces.unshift(dimensions[4]);
    if (!directive.rows || !directive.columns)
      warn(warnings, "invalid-table-dimensions", "Table dimensions must be positive.", range);
  } else if (first) pieces.unshift(first);
  directive.clauses.push(
    ...pieces
      .filter((value) => value.trim())
      .map((value) => parseClause(value, { warnings, range, story: "body" })),
  );
  return normalizeDirective(directive);
}

/**
 * Port of view_styles.rs::table_legend. Reads the `tables:` legend into a
 * null-prototype map keyed by style id: each entry has the spacing its `w:pPr`
 * gives cell paragraphs that Normal leaves to it (#124). A repeated id replaces
 * the whole entry, as BTreeMap::insert does. A clause the writer reads as part
 * of an entry stays in it; any other starts the next style.
 * @param {unknown} raw
 */
export function parseTableLegend(raw) {
  const out = Object.create(null);
  if (typeof raw !== "string") return out;
  let rest = rustTrim(raw);
  while (true) {
    const entry = tableStyleEntry(rest);
    if (!entry) break;
    const [[id, look], next] = entry;
    if (!own(out, FIRST_TABLE_ID)) Object.defineProperty(out, FIRST_TABLE_ID, { value: id });
    setOwn(out, id, { styleId: id, ...look });
    rest = next;
  }
  return out;
}

/** True when a string holds an unpaired UTF-16 surrogate, which serde_json refuses. */
function hasLoneSurrogate(value) {
  for (let at = 0; at < value.length; at++) {
    const unit = value.charCodeAt(at);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = value.charCodeAt(at + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return true;
      at++;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) return true;
  }
  return false;
}

/** Port of view_styles.rs::unquote. A YAML scalar as the legend prints it: plain, or a JSON string. */
function unquote(value) {
  if (value.startsWith('"')) {
    try {
      const parsed = JSON.parse(value);
      return typeof parsed === "string" && !hasLoneSurrogate(parsed) ? parsed : null;
    } catch {
      return null;
    }
  }
  return value;
}

/** Port of view_styles.rs::without_comment: only two or more spaces make `#` a comment. */
function withoutComment(line) {
  let quoted = false;
  let escaped = false;
  let spaces = 0;
  for (let at = 0; at < line.length; at++) {
    const c = line[at];
    if (escaped) escaped = false;
    else if (quoted && c === "\\") escaped = true;
    else if (c === '"') quoted = !quoted;
    else if (c === "#" && spaces >= 2 && !quoted) return line.slice(0, at);
    spaces = c === " " ? spaces + 1 : 0;
  }
  return line;
}

/**
 * Port of view_styles.rs::legend_line. The `tables:`/`table:` value is read
 * from the raw YAML line, not from YAML.parse's scalar: ` #FF0000` has only
 * one preceding space, so Rust reads it as a colour, not a comment.
 */
function legendLineFromYaml(yaml, key) {
  let inside = false;
  for (const line of String(yaml ?? "").split(/\r?\n/)) {
    if (!line.startsWith(" ")) {
      inside = rustTrimEnd(line) === "styles:";
      continue;
    }
    if (!inside) continue;
    const value = rustTrim(withoutComment(line));
    if (!value.startsWith(key)) continue;
    const read = unquote(rustTrim(value.slice(key.length)));
    if (read !== null) return read;
  }
  return null;
}

/** Port of view_styles.rs::take_clause. First `", "`-separated clause, a quoted one whole (`"` only), and what follows. */
function takeClause(value) {
  let quoted = false;
  let escaped = false;
  for (let i = 0; i < value.length; i++) {
    const c = value[i];
    if (escaped) escaped = false;
    else if (c === "\\" && quoted) escaped = true;
    else if (c === '"') quoted = !quoted;
    else if (c === "," && !quoted && value[i + 1] === " ")
      return [value.slice(0, i), value.slice(i + 2)];
  }
  return [value, ""];
}

const TABLE_BORDER_SIDES = ["top", "left", "bottom", "right", "insideH", "insideV"];

/** Port of view_styles.rs::border_sides and its canonical form. `borders ...` clause as a canonical string, or null. */
function borderSidesClause(clause) {
  if (!clause.startsWith("borders ")) return null;
  const tokens = clause.slice(8).split(" ");
  const sides = [];
  let at = 0;
  while (at < tokens.length) {
    const side = tokens[at++];
    if (!TABLE_BORDER_SIDES.includes(side) || sides.some((s) => s.side === side)) return null;
    const val = tokens[at++];
    if (!val || !/^[a-zA-Z0-9]+$/.test(val)) return null;
    const border = { side, val, size: null, color: null, space: null };
    while (at < tokens.length && !TABLE_BORDER_SIDES.includes(tokens[at])) {
      const token = tokens[at++];
      // A zero size is still a parsed size (#128): `0pt` prints as `0pt`.
      const sizeMatch =
        border.size == null && /^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)pt$/.exec(token);
      if (sizeMatch) {
        const pt = Number(sizeMatch[1]);
        if (!(pt >= 0 && pt <= 255)) return null;
        border.size = Math.round(pt * 8);
      } else if (!border.color && /^#[a-fA-F0-9]{6}$/.test(token)) {
        border.color = token.slice(1);
      } else if (token === "space" && border.space == null) {
        const spaceToken = tokens[at++];
        const spaceMatch = /^([+]?\d+)pt$/.exec(spaceToken || "");
        if (!spaceMatch) return null;
        const space = Number(spaceMatch[1]);
        if (!(space <= 4294967295)) return null;
        border.space = space;
      } else return null;
    }
    sides.push(border);
  }
  if (sides.length === 0) return null;
  return `borders ${sides
    .map((s) => {
      let out = `${s.side} ${s.val}`;
      if (s.size != null) out += ` ${borderPoints(s.size)}`;
      if (s.color != null) out += ` #${s.color}`;
      if (s.space != null) out += ` space ${s.space}pt`;
      return out;
    })
    .join(" ")}`;
}

/** Eighths of a point as Rust's `format!("{pt:.2}")` prints them. An exact
 * half rounds to even: `0.125pt` is `0.12pt`, `0.375pt` is `0.38pt` (#128).
 * Sizes parsed from a legend are whole eighths, so integer arithmetic is the
 * exact binary value Rust rounds, unlike JS `toFixed`'s half-away rule. */
function borderPoints(eighths) {
  let hundredths = (eighths * 25) / 2;
  if (!Number.isInteger(hundredths)) {
    const below = Math.floor(hundredths);
    hundredths = below % 2 === 0 ? below : below + 1;
  }
  return `${hundredths / 100}pt`;
}

/** Port of view_styles.rs::table_style_entry border/name/cell parsing. One entry and the rest of the line. */
function tableStyleEntry(value) {
  let rest = value;
  let id;
  for (;;) {
    const [clause, next] = takeClause(rest);
    rest = next;
    const unquoted = unquote(rustTrim(clause));
    if (unquoted == null || unquoted === "") {
      if (rest === "") return null;
      continue;
    }
    // A cell-paragraphs clause belongs to a style entry; at the front, with no
    // style id, it is dropped and never becomes a style id (R2-F2).
    if (unquoted.startsWith("cell paragraphs ")) {
      if (rest === "") return null;
      continue;
    }
    id = unquoted;
    break;
  }
  let border = null;
  let name = null;
  let cells = null;
  while (rest !== "") {
    const [clause, next] = takeClause(rest);
    if (rustTrim(clause) === "") {
      rest = next;
      continue;
    }
    const borderAll = clause.startsWith("all borders ")
      ? /^all borders ([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)pt$/.exec(clause)
      : null;
    if (border == null && borderAll) {
      const pt = Number(borderAll[1]);
      if (pt >= 0.25 && pt <= 6) {
        border = `all borders ${borderPoints(Math.round(pt * 8))}`;
        rest = next;
        continue;
      }
    }
    if (border == null) {
      const sides = borderSidesClause(clause);
      if (sides) {
        border = sides;
        rest = next;
        continue;
      }
    }
    if (name == null && clause.startsWith("named ")) {
      const named = unquote(rustTrim(clause.slice(6)));
      if (named != null) {
        name = named;
        rest = next;
        continue;
      }
    }
    if (clause.startsWith("cell paragraphs ")) {
      // A cell-paragraphs clause is consumed whole: malformed, duplicated, or
      // repeated, it is dropped and never becomes a style id (R2-F1/F2).
      if (cells == null) {
        // A table legend's `cell paragraphs` words are the typed values the
        // engine stores, with Rust's `points` rounding and no `contextual`.
        const spacing = cellSpacingAttrs(clause.slice(16));
        if (spacing) cells = spacing;
      }
      rest = next;
      continue;
    }
    if (clause !== "borders vary") {
      const look = {};
      if (border != null) look.border = border;
      if (name != null) look.name = name;
      if (cells != null) look.cellSpacing = cells;
      return [[id, look], rest];
    }
    rest = next;
  }
  const look = {};
  if (border != null) look.border = border;
  if (name != null) look.name = name;
  if (cells != null) look.cellSpacing = cells;
  return [[id, look], ""];
}

/**
 * The singular `table:` line reads one entry, as `view_styles.rs::table_style`
 * does: a second id on the same line is not another legend entry, and a
 * repeated id does not replace the first (#128 review finding 3).
 */
function firstTableStyleEntry(raw) {
  if (typeof raw !== "string") return null;
  const entry = tableStyleEntry(rustTrim(raw));
  return entry ? { id: entry[0][0], look: entry[0][1] } : null;
}

function parsePage(raw, warnings, path = "page", inherited = false) {
  const page = {
    raw: raw ?? null,
    size: "Letter",
    orientation: "portrait",
    widthIn: 8.5,
    heightIn: 11,
    margins: { top: 1, right: 1, bottom: 1, left: 1 },
    headerIn: 0.5,
    footerIn: 0.5,
    clauses: [],
    unknown: [],
    origin: raw == null ? (inherited ? "source-document" : "default") : "header",
  };
  if (raw == null) return page;
  if (mapping(raw)) {
    const geometry = resolvePageGeometry({ metadata: { page: { raw } } });
    for (const message of geometry.warnings)
      warn(warnings, "unsupported-page-value", message, undefined, raw);
    page.widthIn = geometry.page.widthPx / 96;
    page.heightIn = geometry.page.heightPx / 96;
    page.orientation = geometry.label.endsWith("landscape") ? "landscape" : "portrait";
    page.size = geometry.label.replace(/ (portrait|landscape)$/, "");
    for (const side of ["top", "right", "bottom", "left"])
      page.margins[side] = geometry.margins[side + "Px"] / 96;
    return page;
  }
  if (typeof raw !== "string") {
    page.unknown.push(raw);
    warn(
      warnings,
      "unsupported-page-value",
      `${path} must be a Jubarte page legend string; its original value is preserved.`,
      undefined,
      raw,
    );
    return page;
  }
  // A tracked change follows the current setup: `; was: <earlier>; fmt <tags>` (#132).
  const [current, ...tracked] = splitClauses(raw, ";");
  for (const part of tracked) {
    const value = part.trim();
    if (value.startsWith("was: ")) page.was = value.slice(5);
    else if (value.startsWith("fmt ")) page.change = value.slice(4);
    else {
      page.unknown.push(part);
      warn(warnings, "unknown-page-clause", `Unrecognized ${path} clause is preserved: ${value}`);
    }
  }
  for (const original of splitClauses(current ?? "")) {
    const value = original.trim();
    let match;
    let clause;
    if ((match = value.match(/^(Letter|A4)(?:\s+(portrait|landscape))?$/i))) {
      page.size = match[1].toLowerCase() === "a4" ? "A4" : "Letter";
      if (match[2]) page.orientation = match[2].toLowerCase();
      clause = { type: "size", size: page.size, orientation: page.orientation };
    } else if (/^(portrait|landscape)$/i.test(value)) {
      page.orientation = value.toLowerCase();
      clause = { type: "orientation", orientation: page.orientation };
    } else if ((match = value.match(/^margins\s+((?:\d+(?:\.\d*)?|\.\d+))in$/i))) {
      const inches = Number(match[1]);
      page.margins = { top: inches, right: inches, bottom: inches, left: inches };
      clause = { type: "margins", inches };
    } else if (
      (match = value.match(
        /^(top|bottom|left|right)(?:\s+margin)?\s+((?:\d+(?:\.\d*)?|\.\d+))in$/i,
      ))
    ) {
      page.margins[match[1].toLowerCase()] = Number(match[2]);
      clause = { type: "margin", edge: match[1].toLowerCase(), inches: Number(match[2]) };
    } else if (
      (match = value.match(/^(header\/footer|header|footer)\s+((?:\d+(?:\.\d*)?|\.\d+))in$/i))
    ) {
      if (match[1].toLowerCase().includes("header")) page.headerIn = Number(match[2]);
      if (match[1].toLowerCase().includes("footer")) page.footerIn = Number(match[2]);
      clause = { type: "distance", target: match[1].toLowerCase(), inches: Number(match[2]) };
    } else {
      page.unknown.push(original);
      clause = { type: "unknown" };
      warn(warnings, "unknown-page-clause", `Unrecognized ${path} clause is preserved: ${value}`);
    }
    page.clauses.push({ raw: original, ...clause });
  }
  const sizes = page.size === "A4" ? [210 / 25.4, 297 / 25.4] : [8.5, 11];
  [page.widthIn, page.heightIn] = page.orientation === "landscape" ? sizes.reverse() : sizes;
  return page;
}

function parseStyle(raw, key, warnings) {
  const style = {
    raw,
    key,
    styleId: /^#{1,6}$/.test(key) ? `Heading${key.length}` : key === "table" ? "TableGrid" : key,
    clauses: [],
    unknown: [],
  };
  if (typeof raw !== "string") {
    style.unknown.push(raw);
    warn(
      warnings,
      "unsupported-style-value",
      `Style ${key} must be a legend string; its original value is preserved.`,
    );
    return style;
  }
  const segments = splitClauses(raw);
  for (let i = 0; i < segments.length; i++) {
    const original = segments[i];
    const value = original.trim();
    let match;
    let clause;
    if (ALIGNMENTS.includes(value)) {
      style.alignment = value;
      clause = { type: "alignment", alignment: value };
    } else if ((match = value.match(/^(before|after)\s+((?:\d+(?:\.\d*)?|\.\d+))pt$/))) {
      const pt = rounded(Number(match[2]), 20);
      style[`${match[1]}Pt`] = pt;
      clause = { type: "spacing", side: match[1], points: pt };
    } else if ((match = value.match(/^line\s+((?:\d+(?:\.\d*)?|\.\d+))$/))) {
      const multiple = rounded(Number(match[1]), 240);
      style.lineHeight = multiple;
      clause = { type: "line-height", multiple };
    } else if (["keep-next", "keep-lines", "page-break-before"].includes(value)) {
      style[value.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = true;
      clause = { type: value };
    }
    // A style's own indents (#96): `indent` is w:ind's left, `right Xin` its right (`right` alone is the alignment).
    else if (
      (match = value.match(
        /^(indent|right|first-line|hanging)\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+))in$/,
      ))
    ) {
      const kind = match[1] === "indent" ? "left" : match[1];
      style.indents = { ...style.indents, [kind]: Number(match[2]) };
      clause = { type: "indent", kind, inches: Number(match[2]) };
    } else if ((match = value.match(/^line\s+((?:\d+(?:\.\d*)?|\.\d+))pt\s+(exact|atLeast)$/))) {
      const pt = rounded(Number(match[1]), 20);
      style.line = { rule: match[2], points: pt };
      clause = { type: "line-height", rule: match[2], points: pt };
    } else if (value === "contextual spacing") {
      style.contextualSpacing = true;
      clause = { type: "contextual-spacing" };
    } else if ((match = value.match(/^all borders\s+((?:\d+(?:\.\d*)?|\.\d+))pt$/))) {
      style.borders = { allPt: Number(match[1]) };
      clause = { type: "borders", points: Number(match[1]) };
    } else if ((match = splitPointSize(value))) {
      const fontWords = match[1].split(/\s+/);
      // `underline-double` names a w:u kind other than single; `dstrike` is the double strike (#96).
      const marks = fontWords.filter(
        (word) =>
          ["bold", "italic", "underline", "strike", "dstrike"].includes(word) ||
          /^underline-[A-Za-z]+$/.test(word),
      );
      const family = fontWords.filter((word) => !marks.includes(word)).join(" ");
      if (family) style.fontFamily = family;
      style.fontSizePt = Number(match[2]);
      for (const mark of marks) {
        const kind = mark.match(/^underline-(.+)$/)?.[1];
        if (kind) {
          style.underline = true;
          style.underlineKind = kind;
        } else style[mark] = true;
      }
      clause = { type: "font", fontFamily: family, fontSizePt: style.fontSizePt, marks };
    } else if (i === 0 && !/\s/.test(value) && value) {
      style.styleId = value;
      clause = { type: "style-id", styleId: value };
    } else {
      style.unknown.push(original);
      clause = { type: "unknown" };
      warn(
        warnings,
        "unknown-style-clause",
        `Unrecognized style ${key} clause is preserved: ${value}`,
      );
    }
    style.clauses.push({ raw: original, ...clause });
  }
  return style;
}

function parseStories(raw, warnings, path) {
  if (raw == null) return {};
  if (!mapping(raw)) {
    warn(
      warnings,
      "unsupported-story-value",
      `${path} must be a mapping; its original value is preserved.`,
    );
    return { unparsed: { raw, unknown: true } };
  }
  return Object.fromEntries(
    Object.entries(raw).map(([kind, value]) => {
      if (value === "none" || value === null)
        return [kind, { raw: value, none: true, kind, fields: [] }];
      if (!mapping(value)) {
        warn(
          warnings,
          "unsupported-story-entry",
          `${path}.${kind} must be 'none' or a mapping; its original value is preserved.`,
        );
        return [kind, { raw: value, kind, unknown: true, fields: [] }];
      }
      const result = {
        raw: value,
        kind,
        id: value.id ?? null,
        text: value.text ?? "",
        alignment:
          value.alignment ?? value.align ?? ALIGNMENTS.find((align) => own(value, align)) ?? "left",
        inactive: own(value, "inactive") ? value.inactive !== false : false,
        fields: [],
        unknown: {},
      };
      if (typeof result.text === "string")
        result.fields = [...result.text.matchAll(/\{(PAGE|NUMPAGES|DATE)\}/g)].map((match) => ({
          type: match[1],
          raw: match[0],
          start: match.index,
          end: match.index + match[0].length,
        }));
      for (const [field, fieldValue] of Object.entries(value)) {
        if (!["id", "text", "alignment", "align", "inactive", ...ALIGNMENTS].includes(field)) {
          setOwn(result.unknown, field, fieldValue);
          warn(
            warnings,
            "unknown-story-field",
            `Unrecognized ${path}.${kind} field is preserved: ${field}`,
          );
        }
      }
      return [kind, result];
    }),
  );
}

function parseSections(raw, warnings, source) {
  if (raw == null) return {};
  if (!mapping(raw)) {
    warn(
      warnings,
      "unsupported-sections-value",
      "sections must be a mapping; its original value is preserved.",
    );
    return { unparsed: { raw } };
  }
  return Object.fromEntries(
    Object.entries(raw).map(([id, value]) => {
      const section = { id, raw: value, paragraphRanges: [], unknown: {} };
      if (!mapping(value)) {
        warn(
          warnings,
          "unsupported-section-value",
          `Section ${id} must be a mapping; its original value is preserved.`,
        );
        return [id, section];
      }
      for (const [key, entry] of Object.entries(value)) {
        const range = paragraphRange(key);
        if (range && entry === null) section.paragraphRanges.push(range);
        else if (key === "page")
          section.page = parsePage(entry, warnings, `sections.${id}.page`, !!source);
        else if (key === "headers" || key === "footers")
          section[key] = parseStories(entry, warnings, `sections.${id}.${key}`);
        else if (key === "range" && typeof entry === "string" && paragraphRange(entry))
          section.paragraphRanges.push(paragraphRange(entry));
        else {
          setOwn(section.unknown, key, entry);
          warn(
            warnings,
            "unknown-section-field",
            `Unrecognized section ${id} field is preserved: ${key}`,
          );
        }
      }
      return [id, section];
    }),
  );
}

function readAuthors(raw, yamlDocument, warnings) {
  if (raw == null) return {};
  if (!mapping(raw)) {
    warn(
      warnings,
      "unsupported-authors-value",
      "authors must be a mapping; its original value is preserved.",
    );
    return {};
  }
  return Object.fromEntries(
    Object.entries(raw).map(([handle, value]) => {
      const node = yamlDocument?.getIn(["authors", handle], true);
      const comment = node?.comment?.trim() || "";
      const name =
        typeof value === "string" ? value : mapping(value) ? (value.name ?? handle) : String(value);
      const dates = [
        ...new Set(
          (comment.match(DATE_PATTERN) || []).concat(
            mapping(value) && value.date ? String(value.date) : [],
          ),
        ),
      ];
      return [
        handle,
        {
          handle,
          name,
          raw: value,
          comment,
          documentOwner: handle === "document_owner",
          timestamps: dates,
          singleTimestamp: dates.length === 1 ? dates[0] : null,
        },
      ];
    }),
  );
}

function normalizeMetadata(data, yamlDocument, options, warnings, agentView, yamlText) {
  const source = typeof data.source === "string" ? data.source : null;
  const authorDetails = readAuthors(data.authors, yamlDocument, warnings);
  const eligibleAuthors = Object.values(authorDetails).filter((author) => !author.documentOwner);
  const selectedAuthor = eligibleAuthors.length === 1 ? eligibleAuthors[0] : null;
  const nowValue = options.conversionTime ?? options.now ?? new Date().toISOString();
  const validDate = new Date(nowValue);
  const conversionTime = Number.isNaN(validDate.getTime()) ? null : validDate.toISOString();
  const defaultDate = options.date ?? selectedAuthor?.singleTimestamp ?? conversionTime;
  const defaultAuthor =
    options.author ?? options.planAuthor ?? selectedAuthor?.name ?? "Modified User";
  const dateSource = options.date
    ? "option"
    : selectedAuthor?.singleTimestamp
      ? "author"
      : "conversion-time";
  const unknown = Object.fromEntries(
    Object.entries(data).filter(([key]) => !KNOWN_HEADER_KEYS.has(key)),
  );
  for (const key of Object.keys(unknown))
    warn(warnings, "unknown-frontmatter-key", `Unrecognized YAML field is preserved: ${key}`);
  if (agentView && dateSource === "conversion-time")
    warn(
      warnings,
      "missing-revision-date",
      "A revision without its own or its author’s single timestamp falls back to the conversion time in UTC.",
    );
  if (!conversionTime)
    warn(
      warnings,
      "invalid-conversion-time",
      "The supplied conversion time is invalid; the unresolved date is preserved.",
    );
  const styles = {
    Normal: {
      raw: null,
      key: "Normal",
      styleId: "Normal",
      fontFamily: "Calibri",
      fontSizePt: 11,
      clauses: [],
      unknown: [],
      origin: source ? "source-document" : "default",
    },
  };
  if (data.styles != null && !mapping(data.styles))
    warn(
      warnings,
      "unsupported-styles-value",
      "styles must be a mapping; its original value is preserved.",
    );
  else
    for (const [key, value] of Object.entries(data.styles || {}))
      setOwn(styles, key, {
        ...(key === "Normal" ? styles.Normal : {}),
        ...parseStyle(value, key, warnings),
        origin: "header",
      });
  // Rust reads both legends from the raw YAML lines: a `#RRGGBB` colour with
  // one preceding space is not a YAML comment, and the first id is the one a
  // table without its own style takes (#124, #128).
  const tableLegend = parseTableLegend(legendLineFromYaml(yamlText, "tables: "));
  const singularStyle = firstTableStyleEntry(legendLineFromYaml(yamlText, "table: "));
  const tableStyles = Object.create(null);
  for (const [key, value] of Object.entries(tableLegend)) setOwn(tableStyles, key, value);
  if (singularStyle)
    setOwn(tableStyles, singularStyle.id, { styleId: singularStyle.id, ...singularStyle.look });
  return {
    ...data,
    raw: data,
    source,
    page: parsePage(data.page, warnings, "page", !!source),
    styles,
    // The `table:` legend's first named id; integer-like ids keep their place.
    tableStyle: singularStyle?.id ?? null,
    tableStyles,
    headers: parseStories(data.headers, warnings, "headers"),
    footers: parseStories(data.footers, warnings, "footers"),
    sections: parseSections(data.sections, warnings, source),
    authors: mapping(data.authors) ? data.authors : {},
    authorDetails,
    defaults: {
      documentOwner: authorDetails.document_owner?.name ?? "Original User",
      author: defaultAuthor,
      authorHandle:
        options.author || options.planAuthor
          ? (eligibleAuthors.find((author) => author.name === defaultAuthor)?.handle ?? null)
          : (selectedAuthor?.handle ?? null),
      date: defaultDate,
      dateSource,
      conversionTime,
      inheritedFromSource: !!source,
      resolutionOrder: [
        "source-by-id",
        "note-author-and-timestamp",
        "author-single-timestamp",
        "sole-non-owner-author",
        "Modified User",
      ],
      missingDatePolicy: "conversion-time-UTC-with-warning",
    },
    sourceContract: { path: source, inheritUnspecifiedById: !!source, sourceLoaded: false },
    unknown,
    capabilities: {
      metadataParsed: true,
      sourceDocumentLoaded: false,
      docxGenerated: false,
      layoutCalculated: false,
    },
  };
}

function assertAcyclic(value, active = new Set(), completed = new Set()) {
  if (value === null || typeof value !== "object" || completed.has(value)) return;
  if (active.has(value))
    throw new Error("Recursive YAML aliases are not supported; the source is left literal.");
  active.add(value);
  for (const child of Object.values(value)) assertAcyclic(child, active, completed);
  active.delete(value);
  completed.add(value);
}

/**
 * The header with each top-level value YAML refuses written as a quoted
 * string, or null when nothing was rewritten. jubarte 0.20.0 writes some
 * values with a second `: ` in them (`page: A4; was: Letter; fmt r227 @ASR`),
 * which plain YAML reads as a nested mapping. Only values are rewritten,
 * never the `view` key, so a broken view still leaves the source literal.
 */
function quotedValues(yaml) {
  let changed = false;
  const lines = yaml.split("\n").map((line) => {
    const match = line.match(/^([A-Za-z_][\w-]*):[ \t]+(\S.*?)\r?$/);
    if (!match || match[1] === "view") return line;
    let [, key, rest] = match;
    if (/^["'[{|>&*!]/.test(rest)) return line;
    const hash = rest.search(/[ \t]#/);
    const value = (hash < 0 ? rest : rest.slice(0, hash)).trimEnd();
    const comment = hash < 0 ? "" : rest.slice(hash);
    if (!YAML.parseDocument(`${key}: ${value}`).errors.length) return line;
    changed = true;
    return `${key}: ${JSON.stringify(value)}${comment}`;
  });
  return changed ? lines.join("\n") : null;
}

function frontmatterAtStart(source, warnings) {
  const opening = source.match(/^(?:\uFEFF)?---[ \t]*\r?\n/);
  if (!opening) return null;
  const closingPattern = /^(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/gm;
  closingPattern.lastIndex = opening[0].length;
  const closing = closingPattern.exec(source);
  if (!closing) {
    warn(
      warnings,
      "unclosed-frontmatter",
      "An opening YAML fence has no closing fence; the source is left literal.",
    );
    return null;
  }
  const range = { start: 0, end: closing.index + closing[0].length };
  const yaml = source.slice(opening[0].length, closing.index);
  let document;
  let data;
  let valid;
  try {
    document = YAML.parseDocument(yaml, {
      keepSourceTokens: true,
      uniqueKeys: true,
      prettyErrors: false,
    });
    const repaired = document.errors.length ? quotedValues(yaml) : null;
    if (repaired !== null) {
      const second = YAML.parseDocument(repaired, {
        keepSourceTokens: true,
        uniqueKeys: true,
        prettyErrors: false,
      });
      if (!second.errors.length) {
        document = second;
        warn(
          warnings,
          "yaml-repaired",
          "A header value that is not valid YAML was read as text.",
          range,
        );
      }
    }
    for (const problem of [...document.errors, ...document.warnings]) {
      const position = problem.pos
        ? { start: opening[0].length + problem.pos[0], end: opening[0].length + problem.pos[1] }
        : range;
      warn(
        warnings,
        document.errors.includes(problem) ? "yaml-error" : "yaml-warning",
        problem.message,
        position,
      );
    }
    valid = document.errors.length === 0;
    if (valid) {
      data = document.toJS({ maxAliasCount: 50 });
      assertAcyclic(data);
    }
    if (data == null) data = {};
    if (valid && !mapping(data)) {
      valid = false;
      warn(
        warnings,
        "frontmatter-not-mapping",
        "YAML frontmatter must be a mapping; the source is left literal.",
        range,
      );
    }
  } catch (error) {
    valid = false;
    warn(warnings, "yaml-error", `YAML frontmatter could not be read: ${error.message}`, range);
  }
  return {
    raw: source.slice(0, range.end),
    yaml,
    range,
    data: valid ? data : null,
    valid,
    document,
  };
}

export function fencedCodeRanges(body) {
  const ranges = [];
  const visit = (node) => {
    if (node.type === "code")
      ranges.push({ start: node.position.start.offset, end: node.position.end.offset });
    else for (const child of node.children || []) visit(child);
  };
  visit(fromMarkdown(body));
  return ranges;
}

/**
 * Parse YAML in any header. Interpret ID lines only when YAML contains `view:`.
 * Removed syntax is padded rather than trimmed so downstream source positions
 * still refer to the user's original document. Invalid YAML stays literal.
 */
export function parseDocumentMetadata(source, options = {}) {
  if (typeof source !== "string") throw new TypeError("parseDocumentMetadata expects a string");
  const warnings = [];
  const parsedFrontmatter = frontmatterAtStart(source, warnings);
  const data = parsedFrontmatter?.valid ? parsedFrontmatter.data : {};
  const agentView = !!parsedFrontmatter?.valid && own(data, "view");
  const metadata = normalizeMetadata(
    data,
    parsedFrontmatter?.document,
    options,
    warnings,
    agentView,
    parsedFrontmatter?.yaml,
  );
  let body = parsedFrontmatter?.valid
    ? blank(parsedFrontmatter.raw) + source.slice(parsedFrontmatter.range.end)
    : source;
  const directives = [];
  if (agentView) {
    const codeRanges = fencedCodeRanges(body);
    // A directive occupies its own line (or multiline comment). Never cross
    // the first closer: adjacent comments such as <!-- p0 --><!-- p1 -->
    // remain literal in full, as does a comment followed by other text.
    const commentPattern = /^ {0,3}<!--(?:(?!-->)[\s\S])*-->[ \t]*(?=\r?$)/gm;
    const replacements = [];
    for (const match of body.matchAll(commentPattern)) {
      const range = { start: match.index, end: match.index + match[0].length };
      if (codeRanges.some((code) => range.start >= code.start && range.start < code.end)) continue;
      const directive = parseDirective(match[0], { range, warnings });
      if (!directive) continue;
      directives.push(directive);
      replacements.push(range);
    }
    const duplicates = duplicateDirectiveFlags(directives);
    duplicates.forEach((duplicate, i) => {
      if (duplicate)
        warn(
          warnings,
          "duplicate-directive-id",
          `Repeated or overlapping ID ${directives[i].id} is preserved.`,
          replacements[i],
        );
    });
    const chunks = [];
    let cursor = 0;
    for (const { start, end } of replacements) {
      chunks.push(body.slice(cursor, start), blank(body.slice(start, end)));
      cursor = end;
    }
    chunks.push(body.slice(cursor));
    body = chunks.join("");
  }
  const frontmatter = parsedFrontmatter
    ? Object.fromEntries(Object.entries(parsedFrontmatter).filter(([key]) => key !== "document"))
    : null;
  return { body, frontmatter, metadata, directives, warnings, agentView };
}

/** Offline coordinate compression keeps interval duplicate checks O(n log n).
 * Query before insertion: only earlier directives can duplicate this one;
 * a paragraph's own interval must never produce a duplicate warning.
 */
export function duplicateDirectiveFlags(items) {
  const stories = new Map(),
    tables = new Set();
  for (const d of items)
    if (d.type === "paragraph") {
      if (!stories.has(d.story)) stories.set(d.story, { starts: [], tree: [] });
      stories.get(d.story).starts.push(d.index);
    }
  for (const state of stories.values()) {
    state.starts = [...new Set(state.starts)].sort((a, b) => a - b);
    state.tree = Array(state.starts.length + 1).fill(-Infinity);
  }
  const bound = (xs, x, inclusive) => {
    let lo = 0,
      hi = xs.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (xs[mid] < x || (inclusive && xs[mid] === x)) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  };
  return items.map((d) => {
    if (d.type === "table") {
      const duplicate = tables.has(d.id);
      tables.add(d.id);
      return duplicate;
    }
    if (d.type !== "paragraph") return false;
    const { starts, tree } = stories.get(d.story),
      start = d.index,
      end = d.endIndex;
    let max = -Infinity;
    for (let i = bound(starts, end, true); i > 0; i -= i & -i) max = Math.max(max, tree[i]);
    for (let i = bound(starts, start, false) + 1; i < tree.length; i += i & -i)
      tree[i] = Math.max(tree[i], end);
    return max >= start;
  });
}
