"""Finition obligatoire d'un article, quel que soit le circuit qui l'a produit (mail, Smart Ingest, circuit auto…).

Règle éditoriale (2026-12-11) : un article ne reste JAMAIS publié avec
  - un corps squelettique (moins de 3 paragraphes ou 180 mots), un titre coupé, une rubrique « À retenir » dupliquée ou corrompue ;
  - une image absente (le site afficherait alors le logo) : une illustration du titre est fabriquée ;
  - une carte interactive absente : elle est générée par le moteur Article Interactif appelé directement (aucun serveur ni port 5000).
Usage : python finition.py <identifiant|chemin.md> [--sans-interactif] [--verifier]
  --verifier : ne modifie rien, n'imprime que les défauts ; code retour 3 s'il y en a de BLOQUANTS (texte pauvre, titre coupé).
Code retour : 0 = rien à signaler / réparé ; 3 = défaut bloquant (texte à refaire) ; 4 = erreur.
"""
import argparse
import json
import re
import sys
import textwrap
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
RACINE = Path(__file__).resolve().parents[2]
MIN_MOTS = 150
MIN_PARAGRAPHES = 3
FIN_TITRE_COUPE = re.compile(r"(?:\b(?:de|du|des|d'|la|le|les|l'|un|une|et|à|au|aux|en|pour|sur|par|avec|dans|selon|que|qui)|[,:;(«-])\s*$", re.I)
RETENIR = re.compile(r"^#{1,3}\s*(?:\W{0,3}\s*|[^\w\s]{0,4}\s*)?(?:à|a|�{1,3})\s*retenir\s*$", re.I | re.M)


def decouper(md):
    m = re.match(r"---\n([\s\S]*?)\n---\n?([\s\S]*)$", md.replace("\r\n", "\n"))
    if not m:
        raise ValueError("en-tête introuvable")
    return m.group(1), m.group(2)


def champ(entete, cle):
    m = re.search(rf"^{cle}:[ \t]*(.*)$", entete, re.M)
    return m.group(1).strip().strip('"') if m else ""


def regler(entete, cle, valeur):
    ligne = f'{cle}: "{valeur}"' if valeur != "" else f'{cle}: ""'
    if re.search(rf"^{cle}:.*$", entete, re.M):
        return re.sub(rf"^{cle}:.*$", lambda _m: ligne, entete, count=1, flags=re.M)
    return entete + "\n" + ligne


def corps_utile(corps):
    """Texte rédactionnel : sans « À retenir » ni « Sources », sans tableaux."""
    t = re.split(r"^#{1,3}\s*(?:\W{0,3}\s*)?(?:à retenir|a retenir|�+ retenir|sources?)\b.*$", corps, flags=re.M | re.I)[0]
    return t


PRODUIT = re.compile(r"t[ée]l[ée]viseur|\btv\b|smartphone|t[ée]l[ée]phone|montre|dongle|ordinateur|portable|tablette|box\b|casque|enceinte|routeur|imprimante|cam[ée]ra|console", re.I)
TECH_NON_MARQUE = {"android", "google", "mini", "led", "oled", "qled", "dolby", "atmos", "hdr", "hdr10", "wifi", "wi-fi", "bluetooth", "hdmi", "usb", "ethernet", "quantum", "dot", "pure", "sound", "far-field",
                   "alger", "algérie", "algeria", "tech", "le", "la", "les", "un", "une", "des", "cet", "cette", "ce", "il", "elle", "dans", "pour", "avec", "sur", "selon", "ios", "windows", "linux", "chromecast", "cast", "tv", "uhd", "ultra", "hd", "4k", "8k", "ia", "gps", "nfc", "5g", "4g", "lte", "amoled", "lcd", "dts", "mpeg", "av1", "hevc"}


