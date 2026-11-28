import React from "react";
import ReactDOM from "react-dom/client";
import { isTauri } from "@tauri-apps/api/core";
import { getCurrentWindow } from "@tauri-apps/api/window";
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "katex/dist/katex.min.css";
import App from "./App";
import "./index.css";
import { applyColorTheme, applyTheme, readColorTheme, readTheme } from "./workspaceModel";

applyTheme(readTheme(), false);
applyColorTheme(readColorTheme(), readTheme(), false);

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);

// The window is created hidden (`visible: false` in tauri.conf.json) over an
// opaque black `backgroundColor`, so the OS never paints an empty white
// WebView2 frame while React mounts. Reveal it only after the first real paint
// (two animation frames), with a timed safety net in case that frame is
// delayed; a second `show()` on an already-visible window is a no-op.
if (isTauri()) {
  const show = () => { getCurrentWindow().show().catch(() => { /* already visible / not ready */ }); };
  requestAnimationFrame(() => requestAnimationFrame(show));
  window.setTimeout(show, 2000);
}
