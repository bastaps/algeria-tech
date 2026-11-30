'use strict';
/* Rattrapage de la veille JORADP (rubrique /reglementaire) : retraite les numéros du JO jamais analysés ou en échec.
   Contexte (2026-11-30) : la clé Mistral directe renvoie 402 ; l'ancien code marquait chaque numéro « analysé » AVANT l'appel IA,
   donc une panne IA effaçait le numéro pour toujours (JO n°45-61, 66-78 jamais vus ; n°62-65 et 79-82 vides, dont le n°81 avec les décrets du HCN).
   Usage : node scripts/joradp_rattrapage.js [année=2026] [numéroMin] [numéroMax] [tout]
   Moteur IA : veille_llm.js (FreeLLMAPI puis clé Gemini dédiée GEMINI_API_KEY_VEILLE) — jamais le quota du site. */
const path = require('path');
const https = require('https');
require('dotenv').config({ path: path.join(__dirname, '..', '.env') });
const J = require('../joradp');

const year = parseInt(process.argv[2], 10) || 2026;
const nMin = parseInt(process.argv[3], 10) || 1;   // le dernier texte TIC enregistré date du n°29 (avril) : tout ce qui suit est à rattraper
const nMax = parseInt(process.argv[4], 10) || 0;

(async () => {
  const data = J.loadData();
  // numéros à (re)traiter : jamais analysés, ou analysés sans qu'aucun texte n'en soit sorti pendant la panne IA
  const accueil = require('https');
  let max = nMax;
  if (!max) {
    const buf = await new Promise((res, rej) => accueil.get('https://www.joradp.dz/HFR/Accueil.htm', { agent: new https.Agent({ rejectUnauthorized: false }) }, r => { const c = []; r.on('data', d => c.push(d)); r.on('end', () => res(Buffer.concat(c))); }).on('error', rej));
    max = J.parseAccueil(buf.toString('latin1')).filter(i => i.year === year).reduce((m, i) => Math.max(m, i.numero), 0);
  }
  const deja = new Set((data.textes || []).map(t => `${t.jo_date.slice(0, 4)}-${t.jo_numStr}`));
  const aTraiter = [];
  for (let n = nMin; n <= max; n++) {
    const id = `${year}-${String(n).padStart(3, '0')}`;
    if (process.argv[5] === 'tout' || !deja.has(id)) aTraiter.push(n);   // 'tout' : retraite aussi les numéros ayant déjà un texte (dédoublonné par titre)   // pas encore de texte TIC enregistré pour ce numéro
  }
  console.log(`[rattrapage] JO ${year} n°${nMin}→${max} : ${aTraiter.length} numéros à (re)traiter`);
  let ajoutes = 0;
  for (const n of aTraiter) {
    const iss = J.buildIssue(n, year);
    data.analyzed = (data.analyzed || []).filter(x => x !== iss.id);
    data.analyzed.push(iss.id);
    ajoutes += await J.processIssue(iss, data, '');
    J.saveData(data);
    await new Promise(r => setTimeout(r, 1500));
  }
  data.lastChecked = new Date().toISOString();
  J.saveData(data);
  console.log(`[rattrapage] terminé : ${ajoutes} texte(s) TIC ajouté(s)`);
})().catch(e => { console.error('[rattrapage] ERREUR', e.message); process.exit(1); });
