"""Publie sur la Page Facebook « Algeria Tech » ce que le site a DÉJÀ produit — rien n'est généré ici.

  --type article  : le meilleur article récent (vidéo de l'article en priorité, sinon son image ; sans média = ignoré)
  --type flash    : la dernière vidéo du Flash Info (data/flash-latest.json)
  --type express  : la dernière vidéo « L'info en 30 s » (data/express-latest.json)
  --brouillon     : publication NON publique (published=false), non enregistrée dans l'historique
  --supprimer ID  : supprime une publication

Secrets (variables d'environnement) : FB_PAGE_TOKEN, FB_PAGE_ID. Aucun jeton n'est jamais affiché.
Codes de sortie : 0 = publié (ou brouillon créé), 2 = rien de neuf, 1 = erreur.
"""
import argparse, json, os, re, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

SITE = "https://algeriatechnews.com"
G = "https://graph.facebook.com/v21.0"
ALGER = timezone(timedelta(hours=1))
HISTORIQUE = "data/facebook-history.json"
FENETRE_H = 48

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
        url += "?" + urllib.parse.urlencode(params)
        data = None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=methode), timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8", "replace")).get("error", {})
            print(f"ERREUR Graph {e.code} ({err.get('code')}/{err.get('error_subcode')}) : {str(err.get('message', ''))[:240]}")
        except Exception:
            print("ERREUR HTTP", e.code)
        sys.exit(1)


def en_ligne(url):
    # Cloudflare refuse la signature par défaut de Python (403) : on se présente comme un navigateur
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status == 200
    except Exception:
        return False


def cats(a):
    return [c.strip() for c in re.split(r"[|,]", a.get("categorie", "")) if c.strip()]


