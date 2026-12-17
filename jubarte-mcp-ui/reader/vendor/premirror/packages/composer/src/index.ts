// SPDX-FileCopyrightText: 2026 Sam Willis
//
// SPDX-License-Identifier: MIT

import { layoutNextLine, prepareWithSegments } from "@chenglou/pretext";
import type {
  BandObstacle,
  BlockFragment,
  BlockSnapshot,
  BreakReason,
  ComposeMetrics,
  FrameLayout,
  Interval,
  LayoutInput,
  LayoutOutput,
  LayoutPoint,
  LineBox,
  MappingIndex,
  MeasuredDocumentSnapshot,
  PageLayout,
  PlacedRun,
  Rect,
  StyledRun,
} from "@premirror/core";
import { DEFAULT_LAYOUT_POLICIES } from "@premirror/core";

const UNBOUNDED_WIDTH = 1_000_000_000;
// FIFO bounds cap retained candidate strings across document lifetimes.
const pretextWidthCache = new Map<string, number>();
let cachedCodeUnits = 0;
const CACHE_ENTRIES = 1024,
  CACHE_CODE_UNITS = 1048576;
/** Measurement cache diagnostics; sizes exclude the measurement backend itself. */
export function measurementCacheUsage() {
  return {
    entries: pretextWidthCache.size,
    codeUnits: [...pretextWidthCache.keys()].reduce((n, key) => n + key.length, 0),
  };
}

function widthByPretext(text: string, font: string): number | null {
  const key = `${font}\n${text}`;
  const cached = pretextWidthCache.get(key);
  if (cached !== undefined) return cached;
  try {
    const prepared = prepareWithSegments(text, font, { whiteSpace: "pre-wrap" });
    const line = layoutNextLine(prepared, { segmentIndex: 0, graphemeIndex: 0 }, UNBOUNDED_WIDTH);
    if (!line && text.length > 0) {
      return null;
    }
    const width = Math.max(0, line?.width ?? 0);
    if (key.length <= CACHE_CODE_UNITS) {
      while (
        pretextWidthCache.size >= CACHE_ENTRIES ||
        cachedCodeUnits + key.length > CACHE_CODE_UNITS
      ) {
        const oldest = pretextWidthCache.keys().next().value!;
        cachedCodeUnits -= oldest.length;
        pretextWidthCache.delete(oldest);
      }
      pretextWidthCache.set(key, width);
      cachedCodeUnits += key.length;
    }
    return width;
  } catch {
    return null;
  }
}

/** Measure a position within a placed run using the same font backend as layout. */
export function placedRunXAt(run: PlacedRun, pos: number): number {
  const fraction = Math.max(
    0,
    Math.min(1, (pos - run.pmRange.from) / Math.max(1, run.pmRange.to - run.pmRange.from)),
  );
  if (fraction === 0) return run.x;
  if (fraction === 1) return run.x + run.width;
  const offset = Math.round(fraction * run.text.length);
  const whole = widthByPretext(run.text, run.font);
  const prefix = widthByPretext(run.text.slice(0, offset), run.font);
  const advance = whole !== null && whole > 0 && prefix !== null ? prefix / whole : fraction;
  return run.x + run.width * Math.max(0, Math.min(1, advance));
}

function nowMs(): number {
  const perf = (globalThis as { performance?: { now(): number } }).performance;
  return perf && typeof perf.now === "function" ? perf.now() : Date.now();
}

// -----------------------------------------------------------------------------
// Policy resolution
// -----------------------------------------------------------------------------

type ResolvedPolicies = {
  widowLinesMin: number;
  orphanLinesMin: number;
  keepWithNextEnabled: boolean;
  minSlotWidthPx: number;
  slotSelectionPolicy: "single_slot_flow" | "multi_slot_fill";
};

function resolvePolicies(input: LayoutInput): ResolvedPolicies {
  const p = input.policies;
  // M1: `multi_slot_fill` is contract-compatible but uses the same leftmost slot as `single_slot_flow`.
  return {
    widowLinesMin: p.widowLinesMin ?? DEFAULT_LAYOUT_POLICIES.widowLinesMin ?? 2,
    orphanLinesMin: p.orphanLinesMin ?? DEFAULT_LAYOUT_POLICIES.orphanLinesMin ?? 2,
    keepWithNextEnabled:
      p.keepWithNextEnabled ?? DEFAULT_LAYOUT_POLICIES.keepWithNextEnabled ?? true,
    minSlotWidthPx: p.minSlotWidthPx ?? DEFAULT_LAYOUT_POLICIES.minSlotWidthPx ?? 48,
    slotSelectionPolicy: p.slotSelectionPolicy ?? "single_slot_flow",
  };
}

