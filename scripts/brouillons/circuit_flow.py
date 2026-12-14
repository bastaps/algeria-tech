"""Circuit « article vidéo » : choix de l'info → rédaction IA → vidéo Google Flow → carte interactive
→ brouillon + notification ntfy avec boutons (Une / 2e position / Brève).

Tourne sur le PC (Hub Smart Ingest :3000 + Article Interactif :5000, lancés au besoin).
L'étape Google Flow n'a pas d'API : elle est pilotée dans Chrome (voir RUNBOOK_FLOW.md).

    python circuit_flow.py choisir --slot matin|midi|soir
    python circuit_flow.py finaliser <ident> <clip.mp4|none> [--sans-push]
    python circuit_flow.py alerte "<message>"

Créneaux : matin = revue de presse ; midi et soir = flux RSS + réseaux sociaux (repli : revue de presse).
Codes de sortie : 0 ok · 2 rien de neuf · 3 créneau déjà fait aujourd'hui · 1 erreur.
Le choix des boutons ntfy est lu par le workflow GitHub « brouillons-publier » (publier_choix.py) ;
sans choix au bout de DELAI_DEFAUT_MIN minutes, l'article part À LA UNE (position 1).
"""
import argparse
import datetime
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import habillage_flow as H  # noqa: E402  (titre incrusté proprement sur les clips Flow)
import video_cloud as VC  # noqa: E402  (vidéo de repli titre + voix off sans Flow)
import redaction as R  # noqa: E402  (format éditorial commun : À retenir, tableau, sources officielles, vidéo pertinente)
import dedup as D  # noqa: E402  (anti-doublons : même fait déjà publié, en brouillon, ou produit par l'autre circuit)
import officiels as O  # noqa: E402  (communiqués publiés par les entreprises / institutions : source prioritaire)
import perimetre as P  # noqa: E402  (périmètre éditorial : offres des seuls opérateurs algériens ; étrangers seulement s'ils innovent)
import scoops as S  # noqa: E402  (recherche IA d'informations de première main : sites officiels, pages Facebook)
RACINE = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("CIRCUIT_FLOW_DIR", r"E:\MonStudioIA\circuit-flow"))
HISTORIQUE = WORK / "historique.json"
HUB, AI = "http://localhost:3000", "http://localhost:5000"
SITE = "https://algeria-tech.pages.dev"
NTFY_FICHIER = Path(r"E:\01-flash-infos\flash_auto\ntfy_canal.txt")
CATEGORIES = ["Algérie", "Télécoms", "Mobile", "Startups", "IA", "Fintech", "Innovation", "Monde", "Entreprises"]
SLOTS = ("matin", "midi", "soir")
DELAI_DEFAUT_MIN = 5   # décision de l'utilisateur (2026-11-27) : publication automatique si aucun choix ntfy sous 5 min

# Liste de suivi (marques, opérateurs, institutions, événements TIC) : bonus de score
SUIVI = re.compile(r"huawei|ericsson|samsung|\blg\b|nokia|zte|ooredoo|mobilis|djezzy|alg[ée]rie t[ée]l[ée]com|"
                   r"alg[ée]rie poste|ministre de la poste|mptn|arpce|ministère de la poste|"
                   r"startup|salon|forum|conf[ée]rence|hackathon|\bcyber|5g|fibre|data ?center|intelligence artificielle", re.I)
TECH = re.compile(r"t[ée]l[ée]com|mobile|internet|num[ée]rique|\bia\b|intelligence artificielle|cyber|r[ée]seau|"
                  r"fibre|5g|4g|satellite|startup|logiciel|application|plateforme|donn[ée]es|cloud|digital", re.I)

PROMPT_FLOW = ("Anime cette image en une vidéo de 8 secondes au format 16:9. Lent travelling avant cinématographique ; "
               "mouvements naturels et discrets des personnes et des objets visibles, légers mouvements de la lumière et "
               "de l'arrière-plan. Garde identiques les visages, les vêtements, les écrans, les textes et le décor de "
               "l'image. Ambiance sonore naturelle et discrète. Aucun texte ajouté, aucun logo, aucune nouvelle personne.")


def log(m):
    print(f"[circuit] {m}", flush=True)


def lire(chemin, defaut):
    try:
        return json.loads(Path(chemin).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaut


def historique():
    return lire(HISTORIQUE, [])


def sauver_historique(h):
    WORK.mkdir(parents=True, exist_ok=True)
    HISTORIQUE.write_text(json.dumps(h[-300:], ensure_ascii=False, indent=1), encoding="utf-8")


def maintenant_alger():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=1)


def aujourd_hui():
    return maintenant_alger().strftime("%Y-%m-%d")


# ── Serveurs locaux ─────────────────────────────────────────────────────────
def repond(url):
    try:
        return requests.get(url, timeout=4).status_code < 500
    except requests.RequestException:
        return False


def lancer(cmd, cwd, journal_sortie=None):
    # journal_sortie : fichier (hors dépôt) qui garde la sortie du serveur, pour diagnostiquer les pannes (ex. repli IA)
    sortie = subprocess.DEVNULL
    if journal_sortie:
        Path(journal_sortie).parent.mkdir(parents=True, exist_ok=True)
        sortie = open(journal_sortie, "ab")
    subprocess.Popen(cmd, cwd=cwd, creationflags=0x00000008 | 0x08000000,  # DETACHED_PROCESS | CREATE_NO_WINDOW
                     stdout=sortie, stderr=subprocess.STDOUT if journal_sortie else subprocess.DEVNULL, stdin=subprocess.DEVNULL)


def serveurs():
    if not repond(HUB):
        log("démarrage du Hub (port 3000)…")
        lancer(["node", "server.js"], str(RACINE), r"E:\MonStudioIA\circuit-flow\hub.log")
    if not repond(AI):
        log("démarrage d'Article Interactif (port 5000)…")
        lancer([sys.executable, "app.py"], str(RACINE / "article-interactif"))
    for _ in range(40):
        if repond(HUB) and repond(AI):
            return
        time.sleep(2)
    raise RuntimeError("Hub (3000) ou Article Interactif (5000) ne répondent pas")


