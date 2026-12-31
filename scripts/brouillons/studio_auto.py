"""Vidéos d'articles gratuites, sans Google Flow : le Studio vidéo (10 formats, scripts/brouillons/video_studio.py) fabrique la vidéo des articles récents
qui n'en ont pas. Google Flow reste prioritaire : on n'intervient qu'après un délai (6 h par défaut) pour lui laisser sa chance.
Aucune photo n'est utilisée comme décor (jamais de personnes réelles en fond) : les formats retenus sont ceux qui ne demandent que du texte et des chiffres.

    python scripts/brouillons/studio_auto.py [--max 3] [--delai-h 6] [--fenetre-h 72] [--id <article>] [--sans-ecrire]
Produit videos/articles/<id>.mp4 et renseigne `video:` + `mediaPriority: video` dans articles/<id>.md (sauf --sans-ecrire)."""
import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RACINE = Path(os.environ.get("RACINE_SITE") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(RACINE / "scripts" / "brouillons"))
sys.stdout.reconfigure(encoding="utf-8")
import video_studio as VS  # noqa: E402

LIMITE_OCTETS = 20_000_000


def lire(md_path: Path):
    md = md_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.match(r"---\n([\s\S]*?)\n---\n?([\s\S]*)$", md)
    if not m:
        return None
    entete, corps = m.group(1), m.group(2)

    def champ(k):
        r = re.search(rf"^{k}:[ \t]*(.*)$", entete, re.M)
        return r.group(1).strip().strip('"') if r else ""
    return entete, corps, champ


def candidats(delai_h: float, fenetre_h: float):
    maintenant = datetime.now(timezone.utc) + timedelta(hours=1)           # heure d'Alger (UTC+1), sans fuseau
    maintenant = maintenant.replace(tzinfo=None)
    sortie = []
    for f in (RACINE / "articles").glob("*.md"):
        r = lire(f)
        if not r:
            continue
        entete, corps, champ = r
        if champ("video") or not champ("titre") or len(corps) < 800:
            continue
        try:
            quand = datetime.strptime(f"{champ('date')} {champ('heure') or '00:00'}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        age = (maintenant - quand).total_seconds() / 3600
        if delai_h <= age <= fenetre_h:
            sortie.append((quand, f.stem))
    return [i for _, i in sorted(sortie, reverse=True)]


def produire_article(ident: str, ecrire: bool = True):
    md_path = RACINE / "articles" / f"{ident}.md"
    entete, corps, champ = lire(md_path)
    fiche = VS.fiche_depuis_texte(ident, champ("titre"), champ("categorie"), champ("extrait"), corps, champ("aretenir"), "")     # sans photo en décor
    fmt = VS.choisir_format(fiche)
    print(f"  {ident} : format {fmt}, palette {fiche.palette}")
    cible = VS.produire(fiche, fmt, RACINE / "videos" / "articles", nom_fichier=f"{ident}.mp4")
    if not cible or not Path(cible).exists() or Path(cible).stat().st_size > LIMITE_OCTETS:
        print(f"  {ident} : vidéo absente ou trop lourde, ignorée")
        return None
    if ecrire:
        web = f"/videos/articles/{ident}.mp4"
        if re.search(r"^video:.*$", entete, re.M):
            entete = re.sub(r"^video:.*$", lambda _m: f'video: "{web}"', entete, count=1, flags=re.M)
        else:
            entete += f'\nvideo: "{web}"'
        if re.search(r"^mediaPriority:.*$", entete, re.M):
            entete = re.sub(r"^mediaPriority:.*$", "mediaPriority: video", entete, count=1, flags=re.M)
        else:
            entete += "\nmediaPriority: video"
        md_path.write_text(f"---\n{entete}\n---\n\n{corps.lstrip()}", encoding="utf-8", newline="\n")
    return cible


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--max", type=int, default=3)
    p.add_argument("--delai-h", type=float, default=6)
    p.add_argument("--fenetre-h", type=float, default=72)
    p.add_argument("--id", default="")
    p.add_argument("--sans-ecrire", action="store_true")
    a = p.parse_args()
    ids = [a.id] if a.id else candidats(a.delai_h, a.fenetre_h)[:a.max]
    print(f"{len(ids)} article(s) à traiter : {ids}")
    faits = []
    for ident in ids:
        try:
            if produire_article(ident, not a.sans_ecrire):
                faits.append(ident)
        except Exception as ex:  # noqa: BLE001
            print(f"  {ident} : échec ({type(ex).__name__} {ex})")
    print("Vidéos Studio produites :", faits)
    Path("studio_faits.txt").write_text("\n".join(faits), encoding="utf-8")


if __name__ == "__main__":
    main()
