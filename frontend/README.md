# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the Oxlint configuration

If you are developing a production application, we recommend enabling type-aware lint rules by installing `oxlint-tsgolint` and editing `.oxlintrc.json`:

```json
{
  "$schema": "./node_modules/oxlint/configuration_schema.json",
  "plugins": ["react", "typescript", "oxc"],
  "options": {
    "typeAware": true
  },
  "rules": {
    "react/rules-of-hooks": "error",
    "react/only-export-components": ["warn", { "allowConstantExport": true }]
  }
}
```

See the [Oxlint rules documentation](https://oxc.rs/docs/guide/usage/linter/rules) for the full list of rules and categories.

## ResearchOS workspace

The shell is a workstation layout: a compact top bar (project switcher, command
search, running-research indicator, server status, theme toggle), a resizable project
explorer on the left, tabbed views in the centre, and a resizable Inspector on the
right. Both side panels collapse; their sizes are saved in `localStorage`, as are the
open tabs for each project. Overview is pinned; other views open as tabs from the
explorer or the command palette.

- Explorer groups: Project (Overview, Coordinator, Activity), Literature (Sources),
  Knowledge (Evidence, Graph, Memory), Data, Documents (Reports), Ask (chat), and
  recent runs. The `+` button adds papers, documents, notes or the demo corpus.
- Inspector: selecting a chat citation, an Evidence claim or a graph node shows its
  provenance chain, superseded claims, contradictions and sources.
- Command palette (`Ctrl+K` / `⌘K`): open views, add material, switch or create
  projects, toggle panels or theme, and ask a question directly.
- Theme: light by default, dark on request or when the OS prefers it. All colours,
  spacing, radii and graph node colours are tokens in `src/styles/tokens.css`; fonts
  are IBM Plex Sans and Mono, bundled locally.

The graph supports search, node-type filtering, pan/zoom, and node selection. Graph
statistics are polled every 2.5 seconds, and the full graph is reloaded when the
project graph revision changes (or when manually refreshed).
