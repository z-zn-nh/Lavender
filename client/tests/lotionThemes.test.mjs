import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  DEFAULT_COLOR_THEME_ID,
  LOTION_THEMES,
  THEME_CSS_VAR_KEYS,
  deriveThemeCssVars,
  findLotionTheme,
  isValidColorThemeId,
  resolveThemePalette,
  themePreviewColors,
  themeSupportsMode,
} from "../src/lotionThemes.ts";
import {
  COLOR_THEME_BG_KEY,
  COLOR_THEME_KEY,
  THEME_KEY,
  applyColorTheme,
  readColorTheme,
} from "../src/workspaceModel.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

test("LOTION_THEMES ships 38 non-purple themes with unique IDs and valid mode palettes", () => {
  assert.equal(LOTION_THEMES.length, 38);
  const ids = new Set(LOTION_THEMES.map((t) => t.id));
  assert.equal(ids.size, LOTION_THEMES.length);
  for (const banned of [
    "rose-pine",
    "rose-pine-moon",
    "night-owl",
    "min",
    "monokai",
    "synthwave",
    "laserwave",
    "andromeeda",
  ]) {
    assert.equal(isValidColorThemeId(banned), false, `${banned} purple/pink theme must be excluded`);
  }
  assert.equal(isValidColorThemeId(DEFAULT_COLOR_THEME_ID), true);
  assert.equal(isValidColorThemeId("dracula"), true);
  assert.equal(isValidColorThemeId("not-a-theme"), false);
  assert.equal(findLotionTheme(DEFAULT_COLOR_THEME_ID), null);
  assert.ok(findLotionTheme("catppuccin-mocha") ?? findLotionTheme("catppuccin-frappe"));

  for (const theme of LOTION_THEMES) {
    assert.ok(theme.light || theme.dark, `${theme.id} must define light or dark palette`);
    if (theme.light) assert.equal(theme.light.isDark, false);
    if (theme.dark) assert.equal(theme.dark.isDark, true);
  }
});

test("themeSupportsMode and resolveThemePalette fall back cleanly for single-mode themes", () => {
  assert.equal(themeSupportsMode(DEFAULT_COLOR_THEME_ID, "dark"), true);
  assert.equal(themeSupportsMode(DEFAULT_COLOR_THEME_ID, "light"), true);

  // snazzy is light-only
  assert.equal(themeSupportsMode("snazzy", "light"), true);
  assert.equal(themeSupportsMode("snazzy", "dark"), false);
  const snazzyResolved = resolveThemePalette("snazzy", "dark");
  assert.equal(snazzyResolved.effectiveMode, "light");
  assert.ok(snazzyResolved.palette);

  // dracula is dark-only
  assert.equal(themeSupportsMode("dracula", "dark"), true);
  assert.equal(themeSupportsMode("dracula", "light"), false);
  const draculaResolved = resolveThemePalette("dracula", "light");
  assert.equal(draculaResolved.effectiveMode, "dark");
  assert.ok(draculaResolved.palette);

  const preview = themePreviewColors(findLotionTheme("dracula"), "light");
  assert.equal(preview.modeLabel, "仅暗");
});

test("deriveThemeCssVars outputs every theme CSS variable with distinct bubbles and readable surfaces", () => {
  for (const theme of LOTION_THEMES) {
    for (const palette of [theme.light, theme.dark]) {
      if (!palette) continue;
      const vars = deriveThemeCssVars(palette);
      for (const key of THEME_CSS_VAR_KEYS) {
        assert.equal(typeof vars[key], "string", `${theme.id} missing ${key}`);
        assert.ok(vars[key].length > 0, `${theme.id} empty ${key}`);
      }
      assert.notEqual(
        vars["--bubble-user"].toLowerCase(),
        vars["--bubble-agent"].toLowerCase(),
        `${theme.id} bubbles should remain distinguishable`,
      );
      assert.equal(vars["--inline-code"], palette.inlineCode);
      assert.equal(vars["--marker"], palette.marker);
    }
  }
});

test("readColorTheme and applyColorTheme validate storage and resolve effective mode", () => {
  assert.equal(readColorTheme({ getItem: () => null }), DEFAULT_COLOR_THEME_ID);
  assert.equal(readColorTheme({ getItem: () => "invalid-id" }), DEFAULT_COLOR_THEME_ID);
  assert.equal(
    readColorTheme({ getItem: (k) => (k === COLOR_THEME_KEY ? "nord" : null) }),
    "nord",
  );

  const snazzyApplied = applyColorTheme("snazzy", "dark", false);
  assert.deepEqual(snazzyApplied, { colorTheme: "snazzy", theme: "light" });

  const draculaApplied = applyColorTheme("dracula", "light", false);
  assert.deepEqual(draculaApplied, { colorTheme: "dracula", theme: "dark" });

  const invalidApplied = applyColorTheme("does-not-exist", "light", false);
  assert.deepEqual(invalidApplied, { colorTheme: DEFAULT_COLOR_THEME_ID, theme: "light" });
});

test("Lotion themes are wired into theme-init, App, SettingsDialog and index.css", () => {
  const initJs = read("../public/theme-init.js");
  const app = read("../src/App.tsx");
  const settings = read("../src/SettingsDialog.tsx");
  const css = read("../src/index.css");

  assert.match(initJs, new RegExp(COLOR_THEME_KEY.replace(".", "\\.")));
  assert.match(initJs, new RegExp(COLOR_THEME_BG_KEY.replace(".", "\\.")));
  assert.match(css, /--color-inline-code:\s*var\(--inline-code\)/);
  assert.match(css, /--color-marker:\s*var\(--marker\)/);
  assert.match(app, /handleColorThemeChange/);
  assert.match(app, /themeSupportsMode/);
  assert.match(settings, /aria-label="配色主题"/);
  assert.match(settings, /LOTION_THEMES\.map/);
  assert.ok(THEME_KEY === "lavender.theme");
});
