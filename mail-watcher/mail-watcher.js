/**
 * mail-watcher.js — Surveillance des mails opérateurs → publication Algeria Tech
 * ---------------------------------------------------------------------------
 * Se connecte à la boîte Yahoo en IMAP, récupère les mails des DERNIÈRES 72 h
 * provenant des domaines surveillés (Mobilis / Ooredoo / Djezzy), détermine s'il
 * s'agit d'un communiqué ou d'une offre, récupère les images, fait rédiger un
 * article par l'IA (/api/smart-generate) puis le publie (/api/create-article).
 *
 * Modes :
 *   node mail-watcher.js           → passage normal (mails NON LUS des 72 h)
 *   node mail-watcher.js --test    → publie UN seul mail opérateur récent,
 *                                    même déjà LU (pour vérifier la chaîne)
 *   node mail-watcher.js --dry     → simule (extraction + rédaction) sans publier
 *
 * Anti-doublon : par Message-Id ET par sujet normalisé (une « relance » ou un
 * « RECTIFICATIF » du même communiqué n'est pas republié).
 *
 * Config : tout est dans .env à la racine (jamais de secret en dur ici).
 */

const path = require('path');
// .env reste à la racine du projet (partagé avec le serveur) — on le lit un cran au-dessus.
require('dotenv').config({ path: path.join(__dirname, '..', '.env') });
const { ImapFlow } = require('imapflow');
const { simpleParser } = require('mailparser');
const { spawn } = require('child_process');
const fs = require('fs');
const mammoth = require('mammoth');
const pdfParse = require('pdf-parse');
const WordExtractor = require('word-extractor');

// ── Configuration (depuis .env) ────────────────────────────────────────────
const CFG = {
  user:    process.env.YAHOO_IMAP_USER || '',
  pass:    process.env.YAHOO_IMAP_PASS || '',
  host:    process.env.YAHOO_IMAP_HOST || 'imap.mail.yahoo.com',
  port:    parseInt(process.env.YAHOO_IMAP_PORT || '993', 10),
  apiBase: process.env.INGEST_API_BASE || `http://localhost:${process.env.PORT || 3000}`,
  domains: (process.env.MAIL_WATCH_DOMAINS || 'mobilis.dz,ooredoo.dz,ooredoo.com,djezzy.dz,djezzy.com')
             .split(',').map(s => s.trim().toLowerCase()).filter(Boolean),
  senders: (process.env.MAIL_WATCH_SENDERS || '')
             .split(',').map(s => s.trim().toLowerCase()).filter(Boolean),
  autoPublish: (process.env.MAIL_AUTO_PUBLISH || 'true').toLowerCase() === 'true',
  markSeen:    (process.env.MAIL_MARK_SEEN   || 'false').toLowerCase() === 'true',
  style:       process.env.MAIL_ARTICLE_STYLE || 'aps',
  categorie:   process.env.MAIL_CATEGORIE || 'Mobile', // opérateurs → toujours "Mobile"
  sinceHours:  parseInt(process.env.MAIL_SINCE_HOURS || '72', 10), // ne lire que les mails récents
};

// ── Expéditeurs ajoutés le 2026-12-12 : fournisseurs (Huawei, Ericsson), salons (MWC et GSMA, CES), forum (World Economic Forum) ─────────
// Les opérateurs (Mobilis, Ooredoo, Djezzy) gardent leur circuit complet (communiqué officiel + article). Les autres expéditeurs :
//  - jamais d'article tiré d'une invitation, d'une promotion ou d'une publicité (billets, inscriptions, webinaires, « (AD) ») ;
//  - sujet TIC / télécoms / IA / numérique obligatoire (le WEF n'est repris que s'il parle de ces sujets) ;
//  - plafond quotidien (MAIL_MAX_AUTRES_JOUR, 5 par défaut) pour rester dans les quotas GRATUITS de la chaîne IA (Gemini, Groq, OpenRouter, Mistral) ;
//    au-delà, le mail reste non lu et sera repris le lendemain.
const PROFILS = [
  { rx: /(^|\.)huawei\.com$/, nom: 'Huawei', categorie: 'Entreprises' },
  { rx: /(^|\.)ericsson\.com$/, nom: 'Ericsson', categorie: 'Entreprises' },
  { rx: /(^|\.)(gsma\.com|4yfn\.com|mwc[a-z]*\.com)$/, nom: 'MWC / GSMA', categorie: 'Innovation' },
  { rx: /(^|\.)(cta-tech\.org|cta\.tech|ces\.tech)$/, nom: 'CES', categorie: 'Innovation' },
  { rx: /(^|\.)weforum\.org$/, nom: 'World Economic Forum', categorie: 'Monde' },
];
const DOMAINES_AJOUTES = ['huawei.com', 'ericsson.com', 'gsma.com', '4yfn.com', 'mwcbarcelona.com', 'mwclasvegas.com', 'mwcshanghai.com', 'mwckigali.com',
  'cta-tech.org', 'cta.tech', 'ces.tech', 'weforum.org'];
