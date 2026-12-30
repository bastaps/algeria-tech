"""Veille de l'agenda culturel algérien (sources officielles uniquement) — rubrique « À ne pas manquer en Algérie ».

1. Opéra d'Alger Boualem-Bessaïh : page « Programmes » (operaalger.dz) = calendrier structuré (titre, date, heure, statut, prix).
2. APS (aps.dz, rubrique Culture et Arts) : titres qui évoquent un festival, un salon, une exposition, un spectacle, une dédicace… => « pistes à vérifier »
   (jamais transformées en vidéo sans vérification : la date exacte doit être lue sur la source).
Résultat : data/culture/agenda.json. Pour chaque événement de l'Opéra à venir dans 2 à 8 jours et pas encore annoncé, écrit data/culture/a_lancer.json
(url, nom, date de la fiche) ; le workflow lance alors le flash « À ne pas manquer » (fiche toujours « à approuver » dans la Régie).
Au plus 2 annonces d'événement par semaine glissante."""
import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

RACINE = Path(os.environ.get("RACINE_SITE", Path(__file__).resolve().parents[2]))
AGENDA = RACINE / "data" / "culture" / "agenda.json"
A_LANCER = RACINE / "data" / "culture" / "a_lancer.json"
UA = {"User-Agent": "Mozilla/5.0 (AlgerianMosaicVeille)"}
OPERA = "https://operaalger.dz/en/programs/"
APS = "https://www.aps.dz/fr/culture/arts"
MOTS = re.compile(r"festival|salon|exposition|spectacle|concert|dédicace|vente-dédicace|théâtre|biennale|journées? (?:culturelles?|du)|semaine culturelle|nouvel an amazigh|yennayer", re.I)
MAX_PAR_SEMAINE = 2

# Rendez-vous annuels connus (périodes indicatives, à CONFIRMER sur la source officielle de chaque édition)
RECURRENTS = [
    {"nom": "Yennayer (Nouvel An amazigh)", "periode": "12 janvier", "source": "HCA / APS : programme officiel annoncé quelques jours avant", "statut": "a_confirmer"},
    {"nom": "Festival national du théâtre professionnel (FNTP)", "periode": "fin décembre – début janvier, Alger", "source": "Radio Algérie / APS", "statut": "a_confirmer"},
    {"nom": "Festival culturel international de musique symphonique", "periode": "fin avril – début mai, Alger", "source": "APS", "statut": "a_confirmer"},
    {"nom": "Festival national de la musique andalouse « Sanâa »", "periode": "juillet, Alger", "source": "Radio Algérie / APS", "statut": "a_confirmer"},
    {"nom": "Salon international du livre d'Alger (SILA)", "periode": "fin octobre – début novembre, Pins maritimes", "source": "APS", "statut": "a_confirmer"},
    {"nom": "FestivAlgérie (musique andalouse et musiques anciennes)", "periode": "décembre, Opéra d'Alger", "source": "APS / Algérie 360", "statut": "a_confirmer"},
]


def aujourdhui() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=1)).date()


def texte_page(h: str) -> list:
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", "\n", t))
    return [l.strip() for l in t.split("\n") if l.strip()]


def slug(titre: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", titre.lower().replace("…", " ")).strip("-")
    return s


def opera() -> list:
    r = requests.get(OPERA, headers=UA, timeout=40)
    r.raise_for_status()
    liens = sorted(set(re.findall(r'https://operaalger\.dz/en/program/[a-z0-9-]+-en/', r.text)))
    L = texte_page(r.text)
    sortie = []
    for i, l in enumerate(L):
        m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", l)
        if not m or i < 2 or i + 1 >= len(L) or not re.fullmatch(r"\d{2}:\d{2}", L[i + 1]):
            continue
        titre, categorie = L[i - 2], L[i - 1]
        fenetre = " ".join(L[i + 2:i + 14])
        if "Upcoming" not in fenetre.split("Expired")[0]:
            continue
        jour = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        prix = re.search(r"(\d+)\s*DZD", fenetre)
        url = f"https://operaalger.dz/en/program/{slug(titre)}-en/"
        if url not in liens:
            jetons = set(slug(titre).split("-"))
            meilleur = max(liens, key=lambda u: len(jetons & set(u.rsplit("/", 2)[-2].split("-"))), default="")
            url = meilleur if meilleur and len(jetons & set(meilleur.rsplit("/", 2)[-2].split("-"))) >= 2 else ""
        sortie.append({"id": "opera-" + jour.isoformat() + "-" + slug(titre)[:40], "titre": titre.title(), "categorie": categorie, "date": jour.isoformat(), "heure": L[i + 1],
                       "lieu": "Opéra d'Alger Boualem-Bessaïh", "prix_da": int(prix.group(1)) if prix else None, "url": url, "source": "operaalger.dz (officiel)", "statut": "officiel"})
    return sortie


def pistes_aps() -> list:
    try:
        r = requests.get(APS, headers=UA, timeout=40)
        r.raise_for_status()
    except Exception as ex:
        print("APS indisponible :", type(ex).__name__)
        return []
    pistes, vus = [], set()
    for chemin in re.findall(r'href="(/fr/culture/arts/[a-z0-9]+-[^"#?]+)"', r.text):
        if chemin in vus:
            continue
        vus.add(chemin)
        titre = chemin.rsplit("/", 1)[1].split("-", 1)[1].replace("-", " ")
        if MOTS.search(titre):
            pistes.append({"titre": titre[:160].capitalize(), "url": "https://www.aps.dz" + chemin, "source": "APS (officiel)", "statut": "a_verifier"})
    return pistes[:15]


def main():
    try:
        ancien = json.loads(AGENDA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ancien = {}
    annonces = ancien.get("annonces", [])        # [{id, date_annonce}]
    jour = aujourdhui()
    try:
        evts = opera()
    except Exception as ex:
        print("Opéra indisponible :", type(ex).__name__, ex)
        evts = ancien.get("evenements", [])
    evts = [e for e in evts if e["date"] >= jour.isoformat()]
    deja = {a["id"] for a in annonces}
    cette_semaine = [a for a in annonces if a["date_annonce"] >= (jour - timedelta(days=7)).isoformat()]
    a_lancer = []
    for e in sorted(evts, key=lambda e: e["date"]):
        reste = (date.fromisoformat(e["date"]) - jour).days
        if e["id"] in deja or not e["url"] or not (2 <= reste <= 8):
            continue
        if len(cette_semaine) + len(a_lancer) >= MAX_PAR_SEMAINE:
            break
        veille = date.fromisoformat(e["date"]) - timedelta(days=1)
        a_lancer.append({"id": e["id"], "url": e["url"], "nom": f"{e['titre']} à l'Opéra d'Alger", "placer": veille.isoformat() + "T12:00"})
    for a in a_lancer:
        annonces.append({"id": a["id"], "date_annonce": jour.isoformat()})
    AGENDA.parent.mkdir(parents=True, exist_ok=True)
    AGENDA.write_text(json.dumps({"maj": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "evenements": evts, "pistes": pistes_aps(),
                                  "recurrents": RECURRENTS, "annonces": annonces[-60:]}, ensure_ascii=False, indent=1), encoding="utf-8")
    A_LANCER.write_text(json.dumps(a_lancer, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(evts)} événement(s) à l'Opéra, {len(a_lancer)} annonce(s) à produire :", [a['nom'] for a in a_lancer])


if __name__ == "__main__":
    main()
