# Photo Editor Pro

A fast photo editor that runs in the browser. Photos are processed on the visitor's own device and are never uploaded.

## Run it

Open `public/index.html` in a browser. There is nothing to install or build.

## Deploy to Vercel

Import this project in Vercel and keep the "Other" framework preset with no build command. Vercel serves the `public` folder. Or run `npx vercel` in this folder.

`vercel.json` only adds security headers.

## Tools

- **Light:** brightness, contrast, exposure, color strength, bright areas, with a live color chart
- **Filters:** 13 color looks, sharpen, soften, blur, outlines, embossed, a custom 3×3 grid, and four black and white styles
- **Crop:** drag to crop, fixed shapes, exact pixels, turn, mirror, straighten, move
- **Background:** remove a plain background
- **Text, Draw, Layers:** words, brush strokes and pictures on top of the photo, each movable, resizable and reorderable
- **Objects:** finds, counts and measures objects, crops to one, or colors each one
- **Details:** photo and print size, cross lines, bright-area charts
- Named history with unlimited undo, before and after comparison, and saving as PNG, JPEG or WebP

Light, Filters and Background change the photo only, not the layers on top of it. Closing the page loses the edits. Photos over 24 megapixels are scaled down when opened.

## Shortcuts

| Keys | Action |
|---|---|
| Ctrl+O, Ctrl+S | Open, save |
| Ctrl+Z, Ctrl+Shift+Z | Undo, redo |
| A F C B | Light, Filters, Crop, Background |
| T D L O I | Text, Draw, Layers, Objects, Details |
| [ ] | Smaller or larger brush |
| Arrow keys, Delete, Ctrl+D | Nudge, delete or copy the selected layer (Shift for bigger steps) |
| Space and drag | Move the view while drawing |
| `\` | Compare |
| + − 0 1 | Zoom in, zoom out, show all, real size |
| Enter, Esc | Apply crop, clear crop |

## Files

- `public/index.html`: page and styles
- `public/app.js`: interface, history, saving
- `public/layers.js`: text, drawings and pictures on top of the photo
- `public/logo.svg`, `public/apple-touch-icon.png`: logo, browser tab icon and phone home screen icon
- `public/engine.js`: all image processing, run on two background threads (one for live previews, one for full quality)
- `test_engine.cjs`: engine checks, run with `node test_engine.cjs`

Needs a current Chrome, Edge or Firefox, or Safari 17.5 or later.

## License

MIT
