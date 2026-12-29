"""Habillage « Flash Culture » : version verticale (1080x1920) de l'habillage des flashs d'algeriatechnews.com
(« L'info en 30 s » / « Flash Info ») : même dégradé aux couleurs du drapeau, mêmes badges rouge/vert + date, titre à barre jaune,
photo ou clip plein cadre avec dégradés de lisibilité, crédits, sous-titres mot à mot (mot courant en jaune), barre de progression jaune,
intro et fin animées, jingles et tapis musical qui baisse sous la voix (mixage commun : express.mixer_et_assembler).
"""
import hashlib
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import express as X  # noqa: E402

W, H = 1080, 1920
FPS = X.FPS
VERT, ROUGE, JAUNE = X.VERT, X.ROUGE, X.JAUNE
LOGOS = {"mosaic": X.RACINE / "assets" / "culture" / "logo-algerian-mosaic-rond.png",
         "babdjdid": X.RACINE / "assets" / "culture" / "logo-bab-djdid-rond.png"}
NOMS = {"mosaic": "Algerian Mosaic", "babdjdid": "Bab Djdid"}
RESEAUX = {"mosaic": ["YouTube @algerianmosaic", "TikTok @bastaps", "Facebook /algerianmosaic"],
           "babdjdid": ["YouTube @BabDjdid"]}
CANAL = {"v": "mosaic"}                                   # chaîne qui publie la vidéo (logo principal)


def autre_canal() -> str:
    return "babdjdid" if CANAL["v"] == "mosaic" else "mosaic"
INTRO, FIN = X.INTRO, X.FIN


def arabe(texte: str) -> str:
    """Texte arabe prêt à dessiner (Pillow + raqm gère les lettres reliées et le sens de lecture)."""
    if not re.search(r"[؀-ۿ]", texte):
        return texte
    from PIL import features
    if features.check("raqm"):
        return texte
    from arabic_reshaper import reshape
    from bidi.algorithm import get_display
    return get_display(reshape(texte))


def _logo(cote: int, canal: str = ""):
    LOGO = LOGOS[canal or CANAL["v"]]
    if not LOGO.is_file():
        return None
    return Image.open(LOGO).convert("RGBA").resize((cote, cote), Image.LANCZOS)


def _ease(t: float) -> float:
    t = min(max(t, 0.0), 1.0)
    return 1 - (1 - t) ** 3


def fond_marque(decalage: float = 0.0) -> Image.Image:
    """Dégradé vert -> rouge sombre (comme les flashs), reflet diagonal animable (decalage 0..1)."""
    fond = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(fond)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(VERT[i] * (1 - t) * 0.8 + ROUGE[i] * t * 0.55) for i in range(3)))
    if decalage:
        reflet = Image.new("L", (W, H), 0)
        cy = int(-H * 0.4 + decalage * H * 1.8)
        ImageDraw.Draw(reflet).polygon([(0, cy), (W, cy - 200), (W, cy - 360), (0, cy - 160)], fill=70)
        fond.paste(Image.new("RGB", (W, H), (255, 255, 255)), (0, 0), reflet.filter(ImageFilter.GaussianBlur(40)))
    return fond


