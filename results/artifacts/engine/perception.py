"""Perception capability: image -> structured scene (OCR lines + geometric primitives).

Local and deterministic: RapidOCR (PP-OCR ONNX models) for text, OpenCV for
rectangles/labels, occluders, connector lines and marks.  No network, no API key.
The scene only records *visible* facts; it never fills unreadable regions from metadata.

Scene (all boxes normalised xyxy in [0,1]):
  texts      [{id,text,bbox,score,role}]       role: header|decor|content
  rects      [{id,bbox,fill,sides,parent,area}] sides: {top,bottom,left,right}: border|occluded|none
  occluders  [{id,bbox,kind}]                   kind: solid|hatched
  connectors [{id,bbox,touches:[rect ids],occluded_end:bool}]
  marks      [{id,shape,filled,closed,bbox,color,holes}]
  header     {text,kind,face}
"""
import hashlib
import json
import math
import os
import re
from pathlib import Path

import numpy as np

VERSION = "perception-1.4"

_OCR = None


def _ocr_engine():
    global _OCR
    if _OCR is None:
        import logging
        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _OCR = RapidOCR(params={"Global.log_level": "error"})  # model-load INFO lines would pollute output
    return _OCR


class MaterialReadError(Exception):
    pass


def model_config():
    import rapidocr
    import cv2
    return {"ocr": "rapidocr", "ocr_version": getattr(rapidocr, "__version__", "unknown"),
            "ocr_models": "PP-OCR ONNX (rapidocr default det/cls/rec)", "opencv": cv2.__version__,
            "perception_version": VERSION}


# ---------------------------------------------------------------- helpers

def _nb(b, w, h):
    x1, y1, x2, y2 = b
    return [max(0.0, min(1.0, x1 / w)), max(0.0, min(1.0, y1 / h)),
            max(0.0, min(1.0, x2 / w)), max(0.0, min(1.0, y2 / h))]


def _inter(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _area(a):
    return max(0, a[2] - a[0]) * max(0, a[3] - a[1])


def _iou(a, b):
    i = _inter(a, b)
    u = _area(a) + _area(b) - i
    return i / u if u else 0.0


def _inside(inner, outer, tol=0.0):
    return inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol


def _center(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


HEADER_RE = re.compile(r"^(.{2,12}?)\s*/\s*(.{1,16})$")
DECOR_RE = re.compile(r"^(档案|运输记录|批次备注|练习资料)")


# ---------------------------------------------------------------- OCR

def _ocr(img_bgr):
    eng = _ocr_engine()
    res = eng(img_bgr)
    out = []
    if res is None or res.boxes is None:
        return out
    for poly, txt, sc in zip(res.boxes, res.txts, res.scores):
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        out.append({"text": str(txt), "px": [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))],
                    "score": float(sc)})
    return out


# ---------------------------------------------------------------- geometry

def _gray_masks(img):
    import cv2
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    lum = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.int16)
    sat = hsv[:, :, 1].astype(np.int16)
    return lum, sat, hsv