for (const d of DOMAINES_AJOUTES) if (!CFG.domains.includes(d)) CFG.domains.push(d);
function profilExpediteur(domain) { for (const p of PROFILS) if (p.rx.test(domain || '')) return p; return null; }
const MAX_AUTRES_JOUR = parseInt(process.env.MAIL_MAX_AUTRES_JOUR || '5', 10);
const PROMO_RX = /(register|registration|tickets?\b|\bpass(es)?\b|early[- ]?bird|discount|% off|save the date|you are invited|invitation|join us|webinar|rsvp|last chance|don'?t miss|book your|exhibit|sponsorship|inscri|billet|réduction|offre limitée|dernière chance|newsletter|rejoignez)/i;
const NEWS_RX = /(press release|communiqu|announce|unveil|launch|report\b|study|survey|rapport|étude|annonce|dévoile|lance\b|publie|record|award|prize|trophée|results?\b|résultats|renforce|présente|introduit|signe|partenariat|accord|collabor|nomm|inaugur|déploie|étend|obtient|remporte|distingu|advances|expands|introduces|partners|selects|signs|deploys|achieves|wins|new \w+)/i;
function horsSujetTIC(titre, texte, strict) {
  try {
    const { execFileSync } = require('child_process');
    const out = execFileSync('python', [path.join(__dirname, '..', 'scripts', 'brouillons', 'sujet_tic.py'), titre, String(texte).slice(0, 4000), ...(strict ? ['strict'] : [])],
      { env: { ...process.env, PYTHONUTF8: '1' }, encoding: 'utf8', windowsHide: true, timeout: 60000 }).trim();
    return out.startsWith('hors') ? out : '';
  } catch { return ''; }   // vérification indisponible : on ne bloque pas
}
function nettoyerSource(t) {
  return String(t || '')
    .replace(/https?:\/\/\S+/g, ' ').replace(/&#?\w+;/g, ' ').replace(/[​-‏⁠͏­﻿]/g, '')
    .replace(/^[ \t\-_=*•·|]+$/gm, ' ').replace(/(view|open) (this )?(email )?(in|on) (your )?(browser|web version)[^\n]*/gi, ' ')
    .replace(/web version:?/gi, ' ').replace(/[ \t]+/g, ' ').replace(/\n\s*\n+/g, '\n\n').trim();
}
const jourCle = () => new Date().toISOString().slice(0, 10);

// Modes d'exécution (ligne de commande)
const TEST_MODE = process.argv.includes('--test'); // 1 mail, même lu, publié
const DRY_RUN   = process.argv.includes('--dry');  // ne publie pas
const FORCE_UNE = process.argv.includes('--une');  // position 1 (à la une)

const STATE_FILE = path.join(__dirname, '.mail-watcher-state.json');
const MIN_IMAGE_BYTES = 3000;   // en-dessous = pixel de tracking / puce, on ignore
const MIN_MOTS_SOURCE = 120;    // en dessous, la source ne permet pas un vrai article (pas d'invention possible)
const RELANCE_KEEP_DAYS = 30;   // combien de temps un sujet bloque ses relances

// ── Petit journal horodaté ──────────────────────────────────────────────────
const log = (...a) => console.log(`[${new Date().toLocaleTimeString('fr-FR')}]`, ...a);
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ── État (mails déjà traités) ───────────────────────────────────────────────
// processed : dédup par Message-Id.  subjects : dédup par sujet normalisé (relances).
function loadState() {
  try {
    const s = JSON.parse(fs.readFileSync(STATE_FILE, 'utf8'));
    return { processed: s.processed || {}, subjects: s.subjects || {}, bodies: s.bodies || {}, quota: s.quota || {} };
  } catch { return { processed: {}, subjects: {}, bodies: {}, quota: {} }; }
}
function saveState(state) {
  const prune = (obj, max) => {
    const ids = Object.keys(obj);
    if (ids.length > max) {
      const sorted = ids.sort((a, b) => new Date(obj[a]) - new Date(obj[b]));
      for (const id of sorted.slice(0, ids.length - max)) delete obj[id];
    }
  };
  prune(state.processed, 500);
  prune(state.subjects, 500);
  prune(state.bodies || (state.bodies = {}), 500);
  fs.writeFileSync(STATE_FILE, JSON.stringify(state, null, 2));
}

// ── Notification Windows (bulle NotifyIcon, injection-safe via env) ──────────
function showToast(title, message) {
  const ps = [
    'Add-Type -AssemblyName System.Windows.Forms;',
    'Add-Type -AssemblyName System.Drawing;',
    '$n = New-Object System.Windows.Forms.NotifyIcon;',
    '$n.Icon = [System.Drawing.SystemIcons]::Information;',
    '$n.Visible = $true;',
    '$n.ShowBalloonTip(9000, $env:TOAST_TITLE, $env:TOAST_MSG, [System.Windows.Forms.ToolTipIcon]::Info);',
    'Start-Sleep -Seconds 9; $n.Dispose();',
  ].join(' ');
  try {
    const child = spawn('powershell.exe',
      ['-NoProfile', '-STA', '-WindowStyle', 'Hidden', '-Command', ps],
      { windowsHide: true, detached: true, stdio: 'ignore',
        env: { ...process.env, TOAST_TITLE: title, TOAST_MSG: message } });
    child.unref();
  } catch (e) { log('Toast KO:', e.message); }
}

// ── Classification communiqué / offre ───────────────────────────────────────
function classify(subject, text) {
  if (/communiqu[ée]\s*(de\s*presse)?/i.test(subject)) return 'Communiqué';
  const s = `${subject} ${text}`.toLowerCase();
  if (/offre|promo|promotion|forfait|bonus|recharge|gratuit|r[ée]duction|tarif|abonnement|\bdzd\b|\bda\b/.test(s)) return 'Offre';
  return 'Communiqué';
}

// ── Relances / doublons ─────────────────────────────────────────────────────
// Les opérateurs renvoient souvent le même communiqué 2-3 fois, en le préfixant
// « Relance », « RECTIFICATIF », « à tenir en compte »... On repère ces mots ET
// on compare le sujet « nettoyé » à ceux déjà publiés.
const RELANCE_RX = /\b(relances?|rappels?|rectificatif|correctif|à tenir en compte|a tenir en compte|urgent|2nde? relance|derni[èe]re relance)\b/gi;
function isRelance(subject) { RELANCE_RX.lastIndex = 0; return RELANCE_RX.test(subject || ''); }
function normSubject(subject) {
  RELANCE_RX.lastIndex = 0;
  return (subject || '')
    .toLowerCase()
    .replace(/^\s*(re|rif|fwd|tr)\s*:\s*/gi, '')
    .replace(RELANCE_RX, ' ')
    .replace(/communiqu[ée] de presse\s*:?/gi, ' ')
    .replace(/communiqu[ée]\s*:?/gi, ' ')
    .replace(/[^a-zàâäéèêëïîôöùûüç0-9]+/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}
// Empreinte du CONTENU (début du texte nettoyé) : deux mails au même sujet générique (« Communiqué de presse d'ATM Mobilis »)
// mais au contenu différent sont deux communiqués distincts (bug du 2026-12-01 : le communiqué du jour était écarté comme « relance »).
function bodyFingerprint(text) {
  const t = (text || '').toLowerCase().replace(/[^a-zà-ÿ0-9]+/g, ' ').trim().slice(0, 600);
  return t.length < 40 ? '' : require('crypto').createHash('sha1').update(t).digest('hex').slice(0, 16);
}
function isGenericSubject(nkey) { return nkey.split(' ').filter(Boolean).length <= 4; }
function recentlyPublishedSubject(state, nkey) {
  const iso = state.subjects[nkey];
  if (!iso) return null;
  const ageDays = (Date.now() - new Date(iso).getTime()) / 86400000;
  return ageDays <= RELANCE_KEEP_DAYS ? iso : null;
}

// ── Appels API locaux ───────────────────────────────────────────────────────
async function smartGenerate(text, style) {
  const r = await fetch(`${CFG.apiBase}/api/smart-generate`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, style }),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.error) throw new Error(j.error || `HTTP ${r.status}`);
  return j; // { titre, lead, contenu, tags, categorie, video }
}
async function uploadImage(att) {
  const fd = new FormData();
  fd.append('photo', new Blob([att.content], { type: att.contentType }), att.filename || 'image.jpg');
  const r = await fetch(`${CFG.apiBase}/api/upload-inline-image`, { method: 'POST', body: fd });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.url) throw new Error(j.message || `upload HTTP ${r.status}`);
  return j.url;
}
async function createArticle(fields) {
  const r = await fetch(`${CFG.apiBase}/api/create-article`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(fields),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.success === false) throw new Error(j.message || `HTTP ${r.status}`);
  return j;
}

