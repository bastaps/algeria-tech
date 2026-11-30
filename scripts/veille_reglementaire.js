'use strict';
/* ═══════════════════════════════════════════════════════════════
   VEILLE RÉGLEMENTAIRE QUOTIDIENNE — rubrique /reglementaire (JORADP + ARPCE)
   ─────────────────────────────────────────────────────────────
   Un seul passage fait tout : numéros du Journal officiel (nouveaux + trous de l'année), publications ARPCE, export des fichiers
   statiques lus par la page en ligne (joradp_static.json, arpce_static.json).
   Moteur IA : veille_llm.js = FreeLLMAPI (PC allumé) puis clé Gemini dédiée GEMINI_API_KEY_VEILLE. Jamais Mistral (402), jamais le
   quota du site. Un numéro dont l'analyse échoue n'est PAS marqué traité : il est retenté au passage suivant.
   Modes :
     node scripts/veille_reglementaire.js --push   PC allumé (tâche Windows quotidienne) : contrôle, fusion avec la base du dépôt,
                                                    puis publication des 4 fichiers (clone temporaire d'origin/main, jamais l'arbre de travail)
     node scripts/veille_reglementaire.js --ci      GitHub Actions (PC éteint) : contrôle seul ; le workflow commit lui-même
     node scripts/veille_reglementaire.js           contrôle local seul (localhost : le Hub sert /api/joradp et /api/arpce)
   Options : --max-gap N (numéros du passé à rattraper par passage, défaut 12) · --force (ignore le garde « déjà fait il y a < 5 h »)
═══════════════════════════════════════════════════════════════ */
const fs = require('fs');
const path = require('path');
const https = require('https');
const { execFileSync } = require('child_process');
const RACINE = path.join(__dirname, '..');
try { require('dotenv').config({ path: path.join(RACINE, '.env'), quiet: true }); } catch (e) { /* variables déjà présentes (CI) */ }
const J = require('../joradp');
const { ask } = require('../veille_llm');
const A = require('../arpce');

const args = process.argv.slice(2);
const PUSH = args.includes('--push');
const CI = args.includes('--ci');
const FORCE = args.includes('--force');
const MAX_GAP = parseInt(args[args.indexOf('--max-gap') + 1], 10) || 12;
const FICHIERS = ['joradp_veille.json', 'arpce_veille.json', 'joradp_static.json', 'arpce_static.json'];
const JOURNAL = process.env.VEILLE_LOG || path.join('E:\\MonStudioIA', 'veille-reglementaire', 'veille.log');

function log(m) {
  const l = `${new Date().toISOString()} ${m}`;
  console.log(l);
  try { fs.mkdirSync(path.dirname(JOURNAL), { recursive: true }); fs.appendFileSync(JOURNAL, l + '\n'); } catch (e) { /* journal facultatif (CI) */ }
}

function git(cwd, ...a) { return execFileSync('git', a, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim(); }

/* Fusion de deux bases (locale + dépôt) : union par identifiant, la plus récente date de contrôle l'emporte. */
function fusionJoradp(a, b) {
  const textes = new Map();
  // clé = id + début du titre : plusieurs textes d'un même JO sans numéro de texte partagent le même id (« …-x ») et s'écrasaient
  [...(b.textes || []), ...(a.textes || [])].forEach(t => textes.set(`${t.id}|${String(t.titre || '').slice(0, 70)}`, t));
  return {
    lastChecked: [a.lastChecked, b.lastChecked].filter(Boolean).sort().pop() || null,
    analyzed: [...new Set([...(b.analyzed || []), ...(a.analyzed || [])])].slice(-600),
    textes: [...textes.values()].sort((x, y) => String(y.jo_date).localeCompare(String(x.jo_date)) || (y.jo_numero - x.jo_numero)).slice(0, 500),
  };
}
function fusionArpce(a, b) {
  const items = new Map();
  [...(b.items || []), ...(a.items || [])].forEach(t => items.set(`${t.id}|${String(t.titre || '').slice(0, 70)}`, t));
  return {
    lastChecked: [a.lastChecked, b.lastChecked].filter(Boolean).sort().pop() || null,
    items: [...items.values()].sort((x, y) => String(y.jo_date || '').localeCompare(String(x.jo_date || ''))).slice(0, 300),
  };
}

function accueilJoradp() {
  return new Promise((resolve, reject) => {
    https.get('https://www.joradp.dz/HFR/Accueil.htm', { agent: new https.Agent({ rejectUnauthorized: false }), headers: { 'User-Agent': 'AlgeriaTech-Veille/1.0' }, timeout: 40000 }, r => {
      const c = []; r.on('data', d => c.push(d)); r.on('end', () => {
        const buf = Buffer.concat(c); const u = buf.toString('utf-8');
        resolve(J.parseAccueil(u.includes('MaxWin') ? u : buf.toString('latin1')));
      });
    }).on('error', reject).on('timeout', function () { this.destroy(new Error('Accueil JORADP : délai dépassé')); });
  });
}

function exporterStatiques(joradp, arpce, dossier) {
  const generated = new Date().toISOString();
  fs.writeFileSync(path.join(dossier, 'joradp_static.json'), JSON.stringify({ textes: joradp.textes || [], lastChecked: joradp.lastChecked || null, total: (joradp.textes || []).length, generated }));
  fs.writeFileSync(path.join(dossier, 'arpce_static.json'), JSON.stringify({ items: arpce.items || [], lastChecked: arpce.lastChecked || null, total: (arpce.items || []).length, generated }));
}

async function publier() {
  const tmp = path.join(RACINE, '..', 'algeria-tech-veille-tmp');
  try { git(RACINE, 'worktree', 'remove', '--force', tmp); } catch (e) { /* absent */ }
  git(RACINE, 'fetch', 'origin', 'main');
  git(RACINE, 'worktree', 'add', '--detach', tmp, 'origin/main');
  try {
    const lire = (f, d) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch (e) { return d; } };
    const joradp = fusionJoradp(J.loadData(), lire(path.join(tmp, 'joradp_veille.json'), {}));
    const arpce = fusionArpce(A.loadData(), lire(path.join(tmp, 'arpce_veille.json'), {}));
    J.saveData(joradp); A.saveData(arpce);                       // la base locale reçoit aussi ce que le cloud a trouvé
    fs.writeFileSync(path.join(tmp, 'joradp_veille.json'), JSON.stringify(joradp, null, 2));
    fs.writeFileSync(path.join(tmp, 'arpce_veille.json'), JSON.stringify(arpce, null, 2));
    exporterStatiques(joradp, arpce, tmp);
    exporterStatiques(joradp, arpce, RACINE);                    // localhost : mêmes fichiers
    git(tmp, 'add', ...FICHIERS);
    if (!git(tmp, 'status', '--porcelain')) { log('rien de nouveau à publier'); return false; }
    git(tmp, '-c', 'user.name=bastaps', '-c', 'user.email=alexandre.y.basta@gmail.com', 'commit', '-m',
      `Veille réglementaire : mise à jour quotidienne (${joradp.textes.length} textes JORADP, ${arpce.items.length} publications ARPCE)`);
    git(tmp, 'push', 'origin', 'HEAD:main');
    log('publié sur GitHub (déploiement Cloudflare en cours)');
    return true;
  } finally {
    try { git(RACINE, 'worktree', 'remove', '--force', tmp); } catch (e) { log('nettoyage du clone temporaire impossible : ' + e.message); }
  }
}

