"""Vidéo « format actualité » fabriquée SANS Flow (PC éteint, ou Flow indisponible) : remplace Google Flow quand il est restreint.

v2 (2026-11-28) — rendu motion design, image par image (Pillow) envoyé à ffmpeg :
  1. intro de marque (2 s)                                     4. une carte animée par point « À retenir » (voix + texte)
  2. scène principale : photo en travelling lent, titre animé    5. conclusion « Lisez l'article complet sur algeriatechnews.com »
     (bandeau qui glisse), puis chapô sous-titré mot à mot      + bandeau de marque, catégorie, barre de progression, fondus enchaînés.
  3. MUSIQUE (tapis du site) à la place de la voix de synthèse (supprimée le 2026-11-30) ; sous-titres au rythme de lecture.
v3 : si HF_TOKEN est défini, le fond n'est plus une photo fixe mais un VRAI clip généré par IA (LTX-Video, espace Hugging Face gratuit,
image → vidéo avec mouvement de caméra réel ; texte → vidéo sans personne pour les photos de personnes). Repli automatique sur la
photo en travelling si l'espace est saturé, hors quota ou injoignable.
Photo de personnes réelles : jamais animée (mode « fond » : décor aux couleurs du site). Actif seulement si VIDEO_CLOUD=1 ;
toute erreur renvoie "" et le brouillon part sans vidéo. Dépendances : ffmpeg, Pillow, edge-tts ou gTTS. Sortie < 8 Mo (limite Cloudflare 25 Mo).
"""
import asyncio
import datetime
import io
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

L, H, FPS = 1280, 720, 25
VOIX = "fr-FR-DeniseNeural"
HF_ESPACE = "Lightricks/ltx-video-distilled"
NEGATIF = "worst quality, inconsistent motion, blurry, jittery, distorted, text, watermark, logo, subtitles, people, faces"
OV = 0.45            # durée des fondus enchaînés entre scènes (s)
OR, OR_CLAIR, MARRON, MARRON_SOMBRE = (205, 152, 72), (232, 190, 120), (58, 34, 18), (24, 14, 8)
GRAS = ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def log(m):
    print(f"[video-cloud] {m}", flush=True)


def actif():
    return os.environ.get("VIDEO_CLOUD", "") == "1"


def mode_fond(mode_politique):
    """Politique vidéo de l'article → type de fond. image_texte : photo sans personne ni texte ; image_anime : photo qui porte déjà du
    texte (pas de bandeau titre) ; sans_personnes : photo de personnes réelles → JAMAIS animée, décor aux couleurs du site.
    Autre mode (aucune, source) : pas de vidéo."""
    return {"image_texte": "image", "image_anime": "image_seule", "sans_personnes": "fond"}.get(mode_politique)


# ── Outils graphiques ───────────────────────────────────────────────────────
def _police(taille):
    p = next((p for p in GRAS if Path(p).exists()), None)
    if not p:
        raise RuntimeError("aucune police disponible")
    return ImageFont.truetype(p, taille)


def _ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def _lignes(texte, police, largeur, max_lignes=4):
    mots, lignes, cour = str(texte).split(), [], ""
    for m in mots:
        essai = (cour + " " + m).strip()
        if police.getlength(essai) <= largeur or not cour:
            cour = essai
        else:
            lignes.append(cour)
            cour = m
    if cour:
        lignes.append(cour)
    if len(lignes) > max_lignes:
        lignes = lignes[:max_lignes]
        lignes[-1] = lignes[-1].rstrip(" ,;:.") + "…"
    return lignes


def _calque_texte(lignes, police, couleur=(255, 255, 255, 255), interligne=1.22):
    """RGBA transparent contenant le texte (ombre portée douce comprise)."""
    h_l = int(police.size * interligne)
    larg = int(max(police.getlength(l) for l in lignes)) + 24
    img = Image.new("RGBA", (larg, h_l * len(lignes) + 16), (0, 0, 0, 0))
    ombre = Image.new("RGBA", img.size, (0, 0, 0, 0))
    do, d = ImageDraw.Draw(ombre), ImageDraw.Draw(img)
    for i, l in enumerate(lignes):
        do.text((14, 10 + i * h_l), l, font=police, fill=(0, 0, 0, 170))
        d.text((12, 8 + i * h_l), l, font=police, fill=couleur)
    ombre = ombre.filter(ImageFilter.GaussianBlur(4))
    return Image.alpha_composite(ombre, img)