// File d'attente des vidéos Flow : chaque article publié depuis un mail y est inscrit ; les sessions du circuit « article vidéo »
// (RUNBOOK_FLOW.md, étape 0) génèrent la vidéo Flow puis l'ajoutent à l'article (circuit_flow.py ajouter-video).
const FILE_VIDEOS = 'E:/MonStudioIA/circuit-flow/videos_a_faire.json';
function queueVideo(titre, id) {
  try {
    fs.mkdirSync(path.dirname(FILE_VIDEOS), { recursive: true });
    let q = [];
    try { q = JSON.parse(fs.readFileSync(FILE_VIDEOS, 'utf8')); } catch {}
    if (!q.some(x => x.titre === titre)) q.push({ id: id || '', titre, ajoute: new Date().toISOString() });
    fs.writeFileSync(FILE_VIDEOS, JSON.stringify(q, null, 1));
  } catch (e) { log('  file vidéos KO:', e.message); }
}

// Finition obligatoire (scripts/brouillons/finition.py) : illustration si pas d'image, « À retenir » unique, carte interactive.
function finition(id) {
  try {
    const { execFileSync } = require('child_process');
    const out = execFileSync('python', [path.join(__dirname, '..', 'scripts', 'brouillons', 'finition.py'), id],
      { env: { ...process.env, PYTHONUTF8: '1' }, timeout: 600000, encoding: 'utf8', windowsHide: true });
    log('  finition :', out.trim().split('\n').join(' | '));
  } catch (e) {
    log('  finition KO :', String((e.stdout || '') + (e.message || '')).slice(0, 300).split('\n').join(' | '));
  }
}