# ── 1. Choix de l'info ──────────────────────────────────────────────────────
def charger_revue():
    try:
        r = requests.get(f"{SITE}/revue_presse.json", timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception:
        return lire(RACINE / "revue_presse.json", {})


def deja_vus():
    vus = {h.get("url") for h in historique()}
    try:
        for a in requests.get(f"{SITE}/articles-list.json", timeout=20).json()[:400]:
            vus.add(a.get("source"))
    except Exception:
        for a in lire(RACINE / "articles-list.json", [])[:400]:
            vus.add(a.get("source"))
    return vus


def arbitre_ia(titre_a, extrait_a, titre_b, extrait_b):
    """Avis de l'IA sur un cas limite : les deux textes rapportent-ils LE MÊME fait ? (None si l'IA ne répond pas)."""
    rep = R.appeler_gemini(
        f"Deux articles de presse.\nA : « {titre_a} » — {str(extrait_a)[:260]}\nB : « {titre_b} » — {str(extrait_b)[:260]}\n"
        "Rapportent-ils LE MÊME fait précis (même annonce, même événement, même sujet), même avec des mots différents ? "
        "Un simple lien (même entreprise, même thème général) ne suffit pas.\n"
        'Réponds UNIQUEMENT par un JSON : {"meme_fait": true|false}', temperature=0)
    return bool(rep.get("meme_fait")) if isinstance(rep, dict) and "meme_fait" in rep else None


def contexte_dedup(h):
    """Articles récents + brouillons en attente (lus sur GitHub, pas sur le dépôt local qui peut avoir du retard) + historique du PC."""
    return D.contexte(RACINE, h)


def registre_distant():
    """Registre des créneaux lu directement sur GitHub (pages.dev n'est à jour qu'après le déploiement : le PC refaisait un
    créneau que le cloud venait de produire)."""
    try:
        r = requests.get(f"https://api.github.com/repos/{D.DEPOT}/contents/data/circuit-slots.json", timeout=20,
                         headers={"Accept": "application/vnd.github.raw", "User-Agent": "algeria-tech-circuit"})
        r.raise_for_status()
        return r.json()
    except Exception:  # noqa: BLE001
        try:
            return requests.get(f"{SITE}/data/circuit-slots.json", timeout=15).json()
        except Exception:  # noqa: BLE001
            return {}


def candidats_scoops():
    """Informations de première main trouvées par l'IA ; les publications Facebook illisibles sont signalées par ntfy (une seule fois)."""
    cands, pistes, nouveau, data = S.candidats_du_jour(None)   # une seule recherche par jour (PC + cloud) : résultats lus sur GitHub
    if nouveau and data:   # recherche faite ici : copie locale, déposée sur GitHub avec le prochain brouillon (voir deposer)
        WORK.mkdir(parents=True, exist_ok=True)
        (WORK / "scoops-jour.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    deja = set(lire(WORK / "pistes.json", []))
    for p in pistes:
        if p["url"] in deja:
            continue
        deja.add(p["url"])
        notifier(f"Piste Facebook à vérifier : {p['source']}",
                 f"{p['titre']}\n{p['url']}\n(Publication officielle non lisible automatiquement : "
                 "collez son texte dans Smart Ingest PRO pour en faire un article.)", tags="mag", clic=p["url"])
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "pistes.json").write_text(json.dumps(sorted(deja)[-200:], ensure_ascii=False), encoding="utf-8")
    return cands


def candidats_tous(slot, scoops=None):
    """Tous les candidats (scoops IA, communiqués officiels, revue de presse, flux, réseaux) triés du meilleur au moins bon."""
    out = []
    for nom, fab in (("scoops", scoops or candidats_scoops), ("officiels", O.candidats_officiels), ("revue", candidats_revue), ("flux", candidats_flux)):
        try:
            lot = fab()
        except Exception as e:  # noqa: BLE001 — une source en panne ne bloque pas les autres
            log(f"  {nom} indisponible ({type(e).__name__}) : {e}")
            continue
        out += lot[:25]
    vus, uniques = set(), []
    for c in sorted(out, key=lambda c: -c["score"]):
        if c.get("origine") in ("rss", "revue", "social") and (P.hors_perimetre(c["titre"], "", c.get("url") or "")[0] or P.non_tic_evident(c["titre"])):
            continue   # sport, électroménager, offres étrangères, santé, politique, banque… : écartés avant même d'être classés
        if c.get("url") and c["url"] not in vus:
            vus.add(c["url"])
            uniques.append(c)
    log("candidats : " + " | ".join(f"{c['score']:.0f} {c['origine']} {c['titre'][:40]}" for c in uniques[:6]))
    return uniques


def candidats_revue():
    out = []
    for a in charger_revue().get("articles", []):
        titre = re.sub(r"<[^>]+>", " ", a.get("titre", "")).strip()
        texte = f"{titre} {a.get('resume', '')}"
        # Algérie d'abord, toujours : toute info algérienne (300+) passe avant toute info internationale (100+)
        s = (300 if a.get("pays") == "DZ" else 100) + 10 * min(3, len(TECH.findall(texte))) + 25 * bool(SUIVI.search(texte))             + 60 * bool(NATIONAL.search(titre))
        s += 10 if str(a.get("date", ""))[:10] == aujourd_hui() else 0
        if not TECH.search(texte) and not SUIVI.search(texte):
            s -= 60  # « que du tech » : sans lien avec le numérique, on ne retient pas
        out.append({"score": s, "titre": titre, "url": a.get("url"), "source": a.get("source", ""),
                    "pays": a.get("pays", ""), "origine": "revue"})
    out.sort(key=lambda c: -c["score"])
    return out


NATIONAL = re.compile(r"mobilis|djezzy|ooredoo|alg[ée]rie t[ée]l[ée]com|alg[ée]rie poste|\bat satellite|arpce|\bmptn?\b|minist[èe]re de la poste|"
                      r"\banpt\b|alg[ée]rie satellite|minist[èe]re de l.[ée]conomie de la connaissance", re.I)
_APS_ITEMS = []   # articles APS vus dans la collecte : source crédible de repli quand l'origine d'une info est introuvable


def aps_pour(titre, url=""):
    """Article APS qui traite du même fait que `titre` ({nom, url}) ou None (l'APS est la source de repli, après le site et la page Facebook)."""
    if "aps.dz" in (url or ""):
        return None
    meilleur = None
    for x in _APS_ITEMS:
        r = D.ressemblance(titre, x["titre"])
        if r >= 0.25 and D.entites(titre) & D.entites(x["titre"]) and (not meilleur or r > meilleur[0]):
            meilleur = (r, x)
    return {"nom": "APS", "url": meilleur[1]["url"]} if meilleur else None


def candidats_flux():
    """Flux RSS + veille réseaux sociaux. RÈGLE DE L'ÉDITEUR : l'Algérie d'abord, toujours ; l'international seulement s'il n'y a rien d'algérien.
    (Avant 2026-11-01, le filtre de l'express exigeait un domaine .dz : les infos d'Algérie360, Algérie Éco, NTIC… étaient écartées et le circuit
    se rabattait sur l'international, d'où un jeu mobile en Une un jour où l'APS publiait une info Mobilis.)
    Barème : Algérie 300+ (opérateur / institution nationale : +60), international 100+."""
    out = []
    try:
        sys.path.insert(0, str(RACINE / "scripts" / "express"))
        from filtre_editorial import analyser, nettoyer_titre
        from sources import collecter
        arts = collecter(max_age_h=24, journal=lambda m: None)
        _APS_ITEMS.clear()
        maintenant = time.time()
        for a in arts:
            titre = nettoyer_titre(a.get("title", ""))
            if "aps.dz" in (a.get("url") or ""):
                _APS_ITEMS.append({"titre": titre, "url": a["url"]})
            f = analyser({**a, "title": titre})
            if f["decision"] == "rejeter" or not a.get("url"):
                continue
            dz = f["pays"] == "DZ"
            if not dz and f["decision"] != "ambigu":
                continue
            heures = max(0.0, (maintenant - float(a.get("ts") or maintenant)) / 3600)
            score = (300 if dz else 100) + 20 * (f["decision"] == "garder") + 60 * bool(NATIONAL.search(titre)) + max(0.0, 24 - heures)
            out.append({"score": round(score, 1), "titre": titre, "url": a["url"], "source": a.get("source", ""),
                        "pays": f["pays"], "origine": "rss"})
    except Exception as e:
        log(f"flux RSS indisponibles ({type(e).__name__}) : {e}")
    limite = datetime.datetime.utcnow() - datetime.timedelta(days=4)
    for p in lire(RACINE / "tic_social.json", {}).get("posts", []):
        if p.get("category") not in ("Opérateurs", "Équipementiers", "Ministère", "Infrastructure"):
            continue
        if "news.google.com" in (p.get("url") or ""):
            continue  # redirection opaque : pas de texte exploitable
        try:
            d = datetime.datetime.fromisoformat(str(p.get("date")).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            continue
        if d < limite:
            continue
        brut = p.get("text", "")
        if isinstance(brut, str) and brut.lstrip().startswith("{"):
            try:
                import ast
                brut = ast.literal_eval(brut)
            except (ValueError, SyntaxError):
                pass
        if isinstance(brut, dict):
            brut = brut.get("fr") or brut.get("en") or brut.get("ar") or ""
        txt = re.sub(r"\s+", " ", str(brut))[:200]
        if len(txt) < 20:
            continue
        out.append({"score": 340 + 25 * bool(SUIVI.search(txt)), "titre": txt, "url": p["url"],
                    "source": p.get("source_short", ""), "pays": "DZ", "origine": "social"})
    out.sort(key=lambda c: -c["score"])
    return out


def telecharger_image(url):
    """Image de l'article, recadrée en 16:9 (haut favorisé), 1672 px max, JPEG. None si inexploitable."""
    from PIL import Image
    try:
        r = requests.get(url, timeout=40, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/125 Safari/537.36",
                                                   "Referer": url.split("/wp-content")[0] + "/"})
        img = Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception:
        return None
    if img.width < 800 or img.height < 450:
        return None
    h169 = round(img.width * 9 / 16)
    if h169 <= img.height:  # trop haute : on rogne en hauteur
        y = int((img.height - h169) * 0.3)
        img = img.crop((0, y, img.width, y + h169))
    else:  # trop large : on rogne en largeur
        w169 = round(img.height * 16 / 9)
        x = (img.width - w169) // 2
        img = img.crop((x, 0, x + w169, img.height))
    if img.width > 1672:
        img = img.resize((1672, 941))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def weserv(url_image):
    sans = re.sub(r"^https?://", "", url_image)
    return ("https://images.weserv.nl/?url=" + requests.utils.quote(sans, safe="/:") +
            "&w=1672&h=941&fit=cover&a=attention&output=jpg&q=90")


def choisir(slot):
    h = historique()
    def fait(x):
        """Créneau réellement produit (ou en cours depuis moins de 3 h). Les essais à blanc et échecs ne comptent pas."""
        if x.get("jour") != aujourd_hui() or x.get("slot") != slot:
            return False
        if x.get("etat") == "brouillon":
            return True
        try:
            return x.get("etat") == "prepare" and time.time() * 1000 - int(x.get("ident", 0)) < 3 * 3600 * 1000
        except ValueError:
            return False
    if not os.environ.get("CIRCUIT_FORCE") and any(fait(x) for x in h):
        log(f"créneau « {slot} » déjà fait aujourd'hui")
        return 3
    reg = registre_distant()  # le repli cloud a-t-il déjà produit ce créneau ? (lu sur GitHub : à jour dès son dépôt)
    if reg.get(aujourd_hui(), {}).get(slot) and not os.environ.get("CIRCUIT_FORCE"):
        log(f"créneau « {slot} » déjà produit aujourd'hui ({reg[aujourd_hui()][slot]})")
        return 3
    serveurs()
    ctx = contexte_dedup(h)
    # Règle éditoriale (2026-11-01) : UNE seule liste, triée par score — toute info algérienne (scoop 520, communiqué officiel 480, presse /
    # réseaux 300+) passe avant toute info internationale (150 maximum). L'international n'est choisi que s'il n'y a rien d'algérien de lisible.
    listes = (lambda: candidats_tous(slot),)
    for fabrique in listes:
        for c in fabrique()[:40]:
            if not c["url"]:
                continue
            doublon, pourquoi, _ = D.trouver_doublon(c["titre"], c["url"], "", ctx, arbitre=arbitre_ia)
            if doublon:
                log(f"  doublon écarté : {c['titre'][:60]} — {pourquoi}")
                continue
            try:
                f = requests.post(f"{HUB}/api/fetch-url", json={"url": c["url"]}, timeout=60).json()
            except Exception as e:
                log(f"  lecture impossible ({type(e).__name__}) : {c['titre'][:60]}")
                continue
            texte, image = (f.get("text") or "").strip(), f.get("image") or ""
            if c.get("origine") not in ("officiel", "scoop"):
                # règle éditoriale : aller à la source primaire (site officiel, puis page Facebook officielle) avant de rédiger depuis un relais
                prim = R.aller_a_la_source(c["titre"], texte or c.get("resume", ""), c["url"], c["source"])
                if prim:
                    log(f"  source primaire retrouvée : {prim['nom']} — {prim['url']} (relais écarté : {c['source']})")
                    texte, image = prim["texte"], prim["image"]
                    f = dict(f, title=c["titre"])
                    c = dict(c, url=prim["url"], source=prim["nom"], origine="officiel", url_relais=c["url"])
            if len(texte) < 400 or not image.startswith("http"):
                log(f"  ignoré (texte ou image manquant) : {c['titre'][:70]}")
                continue
            if c.get("origine") not in ("officiel", "scoop"):
                hs, pourquoi = P.hors_sujet(f.get("title") or c["titre"], texte)
                if hs:   # le sujet doit être TIC / mobile / télécoms / IA / numérique : sinon rien (ni rédaction, ni Flow)
                    log(f"  hors sujet écarté : {c['titre'][:70]} — {pourquoi}")
                    continue
                hp, pourquoi = P.hors_perimetre(f.get("title") or c["titre"], texte, c["url"])
                if not hp and P.douteux(c["titre"], texte):   # cas douteux (opérateur étranger cité) : avis de l'IA, sans avis on garde
                    avis = P.avis_ia(f.get("title") or c["titre"], texte[:400], lambda q: R.appeler_gemini(q, temperature=0))
                    if avis and not avis[0]:
                        hp, pourquoi = True, "avis IA : " + avis[1]
                if hp:
                    log(f"  hors périmètre écarté : {c['titre'][:70]} — {pourquoi}")
                    continue
            if D.perime(texte, jours=5):   # le flux / la page liste une source ancienne comme si elle était du jour
                log(f"  source périmée écartée : {c['titre'][:70]}")
                continue
            doublon, pourquoi, _ = D.trouver_doublon(f.get("title") or c["titre"], c["url"], texte[:400], ctx, arbitre=arbitre_ia)
            if doublon:   # le titre du flux et celui de la page peuvent différer : on revérifie avec le texte réellement lu
                log(f"  doublon écarté (après lecture) : {c['titre'][:60]} — {pourquoi}")
                continue
            jpg = telecharger_image(image)
            if not jpg:
                log(f"  ignoré (image inexploitable) : {c['titre'][:70]}")
                continue
            ident = str(int(time.time() * 1000))
            dossier = WORK / ident
            dossier.mkdir(parents=True, exist_ok=True)
            (dossier / "image.jpg").write_bytes(jpg)
            # politique vidéo : jamais d'animation de personnes réelles ; vidéo du média reprise telle quelle ; sinon image + texte
            # (illustre le titre, texte affiché et lu à voix haute) ou animation seule si l'image contient déjà du texte (voir redaction.py)
            try:
                html_page = requests.get(c["url"], timeout=25, headers=R.UA).text
            except requests.RequestException:
                html_page = ""
            titre_video = f.get("title") or c["titre"]
            if re.search(r"(\.\.\.|…)\s*$", titre_video.strip()) or len(titre_video) < len(c["titre"]) * 0.6:   # titre de page tronqué : on lit le titre complet
                titre_video = c["titre"]
            pol = R.politique_video(jpg, titre_video, texte[:500], html_page)
            video_ok, raison_video = pol["mode"] in R.VIDEO_MODES, pol["raison"]
            log(f"  vidéo « {pol['mode']} » : {raison_video}")
            job = {"ident": ident, "slot": slot, "article": {**{k: c[k] for k in ("titre", "url", "source", "pays", "origine", "score")},
                                                              "aps": aps_pour(c["titre"], c["url"])},
                   "titre_page": f.get("title", ""), "texte": texte, "image_source": image,
                   "image_weserv": weserv(image), "prompt_flow": pol["prompt"],
                   "video_mode": pol["mode"], "video_url": pol["video_url"],
                   "video_pertinente": video_ok, "raison_video": raison_video,
                   "dossier": str(dossier), "clip_attendu": str(dossier / "clip.mp4")}
            (dossier / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
            h.append({"jour": aujourd_hui(), "slot": slot, "ident": ident, "url": c["url"], "titre": c["titre"], "etat": "prepare"})
            sauver_historique(h)
            log(f"choisi [{slot}, {c['origine']}, score {c['score']}] : {c['titre'][:90]}")
            print(json.dumps({"ident": ident, "job": str(dossier / "job.json")}, ensure_ascii=False))
            return 0
    log("rien de neuf (aucune info avec texte et image exploitables)")
    return 2


# ── 2. Finalisation ─────────────────────────────────────────────────────────
def ntfy_canal():
    try:
        return NTFY_FICHIER.read_text(encoding="utf-8").strip()
    except OSError:
        return os.environ.get("NTFY_TOPIC", "")


def notifier(titre, message, tags="newspaper", clic=f"{SITE}/", actions=None, priorite=None):
    canal = ntfy_canal()
    if not canal:
        log("ntfy : canal introuvable")
        return
    entetes = {"Title": titre.encode("utf-8"), "Tags": tags, "Click": clic}
    if actions:
        entetes["Actions"] = actions.encode("utf-8")
    if priorite:
        entetes["Priority"] = str(priorite)
    try:
        requests.post(f"https://ntfy.sh/{canal}", data=message.encode("utf-8"), timeout=20, headers=entetes)
    except requests.RequestException as e:
        log(f"ntfy : {e}")


def actions_choix(ident, canal_choix):
    """Boutons ntfy : chaque bouton poste « <ident>:<choix> » sur le canal de réponse du brouillon."""
    def b(libelle, choix):
        return f"http, {libelle}, https://ntfy.sh/{canal_choix}, method=POST, body={ident}:{choix}, clear=true"
    return "; ".join([b("À la Une", "une"), b("2e position", "seconde"), b("Brève", "breve")])


def q(v):
    return str(v or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()


def points_essentiels(g):
    """« À retenir » (en-tête `aretenir`, points séparés par « | ») : les puces de la section « ## À retenir » de l'article ;
    à défaut, 3 phrases tirées de l'article rédigé (aucune invention)."""
    m = re.search(r"^#{1,3}\s*À retenir\s*$([\s\S]*?)(?=^#{1,3}\s|\Z)", g.get("contenu", ""), re.M | re.I)
    if m:
        puces = [re.sub(r"^[-*•]\s*", "", l).strip() for l in m.group(1).splitlines() if re.match(r"\s*[-*•]\s+\S", l)]
        if len(puces) >= 3:
            return R.champ_aretenir(puces[:5])
    phrases = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", f"{g['lead']} {g['contenu']}"))
    return R.champ_aretenir([p.strip() for p in phrases if 60 <= len(p) <= 230][:3])


def url_source_affichee(corps):
    """Adresse mise en avant dans la carte interactive (« Voir plus », partage) : la source OFFICIELLE de la section « Sources »,
    sinon le média cité à titre exceptionnel (APS, interview / exclusivité) ; « Source : Admin » → aucune. Jamais le site relais."""
    m = re.search(r"^- Source(?: officielle)? : \[[^\]]*\]\((https?://[^)\s]+)\)", str(corps), re.M)
    return m.group(1) if m else ""


def finaliser(ident, clip, sans_push):
    dossier = WORK / ident
    job = lire(dossier / "job.json", None)
    if not job:
        raise RuntimeError(f"job introuvable : {dossier}")
    avec_video = bool(clip) and clip.lower() != "none"
    if avec_video and job.get("video_mode", "aucune") not in R.VIDEO_MODES:
        log(f"clip ignoré : politique vidéo « {job.get('video_mode', 'aucune')} » ({job.get('raison_video', '')})")
        avec_video = False
    if avec_video:
        clip = Path(clip)
        sonde = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                                "-of", "json", str(clip)], capture_output=True, text=True)
        info = json.loads(sonde.stdout or "{}")
        if not any(s.get("codec_type") == "video" for s in info.get("streams", [])) or float(info.get("format", {}).get("duration", 0)) < 3:
            raise RuntimeError("clip Flow invalide (pas de vidéo ou trop court)")
        if job.get("video_mode") in ("image_texte", "sans_personnes") and not any(s.get("codec_type") == "audio" for s in info.get("streams", [])):
            # la vidéo « image + texte » existe pour que le texte soit LU à voix haute : sans piste audio, elle est hors sujet
            log("clip sans voix off : vidéo écartée (le brouillon est produit sans vidéo)")
            avec_video = False
    serveurs()
    # rédaction : moteur de Smart Ingest PRO, mode IA, style PRO étoffé
    # sourcing : site officiel de l'entité concernée (page réellement lue et vérifiée) avant le média relais
    direct = job["article"].get("origine") in ("officiel", "scoop")   # la page lue EST la publication de l'entreprise / institution
    src = R.resoudre_sources(job["titre_page"] or job["article"]["titre"], job["texte"], job["article"]["url"],
                             job["article"]["source"], origine_officielle=direct, aps=job["article"].get("aps"))
    officiels = src["officiels"]
    bloc_officiel = "".join(f"\n\nSOURCE OFFICIELLE — {o['nom']} ({o['url']}) :\n{o['extrait']}" for o in officiels if o.get("extrait"))
    corps_source = (f"{job['titre_page']}\n\n{job['texte']}{bloc_officiel}"
                    f"\n\nSource : {job['article']['source']} — {job['article']['url']}")
    g = {}
    for essai in range(3):   # IA saturée ou JSON invalide (500 du Hub) : jusqu'à 3 essais espacés avant de renoncer
        try:
            g = requests.post(f"{HUB}/api/smart-generate", json={"text": corps_source[:9000], "style": "pro",
                                                                  "source_url": job["article"]["url"]}, timeout=240).json()
        except (requests.RequestException, ValueError) as e:
            g = {"error": f"{type(e).__name__}"}
        if g.get("titre") and g.get("lead") and len(str(g.get("contenu", "")).split()) >= 150:
            break
        log(f"rédaction IA : essai {essai + 1}/3 sans résultat exploitable ({str(g.get('error', 'réponse incomplète'))[:120]})")
        if essai < 2:
            time.sleep(25)
    # mode IA uniquement : sans rédaction IA exploitable, le brouillon n'est PAS produit (jamais de repli heuristique)
    if not (g.get("titre") and g.get("lead") and len(str(g.get("contenu", "")).split()) >= 150):
        raise RuntimeError("rédaction IA insuffisante")
    # dernier contrôle anti-doublon sur l'article RÉDIGÉ (titre + extrait), avant tout dépôt : un autre média, l'autre circuit
    # (cloud) ou une saisie manuelle ont pu publier le même fait pendant la génération de la vidéo
    doublon, pourquoi, _ = D.trouver_doublon(g["titre"], job["article"]["url"], g["lead"], contexte_dedup(
        [x for x in historique() if x.get("ident") != ident]), arbitre=arbitre_ia)
    if doublon and job.get("autoriser_doublon"):
        # dérogation explicite de l'éditeur, posée à la main dans job.json (ex. article tiré du Journal officiel sur un sujet déjà
        # traité en brève : angle « texte officiel » demandé par l'utilisateur le 2026-11-30) : jamais posée par le circuit lui-même
        log(f"doublon ignoré sur demande de l'éditeur : {pourquoi}")
        doublon = False
    if doublon:
        raise RuntimeError("doublon : " + pourquoi)
    hp, pourquoi = P.hors_perimetre(g["titre"], g["lead"], job["article"]["url"])
    if hp and job["article"].get("origine") not in ("officiel", "scoop"):
        raise RuntimeError("hors périmètre : " + pourquoi)
    if job["article"].get("origine") not in ("officiel", "scoop"):
        # même base que le choix (début du texte, pas seulement le chapô de 2 phrases) : sinon un article accepté au choix, dont la vidéo
        # Flow est déjà payée en crédits, est refusé ici (LG Algérie, 2026-11-30)
        hs, pourquoi = P.hors_sujet(g["titre"], f"{g['lead']} {g['contenu']}")
        if hs:
            raise RuntimeError("hors périmètre : " + pourquoi)
    g["contenu"] = str(g["contenu"]).strip() + "\n\n## Sources\n\n" + "\n".join(
        R.lignes_sources(officiels, src["nom"], src["url"], src["admin"], direct,
                         f"{job['titre_page']} {job['texte']}")) + "\n"
    cat = g.get("categorie") if g.get("categorie") in CATEGORIES else ("Algérie" if job["article"]["pays"] == "DZ" else "Monde")
    # offre / service / promotion : jamais en Une → « Entreprises & Marques » (type communique_entreprise, hors flux de l'accueil)
    promo = P.est_promo(g["titre"], g["lead"])
    extra_promo = "promo: true\ndefaut: entreprise\n" if promo else ""
    if promo:
        cat = "Entreprises"
    if P.est_univers(g["titre"], g["lead"]):   # jeux vidéo : rubrique « Univers Tech » (jeux, guides, tests, fiches produit), hors flux de l'accueil, JAMAIS en Une
        cat, promo = "Univers Tech", False
        extra_promo = "hors_une: true\n"
    # Flow indisponible (Chrome déconnecté, approbation sans réponse, crédits…) : vidéo de repli « titre + voix off » fabriquée en local
    video_repli = False
    mode_repli = VC.mode_fond(job.get("video_mode", ""))
    if not avec_video and mode_repli and os.environ.get("VIDEO_REPLI", "1") == "1":
        # Google Flow reste PRIORITAIRE ; s'il n'a pas fourni de clip (quota, Chrome, approbation…), le Studio vidéo (10 formats, palette et voix
        # radiophonique adaptées à l'article) produit la vidéo. Photo de personnes réelles (mode « fond ») : jamais utilisée comme décor.
        try:
            import video_studio as VS
            fiche = VS.fiche_depuis_texte(ident, g["titre"], cat, g["lead"], g["contenu"], points_essentiels(g),
                                          "" if mode_repli == "fond" else str(dossier / "image.jpg"))
            fmt = VS.choisir_format(fiche)
            clip_repli = VS.produire(fiche, fmt, dossier / "repli" / "videos" / "articles", nom_fichier=f"{ident}.mp4")
            if clip_repli and Path(clip_repli).exists() and Path(clip_repli).stat().st_size < 20_000_000:
                clip = Path(clip_repli)
                avec_video = video_repli = True
                log(f"vidéo Studio produite (format {fmt}, palette {fiche.palette}) : Flow n'a pas fourni de clip")
        except Exception as e:  # noqa: BLE001 — repli de l'ancien montage si le Studio échoue
            log(f"Studio vidéo en échec ({type(e).__name__}: {str(e)[:120]}) : ancien montage")
        if not avec_video:
            os.environ["VIDEO_CLOUD"] = "1"
            if VC.fabriquer(ident, g["titre"], g["lead"], (dossier / "image.jpg").read_bytes(), dossier / "repli", mode_repli,
                            points=[x.strip() for x in points_essentiels(g).split("|") if x.strip()], categorie=cat):
                clip = dossier / "repli" / "videos" / "articles" / f"{ident}.mp4"
                avec_video = video_repli = True
                log(f"vidéo de repli produite (mode {mode_repli}) : Flow n'a pas fourni de clip")
    # vidéo : clip Flow local (image + texte, ou image animée), ou vidéo YouTube du média qui accompagne l'article (reprise telle quelle)
    video_url = (f"/videos/articles/{ident}.mp4" if avec_video
                 else (job.get("video_url", "") if job.get("video_mode") == "source" else ""))
    image_rel = f"images/{ident}.jpg"
    # carte interactive : Article Interactif, mode IA
    corps = f"# {g['titre']}\n\n{g['lead']}\n\n{g['contenu']}"
    medias = {"video": {"url": video_url, "caption": g["titre"][:120]}} if video_url else {}
    gen = requests.post(f"{AI}/api/generate", timeout=300, json={
        "text": corps, "mode": "real", "primary_color": "#0d3b24", "accent_color": "#d21034", "dark_mode": False,
        "source_url": url_source_affichee(corps), "gallery": [], "widgets": {}, "medias": medias}).json()
    if gen.get("error"):
        raise RuntimeError("carte interactive : " + str(gen["error"]))
    rendu = requests.post(f"{AI}/api/render", json=gen, timeout=120).json()
    if rendu.get("error") or len(rendu.get("html", "")) < 5000:
        raise RuntimeError("rendu de la carte interactive en échec")
    # fichiers du brouillon
    sortie = dossier / "out"
    for sous in ("brouillons", "videos/articles", "images", "interactifs"):
        (sortie / sous).mkdir(parents=True, exist_ok=True)
    if avec_video:
        dest_video = sortie / "videos" / "articles" / f"{ident}.mp4"
        if not video_repli and job.get("video_mode") in ("image_texte", "sans_personnes", "image_anime"):
            # Flow écrit mal le français accentué : le clip est généré SANS texte (voix off seule), le titre est incrusté ici, proprement
            try:
                H.habiller(clip, dest_video, g["titre"], cat)
                log("titre incrusté sur le clip Flow (bandeau Or & Marron)")
            except Exception as e:  # noqa: BLE001
                log(f"habillage du clip impossible ({type(e).__name__}) : clip Flow brut conservé")
                shutil.copy(clip, dest_video)
        else:
            shutil.copy(clip, dest_video)
    shutil.copy(dossier / "image.jpg", sortie / "images" / f"{ident}.jpg")
    (sortie / "interactifs" / f"{ident}.html").write_text(rendu["html"], encoding="utf-8")
    now = maintenant_alger()
    canal_choix = "atchoix-" + secrets.token_hex(8)
    tags = ", ".join(f'"{q(t)}"' for t in (g.get("tags") or [])[:6] if str(t).strip())
    md = f"""---
titre: "{q(g['titre'])[:110]}"
categorie: {cat}
date: {now:%Y-%m-%d}
heure: {now:%H:%M}
image: "{image_rel}"
image_suggeree: "{SITE}/{image_rel}"
pdf: ""
video: "{video_url}"
source: "{q(job['article']['url'])}"
extrait: "{q(g['lead'])[:260]}"
tags: [{tags}]
type:
position:
interactif: "/interactifs/{ident}.html"
aretenir: "{q(points_essentiels(g))}"
mediaPriority: {"video" if video_url else "image"}
{extra_promo}brouillon: true
circuit: true
cree: "{datetime.datetime.utcnow():%Y-%m-%dT%H:%M:%SZ}"
choix_canal: "{canal_choix}"
{"autoriser_doublon: true" + chr(10) if job.get("autoriser_doublon") else ""}---

{R.corps_pro(g['lead'], g['contenu'])}
"""
    (sortie / "brouillons" / f"{ident}.md").write_text(md, encoding="utf-8")
    log(f"brouillon prêt en local : {sortie}")
    h = historique()
    for x in h:
        if x.get("ident") == ident:
            x["etat"] = "essai" if sans_push else "brouillon"
    sauver_historique(h)
    if sans_push:
        log("--sans-push : rien n'est déposé ni notifié")
        return 0
    deposer(ident, sortie, g["titre"], avec_video, job.get("slot"))
    notifier(f"À placer : {g['titre'][:60]}",
             f"{g['lead'][:230]}\n\nSans choix sous {DELAI_DEFAUT_MIN} min : publication automatique À LA UNE, position 1 (ou choisissez la place ci-dessous). Vous pouvez modifier ou supprimer ensuite."
             f"\n{('Vidéo (titre + voix off) + ' if video_repli else 'Vidéo Flow + ') if avec_video else ''}version interactive prête.",
             clic=f"{SITE}/interactifs/{ident}.html", actions=actions_choix(ident, canal_choix))
    notifier("Corriger ou rejeter ce brouillon ?", f"« {g['titre'][:80]} » — Corriger ouvre l'éditeur en ligne (connexion admin) ; "
             "Rejeter supprime le brouillon avant publication.",
             tags="pencil2", priorite=1, clic=f"{SITE}/",
             actions=f"view, Corriger, {SITE}/smart-ingest-pro.html?edit={ident}&draft=1; "
                     f"http, Rejeter, https://ntfy.sh/{canal_choix}, method=POST, body={ident}:rejeter, clear=true")
    publier_apres_delai()
    return 0


def publier_apres_delai():
    """Fenêtre de choix ntfy écoulée (DELAI_DEFAUT_MIN), publie le brouillon depuis le PC sans attendre le planificateur de GitHub
    (servi parfois avec des heures de retard). Un échec n'est pas bloquant : le workflow « brouillons-publier » reste le filet."""
    time.sleep(DELAI_DEFAUT_MIN * 60 + 30)
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).with_name("publier_choix.py")), "--local"], cwd=RACINE,
                           env=dict(os.environ, DELAI_MIN=str(DELAI_DEFAUT_MIN), PYTHONUTF8="1"),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        log("publication après délai : " + ((r.stdout or "").strip().splitlines() or ["terminée"])[-1][:200] + f" (code {r.returncode})")
    except Exception as e:  # noqa: BLE001
        log(f"publication après délai impossible ({type(e).__name__}) : le planificateur GitHub prendra le relais")