def _poser(base, calque, x, y, opacite=1.0):
    if opacite <= 0.01 or calque is None:
        return
    a = calque.getchannel("A")
    if opacite < 0.99:
        a = a.point(lambda v: int(v * opacite))
    base.paste(calque.convert("RGB"), (int(x), int(y)), a)


def _degrade():
    """Décor de marque : dégradé brun → brun clair."""
    im = Image.new("RGB", (L, H))
    d = ImageDraw.Draw(im)
    for y in range(H):
        t = y / (H - 1)
        d.line([(0, y), (L, y)], fill=(int(MARRON_SOMBRE[0] + (MARRON[0] + 30 - MARRON_SOMBRE[0]) * t),
                                       int(MARRON_SOMBRE[1] + (MARRON[1] + 16 - MARRON_SOMBRE[1]) * t),
                                       int(MARRON_SOMBRE[2] + (MARRON[2] + 8 - MARRON_SOMBRE[2]) * t)))
    return im


def _decor_marque(fond, t):
    """Décor sans photo : dégradé + anneaux dorés qui dérivent lentement."""
    im = fond.copy()
    d = ImageDraw.Draw(im)
    dx, dy = 40 * math.sin(t * 0.5), 25 * math.cos(t * 0.4)
    d.ellipse([820 + dx, -330 + dy, 1620 + dx, 470 + dy], outline=OR, width=4)
    d.ellipse([930 + dx * 1.3, -220 + dy * 1.3, 1510 + dx * 1.3, 360 + dy * 1.3], outline=(130, 92, 46), width=2)
    d.ellipse([-260 - dx, 480 - dy, 360 - dx, 1100 - dy], outline=(95, 66, 32), width=3)
    return im


def _photo_kb(grande, t, duree, sens=1, depart=(0.5, 0.5)):
    """Travelling lent (zoom + dérive) sur une grande image « couvrant » le cadre 16:9."""
    p = max(0.0, min(1.0, t / max(duree, 0.1)))
    zoom = 1.0 + 0.16 * (p if sens > 0 else 1 - p)
    w, h = grande.size
    cw, ch = w / zoom, h / zoom
    cx = (depart[0] + 0.04 * (p - 0.5) * sens) * w
    cy = (depart[1] - 0.03 * (p - 0.5) * sens) * h
    x0 = min(max(cx - cw / 2, 0), w - cw)
    y0 = min(max(cy - ch / 2, 0), h - ch)
    return grande.resize((L, H), Image.BILINEAR, box=(x0, y0, x0 + cw, y0 + ch))


def _couvrir(jpg_bytes):
    """Image « cover » 16:9 de 1600 px de large (recadrage centré)."""
    im = Image.open(io.BytesIO(jpg_bytes)).convert("RGB")
    cible = 16 / 9
    w, h = im.size
    if w / h > cible:
        nw = int(h * cible)
        im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:
        nh = int(w / cible)
        im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return im.resize((1600, 900), Image.LANCZOS)


# ── Clip généré par IA (fond animé) ─────────────────────────────────────────
def _prompt_scene(titre, lead):
    """Phrase anglaise décrivant un décor SANS personne illustrant l'article (texte → vidéo). Repli générique si l'IA est indisponible."""
    defaut = ("Slow cinematic shots of modern digital infrastructure, glowing fiber optic cables, a data center corridor with server racks, "
              "abstract data visualization on screens, realistic, high quality, no people")
    try:
        from redaction import appeler_gemini
        question = ("Write ONE English sentence (max 35 words) describing a realistic cinematic b-roll video scene that illustrates this "
                    "news, with absolutely NO people, faces or silhouettes (places, objects, infrastructure, screens, landscapes), "
                    "including a slow camera movement. News: « " + str(titre)[:200] + " » — " + str(lead)[:300] +
                    '\nReply ONLY with JSON: {"prompt": "..."}')
        rep_ia = appeler_gemini(question, temperature=0.5)
        p = str(rep_ia.get("prompt") or "").strip() if isinstance(rep_ia, dict) else ""
        return (p + ", realistic, high quality, no people") if len(p) > 20 else defaut
    except Exception:  # noqa: BLE001
        return defaut


