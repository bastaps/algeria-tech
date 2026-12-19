"""Voix des flashs : applique la voix validée dans VoxStudio (data/culture/voix.json).

Chaîne de secours : Gemini TTS (toutes les clés, tous les modèles) -> ElevenLabs (toutes les clés) -> voix Edge équivalente.
Clés (secrets GitHub, jamais affichées) : GEMINI_API_KEYS / ELEVENLABS_API_KEYS (une par ligne) + GEMINI_API_KEY.
Vitesse : facteur par langue (speeds) ; Gemini/ElevenLabs sont accélérés avec ffmpeg (atempo : la hauteur ne change pas).
Repères de mots : exacts avec Edge, estimés (proportion de caractères) avec Gemini/ElevenLabs.
"""
import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import edge_tts
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import express as X  # noqa: E402

VOIX_JSON = Path(os.environ.get("VOIX_JSON") or (X.RACINE / "data" / "culture" / "voix.json"))
MODELES_GEMINI = ["gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"]
PAUSE_PHRASE = 0.18   # pondération des pauses (secondes) pour l'estimation des repères de mots


def _cles(nom_liste: str, nom_unique: str = "") -> list:
    brut = os.environ.get(nom_liste, "") + "\n" + (os.environ.get(nom_unique, "") if nom_unique else "")
    vus, sortie = set(), []
    for k in re.split(r"[\s,;]+", brut):
        if len(k) > 15 and k not in vus:
            vus.add(k)
            sortie.append(k)
    return sortie


def charger() -> dict:
    try:
        return json.loads(VOIX_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def choisir_preset(cfg: dict, langue: str, preset_id: str = "") -> dict:
    """Voix à utiliser : celle demandée, sinon la voix par défaut (★) de la langue, sinon None (Henri)."""
    ids = (cfg.get("validated") or {}).get(langue) or []
    ident = preset_id or (ids[0] if ids else "")
    for p in cfg.get("presets", []):
        if p["id"] == ident:
            return p
    return {}


def vitesse(cfg: dict, langue: str) -> float:
    return float((cfg.get("speeds") or {}).get(langue, 1.0))


# ── Gemini ───────────────────────────────────────────────────────────────────
def _wav(pcm: bytes, rate: int = 24000) -> bytes:
    import struct
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(pcm)) + pcm)