// -----------------------------------------------------------------------------
// Run width (prepared.widthPx contract + deterministic fallback)
// -----------------------------------------------------------------------------

function readWidthFromPrepared(prepared: unknown): number | null {
  if (prepared && typeof prepared === "object" && "widthPx" in prepared) {
    const w = (prepared as { widthPx: unknown }).widthPx;
    if (typeof w === "number" && Number.isFinite(w)) return w;
  }
  return null;
}

function runWidthPx(run: StyledRun, measured: MeasuredDocumentSnapshot["measuredRuns"]): number {
  const m = measured[run.id];
  const w = m ? readWidthFromPrepared(m.prepared) : null;
  // prepared.widthPx is for the full measured run; only use it when lengths match.
  if (
    w !== null &&
    m &&
    typeof m.textLength === "number" &&
    m.textLength > 0 &&
    run.text.length === m.textLength
  ) {
    return Math.max(0, w);
  }
  const pretextWidth = widthByPretext(run.text, run.font);
  if (pretextWidth !== null) return pretextWidth;
  if (
    m &&
    typeof m.widthPx === "number" &&
    Number.isFinite(m.widthPx) &&
    typeof m.textLength === "number" &&
    m.textLength > 0
  ) {
    const ratio = run.text.length / m.textLength;
    return Math.max(0, m.widthPx * ratio);
  }
  /** Deterministic fallback when measurement is absent: 7px per code unit. */
  return run.text.length * 7;
}

function pmPosAtRunOffset(
  run: StyledRun,
  charFrom: number,
  charTo: number,
): { from: number; to: number } {
  const len = run.text.length;
  const span = run.pmRange.to - run.pmRange.from;
  if (len === 0) return { from: run.pmRange.from, to: run.pmRange.to };
  if (span === len) {
    return {
      from: run.pmRange.from + charFrom,
      to: run.pmRange.from + charTo,
    };
  }
  const from = run.pmRange.from + Math.floor((charFrom * span) / len);
  const toRaw = run.pmRange.from + Math.floor((charTo * span) / len);
  const to = charTo > charFrom ? Math.max(from + 1, toRaw) : toRaw;
  return { from, to };
}

// Jubarte: letters, digits and combining marks of every script that puts
// spaces between words; the upstream /[A-Za-z0-9]/ let a line end inside
// "São". Scripts that may break between any two characters (Han, kana,
// Thai and its neighbours) stay breakable. Classify whole code points;
// grapheme boundaries, rather than surrogate halves, protect joined emoji.
const LETTER = /[\p{L}\p{N}\p{M}]/u;
const BREAKS_ANYWHERE =
  /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Thai}\p{Script=Lao}\p{Script=Khmer}\p{Script=Myanmar}]/u;

// Kinsoku (Word's East Asian line breaking, #82): no line starts with the first set, none
// ends with the second.
export const NO_LINE_START =
  /^[)\]}）〕］｝〉》」』】〙〗〟’”｠»、。，．・：；？！ヽヾーァィゥェォッャュョヮヵヶぁぃぅぇぉっゃゅょゎゕゖ々〻‐゠–〜～…‥]$/u;
