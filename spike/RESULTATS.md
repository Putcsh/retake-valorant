# Test de faisabilité, 2026-11-09

Extrait : NRG vs FNC, Champions Paris 2025, finale, map 1 (Corrode), 10:00 à 14:00 de la VOD officielle
`https://www.youtube.com/watch?v=WPm6FMkZ3Qo`, 1080p30, une image par seconde.

| Brique | Script | Résultat |
|---|---|---|
| Score, n° de round, nom de la map (OCR) | `hud.py` | Lus sur toutes les images de jeu, aucune fausse lecture |
| Timer (OCR) | `hud.py` | Lu sur ~70 % des images, jamais faux, le reste se déduit (il décroît d'1 s par seconde) |
| Détection "hors jeu" (public, pause, replay) | `hud.py` | Aucun faux positif sur 145 s de pause technique |
| Vie et morts des 10 joueurs (barres latérales) | `hud.py` `health()` | Barre proportionnelle aux PV. Mort de Kaajak détectée à la seconde près |
| Joueurs sur la minimap (cercles + couleur d'équipe) | `minimap.py` | 10/10 en phase d'achat, ~85 % en plein round, ~1 erreur d'équipe ou faux positif toutes les 3 images |
| Calage minimap → plan propre valorant-api | `plan2d.py` | Automatique (échelle 0,404, rotation 90°), positions cohérentes |
| Nom de zone par joueur (callouts) | `plan2d.py` | OK ("B Main", "Mid Bottom", "A Elbow"…) |

Limites relevées :
- Joueurs groupés, smokes rondes et lignes d'utilitaires faussent la détection simple. Il faut un détecteur entraîné (YOLO) + suivi d'une image à l'autre.
- Pendant la phase d'achat, la mise en page des panneaux change : les barres de vie n'y sont pas lisibles.
- Toutes les zones de lecture sont calées à la main pour l'habillage Champions 2025.

Relancer : `.venv/bin/python -I spike/plan2d.py <maps.json> <corrode.png> Corrode <frames...> --out <dossier>`
