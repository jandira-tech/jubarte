// SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
//
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from "vitest/config";

// The view's own tests. The copied reader's tests stay on node:test
// (`node --test reader/*.test.mjs`), as they run in jubarte-app.
export default defineConfig({
  test: {
    maxWorkers: 4,
    // The layout tests compose whole documents (one lays 1,800 words out
    // across a width change) under v8 coverage, four workers at a time. On
    // a shared CI runner that took 6.9 s against vitest's 5 s default
    // (run 48685640862) while taking under 2 s on an idle machine. The
    // timeout is there to catch a hang, not to time the layout.
    testTimeout: 30_000,
    include: ["src/**/*.test.js"],
    css: { include: [/reader\/style\.css/] },
    coverage: {
      enabled: true,
      reportOnFailure: true,
      provider: "v8",
      include: [
        "src/**/*.js",
        "reader/**/*.ts",
        "reader/**/*.tsx",
        "reader/*.{js,mjs}",
        "vite.config.js",
      ],
      exclude: ["**/*.test.*", "**/test-support/**", "src/fonts.js"],
      reporter: ["text", "json-summary"],
      reportsDirectory: process.env.JUBARTE_COVERAGE_DIR || "../.scratch/mcp-ui-coverage",
    },
  },
});