export const NO_LINE_END = /^[([{（〔［｛〈《「『【〘〖〝‘“｟«]$/u;

export function isWordChar(ch: string | undefined): boolean {
  if (ch === undefined || ch === "") return false;
  return LETTER.test(ch) && !BREAKS_ANYWHERE.test(ch);
}

// -----------------------------------------------------------------------------
// Geometry: frame + obstacles (M1 single-slot flow)
// -----------------------------------------------------------------------------

function mergeIntervals(intervals: Interval[]): Interval[] {
  if (intervals.length === 0) return [];
  const sorted = [...intervals].sort((a, b) => a.start - b.start);
  const out: Interval[] = [];
  let cur = sorted[0]!;
  for (let i = 1; i < sorted.length; i++) {
    const n = sorted[i]!;
    if (n.start <= cur.end) cur = { start: cur.start, end: Math.max(cur.end, n.end) };
    else {
      out.push(cur);
      cur = n;
    }
  }
  out.push(cur);
  return out;
}

/**
 * Picks the leftmost usable horizontal slot for `single_slot_flow`.
 * If carving yields no segment ≥ minSlotWidthPx, returns full frame width at x=0 (no-op-safe).
 */
function usableSlotForBand(
  frameWidth: number,
  lineTop: number,
  lineBottom: number,
  obstacles: BandObstacle[] | undefined,
  minSlotWidthPx: number,
): { x: number; width: number } {
  const blocked: Interval[] = [];
  for (const o of obstacles ?? []) {
    if (o.yEnd <= lineTop || o.yStart >= lineBottom) continue;
    blocked.push(...o.intervalsForBand(lineTop, lineBottom));
  }
  const merged = mergeIntervals(blocked);
  let cursor = 0;
  for (const b of merged) {
    const gapW = b.start - cursor;
    if (gapW >= minSlotWidthPx) return { x: cursor, width: gapW };
    cursor = Math.max(cursor, b.end);
  }
  const tail = frameWidth - cursor;
  if (tail >= minSlotWidthPx) return { x: cursor, width: tail };
  return { x: 0, width: frameWidth };
}

function contentFrameRect(page: LayoutInput["page"], margins: LayoutInput["margins"]): Rect {
  return {
    x: margins.leftPx,
    y: margins.topPx,
    width: page.widthPx - margins.leftPx - margins.rightPx,
    height: page.heightPx - margins.topPx - margins.bottomPx,
  };
}

// -----------------------------------------------------------------------------
// Line breaking (pre-measured runs)
// -----------------------------------------------------------------------------

type LineDraft = {
  hardBreak?: boolean;
  runs: PlacedRun[];
  pmFrom: number;
  pmTo: number;
};

function pushPlacedSegment(
  run: StyledRun,
  measured: MeasuredDocumentSnapshot["measuredRuns"],
  text: string,
  charFrom: number,
  charTo: number,
  x: number,
  out: PlacedRun[],
): number {
  const w = runWidthPx({ ...run, text }, measured);
  const pm = pmPosAtRunOffset(run, charFrom, charTo);
  out.push({
    runId: run.id,
    text,
    font: run.font,
    marks: run.marks,
    x,
    width: w,
    pmRange: pm,
  });
  return w;
}

function recalcLineDraft(
  line: LineDraft,
  measured: MeasuredDocumentSnapshot["measuredRuns"],
): void {
  let x = 0;
  let pmFrom = Number.POSITIVE_INFINITY;
  let pmTo = 0;
  for (let i = 0; i < line.runs.length; i++) {
    const r = line.runs[i]!;
    const w = runWidthPx(
      {
        id: r.runId,
        text: r.text,
        font: r.font,
        marks: r.marks,
        pmRange: r.pmRange,
      },
      measured,
    );
    line.runs[i] = { ...r, x, width: w };
    x += w;
    pmFrom = Math.min(pmFrom, r.pmRange.from);
    pmTo = Math.max(pmTo, r.pmRange.to);
  }
  if (line.runs.length === 0) return;
  line.pmFrom = pmFrom;
  line.pmTo = pmTo;
}

function splitPlacedRunAtWordBoundary(
  run: PlacedRun,
  keepLen: number,
  measured: MeasuredDocumentSnapshot["measuredRuns"],
): { left: PlacedRun; right: PlacedRun } {
  const totalLen = run.text.length;
  const span = Math.max(0, run.pmRange.to - run.pmRange.from);
  const splitPos = run.pmRange.from + Math.floor((keepLen * span) / Math.max(1, totalLen));
  const leftText = run.text.slice(0, keepLen);
  const rightText = run.text.slice(keepLen);
  const leftWidth = runWidthPx(
    {
      id: run.runId,
      text: leftText,
      font: run.font,
      marks: run.marks,
      pmRange: { from: run.pmRange.from, to: splitPos },
    },
    measured,
  );
  const rightWidth = runWidthPx(
    {
      id: run.runId,
      text: rightText,
      font: run.font,
      marks: run.marks,
      pmRange: { from: splitPos, to: run.pmRange.to },
    },
    measured,
  );
  return {
    left: {
      ...run,
      text: leftText,
      pmRange: { from: run.pmRange.from, to: splitPos },
      width: leftWidth,
    },
    right: {
      ...run,
      text: rightText,
      pmRange: { from: splitPos, to: run.pmRange.to },
      width: rightWidth,
    },
  };
}

// Jubarte fork: no-break characters (no-break spaces, the non-breaking hyphen, the word
// joiner) bind their neighbours as letters do, so no line ends or starts at one (#90).
const NO_BREAK = /^[\u00a0\u202f\u2007\u2011\u2060\ufeff]$/u;
const binds = (ch: string | undefined): boolean =>
  isWordChar(ch) || (ch !== undefined && NO_BREAK.test(ch));

function fixWordBoundarySplits(
  lines: LineDraft[],
  measured: MeasuredDocumentSnapshot["measuredRuns"],
): void {
  const lineText = (line: LineDraft): string => line.runs.map((r) => r.text).join("");
  const firstWordCharIndex = (text: string): number => {
    let i = 0;
    for (const ch of text) {
      if (isWordChar(ch)) return i;
      if (ch === "\n") return -1;
      i += ch.length;
    }
    return -1;
  };

  for (let i = 0; i < lines.length - 1; i++) {
    const current = lines[i]!;
    const next = lines[i + 1]!;
    if (current.hardBreak || current.runs.length === 0 || next.runs.length === 0) continue;

    const currentText = lineText(current);
    const nextText = lineText(next);
    const tail = [...currentText].at(-1);
    const nextFirstWord = firstWordCharIndex(nextText);
    if (nextFirstWord < 0) continue;
    const head = String.fromCodePoint(nextText.codePointAt(nextFirstWord)!);
    const glued =
      (NO_BREAK.test(tail ?? "") && binds(nextText[0])) ||
      (binds(tail) && NO_BREAK.test(nextText[0] ?? ""));
    if (!glued && (!isWordChar(tail) || !isWordChar(head))) continue;

    // Classify the whole line so a formatting boundary cannot detach a
    // combining mark or variation selector from its base in another run.
    // Without a segmenter, keep the original wrap rather than guess a cut.
    if (typeof Intl.Segmenter !== "function") continue;
    const segments = [
      ...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(currentText),
    ];
    let cut = currentText.length;
    for (let k = segments.length - 1; k >= 0; k--) {
      const segment = segments[k]!;
      if (![...segment.segment].every(binds)) break;
      cut = segment.index;
    }
    // A word longer than the line stays where it was broken; never empty it.
    if (cut === 0 || cut === currentText.length) continue;
    let remaining = currentText.length - cut;
    const moved: PlacedRun[] = [];
    while (remaining > 0) {
      const last = current.runs[current.runs.length - 1]!;
      if (last.text.length <= remaining) {
        remaining -= last.text.length;
        moved.unshift(last);
        current.runs.pop();
      } else {
        const { left, right } = splitPlacedRunAtWordBoundary(
          last,
          last.text.length - remaining,
          measured,
        );
        current.runs[current.runs.length - 1] = left;
        moved.unshift(right);
        remaining = 0;
      }
    }
    next.runs = [...moved, ...next.runs];
    recalcLineDraft(current, measured);
    recalcLineDraft(next, measured);
  }
}

export function breakBlockIntoLineDrafts(
  block: BlockSnapshot,
  snapshot: MeasuredDocumentSnapshot,
  widthOfLine: number | ((lineIndex: number) => number),
): LineDraft[] {
  const lines: LineDraft[] = [];
  // Jubarte fork: each line is broken at its own slot's width, so an obstacle that narrows
  // only some lines (a first-line or hanging indent) wraps those lines and no others.
  const widthAt = (index: number): number =>
    typeof widthOfLine === "function" ? widthOfLine(index) : widthOfLine;
  let contentWidth = widthAt(0);
  const measuredRuns = snapshot.measuredRuns;
  const availableWidth = () => contentWidth;

  let currentParts: PlacedRun[] = [];
  let lineWidthUsed = 0;
  let linePmFrom = Number.POSITIVE_INFINITY;
  let linePmTo = 0;

  let endedWithBreak = false,
    blankAnchor = block.pmRange.from;
  const flushCurrentLine = (hardBreak = false, anchor = blankAnchor) => {
    if (currentParts.length === 0 && !hardBreak) return;
    lines.push({
      runs: currentParts,
      pmFrom: currentParts.length ? linePmFrom : anchor,
      pmTo: currentParts.length ? linePmTo : anchor,
      hardBreak,
    });
    currentParts = [];
    lineWidthUsed = 0;
    linePmFrom = Number.POSITIVE_INFINITY;
    linePmTo = 0;
    contentWidth = widthAt(lines.length);
  };

  const appendToLine = (pr: PlacedRun, pmFrom: number, pmTo: number) => {
    endedWithBreak = false;
    currentParts.push(pr);
    lineWidthUsed += pr.width;
    linePmFrom = Math.min(linePmFrom, pmFrom);
    linePmTo = Math.max(linePmTo, pmTo);
  };

  for (const run of block.runs) {
    const pieces = run.text.split("\n");
    let pieceOffset = 0;
    for (let pi = 0; pi < pieces.length; pi++) {
      if (pi > 0) {
        pieceOffset += (pieces[pi - 1]?.length ?? 0) + 1;
        flushCurrentLine(true, pmPosAtRunOffset(run, pieceOffset - 1, pieceOffset - 1).from);
        endedWithBreak = true;
        blankAnchor = pmPosAtRunOffset(run, pieceOffset, pieceOffset).from;
      }
      const piece = pieces[pi] ?? "";
      // Jubarte fork: fit complete graphemes, not UTF-16 units or partial emoji.
      const graphemeEnds = new Map<number, number>();
      if (typeof Intl.Segmenter === "function") {
        for (const segment of new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(
          piece,
        )) {
          graphemeEnds.set(segment.index, segment.index + segment.segment.length);
        }
      } else {
        let at = 0;
        for (const character of piece) {
          graphemeEnds.set(at, at + character.length);
          at += character.length;
        }
      }
      const boundaries = new Set([0, ...graphemeEnds.values()]);
      const nextBoundary = (at: number): number => graphemeEnds.get(at) ?? piece.length;

      if (run.atomic) {
        if (piece.length === 0) continue;
        const placed: PlacedRun[] = [];
        const width = pushPlacedSegment(
          run,
          measuredRuns,
          piece,
          pieceOffset,
          pieceOffset + piece.length,
          0,
          placed,
        );
        const pr = placed[0]!;
        if (lineWidthUsed > 0 && lineWidthUsed + width > availableWidth()) flushCurrentLine();
        pr.x = lineWidthUsed;
        appendToLine(pr, pr.pmRange.from, pr.pmRange.to);
        continue;
      }

      let offset = 0;
      while (offset < piece.length) {
        let end = piece.length;
        let best = offset;
        while (best < end) {
          const mid = nextBoundary(best);
          const sub = piece.slice(offset, mid);
          const w = runWidthPx({ ...run, text: sub }, measuredRuns);
          if (lineWidthUsed + w > availableWidth()) break;
          best = mid;
        }
        const bestBeforeWhitespaceAdjust = best;

        // Prefer breaking at the most recent whitespace when we need a soft wrap.
        // Jubarte fork: a soft hyphen is a break opportunity too, taken only when the
        // hyphen Word draws there still fits the line (#89).
        if (best > offset && best < piece.length) {
          for (let i = best - 1; i > offset; i--) {
            const ch = piece[i];
            if ((ch === " " || ch === "\t") && boundaries.has(i + 1)) {
              // Include the whitespace with the previous line so the next line
              // doesn't start with an undecorated/unstyled position.
              best = i + 1;
              break;
            }
            if (
              ch === "\u00ad" &&
              lineWidthUsed +
                runWidthPx({ ...run, text: piece.slice(offset, i) + "-" }, measuredRuns) <=
                contentWidth
            ) {
              best = i + 1;
              break;
            }
            // Jubarte fork: Word breaks after a hyphen between letters (Санкт-|Петербурга), the
            // hyphen ending the line; never before a number (UAX #14 HY × NU) (#137).
            // A line that holds text already never ends on one letter and the
            // hyphen ("x-|ray"): the word moves whole (gitar on arthrod/jubarte#140).
            let letters = 0;
            while (i - letters - 1 >= offset && isWordChar(piece[i - letters - 1])) letters++;
            if (
              ch === "-" &&
              isWordChar(piece[i - 1]) &&
              isWordChar(piece[i + 1]) &&
              !/\d/u.test(piece[i + 1] ?? "") &&
              (letters >= 2 || (lineWidthUsed === 0 && i - letters === offset))
            ) {
              best = i + 1;
              break;
            }
          }
        }

        // If the candidate would end with a one-letter trailing token and the
        // next character continues the same word, backtrack to the preceding
        // whitespace so we don't emit line ends like "... w".
        if (best > offset && best < piece.length && isWordChar(piece[best])) {
          const candidate = piece.slice(offset, best);
          const token = /(?:^|[ \t])([A-Za-z0-9])$/.exec(candidate);
          if (token) {
            const lastSpace = Math.max(candidate.lastIndexOf(" "), candidate.lastIndexOf("\t"));
            if (lastSpace >= 0) {
              const backtracked = offset + lastSpace + 1;
              if (backtracked > offset && boundaries.has(backtracked)) {
                best = backtracked;
              }
            }
          }
        }

        // Jubarte fork: kinsoku, as Word wraps East Asian text. Closing punctuation never
        // starts a line and an opening bracket never ends one; the break moves back a
        // grapheme while the line keeps at least one (#82).
        if (best > offset && best < piece.length) {
          const previousStart = (at: number): number => {
            let back = at - 1;
            while (back > offset && !graphemeEnds.has(back)) back--;
            return back;
          };
          while (
            best > offset &&
            (NO_LINE_START.test(piece[best]!) || NO_LINE_END.test(piece[best - 1]!))
          ) {
            const back = previousStart(best);
            if (back <= offset) break;
            best = back;
          }
        }

        if (best === offset) {
          const nextOffset = nextBoundary(offset);
          const sub = piece.slice(offset, nextOffset);
          const w = runWidthPx({ ...run, text: sub }, measuredRuns);
          if (lineWidthUsed > 0 && lineWidthUsed + w > availableWidth()) {
            flushCurrentLine();
          }
          const placed: PlacedRun[] = [];
          pushPlacedSegment(
            run,
            measuredRuns,
            sub,
            pieceOffset + offset,
            pieceOffset + nextOffset,
            lineWidthUsed,
            placed,
          );
          const pr = placed[0]!;
          appendToLine(pr, pr.pmRange.from, pr.pmRange.to);
          offset = nextOffset;
        } else {
          const fittedLen = best - offset;
          const candidate = piece.slice(offset, best);
          const splittingWordAfterOneChar =
            lineWidthUsed > 0 &&
            fittedLen === 1 &&
            best < piece.length &&
            isWordChar(piece[offset]) &&
            isWordChar(piece[best]);
          const splittingWordAfterWhitespaceOneChar =
            lineWidthUsed > 0 &&
            best < piece.length &&
            /^[ \t]*[A-Za-z0-9]$/.test(candidate) &&
            isWordChar(piece[best]);
          // A run's first letter and its hyphen ("x-|ray") behind text the line
          // holds already: the word moves whole (gitar on arthrod/jubarte#140).
          const splittingHyphenAfterOneChar =
            lineWidthUsed > 0 &&
            best < piece.length &&
            /^[ \t]*[\p{L}\p{N}]-$/u.test(candidate) &&
            isWordChar(piece[best]);
          if (splittingWordAfterOneChar || splittingHyphenAfterOneChar) {
            // Avoid "single-character + rest-of-word" breaks (e.g. "c an").
            // Reflow this token on the next line; if it still can't fit there,
            // normal single-character fallback below will handle it.
            flushCurrentLine();
            continue;
          }
          if (splittingWordAfterWhitespaceOneChar) {
            // Also avoid wrapping as " w" + "ord" when only one word char
            // fits after leading whitespace.
            flushCurrentLine();
            continue;
          }

          const sub = candidate;
          const placed: PlacedRun[] = [];
          const x = lineWidthUsed;
          pushPlacedSegment(
            run,
            measuredRuns,
            sub,
            pieceOffset + offset,
            pieceOffset + best,
            x,
            placed,
          );
          const pr = placed[0]!;
          appendToLine(pr, pr.pmRange.from, pr.pmRange.to);
          offset = best;
          const wrappedAtWhitespace = best < bestBeforeWhitespaceAdjust;
          if (wrappedAtWhitespace) {
            flushCurrentLine();
          }
        }
      }
    }
  }
  if (lines.length === 0 && currentParts.length === 0) {
    const anchor = block.runs[0]?.pmRange.from ?? block.pmRange.from + 1;
    lines.push({
      runs: [],
      pmFrom: anchor,
      pmTo: anchor,
    });
  }
  flushCurrentLine(endedWithBreak, blankAnchor);
  fixWordBoundarySplits(lines, measuredRuns);
  return lines;
}

// -----------------------------------------------------------------------------
// Widow / orphan
// -----------------------------------------------------------------------------

function linesThatFitFirstFragment(
  remainingLines: number,
  maxLinesOnPage: number,
  orphanMin: number,
  widowMin: number,
): { fit: number; reason: BreakReason | undefined } {
  if (remainingLines === 0) return { fit: 0, reason: undefined };
  const cap = Math.min(maxLinesOnPage, remainingLines);
  if (cap >= remainingLines) return { fit: remainingLines, reason: undefined };

  if (remainingLines === 1) {
    return { fit: 0, reason: undefined };
  }

  let fit = cap;
  if (fit < orphanMin && remainingLines >= orphanMin) {
    return { fit: 0, reason: "widow_orphan_protection" };
  }
  if (remainingLines - fit < widowMin) {
    const alt = remainingLines - widowMin;
    if (alt >= orphanMin) {
      return { fit: alt, reason: "widow_orphan_protection" };
    }
    if (alt > 0 && alt < orphanMin && remainingLines >= orphanMin) {
      return { fit: 0, reason: "widow_orphan_protection" };
    }
    return { fit: 0, reason: "widow_orphan_protection" };
  }
  return { fit, reason: "frame_overflow" };
}

// -----------------------------------------------------------------------------
// Mapping index
// -----------------------------------------------------------------------------

type LineRef = {
  pageIndex: number;
  frameIndex: number;
  fragmentIndex: number;
  lineIndex: number;
  pmFrom: number;
  pmTo: number;
};

function buildMappingIndex(refs: LineRef[]): MappingIndex {
  const sorted = [...refs].sort((a, b) => a.pmFrom - b.pmFrom);

  const pmPosToLayout = (pmPos: number): LayoutPoint | null => {
    for (const r of sorted) {
      if (pmPos < r.pmFrom) break;
      if (pmPos >= r.pmFrom && pmPos < r.pmTo) {
        return {
          pageIndex: r.pageIndex,
          frameIndex: r.frameIndex,
          fragmentIndex: r.fragmentIndex,
          lineIndex: r.lineIndex,
          offsetInLine: pmPos - r.pmFrom,
        };
      }
      if (pmPos === r.pmTo) {
        return {
          pageIndex: r.pageIndex,
          frameIndex: r.frameIndex,
          fragmentIndex: r.fragmentIndex,
          lineIndex: r.lineIndex,
          offsetInLine: r.pmTo - r.pmFrom,
        };
      }
    }
    return null;
  };

  const layoutToPmPos = (point: LayoutPoint): number | null => {
    const hit = refs.find(
      (r) =>
        r.pageIndex === point.pageIndex &&
        r.frameIndex === point.frameIndex &&
        r.fragmentIndex === point.fragmentIndex &&
        r.lineIndex === point.lineIndex,
    );
    if (!hit) return null;
    const o = Math.max(0, Math.min(point.offsetInLine, hit.pmTo - hit.pmFrom));
    return hit.pmFrom + o;
  };

  return { pmPosToLayout, layoutToPmPos };
}

function offsetRunsForSlot(runs: PlacedRun[], slotX: number): PlacedRun[] {
  return runs.map((r) => ({ ...r, x: r.x + slotX }));
}

// -----------------------------------------------------------------------------
// composeLayout
// -----------------------------------------------------------------------------

export function composeLayout(
  snapshot: MeasuredDocumentSnapshot,
  previous: LayoutOutput | null,
  input: LayoutInput,
): LayoutOutput {
  void previous;
  const t0 = nowMs();

  const policies = resolvePolicies(input);
  const lineHeight = input.typography.defaultLineHeightPx;
  const frame = contentFrameRect(input.page, input.margins);
  const obstacles = input.obstacles;

  const pages: PageLayout[] = [];
  const lineRefs: LineRef[] = [];

  let currentFragments: BlockFragment[] = [];
  let currentY = 0;
  let pageIndex = 0;

  const flushPage = (reasonForLastFragment?: BreakReason) => {
    if (currentFragments.length === 0) return;
    if (reasonForLastFragment !== undefined) {
      const last = currentFragments[currentFragments.length - 1]!;
      currentFragments[currentFragments.length - 1] = {
        ...last,
        breakReason: reasonForLastFragment,
      };
    }
    const frameLayout: FrameLayout = {
      bounds: { ...frame },
      fragments: currentFragments,
    };
    pages.push({
      index: pageIndex,
      spec: input.page,
      frames: [frameLayout],
    });
    pageIndex += 1;
    currentFragments = [];
    currentY = 0;
  };

  const blocks = snapshot.blocks;

  // The width of each of a block's lines, from the slot at that line's band.
  const lineWidths =
    (yInFrame: number) =>
    (lineIndex: number): number =>
      contentWidthForBlockStart(yInFrame + lineIndex * lineHeight);
  const contentWidthForBlockStart = (yInFrame: number): number => {
    const bandTop = frame.y + yInFrame;
    const bandBottom = bandTop + lineHeight;
    const slot = usableSlotForBand(
      frame.width,
      bandTop,
      bandBottom,
      obstacles,
      policies.minSlotWidthPx,
    );
    return slot.width;
  };

  const estimateBlockHeight = (b: BlockSnapshot, yInFrame: number): number => {
    const d = breakBlockIntoLineDrafts(b, snapshot, lineWidths(yInFrame));
    return d.length * lineHeight;
  };

  for (let bi = 0; bi < blocks.length; bi++) {
    const block = blocks[bi]!;
    const manualBreak = block.attrs["manualPageBreakBefore"] === true;
    if (manualBreak && (currentFragments.length > 0 || currentY > 0)) {
      flushPage("manual_page_break");
    }

    const nextBlock = blocks[bi + 1];
    const keepNext =
      policies.keepWithNextEnabled &&
      block.attrs["keepWithNext"] === true &&
      nextBlock !== undefined;

    if (keepNext) {
      const h1 = estimateBlockHeight(block, currentY);
      const h2 = estimateBlockHeight(nextBlock, currentY + h1);
      const need = h1 + h2;
      const rem = frame.height - currentY;
      if (need <= frame.height && rem < need && (currentFragments.length > 0 || currentY > 0)) {
        flushPage("keep_with_next");
      }
    }

    let remainingBlock = block;
    const widthAtLine = (lineIndex: number) => {
      const firstCapacity = Math.max(0, Math.floor((frame.height - currentY) / lineHeight));
      const fullCapacity = Math.max(1, Math.floor(frame.height / lineHeight));
      const y =
        lineIndex < firstCapacity
          ? currentY + lineIndex * lineHeight
          : ((lineIndex - firstCapacity) % fullCapacity) * lineHeight;
      return contentWidthForBlockStart(y);
    };
    let drafts = breakBlockIntoLineDrafts(remainingBlock, snapshot, widthAtLine);
    if (drafts.length === 0) continue;

    let lineCursor = 0;
    let fragmentIndex = 0;
    const rebuildDrafts = () => {
      if (!obstacles?.length) return;
      const from = drafts[lineCursor]!.pmFrom;
      remainingBlock = {
        ...block,
        runs: block.runs
          .filter((r) => r.pmRange.to > from)
          .map((r) => {
            const offset = Math.max(
              0,
              Math.round(
                ((from - r.pmRange.from) * r.text.length) /
                  Math.max(1, r.pmRange.to - r.pmRange.from),
              ),
            );
            return {
              ...r,
              text: r.text.slice(offset),
              pmRange: { from: Math.max(from, r.pmRange.from), to: r.pmRange.to },
            };
          }),
      };
      drafts = breakBlockIntoLineDrafts(remainingBlock, snapshot, widthAtLine);
      lineCursor = 0;
    };

    while (lineCursor < drafts.length) {
      const remaining = drafts.length - lineCursor;
      const maxLines = Math.max(0, Math.floor((frame.height - currentY) / lineHeight));
      const { fit, reason } = linesThatFitFirstFragment(
        remaining,
        Math.max(maxLines, 0),
        policies.orphanLinesMin,
        policies.widowLinesMin,
      );

      let useFit = fit;
      let breakReasonForSplit: BreakReason | undefined = reason;
      if (useFit === 0) {
        if (currentY > 0) {
          flushPage(reason ?? "frame_overflow");
          rebuildDrafts();
          continue;
        } else if (maxLines > 0) {
          // A fresh page too small for the policy must still make progress.
          useFit = Math.min(remaining, maxLines);
          breakReasonForSplit = "frame_overflow";
        } else {
          useFit = 1;
          breakReasonForSplit = "frame_overflow";
        }
      }

      const chunk = drafts.slice(lineCursor, lineCursor + useFit);
      const assigned: LineBox[] = chunk.map((d, li) => {
        const y = currentY + li * lineHeight;
        const bt = frame.y + y;
        const bb = bt + lineHeight;
        const s = usableSlotForBand(frame.width, bt, bb, obstacles, policies.minSlotWidthPx);
        return {
          y,
          height: lineHeight,
          runs: offsetRunsForSlot(d.runs, s.x),
          pmRange: { from: d.pmFrom, to: d.pmTo },
        };
      });

      const pmMin = Math.min(...chunk.map((c) => c.pmFrom));
      const pmMax = Math.max(...chunk.map((c) => c.pmTo));

      const willContinue = lineCursor + useFit < drafts.length;
      const frag: BlockFragment = {
        blockId: block.id,
        fragmentIndex,
        pmRange: { from: pmMin, to: pmMax },
        lines: assigned,
        ...(willContinue ? { breakReason: breakReasonForSplit ?? "frame_overflow" } : {}),
      };

      const frIndex = 0;
      const fragIdx = currentFragments.length;
      for (let li = 0; li < assigned.length; li++) {
        const ln = assigned[li]!;
        lineRefs.push({
          pageIndex,
          frameIndex: frIndex,
          fragmentIndex: fragIdx,
          lineIndex: li,
          pmFrom: ln.pmRange.from,
          pmTo: ln.pmRange.to,
        });
      }

      currentFragments.push(frag);
      currentY += useFit * lineHeight;
      lineCursor += useFit;
      fragmentIndex += 1;

      if (lineCursor < drafts.length) {
        flushPage();
        rebuildDrafts();
      }
    }
  }

  flushPage();

  if (pages.length === 0) {
    pages.push({
      index: 0,
      spec: input.page,
      frames: [
        {
          bounds: { ...frame },
          fragments: [],
        },
      ],
    });
  }

  const t1 = nowMs();
  const composeMs = t1 - t0;

  const metrics: ComposeMetrics = {
    extractionMs: 0,
    measurementMs: 0,
    composeMs,
    pages: pages.length,
    blocks: blocks.length,
  };

  return {
    pages,
    mapping: buildMappingIndex(lineRefs),
    metrics,
  };
}
