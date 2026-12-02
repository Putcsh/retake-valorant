"""Spike: détecte les icônes de joueurs sur la minimap d'une frame de diffusion VCT (1080p).

Usage: python minimap.py <frame.png> [<frame.png> ...] --out <dossier>
Sortie: positions (x, y normalisés 0-1 dans la minimap) + image annotée par frame.
"""
import argparse
import os
import cv2
import numpy as np

# ponytail: ROI calée à la main sur l'habillage Champions Paris 2025, une calibration par habillage
MINIMAP = (60, 45, 440, 465)  # x0, y0, x1, y1 en 1080p
SCALE = 2

# Teinte OpenCV (0-180) de l'anneau autour de l'icône, par équipe
TEAMS = {"teal": [(75, 95)], "red": [(0, 8), (170, 180)]}


def ring_team(hsv, cx, cy, r):
    """Couleur dominante dans l'anneau autour du centre, None si ni teal ni rouge."""
    mask = np.zeros(hsv.shape[:2], np.uint8)
    cv2.circle(mask, (cx, cy), r + 3, 255, 4)
    px = hsv[mask > 0]
    px = px[(px[:, 1] > 110) & (px[:, 2] > 110)]  # pixels saturés et lumineux seulement
    if len(px) < 8:
        return None
    votes = {t: sum(((px[:, 0] >= lo) & (px[:, 0] <= hi)).sum() for lo, hi in rngs) for t, rngs in TEAMS.items()}
    team = max(votes, key=votes.get)
    return team if votes[team] >= 8 else None


def detect(frame):
    x0, y0, x1, y1 = MINIMAP
    roi = cv2.resize(frame[y0:y1, x0:x1], None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_CUBIC)
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    gray = cv2.medianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), 3)
    circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1, minDist=12,
                               param1=80, param2=14, minRadius=10, maxRadius=17)
    found = []
    for cx, cy, r in (np.round(circles[0]).astype(int) if circles is not None else []):
        team = ring_team(hsv, cx, cy, r)
        if team:
            found.append((team, cx / roi.shape[1], cy / roi.shape[0], cx, cy, r))
    return roi, found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames", nargs="+")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for path in args.frames:
        roi, found = detect(cv2.imread(path))
        for team, _, _, cx, cy, r in found:
            cv2.circle(roi, (cx, cy), r + 4, (255, 255, 0) if team == "teal" else (0, 0, 255), 2)
        name = os.path.basename(path)
        cv2.imwrite(os.path.join(args.out, name), roi)
        counts = {t: sum(f[0] == t for f in found) for t in TEAMS}
        print(name, counts, [(f[0], round(f[1], 3), round(f[2], 3)) for f in found])


if __name__ == "__main__":
    main()