def _badge(d, x, y, texte, couleur, f, h=54):
    texte = arabe(texte)
    w = int(f.getlength(texte)) + 36
    d.rounded_rectangle((x, y, x + w, y + h), radius=10, fill=(*couleur, 240))
    d.text((x + 18, y + h // 2), texte, font=f, fill="white", anchor="lm")
    return x + w


def _lignes(f, texte: str, largeur: int) -> list:
    lignes, cour = [], ""
    for m in texte.split():
        essai = f"{cour} {m}".strip()
        if f.getlength(arabe(essai)) <= largeur:
            cour = essai
        else:
            lignes.append(cour)
            cour = m
    lignes.append(cour)
    return lignes


def intro(t: float, nom: str, rubrique: str, date_txt: str) -> Image.Image:
    """Intro animée : reflet, logo qui grossit, nom de l'émission qui glisse, badge de rubrique + date."""
    img = fond_marque(t / INTRO)
    d = ImageDraw.Draw(img, "RGBA")
    e = _ease(t / 0.9)
    cote = int(420 * (0.55 + 0.45 * e))
    logo = _logo(cote)
    cy = H // 2 - 330
    if logo:
        logo.putalpha(logo.getchannel("A").point(lambda a: int(a * e)))
        img.paste(logo, (W // 2 - cote // 2, cy - cote // 2), logo)
    e2 = _ease((t - 0.35) / 0.8)
    f1, f2, fx = X.police(104), X.police(40), X.police(34)
    fa = X.police(46)
    wa = int(fa.getlength("ALGÉRIE")) + 70
    ya = H // 2 - 92
    d.rounded_rectangle((W // 2 - wa // 2, ya, W // 2 + wa // 2, ya + 66), radius=14, fill=(*JAUNE, int(255 * e2)))
    d.text((W // 2, ya + 33), "ALGÉRIE", font=fa, fill=(20, 20, 20, int(255 * e2)), anchor="mm")
    y = H // 2 + 40
    x = int(W // 2 + (1 - e2) * 260)
    d.text((x, y), nom.upper(), font=f1, fill=(255, 255, 255, int(255 * e2)), anchor="mm")
    d.rectangle((W // 2 - int(330 * e2), y + 70, W // 2 + int(330 * e2), y + 78), fill=(*JAUNE, int(255 * e2)))
    e3 = _ease((t - 0.8) / 0.6)
    if e3 > 0:
        fr = X.police(34)
        lab = arabe(rubrique.upper())
        wb = int(fr.getlength(lab)) + 36
        wd = int(f2.getlength(arabe(date_txt)))
        x0 = W // 2 - (wb + 24 + wd) // 2
        _badge(d, x0, y + 120, rubrique.upper(), ROUGE, fr)
        d.text((x0 + wb + 24, y + 147), arabe(date_txt), font=f2, fill=(255, 255, 255, int(255 * e3)), anchor="lm")
    return img


def fin(t: float, tagline: str, pastille: str) -> Image.Image:
    """Fin animée : logo de la chaîne et de l'autre chaîne, phrase de renvoi, réseaux de la chaîne."""
    img = fond_marque(1 - t / FIN)
    d = ImageDraw.Draw(img, "RGBA")
    e = _ease(t / 0.7)
    for canal, cote, cx, haut in ((CANAL["v"], 360, W // 2 - 250, 440), (autre_canal(), 280, W // 2 + 270, 480)):
        logo = _logo(cote, canal)
        if logo:
            logo.putalpha(logo.getchannel("A").point(lambda a: int(a * e)))
            img.paste(logo, (cx - cote // 2, haut - int((1 - e) * 40)), logo)
        d.text((cx, haut + cote + 44), NOMS[canal], font=X.police(40), fill=(255, 255, 255, int(255 * e)), anchor="mm")
    e2 = _ease((t - 0.4) / 0.7)
    f = X.police(44)
    for i, l in enumerate(_lignes(f, tagline, 900)):
        d.text((W // 2, 990 + i * 60), arabe(l), font=f, fill=(255, 255, 255, int(255 * e2)), anchor="mm")
    fp = X.police(54)
    wp = int(fp.getlength(arabe(pastille))) + 80
    d.rounded_rectangle((W // 2 - wp // 2, 1120, W // 2 + wp // 2, 1210), radius=16, fill=(*JAUNE, int(255 * e2)))
    d.text((W // 2, 1165), arabe(pastille), font=fp, fill=(20, 20, 20, int(255 * e2)), anchor="mm")
    fr = X.police(38, grasse=False)
    for i, ligne in enumerate(RESEAUX[CANAL["v"]]):
        d.text((W // 2, 1300 + i * 58), ligne, font=fr, fill=(255, 255, 255, int(235 * e2)), anchor="mm")
    return img


def calque(titre: str, rubrique: str, date_txt: str, marque: str) -> Image.Image:
    """Calque permanent du corps : dégradés de lisibilité, logo + badges (marque, rubrique), date, titre à barre jaune."""
    c = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grad = Image.new("L", (1, H))
    for y in range(H):
        haut = max(0.0, 1 - y / (H * 0.30)) ** 1.6 * 175
        bas = max(0.0, (y - H * 0.55) / (H * 0.45)) ** 1.5 * 215
        grad.putpixel((0, y), int(max(haut, bas)))
    c.paste(Image.new("RGBA", (W, H), (0, 0, 0, 255)), (0, 0), grad.resize((W, H)))
    d = ImageDraw.Draw(c)
    x0, y0 = 40, 56
    logo = _logo(110)
    if logo:
        c.paste(logo, (x0, y0 - 6), logo)
        xb = x0 + 128
    else:
        xb = x0
    fm = X.police(30)
    x = _badge(d, xb, y0 + 20, marque, ROUGE, fm, 56)
    fv = fm
    while int(fv.getlength(arabe(rubrique.upper()))) + 36 + x + 12 > W - 30 and fv.size > 20:
        fv = X.police(fv.size - 2)
    x = _badge(d, x + 12, y0 + 20, rubrique.upper(), VERT, fv, 56)
    fa = X.police(26)
    wa = int(fa.getlength("ALGÉRIE")) + 28
    d.rounded_rectangle((xb, y0 + 84, xb + wa, y0 + 118), radius=8, fill=(*JAUNE, 255))
    d.text((xb + wa // 2, y0 + 101), "ALGÉRIE", font=fa, fill=(20, 20, 20), anchor="mm")
    d.text((xb + wa + 14, y0 + 101), arabe(date_txt), font=X.police(28, grasse=False), fill=(240, 240, 240), anchor="lm")
    ft = X.police(54)
    for i, ligne in enumerate(_lignes(ft, titre, 930)[:3]):
        yy = 210 + i * 70
        d.rectangle((x0, yy - 8, x0 + 9, yy + 52), fill=JAUNE)
        d.text((x0 + 28, yy + 48), arabe(ligne), font=ft, fill="white", anchor="ls")
    autre = _logo(84, autre_canal())
    if autre:
        c.paste(autre, (W - 124, H - 430), autre)
        fs = X.police(24)
        d.text((W - 82, H - 330), "À voir aussi", font=fs, fill="white", anchor="mm")
        d.text((W - 82, H - 300), NOMS[autre_canal()], font=X.police(22), fill=JAUNE, anchor="mm")
    return c


def credit_png(texte: str) -> Image.Image:
    """Crédit en bas de l'image : nettoyé (dates, « Photographe ») et réduit pour tenir dans la largeur."""
    texte = re.sub(r"\s*\([^)]*\)", "", texte)
    texte = re.sub(r"\.\s*Photographe", "", texte)
    c = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(c)
    taille = 26
    f = X.police(taille, grasse=False)
    while f.getlength(arabe(texte)) > W - 70 and taille > 16:
        taille -= 1
        f = X.police(taille, grasse=False)
    d.text((W // 2, H - 118), arabe(texte), font=f, fill=(235, 235, 235, 225), anchor="mm")
    return c


def _ts(s: float) -> str:
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def sous_titres(scenes_mots: list, decal: float, fin_corps: float, sortie: Path):
    """Sous-titres mot à mot (ASS) comme les flashs : blocs de 4 mots, mot prononcé en jaune. scenes_mots = [(mots, debut_scene)]."""
    lignes = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
              "[V4+ Styles]",
              "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
              "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
              "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
              f"Style: S,{X.police_ass()},74,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,4.5,2,2,70,70,600,1",
              "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for mots, t0 in scenes_mots:
        blocs = [mots[i:i + 4] for i in range(0, len(mots), 4)]
        for b, bloc in enumerate(blocs):
            fin_bloc = blocs[b + 1][0]["debut"] + t0 if b + 1 < len(blocs) else min(bloc[-1]["fin"] + t0 + 0.5, fin_corps - decal)
            for k, m in enumerate(bloc):
                debut = m["debut"] + t0
                fin = bloc[k + 1]["debut"] + t0 if k + 1 < len(bloc) else fin_bloc
                txt = " ".join((r"{\c&H00D4FF&}" + x["mot"] + r"{\c&HFFFFFF&}") if j == k else x["mot"] for j, x in enumerate(bloc))
                lignes.append(f"Dialogue: 0,{_ts(debut + decal)},{_ts(fin + decal)},S,,0,0,0,,{txt}")
    sortie.write_text("\n".join(lignes), encoding="utf-8")


# ── Plans (photo Ken Burns, clip, fond de marque) ────────────────────────────
def _encoder(args: list, sortie: Path, cwd=None):
    X.ffmpeg(*args, "-an", "-r", FPS, "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", sortie, cwd=cwd)


def _recadrer(img: Image.Image, largeur: int, hauteur: int) -> Image.Image:
    k = max(largeur / img.width, hauteur / img.height)
    img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
    x = (img.width - largeur) // 2
    y = max(0, int((img.height - hauteur) * 0.4))
    return img.crop((x, y, x + largeur, y + hauteur))


def plan_photo(img: Image.Image, d: float, sortie: Path, graine: str):
    f = sortie.with_suffix(".jpg")
    _recadrer(img.convert("RGB"), int(W * 1.5), int(H * 1.5)).save(f, quality=92)
    n = int(d * FPS) + 1
    ax, ay = [(0.5, 0.5), (0.35, 0.4), (0.65, 0.4), (0.5, 0.3)][int(hashlib.md5(graine.encode()).hexdigest(), 16) % 4]
    kb = f"zoompan=z='min(1+{0.14 / n:.6f}*on,1.14)':x='(iw-iw/zoom)*{ax}':y='(ih-ih/zoom)*{ay}':d={n}:s={W}x{H}:fps={FPS}"
    _encoder(["-i", f, "-vf", kb, "-t", f"{d:.3f}"], sortie)


def plan_clip(source: Path, d: float, sortie: Path):
    dur = X.duree(source)
    debut = max(0.0, (dur - d) / 2) if dur > d else 0.0
    boucle = ["-stream_loop", "-1"] if dur < d else []
    _encoder([*boucle, "-ss", f"{debut:.2f}", "-i", source, "-t", f"{d:.3f}", "-vf",
              f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS}"], sortie)


def plan_marque(d: float, sortie: Path, graine: str):
    plan_photo(fond_marque(), d, sortie, graine)


def monter_corps(plans: list, d_corps: float, titre: str, rubrique: str, date_txt: str, marque: str,
                 scenes_mots: list, dossier: Path, sortie: Path):
    """Corps : plans coupés sur les scènes + habillage + crédits + sous-titres + barre de progression (voix à t = 0,15 s)."""
    calque(titre, rubrique, date_txt, marque).save(dossier / "habillage.png")
    Image.new("RGBA", (W, 8), (*JAUNE, 255)).save(dossier / "barre.png")
    entrees, filtres = [], []
    for p in plans:
        entrees += ["-i", p["fichier"]]
    n = len(plans)
    filtres.append("".join(f"[{i}:v]" for i in range(n)) + f"concat=n={n}:v=1:a=0[base]")
    entrees += ["-loop", "1", "-i", dossier / "habillage.png", "-loop", "1", "-i", dossier / "barre.png"]
    filtres.append(f"[base][{n}:v]overlay=0:0[h0]")
    filtres.append(f"[h0][{n + 1}:v]overlay=x='-w+w*t/{d_corps:.3f}':y=H-8[h1]")
    cour, k = "[h1]", n + 2
    for i, p in enumerate(plans):
        if p.get("credit"):
            f = dossier / f"credit{i}.png"
            credit_png(p["credit"]).save(f)
            entrees += ["-loop", "1", "-i", f]
            filtres.append(f"{cour}[{k}:v]overlay=0:0:enable='between(t,{p['debut']:.2f},{p['debut'] + p['duree']:.2f})'[c{i}]")
            cour, k = f"[c{i}]", k + 1
    sous_titres(scenes_mots, 0.15, d_corps, dossier / "st.ass")
    filtres.append(f"{cour}ass=st.ass,format=yuv420p[v]")
    X.ffmpeg(*entrees, "-filter_complex", ";".join(filtres), "-map", "[v]", "-t", f"{d_corps:.3f}", "-an", "-r", FPS,
             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", sortie, cwd=dossier)
