# Third-party notices

## Pine

Parts of `client/src/index.css`, `client/src/components/pulse.tsx`,
`client/src/components/status-mark.tsx`, `client/src/components/StreamdownMarkdown.tsx`,
`client/src/components/ai-elements/`, and `client/src/components/ui/` are copied or
adapted from Pine:

- Source: https://github.com/pmndre/pine (commit `2f42823d`)
- Copyright (c) 2026 Paul Henschel
- License: MIT

Verbatim / minimal-edit files (import path unified to `@/lib/utils`):

- `src/components/pulse.tsx` (from `desktop/src/components/pulse.tsx`)
- `src/components/ui/alert.tsx`
- `src/components/ui/command.tsx`
- `src/components/ui/empty.tsx`
- `src/components/ui/field.tsx`
- `src/components/ui/input-group.tsx`
- `src/components/ui/kbd.tsx`
- `src/components/ui/label.tsx`
- `src/components/ui/skeleton.tsx`
- `src/components/ui/spinner.tsx`
- `src/components/ui/table.tsx`
- `src/components/ui/textarea.tsx`

Adapted files (Pine `base-nova` tokens, Streamdown/Shiki `--code-*` markdown theme,
`ai-elements` primitives, status indicators, and Tailwind classes ported onto Lavender's
Radix UI primitives with `asChild` preserved; pink/purple `#d0679d`/`#f087bd` and
Electron-specific translucency/titlebar rules removed):

- `src/index.css` (includes Pine `@theme static` font stacks, 5-level surface roles, `--plan`/`--chart-1..5`, `--code-*` syntax tokens, and scroll-driven `scroll-fade-x`/`scroll-fade-y`)
- `src/lotionThemes.ts` (adopts Pine's `readableColor` contrast solver and full semantic + `--code-*` syntax token derivation from `desktop/src/themes/`)
- `src/components/status-mark.tsx` (adapted from `desktop/src/components/status-mark.tsx`)
- `src/components/StreamdownMarkdown.tsx` (adapted from `desktop/src/markdown.tsx`)
- `src/components/ai-elements/bubble.tsx` (adapted from `desktop/src/components/ui/bubble.tsx`)
- `src/components/ai-elements/code-block.tsx` (adapted from `desktop/src/components/ui/code-block.tsx`)
- `src/components/ai-elements/message.tsx` (adapted from `desktop/src/components/ui/message.tsx`)
- `src/components/ai-elements/trace.tsx` (adapted from `desktop/src/components/ui/trace.tsx`)
- `src/components/ui/alert-dialog.tsx` (adapted from `desktop/src/components/ui/alert-dialog.tsx` onto Radix AlertDialog)
- `src/components/ui/avatar.tsx`
- `src/components/ui/badge.tsx`
- `src/components/ui/button.tsx`
- `src/components/ui/button-group.tsx`
- `src/components/ui/card.tsx`
- `src/components/ui/checkbox.tsx`
- `src/components/ui/collapsible.tsx`
- `src/components/ui/context-menu.tsx`
- `src/components/ui/dialog.tsx`
- `src/components/ui/dropdown-menu.tsx`
- `src/components/ui/input.tsx`
- `src/components/ui/item.tsx`
- `src/components/ui/popover.tsx`
- `src/components/ui/progress.tsx`
- `src/components/ui/scroll-area.tsx`
- `src/components/ui/select.tsx` (adapted from `desktop/src/components/ui/select.tsx` onto Radix Select)
- `src/components/ui/separator.tsx`
- `src/components/ui/sheet.tsx`
- `src/components/ui/sidebar.tsx`
- `src/components/ui/slider.tsx`
- `src/components/ui/switch.tsx`
- `src/components/ui/toggle.tsx`
- `src/components/ui/toggle-group.tsx`
- `src/components/ui/tooltip.tsx`

Lavender-authored components written in Pine's visual style (仿写, built on the ported
Pine primitives above rather than copied from Pine source):

- `src/components/printed.tsx` (diff/output wrapper built on `src/components/ai-elements/code-block.tsx`)
- `src/SidebarHelpers.tsx`, `src/Sidebar.tsx`, `src/App.tsx`, `src/ThreadView.tsx`,
  `src/ThreadContextPanel.tsx`, `src/RightPanel.tsx`, `src/TaskDetail.tsx` (Slice 3 workspace
  shell, thread stream, side panels, and task detail views styled to match Pine)
- `src/SettingsDialog.tsx`, `src/SearchDialog.tsx`, `src/PageView.tsx`, `src/PanelView.tsx`,
  `src/WorkersDialog.tsx`, `src/CreateThreadDialog.tsx`, `src/GitHubConnector.tsx`,
  `src/LocalDirectoryConnector.tsx`, `src/MailConnector.tsx` (Slice 4 settings dialog with
  flat `FieldSeparator` + `ToggleGroup`, `CommandDialog` search palette, sub-pages, connector
  cards with `CardFooter` + `Skeleton` + `Empty`, and dialogs styled to match Pine;
  `src/components/ui/card.tsx` retired its legacy `tray` variant back to Pine's stock `Card`)

```
MIT License

Copyright (c) 2026 Paul Henschel

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Paradev UI

Parts of `client/src/components/`, `client/src/hooks/use-overflow-fade.ts` and
existing Radix wrappers in `client/src/components/ui/` are vendored from the
Paradev UI package:

- Source: https://github.com/ParadevAI/Paradev (`packages/ui`)
- Copyright (c) 2025-2026 Superset Inc.
- License: MIT

Vendored files:

- `src/lib/utils.ts`
- `src/hooks/use-overflow-fade.ts`
- `src/components/ui/button.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/input.tsx` (native input wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/textarea.tsx` (replaced by Pine `base-nova` pure textarea)
- `src/components/ui/scroll-area.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/separator.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/tooltip.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/dropdown-menu.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)
- `src/components/ui/dialog.tsx` (Radix wrapper preserved; styles updated to Pine `base-nova`)

Local edits are limited to relative import paths, the removal of the Lingui
`Trans` macro in `dialog.tsx`, and palette/style updates matched to Lavender
and Pine. Each vendored file carries a header comment pointing back here.

```
MIT License

Copyright (c) 2025-2026 Superset Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
