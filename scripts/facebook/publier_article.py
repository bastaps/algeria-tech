"""Publie le meilleur article récent d'Algeria Tech sur la Page Facebook « Algeria Tech ».

Usage :
  python scripts/facebook/publier_article.py --creneau 8 [--brouillon] [--lien-commentaire]
  python scripts/facebook/publier_article.py --supprimer <id_publication>

Secrets (variables d'environnement) : FB_PAGE_TOKEN, FB_PAGE_ID. Aucun jeton n'est jamais affiché.
Codes de sortie : 0 = publié (ou brouillon créé), 2 = rien de nouveau à publier, 1 = erreur.
--brouillon : publication NON publique (published=false), non enregistrée dans l'historique.
"""
import argparse, json, os, re, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

SITE = "https://algeriatechnews.com"
G = "https://graph.facebook.com/v21.0"
ALGER = timezone(timedelta(hours=1))
HISTORIQUE = "data/facebook-articles-history.json"
FENETRE_H = 48          # un article de plus de 48 h n'est plus « récent »

# Sujets exclus (même ligne éditoriale que le flash)
EXCLUS = re.compile(r"appels? d.offres|avis d.appel|arm[ée]e|\bANP\b|[ée]lections?|[ée]lectoral|pr[ée]sidentielle|"
                    r"l[ée]gislatives|parti politique|ministre de la d[ée]fense", re.I)

HASHTAGS = {"Algérie": "#Algérie", "Télécoms": "#Télécoms", "Mobile": "#Mobile", "IA": "#IA",
            "Entreprises": "#Tech", "Innovation": "#Innovation", "Monde": "#Tech", "Startups": "#Startups",
            "Fintech": "#Fintech"}
EMOJI = {"Algérie": "🇩🇿", "Télécoms": "📡", "Mobile": "📱", "IA": "🤖", "Entreprises": "🏢",
         "Innovation": "💡", "Monde": "🌍", "Startups": "🚀", "Fintech": "💳"}


def graph(methode, chemin, **params):
    url = f"{G}/{chemin}"
    data = urllib.parse.urlencode(params).encode()
    if methode == "GET":
        url += "?" + urllib.parse.urlencode(params); data = None
    req = urllib.request.Request(url, data=data, method=methode)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8", "replace")).get("error", {})
            print(f"ERREUR Graph {err.get('code')}/{err.get('error_subcode')} : {err.get('message', '')[:200]}")
        except Exception:
            print("ERREUR HTTP", e.code)
        sys.exit(1)


def cats(a):
    return [c.strip() for c in re.split(r"[|,]", a.get("categorie", "")) if c.strip()]