// ── Extraction texte des pièces jointes Word / PDF ─────────────────────────
const DOC_TYPES = {
  'application/pdf': 'pdf',
  'application/msword': 'word',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'word',
};
async function extractDocText(attachments) {
  for (const att of (attachments || [])) {
    const mime = (att.contentType || '').split(';')[0].trim().toLowerCase();
    const ext = (att.filename || '').toLowerCase();
    const kind = DOC_TYPES[mime] || (ext.endsWith('.pdf') ? 'pdf' : ext.endsWith('.docx') || ext.endsWith('.doc') ? 'word' : null);
    if (!kind || !att.content || att.content.length < 500) continue;
    try {
      if (kind === 'pdf') {
        const res = await pdfParse(att.content);
        if (res.text && res.text.trim().length > 50) return { text: res.text.trim(), filename: att.filename };
      } else {
        // .docx → mammoth ; .doc ancien → word-extractor
        let txt = '';
        try {
          const res = await mammoth.extractRawText({ buffer: att.content });
          txt = (res.value || '').trim();
        } catch {
          const extractor = new WordExtractor();
          const doc = await extractor.extract(att.content);
          txt = (doc.getBody() || '').trim();
        }
        if (txt.length > 50) return { text: txt, filename: att.filename };
      }
    } catch (e) { log(`  extraction ${kind} (${att.filename}) KO:`, e.message); }
  }
  return null;
}