def _jeton_hf():
    """HF_TOKEN : variable d'environnement (GitHub Actions) ou fichier .env du projet (PC)."""
    t = os.environ.get("HF_TOKEN", "").strip()
    if t:
        return t
    try:
        for ligne in (Path(__file__).resolve().parents[2] / ".env").read_text(encoding="utf-8").splitlines():
            if ligne.startswith("HF_TOKEN="):
                return ligne.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _clip_ia(mode, jpg_bytes, titre, lead, tmp):
    """Chemin d'un mp4 (≈ 4 s) généré par LTX-Video sur Hugging Face (gratuit, ZeroGPU), ou None. Jamais bloquant."""
    token = _jeton_hf()
    if not token or os.environ.get("VIDEO_IA", "1") != "1":
        return None
    try:
        from gradio_client import Client, handle_file
    except ImportError:
        log("gradio_client absent : fond en photo")
        return None
    prompt_image = "Slow cinematic camera movement, natural subtle motion, realistic, high quality"
    for essai in range(2):
        try:
            c = Client(HF_ESPACE, token=token, verbose=False)
            args = dict(negative_prompt=NEGATIF, input_video_filepath=None, height_ui=512, width_ui=704, duration_ui=4, ui_frames_to_use=9,
                        seed_ui=int.from_bytes(os.urandom(2), "big"), randomize_seed=True, ui_guidance_scale=1, improve_texture_flag=True)
            if mode == "fond":
                job = c.submit(prompt=_prompt_scene(titre, lead), input_image_filepath=None, mode="text-to-video",
                               api_name="/text_to_video", **args)
            else:
                (tmp / "ia_entree.jpg").write_bytes(jpg_bytes)
                job = c.submit(prompt=prompt_image, input_image_filepath=handle_file(str(tmp / "ia_entree.jpg")), mode="image-to-video",
                               api_name="/image_to_video", **args)
            res = job.result(timeout=240)
            v = res[0]["video"] if isinstance(res[0], dict) else res[0]
            if v and Path(v).exists() and Path(v).stat().st_size > 20000:
                log(f"clip IA reçu (LTX-Video, {'texte' if mode == 'fond' else 'image'} → vidéo)")
                return Path(v)
        except Exception as e:  # noqa: BLE001 — quota, file d'attente, espace endormi…
            log(f"clip IA indisponible (essai {essai + 1}/2) : {type(e).__name__} {str(e)[:140]}")
            if essai == 0:
                time.sleep(20)
    return None


def _images_du_clip(mp4):
    """Images du clip (recadré 16:9, 1280×720, un peu affûté) : liste de PIL.Image."""
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(mp4), "-vf",
                        f"fps=24,crop=iw:iw*9/16,scale={L}:{H}:flags=lanczos,unsharp=5:5:0.7", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, timeout=120)
    n = len(r.stdout) // (L * H * 3)
    if r.returncode or n < 12:
        raise RuntimeError("clip IA illisible")
    return [Image.frombytes("RGB", (L, H), r.stdout[i * L * H * 3:(i + 1) * L * H * 3]) for i in range(n)]


# ── Voix et sous-titres ─────────────────────────────────────────────────────
def _nettoyer_voix(t):
    t = re.sub(r"\*\*|__|`|#+\s*", "", str(t or ""))
    t = re.sub(r"^[A-ZÉÈ' -]{3,20}\s*[,—-]\s*", "", t.strip())             # « ALGER — »
    t = re.sub(r"\([^)]*Algeria Tech[^)]*\)\s*[—-]?\s*", "", t)            # « (Algeria Tech) — »
    return re.sub(r"\s+", " ", t).strip()


