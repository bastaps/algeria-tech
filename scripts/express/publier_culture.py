"""Dépose une vidéo « Flash Culture » dans le dépôt vidéos (dossier culture/) et met à jour
data/culture-latest.json (le plus récent en premier, 30 au maximum) — lu par la Régie.

    VIDEOS_REPO_DIR=videos-repo python publier_culture.py <flash-culture.json>
Chaque fiche est « a_valider » : rien n'est envoyé sur un réseau sans passer par la Régie.
"""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
MANIFESTE = RACINE / "data" / "culture-latest.json"
URL_PUBLIQUE = os.environ.get("VIDEOS_PUBLIC_URL", "https://bastaps.github.io/algeria-tech-videos").rstrip("/")
GARDER = 30


def main():
    depot = os.environ.get("VIDEOS_REPO_DIR")
    if not depot:
        sys.exit("VIDEOS_REPO_DIR manquant (copie locale de bastaps/algeria-tech-videos)")
    meta_path = Path(sys.argv[1])
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    video = meta_path.with_name("flash-culture.mp4")
    maintenant = datetime.now(timezone.utc)
    ident = f"{maintenant:%Y%m%d}-{meta['id']}"
    dossier = Path(depot) / "culture"
    dossier.mkdir(parents=True, exist_ok=True)
    poster = video.with_suffix(".jpg")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5", "-i", str(video), "-frames:v", "1",
                    "-vf", "scale=540:-1", "-q:v", "4", str(poster)], check=True)
    shutil.copy2(video, dossier / f"{ident}.mp4")
    shutil.copy2(poster, dossier / f"{ident}.jpg")
    base = f"{URL_PUBLIQUE}/culture/{ident}"
    entree = {"id": ident, "rubrique": meta["rubrique"], "titre": meta["titre"], "texte": meta["legende"],
              "source": meta["source"]["nom"], "url": meta["source"]["url"], "sensible": meta.get("sensible", False),
              "contenuIA": True, "statut": "a_valider", "duree": meta["duree_s"],
              "mp4Url": base + ".mp4", "poster": base + ".jpg",
              "publishedAt": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ")}
    try:
        liste = json.loads(MANIFESTE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        liste = []
    liste = ([entree] + [x for x in liste if x.get("id") != ident])[:GARDER]
    gardes = {x["id"] for x in liste}
    for f in dossier.iterdir():
        if f.suffix in (".mp4", ".jpg") and f.stem not in gardes:
            f.unlink()
    MANIFESTE.parent.mkdir(parents=True, exist_ok=True)
    MANIFESTE.write_text(json.dumps(liste, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[publier_culture] {ident} -> {entree['mp4Url']}")


if __name__ == "__main__":
    main()