def completer_carte(racine_clone, md_path):
    """Ajoute la carte interactive à un article produit par le repli cloud (champ `interactif_a_faire`).
    À lancer sur le PC (Article Interactif :5000). Écrit interactifs/<id>.html et met l'en-tête à jour.
    Retourne True si la carte a été créée."""
    md = md_path.read_text(encoding="utf-8")
    m = re.match(r"---\n([\s\S]*?)\n---\n([\s\S]*)$", md.replace("\r\n", "\n"))
    if not m:
        return False
    entete, corps = m.group(1), m.group(2).strip()
    get = lambda k: (re.search(rf"^{k}:[ \t]*(.*)$", entete, re.M) or [None, ""])[1].strip().strip('"')  # noqa: E731
    ident = md_path.stem
    serveurs()
    texte = f"# {get('titre')}\n\n{get('extrait')}\n\n{corps}"
    gen = requests.post(f"{AI}/api/generate", timeout=300, json={
        "text": texte, "mode": "real", "primary_color": "#0d3b24", "accent_color": "#d21034", "dark_mode": False,
        "source_url": url_source_affichee(corps), "gallery": [], "widgets": {}, "medias": {}}).json()
    if gen.get("error"):
        log(f"carte interactive impossible ({ident}) : {gen['error']}")
        return False
    rendu = requests.post(f"{AI}/api/render", json=gen, timeout=120).json()
    if rendu.get("error") or len(rendu.get("html", "")) < 5000:
        log(f"rendu de la carte impossible ({ident})")
        return False
    sortie = racine_clone / "interactifs"
    sortie.mkdir(exist_ok=True)
    (sortie / f"{ident}.html").write_text(rendu["html"], encoding="utf-8")
    entete = re.sub(r"^interactif:.*$", f'interactif: "/interactifs/{ident}.html"', entete, flags=re.M)
    entete = re.sub(r"^interactif_a_faire:.*\n?", "", entete, flags=re.M).rstrip("\n")
    md_path.write_text(f"---\n{entete}\n---\n\n{corps}\n", encoding="utf-8")
    log(f"carte interactive ajoutée : {ident}")
    return True


