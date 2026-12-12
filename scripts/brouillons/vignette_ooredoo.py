"""Vignette des articles Ooredoo venus des mails : remplace le petit logo de signature (181×59 px, flou une fois agrandi) par une image
nette, choisie selon le CONTENU (décision de l'éditeur, 2026-12-12) :
  ooredoo-b  « Alger de nuit »     : services, réseau, internet, 5G, offres, application, clients, paiement  → cas général TIC / télécoms
  ooredoo-d  « Smartphones néon »  : smartphones, terminaux, jeux, gaming, packs, forfaits jeunes, accessoires
  ooredoo-e  « Identité rouge »    : tout sujet SANS rapport avec les TIC, les télécoms ou le mobile (sponsoring, RSE, sport, culture, social…)
Toutes portent le logo officiel et le slogan « طوّر عالمك ».
Usage : python vignette_ooredoo.py choisir "<titre>" "<texte>"   → imprime le chemin relatif (images/ooredoo-?.jpg)
        python vignette_ooredoo.py appliquer [--sec]             → remplace l'image des articles Ooredoo issus de mails (--sec = simulation)
"""
import re
import sys
import zlib
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
RACINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

VIGNETTES = {"b": "images/ooredoo-b.jpg", "d": "images/ooredoo-d.jpg", "e": "images/ooredoo-e.jpg"}
TERMINAUX = re.compile(r"smartphone|t[ée]l[ée]phone|terminal|appareil|honor|samsung|xiaomi|oppo|zte|nubia|huawei|iphone|gaming|gamer|jeu[x]?\b|"
                       r"esport|e-sport|console|manette|pack[s]? 5g|accessoire|tablette|casque|montre connect", re.I)
TELECOM_OPERATEUR = re.compile(r"forfait|offre|storm|\bda\b|dzd|\bgo\b|\bmo\b|abonn|recharge|\bsms\b|appels?\b|roaming|\bdata\b|hayla|bonus|connexion|couverture|r[ée]seau|\bsim\b|e-?sim|"
                               r"application|\bapp\b|paiement|d[ée]bit|antenne|\b[2345]g\b|internet|wifi|fibre|box\b|cr[ée]dit|solde|tarif|promo|mobile|client|boutique|agence commerciale", re.I)
PAS_TIC = re.compile(r"sponsor|parrain|football|handball|championnat|tournoi|sport|olympi|marathon|solidarit|don\b|ramadan|r[ée]gime|"
                     r"culture|concert|festival|exposition|cin[ée]ma|m[ée]c[ée]nat|rse\b|responsabilit[ée] soci|b[ée]n[ée]vol|h[ôo]pital|"
                     r"[ée]cole|cartable|rentr[ée]e|don de sang|environnement|reforestation|nomination|d[ée]c[èe]s|condol[ée]ances|f[êe]te|"
                     r"commémor|anniversaire de|journ[ée]e mondiale", re.I)


def choisir(titre, texte=""):
    """Renvoie « b », « d » ou « e » selon le sujet."""
    import perimetre as P
    marque = re.compile(r"ooredoo|ooredo", re.I)          # le nom de l'opérateur ne suffit pas à prouver un sujet télécoms
    titre_s, t = marque.sub(" ", titre or ""), marque.sub(" ", f"{titre} {texte[:900]}")
    tic = P.TIC_FORT.search(titre_s) or TELECOM_OPERATEUR.search(titre_s) or len(P.TIC_FORT.findall(t)) + len(TELECOM_OPERATEUR.findall(t)) >= 3
    if (PAS_TIC.search(titre or "") and not (P.TIC_FORT.search(titre_s) or TELECOM_OPERATEUR.search(titre_s))) or not tic:
        return "e"
    if TERMINAUX.search(titre or "") or len(TERMINAUX.findall(t)) >= 2:
        return "d"
    return "b"


def chemin(titre, texte=""):
    return VIGNETTES[choisir(titre, texte)]


def _lire(md):
    m = re.match(r"---\n([\s\S]*?)\n---\n?([\s\S]*)$", md.replace("\r\n", "\n"))
    return (m.group(1), m.group(2)) if m else (None, md)


def est_logo_signature(rel):
    """Image « logo de signature » : petit PNG (≤ 400 px de large) — le logo Ooredoo des mails fait 181×59."""
    try:
        from PIL import Image
        p = RACINE / rel.lstrip("/")
        with Image.open(p) as im:
            return im.width <= 400 and im.height <= 200
    except Exception:  # noqa: BLE001
        return False


def appliquer(sec=False):
    import subprocess
    fichiers = subprocess.run(["git", "ls-files", "articles"], cwd=RACINE, capture_output=True, text=True, encoding="utf-8").stdout.split()
    n, comptes = 0, {"b": 0, "d": 0, "e": 0}
    for f in fichiers:
        if not f.endswith(".md"):
            continue
        p = RACINE / f
        try:
            md = p.read_text(encoding="utf-8")
        except OSError:
            continue
        ent, corps = _lire(md)
        if not ent or not re.search(r"^source:.*@[^\"\n]*ooredoo", ent, re.M | re.I):
            continue
        im = re.search(r'^image:[ \t]*"?([^"\n]*)', ent, re.M)
        rel = im.group(1).strip() if im else ""
        if not rel or not est_logo_signature(rel):
            continue
        titre = (re.search(r'^titre:[ \t]*"?(.*?)"?$', ent, re.M) or [0, ""])[1]
        k = choisir(titre, corps)
        comptes[k] += 1
        n += 1
        if not sec:
            ent2 = re.sub(r"^image:.*$", lambda _m: f'image: "{VIGNETTES[k]}"', ent, count=1, flags=re.M)
            p.write_text(f"---\n{ent2}\n---\n{corps}" if md.replace("\r\n", "\n").endswith(corps) else f"---\n{ent2}\n---\n\n{corps}", encoding="utf-8", newline="\n")
    print(f"{n} article(s) {'à modifier' if sec else 'modifié(s)'} — b:{comptes['b']} d:{comptes['d']} e:{comptes['e']}")
    return n


if __name__ == "__main__":
    a = sys.argv
    if a[1] == "choisir":
        print(chemin(a[2], a[3] if len(a) > 3 else ""))
    elif a[1] == "appliquer":
        appliquer("--sec" in a)