def _couper(texte, n):
    mots = texte.split(" ")
    court = " ".join(mots[:n])
    if len(mots) > n:
        coupe = max(court.rfind(". "), court.rfind("; "))
        court = court[:coupe + 1] if coupe > 60 else court.rstrip(",;:") + "."
    return court


async def _edge(texte, mp3):
    import edge_tts
    try:
        com = edge_tts.Communicate(texte, VOIX, rate="+4%", boundary="WordBoundary")
    except TypeError:
        com = edge_tts.Communicate(texte, VOIX, rate="+4%")
    mots = []
    with open(mp3, "wb") as f:
        async for ch in com.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                mots.append((ch["offset"] / 1e7, ch["duration"] / 1e7, ch["text"]))
    return mots


def _voix(texte, mp3):
    """(ok, mots[(début, durée, mot)]) — mots vide si la voix ne fournit pas de minutage (gTTS)."""
    try:
        mots = asyncio.run(asyncio.wait_for(_edge(texte, mp3), 90))
        if Path(mp3).stat().st_size > 4000:
            return True, mots
    except Exception as e:  # noqa: BLE001 — repli gTTS
        log(f"edge-tts indisponible ({type(e).__name__}) : repli gTTS")
    try:
        from gtts import gTTS
        gTTS(texte, lang="fr").save(str(mp3))
        return Path(mp3).stat().st_size > 4000, []
    except Exception as e:  # noqa: BLE001
        log(f"gTTS indisponible ({type(e).__name__})")
        return False, []


MUSIQUE = Path(__file__).resolve().parents[2] / "assets" / "express" / "tapis_info.mp3"   # tapis musical du site (sans voix)
S_PAR_MOT = 0.36   # rythme de lecture des sous-titres (≈ 2,8 mots/s)


def _prise_muette(texte):
    """Remplace la voix de synthèse (supprimée le 2026-11-30 : la voix française de Google Flow est la seule voix) : durée et minutage
    des mots estimés au rythme de lecture, pour caler sous-titres et cartes. (durée, mots[(début, durée, mot)])"""
    mots, t = [], 0.0
    for m in str(texte).split():
        d = S_PAR_MOT * (1 + min(len(m), 14) / 14) / 1.5
        mots.append((t, d, m))
        t += d
    return t + 0.5, mots


def _duree(fichier):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(fichier)],
                       capture_output=True, text=True)
    return float(r.stdout.strip())


def _sous_titres(texte, mots, duree):
    """[(début, fin, texte)] — blocs de ~8 mots calés sur les mots dits ; sans minutage, répartition proportionnelle aux lettres."""
    paroles = texte.split()
    if not paroles:
        return []
    blocs, cour = [], []
    for m in paroles:
        cour.append(m)
        if len(cour) >= 8 or (len(cour) >= 4 and re.search(r"[.;:!?]$", m)):
            blocs.append(cour)
            cour = []
    if cour:
        blocs.append(cour)
    res, i = [], 0
    if mots and len(mots) >= len(paroles) * 0.7:
        for b in blocs:
            j = min(i + len(b), len(mots)) - 1
            res.append((mots[min(i, len(mots) - 1)][0], min(mots[j][0] + mots[j][1] + 0.12, duree), " ".join(b)))
            i += len(b)
        return res
    total = sum(len(" ".join(b)) for b in blocs)
    t = 0.0
    for b in blocs:
        d = duree * len(" ".join(b)) / total
        res.append((t, t + d, " ".join(b)))
        t += d
    return res


