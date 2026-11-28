"""Render the real Chat component for Python approval integration tests."""

import json
from pathlib import Path
import shutil
import subprocess


CLIENT = Path(__file__).resolve().parents[1] / "client"
RENDER_CHAT = r"""
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { build } from 'vite';

// Rendering is a pure read of the event stream. Never call the live core.
globalThis.fetch = () => { throw new Error('Unexpected fetch during Chat SSR'); };
const events = JSON.parse(readFileSync(0, 'utf8'));
const { output } = await build({
  configLoader: 'runner',
  logLevel: 'warn',
  cacheDir: process.argv[1],
  build: {
    ssr: 'src/Chat.tsx', write: false,
    rolldownOptions: { output: { format: 'cjs', codeSplitting: false } },
  },
});
const [entry] = output.filter(value => value.type === 'chunk');
// Resolve external dependencies from the client checkout without writing the bundle.
const module = { exports: {} };
new Function('require', 'module', 'exports', entry.code)(createRequire(import.meta.url), module, module.exports);
const noop = () => {};
process.stdout.write(renderToStaticMarkup(createElement(module.exports.default, {
  events, activities: [], providerWaits: [], thinking: false, draftRequest: null,
  decisions: {}, onDecide: async () => {}, onOpenArtifact: noop, onSending: noop, onEvent: noop,
})));
"""


def render_chat(events, tmp_path: Path) -> str:
    node = shutil.which("node")
    assert node is not None, "Node is required to verify approval rendering"
    result = subprocess.run(
        [node, "--input-type=module", "-e", RENDER_CHAT, str(tmp_path / "vite-cache")],
        cwd=CLIENT,
        input=json.dumps(events),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout
