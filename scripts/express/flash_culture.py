"""Flash Culture — rubrique « Ce jour-là en Algérie » (TikTok @bastaps).

Éphéméride vidéo verticale de 30 à 45 s, rédigée UNIQUEMENT à partir des faits
sourcés de data/culture/ephemerides.json (APS, médias nationaux, sites .dz).
Aucun visage généré, aucune image inventée : cartes typographiques aux couleurs
nationales + voix de synthèse (Henri) + sous-titres + tapis musical discret.

    python flash_culture.py --id 1960-12-11 --sortie culture-out    # une entrée précise
    python flash_culture.py --sortie culture-out                     # entrée du jour (sinon code 3)

Sortie : <sortie>/flash-culture.mp4 + <sortie>/flash-culture.json (titre, légende, hashtags, source).
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import io
import os

import requests
from PIL import Image, ImageDraw, ImageEnhance

sys.path.insert(0, str(Path(__file__).resolve().parent))
import express as X  # noqa: E402  (voix Henri, polices, ffmpeg)
from filtre_editorial import appeler_gemini  # noqa: E402
import voix_flash as V  # noqa: E402  (voix validées dans VoxStudio : Gemini -> ElevenLabs -> Edge)

W, H = 1080, 1920
FPS = 30
PAUSE = 0.35
DONNEES = X.RACINE / "data" / "culture" / "ephemerides.json"
PATRIMOINE = X.RACINE / "data" / "culture" / "patrimoine.json"
MUSIQUE = X.RACINE / "data" / "culture" / "musique.json"
FRIGO = X.RACINE / "data" / "culture" / "frigo.json"
HISTOIRE = X.RACINE / "data" / "culture" / "histoire.json"
CRENEAU = ""            # matin | apres-midi | soir (défini par --creneau)
HISTORIQUE = X.RACINE / "data" / "culture-latest.json"
TAPIS = X.SONS / "tapis_info.mp3"
VERT, ROUGE, BLANC, NUIT = (0, 98, 51), (210, 16, 52), (245, 245, 240), (12, 20, 16)
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]
RUBRIQUES = {"algerie": "Ce jour-là en Algérie", "monde": "Ce jour-là dans le monde", "patrimoine": "Patrimoine & culture",
              "musique": "Un titre, une histoire", "actualite": "L'actualité culturelle",
              "site": "Un site à découvrir", "musee": "Un musée en 30 secondes", "opera": "Opéra et théâtre",
              "danse": "Une danse, une tradition", "style": "Un style musical", "artiste": "Un artiste, une histoire",
              "promotion": "À ne pas manquer", "histoire": "Histoire de l'Algérie"}
HASHTAGS = {"algerie": "#CeJourLàEnAlgérie #HistoireDeLAlgérie #Algérie #Mémoire #FlashCulture",
            "monde": "#CeJourLàDansLeMonde #Histoire #Culture #Sciences #FlashCulture",
            "patrimoine": "#PatrimoineAlgérien #Algérie #Culture #UNESCO #FlashCulture",
            "musique": "#MusiqueAlgérienne #Raï #Chaâbi #Patrimoine #FlashCulture",
            "actualite": "#CultureAlgérie #Actualité #Algérie #FlashCulture",
            "site": "#Tourisme #Algérie #Patrimoine #Découverte #FlashCulture", "musee": "#Musée #Culture #Algérie #Art #FlashCulture",
            "opera": "#Opéra #Théâtre #Culture #Algérie #FlashCulture", "danse": "#Danse #Tradition #Algérie #Patrimoine #FlashCulture",
            "style": "#Musique #Algérie #Chaâbi #Patrimoine #FlashCulture", "artiste": "#Artiste #Culture #Algérie #Mémoire #FlashCulture",
            "promotion": "#Algérie #Culture #ÀNePasManquer #FlashCulture",
            "histoire": "#HistoireDeLAlgérie #Algérie #Mémoire #Histoire #FlashCulture"}
# Grille de la semaine (0 = lundi). Les rubriques pas encore branchées retombent sur Algérie puis monde.
GRILLE = {0: "algerie", 1: "patrimoine", 2: "monde", 3: "musique", 4: "patrimoine", 5: "patrimoine", 6: "patrimoine"}
LANGUES = {"fr": "français", "en": "English", "ar": "arabe standard (العربية)", "dz": "darija algérienne (dialecte d'Alger), écrite en lettres arabes"}
LIBELLES = {
    "fr": RUBRIQUES,
    "en": {"algerie": "This day in Algeria", "monde": "This day in the world", "patrimoine": "Heritage & culture",
           "musique": "A song, a story", "actualite": "Culture news", "site": "A place to discover", "musee": "A museum in 30 seconds",
           "opera": "Opera and theatre", "danse": "A dance, a tradition", "style": "A musical style", "artiste": "An artist, a story",
           "promotion": "Don't miss", "histoire": "Algerian history"},
    "ar": {"algerie": "في مثل هذا اليوم في الجزائر", "monde": "في مثل هذا اليوم في العالم", "patrimoine": "التراث والثقافة",
           "musique": "أغنية وحكاية", "actualite": "الأخبار الثقافية", "site": "موقع للاكتشاف", "musee": "متحف في 30 ثانية",
           "opera": "الأوبرا والمسرح", "danse": "رقصة وتقليد", "style": "لون موسيقي", "artiste": "فنان وحكاية", "promotion": "لا تفوّتوا", "histoire": "تاريخ الجزائر"},
}
LIBELLES["dz"] = LIBELLES["ar"]
MOIS_L = {
    "fr": MOIS,
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "ar": ["جانفي", "فيفري", "مارس", "أفريل", "ماي", "جوان", "جويلية", "أوت", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"],
}
MOIS_L["dz"] = MOIS_L["ar"]
LANGUE = "fr"          # langue de la vidéo en cours (définie par --langue)
UA = {"User-Agent": "AlgeriaTechBot/1.0 (algeriatech2026@gmail.com)"}
CONFLIT = re.compile(r"(guerr|attentat|massacr|bombard|assassin|meurtr|\btu[ée]s?\b|\bmort|génocid|coup d'[ÉE]tat|invasion|exécut|attaqu|terroris|explosion|\bcrash|accident|séisme|tremblement|catastroph|naufrag|[ée]lection|référendum|arm[ée]e|militair|batail|\bsiège\b|otage|prise d'assaut|révolt|émeute|violen|victime|détenu|prison|condamn|bataillon|conflit|\barmé|missile|armement|\barmes?\b|fusil|bombe|nucléaire)", re.I)
POSITIF = re.compile(r"(découvr|invent|premi[eè]r|lancement|lanc[ée]|fond[ée]|inaugur|nobel|scien|espace|fus[ée]e|satellite|sonde|orbite|astronaut|musée|festival|cin[ée]ma|film|livre|roman|album|chanson|théâtre|opéra|sport|champion|olympi|coupe du monde|record|universit|télévision|radio|internet|ordinateur|téléphone|vaccin|médecin|ouvre)", re.I)
ALGERIE = re.compile(r"(Alg[ée]ri|\bAlger\b|\bOran\b|Constantine|Annaba|Tlemcen|Béjaïa|Kabylie|Sahara|\bFLN\b|Tassili|Hoggar|Aurès|Tipaza)")
SENSIBLE = re.compile(r"(coloni|guerre|\bFLN\b|\bOAS\b|massacre|attentat|torture|indépendance|arm[ée]e|Évian|harki|répression|émeutes?|assassin)", re.I)


def etiquette(rubrique: str) -> str:
    return LIBELLES[LANGUE][rubrique]


def arabe(texte: str) -> str:
    """Texte arabe prêt à dessiner (lettres reliées, sens de lecture de droite à gauche) ; inchangé sinon."""
    if not re.search(r"[\u0600-\u06FF]", texte):
        return texte
    from PIL import features
    if features.check("raqm"):          # Pillow + raqm : lettres reliées et sens de lecture gérés nativement
        return texte
    from arabic_reshaper import reshape
    from bidi.algorithm import get_display
    return get_display(reshape(texte))


def aujourdhui_alger() -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=1)


def date_cible(mmjj: str = ""):
    n = aujourdhui_alger()
    return mmjj or f"{n.month:02d}-{n.day:02d}", n


def wiki_entrees(mmjj: str, rubrique: str) -> list:
    """Candidats Wikipédia (API « Ce jour-là »), filtrés selon la rubrique."""
    m, j = mmjj.split("-")
    try:
        r = requests.get(f"https://api.wikimedia.org/feed/v1/wikipedia/fr/onthisday/events/{m}/{j}", headers=UA, timeout=30)
        r.raise_for_status()
        evenements = r.json().get("events", [])
    except Exception as ex:
        X.journal(f"Wikipédia indisponible ({type(ex).__name__})")
        return []
    sortie = []
    for ev in evenements:
        texte = " ".join((ev.get("text") or "").split())
        pages = ev.get("pages") or []
        if not texte or not ev.get("year") or not pages:
            continue
        brut = texte + " " + " ".join(p.get("extract", "") for p in pages[:2])
        if rubrique == "algerie":
            if not ALGERIE.search(texte):
                continue
            score = 1
        else:
            if CONFLIT.search(brut):
                continue
            score = len(POSITIF.findall(texte)) * 2 + len(POSITIF.findall(brut)) + (3 if ALGERIE.search(brut) else 0)
            if SENSIBLE.search(brut) and not ALGERIE.search(brut):
                score -= 4          # sujets politiques : seulement s'il n'y a rien de mieux
            if score <= 0:
                continue
        page = pages[1] if len(pages) > 1 else pages[0]
        faits = [f"En {ev['year']} : {texte}"]
        extrait = " ".join((page.get("extract") or "").split())
        if extrait:
            faits.append(extrait[:420])
        url = page.get("content_urls", {}).get("desktop", {}).get("page", "https://fr.wikipedia.org")
        score += min(len(" ".join((page.get("extract") or "").split())) // 150, 3)
        sortie.append({
            "id": f"wiki-{rubrique}-{ev['year']}-{mmjj}", "mmjj": mmjj, "annee": int(ev["year"]),
            "titre": texte[:90].rstrip(" ,;:") + ("…" if len(texte) > 90 else ""),
            "faits": faits, "source": {"nom": "Wikipédia", "url": url},
            "recherche_image": [t for t in dict.fromkeys(
                (pg.get("titles") or {}).get("normalized") or pg.get("title", "") for pg in [page] + pages) if t][:3],
            "sensible": bool(SENSIBLE.search(brut)), "_score": score})
    sortie.sort(key=lambda x: (-x["_score"], -x["annee"]))
    return sortie


SOURCES_OFFICIELLES = {"APS", "Radio Algérie", "El Moudjahid", "Horizons"}      # médias nationaux : jamais d'avis de consultants
CULT = re.compile(r"(culture|culturel|cin[ée]ma|film|musique|musicien|chanteu|chanson|festival|patrimoine|livre|roman|auteur|écrivain|th[ée]âtre|exposition|artiste|peinture|concert|biblioth|musée|danse|po[èe]te|poésie|raï|cha[âa]bi)", re.I)


def actualite_culturelle():
    """Dernière actualité culturelle (36 h) des médias nationaux, pas encore traitée. Retourne une entrée ou None."""
    try:
        from sources import collecter
        articles = collecter(max_age_h=36, par_source=20, journal=X.journal)
    except Exception as ex:
        X.journal(f"collecte d'actualités indisponible ({type(ex).__name__})")
        return None
    try:
        deja = " ".join(x.get("id", "") for x in json.loads(HISTORIQUE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        deja = ""
    for a in sorted(articles, key=lambda x: x.get("ts") or 0, reverse=True):
        if a.get("source") not in SOURCES_OFFICIELLES or not CULT.search(a["title"] + " " + a.get("summary", "")) or CONFLIT.search(a["title"]):
            continue
        ident = "actu-" + hashlib.sha1(a["url"].split("?")[0].encode()).hexdigest()[:8]
        if ident in deja:
            continue
        corps = X.lire_article(dict(a)).get("corps", "") or a.get("summary", "")
        phrases = [p.strip() for p in re.split(r"(?<=[.!?])\s+", corps) if len(p.strip()) > 50][:6]
        if len(phrases) < 2:
            continue
        return {"id": ident, "nom": a["title"][:70], "badge": f"{a['source']} · actualité culturelle", "titre": a["title"],
                "faits": [f"Selon {a['source']} : {a['title']}."] + phrases,
                "source": {"nom": a["source"], "url": a["url"]}, "sensible": bool(SENSIBLE.search(corps))}
    return None


def _intro_wikipedia(titre: str):
    """Introduction complète d'un article Wikipédia (texte brut) et son adresse. (None, None) si indisponible."""
    try:
        r = requests.get("https://fr.wikipedia.org/w/api.php", headers=UA, timeout=30, params={
            "action": "query", "prop": "extracts|info", "inprop": "url", "exintro": 1, "explaintext": 1, "redirects": 1, "titles": titre, "format": "json"})
        pg = list(r.json()["query"]["pages"].values())[0]
        return " ".join((pg.get("extract") or "").split()), pg.get("fullurl", "https://fr.wikipedia.org")
    except Exception:
        return None, None


