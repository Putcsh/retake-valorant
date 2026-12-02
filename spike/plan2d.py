"""Cale la minimap de la diffusion sur le plan propre de valorant-api (rotation, échelle, décalage),
projette les joueurs détectés et nomme la zone (callout) où se trouve chacun.

Usage: python plan2d.py <maps.json> <map.png> <nom_map> <frame.png> [<frame.png> ...] --out <dossier>
"""
import argparse
import json
import os
import sys
import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import minimap  # noqa: E402

# Quarts de tour horaires appliqués au plan propre pour retrouver l'orientation de la diffusion (varie selon la map)
ROTATIONS = {0: None, 1: cv2.ROTATE_90_CLOCKWISE, 2: cv2.ROTATE_180, 3: cv2.ROTATE_90_COUNTERCLOCKWISE}


def rotate(img, k):
    return img if k == 0 else cv2.rotate(img, ROTATIONS[k])


def to_rotated(x, y, k, n):
    """Point du plan propre (n x n) -> même point dans le plan tourné de k quarts de tour horaires."""
    return [(x, y), (n - 1 - y, x), (n - 1 - x, n - 1 - y), (y, n - 1 - x)][k]


def from_rotated(x, y, k, n):
    return [(x, y), (y, n - 1 - x), (n - 1 - x, n - 1 - y), (n - 1 - y, x)][k]


def floor_edges(img_gray):
    edges = cv2.Canny(cv2.GaussianBlur(img_gray, (3, 3), 0), 50, 150)
    return cv2.GaussianBlur(edges.astype(np.float32), (7, 7), 0)  # tolère 2-3 px d'écart


def calibrate(frame, clean_rgba, margin=25):
    """Cherche la rotation, l'échelle et le décalage qui superposent le plan propre à la minimap de la frame."""
    x0, y0, x1, y1 = minimap.MINIMAP
    x0, y0 = max(x0 - margin, 0), max(y0 - margin, 0)
    target = floor_edges(cv2.cvtColor(frame[y0:y1 + margin, x0:x1 + margin], cv2.COLOR_BGR2GRAY))
    best = (-1, None)
    for k in ROTATIONS:
        alpha = rotate(clean_rgba[:, :, 3], k)  # canal alpha = silhouette du sol
        ys, xs = np.where(alpha > 0)
        bx, by = xs.min(), ys.min()
        alpha = alpha[by:ys.max() + 1, bx:xs.max() + 1]  # sans les marges transparentes
        for s in np.arange(0.25, 0.56, 0.003):
            tpl = floor_edges(cv2.resize(alpha, None, fx=s, fy=s, interpolation=cv2.INTER_AREA))
            if tpl.shape[0] > target.shape[0] or tpl.shape[1] > target.shape[1]:
                continue
            _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(target, tpl, cv2.TM_CCOEFF_NORMED))
            if score > best[0]:
                best = (score, (s, x0 + loc[0] - bx * s, y0 + loc[1] - by * s, k))
    return best


def frame_to_clean(px, py, calib, size):
    """Pixel de la frame -> pixel du plan propre non tourné."""
    s, tx, ty, k = calib
    return from_rotated((px - tx) / s, (py - ty) / s, k, size)


def callouts_px(mapinfo, size):
    out = []
    for c in mapinfo.get("callouts") or []:
        gx, gy = c["location"]["x"], c["location"]["y"]
        u = gy * mapinfo["xMultiplier"] + mapinfo["xScalarToAdd"]
        v = gx * mapinfo["yMultiplier"] + mapinfo["yScalarToAdd"]
        out.append((f'{c["superRegionName"]} {c["regionName"]}', u * size, v * size))
    return out


def nearest(callouts, x, y):
    return min(callouts, key=lambda c: (c[1] - x) ** 2 + (c[2] - y) ** 2)[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("maps_json")
    ap.add_argument("map_png")
    ap.add_argument("map_name")
    ap.add_argument("frames", nargs="+")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    mapinfo = next(m for m in json.load(open(args.maps_json))["data"] if m["displayName"].lower() == args.map_name.lower())
    clean = cv2.imread(args.map_png, cv2.IMREAD_UNCHANGED)
    size = clean.shape[0]
    callouts = callouts_px(mapinfo, size)

    score, calib = calibrate(cv2.imread(args.frames[0]), clean)
    print(f"calibration: echelle={calib[0]:.3f} offset=({calib[1]:.0f}, {calib[2]:.0f}) "
          f"quarts de tour={calib[3]} score={score:.3f}")

    for path in args.frames:
        frame = cv2.imread(path)
        _, found = minimap.detect(frame)
        x0, y0 = minimap.MINIMAP[:2]
        canvas = cv2.cvtColor(clean, cv2.COLOR_BGRA2BGR)
        canvas[clean[:, :, 3] == 0] = (30, 30, 30)
        for name, cx, cy in callouts:
            cv2.putText(canvas, name, (int(cx) - 30, int(cy)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 200, 200), 1)
        lines = []
        for team, _, _, rx, ry, _ in found:
            x, y = frame_to_clean(x0 + rx / minimap.SCALE, y0 + ry / minimap.SCALE, calib, size)
            color = (200, 200, 0) if team == "teal" else (40, 40, 230)
            cv2.circle(canvas, (int(x), int(y)), 14, color, -1)
            lines.append(f"{team}:{nearest(callouts, x, y)}")
        cv2.imwrite(os.path.join(args.out, os.path.basename(path)), rotate(canvas, calib[3]))  # orientation de la diffusion
        print(os.path.basename(path), sorted(lines))


if __name__ == "__main__":
    main()
