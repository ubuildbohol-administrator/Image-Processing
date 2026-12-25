# Photo Editor Pro

A powerful, desktop-grade image processing application built with Python and a modern web-based UI. Features pure-Python image processing algorithms, real-time histogram analysis, object detection, and an intuitive drag-and-drop interface — no heavy ML dependencies required.

![Python](https://img.shields.io/badge/Python-3.8%2B-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![UI](https://img.shields.io/badge/UI-WebView%2BTailwind-orange)

## ✨ Features

### 🎨 Image Processing (Pure Python)
- **Color Filters**: Warm Glow, Vintage, Sepia, Cool Arctic, Vivid, Sunset, Matte, Lush Green, Dreamy, Invert, Fade, Color Boost
- **Convolution Kernels**: Smoothing, Gaussian Blur, Sharpening, Edge Detection, Emboss, Custom 3×3 Kernel Editor
- **Thresholding**: Binary, Average, Adaptive (integral-image based), Limit Thresholding with dual sliders
- **Fine-Tune Adjustments**: Brightness, Contrast, Exposure, Saturation, Highlights — all via real-time LUTs
- **Segmentation**: Full-image background removal with soft feathering + spill suppression, and localized ROI segmentation with multicolor object painting

### 🔧 Transform Tools
- Rotate (90° CW/CCW, custom angle)
- Horizontal / Vertical Flip
- Shift (X/Y offset)
- Crop with visual selection overlay
- Center crosshair marker with custom coordinate input

### 🤖 Object Detection (No ML Required)
- Edge-based connected-component analysis
- Union-Find fragment merging
- Overlap-aware box consolidation
- Interactive SVG overlay with click-to-inspect details
- Per-object area, centroid, and bounding box metrics

### 📊 Real-Time Analytics
- **RGB Histogram**: Per-channel frequency analysis with alpha-aware filtering
- **Binary Projection**: Horizontal and vertical bright-pixel sum charts
- **Footer Metrics**: Image dimensions, total area, detected object area, object count

### 🖥️ Modern UI
- Split-screen Original vs. Filtered view
- Mode-based section locking (Crop, Adjustments, Filters, Object Detection)
- Undo/Redo history (up to 30 steps)
- Responsive Tailwind CSS styling
- Drag-and-drop ROI selection for localized segmentation

## 🚀 Getting Started

### Prerequisites
- Python 3.8 or higher
- pip package manager

### Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/photo-editor-pro.git
cd photo-editor-pro

# Install dependencies
pip install pywebview Pillow

# Run the application
python Image_Processing.py
```

### Dependencies
| Package | Purpose |
|---------|---------|
| `pywebview` | Desktop webview window with JS-Python bridge |
| `Pillow` | Image I/O, pixel access, and basic transforms |

> **Note**: All image processing algorithms are implemented in pure Python — no OpenCV, NumPy, or TensorFlow required.

## 🎯 Usage

1. **Load an image**: Click `Publish` (or `Download` to save)
2. **Choose a mode**: Switch between Crop, Adjustments, Filters, or Object Detection via the top navigation
3. **Apply effects**: Click presets, drag sliders, or draw convolution kernels
4. **Undo anytime**: Use the Undo button or Reset to start fresh
5. **Save your work**: Export as PNG or JPEG

### Keyboard Shortcuts
| Action | Shortcut |
|--------|----------|
| Undo | Click UI button |
| Crop Mode | Click "Crop" tab |
| Object Detection | Click "Object Detection" tab → Run |

## 🧠 Architecture

```
┌─────────────────────────────────────┐
│           UI Layer (HTML/JS)        │  ← Tailwind CSS, SVG overlays
│  ┌─────────────┐  ┌─────────────┐   │
│  │   Original  │  │   Filtered  │   │
│  └─────────────┘  └─────────────┘   │
├─────────────────────────────────────┤
│         Bridge (pywebview API)      │  ← JS ↔ Python communication
├─────────────────────────────────────┤
│        EditorAPI (Python)           │  ← State management, history
│  ┌─────────────┐  ┌─────────────┐   │
│  │  Transform  │  │   Effects   │   │
│  │  (crop, rot)│  │  (LUT, conv)│   │
│  └─────────────┘  └─────────────┘   │
│  ┌─────────────┐  ┌─────────────┐   │
│  │  Detection  │  │  Histogram  │   │
│  │  (union-find│  │  (pure py)  │   │
│  └─────────────┘  └─────────────┘   │
└─────────────────────────────────────┘
```

### Key Design Decisions
- **Pure Python processing**: No heavy dependencies; runs on any Python-capable machine
- **LUT-based adjustments**: Per-channel lookup tables for O(1) per-pixel operations
- **Integral images**: O(1) box-mean for adaptive thresholding
- **8-connectivity**: Better diagonal edge handling in segmentation and detection
- **Soft masking**: Feathered alpha edges with bilateral edge snapping for natural cutouts

## 📁 Project Structure

```
photo-editor-pro/
├── Image_Processing.py      # Main application (API + HTML template)
├── README.md                # This file
├── LICENSE                  # MIT License
└── assets/
    └── screenshots/         # UI screenshots for documentation
```

> **Note**: This is a single-file application. The HTML/CSS/JS UI is embedded as a Python string constant, making deployment as simple as copying one file.

## 🛠️ Advanced Features

### Custom Convolution Kernel
Navigate to **Filters → Convolution → Custom Kernel** and input a 3×3 matrix. The app auto-detects brightness kernels (centre=2, rest=0) and applies an optimized LUT path.

### Localized Segmentation
1. Click **BG Remove → Localized Seg**
2. Draw a rectangle on the image to define the ROI
3. The app segments objects within that region using background estimation from ROI corners, 8-connected component labeling, and deterministic multicolor painting

### Object Detection Pipeline
1. Click **Object Detection → Run Detection**
2. Python performs: grayscale → corner background estimation → binary threshold → union-find labeling → bounding box extraction → fragment merging → containment filtering
3. Click any detected object in the right pane to see its area, centroid, and dimensions

## 🤝 Contributing

Contributions are welcome! Areas for improvement:
- [ ] Add more convolution presets (Sobel, Prewitt, Laplacian of Gaussian)
- [ ] Implement batch processing for multiple images
- [ ] Add export formats (WebP, TIFF, BMP)
- [ ] Keyboard shortcuts for power users
- [ ] Plugin system for custom filters

## 📄 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

## 🙏 Acknowledgments

- Built with [pywebview](https://pywebview.flowrl.com/) for the desktop webview bridge
- Styled with [Tailwind CSS](https://tailwindcss.com/) via CDN
- ITU-R BT.601 luminance coefficients for accurate grayscale conversion
- Union-Find algorithm for efficient connected-component labeling

---

<p align="center">
  Made with ❤️ and pure Python math
</p>
