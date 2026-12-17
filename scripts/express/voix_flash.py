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
