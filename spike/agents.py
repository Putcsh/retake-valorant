"""Reconnaît qui est qui : l'agent de chaque joueur (portrait du panneau latéral), puis le joueur derrière chaque
icône de la minimap. Icônes officielles : valorant-api (displayIcon pour les panneaux, minimapPortrait pour la minimap).

Usage: python agents.py <dossier_icones> <frame.png> [<frame.png> ...] --out <dossier>
"""
import glob
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import hud  # noqa: E402
import minimap  # noqa: E402

# Portrait de chaque joueur dans les panneaux latéraux (1080p, habillage VCT 2025-2026)
PORTRAITS = [(28, 552 + 106 * i, 77, 588 + 106 * i) for i in range(5)] + \
            [(1843, 552 + 106 * i, 1892, 588 + 106 * i) for i in range(5)]

# Pic fort : joueur placé d'office. Vraies icônes : médiane 0,85 ; fausses observées (utilitaires posés) : 0,63 à 0,67
MIN_SCORE = 0.68
# Pic faible (icône sombre comme Astra, à moitié cachée) : accepté seulement près de la dernière position du joueur
WEAK_SCORE = 0.5
MAX_JUMP = 15  # px en 1080p en 0,5 s (mesuré sur Corrode : médiane 4 px, 90 % des pas sous 9 px)
MEMORY = 2.0  # s pendant lesquels une position sert de référence au suivi
RELOCATE = 0.8  # pic assez sûr pour accepter un déplacement brusque (téléportation d'Omen/Yoru, dash, réapparition)
SIZES = (13, 14, 15, 16, 17)  # diamètre de l'icône en 1080p selon le zoom de la minimap


def _flatten(path, bg):
    m = cv2.imread(path, cv2.IMREAD_UNCHANGED).astype(np.float32)
    a = m[:, :, 3:4] / 255
    return (m[:, :, :3] * a + bg * (1 - a)).astype(np.uint8)


def load_icons(folder):
    """{agent: (portrait displayIcon, icône de minimap)} sur fond uni."""
    out = {}
    for path in glob.glob(os.path.join(folder, "*_mini.png")):
        name = os.path.basename(path)[:-9]
        out[name] = (_flatten(os.path.join(folder, name + ".png"), 40), _flatten(path, 60))
    return out


def panel_agents(frame, icons):
    """Agent de chacun des 10 joueurs. Les portraits de droite sont en miroir."""
    out = []
    for i, (x0, y0, x1, y1) in enumerate(PORTRAITS):
        crop = frame[y0:y1, x0:x1]
        if i >= 5:
            crop = cv2.flip(crop, 1)
        scores = {}
        for name, (portrait, _) in icons.items():
            scores[name] = max(  # le panneau montre un recadrage du portrait : on le cherche à plusieurs tailles
                cv2.minMaxLoc(cv2.matchTemplate(cv2.resize(portrait, (w, w), interpolation=cv2.INTER_AREA),
                                                crop, cv2.TM_CCOEFF_NORMED))[1] for w in range(50, 121, 5))
        out.append(max(scores, key=scores.get))
    return out


