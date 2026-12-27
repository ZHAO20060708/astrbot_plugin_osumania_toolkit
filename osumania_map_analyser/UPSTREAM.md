# ManiaMapAnalyser snapshot

Source: https://github.com/LeoBlackMT/osumania_map_analyser
Version: **3.1.0**. Commit: `ecd544f` (2026-12-24). Synced 2026-12-26.

`ManiaMapAnalyser by Leo_Black/` contains the upstream browser frontend and its analysis dependencies (including Mixed, Azusa, Roxy, Polaris, XDC1, Proj7k, Sunny, Daniel, Companella, Etterna WASM, ReworkPP, LaneAcc).

Local differences:
- `styles/font.css`, `styles/osu-font.css` and `styles/fonts/` retain the plugin's open-source font overrides (WenYuan Rounded SC + Outfit + Space Grotesk) instead of Torus.
- Static screenshots run through `bridge/render_bridge.html` / `bridge/render_bridge.js` without starting the upstream game connection, telemetry, or desktop shell IPC.
- `contentBar === "Full"` maps to upstream `combinedMode` (`["Pattern", "Etterna", "Graph", "ReworkPP"]`) inside `bridge/render_bridge.js` so existing plugin configs keep showing all four sections.

The Python fallback estimator path (`algorithm/estimator/` and `algorithm/mapview.py`) is synced against [LeoBlackMT/nonebot-plugin-osumania-toolkit](https://github.com/LeoBlackMT/nonebot-plugin-osumania-toolkit) commit `68c3569` (`v1.1.4`, 2026-11-15), preserving AstrBot imports and lazy `onnxruntime` loading in `companella.py`.

To sync again, compare `ManiaMapAnalyser by Leo_Black/` against commit `ecd544f`, update it as one dependency set while preserving `styles/font.css`, `styles/osu-font.css`, and `styles/fonts/`, and update `bridge/` imports/DOM if upstream moves modules.