def _nom_de_marque(texte):
    """Vrai si un nom propre (marque, fabricant, modèle) autre qu'une technologie courante figure dans le texte (hors premier mot de phrase)."""
    mots = re.findall(r"[A-Za-zÀ-ÿ0-9][A-Za-zÀ-ÿ0-9\-\.]*", texte)
    for i, m in enumerate(mots):
        if i == 0 or not (m[0].isupper() or (any(c.isdigit() for c in m) and any(c.isalpha() for c in m))):
            continue
        base = m.lower().strip(".-")
        if base in TECH_NON_MARQUE or re.fullmatch(r"\d+(?:hz|k|go|gb|mo|w|nits|pouces)?", base):
            continue
        return True
    return False



def tableaux_defauts(corps):
    """Anomalies des tableaux Markdown : caractère parasite après la ligne de séparation, nombre de colonnes incohérent, séparation absente."""
    pb = []
    bloc = []
    for l in corps.split("\n") + [""]:
        if l.lstrip().startswith("|"):
            bloc.append(l)
            continue
        if bloc:
            sep = [x for x in bloc if re.match(r"^\|[\s:\-|]+\|\S?\s*$", x)]
            if any(not x.rstrip().endswith("|") for x in bloc):
                pb.append("tableau mal formé : ligne qui ne se termine pas par « | » (caractère parasite)")
            n = {x.rstrip().rstrip(">").count("|") for x in bloc}
            if len(n) > 1:
                pb.append("tableau mal formé : nombre de colonnes différent selon les lignes")
            if not sep:
                pb.append("tableau mal formé : ligne de séparation absente")
            bloc = []
    return pb


def reparer_tableaux(corps):
    """Supprime le caractère parasite après une ligne de tableau (ex. « |---|---|> ») et les espaces en fin de ligne."""
    out = []
    for l in corps.split("\n"):
        if l.lstrip().startswith("|"):
            l = re.sub(r"(\|)\s*[>\])]+\s*$", r"\1", l).rstrip()
        out.append(l)
    return "\n".join(out)


def defauts(entete, corps):
    """(liste de défauts bloquants, liste de défauts réparables automatiquement)."""
    bloquants, reparables = [], []
    titre = champ(entete, "titre")
    if not titre or len(titre) < 20 or FIN_TITRE_COUPE.search(titre) or titre.count("«") != titre.count("»"):
        bloquants.append(f"titre coupé ou trop court : « {titre} »")
    utile = corps_utile(corps)
    paras = [p for p in re.split(r"\n\s*\n", utile) if p.strip() and not p.strip().startswith(("#", "|", "!["))]
    mots = len(re.findall(r"\w+", " ".join(paras)))
    if len(paras) < MIN_PARAGRAPHES or mots < MIN_MOTS:
        bloquants.append(f"texte trop pauvre : {len(paras)} paragraphe(s), {mots} mots (minimum {MIN_PARAGRAPHES} et {MIN_MOTS})")
    # Un article sur un appareil doit nommer sa marque (2026-12-24 : « un téléviseur 4K… » sans le nom du fabricant) : un nom propre qui n'est ni
    # une technologie ni un standard doit figurer dans le titre ou le premier paragraphe.
    if PRODUIT.search(titre) and not _nom_de_marque(titre + " " + corps[:600]):
        bloquants.append(f"produit sans marque : le titre parle d'un appareil mais ni la marque ni le fabricant ne sont nommés (« {titre[:70]} »)")
    if champ(entete, "type") == "communique_officiel":
        bloquants = [b for b in bloquants if not b.startswith("texte")]   # un communiqué officiel reste le texte brut de l'émetteur
    reparables += tableaux_defauts(corps)
    if "�" in entete + corps:
        reparables.append("caractère corrompu (�) dans le texte")
    if len(RETENIR.findall(corps)) > 1:
        reparables.append("rubrique « À retenir » dupliquée")
    if not champ(entete, "aretenir") and not RETENIR.search(corps):
        reparables.append("« À retenir » absent")
    img = champ(entete, "image")
    if not img or not (RACINE / img.lstrip("/")).exists():
        reparables.append("image absente (le site afficherait le logo)")
    return bloquants, reparables


