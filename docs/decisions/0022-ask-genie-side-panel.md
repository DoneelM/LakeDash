# 0022. Ask Genie: a button at the bottom right and a side panel that doesn't cover the dashboard

- **Status:** In progress
- **Date:** 2026-12-02 (proposal on `feature/genie-side-panel`)
- **Links:** pull request "Ask Genie side panel"

## Context
Ask Genie (decision 0006) was a wide bar centred at the bottom of the dashboard. Opening it showed a panel up to
760px wide and 74% of the screen high, in front of the dashboard. People read a Genie answer to check it against the
numbers it is about, and the panel covered those numbers: they had to close it to compare.

## Decision
- **Button:** "Ask Genie" with a genie lamp icon (an inline SVG built in `src/static/genie.js`, in the theme's
  `--accent` colour) at the bottom right of the window, 16px from the edges. While Genie works or has an unread
  answer it says "Genie is working…" or "Genie has answered". The panel header shows the same lamp.
- **Panel:** full height down the right-hand side, `clamp(360px, 30vw, 480px)` wide (`--pg-w` in
  `src/static/genie.css`). The conversation scrolls in the middle; what is sent with the question and the question
  box stay at the bottom.
- **The dashboard makes room:** opening the panel adds `pg-docked` to the page, which gives `.pn-main` a right margin
  the width of the panel. The dashboard narrows instead of being covered, and `genie.js` fires a window `resize`
  event on open and close, so `dash.onData` handlers and `kit` maps redraw at the new width (the same as hiding the
  navigation does).
- **Narrow screens:** below 900px wide there isn't room for both, so the panel covers the page (480px wide, full
  width below 640px).
- The panel is a `complementary` region rather than a dialog. Escape still closes it, and focus returns to the
  button.

## Why
- Genie answers are most useful next to the dashboard figures they explain.
- The bottom right is where people expect a chat button, and it is the side the panel opens on.
- Narrowing the dashboard reuses the layout pages already handle when the navigation is hidden or shown.

## Limitations
- With the navigation and the panel both open, the dashboard is about 700px narrower; on a 1440px screen pages
  fall back to fewer columns.
- Only what redraws on `resize` follows the new width. A page that sizes something once on load keeps its old
  width until it next redraws.
- The browser's page scrollbar sits at the right edge of the window, over the panel's edge.
- The panel isn't resizable and doesn't remember being open between pages. The conversation doesn't carry over
  either (unchanged from decision 0006).

## Alternatives considered
- **An overlay panel on the right** (covering part of the dashboard). Simpler, but still covers content.
- **A resizable panel.** Possible later; the fixed width keeps the change small.

## Changing it later
The width is `--pg-w` in `src/static/genie.css`. The narrow-screen cut-off is the `900px` media query there. The
lamp is `lamp()` in `src/static/genie.js`.

## Links
- Decision 0006 (Ask Genie as the viewer).
- [DESIGN.md](../DESIGN.md) "Ask Genie"; [AUTHORING.md](../AUTHORING.md) "Ask Genie (optional)";
  [OPERATIONS.md](../OPERATIONS.md) "Ask Genie".
- `src/static/genie.js`, `src/static/genie.css`, `tests/js/genie.test.mjs`.
