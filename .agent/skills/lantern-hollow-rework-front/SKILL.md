---
name: lantern-hollow-frontend-rework
description: Rework and polish the Lantern Hollow social deduction game UI (TypeScript/React) to elevate visual atmosphere, readability, and ergonomics while preserving the 3-column game layout and backend/WebSocket state contracts. Use when asked to rework, restyle, or improve the Lantern Hollow frontend.
---

# Lantern Hollow Frontend Rework

## Summary

Upgrade Lantern Hollow's dark-fantasy / Victorian mystery UI from wireframe-level styling to a rich, atmospheric, and highly legible game interface without breaking the existing 3-column board layout, WebSocket events, or API contracts.

## Visual & UX Direction

- **Theme**: Candlelit Victorian gothic / occult social deduction (warm amber/gold lantern glow `#D4A359` / `#F5C469`, deep obsidian/plum surfaces `#0E0C12` / `#17141F`, aged parchment text `#EDE6D6`, muted warm gray `#9E9589`).
- **Typography Hierarchy**:
  - Use a clean, high-legibility sans-serif (`Inter`, `Plus Jakarta Sans`, or system UI) for all chat messages, player notes, dropdowns, badges, and timers.
  - Reserve the decorative/serif display font strictly for titles (`LANTERN HOLLOW`, `CODEX`, role names, phase banners).
- **Readability & Contrast**:
  - Eliminate low-contrast dark-on-dark labels. Dead player indicators (e.g., `(mort)`), suspicion dropdowns, and timestamps must meet readable contrast ratios.
  - Visually distinguish dead players via desaturated styling, a clear skull/candle-out badge, and muted opacity rather than unreadable dark red text.
- **Game Feel & Depth**:
  - Give the central Round Table & Codex physical depth (subtle radial vignette, warm lantern glow on the active/speaking phase, distinct seated tokens with crisp status rings for alive, dead, and current player).
  - Add tactile hover/focus states, smooth phase transitions (Day / Night), and clear visual hierarchy in the chat (distinct styling for public square vs. private whispers and system notices).

## Steps

1. **Inspect frontend stack & contracts**: Read `package.json`, Tailwind/CSS config, theme variables, and state/WebSocket hooks before touching any file.
2. **Preserve core layout & game logic**: Keep the existing 3-column architecture (Left: Chat/Notes/Votes tabs; Center: Round Table, Codex & Secret Role footer; Right: Guests & suspicion selectors) and all backend/WebSocket payload contracts intact.
3. **Establish design tokens & typography**: Update CSS variables / Tailwind theme for colors, surfaces, borders, shadows, and font pairings (serif for headers, sans-serif for body/chat/controls).
4. **Upgrade components incrementally**:
   - **Top HUD**: Crisp phase indicator (`TOUR 2`, `PHASE JOUR` / `NUIT`), alive counter, connection pill, and private message quota banner.
   - **Left Panel**: Readable chat bubbles/entries, clear tab indicators (`Chat`, `Notes`, `Votes`), distinct whisper channels, and an ergonomic message composer.
   - **Center Table & Role Card**: Enhanced circular seating layout, clear `(vous)` highlight, accessible Codex button, and a richer Secret Role card (`VEILLEUR`, etc.) at the bottom.
   - **Right Panel**: High-contrast guest cards, readable suspicion dropdowns, and clear vote availability badges.
5. **Verify build & UI states**: Run `tsc`, linter, and build commands; verify Day/Night states, alive/dead states, chat scrolling, and responsive behavior on smaller viewports.
6. **Summarize changes**: Output a concise Markdown report of visual/UX improvements, modified files, and verification checks.

## Gotchas

- Do not alter WebSocket event names, API endpoints, vote submission logic, or suspicion state shapes during the UI rework.
- Do not use decorative/fantasy fonts on chat messages, form inputs, or small labels.
- Do not install heavy external UI libraries unless already present in `package.json` or explicitly approved.
- Keep desktop 100vh viewport fit intact so the game board never forces awkward outer page scrolling during a match.