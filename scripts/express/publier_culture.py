"""Dépose des vidéos « Flash Culture » dans le dépôt vidéos (dossier culture/) et met à jour
data/culture-latest.json (le plus récent en premier, 60 au maximum, dont la réserve) — lu par la Régie.

    VIDEOS_REPO_DIR=videos-repo python publier_culture.py <flash-culture.json> [<flash-culture.json> ...]
Statut de la fiche : « pret » (sans approbation) ou « a_approuver » (promotion, sujet sensible) ; la Régie programme les créneaux.
RESERVE=oui : fiches marquées « reserve » (vidéos permanentes, lançables n'importe quand, sans date d'actualité).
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
GARDER = 60


def deposer(meta_path: Path, dossier: Path, reserve: bool) -> dict:
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    video = meta_path.with_name("flash-culture.mp4")
    maintenant = datetime.now(timezone.utc)
    ident = f"{maintenant:%Y%m%d}-{meta['id']}" + (f"-{meta['langue']}" if meta.get("langue", "fr") != "fr" else "")
    poster = video.with_suffix(".jpg")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5", "-i", str(video), "-frames:v", "1",
                    "-vf", "scale=540:-1", "-q:v", "4", str(poster)], check=True)
    shutil.copy2(video, dossier / f"{ident}.mp4")
    shutil.copy2(poster, dossier / f"{ident}.jpg")
    base = f"{URL_PUBLIQUE}/culture/{ident}"
    return {"id": ident, "rubrique": meta["rubrique"], "titre": meta["titre"], "texte": meta["legende"],
            "source": meta["source"]["nom"], "url": meta["source"]["url"], "sensible": meta.get("sensible", False),
            "contenuIA": True, "statut": meta.get("statut", "a_valider"), "creneau": meta.get("creneau", ""), "reserve": reserve, "langue": meta.get("langue", "fr"),
            "voix": meta.get("voix", []), "duree": meta["duree_s"],
            "mp4Url": base + ".mp4", "poster": base + ".jpg",
            "publishedAt": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ")}


def main():
    depot = os.environ.get("VIDEOS_REPO_DIR")
    if not depot:
        sys.exit("VIDEOS_REPO_DIR manquant (copie locale de bastaps/algeria-tech-videos)")
    dossier = Path(depot) / "culture"
    dossier.mkdir(parents=True, exist_ok=True)
    reserve = os.environ.get("RESERVE", "") == "oui"
    try:
        liste = json.loads(MANIFESTE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        liste = []
    for chemin in sys.argv[1:]:
        entree = deposer(Path(chemin), dossier, reserve)
        liste = [entree] + [x for x in liste if x.get("id") != entree["id"]]
        print(f"[publier_culture] {entree['id']} -> {entree['mp4Url']}")
    liste = liste[:GARDER]
    gardes = {x["id"] for x in liste}
    for f in dossier.iterdir():
        if f.suffix in (".mp4", ".jpg") and f.stem not in gardes:
            f.unlink()
    MANIFESTE.parent.mkdir(parents=True, exist_ok=True)
    MANIFESTE.write_text(json.dumps(liste, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
