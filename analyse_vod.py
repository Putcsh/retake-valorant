"""Analyse une VOD de diffusion VCT (habillage Champions 2025, une map par VOD) et écrit data.json + map.png
pour le lecteur.

Usage: python analyse_vod.py <vod.mp4> --out <dossier> [--teams NRG FNC] [--fps 2]
       python analyse_vod.py --selftest
"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict, deque
from multiprocessing import Pool

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "spike"))
import agents as who  # noqa: E402
import hud  # noqa: E402
import minimap  # noqa: E402
import plan2d  # noqa: E402

W, H = 1920, 1080
CACHE = os.path.join(os.environ.get("VALORANT_DATA", HERE), "cache")  # .exe : dossier de données de l'app
# Windows : sans ce drapeau, chaque appel à ffmpeg ou curl ouvre une fenêtre de console
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}
HWACCEL = "videotoolbox" if sys.platform == "darwin" else "auto"  # décodage vidéo par la carte graphique
CHAIN_GAP = 6  # s max entre deux morts d'une même séquence
CHAIN_MIN = 3  # morts min pour une "grosse séquence"
DEAD = 2  # barre de vie à 2 % ou moins : joueur mort

# Pseudos (gauche : à partir de 86, sans le bord du portrait) et sigles d'équipe, lus sur PANEL_READS images par map
NAME_ZONES = [(86, 560 + 106 * i, 240, 584 + 106 * i) for i in range(5)] + \
             [(1690, 560 + 106 * i, 1838, 584 + 106 * i) for i in range(5)]  # avant 1690 : badge de bouclier
TEAM_ZONES = [(700, 8, 870, 48), (1050, 8, 1220, 48)]  # sigle + score : seul, un sigle de 2 lettres est illisible
PANEL_READS = 9  # images lues par map pour voter pseudos et sigles


def frames(path, fps):
    # scale : toutes les zones du HUD sont calées en 1080p, on ramène les VOD 720p/1440p à cette taille
    cmd = ["ffmpeg", "-loglevel", "error", "-hwaccel", HWACCEL, "-i", path,
           "-vf", f"fps={fps},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, **NO_WINDOW)
    i = 0
    while len(buf := proc.stdout.read(W * H * 3)) == W * H * 3:
        yield i / fps, np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        i += 1


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, **NO_WINDOW).stdout.strip()
    return float(out or 0)


def grab(path, t):
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(t), "-i", path, "-frames:v", "1",
                          "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         capture_output=True, **NO_WINDOW).stdout
    if len(out) != H * W * 3:  # instant après la fin de la vidéo, image illisible : image noire (= pas de jeu)
        return np.zeros((H, W, 3), np.uint8)
    return np.frombuffer(out, np.uint8).reshape(H, W, 3)


def fetch(url, dst):
    subprocess.run(["curl", "-sfL", "-o", dst, url], check=True, **NO_WINDOW)  # curl : certificats système (le Python de python.org n'en a pas)


def maps_data(refresh=False):
    path = os.path.join(CACHE, "maps.json")
    if refresh or not os.path.exists(path):
        os.makedirs(CACHE, exist_ok=True)
        fetch("https://valorant-api.com/v1/maps", path)
    return json.load(open(path))["data"]


def detect_map(vod, times):
    """Nom de la map lu sur plusieurs images, recalé sur la liste officielle."""
    texts = [hud.read_map(grab(vod, t)) for t in times]
    for refresh in (False, True):  # 2e passage : cache périmé (nouvelle map)
        maps = maps_data(refresh)
        names = [m["displayName"] for m in maps]
        votes = Counter(m[0] for txt in texts if (m := difflib.get_close_matches(txt, names, n=1, cutoff=0.6)))
        if votes:
            return next(m for m in maps if m["displayName"] == votes.most_common(1)[0][0])
    raise RuntimeError(f"Map name unreadable (read: {', '.join(sorted(set(texts)))}).")


def map_image(info):
    png = os.path.join(CACHE, f"{info['displayName']}.png")
    if not os.path.exists(png):
        fetch(info["displayIcon"], png)
    return cv2.imread(png, cv2.IMREAD_UNCHANGED)


# Seules zones de l'image lues par l'analyse (y0, y1, x0, x1) : bandeau du score, minimap, panneaux des joueurs.
# Les envoyer seules aux processus déplace 1,8 Mo par image au lieu de 6,2.
REGIONS = [(0, 70, 0, 1210), (45, 465, 60, 440), (540, 1080, 0, 330), (540, 1080, 1590, 1900)]


def cut(frame):
    return [frame[y0:y1, x0:x1].copy() for y0, y1, x0, x1 in REGIONS]


def paste(parts):
    """Image 1080p reconstituée (noire hors des zones utiles) : le reste du code garde ses coordonnées absolues."""
    frame = np.zeros((H, W, 3), np.uint8)
    for (y0, y1, x0, x1), part in zip(REGIONS, parts):
        frame[y0:y1, x0:x1] = part
    return frame


_LOCATE = {}


def _init_locate(icons_dir, maps):
    """maps : [(début, fin, agents, tailles d'icône)] : chaque map a ses propres agents."""
    icons = who.load_icons(icons_dir)
    _LOCATE["maps"] = [(start, end, agents, who.templates(icons, agents, sizes)) for start, end, agents, sizes in maps]


def sample(item):
    """Une image -> map de la VOD, n° de round, score, timer, PV des 10 joueurs, et candidats de position de chaque
    joueur vivant ([[joueur, [[x, y, score], ...]], ...] en pixels de l'image)."""
    t, parts = item
    frame = paste(parts)
    n = hud.read_round(frame)
    k = next((i for i, (start, end, _, _) in enumerate(_LOCATE["maps"]) if start <= t < end), None)
    if n is None or k is None:
        return {"t": t}  # pas de HUD de jeu à l'écran (public, pause, replay plein écran, entre deux maps)
    _, _, agents, tpls = _LOCATE["maps"][k]
    hp = hud.health(frame)
    cands = who.candidates(frame, tpls, agents, [h > DEAD for h in hp])
    return {"t": t, "map": k, "round": n, "score": hud.read_score(frame), "timer": hud.read_timer(frame), "hp": hp,
            "cands": [[p, c] for p, c in cands.items()]}


PROBE_STEP = 20  # s entre deux images du repérage des maps


def probe(item):
    """Repérage : une image -> n° de round, nom de map affiché, timer, PV (rien si hors jeu)."""
    vod, t = item
    frame = grab(vod, t)
    n = hud.read_round(frame)
    if n is None:
        return {"t": t}
    return {"t": t, "round": n, "name": hud.read_map(frame), "timer": hud.read_timer(frame), "hp": hud.health(frame)}


def split_maps(points, names):
    """Points de jeu du repérage (triés par t) -> une liste de points par map jouée. Nouvelle map quand le nom de map
    affiché change, ou quand le n° de round retombe (ex. 18 -> 2), à chaque fois confirmé par le point suivant."""
    for p in points:
        m = difflib.get_close_matches(p.get("name") or "", names, n=1, cutoff=0.6)
        p["map"] = m[0] if m else None
    segs = []
    for i, p in enumerate(points):
        nxt = points[i + 1] if i + 1 < len(points) else None
        if segs:
            cur = segs[-1]
            usual = Counter(q["map"] for q in cur if q["map"]).most_common(1)
            renamed = p["map"] and usual and p["map"] != usual[0][0] and nxt is not None and nxt["map"] == p["map"]
            reset = p["round"] <= cur[-1]["round"] - 3 and nxt is not None and nxt["round"] <= cur[-1]["round"] - 3
            if not (renamed or reset):
                cur.append(p)
                continue
        segs.append([p])
    return [s for s in segs if len(s) >= 3]  # moins d'une minute de jeu : lecture parasite


def find_maps(vod, progress):
    """Maps jouées dans la VOD (BO1, BO3, BO5) : [{start, end, ref}]. Les bornes tombent au milieu des pauses entre
    deux maps ; ref = un instant de début de round avec les 10 joueurs en vie, pour reconnaître les agents."""
    end = duration(vod)
    progress(0, "Finding the maps")
    with Pool(8) as pool:
        points = pool.map(probe, [(vod, float(t)) for t in np.arange(0, end, PROBE_STEP)])
    segs = split_maps([p for p in points if p.get("round")], [m["displayName"] for m in maps_data()])
    if not segs:
        raise RuntimeError("No round found. The tool is built for the VCT 2025-2026 broadcast overlay.")
    out = []
    for k, seg in enumerate(segs):
        ref = next((p["t"] for p in seg if (p["timer"] or 0) > 45 and min(p["hp"]) > 5), None)
        out.append({
            "start": 0.0 if k == 0 else (segs[k - 1][-1]["t"] + seg[0]["t"]) / 2,
            "end": end if k == len(segs) - 1 else (seg[-1]["t"] + segs[k + 1][0]["t"]) / 2,
            "ref": ref if ref is not None else find_reference(vod, seg[0]["t"], seg[-1]["t"]),
        })
    return out


def read_video(vod, fps, func, progress, label, init=None, initargs=(), workers=8, ahead=64):
    """Lecture de la vidéo (fps images/s) analysée en parallèle. Le décodage continue pendant que les processus
    calculent, avec au plus `ahead` images en attente pour ne pas remplir la mémoire."""
    total = max(duration(vod) * fps, 1)
    out, pending = [], deque()
    with Pool(workers, initializer=init, initargs=initargs) as pool:
        for i, (t, frame) in enumerate(frames(vod, fps)):
            pending.append(pool.apply_async(func, ((t, cut(frame)),)))
            if len(pending) >= ahead:
                out.append(pending.popleft().get())
            if i % 64 == 0:
                progress(i / total, label)
        out += [r.get() for r in pending]
    return out


def find_reference(vod, start, end, step=5):
    """Instant de jeu avec les 10 joueurs en vie et le chrono de début de round, entre start et end : sert à
    reconnaître les agents, la taille des icônes et le calage de la minimap. À défaut, start."""
    for t in np.arange(start, end, step):
        frame = grab(vod, t)
        if hud.read_round(frame) and (hud.read_timer(frame) or 0) > 45 and min(hud.health(frame)) > 5:
            return float(t)
    return float(start)


def cached(path, compute):
    if os.path.exists(path):
        return json.load(open(path))
    data = compute()
    with open(path, "w") as f:
        json.dump(data, f)
    return data


def agent_icons():
    """Dossier des icônes valorant-api de chaque agent (portrait + minimap), téléchargées une fois."""
    folder, path = os.path.join(CACHE, "agents"), os.path.join(CACHE, "agents.json")
    if not os.path.exists(path) or time.time() - os.path.getmtime(path) > 7 * 86400:  # nouveaux agents
        os.makedirs(CACHE, exist_ok=True)
        fetch("https://valorant-api.com/v1/agents?isPlayableCharacter=true", path)
    os.makedirs(folder, exist_ok=True)
    for a in json.load(open(path))["data"]:
        name = a["displayName"].replace("/", "")  # KAY/O
        for key, suffix in (("displayIcon", ""), ("minimapPortrait", "_mini")):
            dst = os.path.join(folder, f"{name}{suffix}.png")
            if a.get(key) and not os.path.exists(dst):
                fetch(a[key], dst)
    return folder


def segment_rounds(samples):
    """Regroupe les échantillons par n° de round lu dans le HUD, puis en déduit le score et le vainqueur."""
    rounds, cur = [], None
    # n° de round incompatible avec le score lu sur la même image (ex. « 8 » lu à la place de « 6 » à 2-3) : écarté
    read = [s for s in samples if s.get("round") and (not s.get("score") or s["round"] - sum(s["score"]) in (0, 1))]
    for i, s in enumerate(read):
        n = s["round"]
        if cur is None or n != cur["n"]:
            if any(x["round"] != n for x in read[i + 1:i + 3]):
                continue  # lecture isolée : erreur d'OCR
            if cur and n < cur["n"]:
                # Retour en arrière durable alors qu'on n'a vu qu'une minute de jeu : ces premières images
                # appartenaient à la map précédente (frontière entre deux maps posée un peu tôt). Sinon : erreur d'OCR.
                if sum(len(r["samples"]) for r in rounds) >= 120 or any(x["round"] != n for x in read[i + 1:i + 6]):
                    continue
                rounds = []
            cur = {"n": n, "samples": []}
            rounds.append(cur)
        cur["samples"].append(s)

    # Le score affiché totalise n-1 points pendant le round n, puis n une fois le round gagné.
    # On vote par total : une lecture fausse isolée ne l'emporte pas sur des dizaines de bonnes.
    votes = defaultdict(Counter)
    for s in (s for r in rounds for s in r["samples"]):
        if s.get("score"):
            votes[sum(s["score"])][tuple(s["score"])] += 1
    score_at = {total: list(c.most_common(1)[0][0]) for total, c in votes.items()}

    for r in rounds:
        ss = r.pop("samples")
        before, after = score_at.get(r["n"] - 1), score_at.get(r["n"])
        r["score"] = before
        ok = before and after and all(a >= b for a, b in zip(after, before))
        r["winner"] = (0 if after[0] > before[0] else 1) if ok else None
        # le timer de jeu part de 1:40, celui de l'achat ne dépasse pas 0:45
        live = next((k for k, s in enumerate(ss) if (s["timer"] or 0) > 45), None)
        over = round_over(ss, r["n"])  # après : écran de fin de round et replays, les panneaux y sont grisés
        r["start"], r["end"] = ss[0]["t"], ss[over - 1]["t"]
        r["live"] = ss[live]["t"] if live is not None and live < over else None
        r["live_samples"] = ss[live:over] if r["live"] is not None else []
    final = score_at.get(rounds[-1]["n"]) if rounds else None
    return rounds, final


def round_over(ss, n):
    """Indice du 1er échantillon où le score affiché compte déjà le point du round n (confirmé sur 3 lectures)."""
    scored = [k for k, s in enumerate(ss) if s.get("score")]
    for i, k in enumerate(scored):
        nxt = scored[i:i + 3]
        if len(nxt) == 3 and all(sum(ss[j]["score"]) >= n for j in nxt):
            return max(k, 1)
    return len(ss)


def find_deaths(live):
    """Mort : 0 PV sur 3 échantillons de suite, puis la plupart du temps jusqu'à la fin du round. Le panneau d'un mort
    n'est pas toujours vide, et celui d'un vivant peut être masqué quelques secondes par la réalisation."""
    live = [s for s in live if max(s["hp"]) > 5]  # images sans panneaux (tout à 0)
    alive, out = [True] * 10, []
    for i, s in enumerate(live):
        # Fin de round « clutch » : la diffusion ne garde que les panneaux des survivants, remontés en haut, et les
        # cases ne correspondent plus aux joueurs. Un mort qui « revit » 3 images de suite le signale : on s'arrête.
        # ponytail: une vraie résurrection (ulti de Sage) arrête aussi le comptage du round
        if any(not alive[p] and all(x["hp"][p] > DEAD for x in live[i:i + 3]) for p in range(10)):
            break
        for p in range(10):
            if alive[p] and all(x["hp"][p] <= DEAD for x in live[i:i + 3]):
                later = [x["hp"][p] <= DEAD for x in live[i:]]
                if sum(later) >= len(later) / 2:
                    alive[p] = False
                    out.append({"t": s["t"], "p": p})
    return out


def find_sequences(deaths):
    """Enchaînements d'au moins CHAIN_MIN morts espacées de moins de CHAIN_GAP s."""
    chains, cur = [], []
    for d in deaths:
        if cur and d["t"] - cur[-1]["t"] > CHAIN_GAP:
            chains.append(cur)
            cur = []
        cur.append(d)
    chains.append(cur)
    return [{"start": c[0]["t"], "end": c[-1]["t"], "count": len(c)} for c in chains if len(c) >= CHAIN_MIN]


def read_panels(item):
    """Une image -> pseudos des 10 joueurs et sigles d'équipe lus près du score. Pseudos lus sans binarisation :
    binarisée, une image de texte court est parfois lue à l'envers (« dos9 » -> « 6sop »)."""
    vod, t = item
    f = grab(vod, t)
    names = [re.sub(r"^\W+|\W+$", "", hud.ocr(f[y0:y1, x0:x1], binarize=False)) for x0, y0, x1, y1 in NAME_ZONES]
    tags = [[w for fast in (False, True) for w in re.findall(r"[A-Z]{2,}", hud.ocr(f[y0:y1, x0:x1], fast=fast).upper())]
            for x0, y0, x1, y1 in TEAM_ZONES]
    return names, tags


def panels(vod, maps, samples):
    """Par map : (pseudos, sigles lus à gauche et à droite), votés sur PANEL_READS images de jeu."""
    items = []
    for k in range(len(maps)):
        ts = [s["t"] for s in samples if s.get("map") == k and max(s.get("hp") or [0]) > 5]
        items += [(k, ts[i * (len(ts) - 1) // (PANEL_READS - 1)]) for i in range(PANEL_READS) if ts]
    with Pool(8) as pool:
        reads = pool.map(read_panels, [(vod, t) for _, t in items])
    out = []
    for k in range(len(maps)):
        mine = [r for (j, _), r in zip(items, reads) if j == k]
        names = [Counter(n[p] for n, _ in mine if n[p]).most_common(1) for p in range(10)]
        out.append(([c[0][0] if c else "?" for c in names], [[w for _, tg in mine for w in tg[side]] for side in (0, 1)]))
    return out


def orient_teams(teams, reads):
    """Équipes [gauche, droite] de chaque map. Les sigles lus (KC, TL) disent qui est à gauche ; ils sont souvent
    illisibles, alors on cumule les indices de toute la série en sachant, par les pseudos, quelles maps ont le même
    roster à gauche que la 1re (les équipes changent de côté d'une map à l'autre)."""
    def score(tag, team):
        initials = "".join(w[0] for w in team.split()).upper()
        return max(difflib.SequenceMatcher(None, tag, x).ratio() for x in (team.upper(), initials))

    def evidence(tags):  # > 0 : teams[0] à gauche
        return sum(score(x, teams[0]) - score(x, teams[1]) for x in tags[0]) + \
               sum(score(x, teams[1]) - score(x, teams[0]) for x in tags[1])

    low = lambda names: ({n.lower() for n in names[:5]} - {"?"}, {n.lower() for n in names[5:]} - {"?"})  # noqa: E731
    left0, right0 = low(reads[0][0])
    same = []
    for names, _ in reads:
        left, right = low(names)
        kept, swapped = len(left & left0) + len(right & right0), len(left & right0) + len(right & left0)
        same.append(None if kept == swapped else kept > swapped)  # None : rosters illisibles, la map décide seule
    total = sum(evidence(tags) * (1 if s else -1) for (_, tags), s in zip(reads, same) if s is not None)
    first = list(teams) if total >= 0 else teams[::-1]
    return [(first if s else first[::-1]) if s is not None else
            (list(teams) if evidence(tags) >= 0 else teams[::-1]) for (_, tags), s in zip(reads, same)]


def run(vod, out_dir, teams=None, fps=2, progress=lambda fraction, label: None):
    """Analyse complète d'une VOD, une ou plusieurs maps (BO3, BO5). Écrit le replay de chaque map dans
    out_dir/maps/<n°>/ (data.json, map.png, agents/) et renvoie un résumé par map + le score de la série.
    Repérage et lecture de la vidéo sont mis en cache : relancer une analyse ne relit pas la vidéo."""
    os.makedirs(out_dir, exist_ok=True)
    icons_dir = agent_icons()
    icons = who.load_icons(icons_dir)

    def plan():
        maps = find_maps(vod, progress)
        for k, m in enumerate(maps):
            progress(0, f"Recognising agents (map {k + 1}/{len(maps)})")
            ref = grab(vod, m["ref"])
            m["agents"] = who.panel_agents(ref, icons)
            m["sizes"] = list(who.icon_sizes(ref, icons, m["agents"]))
        return maps

    maps = cached(os.path.join(out_dir, "maps.json"), plan)
    # une seule lecture de la vidéo : chaque image est analysée avec les agents de sa map
    samples = cached(os.path.join(out_dir, "lecture.json"),
                     lambda: read_video(vod, fps, sample, progress, "Reading the video", init=_init_locate,
                                        initargs=(icons_dir, [(m["start"], m["end"], m["agents"], m["sizes"])
                                                              for m in maps])))
    progress(1, "Reading player names and teams")
    reads = panels(vod, maps, samples)
    # sans équipes dans le titre : sigles les plus lus de chaque côté
    sides = orient_teams(teams, reads) if teams else \
        [[Counter(t).most_common(1)[0][0] if t else "?" for t in tags] for _, tags in reads]
    summaries = []
    for k, m in enumerate(maps):
        progress(1, f"Building the replay (map {k + 1}/{len(maps)})")
        part = [s for s in samples if s.get("map") == k]
        summary = build_replay(vod, part, m, os.path.join(out_dir, "maps", str(k)), sides[k], reads[k][0], icons_dir)
        if summary:
            summaries.append({"index": k, **summary})
    if not summaries:
        raise RuntimeError("No round found. The tool is built for the VCT 2025-2026 broadcast overlay.")
    # équipes de la série : celles du titre, sinon celles lues sur la 1re map (le ticket garde ses propres équipes)
    series_teams = teams or summaries[0]["teams"]
    return {"maps": summaries, "series_teams": series_teams, "series": series_score(summaries, series_teams)}


def series_score(summaries, teams):
    """Maps gagnées par chaque équipe, dans l'ordre de `teams` (chaque map a son propre ordre gauche/droite)."""
    wins = Counter()
    for s in summaries:
        if s["final"] and s["final"][0] != s["final"][1]:
            wins[s["teams"][0 if s["final"][0] > s["final"][1] else 1]] += 1
    return [wins[teams[0]], wins[teams[1]]]


def build_replay(vod, samples, m, out_dir, teams, players, icons_dir):
    """Replay d'une map : rounds, morts, séquences, positions des joueurs. None si aucun round jouable.
    teams : [gauche, droite] ; players : les 10 pseudos."""
    rounds, final = segment_rounds(samples)
    live = [s for r in rounds for s in r["live_samples"]]
    if not live:
        return None
    os.makedirs(out_dir, exist_ok=True)
    ref, agents = grab(vod, m["ref"]), m["agents"]
    mapinfo = detect_map(vod, [live[k * (len(live) - 1) // 8]["t"] for k in range(9)])
    clean = map_image(mapinfo)
    size = clean.shape[0]
    _, calib = plan2d.calibrate(ref, clean)
    k = calib[3]  # orientation de la minimap dans la diffusion
    callouts = plan2d.callouts_px(mapinfo, size)

    live_by_t = {s["t"]: [h > DEAD for h in s["hp"]] for s in live}
    # suivi image par image : les pics faibles ne comptent que près de la dernière position du joueur
    timeline = sorted((s["t"], {p: [tuple(c) for c in cs] for p, cs in s["cands"]}) for s in live)
    timeline = who.share_mirrors(timeline, agents, lambda t: live_by_t[t])
    found = {t: [[p, x, y, s] for p, (x, y, s) in kept.items()] for t, kept in who.stabilize(who.track(timeline))}

    def project(fx, fy):
        ux, uy = plan2d.frame_to_clean(fx, fy, calib, size)
        if not (0 <= ux < size and 0 <= uy < size) or clean[int(uy), int(ux), 3] == 0:
            return None  # hors du sol de la map : fausse détection
        zone = min(range(len(callouts)), key=lambda i: (callouts[i][1] - ux) ** 2 + (callouts[i][2] - uy) ** 2)
        rx, ry = plan2d.to_rotated(ux, uy, k, size)  # coordonnées du plan tourné comme la diffusion
        return rx / size, ry / size, zone

    out_rounds, deaths, sequences, out_samples = [], [], [], []
    for r in rounds:
        if r["live"] is None:
            continue  # ex : écran de fin de map, round sans phase de jeu visible
        d = find_deaths(r["live_samples"])
        deaths += [{**x, "round": r["n"]} for x in d]
        sequences += [{**x, "round": r["n"]} for x in find_sequences(d)]
        for s in r["live_samples"]:
            pts = [[p, round(q[0], 4), round(q[1], 4), q[2]]
                   for p, fx, fy, _ in found.get(s["t"], []) if (q := project(fx, fy))]
            out_samples.append([s["t"], pts, s["hp"]])
        out_rounds.append({key: r[key] for key in ("n", "score", "start", "live", "end", "winner")})

    os.makedirs(os.path.join(out_dir, "agents"), exist_ok=True)
    for agent in set(agents):  # icônes affichées sur le plan 2D du lecteur
        shutil.copy(os.path.join(icons_dir, f"{agent}_mini.png"), os.path.join(out_dir, "agents", f"{agent}.png"))
    data = {
        "video": "/vods/" + os.path.basename(vod),
        # portion de la VOD propre à cette map (la frise du lecteur ne montre qu'elle)
        "range": [max(m["start"], out_rounds[0]["start"] - 10), min(m["end"], out_rounds[-1]["end"] + 10)],
        "map": mapinfo["displayName"],
        "teams": teams,
        "players": players,
        "agents": agents,
        "callouts": [[name, *(round(c / size, 4) for c in plan2d.to_rotated(x, y, k, size))] for name, x, y in callouts],
        "final": final,
        "rounds": out_rounds,
        "deaths": deaths,
        "sequences": sequences,
        "samples": out_samples,
    }
    cv2.imwrite(os.path.join(out_dir, "map.png"), plan2d.rotate(clean, k))
    with open(os.path.join(out_dir, "data.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False)
    return {"map": data["map"], "teams": teams, "final": final, "rounds": len(out_rounds),
            "deaths": len(deaths), "sequences": len(sequences)}


def selftest():
    # nom de la map : celui qui suit « CURRENT: », pas la map précédente affichée devant (BO3, BO5)
    assert hud.map_name("CURRENT: SUNSET NEXT: ASCENT") == "Sunset"
    assert hud.map_name("SUNSET 13 - 7 CURRENT: ASCENT NEXT") == "Ascent"
    assert hud.map_name("LOTUS ฿ 7-13 CURRENT:SUMMIT DEC") == "Summit"
    assert hud.map_name("Haven") == "Haven" and hud.map_name("") == ""
    assert hud.map_name("SUNSET 13-7 CURRENT:ASCENTNEXT LOTUS") == "Ascent"  # mots collés (RapidOCR)
    assert hud.map_name("CURRENTSUMMITDECIDER") == "Summit"
    # PV : seules les couleurs du HUD comptent, pas le décor orange ou rouge vu à travers les panneaux translucides
    img = np.full((H, W, 3), cv2.cvtColor(np.uint8([[[12, 130, 182]]]), cv2.COLOR_HSV2BGR)[0, 0], np.uint8)
    img[700:760, 1600:1840] = cv2.cvtColor(np.uint8([[[3, 230, 230]]]), cv2.COLOR_HSV2BGR)[0, 0]  # mur rouge
    img[801:807, 76:76 + 143] = cv2.cvtColor(np.uint8([[[83, 220, 250]]]), cv2.COLOR_HSV2BGR)[0, 0]  # 58 % teal
    img[589:595, 1597:1843] = cv2.cvtColor(np.uint8([[[176, 185, 250]]]), cv2.COLOR_HSV2BGR)[0, 0]  # 100 % rouge
    assert hud.health(img) == [0, 0, 57, 0, 0, 100, 0, 0, 0, 0], hud.health(img)
    hp_all, hp_dead0 = [100] * 10, [0] + [100] * 9

    def s(t, n, sc=None, timer=None, hp=hp_all):
        return {"t": t, "round": n, "score": sc, "timer": timer, "hp": hp, "found": []}

    samples = [s(0, 1, [0, 0], 30), s(1, 1, [0, 0], 100), s(2, 1, [0, 0], 99, hp_dead0), s(3, 1, None, 98, hp_dead0),
               s(4, 1, [0, 0], 97, hp_dead0), {"t": 5}, s(6, 7, [7, 7]), s(7, 2, [1, 0], 30), s(8, 2, [1, 0], 100),
               s(9, 2, [1, 0], 90), s(10, 2, [1, 1], 0), s(11, 2, [1, 1], 0), s(12, 2, [1, 1], 0)]
    rounds, final = segment_rounds(samples)
    assert [r["n"] for r in rounds] == [1, 2], "la lecture isolée « round 7 » doit être ignorée"
    assert rounds[0]["live"] == 1 and rounds[0]["score"] == [0, 0] and rounds[0]["winner"] == 0
    assert rounds[1]["score"] == [1, 0] and rounds[1]["winner"] == 1 and final == [1, 1]
    assert rounds[1]["end"] == 9 and len(rounds[1]["live_samples"]) == 2, "le round s'arrête quand le score prend le point"
    glitch = [s(0, 4, [2, 1], 100), s(1, 4, [2, 2], 99), s(2, 4, [2, 1], 98), s(3, 4, [2, 1], 97)]
    assert segment_rounds(glitch)[0][0]["end"] == 3, "un score lu une seule fois ne termine pas le round"
    misread = [s(-2, 6, [2, 3]), s(-1, 6, [2, 3]), s(0, 6, [2, 3]), s(1, 8, [2, 3]), s(2, 8, [2, 3]), s(3, 8, [2, 3]),
               s(4, 7, [3, 3]), s(5, 7, [3, 3]), s(6, 7, [3, 3]), s(7, 8, [3, 4]), s(8, 8, [3, 4]), s(9, 8, [3, 4])]
    assert [r["n"] for r in segment_rounds(misread)[0]] == [6, 7, 8], "« 8 » lu à 2-3 : erreur d'OCR, pas un round"
    blip = [s(0, 1), s(1, 2), s(2, 1), s(3, 1)]
    assert [r["n"] for r in segment_rounds(blip)[0]] == [1], "un n° de round lu une seule fois ne change rien"
    tail = [s(t, 5, [2, 2], 30) for t in range(10)] + [s(10 + t, 2, [0, 1], 100 - t) for t in range(20)]
    assert [r["n"] for r in segment_rounds(tail)[0]] == [2], "fin de la map précédente en tête : écartée"
    late = [s(t, 9, [4, 4], 100) for t in range(200)] + [s(200 + t, 2, [4, 4], 100) for t in range(10)]
    assert [r["n"] for r in segment_rounds(late)[0]] == [9], "« 2 » lu au milieu d'une map installée : erreur d'OCR"
    # Repérage des maps d'un BO3 : nom affiché qui change, ou n° de round qui retombe ; lecture isolée ignorée
    names = ["Corrode", "Lotus", "Abyss"]
    pts = ([{"t": t, "round": 1 + t // 100, "name": "Corrode"} for t in range(0, 2000, 20)]
           + [{"t": 2100, "round": 1, "name": "Ss"}]  # nom illisible, mais round 1 confirmé : début de la map 2
           + [{"t": t, "round": 1 + (t - 2200) // 100, "name": "Lotus"} for t in range(2200, 4000, 20)]
           + [{"t": t, "round": 1 + (t - 4100) // 100, "name": ""} for t in range(4100, 5500, 20)])  # nom masqué
    segs = split_maps(pts, names)
    assert [len(x) for x in segs] == [100, 91, 70], "3 maps : Corrode, Lotus, puis une map au nom illisible"
    assert [Counter(p["map"] for p in x).most_common(1)[0][0] for x in segs] == ["Corrode", "Lotus", None]
    one = [{"t": t, "round": 1 + t // 100, "name": "Haven"} for t in range(0, 2000, 20)]
    one[50] = {"t": 1000, "round": 2, "name": "Haven"}  # n° de round mal lu une fois : pas une nouvelle map
    assert len(split_maps(one, ["Haven"])) == 1
    maps = [{"teams": ["NRG", "FNC"], "final": [13, 3]}, {"teams": ["FNC", "NRG"], "final": [13, 9]},
            {"teams": ["NRG", "FNC"], "final": [13, 11]}]
    assert series_score(maps, ["FNC", "NRG"]) == [1, 2], "score de la série quel que soit le côté de chaque map"
    no_score = segment_rounds([s(0, 3, None, 100), s(1, 3, None, 99), s(2, 3, None, 98)])[0]
    assert no_score[0]["score"] is None and no_score[0]["winner"] is None, "score illisible : pas d'invention"
    assert find_deaths(rounds[0]["live_samples"]) == [{"t": 2, "p": 0}]
    blip_hp = [s(0, 1, None, 100, hp_dead0), s(1, 1, None, 99), s(2, 1, None, 98)]
    assert find_deaths(blip_hp) == [], "un seul échantillon à 0 PV n'est pas une mort"
    masked = [s(t, 1, None, 100, hp_dead0 if t < 3 else hp_all) for t in range(10)]
    assert find_deaths(masked) == [], "panneau masqué 3 s puis PV de retour : pas une mort"
    # clutch : p0 mort à t=1, puis les panneaux des survivants (p1, p8) remontent dans les cases 0 et 5
    clutch = [s(t, 1, hp=hp) for t, hp in [(0, [90, 37, 0, 0, 0, 0, 0, 0, 100, 0]), *[(t, [0, 37, 0, 0, 0, 0, 0, 0, 100, 0]) for t in (1, 2, 3, 4)],
                                           *[(t, [37, 0, 0, 0, 0, 100, 0, 0, 0, 0]) for t in (5, 6, 7, 8)]]]
    dead = {d["p"]: d["t"] for d in find_deaths(clutch)}
    assert dead.get(0) == 1 and 1 not in dead and 8 not in dead, dead  # les autres sont morts dès t=0
    d = [{"t": t, "p": 0} for t in (10, 13, 15, 40, 42)]
    assert find_sequences(d) == [{"start": 10, "end": 15, "count": 3}]
    # côtés des équipes : sigles lus (même mal) sur une map, appliqués aux autres maps grâce aux rosters
    kc, tl = ["N4RRATE", "SUYGETSU", "avez", "LewN", "dos9"], ["kamo", "purp0", "nAts", "Kicks", "trexx"]
    title = ["Karmine Corp", "Team Liquid"]
    reads = [(tl + kc, [[], []]), (kc + tl, [["KC"], ["KG", "TL"]]), (tl + kc, [["TL"], []]), (kc + tl, [[], []])]
    assert orient_teams(title, reads) == [title[::-1], title, title[::-1], title]
    assert orient_teams(["FNC", "NRG"], [(["?"] * 10, [["NRG"], ["FAC"]])]) == [["NRG", "FNC"]]
    assert orient_teams(["NRG", "FNC"], [(["?"] * 10, [[], []])]) == [["NRG", "FNC"]], "rien de lu : ordre du titre"
    img = np.random.default_rng(0).integers(0, 255, (H, W, 3), np.uint8)
    back = paste(cut(img))
    assert all((back[y0:y1, x0:x1] == img[y0:y1, x0:x1]).all() for y0, y1, x0, x1 in REGIONS), "zones utiles intactes"
    for zone in [*hud.ZONES.values(), minimap.MINIMAP]:  # tout ce que lit l'analyse est bien envoyé aux processus
        x0, y0, x1, y1 = zone
        assert any(ry0 <= y0 and y1 <= ry1 and rx0 <= x0 and x1 <= rx1 for ry0, ry1, rx0, rx1 in REGIONS), zone
    # Suivi : pic faible retenu seulement près de la dernière position ; pic fort toujours ; une icône = un joueur
    tl = [(0.0, {0: [(100, 100, 0.9)]}),
          (0.5, {0: [(300, 300, 0.6), (105, 102, 0.55)]}),  # faible loin (ignoré), faible près (retenu)
          (1.0, {0: [(300, 300, 0.6)]}),                    # faible loin seulement : joueur non placé
          (5.0, {0: [(110, 100, 0.55)]}),                   # dernière position trop ancienne : non placé
          (5.5, {0: [(200, 200, 0.8)], 1: [(202, 201, 0.9)]})]
    got = [kept for _, kept in who.track(tl)]
    assert got[0] == {0: (100, 100, 0.9)} and got[1] == {0: (105, 102, 0.55)}
    assert got[2] == {} and got[3] == {} and got[4] == {1: (202, 201, 0.9)}
    mirror = [(0.0, {0: [(10, 10, 0.9), (50, 50, 0.85)], 1: [(10, 10, 0.9), (50, 50, 0.85)]})]
    assert who.track(mirror)[0][1] == {0: (10, 10, 0.9), 1: (50, 50, 0.85)}, "même agent : chacun son icône"
    both = [(12, 10, 0.9), (50, 51, 0.92)]
    swap = [(0.0, {0: [(10, 10, 0.9)], 1: [(50, 50, 0.9)]}), (0.5, {0: both, 1: both})]
    assert who.track(swap)[1][1] == {0: (12, 10, 0.9), 1: (50, 51, 0.92)}, "pas d'échange d'icônes entre deux joueurs"
    far = [(0.0, {0: [(10, 10, 0.9)]}), (0.5, {0: [(200, 200, 0.7)]}), (1.0, {0: [(200, 200, 0.85)]})]
    assert [k for _, k in who.track(far)] == [{0: (10, 10, 0.9)}, {}, {0: (200, 200, 0.85)}], "saut : seulement si sûr"
    # Même agent en face, liseré mal lu : l'icône du joueur 0 attribuée au joueur 5 ; la continuité la lui rend
    ag = ["Viper"] + ["x"] * 4 + ["Viper"] + ["y"] * 4
    tl = [(0.0, {0: [(10, 10, 0.9)], 5: [(80, 80, 0.9)]}), (0.5, {5: [(11, 10, 0.9), (81, 80, 0.88)]})]
    tl = who.share_mirrors(tl, ag, lambda t: [True] * 10)
    assert who.track(tl)[1][1] == {0: (11, 10, 0.75), 5: (81, 80, 0.88)}, "pas d'échange entre deux joueurs du même agent"
    # Lissage : pic isolé supprimé, trou comblé, tremblement lissé
    tr = [(0.0, {0: (0, 0, 0.9)}), (0.5, {0: (4, 0, 0.9)}), (1.0, {}), (1.5, {0: (12, 0, 0.9)}),
          (2.0, {0: (300, 300, 0.9)}), (2.5, {0: (16, 0, 0.9)})]
    st = dict(who.stabilize(tr))
    assert st[1.0][0][:2] == (8.0, 0.0), "trou de 0,5 s comblé à mi-chemin"
    assert st[2.0][0][:2] == (14.0, 0.0), "saut isolé de 300 px remplacé par la trajectoire"
    lone = dict(who.stabilize([(0.0, {0: (0, 0, 0.9)}), (5.0, {0: (50, 50, 0.9)}), (5.5, {0: (52, 50, 0.9)})]))
    assert 0 not in lone[0.0] and 0 in lone[5.0], "apparition isolée (une seule image) supprimée"
    assert st[0.5][0][:2] == (4.0, 0.0) and st[2.5][0][:2] == (16, 0), "lissage sans déformer une course régulière"
    for k in range(4):  # aller-retour exact entre plan propre et plan tourné
        assert plan2d.from_rotated(*plan2d.to_rotated(100, 700, k, 1024), k, 1024) == (100, 700)
    img = np.zeros((1024, 1024), np.uint8)
    img[700, 100] = 255
    for k in range(4):  # to_rotated suit bien la rotation d'image d'OpenCV
        ys, xs = np.where(plan2d.rotate(img, k))
        assert (xs[0], ys[0]) == plan2d.to_rotated(100, 700, k, 1024), k
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("vod")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=float, default=2)
    ap.add_argument("--teams", nargs=2, help="équipes du titre, remises dans l'ordre gauche/droite de l'écran")
    args = ap.parse_args()
    print(run(args.vod, args.out, args.teams, args.fps,
              lambda f, label: print(f"{label} {f:.0%}", end="\r", flush=True)))


if __name__ == "__main__":
    selftest() if sys.argv[1:] == ["--selftest"] else main()
