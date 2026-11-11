# Third-party notices

## Paradev UI

Parts of `client/src/components/`, `client/src/hooks/use-overflow-fade.ts` and the
dark-theme tokens in `client/src/index.css` are vendored from the Paradev UI
package:

- Source: https://github.com/ParadevAI/Paradev (`packages/ui`)
- Copyright (c) 2025-2026 Superset Inc.
- License: MIT

Vendored files:

- `src/lib/utils.ts`
- `src/hooks/use-overflow-fade.ts`
- `src/components/overflow-fade/OverflowFadeContainer.tsx`
- `src/components/overflow-fade/fade-edge.css`
- `src/components/ui/button.tsx`
- `src/components/ui/input.tsx`
- `src/components/ui/textarea.tsx`
- `src/components/ui/scroll-area.tsx`
- `src/components/ui/separator.tsx`
- `src/components/ui/tooltip.tsx`
- `src/components/ui/dropdown-menu.tsx`
- `src/components/ui/dialog.tsx`

Local edits are limited to relative import paths, the removal of the Lingui
`Trans` macro in `dialog.tsx`, and palette values matched to Lavender. Each
vendored file carries a header comment pointing back here.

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
