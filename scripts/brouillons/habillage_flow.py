"""Habillage des clips Google Flow : Flow écrit mal le français accentué (texte incrusté illisible, « Albeede ufffowile… »).
Règle (2026-11-30) : Flow génère le décor + la voix off SANS aucun texte à l'écran ; le titre est incrusté ici, proprement,
aux couleurs du site (bandeau Or & Marron, fondu d'entrée), avec la pastille de marque et la catégorie.
Entrée : clip Flow (mp4 16:9). Sortie : mp4 H.264 + AAC 1280x720, même durée, audio conservé. Toute erreur lève une exception
(l'appelant garde alors le clip brut)."""
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

import video_cloud as VC

L, H = 1280, 720
OR, MARRON_SOMBRE = VC.OR, VC.MARRON_SOMBRE


def _calque(titre, categorie=""):
    """PNG RGBA plein cadre : pastille de marque en haut à gauche, bandeau titre en bas."""
    im = Image.new("RGBA", (L, H), (0, 0, 0, 0))
    # voile bas pour la lisibilité
    voile = Image.new("RGBA", (L, 300), (0, 0, 0, 0))
    dv = ImageDraw.Draw(voile)
    for y in range(300):
        dv.line([(0, y), (L, y)], fill=(12, 7, 3, int(215 * (y / 299) ** 1.4)))
    im.alpha_composite(voile, (0, H - 300))
    d = ImageDraw.Draw(im)
    # pastille de marque
    pf = VC._police(22)
    marque = "ALGERIA TECH"
    w = int(pf.getlength(marque)) + 36
    d.rounded_rectangle([34, 30, 34 + w, 74], radius=22, fill=(*MARRON_SOMBRE, 215), outline=OR, width=2)
    d.text((52, 38), marque, font=pf, fill=(232, 190, 120, 255))
    if categorie:
        cf = VC._police(20)
        cw = int(cf.getlength(categorie.upper())) + 28
        d.rounded_rectangle([34 + w + 12, 30, 34 + w + 12 + cw, 74], radius=22, fill=(*OR, 235))
        d.text((34 + w + 26, 39), categorie.upper(), font=cf, fill=(*MARRON_SOMBRE, 255))
    # titre
    police = VC._police(44)
    lignes = VC._lignes(titre, police, L - 150, max_lignes=3)
    pas = int(police.size * 1.22)
    haut = H - 56 - pas * len(lignes)
    d.rectangle([54, haut + 6, 60, haut + pas * len(lignes) - 6], fill=(*OR, 255))   # filet doré
    calque = VC._calque_texte(lignes, police)
    im.alpha_composite(calque, (74, haut - 4))
    return im


def habiller(clip_in, clip_out, titre, categorie="", entree=0.5):
    """Incruste le bandeau titre sur le clip Flow. Retourne le chemin du fichier produit."""
    clip_in, clip_out = Path(clip_in), Path(clip_out)
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "calque.png"
        _calque(titre, categorie).save(png)
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(clip_in), "-loop", "1", "-i", str(png), "-filter_complex",
               f"[0:v]scale={L}:{H}:force_original_aspect_ratio=increase,crop={L}:{H},setsar=1[v];"
               f"[1:v]format=rgba,fade=t=in:st={entree}:d=0.6:alpha=1[o];[v][o]overlay=0:0:shortest=1,format=yuv420p[out]",
               "-map", "[out]", "-map", "0:a?", "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-c:a", "aac",
               "-b:a", "160k", "-movflags", "+faststart", str(clip_out)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode or not clip_out.exists() or clip_out.stat().st_size < 100_000:
            raise RuntimeError("habillage ffmpeg en échec : " + (r.stderr or "")[-300:])
    return clip_out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    habiller(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
    print("ok", sys.argv[2])
