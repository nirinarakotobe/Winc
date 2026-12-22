# Appearance on `mine`

The fork adopted v0.3.1030 in commit `5c45beedd666544c7e075e195e84a7097a438945`. Its first parent is `mine` at `5f1a26587` and its second parent is the upstream release at `4e1a8ee9ec47c1be8afe86859c3a35119c94c872`. Run `git diff --stat 5c45beedd^2 5c45beedd` to list the 35 files that differ from upstream. Paths below are relative to `crates/`.

| Feature | Code and behavior to preserve | Checks |
|---|---|---|
| Cards and flat mode | `winc-layout/src/lib.rs`, `winc-app/src/app/lifecycle/{corners,title_bar,window/layout}.rs`, `app/git/panel.rs` and `app/input/mouse`. When `ui.cards` is true, the margin and gap are 6 and the radius is 10. When false or absent, the values are 1, 1 and 0. | Toggle at runtime, restart, hide the sidebar and status bar, resize panels, drag Git dividers, and open search and the terminal. |
| JSON themes | `winc-theme/src/{custom,lib,palettes,veil,winc}.rs`. Set `colors.sidebar`, `colors.editor` and `colors.terminal` independently. Missing keys fall back to `card` when provided. Preserve the original palette when there are no overrides. | Test built-in light and dark themes, legacy JSON, export and reload, invalid values, and partial overrides. Check the sidebar, editor, terminal grid and list, Git history, and selection contrast. |
| Tab close button | `winc-app/src/view/workspace/top_bar.rs` and `view/terminal{,/tabs}.rs`. When `ui.tabCloseLeft` is true, the X appears on the left. Otherwise it appears on the right. | In the editor and terminal, check rendering and hit targets on both sides, hover, narrow tabs, selection, dragging, and closing tabs with unsaved changes. |
| Settings | `winc-config/src/config.rs` and `config/fields.rs`, `winc-layout/src/settings*`, `winc-app/src/app/settings/switches.rs`, `winc-i18n/locales/{en-US,zh-CN}/settings.ftl`. | Check labels, search, and persistence for each option independently. Also check rendering in Traditional Chinese. |

Try this partial theme in a test profile without changing the user's preferences.

```json
{"dark":true,"colors":{"card":"#202328","sidebar":"#15171A","editor":"#272B30"}}
```

The terminal should inherit `#202328`. Add a `terminal` override and confirm that the other two backgrounds stay the same.

## Known differences to investigate

- Upstream calculates `island_corners` from native corner radii, zoom, and distance to the edges. The fork uses four fixed radii. Compare normal, maximized, and full-screen windows with upstream at several zoom levels.
- Cards mode increases the margin from 1 to 6 points. The macOS window button geometry in `app/lifecycle/events.rs` and `TRAFFIC_LIGHT_LEFT` in `winc-theme` still assume 1 point. Check for a possible 5-point offset relative to the tab bar with the sidebar open and closed. The actual visual offset has yet to be measured.

## Regression tests

Find `cards_setting_round_trips`, `tab_close_position_round_trips`, `custom_panel_backgrounds_are_independent`, `missing_panel_colors_fall_back_to_card`, `older_themes_keep_their_existing_panel_backgrounds`, and `close_button_position_changes_and_both_positions_close_the_tab`. Check their results in the logs and investigate any missing tests. Settings and tab snapshots cover only part of the native UI. Also compare file opening and saving, split panes, Git, terminal input, and new release features with upstream.