# ── Illustration : carte visuelle du sujet (aucun service externe, toujours disponible) ─────────────────────────────────────────
THEMES = {  # catégorie → (fond haut, fond bas, accent, motif)
    "ia": ((10, 22, 48), (44, 18, 92), (120, 200, 255), "reseau"),
    "mobile": ((8, 40, 32), (10, 70, 56), (110, 230, 180), "ondes"),
    "télécoms": ((8, 40, 32), (10, 70, 56), (110, 230, 180), "ondes"),
    "fintech": ((30, 24, 8), (70, 52, 10), (255, 205, 90), "pieces"),
    "startups": ((36, 16, 40), (90, 30, 70), (255, 150, 200), "fusee"),
    "entreprises": ((18, 24, 40), (34, 50, 82), (255, 200, 110), "immeubles"),
    "monde": ((10, 28, 50), (14, 60, 92), (130, 210, 255), "globe"),
    "innovation": ((20, 16, 44), (50, 30, 100), (190, 160, 255), "reseau"),
}


def _police(taille, gras=True):
    from PIL import ImageFont
    for nom in (("segoeuib.ttf" if gras else "segoeui.ttf"), ("arialbd.ttf" if gras else "arial.ttf"), "DejaVuSans-Bold.ttf"):
        for base in ("C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/", ""):
            try:
                return ImageFont.truetype(base + nom, taille)
            except OSError:
                continue
    return ImageFont.load_default()


MOTS_MOTIF = (  # sujet du titre → motif (prioritaire sur celui de la rubrique)
    ("croix", r"sant[ée]|h[ôo]pita|m[ée]dic|clinique|patient|pharma"),
    ("serveurs", r"stockage|serveur|data ?cent|cloud|baie|flash|donn[ée]es"),
    ("ondes", r"5g|4g|r[ée]seau mobile|antenne|spectre|fibre|d[ée]bit|t[ée]l[ée]com"),
    ("pieces", r"paiement|banque|fintech|monnaie|dinar|e-?commerce"),
    ("reseau", r"intelligence artificielle|ia|cyber|s[ée]curit[ée]|algorithme"),
    ("fusee", r"startup|lancement|satellite|spatial"),
)


