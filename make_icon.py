"""Icône de l'app (icon.png 1024 px + icon.ico pour Windows) : V aux couleurs des deux équipes, néon sur verre sombre.

Usage: python make_icon.py
"""
import os

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
N, PAD, RADIUS = 1024, 80, 200
TEAL, RED = np.array((192, 224, 52), float), np.array((100, 77, 255), float)  # BGR


def rounded_mask():
    m = np.zeros((N, N), np.uint8)
    a, b = PAD, N - PAD
    cv2.rectangle(m, (a + RADIUS, a), (b - RADIUS, b), 255, -1)
    cv2.rectangle(m, (a, a + RADIUS), (b, b - RADIUS), 255, -1)
    for cx in (a + RADIUS, b - RADIUS):
        for cy in (a + RADIUS, b - RADIUS):
            cv2.circle(m, (cx, cy), RADIUS, 255, -1, cv2.LINE_AA)
    return m.astype(float) / 255


def main():
    y = np.linspace(0, 1, N)[:, None, None]
    img = (1 - y) * np.array((34, 26, 20), float) + y * np.array((13, 9, 7), float)  # dégradé #141a22 -> #07090d
    img = np.repeat(img, N, axis=1)
    yy, xx = np.mgrid[0:N, 0:N] / N
    img += (np.exp(-((xx - .15) ** 2 + (yy - .1) ** 2) / .08)[..., None] * TEAL * .10 +   # halos d'ambiance
            np.exp(-((xx - .9) ** 2 + (yy - .95) ** 2) / .08)[..., None] * RED * .09)

    strokes = []
    for (p, q), color in ((((300, 290), (512, 735)), TEAL), (((724, 290), (512, 735)), RED)):
        m = np.zeros((N, N), np.uint8)
        cv2.line(m, p, q, 255, 92, cv2.LINE_AA)
        strokes.append((m.astype(float) / 255, color))
    for m, color in strokes:  # halo néon sous les traits
        glow = cv2.GaussianBlur(m, (0, 0), 38)
        img += glow[..., None] * color * .9
    for m, color in strokes:
        img = img * (1 - m[..., None]) + m[..., None] * (color * .82 + 255 * .18)  # cœur un peu blanchi

    mask = rounded_mask()
    edge = mask - cv2.erode(mask, np.ones((5, 5), np.uint8))  # liseré clair du verre, plus marqué en haut
    img += edge[..., None] * 255 * (.22 - .14 * yy[..., None])
    out = np.dstack([np.clip(img, 0, 255), mask * 255]).astype(np.uint8)
    cv2.imwrite(os.path.join(HERE, "icon.png"), out)

    try:
        from PIL import Image  # .ico multi-tailles pour Windows (Pillow vient avec RapidOCR)
    except ImportError:
        return  # Mac sans Pillow : icon.png suffit
    Image.open(os.path.join(HERE, "icon.png")).save(os.path.join(HERE, "icon.ico"),
                                                     sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])


if __name__ == "__main__":
    main()