def _occluders(img, lum, sat, text_px):
    """Solid gray blocks and hatched (striped gray) regions."""
    import cv2
    h, w = lum.shape
    mid = ((lum >= 115) & (lum <= 205) & (sat < 45)).astype(np.uint8)
    # close small gaps (hatching), then remove thin lines (borders, connectors)
    closed = cv2.morphologyEx(mid, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(opened, 8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 350 or bw < 14 or bh < 10:
            continue
        if bw > 0.9 * w and bh > 0.9 * h:
            continue
        fill = area / float(bw * bh)
        if fill < 0.55:
            continue
        region = img[y:y + bh, x:x + bw]
        rl = lum[y:y + bh, x:x + bw]
        dark_frac = float((rl < 110).mean())
        kind = "hatched" if float(rl.std()) > 12 else "solid"
        # reject things that are mostly text glyph clusters (anti-aliased text is mid-gray)
        if kind == "solid" and float(rl.std()) > 40 and dark_frac > 0.2:
            continue
        box = [int(x), int(y), int(x + bw), int(y + bh)]
        covered = sum(_inter(box, t["px"]) for t in text_px)
        # OCR line boxes may span an occluder sitting between two words; a flat, uniform gray block is
        # still an occluder even when a text box overlaps it (glyph clusters are never this uniform)
        hist = np.bincount(np.clip(rl, 0, 255).astype(np.int64).ravel(), minlength=256)
        mode = int(hist[115:206].argmax() + 115)
        uniform = float((np.abs(rl - mode) <= 4).mean()) >= 0.35  # a flat fill dominates the box
        if covered > 0.4 * bw * bh and not uniform:
            continue
        out.append({"px": box, "kind": kind,
                    "mean": [int(v) for v in region.reshape(-1, 3).mean(0)]})
    return out


# ---------------------------------------------------------------- similar-glyph check (O/0, I/l/1)
#
# The OCR recogniser is a language model over glyphs and will happily read the letter O in a model
# number as the digit 0.  For model-like tokens (Latin letters mixed with digits) each glyph is located
# as a connected component and its width/height ratio is compared with the shapes of proportional
# sans fonts: 0 ~0.64-0.77 vs O ~0.88-0.96; 1 (with flag) ~0.28-0.39 vs I/l ~0.08-0.13 (anti-aliasing
# widens binarised glyphs a little).  A confident
# contradiction corrects the character; a ratio between the bands marks the token glyph_uncertain.
SIMILAR = set("0Oo1Il")
O_LETTER, O_DIGIT, I_DIGIT, I_LETTER = 0.83, 0.79, 0.22, 0.17  # ratios after Otsu binarisation
LEAN_MARGIN = 0.008  # inside the uncertain band, a ratio this far from the band centre is a (weak) lean


def _lean(r, lo, hi):
    """Weak local preference inside an uncertain band: 'letter' / 'digit' / None (no lean)."""
    mid = (lo + hi) / 2
    if abs(r - mid) < LEAN_MARGIN:
        return None
    return ("letter" if r > mid else "digit") if (lo, hi) == (O_DIGIT, O_LETTER) else ("digit" if r > mid else "letter")


def _glyph_check(lum, t):
    """Return (text, uncertain, leans).  leans: {tail_index: 'letter'|'digit'|None} for uncertain glyphs."""
    import cv2
    txt = t["text"].strip()
    tail = re.split(r"[:：]", txt)[-1]
    chars = [c for c in tail if not c.isspace()]
    if not chars or not (SIMILAR & set(chars)):
        return txt, None, {}
    if not (any(c.isdigit() for c in chars) and any(c.isascii() and c.isalpha() for c in chars)):
        return txt, None, {}
    if not all(c.isascii() for c in chars):
        return txt, None, {}
    x1, y1, x2, y2 = [int(round(v)) for v in t["px"]]
    crop = lum[max(0, y1 - 2):y2 + 2, max(0, x1 - 2):x2 + 2].astype(np.uint8)
    if crop.size == 0:
        return txt, None, {}
    _, bw = cv2.threshold(crop, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, _, st, _ = cv2.connectedComponentsWithStats(bw, 8)
    comps = [list(st[i][:4]) for i in range(1, n) if st[i][4] >= 3]
    comps.sort(key=lambda c: c[0])
    merged = []  # merge components that overlap horizontally (i/j dots, stacked colon dots, CJK parts)
    for x, y, w, h in comps:
        if merged and x < merged[-1][0] + merged[-1][2] - 1:
            mx, my, mw, mh = merged[-1]
            nx, ny = min(mx, x), min(my, y)
            merged[-1] = [nx, ny, max(mx + mw, x + w) - nx, max(my + mh, y + h) - ny]
        else:
            merged.append([x, y, w, h])
    if len(merged) < len(chars):
        return txt, None, {}
    glyphs = merged[-len(chars):]
    hs = sorted(g[3] for g, c in zip(glyphs, chars) if c.isalnum())
    if not hs:
        return txt, None, {}
    med = hs[len(hs) // 2]
    for g, c in zip(glyphs, chars):  # sanity: the mapping must look like the string
        if c == "-" and not (g[3] < 0.45 * med and g[2] > g[3]):
            return txt, None, {}
        if c.isalnum() and g[3] < 0.6 * med:
            return txt, None, {}
    out, uncertain, leans = list(chars), False, {}
    for k, (g, c) in enumerate(zip(glyphs, chars)):
        r = g[2] / float(g[3])
        if c in "0Oo":
            if r >= O_LETTER:
                out[k] = "O"
            elif r <= O_DIGIT:
                out[k] = "0"
            else:
                uncertain = True
                leans[k] = _lean(r, O_DIGIT, O_LETTER)
        elif c in "1Il":
            if r >= I_DIGIT:
                out[k] = "1"
            elif r <= I_LETTER:
                out[k] = c if c in "Il" else "I"
            else:
                uncertain = True
                leans[k] = _lean(r, I_LETTER, I_DIGIT)
    if out == chars:
        return txt, uncertain, leans
    fixed, it = [], iter(out)
    head = txt[:len(txt) - len(tail)] if tail else txt
    for c in tail:
        fixed.append(c if c.isspace() else next(it))
    return head + "".join(fixed), uncertain, leans


def _white_rects(img, lum):
    """Label interiors: (near) pure white connected regions."""
    import cv2
    h, w = lum.shape
    mn = img.min(axis=2)
    white = (mn >= 250).astype(np.uint8)
    white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(white, 4)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if bw < 40 or bh < 20 or area < 2500:
            continue
        if bw > 0.97 * w and bh > 0.97 * h:
            continue
        if area < 0.72 * bw * bh:  # non-rectangular white area (e.g. triangle interior)
            continue
        out.append([int(x), int(y), int(x + bw), int(y + bh)])
    return out


def _contour_rects(lum, occ_px):
    """Rectangles drawn with dark borders (package boxes, panels, page frame, labels)."""
    import cv2
    h, w = lum.shape
    dark = (lum < 175).astype(np.uint8)
    cnts, hier = cv2.findContours(dark, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    rects = []
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        if bw < 40 or bh < 25:
            continue
        a = cv2.contourArea(c)
        if a < 0.8 * bw * bh:
            continue
        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02 * peri, True)
        if len(approx) != 4:
            continue
        rects.append([int(x), int(y), int(x + bw), int(y + bh)])
    # dedupe inner/outer contours of the same stroke
    rects.sort(key=lambda r: -(r[2] - r[0]) * (r[3] - r[1]))
    keep = []
    for r in rects:
        if any(abs(r[0] - k[0]) <= 8 and abs(r[1] - k[1]) <= 8 and abs(r[2] - k[2]) <= 8 and abs(r[3] - k[3]) <= 8 for k in keep):
            continue
        keep.append(r)
    return keep


def _side_status(lum, sat, rect, occ_px, outward=True):
    """For each side of a rect interior, look just outside for a border stroke / occluder."""
    h, w = lum.shape
    x1, y1, x2, y2 = rect
    res = {}
    band = 6
    probes = {
        "top": (slice(max(0, y1 - band), max(0, y1)), slice(x1, x2)),
        "bottom": (slice(min(h, y2), min(h, y2 + band)), slice(x1, x2)),
        "left": (slice(y1, y2), slice(max(0, x1 - band), max(0, x1))),
        "right": (slice(y1, y2), slice(min(w, x2), min(w, x2 + band))),
    }
    for side, (sy, sx) in probes.items():
        reg = lum[sy, sx]
        if reg.size == 0:
            res[side] = "none"
            continue
        # collapse across the band: a pixel along the side counts as border if any probe pixel is dark
        axis = 0 if side in ("top", "bottom") else 1
        dark_line = (reg < 150).any(axis=axis)
        frac = float(dark_line.mean()) if dark_line.size else 0.0
        mid = ((reg >= 150) & (reg <= 205) & (sat[sy, sx] < 45)).any(axis=axis)
        mfrac = float(mid.mean()) if mid.size else 0.0
        if frac >= 0.85:
            res[side] = "border"
        elif frac + mfrac >= 0.85 and mfrac > 0.08:
            res[side] = "occluded"
        else:
            # also treat an occluder box overlapping this side as occlusion
            sb = [sx.start, sy.start, sx.stop, sy.stop]
            if any(_inter(sb, o["px"]) > 0.1 * _area(sb) for o in occ_px):
                res[side] = "occluded"
            else:
                res[side] = "none" if frac < 0.5 else "partial"
    return res


# photographed labels: paper is never digitally white, so a rect also counts as a white label when its
# interior is a uniform, neutral, fairly bright surface clearly brighter than what surrounds it
PHOTO_LABEL_MIN = 190      # median channel minimum of the interior
PHOTO_LABEL_CHROMA = 14    # max - min channel of the interior median (neutral paper, not a coloured panel)
PHOTO_LABEL_UNIFORM = 0.6  # share of interior pixels within +-18 of the median luminance
PHOTO_LABEL_CONTRAST = 35  # interior median luminance minus surrounding ring median luminance


def _fill_kind(img, rect, lum=None):
    x1, y1, x2, y2 = rect
    reg = img[y1 + 3:y2 - 3, x1 + 3:x2 - 3]
    if reg.size == 0:
        return "other"
    med = np.median(reg.reshape(-1, 3), axis=0)
    if med.min() >= 250:
        return "white"
    if lum is not None and _photo_label(lum, rect, med):
        return "white"
    return "light" if med.min() >= 225 else "other"


def _photo_label(lum, rect, med):
    if med.min() < PHOTO_LABEL_MIN or med.max() - med.min() > PHOTO_LABEL_CHROMA:
        return False
    h, w = lum.shape
    x1, y1, x2, y2 = rect
    inner = lum[y1 + 3:y2 - 3, x1 + 3:x2 - 3].astype(np.int16)
    m_in = float(np.median(inner))
    if float((np.abs(inner - m_in) <= 18).mean()) < PHOTO_LABEL_UNIFORM:
        return False
    gap, band = 6, 14  # skip the border stroke, then sample the surface around the rect
    ring = []
    for sy, sx in ((slice(max(0, y1 - gap - band), max(0, y1 - gap)), slice(x1, x2)),
                   (slice(min(h, y2 + gap), min(h, y2 + gap + band)), slice(x1, x2)),
                   (slice(y1, y2), slice(max(0, x1 - gap - band), max(0, x1 - gap))),
                   (slice(y1, y2), slice(min(w, x2 + gap), min(w, x2 + gap + band)))):
        r = lum[sy, sx]
        if r.size:
            ring.append(r.ravel())
    if not ring:
        return False
    ring = np.concatenate(ring)
    if ring.size < 200:  # rect touches the image edge on most sides: no reliable surrounding
        return False
    return m_in - float(np.median(ring)) >= PHOTO_LABEL_CONTRAST


def _marks(img, lum, sat, hsv, rects_px, text_px, occ_px):
    """Non-text graphics: dots, triangles, circles, squares, stars, coloured dots, lines."""
    import cv2
    h, w = lum.shape
    dark = (lum < 120).astype(np.uint8)
    colour = ((sat > 90) & (hsv[:, :, 2] > 110)).astype(np.uint8)
    mask = ((dark | colour) > 0).astype(np.uint8)
    # erase rectangle borders
    for r in rects_px:
        cv2.rectangle(mask, (r[0], r[1]), (r[2] - 1, r[3] - 1), 0, 7)
    # erase text boxes (padded)
    for t in text_px:
        x1, y1, x2, y2 = [int(v) for v in t["px"]]
        if t["text"].strip() in ("●", "•", "·", "○", "◯", "▲", "△", "★", "☆", "■", "□", "O", "o", "0"):
            continue
        mask[max(0, y1 - 2):y2 + 2, max(0, x1 - 2):x2 + 2] = 0
    for o in occ_px:
        x1, y1, x2, y2 = o["px"]
        mask[max(0, y1 - 3):y2 + 3, max(0, x1 - 3):x2 + 3] = 0
    n, lab, stats, cents = cv2.connectedComponentsWithStats(mask, 8)
    marks, lines, frames = [], [], []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 25 or max(bw, bh) < 7:
            continue
        comp = (lab[y:y + bh, x:x + bw] == i).astype(np.uint8)
        if bw > 0.4 * w and bh > 0.4 * h:
            frames.append({"px": [int(x), int(y), int(x + bw), int(y + bh)]})
            continue
        ys, xs = np.nonzero(lab[y:y + bh, x:x + bw] == i)
        (_, _), (rw, rh), _ = cv2.minAreaRect(np.column_stack([xs, ys]).astype(np.float32))
        elong = max(rw, rh) / max(1.0, min(rw, rh))
        if elong > 4 and max(rw, rh) > 25:
            lines.append({"px": [int(x), int(y), int(x + bw), int(y + bh)], "area": int(area)})
            continue
        cnts, hier = cv2.findContours(comp, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        outer_idx = max(range(len(cnts)), key=lambda k: cv2.contourArea(cnts[k]))
        outer = cnts[outer_idx]
        oa = cv2.contourArea(outer)
        holes = 0
        hole_area = 0.0
        if hier is not None:
            for k, hh in enumerate(hier[0]):
                if hh[3] == outer_idx:
                    ha = cv2.contourArea(cnts[k])
                    if ha > 0.15 * oa:
                        holes += 1
                        hole_area += ha
        peri = cv2.arcLength(outer, True)
        circ = 4 * math.pi * oa / (peri * peri) if peri else 0
        hull = cv2.convexHull(outer)
        ha_ = cv2.contourArea(hull)
        solidity = oa / ha_ if ha_ else 0
        approx = cv2.approxPolyDP(outer, 0.04 * peri, True)
        fill_ratio = area / max(1.0, oa)
        filled = holes == 0 and fill_ratio > 0.8
        closed = holes > 0 or filled
        v = len(approx)
        if not closed and ha_ and area / ha_ < 0.5:
            shape = "arc" if circ > 0.3 or v > 6 else "open"
        elif solidity < 0.75 and v >= 8:
            shape = "star"
        elif v == 3:
            shape = "triangle"
        elif v == 4 and solidity > 0.9:
            shape = "square"
        elif circ > 0.75:
            shape = "circle"
        else:
            shape = "blob"
        if shape == "circle" and filled and max(bw, bh) <= 40:
            shape = "dot"
        # colour of the mark
        sel = lab[y:y + bh, x:x + bw] == i
        pix = hsv[y:y + bh, x:x + bw][sel]
        col = None
        if len(pix) and float(((pix[:, 1] > 90) & (pix[:, 2] > 110)).mean()) > 0.5:
            hue = float(np.median(pix[:, 0]))
            col = ("red" if hue < 10 or hue >= 160 else "orange" if hue < 20 else "yellow" if hue < 35 else
                   "green" if hue < 85 else "blue" if hue < 130 else "purple")
        marks.append({"px": [int(x), int(y), int(x + bw), int(y + bh)], "shape": shape, "filled": bool(filled),
                      "closed": bool(closed), "holes": int(holes), "color": col, "vertices": int(v),
                      "circularity": round(circ, 3), "solidity": round(solidity, 3)})
    return marks, lines, frames


def _connectors(lines, rects_px, occ_px):
    out = []
    for ln in lines:
        b = ln["px"]
        touches = []
        for ri, r in enumerate(rects_px):
            near = [r[0] - 8, r[1] - 8, r[2] + 8, r[3] + 8]
            inner = [r[0] + 8, r[1] + 8, r[2] - 8, r[3] - 8]
            if _inter(b, near) > 0 and not _inside(b, inner):
                # endpoint touches the border band of r
                touches.append(ri)
        occ_end = any(_inter([b[0] - 10, b[1] - 10, b[2] + 10, b[3] + 10], o["px"]) > 0 for o in occ_px)
        out.append({"px": b, "touches": touches, "occluded_end": occ_end})
    return out


# ---------------------------------------------------------------- photographed labels (perception-1.4)
# On a light background a label's paper edge is not dark enough to be found, but labels usually carry a
# printed frame line.  Two extensions, both narrow:
#  * a closed frame whose interior is light, neutral and uniform, holds text and holds no other rect is a label;
#  * a frame whose line is broken only where another (closed) label lies on top of it is still a label: the
#    covering label's edge is itself a clear boundary.  Breaks anywhere else (occluders, image edge) do not count.
FRAME_LABEL_MIN = 225
FRAME_TILT_MAX = 8.0


def _neutral_light(img, lum, mask_px=None, rect=None, poly=None, exclude=()):
    import cv2
    h, w = lum.shape
    m = np.zeros((h, w), np.uint8)
    if poly is not None:
        cv2.fillPoly(m, [poly.astype(np.int32)], 1)
        m = cv2.erode(m, np.ones((9, 9), np.uint8))
    else:
        x1, y1, x2, y2 = rect
        m[y1 + 4:y2 - 4, x1 + 4:x2 - 4] = 1
    for e in exclude:
        m[max(0, e[1]):e[3], max(0, e[0]):e[2]] = 0
    sel = m.astype(bool)
    if sel.sum() < 2000:
        return False
    med = np.median(img[sel], axis=0)
    if med.min() < FRAME_LABEL_MIN or med.max() - med.min() > PHOTO_LABEL_CHROMA:
        return False
    vals = lum[sel].astype(np.int16)
    return float((np.abs(vals - np.median(vals)) <= 18).mean()) >= PHOTO_LABEL_UNIFORM


def _promote_framed_labels(img, lum, rects, texts_px):
    """Closed contour frames on light backgrounds -> labels (see block comment above)."""
    h, w = lum.shape
    for r in rects:
        if r["fill"] == "white" or r["src"] != "contour":
            continue
        px = r["px"]
        if _area(px) > 0.5 * w * h:
            continue
        if any(o is not r and _inside(o["px"], px, tol=2) and _area(o["px"]) < 0.95 * _area(px) for o in rects):
            continue  # holds other rects: a panel / container, not a label
        if any(o is not r and o["fill"] == "white" and _inside(px, o["px"], tol=2) for o in rects):
            continue  # a frame printed on a label already recognised
        if not any(_inside([*_center(t["px"]), *_center(t["px"])], px) for t in texts_px):
            continue
        if _neutral_light(img, lum, rect=px):
            r["fill"] = "white"
            r["src"] = "frame"


def _covered_frames(img, lum, rects, texts_px):
    """Frames whose line is broken only underneath another label -> labels covered by that label."""
    import cv2
    h, w = lum.shape
    labels = [r for r in rects if r["fill"] == "white"]
    if not labels:
        return []
    dark = (lum < 175).astype(np.uint8)
    hit = cv2.dilate(dark, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(dark, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        bx, by, bw, bh = cv2.boundingRect(c)
        if bw < 80 or bh < 40 or bw > 0.9 * w or bh > 0.9 * h:
            continue
        if cv2.contourArea(c) > 0.3 * bw * bh:
            continue  # filled shape, not a line frame
        box_px = [bx, by, bx + bw, by + bh]
        if any(_iou(box_px, r["px"]) > 0.8 for r in rects):
            continue
        (cx, cy), (rw, rh), ang = cv2.minAreaRect(c)
        tilt = min(abs(ang) % 90, 90 - abs(ang) % 90)
        if tilt > FRAME_TILT_MAX or min(rw, rh) < 30:
            continue
        box = cv2.boxPoints(((cx, cy), (rw, rh), ang))
        covers, sides, missing = set(), [], 0
        ok = True
        for i in range(4):
            p, q = box[i], box[(i + 1) % 4]
            n = max(int(np.hypot(*(q - p)) // 4), 10)
            pts = [p + (q - p) * t for t in np.linspace(0.02, 0.98, n)]
            got = []
            for x, y in pts:
                xi, yi = int(min(max(x, 0), w - 1)), int(min(max(y, 0), h - 1))
                if hit[yi, xi]:
                    got.append(1)
                    continue
                got.append(0)
                missing += 1
                under = [L for L in labels if _inside([x, y, x, y], L["px"], tol=0.06 * max(L["px"][2] - L["px"][0], L["px"][3] - L["px"][1]))]
                if not under:
                    ok = False
                    break
                covers.update(L["id"] for L in under)
            if not ok:
                break
            sides.append(float(np.mean(got)))
        if not ok or not missing or min(sides) < 0.5 or sum(v >= 0.95 for v in sides) < 2:
            continue
        cover_px = [L["px"] for L in labels if L["id"] in covers]
        rect = [int(max(0, box[:, 0].min())), int(max(0, box[:, 1].min())), int(min(w, box[:, 0].max())), int(min(h, box[:, 1].max()))]
        if not any(_inside([*_center(t["px"]), *_center(t["px"])], rect) and
                   not any(_inside([*_center(t["px"]), *_center(t["px"])], cp) for cp in cover_px) for t in texts_px):
            continue  # must hold some text of its own
        if not _neutral_light(img, lum, poly=box, exclude=[[int(a) for a in cp] for cp in cover_px]):
            continue
        out.append({"px": rect, "src": "frame_covered", "covered_by": sorted(covers)})
    return out


# ---------------------------------------------------------------- main

def perceive(path):
    import cv2
    data = Path(path).read_bytes() if Path(path).exists() else None
    if not data:
        raise MaterialReadError("material_unavailable")
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise MaterialReadError("material_decode_failed")
    h, w = img.shape[:2]
    lum, sat, hsv = _gray_masks(img)
    texts_px = _ocr(img)
    occ = _occluders(img, lum, sat, texts_px)
    whites = _white_rects(img, lum)
    crects = _contour_rects(lum, occ)
    rects_px = []
    for r in whites:
        rects_px.append({"px": r, "src": "white"})
    for r in crects:
        if any(_iou(r, o["px"]) > 0.6 for o in occ):
            continue
        # a contour rect whose interior is one of the white rects -> same label
        if any(_iou([r[0] + 2, r[1] + 2, r[2] - 2, r[3] - 2], wr["px"]) > 0.85 for wr in rects_px):
            continue
        rects_px.append({"px": r, "src": "contour"})
    # drop page-sized frames (keep the inner page frame though)
    rects = []
    for i, r in enumerate(rects_px):
        sides = _side_status(lum, sat, r["px"], occ) if r["src"] == "white" else {k: "border" for k in ("top", "bottom", "left", "right")}
        rects.append({"id": f"r{i}", "bbox": _nb(r["px"], w, h), "px": r["px"], "src": r["src"],
                      "fill": _fill_kind(img, r["px"], lum), "sides": sides})
    _promote_framed_labels(img, lum, rects, texts_px)
    for j, r in enumerate(_covered_frames(img, lum, rects, texts_px)):
        rects.append({"id": f"rc{j}", "bbox": _nb(r["px"], w, h), "px": r["px"], "src": r["src"], "fill": "white",
                      "sides": {k: "border" for k in ("top", "bottom", "left", "right")}, "covered_by": r["covered_by"]})
    # parents (smallest strictly containing rect)
    for r in rects:
        best = None
        for o in rects:
            if o is r:
                continue
            if _inside(r["px"], o["px"], tol=6) and _area(o["px"]) > _area(r["px"]) * 1.05:
                if best is None or _area(o["px"]) < _area(best["px"]):
                    best = o
        r["parent"] = best["id"] if best else None
    marks, lines, frames = _marks(img, lum, sat, hsv, [r["px"] for r in rects], texts_px, occ)
    conns = _connectors(lines, [r["px"] for r in rects], occ)
    # texts
    texts = []
    header = {"text": None, "kind": None, "face": None}
    for i, t in enumerate(texts_px):
        b = _nb(t["px"], w, h)
        txt, glyph_uncertain, leans = _glyph_check(lum, t)
        role = "content"
        if b[1] < 0.15 and HEADER_RE.match(txt.replace("／", "/")) and header["text"] is None:
            m = HEADER_RE.match(txt.replace("／", "/"))
            header = {"text": txt, "kind": m.group(1).strip(), "face": m.group(2).strip()}
            role = "header"
        elif DECOR_RE.match(txt) and not any(_inside(b, r["bbox"], 0.002) and r["fill"] == "white" for r in rects):
            role = "decor"
        item = {"id": f"t{i}", "text": txt, "bbox": b, "score": round(t["score"], 4), "role": role}
        if txt != t["text"].strip():
            item["ocr_text"] = t["text"].strip()
        if glyph_uncertain:
            item["glyph_uncertain"] = True
            item["glyph_lean"] = {str(k): v for k, v in sorted(leans.items())}  # value-tail index -> lean
        texts.append(item)
    scene = {
        "version": VERSION, "w": w, "h": h, "header": header, "texts": texts,
        "rects": [{k: v for k, v in r.items() if k != "px"} | {"px": r["px"]} for r in rects],
        "occluders": [{"id": f"o{i}", "bbox": _nb(o["px"], w, h), "px": o["px"], "kind": o["kind"]} for i, o in enumerate(occ)],
        "marks": [{"id": f"k{i}", "bbox": _nb(m["px"], w, h)} | m for i, m in enumerate(marks)],
        "frames": [{"bbox": _nb(f["px"], w, h), "px": f["px"]} for f in frames],
        "connectors": [{"id": f"c{i}", "bbox": _nb(c["px"], w, h), "touches": [rects[j]["id"] for j in c["touches"]],
                        "px": c["px"], "occluded_end": c["occluded_end"]} for i, c in enumerate(conns)],
    }
    return scene


def cache_dir():
    d = Path(os.environ.get("AUDIT_CACHE_DIR") or (Path.home() / ".cache" / "shein_agent" / "perception"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def perceive_cached(path, use_cache=True):
    """Cache key = sha256(material bytes) + perception version (never the material ID)."""
    p = Path(path)
    if not p.exists():
        raise MaterialReadError("material_unavailable")
    data = p.read_bytes()
    key = hashlib.sha256(data).hexdigest() + "-" + VERSION
    f = cache_dir() / (key + ".json")
    if use_cache and f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8")), key, True
        except Exception:
            pass
    scene = perceive(p)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)
    return scene, key, False
