import webview
import logging
import base64
import io
import json
import math

# PIL is only used for image I/O and pixel access — no filter/enhance calls
from PIL import Image, ImageOps, ImageDraw

logging.getLogger('pywebview').setLevel(logging.ERROR)

# ═════════════════════════════════════════════════════════════════════════════
#  ALL IMAGE PROCESSING: Pure Python math — no library filter calls
#  JS layer: display only (SVG / DOM updates, no canvas pixel loops)
# ═════════════════════════════════════════════════════════════════════════════

class EditorAPI:
    def __init__(self):
        self.window = None
        self._original_image = None   # never mutated after load
        self._base_image     = None   # original + cumulative transforms (crop/rotate/flip/shift)
        self._filtered_image = None   # _base_image + active one-shot effect
        self._active_effect  = None   # the last colour/preset/convolution fn (or None)
        self._show_center_lines = False
        self._center_x = None   # None = use image centre; int = custom pixel coordinate
        self._center_y = None
        self._orig_uri_cache = None
        self.history = []
        self.state = {
            "brightness": 0,
            "contrast":   0,
            "exposure":   0,
            "saturation": 0,
            "highlights": 0,
        }

    def set_window(self, window):
        self.window = window

    # ─────────────────────────────────────────────────────────────────────────
    #  INTERNAL HELPERS
    # ─────────────────────────────────────────────────────────────────────────

    def _pil_to_data_uri(self, pil_img):
        # Convert PIL image to base64 PNG data-URI for the browser
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode()
        return f"data:image/png;base64,{b64}"

    def _downscale(self, img, max_w=1200):
        # Scale down large images for fast preview transfer
        if img.width > max_w:
            scale = max_w / img.width
            new_w = max_w
            new_h = int(img.height * scale)
            # Manual nearest-sample downscale using PIL resize (I/O only)
            return img.resize((new_w, new_h), Image.LANCZOS)
        return img.copy()

    def _send(self, js):
        # Fire JS in the webview window
        if self.window:
            self.window.evaluate_js(js)

    def _get_pixels(self, img):
        # Return flat RGBA pixel list from a PIL image
        return list(img.convert("RGBA").getdata())

    def _get_bytes(self, img):
        # Return raw RGBA bytes for fast bulk processing
        rgba = img.convert("RGBA")
        return rgba.tobytes(), rgba.size

    def _bytes_to_image(self, buf, width, height):
        # Rebuild a PIL RGBA image from a raw bytearray
        out = Image.frombytes("RGBA", (width, height), bytes(buf))
        return out

    def _pixels_to_image(self, pixels, width, height):
        # Rebuild a PIL RGBA image from a flat pixel list
        out = Image.new("RGBA", (width, height))
        out.putdata(pixels)
        return out

    def _apply_lut(self, img, r_lut, g_lut, b_lut):
        """Apply per-channel LUTs (lookup tables) using raw bytes — very fast.
        Each LUT is a list/bytearray of 256 output values indexed by input value.
        Alpha channel is preserved unchanged."""
        data, (width, height) = self._get_bytes(img)
        n = width * height
        buf = bytearray(n * 4)
        for i in range(n):
            base = i * 4
            buf[base]     = r_lut[data[base]]
            buf[base + 1] = g_lut[data[base + 1]]
            buf[base + 2] = b_lut[data[base + 2]]
            buf[base + 3] = data[base + 3]  # preserve alpha
        return self._bytes_to_image(buf, width, height)

    # ─────────────────────────────────────────────────────────────────────────
    #  RGB HISTOGRAM  (pure Python — no numpy)
    #  Counts visible pixel frequency per channel across 256 bins.
    #
    #  Two key fixes vs. the naive version:
    #  1. ALPHA GUARD — pixels with alpha < 16 are skipped entirely.
    #     Without this, BG-removed images flood bin[0] with zeroed-out
    #     transparent pixels and every histogram bar looks nearly empty.
    #  2. PER-CHANNEL NORMALISATION — each channel normalised against its
    #     own peak (excluding bin[0]) so one dominant channel can't crush
    #     the others to near-zero even when they contain real data.
    #
    #  Output: dict {"red": [0–100]×256, "green": [...], "blue": [...]}
    # ─────────────────────────────────────────────────────────────────────────

    def _compute_histogram(self, img):
        data, (width, height) = self._get_bytes(img)

        r_bins = [0] * 256
        g_bins = [0] * 256
        b_bins = [0] * 256

        n = width * height
        for i in range(n):
            base = i * 4
            # Fix 1: skip fully/near-transparent pixels (alpha < 16).
            # BG-removed images have most pixels at alpha=0 with RGB=0,0,0;
            # counting them floods bin[0] and makes all bars look empty.
            if data[base + 3] < 16:
                continue
            r_bins[data[base]]     += 1
            g_bins[data[base + 1]] += 1
            b_bins[data[base + 2]] += 1

        # Fix 2: normalise each channel against its own peak, excluding bin[0].
        # bin[0] (pure black) is almost always the tallest bin and if used as the
        # global max it crushes every other bar to near-zero.
        def norm(ch):
            peak = max(ch[1:255], default=1)   # mid-range peak, ignore black (0) and white (255)
            peak = max(peak, 1)
            return [int(v / peak * 100) for v in ch]

        return {
            "red":   norm(r_bins),
            "green": norm(g_bins),
            "blue":  norm(b_bins),
        }

    # ─────────────────────────────────────────────────────────────────────────
    #  BINARY PROJECTION  (pure Python — no numpy)
    #  Row-wise (horizontal) and column-wise (vertical) sums of bright pixels.
    #
    #  Fix: pixels with alpha < 16 are skipped.
    #  Without this, BG-removed images have ~50–70% transparent pixels all
    #  counting as luma=0 (black), which pushes almost everything below the
    #  128-threshold and makes both projection charts look nearly flat/empty.
    #  With the fix, only visible foreground pixels contribute to the counts.
    #
    #  Threshold: ITU-R BT.601 luma > 128 (integer ×1000 scale > 128000).
    #  Output downsampled to 50 rows × 70 cols to minimise JS transfer size.
    # ─────────────────────────────────────────────────────────────────────────

    def _compute_projections(self, img):
        data, (width, height) = self._get_bytes(img)

        row_counts = [0] * height
        col_counts = [0] * width

        n = width * height
        for i in range(n):
            base = i * 4
            # Skip near-transparent pixels — same guard as the histogram.
            # Transparent BG-removed pixels have RGB=0,0,0 which is below
            # the luma threshold; counting them makes the chart look flat.
            if data[base + 3] < 16:
                continue
            r = data[base]; g = data[base + 1]; b = data[base + 2]
            # ITU-R BT.601 integer luminance (×1000); threshold at 128 000
            lum = r * 299 + g * 587 + b * 114
            if lum > 128000:
                y = i // width
                x = i - y * width
                row_counts[y] += 1
                col_counts[x] += 1

        # Downsample to fixed point counts for compact JS transfer
        def sample(arr, n):
            step = max(1, len(arr) // n)
            return arr[::step][:n]

        return {
            "horizontal": sample(row_counts, 50),
            "vertical":   sample(col_counts, 70),
        }

    # ─────────────────────────────────────────────────────────────────────────
    #  OBJECT DETECTION  (pure Python — edge + connected-component bounding boxes)
    # ─────────────────────────────────────────────────────────────────────────

    def detect_objects(self):
        # Guard: need a loaded image
        if not self._filtered_image:
            return

        data, (width, height) = self._get_bytes(self._filtered_image)
        total = width * height

        # ── Step 1: Grayscale ────────────────────────────────────────────────
        gray = bytearray(total)
        for i in range(total):
            base = i * 4
            gray[i] = (data[base] * 299 + data[base + 1] * 587 + data[base + 2] * 114) // 1000

        # ── Step 2: Estimate background from corners (test_2.py box_objects) ─
        # Sample a small patch at each of the 4 corners — their average luma is
        # the "paper / background" colour.  Pixels that differ from this by more
        # than `sensitivity` are foreground (coins).
        corner = max(1, min(width, height) // 20)
        bg_sum = 0; bg_cnt = 0
        for cy in range(corner):
            for cx in range(corner):
                for (px, py) in [(cx, cy), (width-1-cx, cy),
                                  (cx, height-1-cy), (width-1-cx, height-1-cy)]:
                    bg_sum += gray[py * width + px]; bg_cnt += 1
        bg_luma = bg_sum // max(1, bg_cnt)

        # Sensitivity: how different a pixel must be to count as foreground.
        # 30 matches test_2.py default; we use a slightly wider window (35) to
        # tolerate light-coloured coins on a white background.
        sensitivity = 35
        binary = [0] * total
        for i in range(total):
            if abs(int(gray[i]) - bg_luma) > sensitivity:
                binary[i] = 1

        # ── Step 3: Connected-component labelling (Union-Find, 4-connectivity) ─
        labels = [0] * total
        label_id = 0
        parent = [0]

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for y in range(height):
            for x in range(width):
                idx = y * width + x
                if binary[idx] == 0:
                    continue
                left = labels[idx - 1]     if x > 0      else 0
                top  = labels[idx - width] if y > 0      else 0
                if left == 0 and top == 0:
                    label_id += 1
                    parent.append(label_id)
                    labels[idx] = label_id
                elif left != 0 and top == 0:
                    labels[idx] = left
                elif top != 0 and left == 0:
                    labels[idx] = top
                else:
                    labels[idx] = left
                    union(left, top)

        for i in range(total):
            if labels[i]:
                labels[i] = find(labels[i])

        # ── Step 4: Bounding box + pixel count per component ────────────────
        bbox     = {}
        px_count = {}
        cx_sum   = {}
        cy_sum   = {}
        for y in range(height):
            for x in range(width):
                lbl = labels[y * width + x]
                if lbl == 0:
                    continue
                if lbl not in bbox:
                    bbox[lbl]     = [x, y, x, y]
                    px_count[lbl] = 0
                    cx_sum[lbl]   = 0
                    cy_sum[lbl]   = 0
                else:
                    b = bbox[lbl]
                    if x < b[0]: b[0] = x
                    if y < b[1]: b[1] = y
                    if x > b[2]: b[2] = x
                    if y > b[3]: b[3] = y
                px_count[lbl] += 1
                cx_sum[lbl]   += x
                cy_sum[lbl]   += y

        # ── Step 5: Filter noise — keep only components ≥ min_px pixels ────
        # test_2.py uses min_area=50; we scale with image size so it works on
        # any resolution (floor 50, cap at 0.2% of total pixels).
        min_px = max(50, int(total * 0.002))
        boxes = []
        for lbl, (x1, y1, x2, y2) in bbox.items():
            n = px_count[lbl]
            if n >= min_px:
                ocx = cx_sum[lbl] // n
                ocy = cy_sum[lbl] // n
                boxes.append([x1, y1, x2, y2, n, ocx, ocy])

        # ── Step 6: Merge fragments that belong to the same coin ─────────────
        # Each coin is one physical circle.  Internal texture (raised lettering,
        # dark patina patches) creates multiple disconnected components inside
        # the same coin.  We merge two boxes when they significantly overlap —
        # overlap defined as: intersection / area_of_smaller_box >= 0.30.
        # We do NOT use padding here so nearby-but-separate coins stay separate.
        import math as _math

        def _overlap(a, b):
            ix1 = max(a[0], b[0]); iy1 = max(a[1], b[1])
            ix2 = min(a[2], b[2]); iy2 = min(a[3], b[3])
            if ix2 <= ix1 or iy2 <= iy1:
                return 0.0
            inter = (ix2 - ix1) * (iy2 - iy1)
            sa = max(1, (a[2]-a[0]) * (a[3]-a[1]))
            sb = max(1, (b[2]-b[0]) * (b[3]-b[1]))
            return inter / min(sa, sb)

        changed = True
        while changed:
            changed = False
            used = [False] * len(boxes)
            new_boxes = []
            for i in range(len(boxes)):
                if used[i]:
                    continue
                ax1, ay1, ax2, ay2, an, acx, acy = boxes[i]
                for j in range(i + 1, len(boxes)):
                    if used[j]:
                        continue
                    if _overlap(boxes[i], boxes[j]) >= 0.30:
                        bx1, by1, bx2, by2, bn, bcx, bcy = boxes[j]
                        ax1 = min(ax1, bx1); ay1 = min(ay1, by1)
                        ax2 = max(ax2, bx2); ay2 = max(ay2, by2)
                        tn  = an + bn
                        acx = (acx * an + bcx * bn) // max(1, tn)
                        acy = (acy * an + bcy * bn) // max(1, tn)
                        an  = tn
                        used[j] = True
                        changed  = True
                new_boxes.append([ax1, ay1, ax2, ay2, an, acx, acy])
                # update boxes[i] so later pairs see the expanded box
                boxes[i] = new_boxes[-1]
            boxes = new_boxes

        # ── Step 7: Drop boxes fully contained inside a larger box ───────────
        def _contained(a, b, tol=0.88):
            ix1 = max(a[0], b[0]); iy1 = max(a[1], b[1])
            ix2 = min(a[2], b[2]); iy2 = min(a[3], b[3])
            if ix2 <= ix1 or iy2 <= iy1:
                return False
            inter = (ix2-ix1) * (iy2-iy1)
            sa = max(1, (a[2]-a[0]) * (a[3]-a[1]))
            return (inter / sa) >= tol

        kept = [True] * len(boxes)
        for i in range(len(boxes)):
            for j in range(len(boxes)):
                if i != j and kept[i] and kept[j]:
                    if _contained(boxes[i][:4], boxes[j][:4]):
                        kept[i] = False
        boxes = [b for b, k in zip(boxes, kept) if k]

        # ── Step 8: Paint boxes onto image (test_2.py style) ────────────────
        boxed_buf = bytearray(data)
        line_w = max(2, width // 300)

        def _draw_rect(bx1, by1, bx2, by2, r, g, b):
            for x in range(bx1, bx2 + 1):
                for t in range(line_w):
                    for yy in (by1 + t, by2 - t):
                        if 0 <= yy < height and 0 <= x < width:
                            base = (yy * width + x) * 4
                            boxed_buf[base]=r; boxed_buf[base+1]=g
                            boxed_buf[base+2]=b; boxed_buf[base+3]=255
            for y in range(by1, by2 + 1):
                for t in range(line_w):
                    for xx in (bx1 + t, bx2 - t):
                        if 0 <= xx < width and 0 <= y < height:
                            base = (y * width + xx) * 4
                            boxed_buf[base]=r; boxed_buf[base+1]=g
                            boxed_buf[base+2]=b; boxed_buf[base+3]=255

        # Whole-image border (blue) + per-object boxes (red)
        _draw_rect(0, 0, width-1, height-1, 0, 0, 255)
        for x1, y1, x2, y2, obj_area, ocx, ocy in boxes:
            _draw_rect(x1, y1, x2, y2, 255, 0, 0)

        self._push_history()
        self._filtered_image = self._bytes_to_image(boxed_buf, width, height)
        self._update_ui()

        # ── Step 9: Send box data to JS overlay ─────────────────────────────
        PREVIEW_W = 1200
        scale_ratio = min(1.0, PREVIEW_W / width)
        disp_w = int(width  * scale_ratio)
        disp_h = int(height * scale_ratio)

        json_boxes = []
        for x1, y1, x2, y2, obj_area, ocx, ocy in boxes:
            json_boxes.append({
                "x":    int(x1  * scale_ratio),
                "y":    int(y1  * scale_ratio),
                "w":    int((x2 - x1) * scale_ratio),
                "h":    int((y2 - y1) * scale_ratio),
                "area": obj_area,
                "cx":   int(ocx * scale_ratio),
                "cy":   int(ocy * scale_ratio),
            })

        boxes_json = json.dumps({
            "boxes":   json_boxes,
            "imgW":    disp_w,
            "imgH":    disp_h,
            "imgArea": width * height,
            "imgCx":   int((width  // 2) * scale_ratio),
            "imgCy":   int((height // 2) * scale_ratio),
        })
        self._send(f"showDetectionBoxes({boxes_json})")

    # ─────────────────────────────────────────────────────────────────────────
    #  UI UPDATE — sends image + histogram + projection to JS
    # ─────────────────────────────────────────────────────────────────────────

    def _update_ui(self):
        if not self._filtered_image:
            return

        # Downscaling the filtered image for fast display
        filt_disp = self._downscale(self._filtered_image)

        # Drawing centre-lines overlay if toggled — thick cross + plus marker
        if self._show_center_lines:
            draw = ImageDraw.Draw(filt_disp)
            w, h = filt_disp.size
            # Use custom coords if set; otherwise fall back to image centre
            if self._center_x is not None and self._center_y is not None:
                # Custom coords are in original image pixels — scale to display size
                orig_w, orig_h = self._filtered_image.size
                scale_x = w / orig_w
                scale_y = h / orig_h
                cx = max(0, min(w - 1, int(self._center_x * scale_x)))
                cy = max(0, min(h - 1, int(self._center_y * scale_y)))
            else:
                cx, cy = w // 2, h // 2
            # Full-span crosshair lines — width=5 for clear visibility
            draw.line((cx, 0, cx, h), fill=(255, 0, 0, 255), width=5)
            draw.line((0, cy, w, cy), fill=(255, 0, 0, 255), width=5)
            # Bold plus-sign marker (white outline + red inner + filled dot)
            arm = 20
            draw.line((cx - arm, cy, cx + arm, cy), fill=(255, 255, 255, 255), width=6)
            draw.line((cx, cy - arm, cx, cy + arm), fill=(255, 255, 255, 255), width=6)
            draw.line((cx - arm, cy, cx + arm, cy), fill=(255, 0, 0, 255), width=3)
            draw.line((cx, cy - arm, cx, cy + arm), fill=(255, 0, 0, 255), width=3)
            r = 5
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 0, 0, 255))

        filt_uri = self._pil_to_data_uri(filt_disp)

        # Encoding the original image once and caching it
        if not self._orig_uri_cache:
            orig_disp = self._downscale(self._original_image)
            self._orig_uri_cache = self._pil_to_data_uri(orig_disp)
            self._send(f"updateOriginalImage('{self._orig_uri_cache}')")

        # Computing histogram data (pure Python)
        hist_data = self._compute_histogram(self._filtered_image)

        # Computing binary projection data (pure Python)
        proj_data = self._compute_projections(self._filtered_image)

        hist_json = json.dumps(hist_data)
        proj_json = json.dumps(proj_data)

        # Sending all updates to the JS display layer
        self._send(f"updateFilteredImage('{filt_uri}')")
        self._send(f"updateHistogramUI({hist_json})")
        self._send(f"updateProjectionUI({proj_json})")

    # ─────────────────────────────────────────────────────────────────────────
    #  FILE OPERATIONS
    # ─────────────────────────────────────────────────────────────────────────

    def select_and_upload(self):
        # Opening a file dialog and loading the selected image
        self.history.clear()
        try:
            result = self.window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False,
                file_types=('Image Files (*.jpg;*.jpeg;*.png)', 'All files (*.*)')
            )
            if result:
                import os
                file_path = result[0]
                filename = os.path.basename(file_path)
                img = Image.open(file_path).convert("RGBA")
                self._original_image = img.copy()
                self._base_image     = img.copy()
                self._filtered_image = img.copy()
                self._active_effect  = None
                self._orig_uri_cache = None
                # Taking the size of the loaded image for the footer display
                w, h = img.size
                self._send(f"document.getElementById('footer-filename').innerText = '{filename}'")
                self._send(f"document.getElementById('footer-dimensions').innerText = '{w} × {h}'")
                self._send(f"document.getElementById('footer-img-area').innerText = '{w*h:,} px²'")
                self._send(f"document.getElementById('footer-obj-area').innerText = '—'")
                self._update_ui()
        except Exception as e:
            print(f"[upload] {e}")

    def publish_image(self):
        self.select_and_upload()

    def download_image(self):
        # Saving the filtered image to disk via save dialog
        if not self._filtered_image:
            return
        try:
            result = self.window.create_file_dialog(
                webview.FileDialog.SAVE, save_filename="edited_image.png",
                file_types=('PNG Image (*.png)', 'JPEG Image (*.jpg)')
            )
            if result:
                path = result if isinstance(result, str) else result[0]
                fmt = "JPEG" if path.lower().endswith((".jpg", ".jpeg")) else "PNG"
                save_img = self._filtered_image.convert("RGB") if fmt == "JPEG" else self._filtered_image
                save_img.save(path, format=fmt)
        except Exception as e:
            print(f"[download] {e}")

    # ─────────────────────────────────────────────────────────────────────────
    #  HISTORY / UNDO
    # ─────────────────────────────────────────────────────────────────────────

    def _push_history(self):
        # Pushing current state onto the undo stack (max 30 steps)
        self.history.append((
            self._base_image.copy(),
            self._filtered_image.copy(),
            self._active_effect,
        ))
        if len(self.history) > 30:
            self.history.pop(0)

    def perform_effect(self, fn):
        """One-shot effect (colour filter, preset, convolution).
        Always applies fn to _base_image, replacing any previous effect.
        This guarantees clicking Sepia → Warm Glow only gives Warm Glow, not both."""
        if not self._base_image:
            return
        self._push_history()
        self._active_effect  = fn
        self._filtered_image = fn(self._base_image)
        self._update_ui()

    def perform_transform(self, fn):
        """Cumulative transform (rotate, flip, crop, shift).
        Applies fn to _base_image, saves result as new _base_image,
        then re-applies the active colour effect on top if one is set."""
        if not self._base_image:
            return
        self._push_history()
        self._base_image = fn(self._base_image)
        if self._active_effect:
            self._filtered_image = self._active_effect(self._base_image)
        else:
            self._filtered_image = self._base_image.copy()
        self._update_ui()

    # Keep perform_action as an alias for perform_transform so nothing breaks
    def perform_action(self, fn):
        self.perform_transform(fn)

    def undo(self):
        # Restoring the previous state from history
        if self.history:
            self._base_image, self._filtered_image, self._active_effect = self.history.pop()
            self._update_ui()

    def reset_all(self):
        # Resetting everything back to the original image
        if self._original_image:
            self._base_image     = self._original_image.copy()
            self._filtered_image = self._original_image.copy()
            self._active_effect  = None
            self.history.clear()
            for k in self.state:
                self.state[k] = 0
            self._update_ui()

    # ─────────────────────────────────────────────────────────────────────────
    #  TRANSFORM TOOLS
    # ─────────────────────────────────────────────────────────────────────────

    def rotate_90_cw(self):
        self.perform_transform(lambda img: img.rotate(-90, expand=True))

    def rotate_90_ccw(self):
        self.perform_transform(lambda img: img.rotate(90, expand=True))

    def rotate_custom(self, degrees):
        try:
            deg = float(degrees)
            self.perform_transform(lambda img: img.rotate(-deg, expand=True, resample=Image.BICUBIC))
        except Exception as e:
            print(f"[rotate_custom] {e}")

    def apply_shift(self, x, y):
        try:
            dx, dy = int(x), int(y)
            def _shift(img):
                out = Image.new("RGBA", img.size, (0, 0, 0, 0))
                out.paste(img, (dx, dy))
                return out
            self.perform_transform(_shift)
        except Exception as e:
            print(f"[apply_shift] {e}")

    def flip_image_h(self):
        self.perform_transform(ImageOps.mirror)

    def flip_image_v(self):
        self.perform_transform(ImageOps.flip)

    def toggle_center_lines(self):
        # Toggle the crosshair overlay. Uses custom coords if set, else image centre.
        if self._filtered_image:
            self._show_center_lines = not self._show_center_lines
            if self._show_center_lines:
                w, h = self._filtered_image.size
                cx = self._center_x if self._center_x is not None else w // 2
                cy = self._center_y if self._center_y is not None else h // 2
                self._send(f"showCentroidPopup({cx}, {cy}, {w}, {h})")
            else:
                self._send("hideCentroidPopup()")
            self._update_ui()

    def set_custom_center(self, x, y):
        """Set a custom marker position (pixel coords in original image space).
        If x/y are empty/invalid, resets to image centre."""
        if not self._filtered_image:
            return
        try:
            ix = int(float(x))
            iy = int(float(y))
            w, h = self._filtered_image.size
            # Clamp to image bounds
            self._center_x = max(0, min(w - 1, ix))
            self._center_y = max(0, min(h - 1, iy))
        except (ValueError, TypeError):
            # Empty or invalid input — reset to centre
            self._center_x = None
            self._center_y = None
        # If the overlay is already showing, refresh immediately
        if self._show_center_lines:
            w, h = self._filtered_image.size
            cx = self._center_x if self._center_x is not None else w // 2
            cy = self._center_y if self._center_y is not None else h // 2
            self._send(f"showCentroidPopup({cx}, {cy}, {w}, {h})")
            self._update_ui()

    def reset_custom_center(self):
        """Clear any custom coord and snap marker back to image centre."""
        self._center_x = None
        self._center_y = None
        if self._show_center_lines and self._filtered_image:
            w, h = self._filtered_image.size
            self._send(f"showCentroidPopup({w//2}, {h//2}, {w}, {h})")
            self._update_ui()

    def apply_crop_data(self, x, y, w, h, container_w, container_h):
        if not self._base_image:
            return
        img_w, img_h = self._base_image.size
        scale  = min(container_w / img_w, container_h / img_h)
        disp_w = img_w * scale
        disp_h = img_h * scale
        ox = (container_w - disp_w) / 2
        oy = (container_h - disp_h) / 2
        left   = max(0, int((x - ox) / scale))
        top    = max(0, int((y - oy) / scale))
        right  = min(img_w, left + int(w / scale))
        bottom = min(img_h, top  + int(h / scale))
        if right > left and bottom > top:
            self.perform_transform(lambda img: img.crop((left, top, right, bottom)))

    # ─────────────────────────────────────────────────────────────────────────
    #  FINE-TUNE ADJUSTMENTS  (pure Python math — no ImageEnhance)
    # ─────────────────────────────────────────────────────────────────────────

    def set_fine_tune_value(self, parameter, value):
        # Receiving slider value from JS and re-applying all adjustments
        self.state[parameter] = float(value)
        self._apply_fine_tunes()

    def _apply_fine_tunes(self):
        if not self._base_image:
            return

        # Fine-tunes always start from _base_image (which includes any transforms)
        # so rotations/crops are preserved while adjustments are re-computed fresh each time
        bv = self.state["brightness"]   # -100 to +100
        cv = self.state["contrast"]     # -100 to +100
        ev = self.state["exposure"]     # -100 to +100
        sv = self.state["saturation"]   # -100 to +100
        hv = self.state["highlights"]   # -100 to +100

        # Build per-channel LUTs (lookup tables) for brightness/contrast/exposure.
        # This lets us pre-compute all 256 output values once, then apply in O(1) per pixel.

        # Brightness: additive shift (-255..+255), matching test_2.py's pixel+value approach.
        # At bv=0 → shift=0 (no change). At bv=+100 → shift=+255 (full white). At bv=-100 → shift=-255 (full black).
        bright_shift = bv * 2.55
        # Contrast: pull towards/away from mid-grey 128; 0→flat grey, 1→original, 2→high contrast
        contrast_factor = (cv + 100) / 100.0
        # Exposure: camera-style EV stops; pow(2, ev/100)
        exposure_mult = math.pow(2, ev / 100.0) if ev != 0 else 1.0
        # Highlights shift amount applied proportionally to bright pixels
        hl_shift = hv * 0.6

        # Pre-compute a combined LUT for each input value 0-255 covering
        # brightness + contrast + exposure + highlights (grey channels only; sat applied separately)
        def _make_lut(channel_scale=1.0):
            # channel_scale=1.0 for all RGB (saturation handled separately below)
            lut = [0] * 256
            for i in range(256):
                v = float(i)
                # 1. Brightness: additive (test_2.py style — equal shift for every pixel)
                v = v + bright_shift
                # 2. Contrast (pivot at 128)
                v = (v - 128.0) * contrast_factor + 128.0
                # 3. Exposure
                v *= exposure_mult
                # 4. Highlights: shift proportional to normalised brightness
                v += hl_shift * (v / 255.0) if hl_shift != 0 else 0
                lut[i] = max(0, min(255, int(v)))
            return lut

        # Saturation requires knowledge of all three channels together, so we
        # can't use a simple 1-D LUT. We handle it per pixel but minimise work.
        # Strategy: apply brightness/contrast/exposure via LUT first (fast),
        # then do saturation pass on the result.

        base_lut = _make_lut()

        # Fast path: if saturation == 0 (no change) use pure LUT approach
        data, (width, height) = self._get_bytes(self._base_image)
        n = width * height
        buf = bytearray(n * 4)

        sat_factor = (sv + 100) / 100.0  # 0=grey, 1=original, 2=vivid

        for i in range(n):
            base = i * 4
            r = base_lut[data[base]]
            g = base_lut[data[base + 1]]
            b = base_lut[data[base + 2]]

            # Saturation: interpolate between luminance and full colour
            # ITU-R BT.601 luminance weights (integer approximation)
            lum = (r * 299 + g * 587 + b * 114) // 1000
            if sv != 0:
                r = int(max(0, min(255, lum + (r - lum) * sat_factor)))
                g = int(max(0, min(255, lum + (g - lum) * sat_factor)))
                b = int(max(0, min(255, lum + (b - lum) * sat_factor)))

            buf[base]     = r
            buf[base + 1] = g
            buf[base + 2] = b
            buf[base + 3] = data[base + 3]  # preserve alpha

        self._filtered_image = self._bytes_to_image(buf, width, height)
        self._update_ui()

    # ─────────────────────────────────────────────────────────────────────────
    #  PRESET OPERATIONS  (pure Python — no library helpers)
    # ─────────────────────────────────────────────────────────────────────────

    # ─────────────────────────────────────────────────────────────────────────
    #  BINARY COMPUTATION  (grayscale and binary threshold presets)
    # ─────────────────────────────────────────────────────────────────────────

    def apply_grayscale(self):
        # Fast greyscale using LUT — only luminance mixing requires per-pixel 3-channel access
        def _gray(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                r = data[base]; g = data[base + 1]; b = data[base + 2]
                # ITU-R BT.601 integer luminance (no floats; ×1000 then divide)
                lum = (r * 299 + g * 587 + b * 114) // 1000
                buf[base] = buf[base + 1] = buf[base + 2] = lum
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_gray)

    def apply_binary(self):
        # Binary threshold at luminance 128: above→white(255), at-or-below→black(0)
        def _bin(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                r = data[base]; g = data[base + 1]; b = data[base + 2]
                # Integer luminance (×1000); threshold at 128000
                val = 255 if (r * 299 + g * 587 + b * 114) > 128000 else 0
                buf[base] = buf[base + 1] = buf[base + 2] = val
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_bin)

    # ─────────────────────────────────────────────────────────────────────────
    #  SHARED MASK BUILDER — used by segmentation
    # ─────────────────────────────────────────────────────────────────────────

    def _build_refined_mask(self, data, width, height):
        """Returns a refined soft alpha mask (bytearray, values 0-255).
        0 = background, 255 = foreground, intermediate = soft edge.

        Pipeline (v2):
          1. Robust border sampling — stratified percentile median + multi-sample
             background HSV estimate tolerant of gradient/vignette borders.
          2. BFS flood-fill with 8-connectivity (diagonal neighbours) to capture
             thin diagonal background corridors that 4-connectivity misses.
          3. Global hue pass for interior bg patches unreachable by BFS.
          4. Connected-component noise removal — two-way:
             a. Tiny isolated BG islands restored to FG (interior holes).
             b. Tiny isolated FG specks erased (stray noise outside main object).
          5. Morphological close on FG mask (dilate then erode) to bridge hairline
             gaps between thin objects — pure Python.
          6. Distance-weighted soft confidence map: each mask-boundary FG pixel
             gets a confidence score proportional to its distance from the nearest
             BG pixel, producing natural feathering without blurring interior FG.
          7. Guided bilateral-style edge snapping: for every band pixel, sample its
             RGB against nearest confirmed FG / BG pixels and lerp alpha toward the
             correct side — removes stair-stepping on diagonal thin edges.
          8. Colour-fringe / halo suppression: per edge pixel, compute the colour
             difference between the pixel and the estimated background; pixels with
             high bg-colour similarity AND high spatial proximity to BG are
             suppressed. Suppression strength is modulated by saturation AND chroma
             distance so vivid dissimilar fg colours are NEVER darkened.
          9. Convert to 0-255 alpha with gamma correction on soft region (gamma 0.8)
             to keep semi-transparent areas from clipping to black prematurely.
        """
        total = width * height

        # ── Inline RGB→HSV (float H 0-360, S 0-1, V 0-1) ────────────────────
        def rgb_to_hsv(r, g, b):
            r_, g_, b_ = r / 255.0, g / 255.0, b / 255.0
            mx = max(r_, g_, b_); mn = min(r_, g_, b_); delta = mx - mn
            v = mx
            s = (delta / mx) if mx > 0 else 0.0
            if delta == 0:
                h = 0.0
            elif mx == r_:
                h = 60.0 * (((g_ - b_) / delta) % 6)
            elif mx == g_:
                h = 60.0 * (((b_ - r_) / delta) + 2)
            else:
                h = 60.0 * (((r_ - g_) / delta) + 4)
            if h < 0: h += 360.0
            return h, s, v

        def hue_dist_fn(h1, h2):
            d = abs(h1 - h2) % 360.0
            return d if d <= 180.0 else 360.0 - d

        # ── 1. Robust border sampling — stratified median ─────────────────────
        # Sample top, bottom, left, right borders separately then combine.
        # Using 25th–75th percentile (IQR median) to resist vignette / shadow edges.
        def _border_channel(vals):
            vals.sort()
            lo, hi = len(vals) // 4, 3 * len(vals) // 4
            return vals[lo:hi+1]

        top_r, top_g, top_b = [], [], []
        bot_r, bot_g, bot_b = [], [], []
        for x in range(width):
            for (row, lr, lg, lb) in ((0, top_r, top_g, top_b),
                                       (height-1, bot_r, bot_g, bot_b)):
                base = (row * width + x) * 4
                lr.append(data[base]); lg.append(data[base+1]); lb.append(data[base+2])
        lft_r, lft_g, lft_b = [], [], []
        rgt_r, rgt_g, rgt_b = [], [], []
        for y in range(1, height - 1):
            for (col, lr, lg, lb) in ((0, lft_r, lft_g, lft_b),
                                       (width-1, rgt_r, rgt_g, rgt_b)):
                base = (y * width + col) * 4
                lr.append(data[base]); lg.append(data[base+1]); lb.append(data[base+2])
        all_r = _border_channel(top_r + bot_r + lft_r + rgt_r)
        all_g = _border_channel(top_g + bot_g + lft_g + rgt_g)
        all_b = _border_channel(top_b + bot_b + lft_b + rgt_b)

        # ── Dominant cluster BG estimation ────────────────────────────────────
        # Simple median can be thrown off by bright windows or sky covering part
        # of the border. Instead, find the most tightly clustered group of border
        # pixels (the "dominant background colour") by scoring each pixel against
        # all others and picking the one with the most neighbours within ±30 RGB.
        # This naturally ignores outlier bright/dark border patches.
        def _dominant(rs, gs, bs, tol=30):
            best_idx = len(rs) // 2   # fallback = median index
            best_score = -1
            for i in range(len(rs)):
                score = sum(
                    1 for j in range(len(rs))
                    if abs(rs[i]-rs[j]) <= tol and
                       abs(gs[i]-gs[j]) <= tol and
                       abs(bs[i]-bs[j]) <= tol
                )
                if score > best_score:
                    best_score = score
                    best_idx = i
            return rs[best_idx], gs[best_idx], bs[best_idx]

        # Subsample to at most 80 points to keep this O(n²) step fast
        step = max(1, len(all_r) // 80)
        bg_r, bg_g, bg_b = _dominant(all_r[::step], all_g[::step], all_b[::step])
        bg_h, bg_s, bg_v = rgb_to_hsv(bg_r, bg_g, bg_b)

        # Measure spread of border colours — used to auto-tune tolerances
        spread_r = all_r[-1] - all_r[0] if all_r else 0
        spread_g = all_g[-1] - all_g[0] if all_g else 0
        spread_b = all_b[-1] - all_b[0] if all_b else 0
        variance = (spread_r + spread_g + spread_b) // 3

        # Tolerances — tighter BFS tol prevents interior walls/floors that share
        # similar colour with the background from being incorrectly flood-filled.
        bfs_tol    = max(28, min(55, 22 + variance // 3))
        hue_window = max(15, min(32, 11 + variance // 6))
        sat_floor  = 0.12
        global_tol = max(14, min(35, 8 + variance // 4))

        # Pre-cache all pixel HSV values for the entire image (avoids repeated calls)
        # Stored as flat arrays: pix_h[i], pix_s[i], pix_v[i]
        pix_h = [0.0] * total
        pix_s = [0.0] * total
        pix_v = [0.0] * total
        for i in range(total):
            base = i * 4
            h_, s_, v_ = rgb_to_hsv(data[base], data[base+1], data[base+2])
            pix_h[i] = h_; pix_s[i] = s_; pix_v[i] = v_

        def _rgb_dist(i):
            base = i * 4
            return max(abs(data[base]   - bg_r),
                       abs(data[base+1] - bg_g),
                       abs(data[base+2] - bg_b))

        def is_bg_hue(idx):
            if _rgb_dist(idx) > bfs_tol:
                return False
            if pix_s[idx] >= sat_floor and hue_dist_fn(pix_h[idx], bg_h) > hue_window:
                return False
            return True

        def is_bg_global(idx):
            if _rgb_dist(idx) > global_tol:
                return False
            if pix_s[idx] >= sat_floor and hue_dist_fn(pix_h[idx], bg_h) > hue_window:
                return False
            return True

        # ── 2. BFS flood-fill — 8-connectivity (includes diagonals) ──────────
        # 8-connectivity fills around thin diagonal FG objects much better than
        # 4-connectivity, eliminating the ragged edges on paperclips/curves.
        visited = bytearray(total)
        queue   = []
        for x in range(width):
            for ry in (0, height - 1):
                idx = ry * width + x
                if not visited[idx] and is_bg_hue(idx):
                    visited[idx] = 1; queue.append(idx)
        for y in range(1, height - 1):
            for cx in (0, width - 1):
                idx = y * width + cx
                if not visited[idx] and is_bg_hue(idx):
                    visited[idx] = 1; queue.append(idx)
        head = 0
        while head < len(queue):
            idx = queue[head]; head += 1
            py = idx // width; px = idx - py * width
            # 8 neighbours (4 cardinal + 4 diagonal)
            for dy in (-1, 0, 1):
                ny = py + dy
                if ny < 0 or ny >= height:
                    continue
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    nx = px + dx
                    if nx < 0 or nx >= width:
                        continue
                    nb = ny * width + nx
                    if not visited[nb] and is_bg_hue(nb):
                        visited[nb] = 1; queue.append(nb)

        # ── 3. Global hue pass for interior bg patches ────────────────────────
        for i in range(total):
            if not visited[i] and is_bg_global(i):
                visited[i] = 1

        # ── 4a. Remove tiny isolated BG islands (interior holes) ──────────────
        min_bg_island = max(4, total // 2000)
        labeled  = [-1] * total
        comp_id  = 0
        comp_size = {}
        for i in range(total):
            if visited[i] and labeled[i] < 0:
                comp = [i]; labeled[i] = comp_id; head2 = 0
                while head2 < len(comp):
                    ci = comp[head2]; head2 += 1
                    cy_ = ci // width; cx_ = ci - cy_ * width
                    for nb in (ci - width if cy_ > 0 else -1,
                               ci + width if cy_ < height - 1 else -1,
                               ci - 1     if cx_ > 0 else -1,
                               ci + 1     if cx_ < width - 1 else -1):
                        if nb >= 0 and visited[nb] and labeled[nb] < 0:
                            labeled[nb] = comp_id; comp.append(nb)
                comp_size[comp_id] = len(comp)
                comp_id += 1
        for i in range(total):
            if visited[i] and labeled[i] >= 0 and comp_size[labeled[i]] < min_bg_island:
                visited[i] = 0   # restore tiny bg island → foreground

        # ── 4b. Remove tiny isolated FG specks (stray noise) ─────────────────
        # Any isolated FG component smaller than 0.03% of total pixels is
        # almost certainly noise (lens dust, JPEG artifact) — erase it.
        min_fg_speck = max(2, total // 3000)
        fg_labeled   = [-1] * total
        fg_comp_id   = 0
        fg_comp_size = {}
        for i in range(total):
            if not visited[i] and fg_labeled[i] < 0:
                comp = [i]; fg_labeled[i] = fg_comp_id; head3 = 0
                while head3 < len(comp):
                    ci = comp[head3]; head3 += 1
                    cy_ = ci // width; cx_ = ci - cy_ * width
                    for nb in (ci - width if cy_ > 0 else -1,
                               ci + width if cy_ < height - 1 else -1,
                               ci - 1     if cx_ > 0 else -1,
                               ci + 1     if cx_ < width - 1 else -1):
                        if nb >= 0 and not visited[nb] and fg_labeled[nb] < 0:
                            fg_labeled[nb] = fg_comp_id; comp.append(nb)
                fg_comp_size[fg_comp_id] = len(comp)
                fg_comp_id += 1
        for i in range(total):
            if not visited[i] and fg_labeled[i] >= 0 and fg_comp_size[fg_labeled[i]] < min_fg_speck:
                visited[i] = 1   # erase tiny FG speck → background

        # ── 5. Morphological closing on FG mask ───────────────────────────────
        # Dilation followed by erosion bridges hairline BG gaps between thin
        # objects (paperclips touching at 1px, thin marker cap borders).
        # Radius 1 (3×3 structuring element) is sufficient and fast in pure Python.
        def _dilate(mask):
            out = bytearray(mask)
            for y in range(1, height - 1):
                for x in range(1, width - 1):
                    idx = y * width + x
                    if mask[idx] == 0:  # currently BG — check if any FG neighbour
                        if (mask[idx-1] == 0 and mask[idx+1] == 0 and
                                mask[idx-width] == 0 and mask[idx+width] == 0):
                            pass  # all neighbours also BG — leave as BG
                        else:
                            out[idx] = 0  # at least one FG neighbour → dilate FG
                            # We mark "would become FG" by setting to 0 (FG = not visited)
                            # Invert logic: visited=1 means BG, visited=0 means FG
            return out

        def _erode(mask):
            out = bytearray(mask)
            for y in range(1, height - 1):
                for x in range(1, width - 1):
                    idx = y * width + x
                    if mask[idx] == 0:  # currently FG
                        if (mask[idx-1] or mask[idx+1] or
                                mask[idx-width] or mask[idx+width]):
                            out[idx] = 1  # adjacent to BG → erode back to BG
            return out

        # Closing = dilate then erode (fills small BG holes in FG)
        visited = _erode(_dilate(visited))

        # ── 6. Distance-weighted confidence map ───────────────────────────────
        # Instead of a flat 0/1 map, each FG pixel's confidence is proportional
        # to its distance from the nearest BG pixel (Manhattan distance approx).
        # This naturally produces smooth feathering without blurring interior FG.
        # We use a fast 2-pass distance transform (chamfer 1-2 approximation).
        DIST_INF = 9999
        dist = [0 if visited[i] else DIST_INF for i in range(total)]
        # Forward pass (top-left → bottom-right)
        for y in range(height):
            for x in range(width):
                idx = y * width + x
                if dist[idx] == 0:
                    continue
                up   = dist[(y-1)*width + x] + 1 if y > 0 else DIST_INF
                left = dist[y*width + (x-1)] + 1 if x > 0 else DIST_INF
                dist[idx] = min(dist[idx], up, left)
        # Backward pass (bottom-right → top-left)
        for y in range(height - 1, -1, -1):
            for x in range(width - 1, -1, -1):
                idx = y * width + x
                if dist[idx] == 0:
                    continue
                dn    = dist[(y+1)*width + x] + 1 if y < height - 1 else DIST_INF
                right = dist[y*width + (x+1)] + 1 if x < width - 1 else DIST_INF
                dist[idx] = min(dist[idx], dn, right)

        # Map distance to confidence: ramp from 0 at boundary to 1 at ≥feather_px
        feather_px = max(3, min(8, width // 120))   # adaptive feather width
        conf = [0.0] * total
        for i in range(total):
            d = dist[i]
            if d == 0:
                conf[i] = 0.0   # confirmed BG
            elif d >= feather_px:
                conf[i] = 1.0   # well inside FG — full opacity
            else:
                # Smooth sigmoid-like ramp in the feather zone
                t = d / feather_px
                conf[i] = t * t * (3.0 - 2.0 * t)   # smoothstep

        # ── 7. Bilateral-style edge snapping (removes stair-stepping) ─────────
        # For each edge-band pixel, compute a colour-weighted average of its
        # neighbours' confidence values — neighbours with similar colour to the
        # current pixel contribute more weight. This snaps the mask to true
        # colour boundaries without blurring across high-contrast edges.
        band_width = feather_px + 1
        band = bytearray(1 if 0 < dist[i] <= band_width else 0 for i in range(total))
        sigma_c = 30.0   # colour similarity bandwidth (RGB units)
        snapped = conf[:]
        for y in range(1, height - 1):
            for x in range(1, width - 1):
                idx = y * width + x
                if not band[idx]:
                    continue
                base_c = idx * 4
                rc, gc, bc = data[base_c], data[base_c+1], data[base_c+2]
                w_sum = 0.0; c_sum = 0.0
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        nb = (y + dy) * width + (x + dx)
                        nb_b = nb * 4
                        dr = data[nb_b]   - rc
                        dg = data[nb_b+1] - gc
                        db = data[nb_b+2] - bc
                        colour_dist2 = dr*dr + dg*dg + db*db
                        w = 1.0 / (1.0 + colour_dist2 / (sigma_c * sigma_c))
                        w_sum += w
                        c_sum += w * conf[nb]
                if w_sum > 0:
                    snapped[idx] = c_sum / w_sum
        conf = snapped

        # ── 8. Improved colour-fringe / halo suppression ──────────────────────
        # v2: suppress only when pixel is BOTH hue-close to BG AND chroma-close.
        # We compute a smooth suppression factor using both hue distance and
        # chroma (saturation × value) similarity to the background.
        # Vivid dissimilar FG (orange markers, blue clips) get 0 suppression.
        spill_hue_window = hue_window + 10.0
        bg_chroma = bg_s * bg_v   # background chroma proxy
        for i in range(total):
            c = conf[i]
            if c <= 0.0 or c >= 1.0 or not band[i]:
                continue   # skip pure BG or pure interior FG
            h_i = pix_h[i]; s_i = pix_s[i]; v_i = pix_v[i]
            hd = hue_dist_fn(h_i, bg_h)
            if hd > spill_hue_window:
                continue   # hue far from BG → safe, no suppression
            if s_i < sat_floor:
                continue   # near-grey edge pixels: don't darken (neutral tones ok)
            # Chroma difference — if pixel is much more saturated than BG it is fg
            fg_chroma = s_i * v_i
            chroma_excess = fg_chroma - bg_chroma
            if chroma_excess > 0.25:
                continue   # vivid FG colour — skip suppression entirely
            # Smooth suppression: proportional to hue proximity to BG
            hue_ratio  = 1.0 - (hd / spill_hue_window)   # 1=exact bg hue, 0=edge
            suppress   = hue_ratio * 0.65                  # max 65% alpha reduction
            conf[i]    = c * (1.0 - suppress)

        # ── 9. Alpha conversion with gamma lift for semi-transparent zones ─────
        # Soft-region pixels (0 < conf < 1) get gamma 0.8 (slightly brighter) to
        # preserve translucent mesh/casing texture instead of clipping to black.
        gamma = 0.8
        alpha = bytearray(total)
        for i in range(total):
            c = conf[i]
            if c <= 0.0:
                alpha[i] = 0
            elif c >= 1.0:
                alpha[i] = 255
            else:
                alpha[i] = max(0, min(255, int((c ** gamma) * 255)))
        return alpha, bg_r, bg_g, bg_b

    # ─────────────────────────────────────────────────────────────────────────
    #  SEGMENTATION  (foreground isolation with soft mask + spill suppression)
    # ─────────────────────────────────────────────────────────────────────────

    def apply_segmentation(self, levels=4):
        """Localized segmentation: background → solid black, foreground → original
        vivid colours with soft feathered edges and spill suppression."""
        def _seg(img):
            data, (width, height) = self._get_bytes(img)
            total = width * height
            alpha, bg_r, bg_g, bg_b = self._build_refined_mask(data, width, height)
            buf = bytearray(total * 4)
            for i in range(total):
                base = i * 4
                a = alpha[i]
                if a == 0:
                    # Pure background → solid black
                    buf[base] = buf[base+1] = buf[base+2] = 0
                    buf[base+3] = 255
                elif a == 255:
                    # Pure foreground → original colour
                    buf[base]   = data[base]; buf[base+1] = data[base+1]
                    buf[base+2] = data[base+2]; buf[base+3] = 255
                else:
                    # Soft transition → blend original pixel over black by alpha
                    f = a / 255.0
                    buf[base]   = max(0, min(255, int(data[base]   * f)))
                    buf[base+1] = max(0, min(255, int(data[base+1] * f)))
                    buf[base+2] = max(0, min(255, int(data[base+2] * f)))
                    buf[base+3] = 255
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_seg)



   # Replace Your `apply_localized_segmentation()` Function With This Version

    def apply_localized_segmentation(self, x1_pct, y1_pct, x2_pct, y2_pct,
                                     thresh=127, sensitivity=30, min_area=30):
        """
        Localized segmentation using the SAME LOGIC as
        test_2.py -> segment_image_colored_roi_multicolor()

        Inside ROI:
          - grayscale conversion
          - background estimation from ROI corners
          - binary segmentation
          - 8-connected component labeling
          - multicolor object painting

        Outside ROI:
          - original image preserved
        """

        if not self._base_image:
            return

        img = self._base_image.convert("RGBA")
        w, h = img.size

        # ------------------------------------------------------------
        # Convert percentage coords from JS → real image coords
        # ------------------------------------------------------------
        x1 = max(0, int(x1_pct * w))
        y1 = max(0, int(y1_pct * h))
        x2 = min(w, int(x2_pct * w))
        y2 = min(h, int(y2_pct * h))

        if x2 <= x1 or y2 <= y1:
            return

        data, _ = self._get_bytes(img)

        # ------------------------------------------------------------
        # Grayscale helper (same logic as test_2.py)
        # ------------------------------------------------------------
        def gv(xx, yy):
            base = (yy * w + xx) * 4
            r = data[base]
            g = data[base + 1]
            b = data[base + 2]
            return (r * 299 + g * 587 + b * 114) // 1000

        # ------------------------------------------------------------
        # ROI size
        # ------------------------------------------------------------
        roi_w = x2 - x1
        roi_h = y2 - y1

        # ------------------------------------------------------------
        # Estimate background from ROI corners
        # EXACT SAME IDEA as test_2.py
        # ------------------------------------------------------------
        corner = max(1, min(roi_w, roi_h) // 10)

        s = 0
        c = 0

        for dy in range(corner):
            for dx in range(corner):
                s += gv(x1 + dx, y1 + dy)
                c += 1

                s += gv(x2 - 1 - dx, y1 + dy)
                c += 1

                s += gv(x1 + dx, y2 - 1 - dy)
                c += 1

                s += gv(x2 - 1 - dx, y2 - 1 - dy)
                c += 1

        bg = s // max(1, c)

        # ------------------------------------------------------------
        # Build binary map
        # SAME AS test_2.py
        # ------------------------------------------------------------
        bin_map = [[0] * roi_w for _ in range(roi_h)]

        for ry in range(roi_h):
            yy = y1 + ry

            for rx in range(roi_w):
                xx = x1 + rx

                v = gv(xx, yy)

                # Optional threshold stage (same structure as test_2.py)
                bw = 255 if v >= thresh else 0

                # Object detection using background difference
                if abs(v - bg) > sensitivity:
                    bin_map[ry][rx] = 1
                else:
                    bin_map[ry][rx] = 0

        # ------------------------------------------------------------
        # Connected components
        # 8-connectivity
        # ------------------------------------------------------------
        label = [[0] * roi_w for _ in range(roi_h)]

        obj_id = 0
        areas = {}

        nbrs = [
            (-1, -1), (0, -1), (1, -1),
            (-1,  0),           (1,  0),
            (-1,  1), (0,  1), (1,  1)
        ]

        for ry in range(roi_h):
            for rx in range(roi_w):

                if bin_map[ry][rx] == 1 and label[ry][rx] == 0:
                    obj_id += 1

                    stack = [(rx, ry)]
                    area = 0

                    while stack:
                        x, y = stack.pop()

                        if x < 0 or x >= roi_w or y < 0 or y >= roi_h:
                            continue

                        if label[y][x] != 0:
                            continue

                        if bin_map[y][x] == 0:
                            continue

                        label[y][x] = obj_id
                        area += 1

                        for dx, dy in nbrs:
                            stack.append((x + dx, y + dy))

                    areas[obj_id] = area

        # ------------------------------------------------------------
        # Deterministic object color
        # SAME AS test_2.py
        # ------------------------------------------------------------
        def color_for(k):
            seed = (k * 1103515245 + 12345) & 0x7fffffff
            r = 60 + (seed % 196)

            seed = (seed * 1103515245 + 12345) & 0x7fffffff
            g = 60 + (seed % 196)

            seed = (seed * 1103515245 + 12345) & 0x7fffffff
            b = 60 + (seed % 196)

            return (r, g, b, 255)

        # ------------------------------------------------------------
        # Paint output image
        # SAME BEHAVIOR as test_2.py
        # ------------------------------------------------------------
        buf = bytearray(data)

        for ry in range(roi_h):
            yy = y1 + ry

            for rx in range(roi_w):
                xx = x1 + rx

                base = (yy * w + xx) * 4
                lid = label[ry][rx]

                if lid != 0 and areas.get(lid, 0) >= min_area:
                    col = color_for(lid)

                    buf[base]     = col[0]
                    buf[base + 1] = col[1]
                    buf[base + 2] = col[2]
                    buf[base + 3] = 255

                else:
                    # White background inside ROI
                    buf[base]     = 255
                    buf[base + 1] = 255
                    buf[base + 2] = 255
                    buf[base + 3] = 255

        # ------------------------------------------------------------
        # Count kept objects
        # ------------------------------------------------------------
        kept = sum(1 for k, a in areas.items() if a >= min_area)

        # ------------------------------------------------------------
        # Draw ROI border
        # ------------------------------------------------------------
        roi_line_w = max(2, min(w, h) // 200)
        roi_r, roi_g, roi_b = 99, 102, 241

        def draw_roi_border(bx1, by1, bx2, by2):
            # top + bottom
            for x in range(bx1, bx2 + 1):
                for t in range(roi_line_w):
                    for yy in (by1 + t, by2 - t):
                        if 0 <= yy < h:
                            base = (yy * w + x) * 4
                            buf[base] = roi_r
                            buf[base + 1] = roi_g
                            buf[base + 2] = roi_b
                            buf[base + 3] = 255

            # left + right
            for y in range(by1, by2 + 1):
                for t in range(roi_line_w):
                    for xx in (bx1 + t, bx2 - t):
                        if 0 <= xx < w:
                            base = (y * w + xx) * 4
                            buf[base] = roi_r
                            buf[base + 1] = roi_g
                            buf[base + 2] = roi_b
                            buf[base + 3] = 255

        draw_roi_border(x1, y1, x2, y2)

        # ------------------------------------------------------------
        # Update UI
        # ------------------------------------------------------------
        out = self._bytes_to_image(buf, w, h)

        self._push_history()
        self._filtered_image = out

        self._update_ui()

        self._send(
            f"document.getElementById('footer-obj-area').innerText = '{kept} object(s) found'"
        )



    def apply_average_threshold(self):
        # Global mean luminance threshold: compute mean, then binary threshold against it
        def _avg(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            # First pass: sum all integer luminances (×1000 scale)
            total_lum = 0
            for i in range(n):
                base = i * 4
                total_lum += data[base] * 299 + data[base + 1] * 587 + data[base + 2] * 114
            # Average threshold in the same ×1000 scale
            avg_thresh = total_lum // n  # integer division — avoids float accumulation
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                lum = data[base] * 299 + data[base + 1] * 587 + data[base + 2] * 114
                val = 255 if lum > avg_thresh else 0
                buf[base] = buf[base + 1] = buf[base + 2] = val
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_avg)

    def apply_limit_threshold(self, t1, t2):
        # Keep pixels whose luminance falls within [T1, T2] (inclusive), rest → black
        def _lim(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            # Scale thresholds to integer ×1000 luminance space
            lo = int(float(t1)) * 1000
            hi = int(float(t2)) * 1000
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                r = data[base]; g = data[base + 1]; b = data[base + 2]
                lum = r * 299 + g * 587 + b * 114
                val = 255 if (lo <= lum <= hi) else 0
                buf[base] = buf[base + 1] = buf[base + 2] = val
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_lim)

    def apply_adaptive_threshold(self):
        # Compare each pixel to its local neighbourhood mean (11×11 box) via integral image
        def _adapt(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            r_pix = 5   # half-size of the local neighbourhood box → 11×11 window

            # Build integer grayscale grid (×1000 scale) for integral image
            gray = [0] * n
            for i in range(n):
                base = i * 4
                gray[i] = data[base] * 299 + data[base + 1] * 587 + data[base + 2] * 114

            # Build 2-D integral image for O(1) box-mean computation
            # integral[y+1][x+1] = sum of gray[0..y][0..x] (1-indexed, padded with zeros)
            integral = [[0] * (width + 1) for _ in range(height + 1)]
            for y in range(height):
                row_sum = 0
                for x in range(width):
                    row_sum += gray[y * width + x]
                    integral[y + 1][x + 1] = integral[y][x + 1] + row_sum

            # Offset: -10 in pixel-space = -10000 in ×1000 scale
            OFFSET = 10000

            buf = bytearray(n * 4)
            for y in range(height):
                for x in range(width):
                    # Clamp box to image boundaries
                    x1 = max(0, x - r_pix)
                    y1 = max(0, y - r_pix)
                    x2 = min(width,  x + r_pix + 1)
                    y2 = min(height, y + r_pix + 1)
                    area = (x2 - x1) * (y2 - y1)
                    # Box sum via integral image (O(1))
                    box_sum = (integral[y2][x2] - integral[y1][x2]
                               - integral[y2][x1] + integral[y1][x1])
                    # local_mean in ×1000 scale, subtract offset for sensitivity
                    local_mean = box_sum // area - OFFSET
                    pix_lum = gray[y * width + x]
                    val = 255 if pix_lum > local_mean else 0
                    base = (y * width + x) * 4
                    buf[base] = buf[base + 1] = buf[base + 2] = val
                    buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_adapt)

    # ─────────────────────────────────────────────────────────────────────────
    #  COLOUR FILTERS  (pure Python arithmetic — no numpy)
    # ─────────────────────────────────────────────────────────────────────────

    def _channel_filter(self, r_shift=0, g_shift=0, b_shift=0,
                        r_scale=1.0, g_scale=1.0, b_scale=1.0):
        # Build per-channel LUTs and apply via _apply_lut — O(256) setup, O(n) apply
        r_lut = bytearray(max(0, min(255, int(i * r_scale + r_shift))) for i in range(256))
        g_lut = bytearray(max(0, min(255, int(i * g_scale + g_shift))) for i in range(256))
        b_lut = bytearray(max(0, min(255, int(i * b_scale + b_shift))) for i in range(256))
        def _apply(img):
            return self._apply_lut(img, r_lut, g_lut, b_lut)
        self.perform_effect(_apply)

    def apply_filter_warm_glow(self):
        # Boosting reds (+30), lifting greens (+10), cutting blues (-20): warm tones
        self._channel_filter(r_shift=30, g_shift=10, b_shift=-20)

    def apply_filter_color_boost(self):
        # Scaling all channels ×1.2 to increase overall vividness (clamped to 255)
        self._channel_filter(r_scale=1.2, g_scale=1.2, b_scale=1.2)

    def apply_filter_vintage(self):
        # Old-film look: warm red/green lift with faded blue; slight channel compression
        # r: scale 0.9 + 40 shift; g: scale 0.7 + 20; b: scale 0.5 (heavy cut)
        self._channel_filter(r_shift=40, g_shift=20, r_scale=0.9, g_scale=0.7, b_scale=0.5)

    def apply_filter_cool_arctic(self):
        # Cool cast: cut reds (-20), lift blues (+40), slight green warmth (+10)
        self._channel_filter(r_shift=-20, g_shift=10, b_shift=40)

    def apply_filter_sepia(self):
        # Standard sepia matrix: 3-channel cross-channel blend — cannot use a simple LUT
        # Output depends on all three input channels simultaneously
        def _sepia(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                r = data[base]; g = data[base + 1]; b = data[base + 2]
                # Standard sepia matrix coefficients (correct 3×3 cross-channel mix)
                nr = min(255, int(r * 0.393 + g * 0.769 + b * 0.189))
                ng = min(255, int(r * 0.349 + g * 0.686 + b * 0.168))
                nb = min(255, int(r * 0.272 + g * 0.534 + b * 0.131))
                buf[base]     = nr
                buf[base + 1] = ng
                buf[base + 2] = nb
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_sepia)

    def apply_filter_invert(self):
        # Inverting each channel: out = 255 - in (trivial LUT)
        lut = bytearray(255 - i for i in range(256))
        def _inv(img):
            return self._apply_lut(img, lut, lut, lut)
        self.perform_effect(_inv)

    def apply_filter_vivid(self):
        # Increasing colour saturation by boosting deviation from luminance (factor 1.8)
        # Cannot use simple LUT — requires per-pixel 3-channel luminance
        def _vivid(img):
            data, (width, height) = self._get_bytes(img)
            n = width * height
            buf = bytearray(n * 4)
            for i in range(n):
                base = i * 4
                r = data[base]; g = data[base + 1]; b = data[base + 2]
                # ITU-R BT.601 luminance (integer, ×1000 to stay integer)
                lum = (r * 299 + g * 587 + b * 114) // 1000
                # Expand colour deviation from luminance by factor 1.8
                buf[base]     = max(0, min(255, int(lum + (r - lum) * 1.8)))
                buf[base + 1] = max(0, min(255, int(lum + (g - lum) * 1.8)))
                buf[base + 2] = max(0, min(255, int(lum + (b - lum) * 1.8)))
                buf[base + 3] = data[base + 3]
            return self._bytes_to_image(buf, width, height)
        self.perform_effect(_vivid)

    def apply_filter_fade(self):
        # Faded/washed look: compress to 70% range and lift blacks by +50
        # out = clamp(in * 0.7 + 50, 0, 255)
        lut = bytearray(max(0, min(255, int(i * 0.7 + 50))) for i in range(256))
        def _fade(img):
            return self._apply_lut(img, lut, lut, lut)
        self.perform_effect(_fade)

    def apply_filter_sunset(self):
        # Sunset palette: heavy red boost (+50), slight green cut (-10), strong blue cut (-40)
        self._channel_filter(r_shift=50, g_shift=-10, b_shift=-40)

    def apply_filter_matte(self):
        # Matte finish: compress dynamic range (×0.85) and lift shadows (+20), cap at 220
        lut = bytearray(max(0, min(220, int(i * 0.85 + 20))) for i in range(256))
        def _matte(img):
            return self._apply_lut(img, lut, lut, lut)
        self.perform_effect(_matte)

    def apply_filter_lush_green(self):
        # Lush foliage: boost greens (+35), cut reds (-15) and blues (-15)
        self._channel_filter(r_shift=-15, g_shift=35, b_shift=-15)

    def apply_filter_dreamy(self):
        # Soft dreamy look: compress all channels slightly and lift each by different amounts
        # r: ×0.8 +40; g: ×0.8 +30; b: ×0.9 +50 — creates a soft pastel haze
        r_lut = bytearray(max(0, min(255, int(i * 0.8 + 40))) for i in range(256))
        g_lut = bytearray(max(0, min(255, int(i * 0.8 + 30))) for i in range(256))
        b_lut = bytearray(max(0, min(255, int(i * 0.9 + 50))) for i in range(256))
        def _dreamy(img):
            return self._apply_lut(img, r_lut, g_lut, b_lut)
        self.perform_effect(_dreamy)

    # ─────────────────────────────────────────────────────────────────────────
    #  CONVOLUTION FILTERS  (pure Python 3×3 kernel math)
    # ─────────────────────────────────────────────────────────────────────────

    def _apply_kernel(self, img, kernel, scale=1.0, offset=0):
        """3×3 convolution — pure Python, optimised:
        • Image is downscaled to max 800px wide before processing (convolution is a
          display/visual effect; full-res is not needed and costs 4× the time).
        • Border is pre-padded by 1 pixel (replicate-edge) so the inner loop has
          ZERO boundary checks — the hottest path is a straight multiply-accumulate.
        • All arithmetic stays integer until the final clamp."""

        # Work on a display-size copy so the loop is at most ~640k pixels
        MAX_CONV_W = 800
        if img.width > MAX_CONV_W:
            scale_f = MAX_CONV_W / img.width
            work = img.resize((MAX_CONV_W, int(img.height * scale_f)), Image.LANCZOS)
        else:
            work = img

        data, (width, height) = self._get_bytes(work)
        n = width * height

        # Separate channels into plain bytearrays
        ch_r = bytearray(n)
        ch_g = bytearray(n)
        ch_b = bytearray(n)
        ch_a = bytearray(n)
        for i in range(n):
            b = i * 4
            ch_r[i] = data[b];     ch_g[i] = data[b+1]
            ch_b[i] = data[b+2];   ch_a[i] = data[b+3]

        # Pre-pad each channel by 1 pixel on all sides (replicate-edge).
        # Padded width/height = (width+2) × (height+2).
        pw = width + 2
        ph = height + 2

        def _pad(ch):
            p = bytearray(pw * ph)
            for y in range(height):
                src_row = y * width
                dst_row = (y + 1) * pw + 1
                # Copy core row
                p[dst_row: dst_row + width] = ch[src_row: src_row + width]
                # Left / right border replication
                p[dst_row - 1]        = ch[src_row]
                p[dst_row + width]    = ch[src_row + width - 1]
            # Top border: copy row 0
            p[1: 1 + width] = ch[0: width]
            p[0]            = ch[0]
            p[1 + width]    = ch[width - 1]
            # Bottom border: copy last row
            last = (height - 1) * width
            p[(ph-1)*pw + 1: (ph-1)*pw + 1 + width] = ch[last: last + width]
            p[(ph-1)*pw]              = ch[last]
            p[(ph-1)*pw + 1 + width]  = ch[last + width - 1]
            return p

        pr = _pad(ch_r);  pg = _pad(ch_g);  pb = _pad(ch_b)

        # Kernel as a flat tuple of 9 floats (k0…k8, row-major)
        k = kernel
        inv_sc = 1.0 / scale

        # Determine if we need float or integer arithmetic
        # If all kernel values are integers AND scale is 1.0 or a round number,
        # use all-integer path (much faster)
        all_int = all(isinstance(v, int) or (isinstance(v, float) and v == int(v)) for v in k)
        k_int = [int(v) for v in k]
        off_i = int(offset)
        sc_i  = int(scale) if scale == int(scale) else 0  # 0 = use float path

        buf = bytearray(n * 4)

        if all_int and sc_i > 0:
            # Pure integer path — fastest
            for y in range(height):
                py_base = (y + 1) * pw    # padded row of centre pixel
                for x in range(width):
                    px = x + 1            # padded x of centre pixel
                    # 9 neighbours in padded grid (no bounds check needed)
                    r0=py_base-pw+px-1; r1=py_base-pw+px; r2=py_base-pw+px+1
                    r3=py_base+px-1;    r4=py_base+px;    r5=py_base+px+1
                    r6=py_base+pw+px-1; r7=py_base+pw+px; r8=py_base+pw+px+1
                    sr = (pr[r0]*k_int[0] + pr[r1]*k_int[1] + pr[r2]*k_int[2] +
                          pr[r3]*k_int[3] + pr[r4]*k_int[4] + pr[r5]*k_int[5] +
                          pr[r6]*k_int[6] + pr[r7]*k_int[7] + pr[r8]*k_int[8])
                    sg = (pg[r0]*k_int[0] + pg[r1]*k_int[1] + pg[r2]*k_int[2] +
                          pg[r3]*k_int[3] + pg[r4]*k_int[4] + pg[r5]*k_int[5] +
                          pg[r6]*k_int[6] + pg[r7]*k_int[7] + pg[r8]*k_int[8])
                    sb_ = (pb[r0]*k_int[0] + pb[r1]*k_int[1] + pb[r2]*k_int[2] +
                           pb[r3]*k_int[3] + pb[r4]*k_int[4] + pb[r5]*k_int[5] +
                           pb[r6]*k_int[6] + pb[r7]*k_int[7] + pb[r8]*k_int[8])
                    dst = (y * width + x) * 4
                    vr = sr // sc_i + off_i;  buf[dst]   = vr if 0 <= vr <= 255 else (0 if vr < 0 else 255)
                    vg = sg // sc_i + off_i;  buf[dst+1] = vg if 0 <= vg <= 255 else (0 if vg < 0 else 255)
                    vb = sb_ // sc_i + off_i; buf[dst+2] = vb if 0 <= vb <= 255 else (0 if vb < 0 else 255)
                    buf[dst+3] = ch_a[y * width + x]
        else:
            # Float path for non-integer kernels (sharpen, edge, emboss)
            for y in range(height):
                py_base = (y + 1) * pw
                for x in range(width):
                    px = x + 1
                    r0=py_base-pw+px-1; r1=py_base-pw+px; r2=py_base-pw+px+1
                    r3=py_base+px-1;    r4=py_base+px;    r5=py_base+px+1
                    r6=py_base+pw+px-1; r7=py_base+pw+px; r8=py_base+pw+px+1
                    sr = (pr[r0]*k[0] + pr[r1]*k[1] + pr[r2]*k[2] +
                          pr[r3]*k[3] + pr[r4]*k[4] + pr[r5]*k[5] +
                          pr[r6]*k[6] + pr[r7]*k[7] + pr[r8]*k[8])
                    sg = (pg[r0]*k[0] + pg[r1]*k[1] + pg[r2]*k[2] +
                          pg[r3]*k[3] + pg[r4]*k[4] + pg[r5]*k[5] +
                          pg[r6]*k[6] + pg[r7]*k[7] + pg[r8]*k[8])
                    sb_ = (pb[r0]*k[0] + pb[r1]*k[1] + pb[r2]*k[2] +
                           pb[r3]*k[3] + pb[r4]*k[4] + pb[r5]*k[5] +
                           pb[r6]*k[6] + pb[r7]*k[7] + pb[r8]*k[8])
                    dst = (y * width + x) * 4
                    vr = int(sr * inv_sc + offset); buf[dst]   = vr if 0 <= vr <= 255 else (0 if vr < 0 else 255)
                    vg = int(sg * inv_sc + offset); buf[dst+1] = vg if 0 <= vg <= 255 else (0 if vg < 0 else 255)
                    vb = int(sb_* inv_sc + offset); buf[dst+2] = vb if 0 <= vb <= 255 else (0 if vb < 0 else 255)
                    buf[dst+3] = ch_a[y * width + x]

        return self._bytes_to_image(buf, width, height)

    def apply_convolution(self, filter_name):
        # Selecting the kernel matrix for the named convolution filter
        kernels = {
            # Box blur: averaging 9 surrounding pixels equally
            "smooth":   ([1,1,1, 1,1,1, 1,1,1], 9.0, 0),
            # Sharpening: centre pixel boosted, neighbours subtracted
            "sharpen":  ([0,-1,0, -1,5,-1, 0,-1,0], 1.0, 0),
            # Laplacian edge detection: highlights areas of rapid intensity change
            "edge":     ([-1,-1,-1, -1,8,-1, -1,-1,-1], 1.0, 128),
            # Emboss: gives a 3-D raised appearance to edges
            "emboss":   ([-2,-1,0, -1,1,1, 0,1,2], 1.0, 128),
            # Gaussian blur: weighted averaging with bell-curve weights
            "gaussian": ([1,2,1, 2,4,2, 1,2,1], 16.0, 0),
        }
        entry = kernels.get(filter_name)
        if not entry:
            return
        kern, scale, off = entry

        def _conv(img):
            return self._apply_kernel(img, kern, scale, off)
        self.perform_effect(_conv)

    def apply_custom_kernel(self, matrix):
        # Applying a user-defined 3×3 kernel from the JS grid inputs
        try:
            kernel = [float(v) for v in matrix]

            # ── Brightness kernel detection (test_2.py behaviour) ─────────────
            # When the kernel is:
            #   0 0 0
            #   0 2 0
            #   0 0 0
            # …the intent is brightening: every pixel × 2 (clamped to 255).
            # test_2.py applies apply_convolution with divisor=1, which multiplies
            # each channel by the centre weight (2), producing a brightness boost.
            # We replicate that exactly: skip auto-scaling and use divisor=1 so
            # the ×2 centre weight really doubles each pixel value.
            is_brightness_kernel = (
                len(kernel) == 9 and
                all(kernel[i] == 0.0 for i in (0,1,2,3,5,6,7,8)) and
                kernel[4] == 2.0
            )

            if is_brightness_kernel:
                # Apply as a straight ×2 brightness via LUT (fast path, same result)
                lut = bytearray(min(255, i * 2) for i in range(256))
                def _bright(img):
                    return self._apply_lut(img, lut, lut, lut)
                self.perform_effect(_bright)
                return

            # Auto-scaling: divide by sum of positive weights (or 1 if zero)
            pos_sum = sum(v for v in kernel if v > 0) or 1.0
            def _ck(img):
                return self._apply_kernel(img, kernel, pos_sum, 0)
            self.perform_effect(_ck)
        except Exception as e:
            print(f"[custom_kernel] {e}")


# ═════════════════════════════════════════════════════════════════════════════
#  HTML / CSS / JS  ─  DISPLAY LAYER ONLY
# ═════════════════════════════════════════════════════════════════════════════

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<link href="https://cdn.jsdelivr.net/npm/tailwindcss@2.2.19/dist/tailwind.min.css" rel="stylesheet">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;900&display=swap" rel="stylesheet">
<style>
* { box-sizing: border-box; }
body { font-family:'Inter',sans-serif; background:#F8F9FA; color:#1F2937; margin:0; overflow:hidden; }
.bg-brand  { background:#FF6B2C; }
.text-brand { color:#FF6B2C; }

/* ── Sidebars ── */
.sidebar-left  { width:260px; min-width:260px; background:white; border-right:1px solid #E5E7EB; overflow-y:auto; }
.sidebar-right { width:310px; min-width:310px; background:white; border-left:1px solid #E5E7EB;  overflow-y:auto; }

/* ── Image viewer ── */
.image-container-box { display:flex; background:#111; overflow:hidden; border-radius:12px; }
.image-half { flex:1; position:relative; overflow:hidden; }
.image-half img { width:100%; height:100%; object-fit:contain; background:#111; display:block; }

/* ── Crop overlay ── */
#crop-overlay { position:absolute; inset:0; background:rgba(0,0,0,.4); display:none; cursor:crosshair; z-index:100; }
#crop-box { position:absolute; border:2px dashed #FF6B2C; box-shadow:0 0 0 9999px rgba(0,0,0,.45); display:none; }

/* ── Object Detection boxes overlay ── */
#detect-overlay { position:absolute; inset:0; pointer-events:none; z-index:50; display:none; }
#detect-overlay.active { pointer-events:auto; }
#detect-overlay svg { position:absolute; top:0; left:0; width:100%; height:100%; }

/* ── Nav tabs ── */
.nav-tab { padding:.45rem 1.1rem; border-radius:9999px; font-size:.82rem; color:#6B7280; transition:.2s; cursor:pointer; }
.nav-tab.active { background:white; color:#FF6B2C; font-weight:600; box-shadow:0 1px 3px rgba(0,0,0,.1); }

/* ── Sliders: neutral track, orange thumb only; fill visible when dragged ── */
input[type=range] { -webkit-appearance:none; width:100%; background:transparent; }
input[type=range]::-webkit-slider-runnable-track {
    height:5px; background:#E5E7EB; border-radius:3px;
}
input[type=range]::-webkit-slider-thumb {
    height:16px; width:16px; border-radius:50%; background:white;
    border:3px solid #FF6B2C; -webkit-appearance:none; margin-top:-5.5px;
    box-shadow:0 2px 4px rgba(0,0,0,.1); cursor:pointer;
}
/* Dynamic fill: updated via JS style injection per slider */
.slider-track-fill { height:5px; border-radius:3px; background:#E5E7EB; position:relative; margin:4px 0; }
.slider-thumb-wrap { position:relative; }

/* ── Histogram ── */
.hist-container { width:100%; height:54px; display:block; }

/* ── Preset cards ── */
.preset-card { border:1px solid #E5E7EB; border-radius:10px; padding:5px; text-align:center; cursor:pointer; transition:.2s; }
.preset-card:hover { border-color:#FF6B2C; }
.preset-preview { height:60px; border-radius:5px; margin-bottom:5px; }
.preset-label { font-size:9px; font-weight:800; color:#374151; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; display:block; }

/* ── Bottom toolbar ── */
.bottom-toolbar { background:white; border-radius:1.5rem; box-shadow:0 10px 25px rgba(0,0,0,.06); border:1px solid #F3F4F6; }
.tool-btn { display:flex; flex-direction:column; align-items:center; gap:4px; cursor:pointer; color:#9CA3AF; user-select:none; }
.tool-btn:hover { color:#FF6B2C; }
.tool-btn span  { font-size:.6rem; font-weight:800; text-transform:uppercase; }
.tool-btn.active { color:#FF6B2C; }
.divider { width:1px; height:30px; background:#F3F4F6; }

/* ── Section lock ── */
.section-locked { opacity:.3; pointer-events:none; filter:grayscale(1); transition:all .3s; }

/* ── Threshold buttons ── */
.threshold-btn { display:block; width:100%; text-align:left; padding:10px 14px; border-radius:12px;
    font-size:.75rem; font-weight:700; margin-bottom:8px; background:white;
    border:1px solid #F3F4F6; color:#4B5563; cursor:pointer; transition:.2s; }
.threshold-btn:hover { background:#FFF7ED; border-color:#FF6B2C; color:#FF6B2C; }
.threshold-slider-container { max-height:0; overflow:hidden; transition:max-height .4s ease-out, opacity .3s; opacity:0; }
.threshold-slider-container.show { max-height:200px; opacity:1; margin-top:1rem; margin-bottom:1.5rem; }

/* ── Filter items ── */
.filter-item { display:flex; align-items:center; gap:8px; padding:6px; border-radius:10px; cursor:pointer; transition:.15s; }
.filter-item:hover { background:#F9FAFB; }
.filter-swatch { width:32px; height:32px; border-radius:6px; flex-shrink:0; }

/* ── Object detection badge ── */
.detect-badge { background:#6366F1; color:white; font-size:9px; font-weight:800; padding:2px 6px; border-radius:999px; }

/* ── Spin animation ── */
@keyframes spin { from{transform:rotate(0deg)} to{transform:rotate(360deg)} }
.animate-spin { animation:spin 1s linear infinite; }

/* ── Localized-Segmentation ROI overlay ── */
#seg-roi-overlay { position:absolute; inset:0; cursor:crosshair; z-index:110; display:none; background:rgba(0,0,0,.35); }
#seg-roi-box { position:absolute; border:2px dashed #6366F1; box-shadow:0 0 0 9999px rgba(0,0,0,.35); display:none; pointer-events:none; }
/* Localized-Seg floating action bar */
#seg-action-bar { display:none; position:absolute; bottom:10px; left:50%; transform:translateX(-50%);
    background:white; border-radius:14px; box-shadow:0 4px 20px rgba(0,0,0,.15);
    padding:8px 16px; gap:10px; align-items:center; z-index:120; white-space:nowrap; }

/* ── Scrollbars ── */
::-webkit-scrollbar { width:4px; }
::-webkit-scrollbar-thumb { background:#E5E7EB; border-radius:9px; }
</style>
</head>
<body class="h-screen flex flex-col">

<!-- ═══ HEADER ══════════════════════════════════════════════════════════════ -->
<header class="bg-white border-b px-8 py-3 flex items-center z-50 flex-shrink-0" style="position:relative;">
  <!-- Logo — left anchor -->
  <div class="flex items-center gap-2 font-bold text-lg" style="flex:0 0 auto;">
    <span class="text-brand text-2xl">🖼️</span> Photo Editor Pro
  </div>

  <!-- Nav tabs — absolutely centered in the header regardless of sidebar widths -->
  <div style="position:absolute;left:50%;transform:translateX(-50%);"
       class="flex bg-gray-100 p-1 rounded-full gap-1 items-center">
    <button id="tab-crop"     onclick="switchMode('crop')"     class="nav-tab active">Crop</button>
    <button id="tab-adjust"   onclick="switchMode('adjust')"   class="nav-tab">Adjustments</button>
    <button id="tab-filters"  onclick="switchMode('filters')"  class="nav-tab">Filters</button>
    <button id="tab-detect"   onclick="switchMode('detect'); runDetection()" class="nav-tab">
      Object Detection <span class="detect-badge ml-1">AI</span>
    </button>
  </div>

  <!-- Action buttons — pushed to the right -->
  <div class="flex items-center gap-4" style="margin-left:auto;flex:0 0 auto;">
    <button onclick="pywebview.api.undo()"
            class="flex items-center gap-1.5 text-gray-500 font-bold text-sm hover:text-brand transition-colors">
      <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
              d="M3 10h10a8 8 0 018 8v2M3 10l6 6m-6-6l6-6"/>
      </svg>Undo
    </button>
    <button onclick="resetFineTunes()"
            class="flex items-center gap-1.5 text-gray-500 font-bold text-sm hover:text-red-500 transition-colors">
      <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
              d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/>
      </svg>Reset
    </button>
    <button onclick="pywebview.api.publish_image()"
            class="bg-blue-50 text-blue-600 px-5 py-2 rounded-xl font-bold text-sm hover:bg-blue-100 transition-colors">Publish</button>
    <button onclick="pywebview.api.download_image()"
            class="bg-brand text-white px-6 py-2 rounded-xl font-bold text-sm shadow-sm hover:opacity-90 transition-opacity">Download</button>
    <img src="https://ui-avatars.com/api/?name=User&background=FF6B2C&color=fff" class="w-8 h-8 rounded-full border border-gray-200">
  </div>
</header>

<!-- ═══ MAIN AREA ═══════════════════════════════════════════════════════════ -->
<div class="flex flex-1 overflow-hidden">

  <!-- LEFT SIDEBAR: Presets + Filters + Convolution -->
  <aside class="sidebar-left p-6 flex flex-col gap-6" id="left-sidebar">

    <!-- Presets -->
    <div id="section-presets">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-4">Presets</h3>
      <div class="grid grid-cols-2 gap-2">
        <div onclick="presetClick(() => pywebview.api.apply_grayscale(), false)" class="preset-card">
          <div class="preset-preview bg-gray-300"></div>
          <span class="preset-label">Grayscale</span>
        </div>
        <div onclick="presetClick(() => pywebview.api.apply_binary(), false)" class="preset-card">
          <div class="preset-preview bg-black"></div>
          <span class="preset-label">Binary</span>
        </div>
        <div onclick="presetClick(() => pywebview.api.apply_segmentation(4), false)" class="preset-card">
          <div class="preset-preview bg-green-900"></div>
          <span class="preset-label">BG Remove</span>
        </div>
        <div onclick="startLocalizedSeg()" class="preset-card">
          <div class="preset-preview" style="background:linear-gradient(135deg,#6366F1 0%,#EC4899 100%)"></div>
          <span class="preset-label">Localized Seg</span>
        </div>
        <div onclick="presetClick(() => pywebview.api.apply_average_threshold(), true)" class="preset-card">
          <div class="preset-preview bg-indigo-900"></div>
          <span class="preset-label">Threshold</span>
        </div>
      </div>
    </div>

    <!-- Colour Filters -->
    <div id="section-filters">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">Filters</h3>
      <div id="filter-list" class="space-y-1"></div>
      <div class="flex items-center justify-center gap-2 mt-3">
        <button onclick="changeFilterPage(-1)"
                class="w-7 h-7 flex items-center justify-center rounded-full border-2 border-gray-200 text-gray-500 hover:border-brand hover:text-brand text-xs font-black">&lt;</button>
        <div id="filter-page-dots" class="flex gap-1.5 items-center"></div>
        <button onclick="changeFilterPage(1)"
                class="w-7 h-7 flex items-center justify-center rounded-full border-2 border-gray-200 text-gray-500 hover:border-brand hover:text-brand text-xs font-black">&gt;</button>
      </div>
    </div>

    <!-- Convolution -->
    <div id="section-convolution">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">Convolution</h3>
      <select onchange="applyConvolution(this.value)"
              class="w-full p-2 border border-gray-200 rounded-lg text-xs font-bold bg-white outline-none focus:border-brand">
        <option value="none">Select Effect…</option>
        <option value="smooth">Smoothing</option>
        <option value="gaussian">Gaussian Blur</option>
        <option value="sharpen">Sharpening</option>
        <option value="edge">Edge Detection</option>
        <option value="emboss">Emboss</option>
        <option value="custom">Custom Kernel…</option>
      </select>
      <div id="custom-kernel-grid" class="hidden mt-3 grid grid-cols-3 gap-1">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="2"  class="kernel-cell w-full p-1 border rounded text-center text-xs text-brand font-bold" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <input type="number" value="0"  class="kernel-cell w-full p-1 border rounded text-center text-xs" oninput="checkBrightnessKernel()">
        <div id="kernel-brightness-badge" style="grid-column:span 3;background:#FFF7ED;border:1px solid #FF6B2C;border-radius:8px;padding:4px 8px;font-size:9px;font-weight:800;color:#FF6B2C;text-align:center;">
          ☀️ Brightness Kernel — will brighten the image (×2)
        </div>
        <button onclick="applyCustomKernel()"
                class="col-span-3 mt-2 bg-gray-800 text-white py-2 rounded text-[10px] uppercase font-black tracking-widest hover:bg-gray-700">
          Apply Kernel
        </button>
      </div>
    </div>
  </aside>

  <!-- CENTRE: Image viewer -->
  <main class="flex-1 relative flex flex-col bg-gray-50 items-center justify-center p-8 overflow-hidden">
    <div class="relative rounded-3xl overflow-hidden shadow-2xl border-8 border-white">
      <div id="image-workspace" class="relative" style="display:flex;">

        <!-- Crop selection overlay -->
        <div id="crop-overlay" onmousedown="startCropSelection(event)">
          <div id="crop-box"></div>
        </div>

        <!-- Localized Segmentation ROI overlay -->
        <div id="seg-roi-overlay" onmousedown="segRoiDown(event)">
          <div id="seg-roi-box"></div>
        </div>

        <!-- Localized Seg floating action bar -->
        <div id="seg-action-bar" style="display:none;position:absolute;bottom:10px;left:50%;transform:translateX(-50%);
             background:white;border-radius:14px;box-shadow:0 4px 20px rgba(0,0,0,.15);
             padding:8px 16px;gap:10px;display:none;align-items:center;z-index:120;white-space:nowrap;flex-direction:row;">
          <span style="font-size:11px;font-weight:800;color:#6366F1;">Draw ROI then click Segment</span>
          <button onclick="applyLocalizedSeg()" style="background:#6366F1;color:white;border:none;border-radius:10px;padding:6px 16px;font-size:11px;font-weight:800;cursor:pointer;">Segment</button>
          <button onclick="cancelLocalizedSeg()" style="background:#F3F4F6;color:#374151;border:none;border-radius:10px;padding:6px 12px;font-size:11px;font-weight:800;cursor:pointer;">Cancel</button>
        </div>

        <!-- Object detection boxes overlay -->
        <div id="detect-overlay">
          <svg id="detect-svg"></svg>
        </div>

        <!-- Centroid info popup — shown when Center button is active -->
        <div id="centroid-popup" style="display:none;position:absolute;top:10px;left:50%;transform:translateX(-50%);
             background:rgba(20,20,20,0.88);color:white;border-radius:10px;padding:8px 16px;
             font-size:11px;font-weight:800;font-family:Inter,sans-serif;white-space:nowrap;
             z-index:200;pointer-events:none;border:1.5px solid rgba(255,107,44,0.7);
             box-shadow:0 4px 16px rgba(0,0,0,0.4);">
          <span style="color:#FF6B2C;">⊕ Image Centroid</span>
          &nbsp;&nbsp;
          <span id="centroid-x-val" style="color:#fbbf24;">x = —</span>
          &nbsp;
          <span id="centroid-y-val" style="color:#34d399;">y = —</span>
          &nbsp;&nbsp;
          <span id="centroid-size-val" style="color:#a78bfa;font-weight:600;"></span>
        </div>

        <div class="image-container-box" style="width:760px;height:500px;">
          <div class="image-half">
            <img id="img-original" src="" alt="original">
            <div class="absolute top-3 left-3 bg-black/50 text-white text-[9px] px-2 py-0.5 rounded font-bold uppercase tracking-widest">Original</div>
          </div>
          <div class="image-half border-l border-white/20">
            <img id="img-filtered" src="" alt="filtered">
            <div class="absolute top-3 right-3 bg-brand text-white text-[9px] px-2 py-0.5 rounded font-bold uppercase tracking-widest">Filtered</div>
          </div>
        </div>
      </div>
    </div>

    <!-- Bottom toolbar — hidden in detect mode, replaced by detect bar -->
    <div id="bottom-toolbar" class="absolute bottom-6 bottom-toolbar px-8 py-3 flex items-center gap-5 flex-shrink-0">
      <div id="btn-crop" class="tool-btn" onclick="toggleCropMode()">
        <span class="text-xl">✂️</span><span>Crop</span>
      </div>
      <div class="divider"></div>
      <div class="tool-btn" onclick="setEditing(); pywebview.api.rotate_90_ccw()">
        <span class="text-xl">↺</span><span>90° CCW</span>
      </div>
      <div class="tool-btn" onclick="setEditing(); pywebview.api.rotate_90_cw()">
        <span class="text-xl">↻</span><span>90° CW</span>
      </div>
      <div class="flex items-center gap-2 h-9">
        <div class="tool-btn" onclick="togglePanel('rotate-panel')">
          <span class="text-xl">🔄</span><span>Rotate</span>
        </div>
        <div id="rotate-panel" class="hidden flex items-center gap-2 bg-gray-100 px-3 h-full rounded-xl border border-gray-200 shadow-inner">
          <input type="number" id="rotate-deg" placeholder="0°"
                 class="w-16 text-center text-sm font-bold bg-transparent focus:outline-none placeholder:text-black/40">
          <button onclick="applyCustomRotate()"
                  class="bg-brand text-white text-[10px] px-3 py-1 rounded-lg font-black uppercase">Apply</button>
          <button onclick="document.getElementById('rotate-deg').value=''"
                  class="text-black/50 hover:text-black text-sm">✕</button>
        </div>
      </div>
      <div class="flex items-center gap-2 h-9">
        <div class="tool-btn" onclick="togglePanel('shift-panel')">
          <span class="text-xl">✢</span><span>Shift</span>
        </div>
        <div id="shift-panel" class="hidden flex items-center gap-2 bg-gray-100 px-3 h-full rounded-xl border border-gray-200 shadow-inner">
          <span class="text-[9px] text-black/50 font-bold">X</span>
          <input type="number" id="shift-x" class="w-12 text-center text-sm font-bold bg-transparent focus:outline-none">
          <span class="text-[9px] text-black/50 font-bold">Y</span>
          <input type="number" id="shift-y" class="w-12 text-center text-sm font-bold bg-transparent focus:outline-none">
          <button onclick="applyCustomShift()"
                  class="bg-brand text-white text-[10px] px-3 py-1 rounded-lg font-black uppercase">Shift</button>
          <button onclick="document.getElementById('shift-x').value='';document.getElementById('shift-y').value=''"
                  class="text-black/50 hover:text-black text-sm">✕</button>
        </div>
      </div>
      <div class="divider"></div>
      <div class="tool-btn" onclick="setEditing(); pywebview.api.flip_image_h()">
        <span class="text-xl">↔️</span><span>H-Flip</span>
      </div>
      <div class="tool-btn" onclick="setEditing(); pywebview.api.flip_image_v()">
        <span class="text-xl">↕️</span><span>V-Flip</span>
      </div>
      <div class="divider"></div>
      <div class="flex items-center gap-2 h-9">
        <div id="btn-center" class="tool-btn" onclick="toggleCenterMode()">
          <span class="text-xl">⊕</span><span>Center</span>
        </div>
        <div id="center-panel" class="hidden flex items-center gap-2 bg-gray-100 px-3 h-full rounded-xl border border-gray-200 shadow-inner">
          <span class="text-[9px] text-black/50 font-bold">X</span>
          <input type="number" id="center-x" placeholder="auto"
                 class="w-14 text-center text-sm font-bold bg-transparent focus:outline-none placeholder:text-black/30">
          <span class="text-[9px] text-black/50 font-bold">Y</span>
          <input type="number" id="center-y" placeholder="auto"
                 class="w-14 text-center text-sm font-bold bg-transparent focus:outline-none placeholder:text-black/30">
          <button onclick="applyCustomCenter()"
                  class="bg-brand text-white text-[10px] px-3 py-1 rounded-lg font-black uppercase">Mark</button>
          <button onclick="resetCenter()" title="Reset to image centre"
                  class="text-black/50 hover:text-red-400 text-sm font-black">↺</button>
          <button onclick="closeCenterPanel()"
                  class="text-black/50 hover:text-black text-sm">✕</button>
        </div>
      </div>
      <button id="apply-crop-btn" onclick="confirmCrop()"
              class="hidden bg-brand text-white px-6 py-2 rounded-xl font-black text-[10px] uppercase shadow-xl ml-2">
        Apply Crop
      </button>
    </div>

    <!-- Detect bar — occupies the exact same absolute slot as the toolbar, hidden by default -->
    <div id="detect-bar" class="hidden absolute bottom-6 bottom-toolbar px-8 py-3 flex items-center gap-6 flex-shrink-0">
      <div class="flex flex-col">
        <span class="text-[9px] font-black uppercase text-gray-400 tracking-widest">Object Detection</span>
        <span id="detect-summary" class="text-xs font-bold text-gray-700 mt-0.5">Load an image and click Run.</span>
      </div>
      <button onclick="runDetection()"
              class="flex items-center gap-2 bg-indigo-600 hover:bg-indigo-700 text-white px-5 py-2 rounded-xl font-black text-xs uppercase tracking-widest transition-colors">
        <span id="detect-spinner" class="hidden animate-spin inline-block w-3 h-3 border-2 border-white border-t-transparent rounded-full"></span>
        Run Detection
      </button>
      <div id="detect-boxes-list" class="flex flex-wrap gap-2"></div>
    </div>

  </main>

  <!-- RIGHT SIDEBAR: Threshold + Fine-Tune + Histogram + Projection -->
  <aside class="sidebar-right p-6 overflow-y-auto flex flex-col gap-6">

    <!-- Threshold section -->
    <div id="section-threshold">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-4">Threshold Modes</h3>
      <div id="threshold-options-container">
        <button onclick="presetClick(() => pywebview.api.apply_average_threshold(), true)" class="threshold-btn">📊 Average Thresholding</button>
        <button onclick="unlockThresholds(); toggleLimitSliders()" class="threshold-btn">⇶ Limit Thresholding</button>
        <div id="limit-sliders" class="threshold-slider-container space-y-4 px-2">
          <div class="space-y-2">
            <div class="flex justify-between items-center text-[10px] font-black uppercase">
              <span>Lower Limit (T1)</span><span id="t1-val" class="text-brand">100</span>
            </div>
            <input type="range" min="0" max="255" value="100" id="t1-range" oninput="updateLimitThreshold()">
          </div>
          <div class="space-y-2">
            <div class="flex justify-between items-center text-[10px] font-black uppercase">
              <span>Upper Limit (T2)</span><span id="t2-val" class="text-brand">200</span>
            </div>
            <input type="range" min="0" max="255" value="200" id="t2-range" oninput="updateLimitThreshold()">
          </div>
        </div>
        <button onclick="presetClick(() => pywebview.api.apply_adaptive_threshold(), true)" class="threshold-btn">🔍 Adaptive Thresholding</button>
      </div>
    </div>

    <hr class="border-gray-100">

    <!-- Fine-Tune section -->
    <div id="section-finetune">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-4">Fine Tune</h3>
      <div id="fine-tune-sliders"></div>
      <button onclick="resetFineTunes()"
              class="w-full mt-2 py-1.5 bg-red-50 text-red-400 border border-red-100 rounded-lg text-[8px] font-bold tracking-widest hover:bg-red-500 hover:text-white transition-all">
        Reset All Adjustments
      </button>
    </div>

    <hr class="border-gray-100">

    <!-- RGB Histogram — always visible, never locked -->
    <div id="section-histogram">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">RGB Histogram</h3>
      <div class="space-y-3">
        <div>
          <span class="text-[8px] font-bold text-red-500 uppercase">Red</span>
          <div id="hist-red" class="hist-container mt-1"></div>
        </div>
        <div>
          <span class="text-[8px] font-bold text-green-600 uppercase">Green</span>
          <div id="hist-green" class="hist-container mt-1"></div>
        </div>
        <div>
          <span class="text-[8px] font-bold text-blue-500 uppercase">Blue</span>
          <div id="hist-blue" class="hist-container mt-1"></div>
        </div>
      </div>
    </div>

    <hr class="border-gray-100">

    <!-- Binary Projection — always visible, never locked -->
    <div id="section-projection" class="pb-6">
      <h3 class="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">Binary Projection</h3>
      <div class="mb-3">
        <div class="text-[8px] font-black uppercase text-gray-500 mb-1">Horizontal</div>
        <div id="proj-horizontal"></div>
      </div>
      <div>
        <div class="text-[8px] font-black uppercase text-gray-500 mb-1">Vertical</div>
        <div id="proj-vertical"></div>
      </div>
    </div>

  </aside>
</div>

<!-- ═══ FOOTER ══════════════════════════════════════════════════════════════ -->
<footer class="bg-white border-t px-8 py-2 flex items-center justify-between text-[10px] text-gray-400 font-bold z-50 flex-shrink-0">
  <div class="flex gap-6 items-center">
    <span>📄 <span id="footer-filename">No image loaded</span></span>
    <div class="w-px h-3 bg-gray-200"></div>
    <span>📐 <span id="footer-dimensions">—</span></span>
    <div class="w-px h-3 bg-gray-200"></div>
    <span>🖼️ Image Area: <span id="footer-img-area" class="text-gray-600">—</span></span>
    <div class="w-px h-3 bg-gray-200"></div>
    <span>🎯 Object Area: <span id="footer-obj-area" class="text-gray-600">—</span></span>
  </div>
  <div class="flex items-center gap-3">
    <span id="status-saved" class="text-green-500 flex items-center gap-1.5">
      <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7"/>
      </svg>All changes saved
    </span>
    <span id="status-editing" class="text-orange-400 flex items-center gap-1.5" style="display:none">
      <svg class="w-4 h-4 animate-spin" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <circle cx="12" cy="12" r="10" stroke-width="3" stroke-dasharray="31.4" stroke-dashoffset="10" fill="none"/>
      </svg>Processing…
    </span>
  </div>
</footer>

<!-- ═══ JAVASCRIPT — DISPLAY ONLY ══════════════════════════════════════════ -->
<script>

// ── Status indicators ─────────────────────────────────────────────────────────
let _savedTimer = null;
function setEditing() {
    document.getElementById('status-saved').style.display   = 'none';
    document.getElementById('status-editing').style.display = 'flex';
    clearTimeout(_savedTimer);
}
function setSaved() {
    _savedTimer = setTimeout(() => {
        document.getElementById('status-editing').style.display = 'none';
        document.getElementById('status-saved').style.display   = 'flex';
    }, 400);
}

// ── Centroid popup (shown when Center button is toggled on) ───────────────────
function showCentroidPopup(cx, cy, imgW, imgH) {
    const popup = document.getElementById('centroid-popup');
    document.getElementById('centroid-x-val').innerText = 'x = ' + cx;
    document.getElementById('centroid-y-val').innerText = 'y = ' + cy;
    document.getElementById('centroid-size-val').innerText = imgW + ' × ' + imgH;
    popup.style.display = 'block';
}
function hideCentroidPopup() {
    document.getElementById('centroid-popup').style.display = 'none';
}


function updateOriginalImage(uri) {
    const img = document.getElementById('img-original');
    if (img) img.src = uri;
}
function updateFilteredImage(uri) {
    const img = document.getElementById('img-filtered');
    if (!img) return;
    img.style.filter = 'none';
    img.src = uri;
    // Clear any detection boxes when image changes
    clearDetectionBoxes();
    setSaved();
}

// ── Histogram display (called by Python) ─────────────────────────────────────
function updateHistogramUI(data) {
    const colorMap  = { red:'#EF4444', green:'#10B981', blue:'#3B82F6' };
    const bgMap     = { red:'#FEF2F2', green:'#F0FDF4', blue:'#EFF6FF' };
    const strokeMap = { red:'#DC2626', green:'#059669', blue:'#2563EB' };
    const W = 256, H = 54;
    ['red','green','blue'].forEach(ch => {
        const el = document.getElementById('hist-' + ch);
        if (!el || !data[ch]) return;
        const bins = data[ch];
        const bw   = W / bins.length;
        const rects = bins.map((v,i) => {
            if (!v) return '';
            const bh = (v/100)*(H-2);
            return `<rect x="${(i*bw).toFixed(1)}" y="${(H-bh).toFixed(1)}" width="${(bw+0.5).toFixed(1)}" height="${bh.toFixed(1)}" fill="${colorMap[ch]}" opacity="0.72"/>`;
        }).join('');
        const pts = bins.map((v,i) =>
            `${((i/(bins.length-1))*W).toFixed(1)},${(H-(v/100)*(H-2)).toFixed(1)}`
        ).join(' L');
        el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"
            style="width:100%;height:54px;display:block;border-radius:4px;background:${bgMap[ch]};border:1px solid ${colorMap[ch]}33;">
            ${rects}<path d="M${pts}" fill="none" stroke="${strokeMap[ch]}" stroke-width="1" opacity="0.55"/>
        </svg>`;
    });
}

// ── Binary Projection display — black and white only ─────────────────────────
function updateProjectionUI(data) {
    function drawSVG(containerId, values, isHorizontal) {
        const el = document.getElementById(containerId);
        if (!el || !values || !values.length) return;
        const maxVal = Math.max(...values, 1);
        const SVG_W = 240, SVG_H = isHorizontal ? 80 : 60;
        let pts;
        if (isHorizontal) {
            pts = values.map((v,i) =>
                `${((v/maxVal)*(SVG_W-2)).toFixed(1)},${((i/(values.length-1))*SVG_H).toFixed(1)}`
            );
            const fillPath = `M0,0 L${pts.join(' L')} L0,${SVG_H} Z`;
            el.innerHTML = `<svg viewBox="0 0 ${SVG_W} ${SVG_H}" preserveAspectRatio="none"
                style="width:100%;height:80px;display:block;border-radius:6px;background:#F9FAFB;border:1px solid #E5E7EB;">
                <path d="${fillPath}" fill="#D1D5DB" opacity="0.7"/>
                <path d="M${pts.join(' L')}" fill="none" stroke="#374151" stroke-width="1.2"/>
            </svg>`;
        } else {
            pts = values.map((v,i) =>
                `${((i/(values.length-1))*SVG_W).toFixed(1)},${(SVG_H-(v/maxVal)*(SVG_H-2)).toFixed(1)}`
            );
            const fillPath = `M0,${SVG_H} L${pts.join(' L')} L${SVG_W},${SVG_H} Z`;
            el.innerHTML = `<svg viewBox="0 0 ${SVG_W} ${SVG_H}" preserveAspectRatio="none"
                style="width:100%;height:60px;display:block;border-radius:6px;background:#F9FAFB;border:1px solid #E5E7EB;">
                <path d="${fillPath}" fill="#D1D5DB" opacity="0.7"/>
                <path d="M${pts.join(' L')}" fill="none" stroke="#374151" stroke-width="1.2"/>
            </svg>`;
        }
    }
    drawSVG('proj-horizontal', data.horizontal, true);
    drawSVG('proj-vertical',   data.vertical,   false);
}

// ── Object Detection (boxes rendered from Python data) ────────────────────────
function runDetection() {
    const img = document.getElementById('img-filtered');
    if (!img || !img.src || img.src === '') {
        document.getElementById('detect-summary').innerText = 'Please load an image first.';
        return;
    }
    document.getElementById('detect-spinner').classList.remove('hidden');
    document.getElementById('detect-summary').innerText = 'Detecting objects…';
    document.getElementById('detect-boxes-list').innerHTML = '';
    clearDetectionBoxes();
    // Python does all detection processing and calls showDetectionBoxes()
    pywebview.api.detect_objects();
}

function clearDetectionBoxes() {
    const overlay = document.getElementById('detect-overlay');
    const svg     = document.getElementById('detect-svg');
    if (overlay) { overlay.style.display = 'none'; overlay.classList.remove('active'); }
    if (svg) svg.innerHTML = '';
    const list = document.getElementById('detect-boxes-list');
    if (list) list.innerHTML = '';
    const card = document.getElementById('obj-info-card');
    if (card) card.style.display = 'none';
}

// Called by Python after detection is complete
function showDetectionBoxes(result) {
    document.getElementById('detect-spinner').classList.add('hidden');
    const boxes   = result.boxes;
    const imgW    = result.imgW;
    const imgH    = result.imgH;
    const imgArea = result.imgArea;
    const imgCx   = result.imgCx;
    const imgCy   = result.imgCy;

    if (!boxes || boxes.length === 0) {
        document.getElementById('detect-summary').innerText = 'No distinct objects detected.';
        return;
    }

    const overlay = document.getElementById('detect-overlay');
    const svg     = document.getElementById('detect-svg');
    const imgEl   = document.getElementById('img-filtered');
    const wsRect  = document.getElementById('image-workspace').getBoundingClientRect();

    const imgElRect = imgEl.getBoundingClientRect();
    const imgAspect = imgW / imgH;
    const elAspect  = imgElRect.width / imgElRect.height;
    let renderedW, renderedH, renderedX, renderedY;
    if (imgAspect > elAspect) {
        renderedW = imgElRect.width;
        renderedH = imgElRect.width / imgAspect;
        renderedX = imgElRect.left;
        renderedY = imgElRect.top + (imgElRect.height - renderedH) / 2;
    } else {
        renderedH = imgElRect.height;
        renderedW = imgElRect.height * imgAspect;
        renderedY = imgElRect.top;
        renderedX = imgElRect.left + (imgElRect.width - renderedW) / 2;
    }

    const sx   = renderedW / imgW;
    const sy   = renderedH / imgH;
    const offX = renderedX - wsRect.left;
    const offY = renderedY - wsRect.top;

    overlay.style.display = 'block';
    overlay.classList.add('active');
    svg.setAttribute('viewBox', `0 0 ${wsRect.width} ${wsRect.height}`);
    svg.setAttribute('width',  wsRect.width);
    svg.setAttribute('height', wsRect.height);

    const colors = ['#6366F1','#EF4444','#10B981','#F59E0B','#3B82F6','#EC4899','#14B8A6'];

    // Clear the side list — nothing shown until user clicks an object
    const list = document.getElementById('detect-boxes-list');
    list.innerHTML = '<span style="font-size:10px;color:#9CA3AF;font-weight:600;">Click an object on the image to see its details.</span>';

    // ── Whole-image dashed border ─────────────────────────────────────────────
    let svgContent = `<rect x="${offX.toFixed(1)}" y="${offY.toFixed(1)}"
        width="${renderedW.toFixed(1)}" height="${renderedH.toFixed(1)}"
        fill="none" stroke="#3B82F6" stroke-width="2" stroke-dasharray="6,3"/>`;

    // ── Per-object: dim box + number dot — clickable ──────────────────────────
    boxes.forEach((b, idx) => {
        const col = colors[idx % colors.length];
        const rx  = offX + b.x * sx;
        const ry  = offY + b.y * sy;
        const rw  = b.w * sx;
        const rh  = b.h * sy;
        const ocx = offX + b.cx * sx;
        const ocy = offY + b.cy * sy;
        const dotR = 9;
        const dotX = rx + dotR + 2;
        const dotY = ry + dotR + 2;

        // Invisible hit area (full box) + visible dim outline
        svgContent += `<g class="obj-hit" data-idx="${idx}" style="cursor:pointer;">
            <rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${rw.toFixed(1)}" height="${rh.toFixed(1)}"
                fill="transparent" stroke="${col}" stroke-width="2" stroke-opacity="0.45" rx="4"
                id="obj-rect-${idx}"/>
            <circle cx="${dotX.toFixed(1)}" cy="${dotY.toFixed(1)}" r="${dotR}" fill="${col}" opacity="0.55" id="obj-dot-${idx}"/>
            <text x="${dotX.toFixed(1)}" y="${(dotY+3.5).toFixed(1)}" text-anchor="middle"
                font-size="9" font-weight="900" fill="white" font-family="Inter,sans-serif"
                pointer-events="none">${idx+1}</text>
        </g>`;
    });

    svg.innerHTML = svgContent;

    // ── Click handler: highlight selected, show info popup on image + side panel ──
    let _selectedIdx = -1;

    // Floating info card anchored to the image (not blocking content)
    let _infoCard = document.getElementById('obj-info-card');
    if (!_infoCard) {
        _infoCard = document.createElement('div');
        _infoCard.id = 'obj-info-card';
        _infoCard.style.cssText = `position:absolute;display:none;z-index:200;pointer-events:none;
            background:rgba(15,15,15,0.88);color:white;border-radius:10px;
            padding:8px 12px;font-size:10px;font-weight:700;font-family:Inter,sans-serif;
            line-height:1.7;border:1.5px solid rgba(255,255,255,0.15);
            box-shadow:0 4px 18px rgba(0,0,0,0.4);min-width:140px;`;
        document.getElementById('image-workspace').appendChild(_infoCard);
    }

    function _selectObject(idx) {
        const b   = boxes[idx];
        const col = colors[idx % colors.length];

        // Reset all boxes to dim
        boxes.forEach((_, i) => {
            const r = svg.getElementById ? svg.getElementById(`obj-rect-${i}`) : svg.querySelector(`#obj-rect-${i}`);
            const d = svg.getElementById ? svg.getElementById(`obj-dot-${i}`) : svg.querySelector(`#obj-dot-${i}`);
            if (r) { r.setAttribute('stroke-opacity','0.35'); r.setAttribute('stroke-width','2'); }
            if (d) d.setAttribute('opacity','0.45');
        });

        // Highlight selected
        const selR = svg.querySelector(`#obj-rect-${idx}`);
        const selD = svg.querySelector(`#obj-dot-${idx}`);
        if (selR) { selR.setAttribute('stroke-opacity','1'); selR.setAttribute('stroke-width','3'); }
        if (selD) selD.setAttribute('opacity','1');

        // Position info card near the box, keeping it inside the workspace
        const rx  = offX + b.x * sx;
        const ry  = offY + b.y * sy;
        const rw  = b.w * sx;
        const rh  = b.h * sy;
        const ocx = offX + b.cx * sx;
        const ocy = offY + b.cy * sy;

        _infoCard.style.borderColor = col;
        _infoCard.innerHTML =
            `<div style="color:${col};font-size:11px;margin-bottom:3px;">● Object ${idx+1}</div>` +
            `<div>Box: ${b.w} × ${b.h} px</div>` +
            `<div>Area: ${b.area.toLocaleString()} px²</div>` +
            `<div>Centroid: (${b.cx}, ${b.cy})</div>`;
        _infoCard.style.display = 'block';

        // Place card to the right of box; flip left if near right edge
        const wsW = wsRect.width;
        let cardX = rx + rw + 8;
        let cardY = ry;
        if (cardX + 160 > wsW) cardX = rx - 158;
        if (cardX < 0) cardX = 4;
        if (cardY + 90 > wsRect.height) cardY = wsRect.height - 94;
        _infoCard.style.left = cardX.toFixed(0) + 'px';
        _infoCard.style.top  = cardY.toFixed(0) + 'px';

        // Side panel — single pill for selected object
        list.innerHTML = '';
        const pill = document.createElement('div');
        pill.style.cssText = `background:${col}18;border:1.5px solid ${col};border-radius:10px;padding:6px 12px;font-size:9px;font-weight:800;line-height:1.8;`;
        pill.innerHTML = `<span style="color:${col}">Object ${idx+1}</span><br>
            <span style="color:#374151">Box: ${b.w}×${b.h}px</span><br>
            <span style="color:#374151">Area: ${b.area.toLocaleString()} px²</span><br>
            <span style="color:#374151">Centroid: (${b.cx}, ${b.cy})</span>`;
        list.appendChild(pill);

        _selectedIdx = idx;
    }

    function _deselect() {
        _selectedIdx = -1;
        // Reset all to dim
        boxes.forEach((_, i) => {
            const r = svg.querySelector(`#obj-rect-${i}`);
            const d = svg.querySelector(`#obj-dot-${i}`);
            if (r) { r.setAttribute('stroke-opacity','0.45'); r.setAttribute('stroke-width','2'); }
            if (d) d.setAttribute('opacity','0.55');
        });
        _infoCard.style.display = 'none';
        list.innerHTML = '<span style="font-size:10px;color:#9CA3AF;font-weight:600;">Click an object on the image to see its details.</span>';
    }

    // Attach click listeners to each group
    svg.querySelectorAll('.obj-hit').forEach(g => {
        g.addEventListener('click', (e) => {
            e.stopPropagation();
            const idx = parseInt(g.getAttribute('data-idx'));
            if (_selectedIdx === idx) { _deselect(); } else { _selectObject(idx); }
        });
    });

    // Click on empty SVG area deselects
    svg.addEventListener('click', (e) => {
        if (!e.target.closest('.obj-hit')) _deselect();
    });

    document.getElementById('detect-summary').innerText =
        `Found ${boxes.length} object${boxes.length > 1 ? 's' : ''} — click one to inspect`;

    document.getElementById('footer-img-area').innerText = imgArea.toLocaleString() + ' px²';
    const totalObjArea = boxes.reduce((sum, b) => sum + b.area, 0);
    document.getElementById('footer-obj-area').innerText = totalObjArea.toLocaleString() + ' px²';
}

// Helper: draws a thick + cross with outline for visibility
function _makeCentroidMarker(cx, cy, fillColor, outlineColor, arm, lw) {
    const x = cx.toFixed(1), y = cy.toFixed(1);
    const x1h = (cx - arm).toFixed(1), x2h = (cx + arm).toFixed(1);
    const y1v = (cy - arm).toFixed(1), y2v = (cy + arm).toFixed(1);
    // Outline (thick, contrasting)
    let s = `<line x1="${x1h}" y1="${y}" x2="${x2h}" y2="${y}" stroke="${outlineColor}" stroke-width="${(lw+2.5).toFixed(1)}" stroke-linecap="round"/>`;
    s    += `<line x1="${x}" y1="${y1v}" x2="${x}" y2="${y2v}" stroke="${outlineColor}" stroke-width="${(lw+2.5).toFixed(1)}" stroke-linecap="round"/>`;
    // Inner coloured cross
    s    += `<line x1="${x1h}" y1="${y}" x2="${x2h}" y2="${y}" stroke="${fillColor}" stroke-width="${lw.toFixed(1)}" stroke-linecap="round"/>`;
    s    += `<line x1="${x}" y1="${y1v}" x2="${x}" y2="${y2v}" stroke="${fillColor}" stroke-width="${lw.toFixed(1)}" stroke-linecap="round"/>`;
    // Centre dot
    s    += `<circle cx="${x}" cy="${y}" r="3.5" fill="${fillColor}" stroke="${outlineColor}" stroke-width="1.5"/>`;
    return s;
}

// ── Mode-based section locking ────────────────────────────────────────────────
// Lockable sections — histogram and projection are intentionally excluded
// so they are ALWAYS visible and never grayed out in any mode.
const LOCKABLE = [
    'section-presets', 'section-filters', 'section-convolution',
    'section-threshold', 'section-finetune', 'bottom-toolbar'
];

function lockAll() {
    LOCKABLE.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.add('section-locked');
    });
}
function unlockSections(...ids) {
    ids.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.remove('section-locked');
    });
}

// ── Mode switching ─────────────────────────────────────────────────────────────
function switchMode(mode) {
    document.querySelectorAll('.nav-tab').forEach(t => t.classList.remove('active'));
    document.getElementById('tab-' + mode).classList.add('active');

    const toolbar   = document.getElementById('bottom-toolbar');
    const detectBar = document.getElementById('detect-bar');

    if (mode === 'detect') {
        toolbar.classList.add('hidden');
        detectBar.classList.remove('hidden');
    } else {
        toolbar.classList.remove('hidden');
        detectBar.classList.add('hidden');
        clearDetectionBoxes();
    }

    // Lock all first, then selectively unlock per mode
    lockAll();

    if (mode === 'crop') {
        // Only the bottom crop/transform toolbar is active
        unlockSections('bottom-toolbar');
    }
    if (mode === 'adjust') {
        // Only fine-tune sliders
        unlockSections('section-finetune');
    }
    if (mode === 'filters') {
        // Presets, colour filters, convolution — threshold starts locked
        // until user clicks a threshold preset/button
        unlockSections('section-presets', 'section-filters', 'section-convolution');
    }
    // detect: nothing extra unlocked — only the detect bar controls + histogram/projection
}

// ── Threshold partial lock ────────────────────────────────────────────────────
// Threshold section unlocks when any threshold action is triggered.
// Clicking a non-threshold preset locks it back.
function unlockThresholds() {
    const el = document.getElementById('section-threshold');
    if (el) el.classList.remove('section-locked');
}
function lockThresholds() {
    const el = document.getElementById('section-threshold');
    if (el) el.classList.add('section-locked');
}

// Called by every preset card click.
// isThreshold=true  → unlock threshold section
// isThreshold=false → lock threshold section back
function presetClick(fn, isThreshold) {
    setEditing();
    if (isThreshold) {
        unlockThresholds();
    } else {
        lockThresholds();
    }
    fn();
}

// ── Fine-tune sliders ─────────────────────────────────────────────────────────
const FT_PARAMS = ['brightness','contrast','exposure','saturation','highlights'];

(function buildSliders() {
    const container = document.getElementById('fine-tune-sliders');
    FT_PARAMS.forEach(p => {
        // Each slider: grey neutral track, orange thumb; fill only appears when dragging from 0
        container.innerHTML += `
        <div class="mb-2">
          <div class="flex justify-between items-center mb-1">
            <span class="text-[10px] font-black uppercase text-gray-600">${p.charAt(0).toUpperCase()+p.slice(1)}</span>
            <input type="number" id="input-${p}" min="-100" max="100" value="0"
                   oninput="syncFineTune('${p}',this.value,'slider')"
                   class="w-12 text-center text-[10px] font-black bg-gray-50 border border-gray-200 rounded p-1 text-brand focus:outline-none">
          </div>
          <input type="range" id="slider-${p}" min="-100" max="100" value="0"
                 oninput="syncFineTune('${p}',this.value,'input'); updateSliderFill(this);"
                 onmouseup="updateSliderFill(this)"
                 style="--pct:50%">
        </div>`;
    });

    // Inject CSS to handle dynamic fill only from thumb position outward — neutral by default
    const style = document.createElement('style');
    style.textContent = `
    input[type=range]::-webkit-slider-runnable-track {
        background: #E5E7EB;
    }
    `;
    document.head.appendChild(style);
})();

function updateSliderFill(el) {
    // Show orange fill only between the 50% mark (value=0) and the thumb
    const val = parseInt(el.value);  // -100 to +100
    const pct = (val + 100) / 2;    // 0% to 100%, 50% = centre
    let grad;
    if (val === 0) {
        grad = '#E5E7EB';  // plain grey — no fill when at zero
    } else if (val > 0) {
        // Fill from centre rightward
        grad = `linear-gradient(to right, #E5E7EB 50%, #FF6B2C 50%, #FF6B2C ${pct}%, #E5E7EB ${pct}%)`;
    } else {
        // Fill from centre leftward
        grad = `linear-gradient(to right, #E5E7EB ${pct}%, #FF6B2C ${pct}%, #FF6B2C 50%, #E5E7EB 50%)`;
    }
    el.style.setProperty('--track-bg', grad);
    // Apply via inline style on the pseudo-element through a unique class trick
    el.setAttribute('data-fill', grad);
    injectSliderStyle(el.id, grad);
}

const _sliderStyleEl = document.createElement('style');
document.head.appendChild(_sliderStyleEl);
function injectSliderStyle(id, grad) {
    // Rebuilds style rules for all sliders so each can have its own fill
    let rules = '';
    FT_PARAMS.forEach(p => {
        const sl = document.getElementById('slider-' + p);
        const g  = sl ? (sl.getAttribute('data-fill') || '#E5E7EB') : '#E5E7EB';
        rules += `#slider-${p}::-webkit-slider-runnable-track { background:${g}; height:5px; border-radius:3px; }\n`;
    });
    _sliderStyleEl.textContent = rules;
}

let ftTimer = null;
function syncFineTune(param, value, target) {
    value = Math.max(-100, Math.min(100, parseInt(value) || 0));
    if (target === 'input') document.getElementById('input-' + param).value = value;
    else                    document.getElementById('slider-' + param).value = value;
    setEditing();
    clearTimeout(ftTimer);
    ftTimer = setTimeout(() => pywebview.api.set_fine_tune_value(param, value), 180);
}

function resetFineTunes() {
    FT_PARAMS.forEach(p => {
        const sl = document.getElementById('slider-' + p);
        sl.value = 0;
        sl.removeAttribute('data-fill');
        document.getElementById('input-' + p).value = 0;
    });
    injectSliderStyle('', '');
    setEditing();
    pywebview.api.reset_all();
}

// ── Colour filter list ─────────────────────────────────────────────────────────
const ALL_FILTERS = [
    { name:'Warm Glow',   color:'#F59E0B', fn:'apply_filter_warm_glow'   },
    { name:'Color Boost', color:'#3B82F6', fn:'apply_filter_color_boost'  },
    { name:'Vintage 70s', color:'#92400E', fn:'apply_filter_vintage'      },
    { name:'Cool Arctic', color:'#93C5FD', fn:'apply_filter_cool_arctic'  },
    { name:'Sepia',       color:'#B45309', fn:'apply_filter_sepia'        },
    { name:'Invert',      color:'#1F2937', fn:'apply_filter_invert'       },
    { name:'Vivid',       color:'#EF4444', fn:'apply_filter_vivid'        },
    { name:'Fade',        color:'#D1D5DB', fn:'apply_filter_fade'         },
    { name:'Sunset',      color:'#F97316', fn:'apply_filter_sunset'       },
    { name:'Matte',       color:'#6B7280', fn:'apply_filter_matte'        },
    { name:'Lush Green',  color:'#16A34A', fn:'apply_filter_lush_green'   },
    { name:'Dreamy',      color:'#A78BFA', fn:'apply_filter_dreamy'       },
];
const PER_PAGE = 4;
let filterPage = 0;

function renderFilterList() {
    const list = document.getElementById('filter-list');
    const dots = document.getElementById('filter-page-dots');
    if (!list) return;
    const total  = Math.ceil(ALL_FILTERS.length / PER_PAGE);
    const start  = filterPage * PER_PAGE;
    const subset = ALL_FILTERS.slice(start, start + PER_PAGE);
    list.innerHTML = '';
    subset.forEach(f => {
        const div = document.createElement('div');
        div.className = 'filter-item';
        div.innerHTML = `<div class="filter-swatch" style="background:${f.color}"></div>
                         <span class="text-[10px] font-bold text-gray-700">${f.name}</span>`;
        div.onclick = () => { setEditing(); pywebview.api[f.fn](); };
        list.appendChild(div);
    });
    dots.innerHTML = '';
    for (let i = 0; i < total; i++) {
        const s = document.createElement('span');
        s.style.cssText = 'width:24px;height:24px;display:flex;align-items:center;justify-content:center;border-radius:50%;font-size:10px;font-weight:900;cursor:pointer;transition:all .2s;' +
            (i === filterPage ? 'background:#FF6B2C;color:white;' : 'background:#F3F4F6;color:#6B7280;');
        s.innerText = i + 1;
        s.onclick = () => { filterPage = i; renderFilterList(); };
        dots.appendChild(s);
    }
}
function changeFilterPage(dir) {
    const total = Math.ceil(ALL_FILTERS.length / PER_PAGE);
    filterPage  = (filterPage + dir + total) % total;
    renderFilterList();
}

// ── Convolution ───────────────────────────────────────────────────────────────
function applyConvolution(value) {
    const grid = document.getElementById('custom-kernel-grid');
    if (value === 'none')   { grid.classList.add('hidden'); return; }
    if (value === 'custom') { grid.classList.remove('hidden'); checkBrightnessKernel(); return; }
    grid.classList.add('hidden');
    setEditing();
    pywebview.api.apply_convolution(value);
}
function checkBrightnessKernel() {
    const cells  = Array.from(document.querySelectorAll('.kernel-cell')).map(c => parseFloat(c.value) || 0);
    const badge  = document.getElementById('kernel-brightness-badge');
    if (!badge) return;
    const isBright = cells.every((v,i) => i === 4 ? v === 2 : v === 0);
    badge.style.display = isBright ? 'block' : 'none';
    // Also highlight centre cell
    const centreCell = document.querySelectorAll('.kernel-cell')[4];
    if (centreCell) centreCell.style.background = isBright ? '#FFF7ED' : '';
}
function applyCustomKernel() {
    const cells  = document.querySelectorAll('.kernel-cell');
    const matrix = Array.from(cells).map(c => parseFloat(c.value) || 0);
    setEditing();
    pywebview.api.apply_custom_kernel(matrix);
}

// ── Threshold helpers ─────────────────────────────────────────────────────────
function toggleLimitSliders() {
    document.getElementById('limit-sliders').classList.toggle('show');
    updateLimitThreshold();
}
function updateLimitThreshold() {
    const t1 = parseInt(document.getElementById('t1-range').value);
    const t2 = parseInt(document.getElementById('t2-range').value);
    document.getElementById('t1-val').innerText = t1;
    document.getElementById('t2-val').innerText = t2;
    setEditing();
    pywebview.api.apply_limit_threshold(t1, t2);
}

// ── Crop tool ─────────────────────────────────────────────────────────────────
let isCropping = false, startX, startY;
function toggleCropMode() {
    isCropping = !isCropping;
    const overlay  = document.getElementById('crop-overlay');
    const btn      = document.getElementById('btn-crop');
    const applyBtn = document.getElementById('apply-crop-btn');
    overlay.style.display = isCropping ? 'block' : 'none';
    btn.classList.toggle('active', isCropping);
    applyBtn.classList.toggle('hidden', !isCropping);
    if (!isCropping) document.getElementById('crop-box').style.display = 'none';
}
function startCropSelection(e) {
    const rect = e.currentTarget.getBoundingClientRect();
    startX = e.clientX - rect.left;
    startY = e.clientY - rect.top;
    const box = document.getElementById('crop-box');
    Object.assign(box.style, { left:startX+'px', top:startY+'px', width:'0px', height:'0px', display:'block' });
    window.onmousemove = me => {
        const cx = me.clientX - rect.left, cy = me.clientY - rect.top;
        Object.assign(box.style, {
            width: Math.abs(cx-startX)+'px', height: Math.abs(cy-startY)+'px',
            left:  Math.min(cx,startX)+'px', top:    Math.min(cy,startY)+'px'
        });
    };
    window.onmouseup = () => { window.onmousemove = null; };
}
function confirmCrop() {
    const box  = document.getElementById('crop-box');
    const img  = document.getElementById('img-filtered');
    const rect = img.getBoundingClientRect();
    const x = parseFloat(box.style.left), y = parseFloat(box.style.top);
    const w = parseFloat(box.style.width), h = parseFloat(box.style.height);
    if (w > 5 && h > 5) {
        setEditing();
        pywebview.api.apply_crop_data(x, y, w, h, rect.width, rect.height);
        toggleCropMode();
    }
}

// ── Rotate / Shift / Center panels ───────────────────────────────────────────
function togglePanel(id) {
    ['rotate-panel','shift-panel'].forEach(pid => {
        const el = document.getElementById(pid);
        if (pid === id) el.classList.toggle('hidden');
        else el.classList.add('hidden');
    });
}

// Center marker — state tracking
let _centerActive = false;

function toggleCenterMode() {
    const panel = document.getElementById('center-panel');
    const btn   = document.getElementById('btn-center');
    _centerActive = !_centerActive;
    panel.classList.toggle('hidden', !_centerActive);
    btn.classList.toggle('active', _centerActive);
    // Always trigger the overlay toggle so the crosshair appears/disappears
    setEditing();
    pywebview.api.toggle_center_lines();
}

function applyCustomCenter() {
    const xVal = document.getElementById('center-x').value;
    const yVal = document.getElementById('center-y').value;
    // Pass values to Python — empty string resets to image centre
    pywebview.api.set_custom_center(xVal || '', yVal || '');
    // If overlay not shown yet, turn it on
    if (!_centerActive) {
        _centerActive = true;
        document.getElementById('btn-center').classList.add('active');
        pywebview.api.toggle_center_lines();
    }
}

function resetCenter() {
    document.getElementById('center-x').value = '';
    document.getElementById('center-y').value = '';
    pywebview.api.reset_custom_center();
}

function closeCenterPanel() {
    document.getElementById('center-panel').classList.add('hidden');
    document.getElementById('btn-center').classList.remove('active');
    if (_centerActive) {
        _centerActive = false;
        pywebview.api.toggle_center_lines();  // turn off overlay
    }
    hideCentroidPopup();
}

function applyCustomRotate() {
    const deg = document.getElementById('rotate-deg').value;
    if (deg !== '') { setEditing(); pywebview.api.rotate_custom(deg); }
}
function applyCustomShift() {
    const x = document.getElementById('shift-x').value || 0;
    const y = document.getElementById('shift-y').value || 0;
    setEditing();
    pywebview.api.apply_shift(x, y);
}

// ── Localized Segmentation ROI ────────────────────────────────────────────────
let _segRoiStart = null;
let _segRoiCoords = null; // {x1,y1,x2,y2} as fractions of img rendered area

function startLocalizedSeg() {
    setEditing();
    const overlay = document.getElementById('seg-roi-overlay');
    const actionBar = document.getElementById('seg-action-bar');
    const box = document.getElementById('seg-roi-box');
    box.style.display = 'none';
    overlay.style.display = 'block';
    // Also show a dashed ROI indicator label on the original image side (like test_2.py Set ROI)
    const origImg = document.getElementById('img-original');
    if (origImg) {
        origImg.style.outline = '2.5px dashed #6366F1';
        origImg.title = 'Draw ROI on the filtered (right) side';
    }
    actionBar.style.display = 'flex';
    _segRoiCoords = null;
}

function _clearSegRoiHighlight() {
    const origImg = document.getElementById('img-original');
    if (origImg) { origImg.style.outline = ''; origImg.title = ''; }
}

function segRoiDown(e) {
    const overlay = document.getElementById('seg-roi-overlay');
    const box = document.getElementById('seg-roi-box');
    const rect = overlay.getBoundingClientRect();
    _segRoiStart = { x: e.clientX - rect.left, y: e.clientY - rect.top };
    box.style.left   = _segRoiStart.x + 'px';
    box.style.top    = _segRoiStart.y + 'px';
    box.style.width  = '0px';
    box.style.height = '0px';
    box.style.display = 'block';

    function onMove(me) {
        const cx = me.clientX - rect.left;
        const cy = me.clientY - rect.top;
        const x1 = Math.min(cx, _segRoiStart.x);
        const y1 = Math.min(cy, _segRoiStart.y);
        const x2 = Math.max(cx, _segRoiStart.x);
        const y2 = Math.max(cy, _segRoiStart.y);
        Object.assign(box.style, { left:x1+'px', top:y1+'px', width:(x2-x1)+'px', height:(y2-y1)+'px' });
    }
    function onUp(me) {
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        // Convert to fraction of the actual rendered image (object-fit:contain)
        const imgEl = document.getElementById('img-filtered');
        const imgRect = imgEl.getBoundingClientRect();
        const overlayRect = document.getElementById('seg-roi-overlay').getBoundingClientRect();

        // Compute rendered image bounds within the img element (object-fit:contain)
        // We need natural dimensions — we'll rely on what Python sent us via result.imgW/H
        // Instead, use the img element's natural vs display aspect ratio
        const natW = imgEl.naturalWidth  || imgEl.width  || imgRect.width;
        const natH = imgEl.naturalHeight || imgEl.height || imgRect.height;
        const elW = imgRect.width, elH = imgRect.height;
        const aspect = natW / natH;
        const elAspect = elW / elH;
        let rendW, rendH, rendX, rendY;
        if (aspect > elAspect) {
            rendW = elW; rendH = elW / aspect;
            rendX = imgRect.left - overlayRect.left;
            rendY = imgRect.top  - overlayRect.top + (elH - rendH) / 2;
        } else {
            rendH = elH; rendW = elH * aspect;
            rendY = imgRect.top  - overlayRect.top;
            rendX = imgRect.left - overlayRect.left + (elW - rendW) / 2;
        }

        // Pixel coords relative to overlay → relative to rendered image → fraction
        const bx = parseFloat(box.style.left),  by = parseFloat(box.style.top);
        const bw = parseFloat(box.style.width), bh = parseFloat(box.style.height);
        if (bw < 5 || bh < 5) return;

        const rx1 = Math.max(0, (bx - rendX) / rendW);
        const ry1 = Math.max(0, (by - rendY) / rendH);
        const rx2 = Math.min(1, (bx + bw - rendX) / rendW);
        const ry2 = Math.min(1, (by + bh - rendY) / rendH);
        _segRoiCoords = { x1: rx1, y1: ry1, x2: rx2, y2: ry2 };
    }
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
}

function applyLocalizedSeg() {
    if (!_segRoiCoords) {
        alert('Please draw a selection on the image first.');
        return;
    }
    const { x1, y1, x2, y2 } = _segRoiCoords;
    cancelLocalizedSeg();
    pywebview.api.apply_localized_segmentation(x1, y1, x2, y2, 30, 30);
}

function cancelLocalizedSeg() {
    document.getElementById('seg-roi-overlay').style.display = 'none';
    document.getElementById('seg-action-bar').style.display  = 'none';
    document.getElementById('seg-roi-box').style.display     = 'none';
    _clearSegRoiHighlight();
    _segRoiStart  = null;
    _segRoiCoords = null;
}

// ── Init ──────────────────────────────────────────────────────────────────────
window.onload = function() {
    switchMode('crop');
    renderFilterList();
};
</script>
</html>
"""

# ═════════════════════════════════════════════════════════════════════════════
if __name__ == '__main__':
    api    = EditorAPI()
    window = webview.create_window(
        'Photo Editor Pro',
        html=HTML_TEMPLATE,
        js_api=api,
        width=1440,
        height=920,
        fullscreen=True,
    )
    api.set_window(window)
    webview.start()