(async () => {
  const d0 = J.loadData();
  if (!FORCE && !CI && d0.lastChecked && Date.now() - new Date(d0.lastChecked).getTime() < 5 * 3600 * 1000 && d0.veilleQuotidienne &&
      Date.now() - new Date(d0.veilleQuotidienne).getTime() < 5 * 3600 * 1000) {
    log('déjà passé il y a moins de 5 h — rien à faire (--force pour insister)'); return;
  }
  log(`début (${CI ? 'GitHub Actions' : PUSH ? 'PC, avec publication' : 'PC, local'})`);

  // Test du moteur IA dès le début (1 appel minimal) : le passage ne doit jamais « réussir » en silence sans pouvoir analyser un JO.
  let moteurOk = true;
  try {
    const r = await ask(JSON.stringify({ messages: [{ role: 'user', content: 'Réponds uniquement {"ok":true} en JSON' }], response_format: { type: 'json_object' }, max_tokens: 20 }), { timeout: 40000 });
    log('moteur IA OK : ' + (JSON.parse(r).moteur || '?'));
  } catch (e) {
    moteurOk = false;
    log('moteur IA INDISPONIBLE : ' + e.message);
  }

  // 1) Journal officiel : nouveaux numéros de la page d'accueil
  let ajoutes = 0;
  try { ajoutes += await J.checkJoradp(''); } catch (e) { log('JORADP (nouveaux numéros) : ' + e.message); }

  // 2) Trous de l'année : numéros jamais analysés ou en échec (la panne IA de juin→novembre 2026 en avait laissé ~30)
  try {
    const an = new Date().getFullYear();
    const liste = await accueilJoradp();
    const max = liste.filter(i => i.year === an).reduce((m, i) => Math.max(m, i.numero), 0);
    const data = J.loadData();
    const connus = new Set(data.analyzed || []);
    const trous = [];
    for (let n = max; n >= 1 && trous.length < MAX_GAP; n--) if (!connus.has(`${an}-${String(n).padStart(3, '0')}`)) trous.push(n);
    log(`JO ${an} : dernier numéro ${max} ; ${trous.length} trou(s) à rattraper cette fois : ${trous.join(', ') || 'aucun'}`);
    for (const n of trous) {
      const iss = liste.find(i => i.numero === n && i.year === an) || J.buildIssue(n, an);
      data.analyzed = (data.analyzed || []).filter(x => x !== iss.id); data.analyzed.push(iss.id);
      ajoutes += await J.processIssue(iss, data, '');
      J.saveData(data);
      await new Promise(r => setTimeout(r, 1500));
    }
  } catch (e) { log('JORADP (trous) : ' + e.message); }

  // 3) ARPCE (pas d'IA : toutes ses publications sont du domaine)
  try { await A.checkArpce(3); } catch (e) { log('ARPCE : ' + e.message); }

  const joradp = J.loadData(), arpce = A.loadData();
  joradp.veilleQuotidienne = new Date().toISOString();
  J.saveData(joradp);
  exporterStatiques(joradp, arpce, RACINE);
  log(`terminé : ${ajoutes} texte(s) JORADP ajouté(s) ; base = ${joradp.textes.length} textes JORADP, ${arpce.items.length} publications ARPCE`);

  // En ligne : un moteur IA absent (secret manquant ou clé refusée) doit se voir — passage rouge, e-mail GitHub — sans bloquer la publication ci-dessus
  if (CI && !moteurOk) { log('ÉCHEC VOLONTAIRE : aucun moteur IA (secret GEMINI_API_KEY_VEILLE absent ou refusé ?)'); process.exitCode = 1; }

  if (PUSH) { try { await publier(); } catch (e) { log('publication impossible : ' + e.message); process.exitCode = 1; } }
})().catch(e => { log('ERREUR : ' + e.message); process.exit(1); });