def illustration(titre, categorie, sortie):
    """Image 1280×720 : fond dégradé de la rubrique, motif lié au sujet (réseau, ondes, immeubles…), titre en grand."""
    from PIL import Image, ImageDraw
    import math
    import random
    haut, bas, accent, motif = THEMES.get((categorie or "").strip().lower(), THEMES["innovation"])
    for m_, rx in MOTS_MOTIF:
        if re.search(rx, titre, re.I):
            motif = m_
            break
    L, H = 1280, 720
    im = Image.new("RGB", (L, H))
    d = ImageDraw.Draw(im)
    for y in range(H):
        t = y / H
        d.line([(0, y), (L, y)], fill=tuple(int(haut[i] + (bas[i] - haut[i]) * t) for i in range(3)))
    rnd = random.Random(sum(map(ord, titre)))
    calque = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    c = ImageDraw.Draw(calque)
    a1, a2 = accent + (70,), accent + (150,)
    if motif == "reseau":
        pts = [(rnd.randint(500, 1240), rnd.randint(30, 420)) for _ in range(26)]
        for i, p in enumerate(pts):
            for q in pts[i + 1:i + 4]:
                c.line([p, q], fill=a1, width=2)
        for p in pts:
            c.ellipse([p[0] - 7, p[1] - 7, p[0] + 7, p[1] + 7], fill=a2)
    elif motif == "ondes":
        for r in range(60, 560, 62):
            c.arc([1020 - r, 230 - r, 1020 + r, 230 + r], 200, 340, fill=a2 if r % 124 else a1, width=5)
        c.polygon([(1020, 230), (1000, 330), (1040, 330)], fill=a2)
    elif motif == "pieces":
        for k in range(7):
            x, y = 640 + k * 90, 360 - int(60 * math.sin(k)) - k * 22
            c.ellipse([x, y, x + 120, y + 120], outline=a2, width=6)
            c.ellipse([x + 22, y + 22, x + 98, y + 98], outline=a1, width=3)
    elif motif == "fusee":
        c.polygon([(1000, 40), (1070, 190), (1070, 330), (930, 330), (930, 190)], fill=a2)
        c.ellipse([980, 150, 1020, 190], fill=haut + (255,))
        c.polygon([(930, 330), (880, 400), (930, 380)], fill=a1)
        c.polygon([(1070, 330), (1120, 400), (1070, 380)], fill=a1)
    elif motif == "immeubles":
        x = 640
        while x < 1240:
            h = rnd.randint(140, 400)
            c.rectangle([x, 460 - h, x + 70, 460], fill=a1, outline=a2, width=3)
            for yy in range(460 - h + 18, 450, 36):
                c.rectangle([x + 14, yy, x + 24, yy + 14], fill=a2)
                c.rectangle([x + 44, yy, x + 54, yy + 14], fill=a2)
            x += 92
    elif motif == "croix":
        c.rounded_rectangle([960, 60, 1080, 380], 18, fill=a2)
        c.rounded_rectangle([860, 160, 1180, 280], 18, fill=a2)
        c.arc([780, 330, 1260, 470], 180, 360, fill=a1, width=6)
    elif motif == "serveurs":
        for k in range(5):
            y = 50 + k * 80
            c.rounded_rectangle([860, y, 1220, y + 62], 10, fill=a1, outline=a2, width=3)
            for j in range(4):
                c.ellipse([884 + j * 26, y + 22, 902 + j * 26, y + 40], fill=a2)
            c.rectangle([1100, y + 24, 1196, y + 38], fill=a2)
    else:  # globe
        c.ellipse([820, 40, 1220, 440], outline=a2, width=5)
        for dy in (-120, 0, 120):
            c.arc([820, 40 + 200 + dy - 70, 1220, 40 + 200 + dy + 70], 0, 360, fill=a1, width=3)
        c.arc([920, 40, 1120, 440], 0, 360, fill=a1, width=3)
        c.line([(1020, 40), (1020, 440)], fill=a1, width=3)
    im = Image.alpha_composite(im.convert("RGBA"), calque).convert("RGB")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 14, H], fill=accent)
    d.text((60, 44), (categorie or "Algeria Tech").upper(), font=_police(30), fill=accent)
    lignes = textwrap.wrap(titre, width=30)[:5]
    taille = 64 if len(lignes) <= 3 else 54
    y = 470 - (len(lignes) - 1) * (taille + 8) // 2 + 20
    for ligne in lignes:
        d.text((62, y + 3), ligne, font=_police(taille), fill=(0, 0, 0))
        d.text((60, y), ligne, font=_police(taille), fill=(255, 255, 255))
        y += taille + 8
    d.text((60, H - 56), "Algeria Tech · algeriatechnews.com", font=_police(24, False), fill=(200, 210, 225))
    Path(sortie).parent.mkdir(parents=True, exist_ok=True)
    im.save(sortie, quality=90)
    return sortie


def carte_interactive(ident, md_path):
    """Génère interactifs/<id>.html avec le MÊME moteur qu'Article Interactif, appelé directement (client de test Flask, comme
    scripts/interactif_job.py sur GitHub Actions) : aucun serveur à lancer, pas besoin du port 5000. False en cas d'échec."""
    import os
    try:
        os.environ.setdefault("ALGERIA_TECH_ROOT", str(RACINE))
        sys.path.insert(0, str(RACINE / "article-interactif"))
        from app import app  # noqa: E402  (article-interactif/app.py ; lit sa clé IA dans article-interactif/.env)
        md = Path(md_path).read_text(encoding="utf-8")
        entete, corps = decouper(md)
        client = app.test_client()
        texte = f"# {champ(entete, 'titre')}\n\n{champ(entete, 'extrait')}\n\n{corps.strip()}"
        src = re.search(r"https?://[^\s)\]]+", champ(entete, "source")) or re.search(r"https?://[^\s)\]]+", corps)
        gen = client.post("/api/generate", json={
            "text": texte, "mode": "real", "primary_color": "#0d3b24", "accent_color": "#d21034", "dark_mode": False,
            "source_url": src.group(0) if src else "", "gallery": [], "widgets": {}, "medias": {}}).get_json(silent=True) or {}
        if gen.get("error"):
            print("carte interactive : génération refusée —", str(gen["error"])[:200])
            return False
        rendu = client.post("/api/render", json=gen).get_json(silent=True) or {}
        if rendu.get("error") or len(rendu.get("html", "")) < 5000:
            print("carte interactive : rendu en échec")
            return False
        dossier = RACINE / "interactifs"
        dossier.mkdir(exist_ok=True)
        (dossier / f"{ident}.html").write_text(rendu["html"], encoding="utf-8")
        entete2 = regler(entete, "interactif", f"/interactifs/{ident}.html")
        Path(md_path).write_text(f"---\n{entete2}\n---\n\n{corps.strip()}\n", encoding="utf-8", newline="\n")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"carte interactive impossible : {type(e).__name__} {str(e)[:160]}")
        return False