def _gemini(texte: str, preset: dict, cle: str, modele: str) -> bytes:
    r = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{modele}:generateContent",
        headers={"x-goog-api-key": cle, "Content-Type": "application/json"}, timeout=120,
        json={"contents": [{"role": "user", "parts": [{"text": texte.strip(),
                                                       "speechMetadata": {"style": f"{preset.get('style', 'Clear news presenter')}. Professional studio delivery."}}]}],
              "generationConfig": {"responseModalities": ["AUDIO"],
                                   "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": preset.get("base", "Orus")}}}}})
    if r.status_code != 200:
        raise RuntimeError(f"Gemini {r.status_code}")
    for part in (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", []):
        d = part.get("inlineData")
        if d and d.get("data"):
            brut = base64.b64decode(d["data"])
            mime = d.get("mimeType", "")
            if brut[:4] == b"RIFF":
                return brut
            m = re.search(r"rate=(\d+)", mime)
            return _wav(brut, int(m.group(1)) if m else 24000)
    raise RuntimeError("Gemini sans audio")


# ── ElevenLabs ───────────────────────────────────────────────────────────────
def _eleven(texte: str, cfg: dict, cle: str) -> bytes:
    el = cfg.get("elevenlabs") or {}
    if not el.get("voiceId"):
        raise RuntimeError("voix ElevenLabs non choisie")
    r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{el['voiceId']}?output_format=pcm_24000",
                      headers={"xi-api-key": cle, "Content-Type": "application/json", "Accept": "application/octet-stream"}, timeout=120,
                      json={"text": texte, "model_id": el.get("model", "eleven_multilingual_v2"),
                            "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.35, "use_speaker_boost": True}})
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs {r.status_code}")
    return _wav(r.content, 24000)


# ── Edge (secours final, avec repères de mots exacts) ────────────────────────
def edge_rate(base: str, vit: float) -> str:
    try:
        b = float(str(base).replace("%", ""))
    except ValueError:
        b = 0.0
    pct = max(-50, min(100, round(((1 + b / 100) * vit - 1) * 100)))
    return f"{'+' if pct >= 0 else ''}{pct}%"


def _edge(texte: str, voix: str, rate: str, pitch: str, sortie: Path) -> list:
    async def go():
        mots = []
        com = edge_tts.Communicate(texte, voix, rate=rate, pitch=pitch, boundary="WordBoundary")
        with open(sortie, "wb") as f:
            async for c in com.stream():
                if c["type"] == "audio":
                    f.write(c["data"])
                elif c["type"] == "WordBoundary":
                    mots.append({"mot": c.get("text", ""), "debut": c["offset"] / 1e7, "fin": (c["offset"] + c["duration"]) / 1e7})
        return mots
    for essai in range(3):
        try:
            mots = asyncio.run(go())
            if sortie.stat().st_size > 1000 and mots:
                return mots
        except Exception as e:
            X.journal(f"voix Edge : essai {essai + 1} en échec ({type(e).__name__})")
            time.sleep(3)
    raise RuntimeError("voix Edge indisponible")


def repere_mots(texte: str, duree: float) -> list:
    """Estime le début/fin de chaque mot : temps réparti selon la longueur des mots, pauses après la ponctuation."""
    mots = texte.split()
    if not mots:
        return []
    poids = []
    for m in mots:
        p = max(1, len(re.sub(r"\W", "", m))) + (4 if re.search(r"[.!?؟…]$", m) else 2 if re.search(r"[,;:،]$", m) else 0)
        poids.append(p)
    total = sum(poids)
    t, sortie = 0.0, []
    for m, p in zip(mots, poids):
        d = duree * p / total
        sortie.append({"mot": re.sub(r"[.,;:!?؟،…]+$", "", m) or m, "debut": t, "fin": t + d * 0.9})
        t += d
    return sortie


def _tempo(src: Path, dst: Path, facteur: float):
    X.ffmpeg("-i", src, "-af", f"atempo={facteur:.3f}", "-ar", 44100, "-ac", 2, dst)


def synth(texte: str, langue: str, dossier: Path, nom: str, preset_id: str = "") -> tuple:
    """Retourne (fichier audio, repères de mots, libellé du fournisseur utilisé)."""
    cfg = charger()
    preset = choisir_preset(cfg, langue, preset_id)
    vit = vitesse(cfg, langue)
    dossier.mkdir(parents=True, exist_ok=True)
    if preset.get("engine") == "gemini":
        for cle in _cles("GEMINI_API_KEYS", "GEMINI_API_KEY"):
            for modele in MODELES_GEMINI:
                try:
                    wav = dossier / f"{nom}_brut.wav"
                    wav.write_bytes(_gemini(texte, preset, cle, modele))
                    return _finaliser(wav, texte, vit, dossier, nom, f"Gemini {preset['base']}")
                except Exception as e:
                    X.journal(f"Gemini (clé …{cle[-4:]}, {modele[-9:]}) : {e}")
    if preset.get("engine") in ("gemini", "elevenlabs", "") and (cfg.get("elevenlabs") or {}).get("voiceId") and preset:
        for cle in _cles("ELEVENLABS_API_KEYS"):
            try:
                wav = dossier / f"{nom}_brut.wav"
                wav.write_bytes(_eleven(texte, cfg, cle))
                return _finaliser(wav, texte, vit, dossier, nom, "ElevenLabs")
            except Exception as e:
                X.journal(f"ElevenLabs (clé …{cle[-4:]}) : {e}")
    # Edge : voix choisie si c'est une voix Edge, sinon son équivalent publié, sinon Henri
    if preset.get("engine") == "edge" and preset.get("edgeVoice"):
        e = {"voice": preset["edgeVoice"], "rate": preset.get("rate", "+0%"), "pitch": preset.get("pitch", "+0Hz")}
    else:
        e = ((cfg.get("fallbacks") or {}).get(langue) or {}).get(preset.get("id", "")) or \
            {"voice": {"fr": "fr-FR-HenriNeural", "en": "en-GB-RyanNeural", "ar": "ar-DZ-IsmaelNeural", "dz": "ar-DZ-IsmaelNeural"}[langue],
             "rate": "+0%", "pitch": "+0Hz"}
    sortie = dossier / f"{nom}.mp3"
    mots = _edge(texte, e["voice"], edge_rate(e["rate"], vit), e["pitch"], sortie)
    return sortie, mots, f"Edge {e['voice']}"


def _finaliser(wav: Path, texte: str, vit: float, dossier: Path, nom: str, etiquette: str) -> tuple:
    final = dossier / f"{nom}.wav"
    if abs(vit - 1.0) > 0.01:
        _tempo(wav, final, vit)
    else:
        X.ffmpeg("-i", wav, "-ar", 44100, "-ac", 2, final)
    wav.unlink(missing_ok=True)
    return final, repere_mots(texte, X.duree(final)), etiquette


# ══ Série de scènes : une seule voix pour toute la vidéo, contrôle de qualité par transcription ═══════════════════
import difflib
import unicodedata

_WHISPER = {}
SEUIL_QUALITE = 0.55      # part des mots du texte retrouvés dans la transcription de la voix produite


def _norme(t: str) -> str:
    t = unicodedata.normalize("NFKD", t.lower())
    t = re.sub("[ً-ْـ]", "", t)                        # voyelles brèves et tatwil arabes
    t = re.sub("[أإآ]", "ا", t).replace("ى", "ي").replace("ة", "ه")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^\w]", "", t)


def _modele_whisper(langue: str):
    taille = "small" if langue in ("ar", "dz") else "base"
    if taille not in _WHISPER:
        try:
            from faster_whisper import WhisperModel
            _WHISPER[taille] = WhisperModel(taille, device="cpu", compute_type="int8", cpu_threads=2)
        except Exception as e:
            X.journal(f"contrôle de la voix indisponible ({type(e).__name__}) : repères estimés")
            _WHISPER[taille] = None
    return _WHISPER[taille]


def verifier(audio: Path, texte: str, langue: str):
    """Transcrit la voix produite et la compare au texte. Retourne (score 0..1, repères de mots) ; (None, None) sans Whisper."""
    modele = _modele_whisper(langue)
    if modele is None:
        return None, None
    try:
        import numpy as np                              # décodage par ffmpeg : évite PyAV (version incompatible sur certains environnements)
        brut = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
        pcm = np.frombuffer(brut, dtype=np.float32)
        segs, _ = modele.transcribe(pcm, language={"dz": "ar"}.get(langue, langue), word_timestamps=True, vad_filter=False)
        entendus = [(_norme(w.word), w.start, w.end) for s in segs for w in s.words if _norme(w.word)]
    except Exception as e:
        X.journal(f"transcription impossible ({type(e).__name__}: {str(e)[:160]} | ligne {e.__traceback__.tb_lineno})")
        return None, None
    prevus = texte.split()
    pn = [_norme(m) for m in prevus]
    sm = difflib.SequenceMatcher(None, pn, [e[0] for e in entendus], autojunk=False)
    ancres = {}
    for bloc in sm.get_matching_blocks():
        for k in range(bloc.size):
            ancres[bloc.a + k] = entendus[bloc.b + k]
    score = len(ancres) / max(1, len(prevus))
    duree = X.duree(audio)
    t_deb = entendus[0][1] if entendus else 0.0
    t_fin = entendus[-1][2] if entendus else duree
    mots, i = [], 0
    while i < len(prevus):                       # repères : exacts pour les mots retrouvés, interpolés pour les autres
        if i in ancres:
            _, a, b = ancres[i]
            mots.append({"mot": prevus[i], "debut": a, "fin": b})
            i += 1
            continue
        j = i
        while j < len(prevus) and j not in ancres:
            j += 1
        prec = mots[-1]["fin"] if mots else max(0.0, t_deb - 0.05)
        suiv = ancres[j][1] if j < len(prevus) else t_fin
        pas = max(0.05, (suiv - prec) / (j - i))
        for k in range(i, j):
            mots.append({"mot": prevus[k], "debut": prec + (k - i) * pas, "fin": prec + (k - i + 0.9) * pas})
        i = j
    return score, mots


def _conditionner(src: Path, dst: Path, vit: float):
    """Vitesse (sans changer la hauteur), fondus de 15 ms / 40 ms aux deux bouts (plus de claquements), 44,1 kHz stéréo."""
    d = X.duree(src) / max(vit, 0.5)
    af = ([f"atempo={vit:.3f}"] if abs(vit - 1.0) > 0.01 else []) + ["afade=t=in:d=0.015", f"afade=t=out:st={max(0.0, d - 0.04):.3f}:d=0.04"]
    X.ffmpeg("-i", src, "-af", ",".join(af), "-ar", 44100, "-ac", 2, dst)


class _Indisponible(Exception):
    pass


def _gemini_une(texte: str, preset: dict, essais_max: int = 2) -> bytes:
    """Une scène Gemini : toutes les clés et tous les modèles ; si tout répond « quota », on attend 25 s puis on recommence."""
    for tour in range(essais_max):
        for cle in _cles("GEMINI_API_KEYS", "GEMINI_API_KEY"):
            for modele in MODELES_GEMINI:
                try:
                    return _gemini(texte, preset, cle, modele)
                except Exception as e:
                    X.journal(f"Gemini (clé …{cle[-4:]}, {modele[-9:]}) : {e}")
        if tour + 1 < essais_max:
            X.journal("toutes les clés Gemini sont occupées : pause de 25 s puis nouvel essai")
            time.sleep(25)
    raise _Indisponible("Gemini")


def _edge_choix(cfg: dict, preset: dict, langue: str) -> dict:
    if preset.get("engine") == "edge" and preset.get("edgeVoice"):
        return {"voice": preset["edgeVoice"], "rate": preset.get("rate", "+0%"), "pitch": preset.get("pitch", "+0Hz")}
    return ((cfg.get("fallbacks") or {}).get(langue) or {}).get(preset.get("id", "")) or \
        {"voice": {"fr": "fr-FR-HenriNeural", "en": "en-GB-RyanNeural", "ar": "ar-DZ-IsmaelNeural", "dz": "ar-DZ-IsmaelNeural"}[langue],
         "rate": "+0%", "pitch": "+0Hz"}


def _scene_edge(texte, i, langue, dossier, cfg, preset, vit):
    e = _edge_choix(cfg, preset, langue)
    brut = dossier / f"v{i}_brut.mp3"
    mots_edge = _edge(texte, e["voice"], edge_rate(e["rate"], vit), e["pitch"], brut)
    final = dossier / f"v{i}.wav"
    _conditionner(brut, final, 1.0)
    brut.unlink(missing_ok=True)
    try:
        mots = [{"mot": m.get("affiche", m["mot"]), "debut": m["debut"], "fin": m["fin"]} for m in X.ponctuer(texte, mots_edge)]
    except Exception:
        mots = repere_mots(texte, X.duree(final))
    return {"fichier": final, "mots": mots, "duree": X.duree(final), "fournisseur": f"Edge {e['voice']}", "score": 1.0}


def _serie_fournisseur(fournisseur: str, textes: list, langue: str, dossier: Path, cfg: dict, preset: dict, vit: float) -> list:
    sortie = []
    for i, texte in enumerate(textes):
        if fournisseur == "edge":
            sortie.append(_scene_edge(texte, i, langue, dossier, cfg, preset, vit))
            continue
        meilleur = None
        for tentative in range(3):                       # relance si la voix est brouillée
            brut = dossier / f"v{i}_brut.wav"
            if fournisseur == "gemini":
                brut.write_bytes(_gemini_une(texte, preset))
                etiquette = f"Gemini {preset['base']}"
            else:
                ok = False
                for cle in _cles("ELEVENLABS_API_KEYS"):
                    try:
                        brut.write_bytes(_eleven(texte, cfg, cle))
                        ok = True
                        break
                    except Exception as e:
                        X.journal(f"ElevenLabs (clé …{cle[-4:]}) : {e}")
                if not ok:
                    raise _Indisponible("ElevenLabs")
                etiquette = "ElevenLabs"
            final = dossier / f"v{i}.wav"
            _conditionner(brut, final, vit)
            brut.unlink(missing_ok=True)
            score, mots = verifier(final, texte, langue)
            if score is None:
                mots, score = repere_mots(texte, X.duree(final)), 1.0
            cand = {"fichier": final, "mots": mots, "duree": X.duree(final), "fournisseur": etiquette, "score": score}
            if meilleur is None or score > meilleur["score"]:
                meilleur = cand
            X.journal(f"scène {i + 1} : qualité de la voix {score:.0%} (tentative {tentative + 1})")
            if score >= SEUIL_QUALITE:
                break
        sortie.append(meilleur)
    return sortie


def synth_serie(textes: list, langue: str, dossier: Path, preset_id: str = "") -> list:
    """Voix de TOUTES les scènes d'une vidéo avec le MÊME fournisseur (Gemini, sinon ElevenLabs, sinon Edge) : jamais de changement
    de voix en cours de vidéo. Chaque scène est contrôlée par transcription et refaite si la parole est brouillée."""
    cfg = charger()
    preset = choisir_preset(cfg, langue, preset_id)
    vit = vitesse(cfg, langue)
    dossier.mkdir(parents=True, exist_ok=True)
    ordre = (["gemini"] if preset.get("engine") == "gemini" else []) + \
            (["elevenlabs"] if (cfg.get("elevenlabs") or {}).get("voiceId") and preset and preset.get("engine") != "edge" else []) + ["edge"]
    if langue == "fr":
        paires = [normaliser_fr(t) for t in textes]
        a_dire, comptes = [p[0] for p in paires], [p[1] for p in paires]
    else:
        a_dire, comptes = textes, None

    def _remettre(res: list) -> list:
        if comptes:
            for r, c, t in zip(res, comptes, textes):
                r["mots"] = _fusionner(r["mots"], c, t.split())
        return res

    if langue == "dz" and _kasbah_dispo():
        try:
            return _serie_kasbah(_kasbah_dispo(), a_dire, dossier, vit)
        except Exception as e:
            X.journal(f"Kasbah indisponible ({type(e).__name__}) : voix suivante")
    for f in ordre:
        try:
            return _remettre(_serie_fournisseur(f, a_dire, langue, dossier, cfg, preset, vit))
        except _Indisponible as e:
            X.journal(f"{e} indisponible : toute la vidéo passe au fournisseur suivant (voix cohérente)")
    raise RuntimeError("aucune voix disponible")


def _kasbah_dispo() -> str:
    """Adresse du serveur Kasbah TTS local (darija) s'il répond, sinon chaîne vide."""
    url = os.environ.get("KASBAH_URL", "http://127.0.0.1:8191")
    try:
        urllib.request.urlopen(url + "/health", timeout=3)
        return url
    except Exception:
        return ""


def _serie_kasbah(url: str, textes: list, dossier: Path, vit: float) -> list:
    sortie = []
    for i, texte in enumerate(textes):
        t0 = time.time()
        req = urllib.request.Request(url + "/tts", json.dumps({"text": texte, "speed": 1.0}).encode(), {"Content-Type": "application/json"})
        brut = dossier / f"v{i}_brut.wav"
        brut.write_bytes(urllib.request.urlopen(req, timeout=1800).read())
        final = dossier / f"v{i}.wav"
        _conditionner(brut, final, vit)
        brut.unlink(missing_ok=True)
        score, mots = verifier(final, texte, "dz")
        if score is None:
            mots, score = repere_mots(texte, X.duree(final)), 1.0
        X.journal(f"scène {i + 1} : Kasbah {time.time() - t0:.0f} s pour {X.duree(final):.1f} s de voix, qualité {score:.0%}")
        sortie.append({"fichier": final, "mots": mots, "duree": X.duree(final), "fournisseur": "Kasbah TTS", "score": score})
    return sortie


# ══ Chiffres, années et siècles lus en français de France (« quatre-vingt-dix », jamais « nonante ») ══════════════════
_U = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze", "douze", "treize",
      "quatorze", "quinze", "seize", "dix-sept", "dix-huit", "dix-neuf"]
