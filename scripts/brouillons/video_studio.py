"""Studio vidéo Algeria Tech — 10 formats de vidéo d'actualité fabriqués localement (Pillow + numpy + ffmpeg), SANS Google Flow.

Pensé comme remplaçant pro quand Flow manque de quota : motion design image par image, habillage de marque, musique + jingles du site,
voix off (edge-tts) pour les formats « parlés ». Aucune donnée n'est inventée : chaque format ne met en scène que les faits fournis
dans la fiche (`Fiche`), tirés de l'article.

Formats : 1 jt · 2 chiffres · 3 liens · 4 explainer · 5 cinetique · 6 comparaison · 7 frise · 8 declaration · 9 cine · 10 vertical
Usage   : python video_studio.py <fiche.json> <format|tous> <dossier_sortie> [--apercu]
"""
import asyncio
import json
import math
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.stdout.reconfigure(encoding="utf-8")
RACINE = Path(__file__).resolve().parents[2]
ASSETS = RACINE / "assets" / "express"
FPS = 25
FORMATS = ["jt", "chiffres", "liens", "explainer", "cinetique", "comparaison", "frise", "declaration", "cine", "vertical"]
VOIX = "fr-FR-DeniseNeural"


# ── Outils ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def police(taille, style="b"):
    noms = {"b": "segoeuib.ttf", "l": "segoeuil.ttf", "r": "segoeui.ttf", "k": "seguibl.ttf"}
    for base in ("C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/", ""):
        try:
            return ImageFont.truetype(base + noms.get(style, "segoeuib.ttf"), int(taille))
        except OSError:
            continue
    return ImageFont.load_default()


def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def lerp(a, b, t):
    return a + (b - a) * t


def sortie(x):          # easeOutCubic
    x = clamp(x)
    return 1 - (1 - x) ** 3


def entree_sortie(x):   # easeInOutCubic
    x = clamp(x)
    return 4 * x ** 3 if x < .5 else 1 - (-2 * x + 2) ** 3 / 2


def rebond(x):          # easeOutBack
    x = clamp(x)
    c1, c3 = 1.70158, 2.70158
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


def seg(t, a, b):       # progression 0→1 de t entre a et b
    return clamp((t - a) / max(1e-6, b - a))


def coupe(texte, f, largeur, max_lignes=6):
    mots, lignes, cur = str(texte).split(), [], ""
    for m in mots:
        essai = (cur + " " + m).strip()
        if f.getlength(essai) <= largeur or not cur:
            cur = essai
        else:
            lignes.append(cur)
            cur = m
    if cur:
        lignes.append(cur)
    if len(lignes) > max_lignes:
        lignes = lignes[:max_lignes]
        lignes[-1] = lignes[-1].rstrip(" ,.;:") + "…"
    return lignes


def fondu(c, a):
    return (c[0], c[1], c[2], int(255 * clamp(a)))


class Fiche:
    """Contenu éditorial d'une vidéo : uniquement des faits de l'article."""

    def __init__(self, d):
        self.__dict__.update(d)
        self.accent = tuple(d.get("accent", (255, 196, 70)))
        self.c1 = tuple(d.get("c1", (10, 22, 48)))
        self.c2 = tuple(d.get("c2", (34, 20, 80)))
        self.photo = RACINE / d["photo"] if d.get("photo") else None