# ── Montage ─────────────────────────────────────────────────────────────────
def _construire(titre, lead, points, categorie, mode, jpg_bytes, tmp):
    """(scènes, durée totale, fichier audio = musique). Durées de lecture estimées par segment ; elles pilotent la timeline."""
    segs = [("titre", _nettoyer_voix(titre).rstrip("."))]
    lead_txt = _couper(_nettoyer_voix(lead), 55)
    if lead_txt:
        segs.append(("lead", lead_txt))
    for p in (points or [])[:3]:
        p = _nettoyer_voix(p).rstrip(".")
        if 3 <= len(p.split()) <= 40:
            segs.append(("point", p))
    prises = []
    for i, (kind, texte) in enumerate(segs):
        duree, mots = _prise_muette(texte)
        prises.append({"kind": kind, "texte": texte, "mp3": None, "duree": duree, "mots": mots})
    intro, outro, pause = 2.3, 3.0, 0.35
    t = intro
    scenes = [{"type": "intro", "debut": 0.0, "fin": intro}]
    audio = []                                    # (début en s, fichier)
    hero_debut = t
    p_titre = prises[0]
    audio.append((t + 0.45, p_titre["mp3"]))
    t_titre_fin = t + 0.45 + p_titre["duree"]
    hero = {"type": "hero", "debut": hero_debut, "titre_fin": t_titre_fin - hero_debut, "sous_titres": []}
    t = t_titre_fin + pause
    for pr in prises[1:]:
        if pr["kind"] == "lead":
            audio.append((t, pr["mp3"]))
            hero["sous_titres"] = [(a + t - hero_debut, b + t - hero_debut, s) for a, b, s in _sous_titres(pr["texte"], pr["mots"], pr["duree"])]
            t += pr["duree"] + 0.5
            hero["fin"] = t
            scenes.append(hero)
            break
    else:
        hero["fin"] = t
        scenes.append(hero)
    n_points = sum(1 for p in prises if p["kind"] == "point")
    k = 0
    for pr in prises:
        if pr["kind"] != "point":
            continue
        k += 1
        debut = t
        audio.append((debut + 0.55, pr["mp3"]))
        t = debut + 0.55 + pr["duree"] + 0.65
        scenes.append({"type": "point", "debut": debut, "fin": t, "texte": pr["texte"], "num": k, "sur": n_points})
    scenes.append({"type": "outro", "debut": t, "fin": t + outro})
    total = t + outro
    # bande-son : tapis musical du site (sans voix), en boucle, fondu d'entrée et de sortie
    sortie = tmp / "mix.m4a"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(MUSIQUE), "-t", f"{total:.2f}", "-af",
           f"afade=t=in:st=0:d=1.2,afade=t=out:st={max(total - 1.8, 0):.2f}:d=1.8,loudnorm=I=-18:TP=-1.5:LRA=9",
           "-c:a", "aac", "-b:a", "128k", str(sortie)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode or not sortie.exists():
        log(f"musique impossible : {(r.stderr or '')[-200:]}")
        return None
    return scenes, total, sortie