def _debut_article_wikipedia(titre: str) -> str:
    """Début du corps d'un article Wikipédia (texte brut, sans titres de section) : complète une introduction trop courte."""
    try:
        r = requests.get("https://fr.wikipedia.org/w/api.php", headers=UA, timeout=30, params={
            "action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1, "titles": titre, "format": "json"})
        pg = list(r.json()["query"]["pages"].values())[0]
        brut = pg.get("extract") or ""
        brut = re.sub(r"\n=+[^\n]*=+\n", "\n", "\n" + brut)
        return " ".join(brut.split())[:1800]
    except Exception:
        return ""


def sujet_frigo(entree: dict):
    """Entrée « frigo » (sujet permanent) : faits = phrases de l'introduction Wikipédia relue à l'instant."""
    if entree.get("faits"):                                # fiche rédigée et vérifiée à la main (faits positifs, sourcés)
        phr = _propres(list(entree["faits"]))
        if len(phr) < 3:
            return None
        return dict(entree, rubrique=entree["categorie"], faits=phr, titre=entree["nom"], source=entree["source"], sensible=False)
    texte, url = _intro_wikipedia(entree["wiki"])
    if not texte:
        return None
    phrases = _propres([p.strip() for p in re.split(r"(?<=[.!?])\s+", texte) if len(p.strip()) > 40])[:6]
    if len(phrases) < 3:                                   # introduction trop courte : on complète avec le début du corps de l'article
        plus = _debut_article_wikipedia(entree["wiki"])
        phrases = _propres([p.strip() for p in re.split(r"(?<=[.!?])\s+", (texte + " " + plus).strip()) if len(p.strip()) > 40])[:6]
    if len(phrases) < 3:
        return None
    return dict(entree, rubrique=entree["categorie"], faits=phrases, titre=entree["nom"],
                source={"nom": "Wikipédia", "url": url}, sensible=bool(entree.get("sensible")) or bool(SENSIBLE.search(texte)))


def _ids_recents() -> str:
    try:
        return " ".join(x.get("id", "") for x in json.loads(HISTORIQUE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return ""


def piocher_frigo(categories=None, ordinal: int = 0):
    """Sujet permanent pas encore traité récemment (sinon le plus ancien) ; sujets sensibles écartés du circuit automatique."""
    deja = _ids_recents()
    candidats = []
    for e in json.loads(FRIGO.read_text(encoding="utf-8"))["entrees"]:
        if not e.get("sensible"):
            candidats.append(("frigo", e))
    for fichier, rub in ((PATRIMOINE, "patrimoine"), (MUSIQUE, "musique")):
        for e in json.loads(fichier.read_text(encoding="utf-8"))["entrees"]:
            candidats.append(("curated", dict(e, categorie=rub)))
    if categories:
        candidats = [c for c in candidats if c[1]["categorie"] in categories]
    neufs = [c for c in candidats if c[1]["id"] not in deja] or candidats
    for k in range(len(neufs)):
        type_, e = neufs[(ordinal + k) % len(neufs)]
        if type_ == "curated":
            return dict(e, rubrique=e["categorie"], sensible=False)
        sujet = sujet_frigo(e)
        if sujet and not sujet["sensible"]:
            return sujet
    return None


SOIR = {0: "site", 1: "musee", 2: "danse", 3: "musique", 4: "style", 5: "artiste", 6: "opera"}


def choisir_creneau(creneau: str, mmjj: str = ""):
    """3 créneaux par jour : matin = « Ce jour-là » ; après-midi = actualité culturelle ; soir = sujet permanent du jour.
    En l'absence d'information du jour, un sujet « frigo » prend la place."""
    mmjj, n = date_cible(mmjj)
    ordinal = n.date().toordinal()
    if creneau == "matin":
        e, rub = choisir("", "algerie", mmjj)
        if e:
            return e, rub
    elif creneau == "apres-midi":
        e = actualite_culturelle()
        if e:
            return dict(e, rubrique="actualite"), "actualite"
    else:
        e = piocher_frigo([SOIR[n.weekday()]], ordinal)
        if e:
            return e, e["rubrique"]
    X.journal(f"créneau {creneau} : pas d'information du jour, sujet « frigo »")
    e = piocher_frigo(None, ordinal + {"matin": 0, "apres-midi": 7, "soir": 13}.get(creneau, 0))
    return (e, e["rubrique"]) if e else (None, "")


def infos_pratiques(url: str) -> str:
    """Date, heure et prix lus sur la page officielle de l'Opéra d'Alger (operaalger.dz) : une phrase de faits vérifiables, ou vide."""
    if "operaalger.dz" not in url:
        return ""
    try:
        h = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
    except Exception:
        return ""
    texte = re.sub(r"<[^>]+>", " ", h)
    texte = " ".join(texte.split())
    d = re.search(r"Start Date\s*(\d{2})/(\d{2})/(\d{4})\s*(\d{2}:\d{2})", texte)
    p = re.search(r"Price\s*(\d+)\s*DZD", texte)
    if not d:
        return ""
    mois = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
    jour = "1er" if d.group(1) == "01" else str(int(d.group(1)))
    heure = d.group(4).replace(":", " h ")
    phrase = f"Rendez-vous le {jour} {mois[int(d.group(2)) - 1]} {d.group(3)} à {heure} à l'Opéra d'Alger Boualem-Bessaïh"
    if p:
        phrase += f", billet à {int(p.group(1))} dinars"
    return phrase + "."


def promotion(url: str, nom: str):
    """Vidéo de promotion d'un lieu / événement à partir d'une page officielle : TOUJOURS soumise à l'approbation."""
    corps = X.lire_article({"url": url, "summary": ""}).get("corps", "")
    phrases = [p.strip() for p in re.split(r"(?<=[.!?])\s+", corps) if len(p.strip()) > 50][:6]
    pratique = infos_pratiques(url)
    if pratique:
        phrases = [pratique] + phrases[:5]
    if len(phrases) < 2:
        return None
    from urllib.parse import urlparse
    return {"id": "promo-" + hashlib.sha1(url.encode()).hexdigest()[:8], "rubrique": "promotion", "nom": nom[:48], "badge": "À ne pas manquer",
            "titre": nom, "faits": phrases, "source": {"nom": urlparse(url).netloc, "url": url}, "sensible": True,
            "recherche_image": [f"{nom} Algérie", nom]}


def choisir(ident: str = "", rubrique: str = "", mmjj: str = ""):
    """Retourne (entrée, rubrique). Sans --id : grille de la semaine, avec repli Algérie puis monde."""
    entrees = json.loads(DONNEES.read_text(encoding="utf-8"))["entrees"]
    patri = json.loads(PATRIMOINE.read_text(encoding="utf-8"))["entrees"]
    musiq = json.loads(MUSIQUE.read_text(encoding="utf-8"))["entrees"]
    ident = ident or ""
    if ident.startswith("frigo-"):
        e = next((x for x in json.loads(FRIGO.read_text(encoding="utf-8"))["entrees"] if x["id"] == ident), None)
        sujet = sujet_frigo(e) if e else None
        return (sujet, sujet["rubrique"]) if sujet else (None, "")
    if ident.startswith("histoire-"):
        e = next((x for x in json.loads(HISTOIRE.read_text(encoding="utf-8"))["entrees"] if x["id"] == ident), None)
        return (dict(e, rubrique="histoire", sensible=True), "histoire") if e else (None, "")
    if ident.startswith("musique-"):
        e = next((x for x in musiq if x["id"] == ident), None)
        return (dict(e, rubrique="musique", sensible=False), "musique") if e else (None, "")
    if ident.startswith("patrimoine-"):
        e = next((x for x in patri if x["id"] == ident), None)
        return (dict(e, rubrique="patrimoine", sensible=False), "patrimoine") if e else (None, "")
    if ident:
        e = next((x for x in entrees if x["id"] == ident), None)
        return (dict(e, rubrique="algerie", sensible=True), "algerie") if e else (None, "")
    mmjj, n = date_cible(mmjj)
    voulue = rubrique or GRILLE[n.weekday()]
    ordre = list(dict.fromkeys([voulue if voulue in RUBRIQUES else "algerie", "algerie", "monde"]))
    if not rubrique:
        ordre.insert(0, "actualite")      # l'actualité culturelle des dernières 36 h passe en premier
    for rub in ordre:
        if rub == "actualite":
            e = actualite_culturelle()
            if e:
                return dict(e, rubrique="actualite"), "actualite"
            continue
        if rub == "musique":
            e = musiq[n.date().toordinal() % len(musiq)]
            return dict(e, rubrique="musique", sensible=False), "musique"
        if rub == "patrimoine":
            e = patri[n.date().toordinal() % len(patri)]
            return dict(e, rubrique="patrimoine", sensible=False), "patrimoine"
        if rub == "algerie":
            e = next((x for x in entrees if x["mmjj"] == mmjj), None)
            if e:
                return dict(e, rubrique="algerie", sensible=True), "algerie"
        cand = wiki_entrees(mmjj, rub)
        if cand:
            k = int(hashlib.md5(f"{mmjj}{rub}".encode()).hexdigest(), 16) % min(3, len(cand))
            return dict(cand[k], rubrique=rub), rub
        X.journal(f"rien trouvé pour la rubrique « {rub} » à la date {mmjj}")
    return None, ""


def date_longue(e: dict) -> str:
    if "annee" not in e:
        return e.get("badge", "")
    m, j = e["mmjj"].split("-")
    return f"{int(j)} {MOIS[int(m) - 1]} {e['annee']}"


CONSIGNE = """Tu écris le texte lu d'un flash culture vertical de 35 secondes, « %(rubrique)s ».
RÈGLES ABSOLUES :
- Utilise UNIQUEMENT les faits fournis ci-dessous. N'ajoute aucun fait, aucun chiffre, aucun nom, aucune date.
- LANGUE : écris le texte lu ET les « cartes » en %(langue_nom)s (traduis fidèlement les faits, sans rien ajouter).
- Si la langue n'est pas le français : AUCUN mot français ni mélange de langues, y compris dans les cartes et le nom du sujet (seuls les noms propres restent tels quels).
- Ne répète jamais une information déjà dite dans une scène précédente.
- Ton sobre, respectueux, sans emphase ni jugement personnel ; attribue les appréciations (« selon l'APS », « selon le président »).
- 4 scènes. Total entre 85 et 100 mots. Phrases courtes, faciles à dire à voix haute.
- Scène 1 : %(accroche)s
- Dernière scène : une phrase de conclusion tirée des faits, puis « Source : %(source)s. »
- Pour chaque scène, une « carte » : 2 à 5 mots à afficher en gros à l'écran.
- "titre" : un titre court affiché à l'écran (55 caractères maximum, sans point final), dans la langue de la vidéo.
- "videos" : 4 requêtes EN ANGLAIS, une par scène, pour chercher des clips d'illustration dans une banque de vidéos : plans concrets et filmables
  (ex. « ancient roman ruins aerial view », « musicians playing traditional drums »), sans nom de marque ni de personne.
Réponds en JSON : {"scenes":[{"texte":"...","carte":"..."}],"legende":"une phrase de légende sans hashtag","nom":"nom court du sujet (%(nom)s) dans la langue","badge":"mention « %(badge)s » dans la langue","titre":"...","videos":["...","...","...","..."]}

Événement : %(titre)s (%(date)s)
Faits :
%(faits)s
"""


# TON : uniquement du positif et du vérifiable. Jamais de politique, de polémique, de difficultés, de violence ni de cause de décès (date seulement).
NEGATIF = re.compile(r"assassin\w*|\btu[ée]e?s?\b|meurtr\w*|mort (?:violente|tragique)|discriminat\w*|marginalis\w*|acculturation|répress\w*|conflit\w*|terror\w*|attentat\w*|génocide|pauvreté|chômage"
                     r"|politi\w*|polémique|critiqu\w*|menace\w*|disparition|déclin\w*|emprison\w*|torture\w*|\bdéfis?\b|difficile\w*|difficultés|souffr\w*|oppress\w*|massacre\w*"
                     r"|dictat\w*|censur\w*|persécut\w*|en péril|victime\w*|extrémis\w*|islamis\w*|extinction|tragi\w*|\bdrame\b|scandale", re.I)
PERSONNES_KO = re.compile(r"\b(femmes?|woman|women|girls?|filles?|hommes?|men|man|people|personnes?|enfants?|children|cooks?|chefs?|cuisini\w+|vendeu\w+|vendors?|sellers?|hands?|mains|"
                          r"preparing|making|rolling|roulage|préparation|portrait|family|famille|crowd|foule)\b", re.I)
EXCLURE_PERSONNES = False          # activé par une fiche « sans_personnes » (ex. plat : aucune personne à l'image)


def _propres(phrases: list) -> list:
    """Écarte les phrases au ton négatif ou politique."""
    return [p for p in phrases if not NEGATIF.search(p)]


INTERDITS = re.compile(r"\b(maroc|marocain(?:e|es|s)?|mauritanie|mauritanien(?:ne|nes|s)?)\b", re.I)


def rediger(e: dict) -> dict:
    if e.get("nom"):
        accroche = (f"accroche qui annonce le sujet « {e['nom']} » " + ("et le situe (région, ville proche)." if e["rubrique"] == "patrimoine" else "dès les premiers mots."))
    else:
        accroche = f"accroche qui commence par « {etiquette(e['rubrique'])} » et donne la date."
    prompt = CONSIGNE % {"nom": e.get("nom", ""), "badge": e.get("badge", ""), "langue_nom": LANGUES[LANGUE], "accroche": accroche, "rubrique": etiquette(e["rubrique"]), "source": e["source"]["nom"].split(" (")[0], "titre": e["titre"], "date": date_longue(e),
                         "faits": "\n".join("- " + f for f in e["faits"])}
    prompt += (" RÈGLES ABSOLUES : tous les lieux et sujets de ce flash sont en Algérie. N'écris JAMAIS « Maroc », « marocain » ni « marocaine », "
               "et n'attribue jamais un site ou une tradition algérienne à un autre pays. La Maurétanie est un royaume antique berbère "
               "(le Mausolée royal de Maurétanie est en Algérie) : ne la confonds pas avec le Maroc ni avec la Mauritanie actuelle. "
               "N'ajoute aucun fait absent de la liste ci-dessus. "
               "TON : positif, sobre et vérifiable. Aucune politique, aucune polémique, aucune difficulté, aucune discrimination, aucune violence. "
               "Pour une personne : naissance, œuvres, réalisations et date de décès SEULEMENT (jamais la cause ni les circonstances d'un décès). "
               "Pour un écrivain ou un artiste : parle surtout de ses ŒUVRES, même quand elles évoquent la colonisation ; le contexte historique reste permis s'il est factuel, bref et sans jugement.")
    for essai in range(4):
        r = appeler_gemini(prompt, json_mode=True, temperature=0.2)
        try:
            sc = r["scenes"]
            ensemble = " ".join(str(x.get("texte", "")) + " " + str(x.get("carte", "")) for x in sc) + " " + str(r.get("legende", "")) + " " + str(r.get("titre", ""))
            if INTERDITS.search(ensemble):
                raise ValueError("terme interdit dans le texte")
            mots = sum(len(s["texte"].split()) for s in sc)
            if len(sc) == 4 and 60 <= mots <= 115 and all(s.get("texte") and s.get("carte") for s in sc):
                return {"nom": (r.get("nom") or "").strip(), "badge": (r.get("badge") or "").strip(),
                        "titre": " ".join(str(r.get("titre") or "").split()).rstrip(".")[:60],
                        "videos": [str(q) for q in (r.get("videos") or []) if str(q).strip()][:4],
                        "scenes": [{"texte": s["texte"].replace("‑", "-").replace(" ", " ").strip(), "carte": s["carte"].replace("‑", "-").strip()} for s in sc],
                        "legende": (r.get("legende") or e["titre"]).strip()}
        except Exception:
            pass
        X.journal(f"rédaction IA : essai {essai + 1} inutilisable, nouvelle tentative")
        time.sleep(10 * (essai + 1))
    if LANGUE != "fr":
        raise RuntimeError("rédaction IA indisponible : pas de texte de secours en " + LANGUES[LANGUE])
    X.journal("rédaction IA inutilisable : texte de secours tiré des faits")
    f = e["faits"]
    return {"scenes": [
        ({"texte": f"{e['nom']}. {f[0]}", "carte": e["nom"][:40]} if e.get("nom") else
         {"texte": f"{RUBRIQUES[e['rubrique']]}, le {date_longue(e)}. {f[0]}", "carte": date_longue(e)}),
        {"texte": f[1] if len(f) > 1 else f[0], "carte": "Le contexte"},
        {"texte": f[-1], "carte": "À retenir"},
        {"texte": "Source : " + e["source"]["nom"].split(" (")[0] + ".", "carte": "Source"},
    ], "legende": e["titre"]}


LICENCE_OK = re.compile(r"^(CC0|Public domain|PD[- ]|CC BY(-SA)? \d)", re.I)
TITRE_KO = re.compile(r"(map|carte|plan[ _]|logo|flag|drapeau|sch[eé]ma|diagram|stamp|timbre|coat|blason|panorama\.svg|portrait|foot|match|stade|stadium|sierra|supporter|fifa|coupe[ _]du[ _]monde|\bcan[ _]?20|vs[ _]|maroc|morocc?o|marocain|oujda|rabat|f[eè]s\b|fez\b|casablanca|marrakech|tanger|tangier|t[ée]touan|agadir|essaouira|ouarzazate|merzouga|chefchaouen|meknes|mekn[eè]s)", re.I)     # jamais de visuel marocain


def commons_get(params: dict):
    """Appel à l'API de Wikimedia Commons avec nouvelles tentatives : sa recherche répond parfois « trop occupée » (cirrussearch-too-busy)."""
    import time
    r = None
    for essai in range(6):
        r = requests.get("https://commons.wikimedia.org/w/api.php", headers=UA, timeout=30, params=params)
        try:
            err = (r.json() or {}).get("error", {}).get("code", "")
        except Exception:
            err = "json"
        if not err:
            return r
        X.journal(f"Commons : {err}, nouvel essai {essai + 1}/6")
        time.sleep(4 * (essai + 1))
    return r


def commons_images(requete, n: int = 3) -> list:
    """Accepte une requête ou une liste de requêtes, essayées dans l'ordre jusqu'à n photos."""
    requetes = [requete] if isinstance(requete, str) else list(requete or [])
    trouvees, vues = [], set()
    for q in requetes:
        for ph in _commons_une_requete(q, n):
            if ph["url"] not in vues and len(trouvees) < n:
                vues.add(ph["url"])
                trouvees.append(ph)
        if len(trouvees) >= n:
            break
    return trouvees


def _commons_une_requete(requete: str, n: int = 3) -> list:
    """Photos libres de Wikimedia Commons (CC0, domaine public, CC BY, CC BY-SA), sans cartes ni logos.
    Retourne [{img, credit, auteur, licence, url}]."""
    if not requete:
        return []
    try:
        r = commons_get({
            "action": "query", "generator": "search", "gsrsearch": requete + " filetype:bitmap", "gsrnamespace": 6,
            "gsrlimit": 25, "prop": "imageinfo", "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 1500, "format": "json"})
        pages = (r.json().get("query") or {}).get("pages", {})
    except Exception as ex:
        X.journal(f"Commons indisponible ({type(ex).__name__})")
        return []
    sortie = []
    for p in sorted(pages.values(), key=lambda p: p.get("index", 0)):
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        licence = (meta.get("LicenseShortName", {}).get("value") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", (meta.get("ImageDescription", {}).get("value") or "") + " " + (meta.get("Categories", {}).get("value") or ""))
        if not LICENCE_OK.search(licence) or ii.get("mime") != "image/jpeg" or TITRE_KO.search(p.get("title", "")) or TITRE_KO.search(desc):
            continue
        if EXCLURE_PERSONNES and PERSONNES_KO.search(p.get("title", "") + " " + desc):
            continue
        if ii.get("width", 0) < 1200 or ii.get("height", 0) < 800 or not ii.get("thumburl"):
            continue
        auteur = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value") or "").strip()
        auteur = " ".join(auteur.split())[:40] or "auteur inconnu"
        try:
            img = Image.open(io.BytesIO(requests.get(ii["thumburl"], headers=UA, timeout=60).content)).convert("RGB")
        except Exception:
            continue
        sortie.append({"img": img, "auteur": auteur, "licence": licence, "url": ii.get("descriptionurl", ""),
                       "credit": f"Photo : {auteur} · {licence} · Wikimedia Commons"})
        if len(sortie) >= n:
            break
    X.journal(f"photos Commons retenues : {len(sortie)} pour « {requete} »")
    return sortie


def pexels_images(requetes, n: int = 4) -> list:
    """Photos libres de Pexels (licence gratuite, sans attribution obligatoire) pertinentes : le texte descriptif doit citer un mot de la requête."""
    cle = os.environ.get("PEXELS_API_KEY", "")
    if not cle:
        return []
    requetes = [requetes] if isinstance(requetes, str) else list(requetes or [])
    sortie = []
    for q in requetes:
        mots = [m.lower() for m in re.findall(r"[\wÀ-ÿ']+", q) if len(m) > 3 and m.lower() not in ("algérie", "algeria", "alger")]
        try:
            r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": cle, "User-Agent": "Mozilla/5.0"},
                             params={"query": q, "per_page": 15, "orientation": "portrait"}, timeout=30)
            fiches = r.json().get("photos", [])
        except Exception as ex:
            X.journal(f"Pexels indisponible ({type(ex).__name__})")
            return sortie
        for f in fiches:
            alt = (f.get("alt") or "").lower() + " " + f.get("url", "").lower()
            if mots and not any(m in alt for m in mots):
                continue
            try:
                img = Image.open(io.BytesIO(requests.get(f["src"]["large2x"], timeout=60).content)).convert("RGB")
            except Exception:
                continue
            sortie.append({"img": img, "auteur": f.get("photographer", "Pexels"), "licence": "Licence Pexels", "url": f.get("url", ""),
                           "credit": f"Photo : {f.get('photographer', 'Pexels')} · Pexels"})
            if len(sortie) >= n:
                return sortie
    X.journal(f"photos Pexels retenues : {len(sortie)}")
    return sortie


def _mots_requete(q: str) -> list:
    return [m.lower() for m in re.findall(r"[\wÀ-ÿ']+", q) if len(m) > 3 and m.lower() not in ("algérie", "algeria", "alger", "algiers")]


def pixabay_images(requetes, n: int = 4) -> list:
    """Photos Pixabay (licence gratuite). Peu de requêtes (limite de l'API), images téléchargées, jamais liées en direct."""
    cle = os.environ.get("PIXABAY_API_KEY", "")
    requetes = [requetes] if isinstance(requetes, str) else list(requetes or [])
    sortie = []
    if not cle:
        return sortie
    for q in requetes[:3]:
        mots = _mots_requete(q)
        try:
            r = requests.get("https://pixabay.com/api/", timeout=30, headers={"User-Agent": "Mozilla/5.0"},
                             params={"key": cle, "q": q, "image_type": "photo", "orientation": "vertical", "per_page": 15, "safesearch": "true", "lang": "fr"})
            hits = r.json().get("hits", [])
        except Exception as ex:
            X.journal(f"Pixabay indisponible ({type(ex).__name__})")
            return sortie
        time.sleep(1.0)
        for h in hits:
            if mots and not any(m in (h.get("tags", "") + " " + h.get("pageURL", "")).lower() for m in mots):
                continue
            try:
                img = Image.open(io.BytesIO(requests.get(h["largeImageURL"], timeout=60, headers={"User-Agent": "Mozilla/5.0"}).content)).convert("RGB")
            except Exception:
                continue
            sortie.append({"img": img, "auteur": h.get("user", "Pixabay"), "licence": "Licence Pixabay", "url": h.get("pageURL", ""),
                           "credit": f"Photo : {h.get('user', 'Pixabay')} · Pixabay"})
            if len(sortie) >= n:
                return sortie
    X.journal(f"photos Pixabay retenues : {len(sortie)}")
    return sortie


def clips_video(requetes, dossier: Path, n: int = 2) -> list:
    """Courts clips verticaux libres (Pexels puis Pixabay) servant de fond animé. Retourne [{fichier, credit, url}]."""
    requetes = [requetes] if isinstance(requetes, str) else list(requetes or [])
    sortie = []
    dossier.mkdir(parents=True, exist_ok=True)

    def telecharger(url: str, nom: str):
        f = dossier / nom
        with requests.get(url, stream=True, timeout=90, headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            taille = 0
            with open(f, "wb") as fh:
                for bloc in r.iter_content(1 << 20):
                    taille += len(bloc)
                    if taille > 30 * (1 << 20):
                        raise RuntimeError("clip trop lourd")
                    fh.write(bloc)
        return f

    cle_px = os.environ.get("PEXELS_API_KEY", "")
    for q in requetes[:3]:
        if len(sortie) >= n:
            break
        mots = _mots_requete(q)
        if cle_px:
            try:
                r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": cle_px, "User-Agent": "Mozilla/5.0"},
                                 params={"query": q, "per_page": 12, "orientation": "portrait", "size": "medium"}, timeout=30)
                for v in r.json().get("videos", []):
                    if mots and not any(m in v.get("url", "").lower() for m in mots):
                        continue
                    if not 4 <= v.get("duration", 0) <= 40:
                        continue
                    fichiers = [f for f in v.get("video_files", []) if f.get("file_type") == "video/mp4" and (f.get("height") or 0) >= 1280 and (f.get("width") or 0) <= 1440]
                    if not fichiers:
                        continue
                    f = min(fichiers, key=lambda x: (x.get("height") or 0))
                    try:
                        fich = telecharger(f["link"], f"clip{len(sortie)}.mp4")
                    except Exception:
                        continue
                    sortie.append({"fichier": fich, "credit": f"Vidéo : {v.get('user', {}).get('name', 'Pexels')} · Pexels", "url": v.get("url", "")})
                    if len(sortie) >= n:
                        break
            except Exception as ex:
                X.journal(f"Pexels vidéos indisponible ({type(ex).__name__})")
    cle_pb = os.environ.get("PIXABAY_API_KEY", "")
    for q in requetes[:2]:
        if len(sortie) >= n or not cle_pb:
            break
        mots = _mots_requete(q)
        try:
            r = requests.get("https://pixabay.com/api/videos/", timeout=30, headers={"User-Agent": "Mozilla/5.0"},
                             params={"key": cle_pb, "q": q, "per_page": 12, "safesearch": "true"})
            time.sleep(1.0)
            for h in r.json().get("hits", []):
                if mots and not any(m in (h.get("tags", "") + " " + h.get("pageURL", "")).lower() for m in mots):
                    continue
                if not 4 <= h.get("duration", 0) <= 40:
                    continue
                v = (h.get("videos") or {}).get("medium") or (h.get("videos") or {}).get("small")
                if not v or not v.get("url"):
                    continue
                try:
                    fich = telecharger(v["url"], f"clip{len(sortie)}.mp4")
                except Exception:
                    continue
                sortie.append({"fichier": fich, "credit": f"Vidéo : {h.get('user', 'Pixabay')} · Pixabay", "url": h.get("pageURL", "")})
                if len(sortie) >= n:
                    break
        except Exception as ex:
            X.journal(f"Pixabay vidéos indisponible ({type(ex).__name__})")
    X.journal(f"clips vidéo retenus : {len(sortie)}")
    return sortie


CLIPS_COMMONS = False      # DÉSACTIVÉ (02/01/2027) : la recherche de vidéos Commons ramène des clips hors sujet (pub, tramway, sport…) ; photos libres créditées seulement
CLIP_OK = re.compile(r"Alg[eé]ri|Algeria|Algiers|\bAlger\b|\bOran\b|Tlemcen|Constantine|Tamanrasset|Gharda[iï]a|B[eé]ja[iï]a|Bejaia|Kabyl|Tipaza|Tassili|Sahara|Aur[eè]s|Batna|Biskra|Timimoun|Gourara|Djanet|Hoggar|Ahaggar|Mascara|Mostaganem|Tizi|Annaba|Skikda|Jijel|S[eé]tif|B[eé]char|Taghit|Touggourt|El Oued|Laghouat|M[eé]d[eé]a|Blida|Chlef|Sa[iï]da|Sidi Bel|Bouhanifia|Hamma|Chelia|Amazigh|Chaoui|Tuareg|Touareg", re.I)
CLIP_KO = re.compile(r"film|movie|fiction|eurovision|lingua|sign language|langue des signes|prononciation|pronunciation|morocc|maroc|\bwar\b|guerre|cease|protest|manifestation|\bmarch\b|\bmarche\b|venezuel|nanotub|filtro|hepa", re.I)


def commons_clips(requetes, dossier: Path, n: int = 2) -> list:
    """Vraies vidéos libres de Wikimedia Commons (webm/ogv, CC0, domaine public, CC BY, CC BY-SA) sur l'Algérie : lieux, danses, musique.
    Retourne [{fichier, credit, url}]. Jamais bloquant."""
    requetes = [requetes] if isinstance(requetes, str) else list(requetes or [])
    sortie, vues = [], set()
    dossier.mkdir(parents=True, exist_ok=True)
    for q in requetes:
        if len(sortie) >= n:
            break
        try:
            r = commons_get({
                "action": "query", "generator": "search", "gsrsearch": q + " filetype:video", "gsrnamespace": 6, "gsrlimit": 15,
                "prop": "imageinfo", "iiprop": "url|extmetadata|size|mime|mediatype", "format": "json"})
            pages = (r.json().get("query") or {}).get("pages", {})
        except Exception as ex:
            X.journal(f"clips Commons indisponibles ({type(ex).__name__})")
            continue
        for p in sorted(pages.values(), key=lambda p: p.get("index", 0)):
            if len(sortie) >= n:
                break
            ii = (p.get("imageinfo") or [{}])[0]
            meta = ii.get("extmetadata", {})
            licence = (meta.get("LicenseShortName", {}).get("value") or "").strip()
            ctx = " ".join([p.get("title", ""), re.sub(r"<[^>]+>", " ", meta.get("ImageDescription", {}).get("value") or ""), re.sub(r"<[^>]+>", " ", meta.get("Categories", {}).get("value") or "")])
            if (not CLIP_OK.search(ctx) or CLIP_KO.search(ctx) or not LICENCE_OK.search(licence) or ii.get("mediatype") != "VIDEO" or ii.get("url") in vues
                    or TITRE_KO.search(p.get("title", "")) or ii.get("size", 0) > 30 * (1 << 20) or ii.get("size", 0) < 100_000):
                continue
            vues.add(ii.get("url"))
            f = dossier / f"cc{len(sortie)}{Path(ii['url']).suffix or '.webm'}"
            try:
                with requests.get(ii["url"], stream=True, timeout=120, headers=UA) as rr:
                    rr.raise_for_status()
                    with open(f, "wb") as fh:
                        for bloc in rr.iter_content(1 << 20):
                            fh.write(bloc)
                if X.duree(f) < 2.0:
                    continue
            except Exception as ex:
                X.journal(f"clip Commons ignoré ({type(ex).__name__})")
                continue
            auteur = " ".join(re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value") or "").split())[:40] or "auteur inconnu"
            sortie.append({"fichier": f, "url": ii.get("descriptionurl", ""), "credit": f"Vidéo : {auteur} · {licence} · Wikimedia Commons"})
    X.journal(f"clips Commons retenus : {len(sortie)}")
    return sortie


def fond_photo(photo: dict) -> Image.Image:
    img = photo["img"]
    k = max(W / img.width, H / img.height)
    img = img.resize((int(img.width * k) + 1, int(img.height * k) + 1), Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((x, y, x + W, y + H))
    return ImageEnhance.Brightness(img).enhance(0.42)


def texte_centre(d, texte, y, taille, couleur, largeur_max=900, grasse=True, interligne=1.15):
    f = X.police(taille, grasse)
    lignes, cur = [], ""
    for mot in texte.split():
        t = (cur + " " + mot).strip()
        if d.textlength(arabe(t), font=f) <= largeur_max:
            cur = t
        else:
            lignes.append(cur)
            cur = mot
    lignes.append(cur)
    for l in lignes:
        l = arabe(l)
        w = d.textlength(l, font=f)
        d.text(((W - w) / 2, y), l, font=f, fill=couleur)
        y += int(taille * interligne)
    return y


def carte(i: int, total: int, scene: dict, e: dict, photo: dict = None, calque: str = "") -> Image.Image:
    rubrique = etiquette(e["rubrique"]).upper()
    if calque:                      # fond vidéo : calque transparent assombri, le texte est posé dessus
        img = Image.new("RGBA", (W, H), (0, 0, 0, 105))
    else:
        img = fond_photo(photo) if photo else Image.new("RGB", (W, H), NUIT)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 26], fill=VERT)
    d.rectangle([0, 26, W, 40], fill=BLANC)
    d.rectangle([0, 40, W, 54], fill=ROUGE)
    texte_centre(d, rubrique, 150, 46, (200, 200, 195))
    d.line([(390, 225), (690, 225)], fill=ROUGE, width=6)
    if i == 0 and e.get("nom"):
        y = texte_centre(d, e["nom"].upper(), 600, 110, BLANC, largeur_max=900)
        texte_centre(d, e["badge"], y + 30, 44, (255, 210, 90), grasse=False)
    elif i == 0:
        y = texte_centre(d, f"{int(e['mmjj'].split('-')[1])} {MOIS_L[LANGUE][int(e['mmjj'].split('-')[0]) - 1].upper()}", 560, 120, BLANC)
        texte_centre(d, str(e["annee"]), y + 10, 220, ROUGE)
    else:
        texte_centre(d, scene["carte"].upper(), 640, 96, BLANC, largeur_max=860)
    for k in range(total):
        x = 540 - (total * 44) // 2 + k * 44 + 22
        d.ellipse([x - 9, 1640, x + 9, 1658], fill=ROUGE if k == i else (70, 80, 75))
    if calque:
        legende = (e["photo_legende"] + " — ") if e.get("photo_legende") else ""
        texte_centre(d, legende + calque, 1705 if legende else 1730, 28, (200, 200, 195), largeur_max=980, grasse=False)
    elif photo:
        legende = (e["photo_legende"] + " — ") if e.get("photo_legende") else ""
        texte_centre(d, legende + photo["credit"], 1705 if legende else 1730, 28, (200, 200, 195), largeur_max=980, grasse=False)
    texte_centre(d, "FLASH CULTURE · @bastaps", 1790, 36, (150, 155, 150), grasse=False)
    return img


def ass(mots_par_scene: list, sortie: Path):
    def ts(s):
        return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"
    lignes = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
              "[V4+ Styles]",
              "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
              "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
              "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
              f"Style: S,{X.police_ass()},62,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,4,1.5,2,70,70,595,1",
              "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for mots, decal in mots_par_scene:
        blocs = [mots[i:i + 4] for i in range(0, len(mots), 4)]
        for b, bloc in enumerate(blocs):
            fin_bloc = blocs[b + 1][0]["debut"] if b + 1 < len(blocs) else bloc[-1]["fin"] + 0.3
            for k, m in enumerate(bloc):
                debut = m["debut"]
                fin = bloc[k + 1]["debut"] if k + 1 < len(bloc) else fin_bloc
                txt = " ".join((r"{\c&H00D4FF&}" + x["mot"] + r"{\c&HFFFFFF&}") if j == k else x["mot"]
                               for j, x in enumerate(bloc))
                lignes.append(f"Dialogue: 0,{ts(debut + decal)},{ts(fin + decal)},S,,0,0,0,,{txt}")
    sortie.write_text("\n".join(lignes), encoding="utf-8")


TAGLINES = {"fr": "Culture, patrimoine et histoire de l'Algérie", "en": "Culture, heritage and history of Algeria",
            "ar": "ثقافة وتراث وتاريخ الجزائر", "dz": "ثقافة وتراث وتاريخ الجزائر"}
MARGE = 0.6
LIENS = {"mosaic": "▶️ YouTube : https://www.youtube.com/@algerianmosaic\n🎵 TikTok : https://www.tiktok.com/@bastaps\n👍 Facebook : https://www.facebook.com/algerianmosaic",
         "babdjdid": "▶️ YouTube : https://www.youtube.com/@BabDjdid"}


def canal_de(rubrique: str) -> str:
    return "babdjdid" if rubrique.startswith("bab") else "mosaic"


def un_clip(requete: str, dossier: Path):
    """Un clip vertical libre (Pexels puis Pixabay) pour la requête anglaise d'une scène, ou None."""
    try:
        c = clips_video([requete], dossier, 1)
        return c[0] if c else None
    except Exception as ex:
        X.journal(f"clip ignoré ({type(ex).__name__})")
        return None


DATEES = ("algerie", "monde", "actualite")        # seules ces rubriques affichent une date ; les sujets permanents n'en ont pas


def date_affichee(rubrique: str) -> str:
    return date_du_jour() if rubrique in DATEES else ""


def date_du_jour() -> str:
    n = aujourdhui_alger()
    return f"{n.day} {MOIS_L[LANGUE][n.month - 1]} {n.year}"


def produire(e: dict, dossier: Path, voix: str = "") -> Path:
    import flash_habillage as FH
    canal = canal_de(e["rubrique"])
    FH.CANAL["v"] = canal
    global EXCLURE_PERSONNES
    EXCLURE_PERSONNES = bool(e.get("sans_personnes"))
    dossier.mkdir(parents=True, exist_ok=True)
    red = rediger(e)
    if LANGUE != "fr" and e.get("nom") and red.get("nom"):      # nom et badge du sujet dans la langue de la vidéo
        badge = red.get("badge") or ""
        if not badge or badge == e.get("badge", ""):
            r = appeler_gemini(f"Traduis en {LANGUES[LANGUE]}, sans commentaire ni guillemets : {e.get('badge', '')}", json_mode=False, temperature=0)
            badge = (r or "").strip().strip('"«» ') if isinstance(r, str) else ""
        e = dict(e, nom=red["nom"], badge=badge or e.get("badge", ""))
    scenes = red["scenes"]
    X.journal("texte : " + " | ".join(s["texte"] for s in scenes))
    # ── illustrations : photos libres (Commons, Pexels, Pixabay) + un clip vidéo par scène d'après les requêtes de la rédaction
    requetes = list(e.get("recherche_image") or []) if isinstance(e.get("recherche_image"), list) else [e.get("recherche_image", "")]
    requetes += [f"{e['nom']} Algérie", e["nom"]] if e.get("nom") else [f"{e['titre']}"]
    requetes = [q for q in dict.fromkeys(requetes) if q]
    photos = commons_images(requetes, len(scenes))               # vraies photos du lieu (Wikimedia Commons) en priorité
    if len(photos) < 2 and not EXCLURE_PERSONNES:                  # complément seulement si Commons est pauvre (jamais pour une fiche sans personnes)
        photos += pexels_images(requetes, 3 - len(photos))
    if len(photos) < 2 and not EXCLURE_PERSONNES:
        photos += pixabay_images(requetes, 3 - len(photos))
    clips = [None] * len(scenes)
    vrais_clips = [] if (e.get("sans_clips") or not CLIPS_COMMONS) else commons_clips(requetes, dossier / "cc", 2)          # vraies vidéos de l'Algérie (Commons) : une scène sur deux quand elles existent
    for i, q in enumerate((red.get("videos") or [])[:len(scenes)]):
        if i >= len(photos):                                       # clip d'ambiance seulement pour les scènes sans photo
            clips[i] = un_clip(q, dossier / f"clip{i}")
    # ── voix : même fournisseur sur toute la vidéo, contrôlée par transcription, repères de mots exacts
    vs = V.synth_serie([s["texte"] for s in scenes], LANGUE, dossier, voix)
    fournisseurs = sorted({x["fournisseur"] for x in vs})
    # ── plans : un par scène, coupés sur les phrases (photo d'abord, puis clips)
    durees = [x["duree"] + PAUSE for x in vs]
    debuts = [sum(durees[:i]) for i in range(len(durees))]
    d_voix = sum(durees)
    d_corps = d_voix + MARGE + 0.3                         # 0,3 s absorbées par le fondu d'entrée (comme les flashs)
    bornes = [0.0] + [debuts[i] + 0.15 for i in range(1, len(durees))] + [d_corps]
    plans, scenes_mots, voix_wavs, utilises = [], [], [], []
    for i, (sc, v) in enumerate(zip(scenes, vs)):
        f = dossier / f"plan{i}.mp4"
        a, b2 = bornes[i], bornes[i + 1]
        if i % 2 == 1 and vrais_clips:
            vc = vrais_clips.pop(0)
            clips[i] = vc                                  # pour la liste des crédits (légende)
            FH.plan_clip(vc["fichier"], b2 - a, f)
            credit = vc["credit"]
            utilises.append(("clip", i))
        elif i < len(photos):
            FH.plan_photo(photos[i]["img"], b2 - a, f, e["id"] + str(i))
            credit = photos[i]["credit"]
            utilises.append(("photo", i))
        elif clips[i]:
            FH.plan_clip(clips[i]["fichier"], b2 - a, f)
            credit = clips[i]["credit"]
            utilises.append(("clip", i))
        elif photos:
            k = i % len(photos)
            FH.plan_photo(photos[k]["img"], b2 - a, f, e["id"] + str(i))
            credit = photos[k]["credit"]
            utilises.append(("photo", k))
        else:
            FH.plan_marque(b2 - a, f, e["id"] + str(i))
            credit = ""
        if e.get("photo_legende") and credit:
            credit = e["photo_legende"] + " — " + credit
        plans.append({"fichier": f, "debut": a, "duree": b2 - a, "credit": credit})
        scenes_mots.append((v["mots"], debuts[i]))
        wav = dossier / f"vp{i}.wav"
        X.ffmpeg("-i", v["fichier"], "-af", f"apad=pad_dur={PAUSE}", "-ar", 44100, "-ac", 2, wav)
        voix_wavs.append(wav)
    (dossier / "a.txt").write_text("".join(f"file '{w.name}'\n" for w in voix_wavs), encoding="utf-8")
    X.ffmpeg("-f", "concat", "-safe", 0, "-i", "a.txt", "-c", "copy", "voix_brute.wav", cwd=dossier)
    X.ffmpeg("-i", dossier / "voix_brute.wav", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", 44100, "-ac", 2, dossier / "voix.wav")
    titre = red.get("titre") or e["titre"][:55]
    corps = dossier / "corps.mp4"
    FH.monter_corps(plans, d_corps, titre, etiquette(e["rubrique"]), date_affichee(e["rubrique"]), "Flash Culture", scenes_mots, dossier, corps)
    intro = X.sequence_animee(lambda t: FH.intro(t, "Flash Culture", etiquette(e["rubrique"]), date_affichee(e["rubrique"])), X.INTRO, dossier, "intro")
    fin = X.sequence_animee(lambda t: FH.fin(t, TAGLINES[LANGUE], {"fr": "Abonne-toi", "en": "Subscribe", "ar": "اشترك", "dz": "اشترك"}[LANGUE]), X.FIN, dossier, "fin")
    total = round(X.INTRO + d_corps + X.FIN - 0.6, 2)
    sortie = dossier / "flash-culture.mp4"
    X.mixer_et_assembler(intro, corps, fin, dossier / "voix.wav", total, sortie)
    ph_util = [photos[k] for kind, k in utilises if kind == "photo"]
    cl_util = [clips[k] for kind, k in utilises if kind == "clip"]
    meta = {
        "rubrique": RUBRIQUES[e["rubrique"]], "id": e["id"], "titre": f"{etiquette(e['rubrique'])} · {e['titre']}",
        "date_evenement": date_longue(e), "sensible": bool(e.get("sensible")),
        "duree_s": round(total, 1), "source": e["source"],
        "legende": f"{red['legende']}\n\nSource : {e['source']['nom']}.\n" + "".join(
            f"{ph['credit']} — {ph['url']}\n" for ph in ph_util) + "".join(f"{c['credit']} — {c['url']}\n" for c in cl_util) + f"\n{LIENS[canal]}\n\n{HASHTAGS[e['rubrique']]}",
        "photos": [{"auteur": ph["auteur"], "licence": ph["licence"], "url": ph["url"]} for ph in ph_util],
        "clips": [{"credit": c["credit"], "url": c["url"]} for c in cl_util],
        "photo_legende": e.get("photo_legende", ""),
        "contenu_ia": True, "statut": "a_approuver" if (e["rubrique"] == "promotion" or e.get("sensible")) else "pret",
        "creneau": CRENEAU, "langue": LANGUE, "voix": fournisseurs,
        "qualite_voix": [round(x.get("score", 1.0), 2) for x in vs],
        "texte": [s["texte"] for s in scenes],
    }
    (dossier / "flash-culture.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    for p in dossier.glob("*"):
        if p.name not in ("flash-culture.mp4", "flash-culture.json"):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    return sortie


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id")
    ap.add_argument("--rubrique", choices=list(RUBRIQUES), help="forcer la rubrique (sinon : grille de la semaine)")
    ap.add_argument("--date", help="MM-JJ (sinon : aujourd'hui, heure d'Alger)")
    ap.add_argument("--langue", choices=list(LANGUES), default="fr", help="langue de la vidéo (texte + voix)")
    ap.add_argument("--voix", default="", help="identifiant d'une voix validée (sinon : voix par défaut de la langue)")
    ap.add_argument("--creneau", choices=["matin", "apres-midi", "soir"], help="créneau du jour (3 par jour) : choisit le sujet intelligemment")
    ap.add_argument("--promotion", help="adresse d'une page officielle à promouvoir (approbation obligatoire)")
    ap.add_argument("--nom", default="", help="nom du lieu/événement pour --promotion")
    ap.add_argument("--sortie", default="culture-out")
    a = ap.parse_args()
    global LANGUE, CRENEAU
    LANGUE = a.langue
    CRENEAU = a.creneau or ""
    if a.promotion:
        e = promotion(a.promotion, a.nom or "À ne pas manquer")
    elif a.creneau and not a.id:
        e, _ = choisir_creneau(a.creneau, a.date or "")
    else:
        e, _ = choisir(a.id, a.rubrique or "", a.date or "")
    if not e:
        X.journal("aucune entrée d'éphéméride pour cette date : rien à produire")
        sys.exit(3)
    out = produire(e, Path(a.sortie).resolve(), a.voix)
    X.journal(f"terminé : {out}")


if __name__ == "__main__":
    main()