def reparer(chemin, interactif=True):
    chemin = Path(chemin)
    ident = chemin.stem
    md = chemin.read_text(encoding="utf-8")
    entete, corps = decouper(md)
    notes = []
    # 1) rubrique « À retenir » : une seule, titre propre ; le champ aretenir est rempli depuis les puces
    puces = []
    m = re.search(r"^#{1,3}\s*[^\n]*retenir\s*$\n([\s\S]*?)(?=^#{1,3}\s|\Z)", corps, re.M | re.I)
    if m:
        puces = [re.sub(r"^[-*]\s*", "", ligne).strip() for ligne in m.group(1).splitlines() if re.match(r"\s*[-*]\s+\S", ligne)]
    corps = re.sub(r"^#{1,3}\s*[^\n]*retenir\s*$\n[\s\S]*?(?=^#{1,3}\s|\Z)", "", corps, flags=re.M | re.I).rstrip()
    if not champ(entete, "aretenir") and puces:
        entete = regler(entete, "aretenir", " | ".join(puces).replace('"', "'"))
        notes.append("champ « À retenir » renseigné")
    if puces:
        corps += "\n\n## À retenir\n\n" + "\n".join(f"- {p}" for p in puces) + "\n"
        notes.append("rubrique « À retenir » unique")
    corps = reparer_tableaux(corps)   # tableau Markdown : caractère parasite après la séparation
    # 2) caractères corrompus : on retire le symbole (il ne peut pas être deviné)
    if "�" in corps or "�" in entete:
        corps, entete = corps.replace("�", ""), entete.replace("�", "")
        notes.append("caractères corrompus retirés")
    # 3) image : illustration du titre si absente
    img = champ(entete, "image")
    if not img or not (RACINE / img.lstrip("/")).exists():
        rel = f"images/{ident}.jpg"
        illustration(champ(entete, "titre"), champ(entete, "categorie"), RACINE / rel)
        entete = regler(entete, "image", rel)
        notes.append(f"illustration générée : {rel}")
    chemin.write_text(f"---\n{entete}\n---\n\n{corps.lstrip()}", encoding="utf-8", newline="\n")
    # 4) carte interactive
    if interactif and not champ(entete, "interactif"):
        if carte_interactive(ident, chemin):
            notes.append("carte interactive générée")
        else:
            notes.append("carte interactive NON générée (voir message ci-dessus)")
    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cible")
    ap.add_argument("--sans-interactif", action="store_true")
    ap.add_argument("--verifier", action="store_true")
    a = ap.parse_args()
    chemin = Path(a.cible)
    if not chemin.suffix:
        chemin = RACINE / "articles" / f"{a.cible}.md"
    try:
        entete, corps = decouper(chemin.read_text(encoding="utf-8"))
        bloquants, reparables = defauts(entete, corps)
        for b in bloquants:
            print("BLOQUANT :", b)
        for r in reparables:
            print("réparable :", r)
        if a.verifier:
            return 3 if bloquants else 0
        for n in reparer(chemin, not a.sans_interactif):
            print("fait :", n)
        return 3 if bloquants else 0
    except Exception as e:  # noqa: BLE001
        print(f"ERREUR {type(e).__name__} : {e}")
        return 4


if __name__ == "__main__":
    sys.exit(main())