// ── Utilitaires ─────────────────────────────────────────────────────────────
function htmlToText(html) {
  return (html || '')
    .replace(/<style[\s\S]*?<\/style>/gi, '').replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<br\s*\/?>/gi, '\n').replace(/<\/(p|div|tr|h[1-6]|li)>/gi, '\n')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
}
function senderDomain(addr) {
  const at = (addr || '').toLowerCase().lastIndexOf('@');
  return at === -1 ? '' : addr.toLowerCase().slice(at + 1);
}
function isWatched(domain, addr) {
  if (CFG.senders.includes(addr)) return true;
  return CFG.domains.some(d => domain === d || domain.endsWith('.' + d));
}
const ALLOWED_CATS = ['Algérie', 'Télécoms', 'Mobile', 'Startups', 'IA', 'Fintech', 'Innovation', 'Monde', 'Entreprises', 'Univers Tech', 'Vidéo', 'Infographies'];
function cleanCategorie(c) {
  if (!c) return 'Télécoms';
  for (const part of String(c).split('|').map(s => s.trim())) {
    const hit = ALLOWED_CATS.find(a => a.toLowerCase() === part.toLowerCase());
    if (hit) return hit;
  }
  return 'Télécoms';
}
function nowParts() {
  const d = new Date(); const pad = n => String(n).padStart(2, '0');
  return { date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
           heure: `${pad(d.getHours())}:${pad(d.getMinutes())}` };
}

// PNG de moins de 400×200 px = logo de signature, pas une illustration
function estPetitLogo(att) {
  try {
    const b = att.content;
    if (!b || b.length < 24 || b.readUInt32BE(0) !== 0x89504e47) return false;
    return b.readUInt32BE(16) <= 400 && b.readUInt32BE(20) <= 200;
  } catch { return false; }
}