_D = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}


def _fr_99(n: int) -> str:
    if n < 20:
        return _U[n]
    d, u = divmod(n, 10)
    if d in _D:
        return _D[d] + (" et un" if u == 1 else ("-" + _U[u] if u else ""))
    if d == 7:                                   # soixante-dix … soixante-dix-neuf
        return "soixante et onze" if u == 1 else "soixante-" + _U[10 + u]
    if d == 8:
        return "quatre-vingts" if u == 0 else "quatre-vingt-" + _U[u]
    return "quatre-vingt-" + _U[10 + u]


def _fr_nombre(n: int) -> str:
    if n < 100:
        return _fr_99(n)
    if n < 1000:
        c, r = divmod(n, 100)
        tete = "cent" if c == 1 else _U[c] + " cent" + ("s" if r == 0 else "")
        return tete if r == 0 else tete + " " + _fr_99(r)
    if n < 1_000_000:
        m, r = divmod(n, 1000)
        tete = "mille" if m == 1 else _fr_nombre(m) + " mille"
        if m > 1 and tete.endswith("cents mille"):
            tete = tete.replace("cents mille", "cent mille")
        return tete if r == 0 else tete + " " + _fr_nombre(r)
    m, r = divmod(n, 1_000_000)
    tete = ("un million" if m == 1 else _fr_nombre(m) + " millions")
    return tete if r == 0 else tete + " " + _fr_nombre(r)