def quand(a):
    try:
        return datetime.strptime(f"{a['date']} {a.get('heure') or '00:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=ALGER)
    except Exception:
        return None


def media(a):
    """Vidéo de l'article en priorité, sinon image. Retourne (genre, url) ou None."""
    v = (a.get("video") or "").strip()
    if v:
        u = v if v.startswith("http") else SITE + "/" + v.lstrip("/")
        if en_ligne(u):
            return "video", u
    i = (a.get("image") or "").strip()
    if i:
        u = i if i.startswith("http") else SITE + "/" + i.lstrip("/")
        if en_ligne(u):
            return "photo", u
    return None


def note(a, creneau, derniere_cat, maintenant):
    c = cats(a)
    t = quand(a)
    if not t or maintenant - t > timedelta(hours=FENETRE_H) or t > maintenant + timedelta(hours=1):
        return None
    texte = " ".join([a.get("titre", ""), " ".join(a.get("tags", []) or [])])
    if EXCLUS.search(texte) or not a.get("extrait") or not (a.get("video") or a.get("image")):
        return None
    s = -((maintenant - t).total_seconds() / 3600) / 12
    s += 2 * bool(a.get("video"))                                 # la vidéo est favorite
    s += 10 if str(a.get("position")) == "1" else 9 if str(a.get("position")) == "2" else 0   # « En Une » du site (position 1/2, 48 h) : prioritaire
    if creneau <= 10:
        s += 4 * ("Algérie" in c) + 2 * ("Télécoms" in c) + 2 * ("Mobile" in c)
    else:
        s += 3 * ("IA" in c) + 2 * ("Entreprises" in c) + 2 * ("Innovation" in c) + 2 * ("Monde" in c)
        s += 1 * ("Startups" in c or "Fintech" in c) + 2 * ("Algérie" in c)
    if derniere_cat and c and c[0] == derniere_cat:
        s -= 2
    return s


def deux_lignes(extrait, limite=230):
    extrait = re.sub(r"\s+", " ", extrait).strip()
    extrait = re.sub(r"^[0-9A-ZÉÈÀ' ,-]{3,40}\s*[,—–-]\s*", "", extrait)
    if len(extrait) <= limite:
        return extrait
    coupe = extrait[:limite]
    fin = max(coupe.rfind(". "), coupe.rfind("! "), coupe.rfind("? "))
    return coupe[:fin + 1] if fin > 80 else coupe.rsplit(" ", 1)[0] + "…"


def utm(contenu):
    return urllib.parse.urlencode({"utm_source": "facebook", "utm_medium": "social",
                                   "utm_campaign": "page_algeria_tech", "utm_content": contenu})


def choisir_article(articles, deja, derniere, creneau, maintenant):
    notes = [(s, a) for a in articles if a["id"] not in deja
             for s in [note(a, creneau, derniere, maintenant)] if s is not None]
    notes.sort(key=lambda x: -x[0])
    for s, a in notes[:8]:
        m = media(a)
        if m:
            return a, m
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--type", choices=["article", "flash", "express"], default="article")
    ap.add_argument("--creneau", type=int, default=8)
    ap.add_argument("--brouillon", action="store_true")
    ap.add_argument("--supprimer")
    ap.add_argument("--verifier")
    ap.add_argument("--deja", default="", help="identifiants à ne pas republier (séparés par des virgules)")
    ap.add_argument("--fixe", action="store_true", help="publie EXACTEMENT --texte-fichier + --media-url (contenu affiché dans la Régie)")
    ap.add_argument("--ident"); ap.add_argument("--media-url"); ap.add_argument("--genre", choices=["video", "photo"])
    ap.add_argument("--texte-fichier"); ap.add_argument("--categorie", default="")
    args = ap.parse_args()

    jeton, page = os.environ.get("FB_PAGE_TOKEN"), os.environ.get("FB_PAGE_ID")
    if not jeton or not page:
        print("FB_PAGE_TOKEN / FB_PAGE_ID manquants.")
        sys.exit(1)
    if args.supprimer:
        print("Supprimée :", graph("DELETE", args.supprimer, access_token=jeton))
        return
    if args.verifier:
        def lire(champs):
            try:
                return graph("GET", args.verifier, fields=champs, access_token=jeton)
            except SystemExit:
                return None
        r = lire("published,status,length,created_time,description,permalink_url") or lire("is_published,created_time,message,permalink_url")
        if r is None:
            # Photo : pas de champ « published ». Preuve par absence : une photo non publique n'est pas dans les photos publiées de la Page.
            r = lire("id,created_time,name,link")
            if r is None:
                print("Publication introuvable (supprimée ou identifiant incorrect).")
                sys.exit(1)
            fil = graph("GET", f"{page}/photos", type="uploaded", fields="id", limit=100, access_token=jeton)
            r["dans_les_photos_publiees_de_la_page"] = any(x.get("id") == args.verifier for x in fil.get("data", []))
        r["description"] = (r.get("description") or r.get("name") or r.get("message") or "")[:120]
        print("Vérification :", json.dumps(r, ensure_ascii=False))
        return

    try:
        hist = json.load(open(HISTORIQUE, encoding="utf-8"))
    except Exception:
        hist = []
    maintenant = datetime.now(ALGER)
    deja = {h["id"] for h in hist if h.get("type") == args.type} | {x for x in args.deja.split(",") if x}
    c = []

    if args.fixe:
        legende = open(args.texte_fichier, encoding="utf-8").read().strip()
        if not (legende and args.media_url and args.ident and args.genre):
            print("Contenu figé incomplet (texte, média, identifiant, genre).")
            sys.exit(1)
        if args.ident in deja and not args.brouillon:
            print("Déjà publié :", args.ident)
            sys.exit(2)
        if not en_ligne(args.media_url):
            print("Média introuvable en ligne :", args.media_url)
            sys.exit(1)
        ident, genre, url_media, titre = args.ident, args.genre, args.media_url, legende.splitlines()[0][:120]
        c = [args.categorie] if args.categorie else []
    elif args.type == "article":
        articles = json.load(open("articles-list.json", encoding="utf-8"))
        derniere = next((h.get("categorie") for h in hist if h.get("type") == "article"), None)
        a, m = choisir_article(articles, deja, derniere, args.creneau, maintenant)
        if not a:
            print("Rien de nouveau à publier pour ce créneau (aucun article récent avec vidéo ou image).")
            sys.exit(2)
        ident, genre, url_media = a["id"], m[0], m[1]
        c = cats(a)
        lien = f"{SITE}/article/{ident}/?{utm('%02dh' % args.creneau)}"
        emoji = EMOJI.get(c[0], "📰") if c else "📰"
        tags = " ".join(dict.fromkeys(["#AlgeriaTech"] + [HASHTAGS[x] for x in c if x in HASHTAGS][:2]))
        legende = (f"{emoji} {a['titre'].strip()}\n\n{deux_lignes(a['extrait'])}\n\n"
                   f"👉 Lire la suite : {lien}\n\n{tags}")
        titre = a["titre"]
    else:
        fichier = "data/flash-latest.json" if args.type == "flash" else "data/express-latest.json"
        liste = json.load(open(fichier, encoding="utf-8"))
        liste = sorted(liste, key=lambda e: e.get("publishedAt", ""), reverse=True)
        e = next((x for x in liste if x["id"] not in deja and x.get("mp4Url")), None)
        if not e:
            print("Rien de nouveau : cette vidéo est déjà publiée.")
            sys.exit(2)
        try:
            age = maintenant - datetime.fromisoformat(e["publishedAt"].replace("Z", "+00:00"))
        except Exception:
            age = timedelta(0)
        if age > timedelta(hours=FENETRE_H):
            print("Rien de nouveau : la dernière vidéo date de plus de 48 h.")
            sys.exit(2)
        if not en_ligne(e["mp4Url"]):
            print("Vidéo introuvable en ligne :", e["mp4Url"])
            sys.exit(1)
        ident, genre, url_media, titre = e["id"], "video", e["mp4Url"], e["titre"]
        lien = f"{SITE}/?{utm(args.type)}"
        nom = "Flash Info" if args.type == "flash" else "L'info en 30 s"
        src = f" (source : {e['source']})" if e.get("source") else ""
        court = re.sub(r"^Flash Info\s*[·—-]\s*", "", titre.strip())
        legende = (f"🎬 {nom} — {court}{src}\n\n👉 Toute l'actualité tech sur {lien}\n\n"
                   "#AlgeriaTech #FlashInfo #Tech")

    extra = {"published": "false"} if args.brouillon else {}
    if genre == "video":
        try:
            r = graph("POST", f"{page}/videos", file_url=url_media, description=legende, access_token=jeton, **extra)
        except SystemExit:
            # Facebook refuse parfois le fichier vidéo d'un article (erreur 351) : repli sur l'image de l'article, sinon on laissait l'article en échec à chaque passage.
            art = locals().get("a")
            img = ((art or {}).get("image") or "").strip() if isinstance(art, dict) else ""
            img = img if img.startswith("http") else (SITE + "/" + img.lstrip("/") if img else "")
            if not (args.type == "article" and img and en_ligne(img)):
                raise
            print("Repli : vidéo refusée par Facebook, publication de l'image de l'article.")
            genre, url_media = "photo", img
            r = graph("POST", f"{page}/photos", url=url_media, caption=legende, access_token=jeton, **extra)
    else:
        r = graph("POST", f"{page}/photos", url=url_media, caption=legende, access_token=jeton, **extra)
    pid = r.get("post_id") or r["id"]
    print("Type :", args.type, "|", ident, "|", titre)
    print("Média :", genre, url_media)
    print("Légende :\n" + legende)
    print("Publication :", pid, "| brouillon (non public) :", args.brouillon)

    if not args.brouillon:
        hist.insert(0, {"type": args.type, "id": ident, "categorie": c[0] if c else "", "post": pid,
                        "date": maintenant.strftime("%Y-%m-%dT%H:%M:%S%z")})
        os.makedirs("data", exist_ok=True)
        json.dump(hist[:400], open(HISTORIQUE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
