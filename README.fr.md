# Retake

App de bureau de review de match Valorant : on glisse une VOD (ou un lien YouTube / Twitch), elle produit un 2D replay synchronisé avec la vidéo.

Fonctionnement illustré étape par étape et architecture (schémas, modules, données, API locale) : voir le [README en anglais](README.md#how-it-works).

**Lancer :** double-clic sur `Retake.app` (à glisser dans le Dock pour l'avoir sous la main).

**Installation (une fois) :**

```bash
brew install ffmpeg node
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sh make_app.sh
```

**Windows :** installateur `Retake-Setup-<version>.exe` dans les Releases GitHub, construit par GitHub Actions (`.github/workflows/windows.yml` : PyInstaller, ffmpeg LGPL et Deno embarqués, Inno Setup). Sous Windows, l'OCR est RapidOCR (Vision n'existe que sur Mac) et les analyses vont dans `%LOCALAPPDATA%\Retake`. Publier une version : pousser un tag `v0.1.0`.

L'app exécute le code de ce dossier : après avoir déplacé le dossier, relancer `sh make_app.sh`.

**Durée :** environ 5 min pour une map de 42 min sur Mac M4 (une seule lecture de la vidéo, décodage et calcul en parallèle), plus le téléchargement pour un lien. Relancer une analyse déjà lue : moins d'une minute.

**BO3 / BO5 :** une VOD qui contient plusieurs maps donne un seul ticket. Un repérage rapide (une image toutes les 20 s) trouve chaque map (nom affiché « CURRENT: … » qui change, ou n° de round qui retombe), puis chaque map est analysée avec ses propres agents et a son replay, ses annotations et son score ; le ticket affiche le score de la série.

**Infos du match :** tirées du titre de la vidéo (« NRG vs. FNC — VALORANT Champions Paris — Grand Finals — Map 01 »), équipes remises dans l'ordre gauche/droite lu à l'écran. Pseudos et sigles (KC, TL…) sont lus sur 9 images par map et votés ; dans un BO3/BO5, le côté de chaque équipe est décidé sur toute la série, grâce aux rosters qui changent de côté d'une map à l'autre.

**Qui est où :** l'agent de chaque joueur est reconnu sur son portrait (panneaux latéraux), puis son icône est retrouvée dans la minimap. Une icône peu reconnaissable (masquée, sombre) n'est retenue que près de la dernière position connue du joueur (suivi image par image), et un déplacement brusque n'est accepté que sur une icône très nette (téléportations d'Omen, Yoru…). Les trajectoires sont ensuite nettoyées (apparitions isolées supprimées, trous de moins de 2 s comblés, tremblement lissé). Le plan 2D affiche portrait + pseudo, déplacements en courbe continue, apparitions en fondu, traînée des 3 dernières secondes.

**Annotations :** crayon, flèche, texte sur le plan, rattachés au round (`analyses/<id>/annotations.json`).

**Dossiers :** rangement des analyses dans la bibliothèque (`dossiers.json`). Supprimer un dossier ne supprime pas ses analyses.

**Limites actuelles :** habillage de diffusion VCT 2025-2026 (Champions Paris, EMEA Kickoff 2026 et un BO5 complet EMEA Barcelona testés). Joueurs placés environ 88 % du temps : les icônes empilées ou peu contrastées (Astra, 50 % sur Corrode) échappent souvent à la détection.

| Dossier | Contenu |
|---|---|
| `vods/` | vidéos téléchargées ou liens vers les fichiers glissés |
| `analyses/<id>/` | `meta.json` (le ticket), `maps/<n°>/` par map (`data.json`, `map.png`, `agents/`, `annotations.json`), caches `maps.json` (repérage) et `lecture.json` (lecture vidéo) : les supprimer force une relecture. Analyses d'avant le découpage : replay directement dans le dossier |
| `cache/` | maps et agents (valorant-api) |
| `spike/` | lecture du HUD, reconnaissance des agents, minimap, calage du plan (+ `RESULTATS.md` du test de faisabilité) |

Journal de l'app : `~/Library/Logs/Retake.log`. Tests : `.venv/bin/python -I app.py --selftest`. `VALORANT_OCR=rapid` force RapidOCR sur Mac (comparaison avec Vision).

Licence : [MIT](LICENSE).