def _fr_annee(n: int) -> str:
    """Années : « mille neuf cent quatre-vingt » (pas de s à vingt et cent en fin d'année)."""
    mot = _fr_nombre(n)
    for fin, rempl in (("quatre-vingts", "quatre-vingt"), (" cents", " cent")):
        if mot.endswith(fin):
            mot = mot[:-len(fin)] + rempl
    return mot


def _romain(t: str) -> int:
    v = {"I": 1, "V": 5, "X": 10}
    tot = 0
    for i, c in enumerate(t):
        tot += -v[c] if i + 1 < len(t) and v[c] < v[t[i + 1]] else v[c]
    return tot


def _ordinal(n: int) -> str:
    if n == 1:
        return "premier"
    mot = _fr_nombre(n)
    if mot.endswith("s") and n != 3:
        mot = mot[:-1] if not mot.endswith("trois") else mot
    if mot.endswith("e"):
        mot = mot[:-1]
    if mot.endswith("q"):
        mot += "u"
    if mot.endswith("f"):
        mot = mot[:-1] + "v"
    return mot + "ième"


def normaliser_fr(texte: str):
    """(texte à dire, nombre de mots dits pour chaque mot écrit) : chiffres → lettres, siècles, « J.-C. », « % »."""
    sortie, comptes = [], []
    texte = re.sub(r"(?<=\d)[ \u202f\u00a0](?=\d{3}(?!\d))", "", texte)          # « 2 400 000 » → « 2400000 »
    for mot in texte.split():
        nv = mot
        m = re.fullmatch(r"([«(\"']*)([IVX]+)(e|er|ère)?([.,;:!?»)\"']*)", mot)
        if m and m.group(3) and _romain(m.group(2)) > 0:                         # VIe, XIXe, Ier
            n = _romain(m.group(2))
            nv = m.group(1) + ("premier" if m.group(3) in ("er", "ère") and n == 1 else _ordinal(n)) + m.group(4)
        else:
            nv = re.sub(r"(\d+)(er|ère|e|ème)\b", lambda k: ("premier" if k.group(1) == "1" else _ordinal(int(k.group(1)))), nv)
            nv = re.sub(r"(\d+),(\d+)", lambda k: _fr_nombre(int(k.group(1))) + " virgule " + " ".join(_fr_nombre(int(c)) if c != "0" else "zéro" for c in k.group(2)) if len(k.group(2)) <= 1 else _fr_nombre(int(k.group(1))) + " virgule " + _fr_nombre(int(k.group(2))), nv)
            nv = re.sub(r"(?<!\d)(1\d{3}|20\d{2})(?!\d)", lambda k: _fr_annee(int(k.group(1))), nv)          # années
            nv = re.sub(r"\d+", lambda k: _fr_nombre(int(k.group(0))), nv)
            nv = nv.replace("%", " pour cent").replace("J.-C.", "Jésus-Christ").replace("J.-C", "Jésus-Christ")
        nv = re.sub(r"\bTimgad\b", "Tiimgad", nv).strip()                 # prononciation : le I long
        sortie.append(nv)
        comptes.append(max(1, len(nv.split())))
    return " ".join(sortie), comptes


def _fusionner(mots: list, comptes: list, originaux: list) -> list:
    """Remet les mots écrits d'origine (« 1992 ») sur les repères de temps des mots dits (« mille neuf cent… »)."""
    if sum(comptes) != len(mots) or len(comptes) != len(originaux):
        return mots
    sortie, i = [], 0
    for n, orig in zip(comptes, originaux):
        groupe = mots[i:i + n]
        sortie.append({"mot": orig, "debut": groupe[0]["debut"], "fin": groupe[-1]["fin"]})
        i += n
    return sortie
