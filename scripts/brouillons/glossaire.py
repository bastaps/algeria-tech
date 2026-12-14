"""Glossaire officiel arabe → français (data/glossaire_dz.json) côté Python : même logique que glossaire-dz.js / functions/_lib/glossaire.js.
bloc(texte) : consignes à ajouter au prompt (vide si le texte n'est pas en arabe) ; corriger(s) : filet de correction après la rédaction."""
import json
import re
from pathlib import Path

_G = json.loads((Path(__file__).resolve().parents[2] / "data" / "glossaire_dz.json").read_text(encoding="utf-8"))


def _norm(s):
    s = re.sub(r"[ً-ٰٟـ]", "", str(s or ""))
    s = re.sub("[أإآٱ]", "ا", s).replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", " ", s)


_INDEX = [(g, [_norm(c) for c in e["cles"]], e["cles"][0], e["fr"]) for g in ("fonctions", "institutions", "personnes") for e in _G[g]]
_CORR = [(re.compile(c["re"], re.I), c["par"]) for c in _G["corrections"]]


def bloc(texte):
    if not re.search(r"[؀-ۿ]", str(texte or "")):
        return ""
    t = _norm(texte)
    vus, lignes = set(), []
    for g, cles, ar, fr in _INDEX:
        if any(c and c in t for c in cles) and (g, fr) not in vus:
            vus.add((g, fr))
            lignes.append(f"- {ar} → {fr}")
    return ("\n\n══ TRADUCTION PROFESSIONNELLE ARABE → FRANÇAIS — OBLIGATOIRE ══\n" + "\n".join("• " + r for r in _G["regles"])
            + (("\n\nGLOSSAIRE DE CE TEXTE (forme française officielle, à reprendre telle quelle) :\n" + "\n".join(lignes)) if lignes else "") + "\n")


def corriger(s):
    if not isinstance(s, str) or not s:
        return s
    for rx, par in _CORR:
        s = rx.sub(par, s)
    return s