def git(*a, cwd):
    r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(f"git {' '.join(a[:2])} : {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def maj_registre(tmp, slot):
    """data/circuit-slots.json : le cloud ne refait pas un créneau déjà produit par le PC."""
    if not slot:
        return
    chemin = tmp / "data" / "circuit-slots.json"
    r = lire(chemin, {})
    r.setdefault(aujourd_hui(), {})[slot] = "pc"
    for j in sorted(r)[:-10]:
        del r[j]
    chemin.parent.mkdir(exist_ok=True)
    chemin.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    git("add", "data/circuit-slots.json", cwd=tmp)


def nettoyer_dossier_temp(tmp):
    """Dossier temporaire de dépôt resté en place (worktree verrouillé ou dossier orphelin sans .git) : `git worktree add` le refuse."""
    import shutil
    import stat
    tmp = Path(tmp)
    if tmp.exists():
        subprocess.run(["git", "worktree", "unlock", str(tmp)], cwd=RACINE, capture_output=True)
        subprocess.run(["git", "worktree", "remove", "--force", "--force", str(tmp)], cwd=RACINE, capture_output=True)
        if tmp.exists():
            shutil.rmtree(tmp, onerror=lambda f, p, e: (os.chmod(p, stat.S_IWRITE), f(p)))
    subprocess.run(["git", "worktree", "prune"], cwd=RACINE, capture_output=True)


def deposer(ident, sortie, titre, avec_video, slot=None):
    """Dépôt via un dossier temporaire cloné depuis origin/main (le dépôt local a du retard)."""
    tmp = Path(r"E:\algeria-tech-push-circuit")
    git("fetch", "-q", "origin", cwd=RACINE)
    nettoyer_dossier_temp(tmp)
    git("worktree", "add", "-q", "--detach", str(tmp), "origin/main", cwd=RACINE)
    try:
        fichiers = [f"brouillons/{ident}.md", f"images/{ident}.jpg", f"interactifs/{ident}.html"]
        if avec_video:
            fichiers.append(f"videos/articles/{ident}.mp4")
        for rel in fichiers:
            cible = tmp / rel
            cible.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(sortie / rel, cible)
            git("add", "-f", rel, cwd=tmp)
        maj_registre(tmp, slot)
        # résultats de la recherche Google du jour : partagés avec le cloud et les autres créneaux (une seule recherche par jour)
        cache = lire(WORK / "scoops-jour.json", None)
        if cache and cache.get("date") == aujourd_hui() and not (tmp / S.CACHE_REL).is_file():
            (tmp / "data").mkdir(exist_ok=True)
            shutil.copy(WORK / "scoops-jour.json", tmp / S.CACHE_REL)
            git("add", "-f", S.CACHE_REL, cwd=tmp)
        git("-c", "user.name=circuit-flow", "-c", "user.email=circuit-flow@local", "commit", "-q", "-m",
            f"Auto: brouillon à placer — {titre[:70]}", cwd=tmp)
        for essai in range(4):
            try:
                git("push", "-q", "origin", "HEAD:main", cwd=tmp)
                break
            except RuntimeError:
                if essai == 3:
                    raise
                git("fetch", "-q", "origin", cwd=tmp)
                git("rebase", "-q", "origin/main", cwd=tmp)
        log("brouillon déposé sur GitHub (déploiement Cloudflare en cours)")
    finally:
        subprocess.run(["git", "worktree", "unlock", str(tmp)], cwd=RACINE, capture_output=True)
        subprocess.run(["git", "worktree", "remove", "--force", "--force", str(tmp)], cwd=RACINE, capture_output=True)
        subprocess.run(["git", "worktree", "prune"], cwd=RACINE, capture_output=True)


def suite_apres_rejet(ident_rejete, erreur, essais=3):
    """Le brouillon choisi est refusé à la finalisation (doublon, hors périmètre, rédaction IA insuffisante) : sans suite, le créneau est
    perdu (28/11 : « Android 14 Google TV » refusé comme doublon de STREAM, aucun article au créneau du soir). On choisit alors l'info
    suivante et on finalise sans Flow (vidéo de repli titre + voix off), jusqu'à `essais` fois. True si un brouillon est déposé."""
    slot = next((x.get("slot") for x in historique() if x.get("ident") == ident_rejete), None)
    if not slot:
        return False
    os.environ["CIRCUIT_SUITE"] = "1"   # pas de récursion
    log(f"suite automatique du créneau « {slot} » après rejet ({str(erreur)[:110]})")
    for n in range(essais):
        try:
            if choisir(slot) != 0:
                log("  plus aucune info exploitable pour ce créneau")
                return False
        except Exception as e:  # noqa: BLE001
            log(f"  choix suivant impossible ({type(e).__name__}) : {str(e)[:100]}")
            return False
        nouveau = next((x["ident"] for x in reversed(historique()) if x.get("slot") == slot and x.get("etat") == "prepare"), None)
        if not nouveau:
            return False
        try:
            if finaliser(nouveau, "none", False) == 0:
                log(f"  suite réussie (essai {n + 1}/{essais}) : {nouveau}")
                return True
        except Exception as e:  # noqa: BLE001
            log(f"  rejet {n + 1}/{essais} : {type(e).__name__} {str(e)[:110]}")
            h = historique()
            for x in h:
                if x.get("ident") == nouveau:
                    x["etat"] = "echec"
            sauver_historique(h)
    return False


FILE_VIDEOS = Path(r"E:\MonStudioIA\circuit-flow\videos_a_faire.json")


def ajouter_video(cible, clip):
    """Ajoute un clip Flow à un article DÉJÀ publié (article issu d'un mail, etc.). `cible` = identifiant de l'article ou début de son titre.
    Copie le clip en videos/articles/<id>.mp4, renseigne `video:` et `mediaPriority: video`, pousse sur GitHub, retire l'entrée de la file."""
    clip = Path(clip)
    sonde = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(clip)],
                           capture_output=True, text=True)
    info = json.loads(sonde.stdout or "{}")
    if not any(x.get("codec_type") == "video" for x in info.get("streams", [])) or float(info.get("format", {}).get("duration", 0)) < 3:
        raise RuntimeError("clip invalide (pas de vidéo ou trop court)")
    git("fetch", "-q", "origin", cwd=RACINE)
    ident = cible if re.fullmatch(r"\d{10,}", str(cible)) else None
    if not ident:
        sortie = subprocess.run(["git", "grep", "-l", "-F", f'titre: "{cible}', "origin/main", "--", "articles"], cwd=RACINE,
                                capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.split()
        ids = [Path(x).stem for x in sortie if Path(x).stem.isdigit()]
        if len(ids) != 1:
            raise RuntimeError(f"article introuvable ou ambigu pour « {cible} » : {ids}")
        ident = ids[0]
    tmp = Path(r"E:\algeria-tech-push-circuit")
    nettoyer_dossier_temp(tmp)
    git("worktree", "add", "-q", "--detach", str(tmp), "origin/main", cwd=RACINE)
    try:
        md_path = tmp / "articles" / f"{ident}.md"
        md = md_path.read_text(encoding="utf-8")
        md = re.sub(r'^video:.*$', f'video: "/videos/articles/{ident}.mp4"', md, count=1, flags=re.M)
        md = re.sub(r'^mediaPriority:.*$', 'mediaPriority: video', md, count=1, flags=re.M) if re.search(r'^mediaPriority:', md, re.M) \
            else re.sub(r'^(video:.*)$', r'\1\nmediaPriority: video', md, count=1, flags=re.M)
        md_path.write_text(md, encoding="utf-8")
        (tmp / "videos" / "articles").mkdir(parents=True, exist_ok=True)
        shutil.copy(clip, tmp / "videos" / "articles" / f"{ident}.mp4")
        git("add", "-f", f"videos/articles/{ident}.mp4", f"articles/{ident}.md", cwd=tmp)
        git("-c", "user.name=circuit-flow", "-c", "user.email=circuit-flow@local", "commit", "-q", "-m",
            f"Vidéo Flow ajoutée à l'article {ident}", cwd=tmp)
        for essai in range(4):
            try:
                git("push", "-q", "origin", "HEAD:main", cwd=tmp)
                break
            except RuntimeError:
                if essai == 3:
                    raise
                git("fetch", "-q", "origin", cwd=tmp)
                git("rebase", "-q", "origin/main", cwd=tmp)
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", "--force", str(tmp)], cwd=RACINE, capture_output=True)
        subprocess.run(["git", "worktree", "prune"], cwd=RACINE, capture_output=True)
    try:   # retire l'entrée de la file d'attente
        q = json.loads(FILE_VIDEOS.read_text(encoding="utf-8"))
        q = [x for x in q if x.get("id") != ident and not str(cible).startswith(str(x.get("titre", ""))[:40]) and x.get("titre") != cible]
        FILE_VIDEOS.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass
    log(f"vidéo ajoutée à l'article {ident}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("choisir")
    c.add_argument("--slot", choices=SLOTS, default="matin")
    al = sp.add_parser("alerte")
    al.add_argument("message")
    av = sp.add_parser("ajouter-video")
    av.add_argument("cible", help="identifiant de l'article, ou son titre exact")
    av.add_argument("clip", help="chemin du clip mp4 Flow")
    f = sp.add_parser("finaliser")
    f.add_argument("ident")
    f.add_argument("clip", help="chemin du clip mp4, ou « none » (brouillon sans vidéo)")
    f.add_argument("--sans-push", action="store_true")
    a = ap.parse_args()
    try:
        if a.cmd == "alerte":
            notifier("Circuit vidéo : action requise", a.message, tags="warning", clic=SITE)
            return 0
        if a.cmd == "choisir":
            return choisir(a.slot)
        if a.cmd == "ajouter-video":
            return ajouter_video(a.cible, a.clip)
        return finaliser(a.ident, a.clip, a.sans_push)
    except Exception as e:
        log(f"ÉCHEC : {type(e).__name__} {e}")
        h = historique()
        for x in h:
            if getattr(a, "ident", None) and x.get("ident") == a.ident:
                x["etat"] = "echec"
        sauver_historique(h)
        if a.cmd == "finaliser" and not getattr(a, "sans_push", False):
            if not os.environ.get("CIRCUIT_SUITE") and suite_apres_rejet(a.ident, e):
                return 0
            if str(e).startswith(("doublon", "hors périmètre")):
                notifier("Circuit : article écarté (rien publié)", str(e)[:230], tags="no_entry_sign", clic=SITE)
            else:
                notifier("Circuit vidéo : échec", f"{type(e).__name__} : {str(e)[:200]}", tags="warning", clic=SITE)
        return 1


if __name__ == "__main__":
    sys.exit(main())