def templates(icons, agents, sizes=SIZES):
    """Cœur 11x11 de l'icône de minimap de chaque agent présent, à chaque taille."""
    out = {}
    for agent in set(agents):
        mini = icons[agent][1]
        out[agent] = [cv2.resize(mini, (s, s), interpolation=cv2.INTER_AREA)[s // 2 - 5:s // 2 + 6, s // 2 - 5:s // 2 + 6]
                      for s in sizes]
    return out


def icon_sizes(frame, icons, agents, keep=2):
    """Les keep tailles d'icône qui collent le mieux à cette diffusion (le zoom de la minimap ne change pas pendant
    une VOD) : sur Corrode, 2 tailles au lieu de 5 = recherche 2,4 fois plus rapide pour 1,7 % de détections en moins."""
    roi = frame[minimap.MINIMAP[1]:minimap.MINIMAP[3], minimap.MINIMAP[0]:minimap.MINIMAP[2]]
    score = {s: sum(cv2.minMaxLoc(cv2.matchTemplate(roi, t[0], cv2.TM_CCOEFF_NORMED))[1]
                    for t in templates(icons, agents, (s,)).values()) for s in SIZES}
    return tuple(sorted(sorted(score, key=score.get)[-keep:]))


def candidates(frame, tpls, agents, alive, k=3):
    """{joueur vivant: [(x, y, score), ...]} : les k meilleurs pics de l'icône de son agent dans la minimap (pixels de
    la frame, score >= WEAK_SCORE). Même agent dans les deux équipes : la couleur du liseré départage."""
    x0, y0, x1, y1 = minimap.MINIMAP
    roi = frame[y0:y1, x0:x1]
    hsv2 = cv2.cvtColor(cv2.resize(roi, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGR2HSV)
    left_teal = hud.left_is_teal(frame)  # vert = équipe de gauche en 1re mi-temps, de droite en 2e
    out = {}
    for agent, tps in tpls.items():
        players = [p for p in range(10) if agents[p] == agent and alive[p]]
        if not players:
            continue
        best = np.max([cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED) for t in tps], axis=0)
        peaks = []
        for _ in range(k * len(players)):
            _, score, _, (px, py) = cv2.minMaxLoc(best)
            if score < WEAK_SCORE:
                break
            peaks.append((px + 5, py + 5, round(float(score), 3)))  # +5 : centre du gabarit 11x11
            cv2.circle(best, (px, py), 9, -1.0, -1)  # efface le pic pour trouver le suivant
        for p in players:
            out[p] = []
        for px, py, score in peaks:
            owners = players
            if len(players) > 1 and (team := minimap.ring_team(hsv2, px * 2, py * 2, 12)):
                owners = [q for q in players if (q < 5) == ((team == "teal") == left_teal)] or players
            for p in owners:
                if len(out[p]) < k:
                    out[p].append((x0 + px, y0 + py, score))
    return {p: c for p, c in out.items() if c}


MIRROR_PENALTY = 0.15


def share_mirrors(timeline, agents, alive_at):
    """Même agent dans les deux équipes : la couleur du liseré se lit parfois de travers (icône à moitié cachée).
    Chaque joueur reçoit aussi les icônes attribuées à son homologue, pénalisées : c'est alors la continuité de sa
    trajectoire qui tranche, au lieu d'un échange d'identités. alive_at(t) -> 10 booléens."""
    pairs = [(p, q) for p in range(5) for q in range(5, 10) if agents[p] == agents[q]]
    if not pairs:
        return timeline
    out = []
    for t, cands in timeline:
        cands, alive = dict(cands), alive_at(t)
        for p, q in pairs:
            mine = {p: list(cands.get(p, [])), q: list(cands.get(q, []))}
            for me, other in ((p, q), (q, p)):
                extra = [(x, y, round(s - MIRROR_PENALTY, 3)) for x, y, s in mine[other]
                         if all((x - a) ** 2 + (y - b) ** 2 > 36 for a, b, _ in mine[me])]
                if alive[me] and extra:
                    cands[me] = mine[me] + extra
        out.append((t, cands))
    return out


def reach(dt):
    """Distance max (px 1080p) parcourue en dt s, marge du bruit de détection comprise."""
    return MAX_JUMP + 30 * max(dt - 0.5, 0)


def track(timeline):
    """[(t, {joueur: candidats})] trié par t -> [(t, {joueur: (x, y, score)})].
    Joueur vu il y a moins de MEMORY s : candidat à portée de sa dernière position (même faible), ou loin mais très
    sûr (RELOCATE) ; les candidats proches passent en priorité. Sinon : pic fort seulement. Une icône = un joueur."""
    last, out = {}, []
    for t, cands in timeline:
        options = []
        for p, peaks in cands.items():
            ref = last.get(p) if p in last and t - last[p][0] <= MEMORY else None
            for c in peaks:
                if ref is None:
                    if c[2] >= MIN_SCORE:
                        options.append((c[2], p, c))
                    continue
                d = ((c[0] - ref[1][0]) ** 2 + (c[1] - ref[1][1]) ** 2) ** 0.5
                if d <= reach(t - ref[0]):
                    options.append((c[2] - d / 200, p, c))  # continuité : évite que deux joueurs échangent leur icône
                elif c[2] >= RELOCATE:
                    options.append((c[2] - 0.3, p, c))
        # Attribution gloutonne, meilleurs scores d'abord : un joueur qui perd une icône (même agent en face,
        # icônes superposées) se rabat sur son candidat suivant
        kept = {}
        for _, p, c in sorted(options, key=lambda o: -o[0]):
            if p not in kept and all((c[0] - q[0]) ** 2 + (c[1] - q[1]) ** 2 > 36 for q in kept.values()):
                kept[p] = c
        for p, c in kept.items():
            last[p] = (t, (c[0], c[1]))
        out.append((t, kept))
    return out


def stabilize(tracked, gap=2.0):
    """Trajectoires propres pour l'affichage : coupe chaque trajectoire là où le joueur saute plus loin qu'il ne
    peut courir, supprime les apparitions isolées (une seule image), comble les trous de moins de gap s par
    interpolation, puis lisse le tremblement de la détection (moyenne 1-2-1)."""
    times = [t for t, _ in tracked]
    index = {t: i for i, t in enumerate(times)}
    series = {}
    for t, kept in tracked:
        for p, (x, y, s) in kept.items():
            series.setdefault(p, []).append((t, x, y, s))
    out = {t: {} for t in times}

    def ok(a, b):  # b atteignable depuis a
        dt = b[0] - a[0]
        return dt <= gap and ((b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2) ** 0.5 <= reach(dt)

    for p, raw in series.items():
        pts = []  # pic isolé : impossible depuis le point d'avant et vers celui d'après, qui eux se tiennent
        for i, b in enumerate(raw):
            nxt = raw[i + 1] if i + 1 < len(raw) else None
            if pts and nxt and not ok(pts[-1], b) and not ok(b, nxt) and ok(pts[-1], nxt):
                continue
            pts.append(b)
        runs, cur = [], [pts[0]]
        for a, b in zip(pts, pts[1:]):
            if not ok(a, b):
                runs.append(cur)
                cur = []
            cur.append(b)
        runs.append(cur)
        for run in runs:
            if len(run) < 2:
                continue  # vue une seule fois : bruit
            full = []
            for a, b in zip(run, run[1:]):
                full.append(a)
                for t in times[index[a[0]] + 1:index[b[0]]]:  # échantillons manquants entre a et b
                    f = (t - a[0]) / (b[0] - a[0])
                    full.append((t, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, min(a[3], b[3])))
            full.append(run[-1])
            for i, (t, x, y, s) in enumerate(full):
                if 0 < i < len(full) - 1:
                    x = (full[i - 1][1] + 2 * x + full[i + 1][1]) / 4
                    y = (full[i - 1][2] + 2 * y + full[i + 1][2]) / 4
                out[t][p] = (round(x, 1), round(y, 1), s)
    return [(t, out[t]) for t in times]


def locate(frame, tpls, agents, alive):
    """Image isolée, sans suivi : {joueur: (x, y, score)} pour les pics forts seulement."""
    return track([(0, candidates(frame, tpls, agents, alive))])[0][1]


if __name__ == "__main__":
    args = sys.argv[1:]
    out_dir = args[args.index("--out") + 1]
    frames = [a for a in args[1:] if a not in ("--out", out_dir)]
    os.makedirs(out_dir, exist_ok=True)
    icons = load_icons(args[0])
    for path in frames:
        frame = cv2.imread(path)
        agents = panel_agents(frame, icons)
        print(os.path.basename(path), agents)
        view = cv2.resize(frame[45:465, 60:440], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        for p, (fx, fy, score) in locate(frame, templates(icons, agents), agents, [True] * 10).items():
            color = (255, 255, 0) if p < 5 else (80, 80, 255)
            cv2.putText(view, f"{agents[p]} {score:.2f}", (int((fx - 60) * 3) - 30, int((fy - 45) * 3) - 26),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
            cv2.circle(view, (int((fx - 60) * 3), int((fy - 45) * 3)), 24, color, 2)
        cv2.imwrite(os.path.join(out_dir, os.path.basename(path)), view)