def quand(a):
    try:
        return datetime.strptime(f"{a['date']} {a.get('heure') or '00:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=ALGER)
    except Exception:
        return None


def note(a, creneau, derniere_cat, maintenant):
    c = cats(a)
    t = quand(a)
    if not t or maintenant - t > timedelta(hours=FENETRE_H) or t > maintenant + timedelta(hours=1):
        return None
    texte = " ".join([a.get("titre", ""), " ".join(a.get("tags", []) or [])])
    if EXCLUS.search(texte) or not a.get("extrait"):
        return None
    s = -((maintenant - t).total_seconds() / 3600) / 12          # fraîcheur
    if not a.get("image"):
        s -= 1.5                                                  # carte Facebook = logo du site, moins attractive
    if creneau <= 10:                                             # matin : TIC en Algérie d'abord
        s += 4 * ("Algérie" in c) + 2 * ("Télécoms" in c) + 2 * ("Mobile" in c)
    else:                                                         # après-midi/soir : monde, IA, grandes entreprises
        s += 3 * ("IA" in c) + 2 * ("Entreprises" in c) + 2 * ("Innovation" in c) + 2 * ("Monde" in c)
        s += 1 * ("Startups" in c or "Fintech" in c) + 2 * ("Algérie" in c)
    if derniere_cat and c and c[0] == derniere_cat:
        s -= 2                                                    # variété
    return s


def deux_lignes(extrait, limite=230):
    extrait = re.sub(r"\s+", " ", extrait).strip()
    extrait = re.sub(r"^[A-ZÉÈÀ' -]{3,30}\s*[,—–-]\s*", "", extrait)   # « OTTAWA — »
    if len(extrait) <= limite:
        return extrait
    coupe = extrait[:limite]
    fin = max(coupe.rfind(". "), coupe.rfind("! "), coupe.rfind("? "))
    return (coupe[:fin + 1] if fin > 80 else coupe.rsplit(" ", 1)[0] + "…")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--creneau", type=int, default=8)
    ap.add_argument("--brouillon", action="store_true")
    ap.add_argument("--lien-commentaire", action="store_true")
    ap.add_argument("--supprimer")
    args = ap.parse_args()

    jeton, page = os.environ.get("FB_PAGE_TOKEN"), os.environ.get("FB_PAGE_ID")
    if not jeton or not page:
        print("FB_PAGE_TOKEN / FB_PAGE_ID manquants."); sys.exit(1)

    if args.supprimer:
        r = graph("DELETE", args.supprimer, access_token=jeton)
        print("Supprimée :", r); return

    articles = json.load(open("articles-list.json", encoding="utf-8"))
    try:
        hist = json.load(open(HISTORIQUE, encoding="utf-8"))
    except Exception:
        hist = []
    deja = {h["id"] for h in hist}
    derniere = hist[0].get("categorie") if hist else None
    maintenant = datetime.now(ALGER)

    notes = []
    for a in articles:
        if a["id"] in deja:
            continue
        s = note(a, args.creneau, derniere, maintenant)
        if s is not None:
            notes.append((s, a))
    notes.sort(key=lambda x: -x[0])
    # on prend le meilleur dont la page est bien en ligne (sinon la carte Facebook serait vide)
    choisi = None
    for s, a in notes[:6]:
        url = f"{SITE}/article/{a['id']}/"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
                if r.status == 200:
                    choisi = a; break
        except Exception:
            continue
    if not choisi:
        print("Rien de nouveau à publier pour ce créneau."); sys.exit(2)

    c = cats(choisi)
    base = f"{SITE}/article/{choisi['id']}/"
    utm = urllib.parse.urlencode({"utm_source": "facebook", "utm_medium": "social",
                                  "utm_campaign": "page_algeria_tech", "utm_content": f"{args.creneau:02d}h"})
    lien = f"{base}?{utm}"
    emoji = EMOJI.get(c[0], "📰") if c else "📰"
    tags = " ".join(dict.fromkeys(["#AlgeriaTech"] + [HASHTAGS[x] for x in c if x in HASHTAGS][:2]))
    message = f"{emoji} {deux_lignes(choisi['extrait'])}\n\n{tags}"
    params = {"message": message, "access_token": jeton}
    if not args.lien_commentaire:
        params["link"] = lien
    if args.brouillon:
        params["published"] = "false"

    r = graph("POST", f"{page}/feed", **params)
    pid = r["id"]
    if args.lien_commentaire:
        graph("POST", f"{pid}/comments", message=f"👉 Lire l'article complet : {lien}", access_token=jeton)
    verif = graph("GET", pid, fields="is_published,permalink_url", access_token=jeton)
    print("Article :", choisi["id"], "|", choisi["titre"], "|", choisi.get("categorie"))
    print("Message :\n" + message)
    print("Lien suivi :", lien)
    print("Publication :", pid, "| publique :", verif.get("is_published"), "|", verif.get("permalink_url"))

    if not args.brouillon:
        hist.insert(0, {"id": choisi["id"], "categorie": c[0] if c else "", "post": pid,
                        "date": maintenant.strftime("%Y-%m-%dT%H:%M:%S%z")})
        os.makedirs("data", exist_ok=True)
        json.dump(hist[:300], open(HISTORIQUE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