# ── Décor animé ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
class Decor:
    """Fond dégradé + halos qui dérivent + poussière lumineuse, calculé à la demande."""

    def __init__(self, fiche, W, H, graine=1):
        self.W, self.H, self.f = W, H, fiche
        y = np.linspace(0, 1, H)[:, None, None]
        c1, c2 = np.array(fiche.c1, float), np.array(fiche.c2, float)
        base = (c1 * (1 - y) + c2 * y) * np.ones((1, W, 1))
        self.base = Image.fromarray(base.astype("uint8"), "RGB")
        rnd = random.Random(graine)
        self.halos = []
        for k in range(3):
            r = int(min(W, H) * rnd.uniform(.35, .6))
            im = Image.new("RGBA", (r * 2, r * 2), (0, 0, 0, 0))
            col = fiche.accent if k == 0 else tuple(int(v * 0.6 + 40) for v in fiche.c2)
            ImageDraw.Draw(im).ellipse([r // 3, r // 3, r * 2 - r // 3, r * 2 - r // 3], fill=col + (70 if k == 0 else 90,))
            self.halos.append((im.filter(ImageFilter.GaussianBlur(r // 3)), rnd.uniform(0, 6.28), rnd.uniform(.15, .35)))
        self.pous = [(rnd.random(), rnd.random(), rnd.uniform(.4, 1.4), rnd.uniform(1.5, 4)) for _ in range(46)]

    def image(self, t):
        im = self.base.copy()
        W, H = self.W, self.H
        for i, (h, ph, v) in enumerate(self.halos):
            x = int(W * (.2 + .6 * (.5 + .5 * math.sin(t * v + ph))) - h.width / 2)
            y = int(H * (.2 + .6 * (.5 + .5 * math.cos(t * v * .8 + ph * 2))) - h.height / 2)
            im.paste(h, (x, y), h)
        d = ImageDraw.Draw(im, "RGBA")
        for px, py, v, r in self.pous:
            y = (py - t * v * .03) % 1.0
            a = int(40 + 50 * (.5 + .5 * math.sin(t * 2 * v + px * 9)))
            d.ellipse([px * W - r, y * H - r, px * W + r, y * H + r], fill=self.f.accent + (a,))
        return im


def habillage(im, t, duree, fiche, k=1.0, vertical=False):
    """Marque, pastille de rubrique, barre de progression et fondus début / fin — communs à tous les formats."""
    W, H = im.size
    d = ImageDraw.Draw(im, "RGBA")
    # barre de progression
    d.rectangle([0, H - 7 * k, W * (t / duree), H], fill=fiche.accent + (230,))
    # marque
    f = police(26 * k, "b")
    d.text((38 * k, H - 64 * k), "ALGERIA", font=f, fill=(255, 255, 255, 235))
    d.text((38 * k + f.getlength("ALGERIA "), H - 64 * k), "TECH", font=f, fill=fiche.accent + (255,))
    # pastille rubrique
    if not vertical:
        ft = police(22 * k, "b")
        w = ft.getlength(fiche.cat.upper()) + 36 * k
        d.rounded_rectangle([W - w - 36 * k, 30 * k, W - 36 * k, 30 * k + 40 * k], 20 * k, fill=fiche.accent + (235,))
        d.text((W - w - 36 * k + 18 * k, 36 * k), fiche.cat.upper(), font=ft, fill=(18, 18, 24, 255))
    # fondus noir
    a = 0
    if t < .45:
        a = 1 - t / .45
    elif t > duree - .6:
        a = (t - (duree - .6)) / .6
    if a > 0:
        im = Image.blend(im, Image.new("RGB", im.size, (0, 0, 0)), clamp(a))
    return im


def mots_revele(d, texte, f, x, y, largeur, t0, t, couleur=(255, 255, 255), accent=None, pas=.11, interligne=1.2, centre=False):
    """Texte qui apparaît mot à mot (glissement + fondu) ; les mots chiffrés ou en capitale prennent la couleur d'accent."""
    lignes = coupe(texte, f, largeur, 8)
    n, h = 0, f.size * interligne
    for i, ligne in enumerate(lignes):
        w_ligne = f.getlength(ligne)
        cx = x + ((largeur - w_ligne) / 2 if centre else 0)
        for mot in ligne.split():
            p = sortie(seg(t, t0 + n * pas, t0 + n * pas + .35))
            if p > 0:
                fort = accent and (any(c.isdigit() for c in mot) or (mot[:1].isupper() and len(mot) > 3 and n > 0))
                col = (accent if fort else couleur)
                d.text((cx, y + i * h + (1 - p) * 22), mot, font=f, fill=col + (int(255 * p),))
            cx += f.getlength(mot + " ")
            n += 1
    return n


# ── Formats ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def f_jt(fiche, W, H):
    D = 26.0
    dec = Decor(fiche, W, H, 3)
    ph = Image.open(fiche.photo).convert("RGB") if fiche.photo else None
    ticker = "   •   ".join(fiche.points) + "   •   "
    ft, fr = police(40, "k"), police(24, "b")

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        # panneau photo à droite (travelling lent)
        px, py, pw, ph_ = 700, 120, 520, 330
        if ph:
            z = 1.08 + .06 * (t / D)
            g = ph.resize((int(pw * z), int(ph_ * z * ph.height / ph.width * pw / ph_ if False else ph_ * z)))
            g = ImageOps_cover(ph, int(pw * z), int(ph_ * z))
            ox, oy = (g.width - pw) // 2, (g.height - ph_) // 2
            im.paste(g.crop((ox, oy, ox + pw, oy + ph_)), (px, py))
        else:
            d.rounded_rectangle([px, py, px + pw, py + ph_], 6, fill=fiche.accent + (60,))
        d.rectangle([px - 8, py - 8, px + pw + 8, py + ph_ + 8], outline=fiche.accent + (255,), width=4)
        # titre à gauche
        p = sortie(seg(t, .4, 1.4))
        d.rectangle([60, 150, 60 + 12, 150 + 300 * p], fill=fiche.accent + (255,))
        mots_revele(d, fiche.titre, ft, 96, 150, 560, .8, t, accent=fiche.accent, pas=.12)
        # bandeau bas : défilant d'abord, étiquette ensuite (elle masque le départ du texte)
        by = H - 190
        ap = sortie(seg(t, 1.0, 1.8))
        oy = (1 - ap) * 200
        d.rectangle([0, by - 6 + oy, W, by - 2 + oy], fill=fiche.accent + (255,))
        d.rectangle([0, by + oy, W, by + 74 + oy], fill=(14, 18, 32, 255))
        lw = fr.getlength(ticker)
        x0 = 280 + W - ((t - 1.5) * 150) % (lw + W)
        for k in range(3):
            d.text((x0 + (k - 1) * lw, by + 20 + oy), ticker, font=fr, fill=(255, 255, 255, 255))
        d.rectangle([0, by + oy, 262, by + 74 + oy], fill=fiche.accent + (255,))
        d.text((24, by + 18 + oy), "FLASH INFO", font=fr, fill=(18, 18, 24, 255))
        return habillage(im, t, D, fiche)
    return D, rendre


def ImageOps_cover(im, w, h):
    s = max(w / im.width, h / im.height)
    r = im.resize((max(w, int(im.width * s) + 1), max(h, int(im.height * s) + 1)), Image.BILINEAR)
    ox, oy = (r.width - w) // 2, (r.height - h) // 2
    return r.crop((ox, oy, ox + w, oy + h))


def f_chiffres(fiche, W, H):
    D = 24.0
    dec = Decor(fiche, W, H, 5)
    cartes = fiche.chiffres[:4]
    fn, fl, ft = police(88, "k"), police(26, "b"), police(46, "k")

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        p = sortie(seg(t, .3, 1.0))
        d.text((70, 60 - (1 - p) * 30), "LES CHIFFRES CLÉS", font=ft, fill=(255, 255, 255, int(255 * p)))
        d.rectangle([70, 124, 70 + 220 * p, 130], fill=fiche.accent + (255,))
        cw, ch, gx, gy = 540, 215, 40, 36
        for i, (val, pre, suf, label, dec_) in enumerate(cartes):
            col, lig = i % 2, i // 2
            x, y = 70 + col * (cw + gx), 170 + lig * (ch + gy)
            q = sortie(seg(t, 1.0 + i * .55, 1.9 + i * .55))
            if q <= 0:
                continue
            xo = (1 - q) * 60
            d.rounded_rectangle([x + xo, y, x + cw + xo, y + ch], 22, fill=(255, 255, 255, int(26 * q)), outline=fiche.accent + (int(150 * q),), width=2)
            v = val * sortie(seg(t, 1.2 + i * .55, 3.2 + i * .55))
            txt = (pre + f"{v:,.{dec_}f}".replace(",", " ").replace(".", ",") + suf)
            fz = fn
            while fz.getlength(txt) > cw - 56 and fz.size > 40:
                fz = police(fz.size - 6, "k")
            d.text((x + 28 + xo, y + 24 + (88 - fz.size) // 2), txt, font=fz, fill=fiche.accent + (int(255 * q),))
            for k, l in enumerate(coupe(label, fl, cw - 56, 2)):
                d.text((x + 30 + xo, y + 132 + k * 32), l, font=fl, fill=(235, 238, 245, int(255 * q)))
            bw = (cw - 56) * sortie(seg(t, 1.4 + i * .55, 3.4 + i * .55)) * min(1.0, abs(val) / max(abs(val), 1))
            d.rounded_rectangle([x + 28 + xo, y + ch - 20, x + 28 + xo + bw, y + ch - 12], 4, fill=fiche.accent + (200,))
        return habillage(im, t, D, fiche)
    return D, rendre


def f_liens(fiche, W, H):
    D = 26.0
    dec = Decor(fiche, W, H, 7)
    centre, sats = fiche.liens["centre"], fiche.liens["satellites"]
    fc, fs, fsub = police(40, "k"), police(30, "b"), police(22, "r")
    cx, cy, R = W // 2, H // 2 + 10, 255
    pos = [(cx + R * 1.35 * math.cos(-math.pi / 2 + i * 2 * math.pi / len(sats)), cy + R * .78 * math.sin(-math.pi / 2 + i * 2 * math.pi / len(sats))) for i in range(len(sats))]

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        for i, (x, y) in enumerate(pos):
            p = sortie(seg(t, 1.5 + i * .8, 2.5 + i * .8))
            if p <= 0:
                continue
            ex, ey = lerp(cx, x, p), lerp(cy, y, p)
            d.line([(cx, cy), (ex, ey)], fill=fiche.accent + (120,), width=3)
            if p >= 1:
                for k in range(2):                                  # paquets de données qui circulent
                    u = ((t * .35 + i * .21 + k * .5) % 1.0)
                    px, py = lerp(cx, x, u), lerp(cy, y, u)
                    d.ellipse([px - 6, py - 6, px + 6, py + 6], fill=fiche.accent + (255,))
        pulse = 1 + .05 * math.sin(t * 3)
        r0 = 92 * pulse * rebond(seg(t, .5, 1.3))
        d.ellipse([cx - r0 - 14, cy - r0 - 14, cx + r0 + 14, cy + r0 + 14], outline=fiche.accent + (110,), width=3)
        d.ellipse([cx - r0, cy - r0, cx + r0, cy + r0], fill=fiche.accent + (255,))
        for k, l in enumerate(coupe(centre, fc, 170, 3)):
            d.text((cx, cy + (k - (len(coupe(centre, fc, 170, 3)) - 1) / 2) * 44), l, font=fc, fill=(18, 18, 24, 255), anchor="mm")
        for i, ((lab, sub), (x, y)) in enumerate(zip(sats, pos)):
            p = rebond(seg(t, 2.2 + i * .8, 3.0 + i * .8))
            if p <= 0:
                continue
            w = max(fs.getlength(lab), fsub.getlength(sub)) + 44
            d.rounded_rectangle([x - w / 2 * p, y - 44 * p, x + w / 2 * p, y + 44 * p], 22, fill=(20, 26, 46, 235), outline=fiche.accent + (255,), width=3)
            if p > .85:
                d.text((x, y - 12), lab, font=fs, fill=(255, 255, 255, 255), anchor="mm")
                d.text((x, y + 20), sub, font=fsub, fill=fiche.accent + (255,), anchor="mm")
        d.text((W // 2, 52), fiche.liens["titre"].upper(), font=police(30, "b"), fill=(255, 255, 255, 235), anchor="mm")
        return habillage(im, t, D, fiche)
    return D, rendre


def f_explainer(fiche, W, H):
    D = 26.0
    dec = Decor(fiche, W, H, 9)
    etapes = fiche.etapes[:4]
    fn, ft, fx = police(54, "k"), police(30, "b"), police(24, "r")
    n = len(etapes)
    cw = (W - 160) / n

    def picto(d, cx, cy, kind, p, col):
        r = 54 * p
        if kind == 0:   # base de données
            for k in range(3):
                d.ellipse([cx - r, cy - r + k * 26 * p - 14, cx + r, cy - r + k * 26 * p + 22], outline=col, width=5)
            d.line([(cx - r, cy - r + 8), (cx - r, cy + r - 22)], fill=col, width=5)
            d.line([(cx + r, cy - r + 8), (cx + r, cy + r - 22)], fill=col, width=5)
        elif kind == 1:  # éclair / vitesse
            d.polygon([(cx + 8 * p, cy - r), (cx - 34 * p, cy + 8 * p), (cx - 2 * p, cy + 8 * p), (cx - 10 * p, cy + r), (cx + 36 * p, cy - 10 * p), (cx + 4 * p, cy - 10 * p)], outline=col, width=5)
        elif kind == 2:  # bouclier
            d.polygon([(cx, cy - r), (cx + r, cy - r * .55), (cx + r * .8, cy + r * .5), (cx, cy + r), (cx - r * .8, cy + r * .5), (cx - r, cy - r * .55)], outline=col, width=5)
            d.line([(cx - 20 * p, cy), (cx - 4 * p, cy + 18 * p), (cx + 24 * p, cy - 20 * p)], fill=col, width=6)
        else:            # graphique
            for k, h in enumerate((.4, .7, 1.0)):
                d.rectangle([cx - r + k * r * .7, cy + r - 2 * r * h * p, cx - r + k * r * .7 + r * .5, cy + r], outline=col, width=5)

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        d.text((70, 50), fiche.explainer_titre.upper(), font=police(36, "k"), fill=(255, 255, 255, 255))
        d.rectangle([70, 104, 70 + 200 * sortie(seg(t, .3, 1.0)), 109], fill=fiche.accent + (255,))
        ly = 330
        trait = seg(t, 1.0, 1.0 + 3.0 * n * .85)
        d.line([(80 + cw / 2, ly), (80 + cw / 2 + (cw * (n - 1)) * trait, ly)], fill=fiche.accent + (140,), width=5)
        for i, (titre, sous) in enumerate(etapes):
            cx = 80 + cw * i + cw / 2
            t0 = 1.2 + i * 3.0
            p = rebond(seg(t, t0, t0 + .7))
            if p <= 0:
                continue
            d.ellipse([cx - 92 * p, ly - 92 * p, cx + 92 * p, ly + 92 * p], fill=fiche.c2 + (255,), outline=fiche.accent + (255,), width=4)
            picto(d, cx, ly, i % 4, p, fiche.accent + (255,))
            d.text((cx - 98 * p, ly - 128 * p), str(i + 1), font=fn, fill=fiche.accent + (255,))
            q = sortie(seg(t, t0 + .4, t0 + 1.1))
            for k, l in enumerate(coupe(titre, ft, cw - 24, 2)):
                d.text((cx, ly + 120 + k * 36 + (1 - q) * 18), l, font=ft, fill=(255, 255, 255, int(255 * q)), anchor="ma")
            for k, l in enumerate(coupe(sous, fx, cw - 24, 4)):
                d.text((cx, ly + 205 + k * 30 + (1 - q) * 18), l, font=fx, fill=(215, 222, 235, int(235 * q)), anchor="ma")
        return habillage(im, t, D, fiche)
    return D, rendre


def f_cinetique(fiche, W, H):
    phrases = fiche.cinetique
    par = 4.6
    D = len(phrases) * par + 1.2
    dec = Decor(fiche, W, H, 11)
    f = police(86, "k")

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        i = min(len(phrases) - 1, int(t // par))
        tl = t - i * par
        sortie_p = sortie(seg(tl, par - .5, par))
        lignes = coupe(phrases[i], f, W - 200, 4)
        h = f.size * 1.12
        y0 = H / 2 - len(lignes) * h / 2
        n = 0
        for k, ligne in enumerate(lignes):
            x = (W - f.getlength(ligne)) / 2
            for mot in ligne.split():
                p = rebond(seg(tl, n * .14, n * .14 + .45)) * (1 - sortie_p)
                if p > 0:
                    sc = police(f.size * (.7 + .3 * min(p, 1.15)), "k")
                    fort = any(c.isdigit() for c in mot) or mot.endswith("%")
                    col = fiche.accent if fort else (255, 255, 255)
                    d.text((x, y0 + k * h + (1 - min(p, 1)) * 40), mot, font=sc, fill=col + (int(255 * min(1, p)),))
                x += f.getlength(mot + " ")
                n += 1
        d.text((W // 2, H - 110), f"{i + 1} / {len(phrases)}", font=police(26, "b"), fill=(255, 255, 255, 120), anchor="mm")
        return habillage(im, t, D, fiche)
    return D, rendre


def f_comparaison(fiche, W, H):
    D = 24.0
    dec = Decor(fiche, W, H, 13)
    (ta, la), (tb, lb) = fiche.comparaison["a"], fiche.comparaison["b"]
    ftit, fl = police(44, "k"), police(30, "b")

    def colonne(d, x, titre, lignes, t, t0, col):
        w = W / 2 - 110
        p = sortie(seg(t, t0, t0 + .8))
        d.rounded_rectangle([x - (1 - p) * 120, 150, x - (1 - p) * 120 + w, 640], 26, fill=(255, 255, 255, int(22 * p)), outline=col + (int(200 * p),), width=3)
        d.rectangle([x - (1 - p) * 120, 150, x - (1 - p) * 120 + w, 232], fill=col + (int(230 * p),))
        d.text((x + w / 2 - (1 - p) * 120, 191), titre, font=ftit, fill=(18, 18, 24, int(255 * p)), anchor="mm")
        for k, l in enumerate(lignes[:4]):
            q = sortie(seg(t, t0 + 1.0 + k * .7, t0 + 1.7 + k * .7))
            yy = 262 + k * 92
            d.ellipse([x + 22, yy + 8, x + 46, yy + 32], fill=col + (int(255 * q),))
            for j, tx in enumerate(coupe(l, fl, w - 100, 2)):
                d.text((x + 66 + (1 - q) * 40, yy + j * 34), tx, font=fl, fill=(255, 255, 255, int(255 * q)))

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        d.text((W // 2, 66), fiche.comparaison["titre"].upper(), font=police(32, "b"), fill=(255, 255, 255, 240), anchor="mm")
        colonne(d, 70, ta, la, t, .6, fiche.accent)
        colonne(d, W / 2 + 40, tb, lb, t, 1.6, (120, 205, 255))
        p = rebond(seg(t, 1.2, 1.9))
        d.ellipse([W / 2 - 40 * p, 395 - 40 * p, W / 2 + 40 * p, 395 + 40 * p], fill=(18, 18, 24, 255), outline=(255, 255, 255, 255), width=3)
        d.text((W / 2, 395), "VS", font=police(30 * p + 1, "k"), fill=(255, 255, 255, 255), anchor="mm")
        return habillage(im, t, D, fiche)
    return D, rendre


def f_frise(fiche, W, H):
    D = 26.0
    dec = Decor(fiche, W, H, 15)
    ev = fiche.frise[:5]
    n = len(ev)
    fd, ft, fx = police(46, "k"), police(28, "b"), police(23, "r")
    x0, x1, y = 200, W - 200, 360
    pas = (x1 - x0) / (n - 1)

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        d.text((70, 50), fiche.frise_titre.upper(), font=police(36, "k"), fill=(255, 255, 255, 255))
        prog = seg(t, 1.0, 1.0 + 3.4 * (n - 1))
        d.line([(x0, y), (x1, y)], fill=(255, 255, 255, 40), width=6)
        d.line([(x0, y), (lerp(x0, x1, prog), y)], fill=fiche.accent + (255,), width=6)
        for i, (date, texte) in enumerate(ev):
            cx = x0 + i * pas
            t0 = 1.0 + i * 3.4
            p = rebond(seg(t, t0, t0 + .6))
            if p <= 0:
                continue
            haut = i % 2 == 0
            d.ellipse([cx - 17 * p, y - 17 * p, cx + 17 * p, y + 17 * p], fill=fiche.accent + (255,), outline=(255, 255, 255, 255), width=4)
            ty = y - 175 if haut else y + 45
            q = sortie(seg(t, t0 + .3, t0 + 1.0))
            d.line([(cx, y + (-18 if haut else 18)), (cx, ty + (160 if haut else 0))], fill=fiche.accent + (int(160 * q),), width=2)
            d.text((cx, ty + (0 if haut else 0) + (1 - q) * (-20 if haut else 20)), date, font=fd, fill=fiche.accent + (int(255 * q),), anchor="mm" if False else "ma")
            for k, l in enumerate(coupe(texte, fx, min(pas - 20, 300), 4)):
                d.text((cx, ty + 56 + k * 28 + (1 - q) * 14), l, font=fx, fill=(240, 244, 250, int(255 * q)), anchor="ma")
        return habillage(im, t, D, fiche)
    return D, rendre


def f_declaration(fiche, W, H):
    D = 22.0
    dec = Decor(fiche, W, H, 17)
    texte, auteur = fiche.declaration
    ph = Image.open(fiche.photo).convert("RGB") if fiche.photo else None
    fq, fa = police(60, "k"), police(30, "b")
    fond = None
    if ph:
        fond = ImageOps_cover(ph, W, H).filter(ImageFilter.GaussianBlur(14))
        fond = Image.blend(fond, Image.new("RGB", (W, H), fiche.c1), .72)

    def rendre(t):
        im = (fond.copy() if fond else dec.image(t))
        d = ImageDraw.Draw(im, "RGBA")
        p = rebond(seg(t, .5, 1.3))
        d.text((90, 70 - (1 - p) * 40), "“", font=police(300 * max(p, .01), "k"), fill=fiche.accent + (int(255 * min(p, 1)),))
        mots_revele(d, texte, fq, 150, 230, W - 300, 1.4, t, accent=fiche.accent, pas=.16)
        q = sortie(seg(t, 1.4 + len(texte.split()) * .16, 2.4 + len(texte.split()) * .16))
        d.rectangle([150, H - 190, 150 + 140 * q, H - 184], fill=fiche.accent + (255,))
        d.text((150, H - 170), auteur, font=fa, fill=(255, 255, 255, int(255 * q)))
        return habillage(im, t, D, fiche)
    return D, rendre


def f_cine(fiche, W, H):
    D = 22.0
    ph = Image.open(fiche.photo).convert("RGB")
    grande = ImageOps_cover(ph, int(W * 1.25), int(H * 1.25))
    flou = ImageOps_cover(ph, W, H).filter(ImageFilter.GaussianBlur(22))
    rnd = random.Random(21)
    pous = [(rnd.random(), rnd.random(), rnd.uniform(.5, 1.6), rnd.uniform(2, 5)) for _ in range(60)]
    ft, fk = police(58, "k"), police(26, "b")
    clip = None
    if getattr(fiche, "clip_ia", None):
        clip = np.load(fiche.clip_ia)

    def rendre(t):
        u = t / D
        z = 1.0 + .16 * entree_sortie(u)
        if clip is not None:
            im = Image.fromarray(clip[int(u * (len(clip) - 1))]).resize((W, H))
        else:
            w, h = int(W * z), int(H * z)
            g = grande.resize((w, h), Image.BILINEAR)
            ox = int((g.width - W) * (.25 + .5 * u))
            oy = int((g.height - H) * (.6 - .2 * u))
            im = g.crop((ox, oy, ox + W, oy + H))
        # lueur balayante
        d = ImageDraw.Draw(im, "RGBA")
        bal = int(lerp(-300, W + 300, (t * .09) % 1.0))
        glow = Image.new("RGBA", (260, H), (0, 0, 0, 0))
        ImageDraw.Draw(glow).polygon([(90, 0), (260, 0), (170, H), (0, H)], fill=(255, 235, 200, 38))
        gl = glow.filter(ImageFilter.GaussianBlur(30))
        im.paste(gl, (max(0, min(W - 260, bal)), 0), gl)
        for px, py, v, r in pous:
            y = (py - t * v * .035) % 1.0
            d.ellipse([px * W - r, y * H - r, px * W + r, y * H + r], fill=(255, 245, 225, int(70 + 60 * math.sin(t * v + px * 7))))
        # vignette + bandes cinéma
        d = ImageDraw.Draw(im, "RGBA")
        d.rectangle([0, 0, W, 60], fill=(0, 0, 0, 255))
        d.rectangle([0, H - 60, W, H], fill=(0, 0, 0, 255))
        # assombrissement bas + titre
        gr = Image.new("RGBA", (W, 330), (0, 0, 0, 0))
        gd = ImageDraw.Draw(gr)
        for yy in range(330):
            gd.line([(0, yy), (W, yy)], fill=(6, 8, 16, int(215 * (yy / 330) ** 1.4)))
        im.paste(gr, (0, H - 330), gr)
        d = ImageDraw.Draw(im, "RGBA")
        p = sortie(seg(t, 1.0, 2.0))
        d.rectangle([70, H - 250 + (1 - p) * 40, 70 + 10, H - 120 + (1 - p) * 40], fill=fiche.accent + (int(255 * p),))
        d.text((100, H - 262 + (1 - p) * 40), fiche.kicker.upper(), font=fk, fill=fiche.accent + (int(255 * p),))
        for k, l in enumerate(coupe(fiche.titre, ft, W - 200, 2)):
            q = sortie(seg(t, 1.3 + k * .25, 2.3 + k * .25))
            d.text((100, H - 218 + k * 66 + (1 - q) * 34), l, font=ft, fill=(255, 255, 255, int(255 * q)))
        return habillage(im, t, D, fiche)
    return D, rendre


def f_vertical(fiche, W, H):
    """9:16 (1080×1920) : un seul fait fort — pour stories / Reels / Shorts."""
    D = 18.0
    dec = Decor(fiche, W, H, 23)
    gros, texte = fiche.vertical
    fk, ft, fb = police(200, "k"), police(62, "k"), police(36, "b")

    def rendre(t):
        im = dec.image(t)
        d = ImageDraw.Draw(im, "RGBA")
        p = sortie(seg(t, .3, 1.0))
        d.text((W // 2, 230 - (1 - p) * 40), fiche.kicker.upper(), font=fb, fill=fiche.accent + (int(255 * p),), anchor="mm")
        d.rectangle([W // 2 - 90 * p, 276, W // 2 + 90 * p, 282], fill=fiche.accent + (255,))
        q = rebond(seg(t, 1.0, 2.0))
        fz = police(max(40, 200 * min(q, 1.12)), "k")
        d.text((W // 2, 760), gros, font=fz, fill=fiche.accent + (int(255 * min(1, q)),), anchor="mm")
        for k, l in enumerate(coupe(texte, ft, W - 160, 6)):
            r = sortie(seg(t, 2.2 + k * .35, 3.0 + k * .35))
            d.text((W // 2, 1000 + k * 82 + (1 - r) * 34), l, font=ft, fill=(255, 255, 255, int(255 * r)), anchor="mm")
        for k, l in enumerate(coupe(fiche.titre, fb, W - 200, 3)):
            r = sortie(seg(t, 6.0 + k * .3, 6.8 + k * .3))
            d.text((W // 2, 1560 + k * 48), l, font=fb, fill=(215, 222, 235, int(235 * r)), anchor="mm")
        # points de progression
        for k in range(5):
            on = t / D > k / 5
            d.ellipse([W // 2 - 100 + k * 50 - 9, 1790 - 9, W // 2 - 100 + k * 50 + 9, 1790 + 9], fill=fiche.accent + ((255,) if on else (70,)))
        return habillage(im, t, D, fiche, k=1.25, vertical=True)
    return D, rendre


CONSTRUCTEURS = {"jt": f_jt, "chiffres": f_chiffres, "liens": f_liens, "explainer": f_explainer, "cinetique": f_cinetique,
                 "comparaison": f_comparaison, "frise": f_frise, "declaration": f_declaration, "cine": f_cine, "vertical": f_vertical}
VOCAUX = {"jt", "explainer", "declaration"}   # formats avec voix off


# ── Audio + encodage ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def voix_off(texte, mp3):
    import edge_tts

    async def go():
        await edge_tts.Communicate(texte, VOIX, rate="+2%").save(str(mp3))
    asyncio.run(asyncio.wait_for(go(), 60))
    return mp3


def mixer(duree, sortie_aac, voix=None):
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(ASSETS / "tapis_info.mp3"),
           "-i", str(ASSETS / "jingle_intro.mp3"), "-i", str(ASSETS / "jingle_outro.mp3")]
    if voix:
        cmd += ["-i", str(voix)]
    ms = int(max(0, duree - 3.2) * 1000)
    fc = (f"[0:a]volume={0.16 if voix else 0.30},afade=t=in:d=1,afade=t=out:st={duree - 1.6:.2f}:d=1.6[a0];"
          f"[1:a]volume=0.7[a1];[2:a]adelay={ms}|{ms},volume=0.7[a2];")
    if voix:
        fc += "[3:a]adelay=1400|1400,volume=1.5[a3];[a0][a1][a2][a3]amix=inputs=4:normalize=0[a]"
    else:
        fc += "[a0][a1][a2]amix=inputs=3:normalize=0[a]"
    subprocess.run(cmd + ["-filter_complex", fc, "-map", "[a]", "-t", f"{duree:.2f}", "-c:a", "aac", "-b:a", "160k", str(sortie_aac)], check=True)


def produire(fiche, fmt, dossier, apercu=False):
    W, H = (1080, 1920) if fmt == "vertical" else (1280, 720)
    duree, rendre = CONSTRUCTEURS[fmt](fiche, W, H)
    dossier = Path(dossier)
    dossier.mkdir(parents=True, exist_ok=True)
    cible = dossier / f"{fiche.id}_{FORMATS.index(fmt) + 1:02d}_{fmt}.mp4"
    if apercu:
        for k, t in enumerate((duree * .2, duree * .55, duree * .85)):
            rendre(t).convert("RGB").save(dossier / f"apercu_{fiche.id}_{fmt}_{k}.png")
        return None
    with tempfile.TemporaryDirectory() as tmp:
        aac = Path(tmp) / "a.m4a"
        voix = None
        if fmt in VOCAUX and getattr(fiche, "voix", {}).get(fmt):
            try:
                voix = voix_off(fiche.voix[fmt], Path(tmp) / "v.mp3")
            except Exception as e:  # noqa: BLE001
                print(f"  voix off indisponible ({type(e).__name__}) : musique seule")
        mixer(duree, aac, voix)
        ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                               "-i", "-", "-i", str(aac), "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p",
                               "-c:a", "copy", "-t", f"{duree:.2f}", "-movflags", "+faststart", str(cible)],
                              stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        for i in range(int(duree * FPS)):
            ff.stdin.write(rendre(i / FPS).convert("RGB").tobytes())
        ff.stdin.close()
        err = ff.stderr.read().decode("utf-8", "replace")
        if ff.wait():
            raise RuntimeError("ffmpeg : " + err[-300:])
    print(f"  ✓ {cible.name} — {cible.stat().st_size / 1e6:.1f} Mo, {duree:.0f} s")
    return cible


if __name__ == "__main__":
    a = sys.argv
    fiche = Fiche(json.loads(Path(a[1]).read_text(encoding="utf-8")))
    liste = FORMATS if a[2] == "tous" else a[2].split(",")
    for fmt in liste:
        try:
            produire(fiche, fmt, a[3], "--apercu" in a)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"  ✗ {fmt} : {type(e).__name__} {e}")
