"""Lit le HUD d'une frame de diffusion VCT (1080p) : numéro de round, score, timer, map, barres de vie.

Usage: python hud.py <frame.png> [<frame.png> ...]
OCR : Vision sur macOS (Tesseract ne reconnaissait jamais le « 0 » de la police du score), RapidOCR ailleurs
(Windows). VALORANT_OCR=rapid force RapidOCR sur Mac, pour comparer les deux.
"""
import os
import re
import sys

import cv2

VISION = sys.platform == "darwin" and os.environ.get("VALORANT_OCR") != "rapid"
if VISION:
    import Vision
    from Foundation import NSData
_RAPID = []  # moteur RapidOCR, chargé au premier usage dans chaque processus

# ponytail: zones calées à la main sur l'habillage Champions Paris 2025, une calibration par habillage
ZONES = {
    "score_a": (805, 10, 850, 56),
    "score_b": (1072, 10, 1117, 56),
    "round": (915, 10, 1010, 28),
    "timer": (922, 28, 1000, 68),
    "map": (10, 3, 700, 22),  # bandeau des maps : « SUNSET 13-7 | CURRENT: ASCENT | NEXT: LOTUS »
}
DIGIT_FIX = str.maketrans("oOQDIl|SBgZ", "00001115892")  # confusions du mode rapide sur un chiffre isolé


def ocr(img, fast=False, binarize=True):
    """Texte lu dans une petite zone du HUD. binarize : ne garde que le texte blanc (inutile, voire nuisible, sur fond
    clair). fast : mode rapide de Vision, le seul qui lit un chiffre isolé (sans effet avec RapidOCR)."""
    img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    if binarize:
        text = cv2.inRange(cv2.cvtColor(img, cv2.COLOR_BGR2HSV), (0, 0, 150), (180, 70, 255))
        img = cv2.copyMakeBorder(255 - text, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)
    return vision(img, fast) if VISION else rapid(img)


def rapid(img):
    if not _RAPID:
        from rapidocr import RapidOCR
        # 1 thread par processus : l'analyse tourne déjà sur 8 processus en parallèle
        _RAPID.append(RapidOCR(params={"Global.log_level": "error", "Global.use_cls": False,
                                       "EngineConfig.onnxruntime.intra_op_num_threads": 1}))
    # reconnaissance seule : les zones lues tiennent sur une ligne, et la détection coûte 100 fois plus cher
    res = _RAPID[0](img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), use_det=False, use_cls=False)
    return " ".join(res.txts or ())


def vision(img, fast):
    png = cv2.imencode(".png", img)[1].tobytes()
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(1 if fast else 0)  # le mode rapide est le seul qui lit un chiffre isolé
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(NSData.dataWithBytes_length_(png, len(png)), None)
    handler.performRequests_error_([req], None)
    return " ".join(o.topCandidates_(1)[0].string() for o in req.results() or [])


def crop(frame, key):
    x0, y0, x1, y1 = ZONES[key]
    return frame[y0:y1, x0:x1]


def read_number(img):
    txt = ocr(img, fast=True).translate(DIGIT_FIX).replace(" ", "")
    return int(txt) if txt.isdigit() else None


def read_round(frame):
    for binarize in (False, True):  # image brute d'abord : la version binarisée lit souvent « 5 » comme « S »
        txt = ocr(crop(frame, "round"), binarize=binarize).upper()
        if m := re.search(r"RO\w*\s*([0-9OQDISBZ]{1,2})\b", txt):
            num = m[1].translate(DIGIT_FIX)
            if num.isdigit():
                return int(num)
    return None


def read_timer(frame):
    """Secondes restantes, None si illisible (spike posée : le timer est remplacé par une icône)."""
    txt = ocr(crop(frame, "timer")).replace(" ", "")
    if m := re.fullmatch(r"(\d{1,2}):(\d{2})", txt):
        return int(m[1]) * 60 + int(m[2])
    m = re.fullmatch(r"(\d{1,2})\.\d{1,2}", txt)  # sous 10 s le timer affiche des dixièmes
    return int(m[1]) if m else None


def read_score(frame):
    a, b = read_number(crop(frame, "score_a")), read_number(crop(frame, "score_b"))
    return [a, b] if a is not None and b is not None else None


def map_name(text):
    """Nom de la map en cours dans le bandeau. À partir de la 2e map d'une série, la map précédente et son score
    s'affichent avant « CURRENT: » : on prend le mot qui suit, sinon le premier."""
    m = re.search(r"CURRENT\W*([A-Z]+)", text.upper()) or re.search(r"([A-Z]+)", text.upper())
    # RapidOCR colle parfois les mots du bandeau : « SUNSETNEXT », « SUMMITDECIDER »
    return re.split(r"NEXT|DECIDER", m[1])[0].title() if m else ""


def read_map(frame):
    return map_name(ocr(crop(frame, "map"), binarize=False))


def left_is_teal(frame):
    """Couleur des barres de vie de gauche. La diffusion échange vert et rouge à la mi-temps : la couleur suit le camp."""
    hsv = cv2.cvtColor(frame[580:1020, 76:323], cv2.COLOR_BGR2HSV).reshape(-1, 3)
    s = hsv[hsv[:, 1] > 120]
    teal = ((s[:, 0] >= 70) & (s[:, 0] <= 100)).sum()
    red = ((s[:, 0] <= 10) | (s[:, 0] >= 165)).sum()
    return teal >= red


def bar_pixels(hsv):
    """Pixels aux couleurs exactes des barres de vie : teal ou rouge du HUD, saturés et lumineux. Les panneaux sont
    translucides : le décor derrière (murs orange, rouges) ne doit pas compter comme de la vie."""
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return (s > 120) & (v > 170) & (((h >= 75) & (h <= 95)) | (h >= 168))


def health(frame):
    """% de remplissage de la barre de vie de chaque joueur (5 à gauche puis 5 à droite). 0 = mort."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    out = []
    for x0, x1 in ((76, 323), (1597, 1843)):
        for i in range(5):
            y = 591 + 106 * i
            # colonne remplie : au moins 3 px de barre sur 9, insensible au décalage vertical
            filled = bar_pixels(hsv[y - 4:y + 5, x0:x1]).sum(axis=0) >= 3
            out.append(int(filled.mean() * 100))
    return out


if __name__ == "__main__":
    for path in sys.argv[1:]:
        f = cv2.imread(path)
        print(path.rsplit("/", 1)[-1], {"round": read_round(f), "score": read_score(f), "timer": read_timer(f),
                                        "map": read_map(f), "hp": health(f)})