class _Rendu:
    def __init__(self, titre, categorie, mode, jpg_bytes, scenes, total, clip=None):
        self.titre, self.categorie, self.mode, self.scenes, self.total = titre, categorie, mode, scenes, total
        self.clip = clip                                   # images du clip IA (fond animé) ou None
        self.fond = _degrade()
        self.grande = _couvrir(jpg_bytes) if mode in ("image", "image_seule") and jpg_bytes else None
        self.flou = None
        if self.grande is not None:
            petit = self.grande.resize((800, 450), Image.BILINEAR).filter(ImageFilter.GaussianBlur(14))
            sombre = Image.blend(petit, Image.new("RGB", petit.size, MARRON_SOMBRE), 0.55)
            self.flou = sombre.resize((1600, 900), Image.BILINEAR)
        self.f_titre, self.f_marque, self.f_petit = _police(40), _police(25), _police(22)
        self.f_sous, self.f_point, self.f_num = _police(31), _police(47), _police(210)
        self.f_logo, self.f_url = _police(86), _police(40)
        # calques fixes
        self.chip_marque = self._chip("Algeria Tech", self.f_marque, OR, (255, 255, 255))
        self.chip_cat = self._chip(categorie.upper(), self.f_petit, (30, 20, 12), OR_CLAIR) if categorie else None
        self.vignette = self._vignette()
        self.vignette_rgb, self.vignette_alpha = self.vignette.convert("RGB"), self.vignette.getchannel("A")
        self.bandeau_titre = None
        if mode != "image_seule":
            ls = _lignes(titre, self.f_titre, 1000, 3)
            self.bandeau_titre = (_calque_texte(ls, self.f_titre), len(ls))
        self.date_txt = (lambda d: f"{d.day} {MOIS[d.month - 1]} {d.year}")(datetime.date.today())

    @staticmethod
    def _chip(texte, police, fond, texte_couleur):
        larg = int(police.getlength(texte)) + 36
        h = police.size + 22
        im = Image.new("RGBA", (larg, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, larg - 1, h - 1], radius=10, fill=fond + (240,))
        d.text((18, 9), texte, font=police, fill=texte_couleur + (255,))
        return im

    @staticmethod
    def _vignette():
        v = Image.new("RGBA", (L, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(v)
        for y in range(H):
            haut = max(0, 1 - y / 160) * 120               # dégradé sombre en haut (lisibilité de la marque)
            bas = max(0, (y - (H - 300)) / 300) * 190       # dégradé sombre en bas (titre / sous-titres)
            d.line([(0, y), (L, y)], fill=(0, 0, 0, int(max(haut, bas))))
        return v

    def _hud(self, img, t_global, avec_cat=True):
        img.paste(self.vignette_rgb, (0, 0), self.vignette_alpha)
        _poser(img, self.chip_marque, 36, 28)
        if self.chip_cat is not None and avec_cat:
            _poser(img, self.chip_cat, L - 36 - self.chip_cat.width, 28)
        d = ImageDraw.Draw(img)
        d.rectangle([0, H - 7, L, H], fill=(20, 12, 6))
        d.rectangle([0, H - 7, int(L * min(1.0, t_global / self.total)), H], fill=OR)

    def _image_clip(self, t, decalage=0.0):
        """Image du clip IA au temps t : va-et-vient lent (0,65×) avec fondu entre images voisines (ralenti fluide)."""
        n = len(self.clip)
        pos = (t * 24 * 0.65 + decalage * n) % (2 * (n - 1))
        if pos >= n - 1:
            pos = 2 * (n - 1) - pos
        i = int(pos)
        a, b = self.clip[i], self.clip[min(i + 1, n - 1)]
        return a if pos - i < 0.05 else Image.blend(a, b, pos - i)

    def _arriere_plan(self, t, duree, flou=False, sens=1, depart=(0.5, 0.5)):
        if self.clip is not None:
            img = self._image_clip(t, 0.0 if not flou else (0.35 if sens > 0 else 0.7))
            if flou:
                img = Image.blend(img.resize((320, 180), Image.BILINEAR).filter(ImageFilter.GaussianBlur(3)).resize((L, H), Image.BILINEAR),
                                  Image.new("RGB", (L, H), MARRON_SOMBRE), 0.5)
            elif self.mode == "fond":                    # titre posé directement sur le clip : on assombrit pour la lisibilité
                img = Image.blend(img, Image.new("RGB", (L, H), MARRON_SOMBRE), 0.38)
            return img
        if self.grande is None:
            return _decor_marque(self.fond, t)
        return _photo_kb(self.flou if flou else self.grande, t, duree, sens, depart)

    def scene(self, s, t_global):
        t = t_global - s["debut"]
        if s["type"] == "intro":
            return self._intro(t)
        if s["type"] == "outro":
            return self._outro(t)
        if s["type"] == "hero":
            return self._hero(s, t, t_global)
        return self._point(s, t, t_global)

    def _intro(self, t):
        img = _decor_marque(self.fond, t)
        logo = _calque_texte(["Algeria Tech"], self.f_logo)
        a = _ease(t / 0.8)
        _poser(img, logo, (L - logo.width) // 2, 255 - 22 * a, a)
        d = ImageDraw.Draw(img)
        larg = int(300 * _ease((t - 0.3) / 0.8))
        d.rectangle([(L - larg) // 2, 372, (L + larg) // 2, 376], fill=OR)
        sous = _calque_texte([f"Actualité TIC & numérique  ·  {self.date_txt}"], self.f_petit, (235, 220, 195, 255))
        _poser(img, sous, (L - sous.width) // 2, 392, _ease((t - 0.7) / 0.7))
        return img

    def _outro(self, t):
        img = _decor_marque(self.fond, t + 2)
        a = _ease(t / 0.7)
        logo = _calque_texte(["Algeria Tech"], self.f_logo)
        _poser(img, logo, (L - logo.width) // 2, 200 - 14 * a, a)
        d = ImageDraw.Draw(img)
        larg = int(300 * _ease((t - 0.2) / 0.7))
        d.rectangle([(L - larg) // 2, 318, (L + larg) // 2, 322], fill=OR)
        inv = _calque_texte(["Lisez l'article complet"], self.f_point, (255, 255, 255, 255))
        _poser(img, inv, (L - inv.width) // 2, 350, _ease((t - 0.5) / 0.6))
        url = _calque_texte(["algeriatechnews.com"], self.f_url, OR_CLAIR + (255,))
        _poser(img, url, (L - url.width) // 2, 430, _ease((t - 0.9) / 0.6))
        return img

    def _hero(self, s, t, t_global):
        duree = s["fin"] - s["debut"]
        img = self._arriere_plan(t, duree, sens=1)
        self._hud(img, t_global)
        if self.mode == "fond":                         # pas de photo : titre grand, centré
            ls = _lignes(self.titre, _police(58), 1000, 4)
            cal = _calque_texte(ls, _police(58))
            a = _ease((t - 0.2) / 0.7)                     # le titre reste affiché pendant tout le chapô
            _poser(img, cal, 70, 215 - 30 * (1 - a), a)
        elif self.bandeau_titre is not None:
            cal, n = self.bandeau_titre
            entree = _ease((t - 0.25) / 0.6)
            sortie = _ease((t - s["titre_fin"] - 0.15) / 0.5)
            if 0 < entree and sortie < 1:
                h_b = cal.height + 26
                y = H - 70 - h_b
                x = -int((1 - entree) * 700) - int(sortie * 700)
                band = Image.new("RGBA", (1100, h_b), (24, 14, 8, 215))
                ImageDraw.Draw(band).rectangle([0, 0, 9, h_b], fill=OR + (255,))
                _poser(img, band, x + 36, y, 1.0)
                _poser(img, cal, x + 62, y + 8, 1.0)
        # sous-titres du chapô
        for a, b, texte in s["sous_titres"]:
            if a - 0.05 <= t <= b + 0.1:
                cal = _calque_texte(_lignes(texte, self.f_sous, 1000, 2), self.f_sous)
                box = Image.new("RGBA", (cal.width + 28, cal.height + 6), (24, 14, 8, 200))
                x, y = (L - box.width) // 2, H - 62 - box.height
                op = min(1.0, (t - a + 0.05) / 0.15)
                _poser(img, box, x, y, op)
                _poser(img, cal, x + 14, y + 1, op)
                break
        return img

    def _point(self, s, t, t_global):
        duree = s["fin"] - s["debut"]
        img = self._arriere_plan(t, duree, flou=True, sens=-1 if s["num"] % 2 else 1, depart=(0.35 + 0.3 * (s["num"] % 2), 0.5))
        self._hud(img, t_global, avec_cat=False)
        d = ImageDraw.Draw(img)
        a = _ease(t / 0.55)
        num = _calque_texte([f"{s['num']:02d}"], self.f_num, OR + (255,))
        _poser(img, num, L - num.width - 40 + 60 * (1 - a), 110, a * 0.22)   # filigrane à droite : ne gêne jamais le texte
        etiquette = _calque_texte(["À RETENIR"], self.f_petit, OR_CLAIR + (255,))
        _poser(img, etiquette, 112, 98, a)
        ls = _lignes(s["texte"], self.f_point, 960, 5)
        cal = _calque_texte(ls, self.f_point)
        y = 250 + 32 * (1 - a)
        _poser(img, cal, 100, y, a)
        larg = int(180 * _ease((t - 0.25) / 0.6))
        d.rectangle([112, int(y) - 18, 112 + larg, int(y) - 14], fill=OR)
        # pastilles de progression
        for i in range(s["sur"]):
            cx = 112 + i * 34
            d.ellipse([cx, H - 70, cx + 16, H - 54], fill=OR if i < s["num"] else (90, 66, 38))
        return img

    def image(self, t_global):
        idx = max(i for i, s in enumerate(self.scenes) if s["debut"] <= t_global + 1e-6)
        img = self.scene(self.scenes[idx], t_global)
        dt = t_global - self.scenes[idx]["debut"]
        if idx > 0 and dt < OV:
            prec = self.scene(self.scenes[idx - 1], t_global)
            img = Image.blend(prec, img, _ease(dt / OV))
        return img


def fabriquer(ident, titre, lead, jpg_bytes, racine, mode="image", points=None, categorie=""):
    """Chemin web « /videos/articles/<ident>.mp4 » de la vidéo produite, ou "" (inactif, échec, vidéo trop lourde).
    mode : « image » (photo + bandeau titre), « image_seule » (la photo porte déjà du texte), « fond » (aucune photo : personnes réelles).
    points : liste « À retenir » (une carte animée chacun) ; categorie : pastille en haut à droite."""
    if not actif():
        return ""
    try:
        racine = Path(racine)
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            plan = _construire(titre, lead, points, categorie, mode, jpg_bytes, t)
            if not plan:
                return ""
            scenes, total, audio = plan
            if not 12 <= total <= 110:
                log(f"durée inattendue ({total:.0f} s) : pas de vidéo")
                return ""
            clip = None
            if mode != "image_seule":                       # photo qui porte déjà du texte : jamais animée par l'IA (texte déformé)
                mp4 = _clip_ia(mode, jpg_bytes, titre, lead, t)
                if mp4:
                    try:
                        clip = _images_du_clip(mp4)
                    except Exception as e:  # noqa: BLE001
                        log(f"clip IA inutilisable ({type(e).__name__}) : fond en photo")
            rendu = _Rendu(titre, categorie, mode, jpg_bytes, scenes, total, clip)
            sortie = racine / "videos" / "articles" / f"{ident}.mp4"
            sortie.parent.mkdir(parents=True, exist_ok=True)
            n = int(total * FPS)
            ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{L}x{H}",
                                   "-r", str(FPS), "-i", "-", "-i", str(audio), "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
                                   "-pix_fmt", "yuv420p", "-c:a", "copy", "-t", f"{total:.2f}", "-movflags", "+faststart", str(sortie)],
                                  stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            for i in range(n):
                ff.stdin.write(rendu.image(i / FPS).tobytes())
            ff.stdin.close()
            err = ff.stderr.read().decode("utf-8", "replace")
            if ff.wait() or not sortie.exists():
                log(f"ffmpeg a échoué : {err[-300:]}")
                sortie.unlink(missing_ok=True)
                return ""
            if sortie.stat().st_size > 8_000_000:
                log(f"vidéo trop lourde ({sortie.stat().st_size / 1e6:.1f} Mo) : écartée")
                sortie.unlink(missing_ok=True)
                return ""
            log(f"vidéo prête : {sortie.name} — {sortie.stat().st_size / 1e6:.1f} Mo, {total:.0f} s, {len(scenes)} scènes, "
                f"fond {'IA animé' if clip else 'photo'}")
            return f"/videos/articles/{ident}.mp4"
    except Exception as e:  # noqa: BLE001 — jamais bloquant pour le circuit
        log(f"vidéo cloud impossible ({type(e).__name__}) : {str(e)[:160]}")
        return ""


if __name__ == "__main__":   # essai : python video_cloud.py image.jpg "Titre" "Chapô…" dossier mode "pt1|pt2|pt3" Catégorie
    os.environ["VIDEO_CLOUD"] = "1"
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv
    print(fabriquer("essai", a[2], a[3], Path(a[1]).read_bytes(), a[4] if len(a) > 4 else ".", a[5] if len(a) > 5 else "image",
                    a[6].split("|") if len(a) > 6 and a[6] else None, a[7] if len(a) > 7 else ""))
