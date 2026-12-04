# Remote screen renderer

The Elite screen preview (`ui/src/lib/remote`) draws with the remote's own firmware
drawing code, built for WebAssembly by dida-remote (https://github.com/Bacinac/dida-remote),
a fork of HarmonyNG (https://github.com/iranl/harmony-ng), MIT, see `LICENSE`.

| File | Origin |
|---|---|
| `remote_preview.js`, `remote_render.js`, `remote_render.wasm` | `tools/remote_render/build.sh --wasm`, dida-remote main `ec9e3327`, emsdk 7.0.1 |
| `themes/<name>.tar`, `themes/index.json` | `tools/remote_render/build_theme.py --tar`, same commit; each package carries its own `LICENSES.md` (Phosphor and Tabler Icons MIT, Simple Icons CC0 1.0, Inter SIL OFL 1.1) |

Inside the WebAssembly: nanosvg (zlib), stb_image / stb_image_write (public domain or MIT),
cJSON (MIT). Stock Logitech assets are not included.

Replace all of them together from one build of a pushed dida-remote commit
(`docker compose run --rm builder tools/remote_render/build.sh --wasm`), and change
`RENDER_BUILD` in `ui/src/lib/remote/renderer.ts` to that commit.
