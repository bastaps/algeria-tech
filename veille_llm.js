'use strict';
/* ═══════════════════════════════════════════════════════════════
   VEILLE_LLM.JS — moteur IA de la veille réglementaire (/reglementaire : JORADP, ARPCE)
   ─────────────────────────────────────────────────────────────
   Règle (2026-11-30) : la veille ne doit JAMAIS manquer de jetons ni consommer le quota du site (en ligne / localhost). Elle utilise :
     1. FreeLLMAPI (routeur gratuit local, port 3001) — seulement quand le PC est allumé et que le routeur répond ;
     2. une clé Gemini DÉDIÉE (GEMINI_API_KEY_VEILLE, compte bastaps@gmail.com Pro) si elle est définie ;
   et rien d'autre : ni Mistral (la clé directe renvoie 402 « subscription »), ni la chaîne du Hub (quota partagé avec le site).
   Si aucun moteur ne répond, l'appelant NE marque PAS le numéro comme traité : il est retenté au passage suivant.
   Interface : ask(payload, { timeout }) → corps JSON brut au format OpenAI { choices:[{ message:{ content } }] }, comme callMistral.
═══════════════════════════════════════════════════════════════ */
const path = require('path');
const http = require('http');
const https = require('https');
try { require('dotenv').config({ path: path.join(__dirname, '.env') }); } catch (e) { /* dotenv absent : variables déjà présentes */ }

const FREE_URL = (process.env.FREELLMAPI_URL || 'http://localhost:3001').replace(/\/$/, '');
const FREE_KEY = process.env.FREELLMAPI_KEY || '';
const GEMINI_VEILLE = process.env.GEMINI_API_KEY_VEILLE || '';
const GEMINI_MODELES = ['gemini-2.5-flash-lite', 'gemini-3.8-flash'];   // 2.5-flash n'est plus offert aux nouveaux comptes (404, 2026-11-30)

function post(urlStr, headers, body, timeout) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const lib = u.protocol === 'https:' ? https : http;
    const req = lib.request({
      hostname: u.hostname, port: u.port || (u.protocol === 'https:' ? 443 : 80), path: u.pathname + u.search, method: 'POST',
      headers: { 'Content-Type': 'application/json', 'User-Agent': 'AlgeriaTech-Veille/1.0', ...headers, 'Content-Length': Buffer.byteLength(body) },
    }, res => {
      let raw = ''; res.on('data', c => raw += c); res.on('end', () => resolve({ status: res.statusCode, raw }));
    });
    req.setTimeout(timeout, () => req.destroy(new Error('délai dépassé')));
    req.on('error', reject);
    req.write(body); req.end();
  });
}

async function viaFreeLLMAPI(req, timeout) {
  if (!FREE_KEY) throw new Error('FREELLMAPI_KEY absente');
  const corps = { model: 'auto', messages: req.messages, temperature: req.temperature ?? 0.05, max_tokens: Math.max(req.max_tokens || 0, 1500) };
  if (req.response_format) corps.response_format = req.response_format;
  const r = await post(`${FREE_URL}/v1/chat/completions`, { Authorization: `Bearer ${FREE_KEY}` }, JSON.stringify(corps), timeout);
  if (r.status !== 200) throw new Error(`FreeLLMAPI HTTP ${r.status} ${r.raw.slice(0, 120)}`);
  const j = JSON.parse(r.raw);
  const content = j.choices && j.choices[0] && j.choices[0].message && j.choices[0].message.content;
  if (!content) throw new Error('FreeLLMAPI : réponse vide');
  return JSON.stringify({ choices: [{ message: { content } }], moteur: `freellmapi:${j.model || 'auto'}` });
}

async function viaGeminiVeille(req, timeout) {
  if (!GEMINI_VEILLE) throw new Error('GEMINI_API_KEY_VEILLE absente');
  const prompt = req.messages.map(m => m.content).join('\n\n');
  let derniere = '';
  for (const modele of GEMINI_MODELES) {
    const r = await post(`https://generativelanguage.googleapis.com/v1beta/models/${modele}:generateContent`, { 'x-goog-api-key': GEMINI_VEILLE },
      JSON.stringify({ contents: [{ role: 'user', parts: [{ text: prompt }] }], generationConfig: { temperature: req.temperature ?? 0.05, responseMimeType: 'application/json' } }), timeout);
    if (r.status === 200) {
      const t = (JSON.parse(r.raw).candidates?.[0]?.content?.parts || []).map(p => p.text || '').join('');
      if (t) return JSON.stringify({ choices: [{ message: { content: t } }], moteur: `gemini-veille:${modele}` });
    }
    derniere = `${modele} HTTP ${r.status}`;
  }
  throw new Error('Gemini (clé veille) : ' + derniere);
}

async function ask(payload, { timeout = 90000 } = {}) {
  const req = typeof payload === 'string' ? JSON.parse(payload) : payload;
  const erreurs = [];
  for (const [nom, fn] of [['FreeLLMAPI', viaFreeLLMAPI], ['Gemini veille', viaGeminiVeille]]) {
    try { return await fn(req, timeout); } catch (e) { erreurs.push(`${nom} : ${e.message}`); }
  }
  throw new Error('aucun moteur de veille disponible (' + erreurs.join(' | ') + ')');
}

module.exports = { ask };
