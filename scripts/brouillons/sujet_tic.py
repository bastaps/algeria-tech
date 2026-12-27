"""Vérifie qu'un mail (titre + texte) parle des sujets du site : TIC, télécoms, mobile, IA, numérique.
Usage : python sujet_tic.py "<titre>" "<texte>"  → imprime « ok » ou « hors sujet TIC : raison » (utilisé par mail-watcher pour le WEF, CES, MWC…)."""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import perimetre as P  # noqa: E402

titre = sys.argv[1] if len(sys.argv) > 1 else ""
texte = sys.argv[2] if len(sys.argv) > 2 else ""
import accusations as _ACC0
_b0, _r0 = _ACC0.accusation(titre, texte)
if _b0:
    print("hors sujet : sujet bloqué par l'éditeur (" + _r0 + ")")
    sys.exit(0)
if len(sys.argv) > 3 and sys.argv[3] == "strict":   # forums généralistes (WEF) : le sujet TIC doit être le FOND de l'annonce, pas un mot au passage
    import re
    FORT = re.compile(r"\bAI\b|artificial intelligence|intelligence artificielle|digital|num[ée]rique|cyber|telecom|t[ée]l[ée]com|5g|broadband|semiconductor|data ?cent|cloud|software|algorithm|robot|internet", re.I)
    ok = FORT.search(titre) or len(FORT.findall(texte)) >= 3
    print("ok" if ok else "hors sujet : forum généraliste, le texte ne traite pas d'IA, de numérique ni de télécoms")
    sys.exit(0)
import accusations as _ACC
_b, _r = _ACC.accusation(titre, texte)
if _b:
    print("hors sujet : sujet bloqué par l'éditeur (" + _r + ")")
    sys.exit(0)
hs, raison = P.hors_sujet(titre, texte)
if hs and len(P.TIC_FORT.findall(texte)) >= 8 and not P.NON_TIC.search(titre):
    hs = False   # un long texte (rapport, communiqué) dont le fond parle d'IA / numérique / télécoms, même si le titre n'en parle pas
print(f"hors sujet : {raison}" if hs else "ok")