// ── Traitement d'un mail ────────────────────────────────────────────────────
// force = true : ignore les dédups (utilisé par --test)
async function processMail(parsed, state, force = false) {
  const from = parsed.from?.value?.[0] || {};
  const fromAddr = (from.address || '').toLowerCase();
  const domain = senderDomain(fromAddr);
  if (!isWatched(domain, fromAddr)) return { skipped: 'expéditeur hors liste' };

  const subject = parsed.subject || '(sans objet)';
  const messageId = parsed.messageId || `${fromAddr}|${subject}|${parsed.date}`;
  const nkey = normSubject(subject);
  const relance = isRelance(subject);

  // Texte brut « votre logiciel ne gère pas le HTML » (2026-12-11 : mail Huawei) : le vrai contenu est dans la version HTML
  let bodyText = parsed.text?.trim() || '';
  if (!bodyText || /does not support HTML|ne supporte pas le HTML|view (this )?email in (your )?browser|ne s'affiche pas correctement/i.test(bodyText.slice(0, 400)) || bodyText.length < 400) {
    const depuisHtml = htmlToText(parsed.html);
    if (depuisHtml.length > bodyText.length) bodyText = depuisHtml;
  }
  const fp = bodyFingerprint(bodyText);

  if (!force) {
    if (state.processed[messageId]) return { skipped: 'déjà traité (id)' };
    const prevIso = recentlyPublishedSubject(state, nkey);
    const prevBody = fp && state.bodies && state.bodies[fp];
    // sujet générique (≤ 4 mots) sans mot « relance » : on ne tranche que sur le contenu ; sinon comportement d'origine
    const memeSujetBloque = nkey && prevIso && (relance || !isGenericSubject(nkey));
    if (memeSujetBloque || prevBody) {
      state.processed[messageId] = new Date().toISOString();
      return { skipped: `relance/doublon (déjà publié ${new Date(prevBody || prevIso).toLocaleString('fr-FR')})` };
    }
  }
  const type = classify(subject, bodyText);
  log(`→ ${type}${relance ? ' [RELANCE]' : ''} de ${fromAddr} — « ${subject} »`);

  // Pièces jointes : images + documents (Word/PDF)
  const images = (parsed.attachments || []).filter(a =>
    (a.contentType || '').startsWith('image/') && a.content && a.content.length >= MIN_IMAGE_BYTES);
  log(`  ${images.length} image(s) exploitable(s)`);

  const doc = await extractDocText(parsed.attachments);
  if (doc) log(`  document trouvé : ${doc.filename} (${doc.text.length} car.)`);

  // Texte source : document Word/PDF si présent, sinon corps du mail
  let sourceText = doc ? doc.text : bodyText;
  if (profilExpediteur(domain)) sourceText = nettoyerSource(sourceText);   // newsletters / mailings : liens de suivi, entités HTML, « view in browser »
  const categorie = cleanCategorie(CFG.categorie);

  // Garde-fous éditoriaux (2026-12-11) : jamais d'article tiré d'une publicité ni d'un mail vide.
  const motsSource = (sourceText.match(/\S+/g) || []).length;
  if (/^\s*[\[(]\s*(AD|PUB|ADV|SPAM)\s*[\])]/i.test(subject)) {
    log(`  ✗ ignoré : publicité (« ${subject.slice(0, 60)} »)`);
    state.processed[messageId] = new Date().toISOString();
    return { skipped: 'publicité' };
  }
  if (motsSource < MIN_MOTS_SOURCE) {
    log(`  ✗ ignoré : texte source trop pauvre (${motsSource} mots < ${MIN_MOTS_SOURCE}) — pas d'article squelettique`);
    showToast('📩 Mail trop pauvre — non publié', `${subject.slice(0, 80)}
(${motsSource} mots : à traiter à la main)`);
    state.processed[messageId] = new Date().toISOString();
    return { skipped: 'source trop pauvre' };
  }

  const prof = profilExpediteur(domain);
  if (prof && !force) {
    if (!(NEWS_RX.test(subject) || doc) || (PROMO_RX.test(subject) && !NEWS_RX.test(subject) && !doc)) {   // un document joint (communiqué Word / PDF) vaut signal d'actualité
   // un communiqué / rapport / annonce est exigé : pas d'article tiré d'une newsletter, d'un agenda ou d'une invitation
      log(`  ✗ ignoré : ni communiqué ni annonce (invitation / newsletter / promotion) ${prof.nom} (« ${subject.slice(0, 60)} »)`);
      state.processed[messageId] = new Date().toISOString();
      return { skipped: `invitation ou promotion (${prof.nom})` };
    }
    const hs = horsSujetTIC(subject, sourceText, prof.nom === 'World Economic Forum');
    if (hs) {
      log(`  ✗ ignoré : ${hs}`);
      state.processed[messageId] = new Date().toISOString();
      return { skipped: `hors sujet (${prof.nom})` };
    }
    if (!state.quota || state.quota.jour !== jourCle()) state.quota = { jour: jourCle(), autres: 0 };
    if (state.quota.autres >= MAX_AUTRES_JOUR) {
      log(`  ⏸ plafond quotidien atteint (${MAX_AUTRES_JOUR} articles hors opérateurs) : « ${subject.slice(0, 60)} » repris demain`);
      return { skipped: 'plafond quotidien (repris demain)' };   // volontairement NON marqué traité
    }
  }

  if (DRY_RUN) {
    log('  ── DRY-RUN — article NON publié ──');
    log(`  Source   : ${doc ? doc.filename : 'corps du mail'}`);
    log(`  Contenu  : ${sourceText.slice(0, 400)}${sourceText.length > 400 ? ' …' : ''}`);
    return { dry: true, type, titre: subject };
  }

  // Upload des images → 1ère en illustration, le reste inséré dans le corps
  let existingImage = ''; const extraMd = [];
  for (let i = 0; i < images.length; i++) {
    try {
      const url = await uploadImage(images[i]);
      if (i === 0) existingImage = url.replace(/^\//, '');
      else extraMd.push(`\n\n![${subject}](${url})`);
    } catch (e) { log(`  upload image ${i + 1} KO:`, e.message); }
  }

  // Ooredoo : le seul « image » du mail est souvent le petit logo de signature (181×59 px), flou une fois agrandi. On le remplace par une
  // vignette nette choisie selon le contenu (scripts/brouillons/vignette_ooredoo.py : B services/réseau, D terminaux, E hors télécoms).
  if (/ooredoo/i.test(domain) && existingImage && images[0] && estPetitLogo(images[0])) {
    try {
      const { execFileSync } = require('child_process');
      const rel = execFileSync('python', [path.join(__dirname, '..', 'scripts', 'brouillons', 'vignette_ooredoo.py'), 'choisir', subject, sourceText.slice(0, 900)],
        { env: { ...process.env, PYTHONUTF8: '1' }, encoding: 'utf8', windowsHide: true, timeout: 60000 }).trim();
      if (/^images\/ooredoo-[bde]\.jpg$/.test(rel)) { log(`  vignette Ooredoo : ${rel} (logo de signature remplacé)`); existingImage = rel; }
    } catch (e) { log('  vignette Ooredoo KO :', String(e.message).slice(0, 120)); }
  }

  if (!CFG.autoPublish) {
    showToast(`📩 ${type} — ${domain}`, `${subject}\n(publication auto désactivée : à traiter dans Smart Ingest)`);
    state.processed[messageId] = new Date().toISOString();
    if (nkey) state.subjects[nkey] = new Date().toISOString();
    if (fp) (state.bodies = state.bodies || {})[fp] = new Date().toISOString();
    return { staged: true, type, subject };
  }

  const { date, heure } = nowParts();
  let published = 0;

  // ── 1) Communiqué officiel (texte brut du document) → catégorie Télécoms, type communique_officiel (opérateurs seulement)
  const commContenu = sourceText + (extraMd.length ? `\n${extraMd.join('')}` : '');
  if (!prof) try {
    const commId = String(Date.now() - 1);
    await createArticle({
      id: commId, titre: subject, extrait: sourceText.slice(0, 200), contenu: commContenu,
      categorie: 'Télécoms', tags: '', date, heure,
      source: fromAddr, existingImage,
      video: '', type: 'communique_officiel', position: '',
    });
    finition(commId);
    log(`  ✓ communiqué officiel publié (Opérateurs)`);
    published++;
  } catch (e) { log(`  ✗ communiqué officiel KO:`, e.message); }

  // ── 2) Article APS réécrit → catégorie Mobile, à la Une
  try {
    const g = await smartGenerate(`${subject}\n\n${sourceText}`, CFG.style);
    const artTitre   = g.titre || subject;
    const artExtrait = g.lead || sourceText.slice(0, 180);
    if (!g.contenu || (g.contenu.match(/\S+/g) || []).length < 150) throw new Error('rédaction IA insuffisante (moins de 150 mots) : article non publié');
    let artContenu = g.contenu;
    if (extraMd.length) artContenu += `\n${extraMd.join('')}`;
    const artTags = Array.isArray(g.tags) ? g.tags.join(', ') : (g.tags || '');
    const artId = String(Date.now());
    const catOk = ALLOWED_CATS.find(a => a.toLowerCase() === String(g.categorie || '').split('|')[0].trim().toLowerCase());
    const catFinale = prof ? (catOk || prof.categorie) : categorie;
    const created = await createArticle({
      id: artId, titre: artTitre, extrait: artExtrait, contenu: artContenu,
      categorie: catFinale, tags: artTags, date, heure,
      source: fromAddr, existingImage,
      video: '', type: '', position: FORCE_UNE ? '1' : '',
    });
    queueVideo(artTitre, artId);
    finition(artId);
    if (prof) { state.quota = state.quota && state.quota.jour === jourCle() ? state.quota : { jour: jourCle(), autres: 0 }; state.quota.autres++; }
    log(`  ✓ article APS publié à la Une : « ${artTitre} »`);
    published++;
  } catch (e) { log(`  ✗ article APS KO:`, e.message); }

  state.processed[messageId] = new Date().toISOString();
  if (nkey) state.subjects[nkey] = new Date().toISOString();
  if (fp) (state.bodies = state.bodies || {})[fp] = new Date().toISOString();
  showToast(`🚀 Publié — ${type}`, `${subject}\n(${domain}, ${published} article(s))`);
  return { published: published > 0, type, titre: subject };
}

// ── Boucle principale ───────────────────────────────────────────────────────
async function main() {
  if (!CFG.user || !CFG.pass) {
    log('⚠ YAHOO_IMAP_USER / YAHOO_IMAP_PASS absents du .env — rien à faire.');
    process.exit(2);
  }
  const since = new Date(Date.now() - CFG.sinceHours * 3600000);
  log(`Mode : ${TEST_MODE ? 'TEST (1 mail, même lu)' : 'normal'}${DRY_RUN ? ' + DRY-RUN' : ''} — fenêtre : depuis ${since.toLocaleString('fr-FR')}`);

  const state = loadState();
  const client = new ImapFlow({
    host: CFG.host, port: CFG.port, secure: true,
    auth: { user: CFG.user, pass: CFG.pass }, logger: false,
  });
  client.on('error', e => log('IMAP (event) error:', e.message)); // évite le crash sur ECONNRESET

  let published = 0, staged = 0, skipped = 0;
  await client.connect();
  const lock = await client.getMailboxLock('INBOX');
  try {
    let uids;
    if (TEST_MODE) {
      // Test : on cherche par expéditeur (toutes dates, mails lus inclus) pour
      // toujours disposer d'un exemple, même si le dernier communiqué est ancien.
      const sets = [];
      for (const d of CFG.domains) {
        try { sets.push(await client.search({ from: d }, { uid: true })); } catch {}
      }
      for (const s of CFG.senders) {
        try { sets.push(await client.search({ from: s }, { uid: true })); } catch {}
      }
      uids = [...new Set(sets.flat())].sort((a, b) => b - a);
      log(`${uids.length} mail(s) opérateur trouvés (mode test, toutes dates).`);
    } else {
      // Normal : uniquement les NON LUS reçus dans la fenêtre de 72 h.
      uids = (await client.search({ seen: false, since }, { uid: true })).sort((a, b) => b - a);
      log(`${uids.length} mail(s) non lu(s) dans la fenêtre de ${CFG.sinceHours} h.`);
    }

    for (const uid of uids) {
      let parsed;
      try {
        const msg = await client.fetchOne(uid, { source: true }, { uid: true });
        if (!msg || !msg.source) continue;
        parsed = await simpleParser(msg.source);
      } catch (e) { log('  ✗ lecture mail:', e.message); break; } // connexion coupée → on arrête proprement

      try {
        const r = await processMail(parsed, state, TEST_MODE);
        if (r.published) {
          published++;
          if (CFG.markSeen) await client.messageFlagsAdd(uid, ['\\Seen'], { uid: true });
          await sleep(2000); // on ménage Yahoo entre deux publications
        } else if (r.staged) staged++;
        else if (r.dry) { /* rien */ }
        else if (r.skipped) { skipped++; log(`  · ignoré (${r.skipped})`); }
      } catch (e) { log('  ✗ traitement:', e.message); }

      saveState(state);

      // En mode TEST, on s'arrête au premier mail opérateur réellement traité.
      const wasOperator = isWatched(senderDomain((parsed.from?.value?.[0]?.address || '')), (parsed.from?.value?.[0]?.address || '').toLowerCase());
      if (TEST_MODE && wasOperator) { log('Mode test : arrêt après 1 mail opérateur.'); break; }
    }
  } finally {
    lock.release();
    await client.logout().catch(() => {});
  }
  log(`Terminé. ${published} publié(s), ${staged} en attente, ${skipped} ignoré(s).`);
}

main().catch(e => {
  if (e && (e.authenticationFailed || e.serverResponseCode === 'AUTHENTICATIONFAILED')) {
    // Yahoo refuse le mot de passe d'application : rien ne sera publié tant qu'il n'est pas renouvelé (constaté du 28/10 au 20/11/2026).
    log('ERREUR FATALE : Yahoo refuse le mot de passe (« Invalid credentials »). Générer un NOUVEAU mot de passe d\'application Yahoo '
      + '(Compte Yahoo > Sécurité > Mots de passe d\'application), le coller dans YAHOO_IMAP_PASS du fichier .env, puis relancer.');
    // une alerte Windows par jour au plus, pour ne pas rester sans le savoir pendant des semaines
    try {
      const flag = path.join(__dirname, '.alerte-auth.txt');
      const jour = new Date().toISOString().slice(0, 10);
      let dernier = ''; try { dernier = fs.readFileSync(flag, 'utf8').trim(); } catch {}
      if (dernier !== jour) {
        fs.writeFileSync(flag, jour);
        showToast('Veille mails : mot de passe Yahoo refusé', 'Les communiqués ne sont plus publiés. Renouvelez le mot de passe d\'application Yahoo dans .env.');
      }
    } catch {}
  } else {
    log('ERREUR FATALE:', e.message);
  }
  process.exit(1);
});
