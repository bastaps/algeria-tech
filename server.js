try { require('dotenv').config(); } catch (e) {}
const express = require('express');
const { checkJoradp, backfillJoradp, loadData: loadJoradpData, setLLM: setJoradpLLM } = require('./joradp');
const { checkArpce,  backfillArpce,  loadData: loadArpceData  } = require('./arpce');
const { subscribe, unsubscribe, getSubscribers, sendAlerts, sendTestEmail } = require('./email_alert');
const multer = require('multer');
const fs = require('fs').promises;
const fsSync = require('fs');
const path = require('path');
const { Octokit } = require("@octokit/rest");
const cors = require('cors');
const https = require('https');
const http = require('http');
const RssParser = require('rss-parser');
const compression = require('compression');

// ── Générateur d'infographies ─────────────────────────────────────────────────
const pdfParse = require('pdf-parse');
const mammoth  = require('mammoth');
const WordExtractor = require('word-extractor');
const AdmZip   = require('adm-zip');
const { generateReport } = require('./generator/html-template');

const { blocGlossaire, corrigerSortie, corrigerArticle } = require('./glossaire-dz.js');   // glossaire officiel AR→FR + filet de correction (2026-12-14)
const app = express();
const PORT = process.env.PORT || 3000;

// ── COMPRESSION gzip/deflate — crucial pour les connexions lentes (2G/3G) ──
// Réduit de 70–85 % le poids des réponses texte (HTML, CSS, JS, JSON).
// Doit être le TOUT premier middleware pour couvrir statiques + API.
app.use(compression({ level: 6, threshold: 1024 }));

// ── CONFIGURATION IA — chaîne à 5 fournisseurs ──────────────────────────────────
// Clés lues UNIQUEMENT depuis l'environnement (.env en local, variables d'env en prod).
// Ne jamais les remettre en dur ici : ce fichier est dans un dépôt public.
const MISTRAL_API_KEY    = process.env.MISTRAL_API_KEY    || "";
const GEMINI_API_KEY     = process.env.GEMINI_API_KEY     || "";
const OPENROUTER_API_KEY = process.env.OPENROUTER_API_KEY || "";
const OPENAI_CHAT_KEY    = process.env.OPENAI_API_KEY     || "";
const DEEPSEEK_API_KEY   = process.env.DEEPSEEK_API_KEY   || "";
if (!MISTRAL_API_KEY && !GEMINI_API_KEY && !OPENROUTER_API_KEY && !OPENAI_CHAT_KEY && !DEEPSEEK_API_KEY)
    console.warn("[config] ⚠️ Aucune clé IA définie — les fonctions IA (débat, synthèse, Smart Ingest…) échoueront.");

// ── Helper bas niveau : appel Mistral natif ─────────────────────────────────────
// Corrige les "getaddrinfo ENOTFOUND api.mistral.ai" intermittents (DNS du host
// qui flanche) et les requêtes qui pendent : timeout par tentative + retry sur
// erreurs réseau transitoires (DNS, reset, timeout). Renvoie le corps brut (string).
const MISTRAL_TRANSIENT = new Set(['ENOTFOUND', 'EAI_AGAIN', 'ECONNRESET', 'ETIMEDOUT', 'ECONNREFUSED', 'EPIPE']);
function callMistralRaw(payload, { timeout = 25000, retries = 2, retryDelay = 700 } = {}) {
    const body = typeof payload === 'string' ? payload : JSON.stringify(payload);
    const attempt = (left) => new Promise((resolve, reject) => {
        const req = https.request({
            hostname: 'api.mistral.ai',
            path: '/v1/chat/completions',
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${MISTRAL_API_KEY}`,
                'Content-Length': Buffer.byteLength(body)
            }
        }, apiRes => {
            let data = '';
            apiRes.on('data', chunk => data += chunk);
            apiRes.on('end', () => resolve(data));
        });
        req.setTimeout(timeout, () => req.destroy(Object.assign(new Error(`Timeout Mistral (${timeout / 1000}s)`), { code: 'ETIMEDOUT' })));
        req.on('error', reject);
        req.write(body);
        req.end();
    }).catch(err => {
        if (left > 0 && MISTRAL_TRANSIENT.has(err.code)) {
            console.warn(`[mistral] ${err.code} — nouvelle tentative (${left} restante·s)`);
            return new Promise(r => setTimeout(r, retryDelay)).then(() => attempt(left - 1));
        }
        throw err;
    });
    return attempt(retries);
}

// ── Repli Gemini : convertit les messages OpenAI-style (system/user/assistant) ──
// vers le format contents/system_instruction attendu par generateContent.
const GEMINI_MODELS_CHAIN = ['gemini-3.5-flash', 'gemini-flash-latest', 'gemini-3.5-flash-lite'];
function messagesToGemini(messages) {
    let systemText = '';
    const contents = [];
    for (const m of (messages || [])) {
        if (m.role === 'system') { systemText += (systemText ? '\n' : '') + m.content; continue; }
        contents.push({ role: m.role === 'assistant' ? 'model' : 'user', parts: [{ text: String(m.content || '') }] });
    }
    return { systemText, contents };
}
function callGeminiRaw(messages, { jsonMode, temperature, maxTokens, model }) {
    const { systemText, contents } = messagesToGemini(messages);
    // Les max_tokens des appelants sont calibrés pour Mistral ; Gemini formate son JSON
    // en indenté (donc plus verbeux) — on élargit largement la marge pour éviter une
    // coupure en plein milieu du JSON (vu en pratique avec les petits budgets ~400).
    const geminiMaxTokens = Math.min(Math.max((maxTokens || 800) * 3, 800), 8192);
    const generationConfig = { temperature: temperature ?? 0.5, maxOutputTokens: geminiMaxTokens };
    if (jsonMode) generationConfig.responseMimeType = 'application/json';
    const body = { contents, generationConfig };
    if (systemText) body.system_instruction = { parts: [{ text: systemText }] };
    const payload = JSON.stringify(body);
    return new Promise((resolve, reject) => {
        const req = https.request(`https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${GEMINI_API_KEY}`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }
        }, apiRes => {
            let data = '';
            apiRes.on('data', c => data += c);
            apiRes.on('end', () => {
                if (apiRes.statusCode !== 200) return reject(new Error(`Gemini(${model}) ${apiRes.statusCode}: ${data.slice(0, 200)}`));
                try {
                    const j = JSON.parse(data);
                    const parts = (j.candidates && j.candidates[0] && j.candidates[0].content && j.candidates[0].content.parts) || [];
                    const text = parts.map(p => p.text || '').join('');
                    if (!text) return reject(new Error(`Gemini(${model}) réponse vide`));
                    resolve(text);
                } catch (e) { reject(new Error(`Gemini(${model}) JSON invalide: ${e.message}`)); }
            });
        });
        req.setTimeout(30000, () => { req.destroy(); reject(new Error(`Gemini(${model}) Timeout`)); });
        req.on('error', reject);
        req.write(payload);
        req.end();
    });
}
async function callGeminiChain(messages, opts) {
    let lastErr;
    for (const model of GEMINI_MODELS_CHAIN) {
        try { return await callGeminiRaw(messages, { ...opts, model }); }
        catch (e) { lastErr = e; }
    }
    throw lastErr;
}

// ── Repli fournisseurs compatibles API OpenAI : OpenRouter, OpenAI, DeepSeek ────
function callOpenAICompatRaw(messages, { baseUrl, apiKey, model, jsonMode, temperature, maxTokens, extraHeaders }) {
    const url = new URL(baseUrl);
    const body = { model, messages, temperature: temperature ?? 0.5 };
    if (maxTokens) body.max_tokens = maxTokens;
    if (jsonMode) body.response_format = { type: 'json_object' };
    const payload = JSON.stringify(body);
    return new Promise((resolve, reject) => {
        const req = https.request({
            hostname: url.hostname, path: url.pathname, method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${apiKey}`, ...(extraHeaders || {}) }
        }, apiRes => {
            let data = '';
            apiRes.on('data', c => data += c);
            apiRes.on('end', () => {
                if (apiRes.statusCode !== 200) return reject(new Error(`${model} ${apiRes.statusCode}: ${data.slice(0, 200)}`));
                try {
                    const j = JSON.parse(data);
                    const text = j.choices && j.choices[0] && j.choices[0].message && j.choices[0].message.content;
                    if (!text) return reject(new Error(`${model} réponse vide`));
                    resolve(text);
                } catch (e) { reject(new Error(`${model} JSON invalide: ${e.message}`)); }
            });
        });
        req.setTimeout(30000, () => { req.destroy(); reject(new Error(`${model} Timeout`)); });
        req.on('error', reject);
        req.write(payload);
        req.end();
    });
}

// Quand le contenu doit être du JSON pur mais que le fournisseur ne l'a pas garanti
// (OpenRouter), tente d'en extraire le premier bloc { ... } exploitable.
function extractJsonMaybe(text, jsonMode) {
    if (!jsonMode) return text;
    try { JSON.parse(text); return text; } catch (e) {}
    const m = /\{[\s\S]*\}/.exec(text);
    if (m) { try { JSON.parse(m[0]); return m[0]; } catch (e) {} }
    return text;
}

// JSON renvoyé par un modèle : tolère les retours à la ligne / tabulations bruts à l'intérieur des chaînes et les clôtures ```json.
function parseJsonTolerant(text) {
    try { return JSON.parse(text); } catch (e) {}
    let t = String(text || '').replace(/^\uFEFF/, '').replace(/```(?:json)?/gi, '').trim();
    const m = /\{[\s\S]*\}/.exec(t);
    if (m) t = m[0];
    let out = '', dansChaine = false, echappe = false;
    for (const ch of t) {
        if (dansChaine) {
            if (echappe) { out += ch; echappe = false; }
            else if (ch === '\\') { out += ch; echappe = true; }
            else if (ch === '"') { out += ch; dansChaine = false; }
            else if (ch === '\n') out += '\\n';
            else if (ch === '\r') out += '\\r';
            else if (ch === '\t') out += '\\t';
            else if (ch < ' ') out += ' ';
            else out += ch;
        } else { if (ch === '"') dansChaine = true; out += ch; }
    }
    return JSON.parse(out);
}

// ── Orchestrateur : Mistral → Gemini → OpenRouter → OpenAI → DeepSeek ───────────
// Contrat inchangé pour tous les appelants existants (débat, synthèse, traduction,
// comparateur, transcription, Smart Ingest) : reçoit le même payload JSON qu'avant
// (model/messages/response_format/temperature/max_tokens à la Mistral) et renvoie
// une chaîne JSON qui parse en {choices:[{message:{content}}]} — quel que soit le
// fournisseur qui a effectivement répondu. Dès qu'un fournisseur échoue (quota,
// 429, réseau), le suivant prend le relais automatiquement, sans jamais lever.
async function callMistral(payload, { timeout = 25000, retries = 2, retryDelay = 700 } = {}) {
    const req = JSON.parse(payload);
    const { messages, response_format, temperature, max_tokens } = req;
    const jsonMode = !!(response_format && response_format.type === 'json_object');

    if (GEMINI_API_KEY) {
        try {
            const text = await callGeminiChain(messages, { jsonMode, temperature, maxTokens: max_tokens });
            return JSON.stringify({ choices: [{ message: { content: extractJsonMaybe(text, jsonMode) } }] });
        } catch (e) { console.warn(`[ai-chain] Gemini indisponible (${e.message.slice(0, 150)}) — moteur suivant.`); }
    }
    // Groq (gratuit) : Gemini sature souvent (503/429) ; User-Agent obligatoire, modèle de raisonnement -> marge de jetons
    if (process.env.GROQ_API_KEY) {
        try {
            const text = await callOpenAICompatRaw(messages, {
                baseUrl: 'https://api.groq.com/openai/v1/chat/completions', apiKey: process.env.GROQ_API_KEY,
                model: 'openai/gpt-oss-120b', jsonMode: false, temperature, maxTokens: (max_tokens || 3000) + 800,
                extraHeaders: { 'User-Agent': 'Mozilla/5.0 (compatible; AlgeriaTech/1.0)' }
            });
            return JSON.stringify({ choices: [{ message: { content: extractJsonMaybe(text, jsonMode) } }] });
        } catch (e) { console.warn(`[ai-chain] Groq indisponible (${e.message.slice(0, 150)}) — moteur suivant.`); }
    }
    if (OPENROUTER_API_KEY) {
        for (const modeleOR of ['nvidia/nemotron-3-ultra-550b-a55b:free', 'google/gemma-4-31b-it:free']) {
            try {
                const text = await callOpenAICompatRaw(messages, {
                    baseUrl: 'https://openrouter.ai/api/v1/chat/completions', apiKey: OPENROUTER_API_KEY,
                    model: modeleOR, jsonMode: false, temperature, maxTokens: max_tokens,
                    extraHeaders: { 'HTTP-Referer': 'https://algeria-tech.pages.dev', 'X-Title': 'Algeria Tech' }
                });
                return JSON.stringify({ choices: [{ message: { content: extractJsonMaybe(text, jsonMode) } }] });
            } catch (e) { console.warn(`[ai-chain] OpenRouter ${modeleOR} indisponible (${e.message.slice(0, 150)}) — suivant.`); }
        }
    }
    if (OPENAI_CHAT_KEY) {
        try {
            const text = await callOpenAICompatRaw(messages, {
                baseUrl: 'https://api.openai.com/v1/chat/completions', apiKey: OPENAI_CHAT_KEY,
                model: 'gpt-4o-mini', jsonMode, temperature, maxTokens: max_tokens
            });
            return JSON.stringify({ choices: [{ message: { content: text } }] });
        } catch (e) { console.warn(`[ai-chain] OpenAI indisponible (${e.message.slice(0, 150)}) — moteur suivant.`); }
    }
    if (DEEPSEEK_API_KEY) {
        try {
            const text = await callOpenAICompatRaw(messages, {
                baseUrl: 'https://api.deepseek.com/chat/completions', apiKey: DEEPSEEK_API_KEY,
                model: 'deepseek-chat', jsonMode, temperature, maxTokens: max_tokens
            });
            return JSON.stringify({ choices: [{ message: { content: text } }] });
        } catch (e) { console.warn(`[ai-chain] DeepSeek indisponible (${e.message.slice(0, 150)}) — moteur suivant.`); }
    }
    // Mistral en dernier : son workspace reste rate-limité en continu (429 systématique),
    // autant ne pas perdre de temps dessus avant d'avoir essayé les autres.
    if (MISTRAL_API_KEY) {
        try {
            const raw = await callMistralRaw(payload, { timeout, retries, retryDelay });
            const parsed = JSON.parse(raw);
            if (!(parsed.error || parsed.object === 'error' || !parsed.choices)) return raw;
            console.warn(`[ai-chain] Mistral indisponible (${(parsed.error && parsed.error.message) || parsed.message}).`);
        } catch (e) {
            console.warn(`[ai-chain] Mistral erreur réseau (${e.message}).`);
        }
    }
    return JSON.stringify({ object: 'error', message: 'Tous les moteurs IA sont indisponibles (Gemini/OpenRouter/OpenAI/DeepSeek/Mistral).' });
}

app.use(cors({
    origin: [
        'https://algeriatechnews.com',
        'https://www.algeriatechnews.com',
        'https://algeria-tech.pages.dev',
        'https://algeria-tech.pages.dz',
        'http://localhost:3000',
        'http://127.0.0.1:3000',
        'http://localhost:5173',
        'http://127.0.0.1:5173',
        // article-interactif (Flask, e:\algeria-tech\article-interactif) — permet à sa
        // page de récupérer un lien /article/:id de smart-ingest en fetch() direct.
        'http://localhost:5000',
        'http://127.0.0.1:5000',
        // Studio Conversion (OUTILS/convertisseur) — serveur statique dédié sur un
        // autre port pour les headers COOP/COEP requis par ffmpeg.wasm ; son import
        // par URL appelle l'API du serveur principal en cross-origin.
        'http://localhost:8080',
        'http://127.0.0.1:8080'
    ],
    credentials: true
}));

const isCloud = !!process.env.GITHUB_TOKEN;
const octokit = process.env.GITHUB_TOKEN ? new Octokit({ auth: process.env.GITHUB_TOKEN }) : null;
const OWNER = "bastaps";
const REPO = "algeria-tech";

// ── VERROU ÉCRITURE EN PRODUCTION ───────────────────────────────────────────
// Le site déployé (Render/Cloudflare) est en LECTURE SEULE. Toute création,
// modification ou suppression se fait UNIQUEMENT en localhost, via les outils
// dédiés, puis publication par `git push`. En cloud, seuls les GET et une petite
// liste de POST publics sont autorisés ; TOUTE autre mutation renvoie 403 — y
// compris via la console F12 ou un appel direct à l'API. La protection est côté
// serveur, donc elle ne peut pas être contournée depuis le navigateur.
const PUBLIC_CLOUD_POST = new Set(['/api/debat', '/api/synthese', '/api/subscribe']);
if (isCloud) {
    app.use((req, res, next) => {
        if (req.method === 'GET' || req.method === 'HEAD' || req.method === 'OPTIONS') return next();
        if (PUBLIC_CLOUD_POST.has(req.path)) return next();
        return res.status(403).json({ error: "Modification désactivée sur le site déployé. Les articles se gèrent uniquement en local." });
    });
    console.log('[secu] 🔒 Mode cloud : écritures verrouillées (lecture seule + POST publics debat/synthese/subscribe).');
}

const storage = isCloud ? multer.memoryStorage() : multer.diskStorage({
    destination: (req, file, cb) => {
        const dir = file.mimetype === 'application/pdf' ? 'documents/' : 'images/';
        if (!fsSync.existsSync(dir)) fsSync.mkdirSync(dir, { recursive: true });
        cb(null, dir);
    },
    filename: (req, file, cb) => cb(null, Date.now() + path.extname(file.originalname))
});

const upload = multer({ storage }).fields([{ name: 'image', maxCount: 1 }, { name: 'pdf', maxCount: 1 }]);

// Les cartes interactives (interactifs/<id>.html) pèsent ~200 Ko :
// la limite par défaut de 100 Ko les rejetait en 413.
app.use(express.json({ limit: '12mb' }));

// === [AUTO-MEDIA] Route pour lister dynamiquement les fichiers dans infographies/media ===
app.get('/api/infographies/media', (req, res) => {
    const mediaDir = path.join(__dirname, 'infographies', 'media');
    try {
        if (!fsSync.existsSync(mediaDir)) return res.json([]);
        const files = fsSync.readdirSync(mediaDir);
        const allowedExts = ['.pdf', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg', '.pptx', '.ppt', '.txt', '.md', '.html', '.htm'];
        
        const mediaList = files
            .filter(f => !f.startsWith('.') && allowedExts.includes(path.extname(f).toLowerCase()))
            .map(f => {
                const ext = path.extname(f).toLowerCase();
                const stat = fsSync.statSync(path.join(mediaDir, f));
                let type = 'file';
                if (['.pdf'].includes(ext)) type = 'pdf';
                else if (['.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg'].includes(ext)) type = 'image';
                else if (['.pptx', '.ppt'].includes(ext)) type = 'presentation';
                else if (['.txt', '.md'].includes(ext)) type = 'text';
                else if (['.html', '.htm'].includes(ext)) type = 'interactive';
                
                const baseName = path.basename(f, ext);
                const thumbnail = files.find(file => {
                    const fileExt = path.extname(file).toLowerCase();
                    const fileBase = path.basename(file, fileExt);
                    return (fileExt === '.jpg' || fileExt === '.jpeg' || fileExt === '.png') && fileBase === baseName;
                });
                
                return { 
                    name: f, 
                    url: `/infographies/media/${encodeURIComponent(f)}`, 
                    type, 
                    ext, 
                    size: stat.size, 
                    modified: stat.mtime,
                    thumbnail: thumbnail ? `/infographies/media/${encodeURIComponent(thumbnail)}` : null
                };
            })
            .sort((a, b) => b.modified - a.modified);
        res.json(mediaList);
    } catch (e) { res.status(500).json({ error: e.message }); }
});
// === FIN [AUTO-MEDIA] ===

// === [INTERACTIFS] Route pour lister les dossiers interactifs dans infographies/ ===
app.get('/api/infographies/interactifs', (req, res) => {
    const infographicsDir = path.join(__dirname, 'infographies');
    try {
        if (!fsSync.existsSync(infographicsDir)) return res.json([]);
        const items = fsSync.readdirSync(infographicsDir);
        const interactifs = [];
        
        for (const item of items) {
            const itemPath = path.join(infographicsDir, item);
            const stat = fsSync.statSync(itemPath);
            
            if (stat.isDirectory() && item !== 'media' && !item.startsWith('.')) {
                const indexPath = path.join(itemPath, 'index.html');
                const hasIndex = fsSync.existsSync(indexPath);
                
                if (hasIndex) {
                    const indexStat = fsSync.statSync(indexPath);
                    const title = item
                        .replace(/-/g, ' ')
                        .replace(/\b\w/g, l => l.toUpperCase());
                    
                    const folderFiles = fsSync.readdirSync(itemPath);
                    const thumbnailFile = folderFiles.find(f => {
                        const ext = path.extname(f).toLowerCase();
                        return f.toLowerCase().includes('thumbnail') && (ext === '.jpg' || ext === '.jpeg' || ext === '.png' || ext === '.svg' || ext === '.webp');
                    });

                    interactifs.push({
                        name: item,
                        title: title,
                        url: `/infographies/${item}/`,
                        type: 'interactive-folder',
                        modified: indexStat.mtime,
                        thumbnail: thumbnailFile ? `/infographies/${item}/${thumbnailFile}` : null
                    });
                }
            }
        }

        res.json(interactifs.sort((a, b) => b.modified - a.modified));
    } catch (e) { res.status(500).json({ error: e.message }); }
});
// === FIN [INTERACTIFS] ===

// === [STATIC-GENERATOR] Générer des fichiers JSON statiques pour Cloudflare Pages ===
app.get('/api/generate-static-files', (req, res) => {
    const mediaDir = path.join(__dirname, 'infographies', 'media');
    const infographicsDir = path.join(__dirname, 'infographies');
    
    try {
        // Générer media-list.json
        if (fsSync.existsSync(mediaDir)) {
            const files = fsSync.readdirSync(mediaDir);
            const allowedExts = ['.pdf', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg', '.pptx', '.ppt', '.txt', '.md', '.html', '.htm'];
            
            const mediaList = files
                .filter(f => !f.startsWith('.') && allowedExts.includes(path.extname(f).toLowerCase()))
                .map(f => {
                    const ext = path.extname(f).toLowerCase();
                    const stat = fsSync.statSync(path.join(mediaDir, f));
                    let type = 'file';
                    if (['.pdf'].includes(ext)) type = 'pdf';
                    else if (['.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg'].includes(ext)) type = 'image';
                    else if (['.pptx', '.ppt'].includes(ext)) type = 'presentation';
                    else if (['.txt', '.md'].includes(ext)) type = 'text';
                    else if (['.html', '.htm'].includes(ext)) type = 'interactive';
                    
                    const baseName = path.basename(f, ext);
                    const thumbnail = files.find(file => {
                        const fileExt = path.extname(file).toLowerCase();
                        const fileBase = path.basename(file, fileExt);
                        return (fileExt === '.jpg' || fileExt === '.jpeg' || fileExt === '.png') && fileBase === baseName;
                    });
                    
                    return { 
                        name: f, 
                        url: `/infographies/media/${encodeURIComponent(f)}`, 
                        type, 
                        ext, 
                        size: stat.size, 
                        modified: stat.mtime,
                        thumbnail: thumbnail ? `/infographies/media/${encodeURIComponent(thumbnail)}` : null
                    };
                })
                .sort((a, b) => b.modified - a.modified);
            
            fsSync.writeFileSync(
                path.join(__dirname, 'infographies', 'media-list.json'),
                JSON.stringify(mediaList, null, 2)
            );
            console.log('✅ media-list.json généré avec', mediaList.length, 'fichiers');
        }
        
        // Générer interactifs-list.json
        if (fsSync.existsSync(infographicsDir)) {
            const items = fsSync.readdirSync(infographicsDir);
            const interactifs = [];
            
            for (const item of items) {
                const itemPath = path.join(infographicsDir, item);
                const stat = fsSync.statSync(itemPath);
                
                if (stat.isDirectory() && item !== 'media' && !item.startsWith('.')) {
                    const indexPath = path.join(itemPath, 'index.html');
                    const hasIndex = fsSync.existsSync(indexPath);
                    
                    if (hasIndex) {
                        const indexStat = fsSync.statSync(indexPath);
                        const title = item
                            .replace(/-/g, ' ')
                            .replace(/\b\w/g, l => l.toUpperCase());
                        
                        const folderFiles = fsSync.readdirSync(itemPath);
                        const thumbnailFile = folderFiles.find(f => {
                            const ext = path.extname(f).toLowerCase();
                            return f.toLowerCase().includes('thumbnail') && (ext === '.jpg' || ext === '.jpeg' || ext === '.png' || ext === '.svg' || ext === '.webp');
                        });
                        
                        interactifs.push({
                            name: item,
                            title: title,
                            url: `/infographies/${item}/`,
                            type: 'interactive-folder',
                            modified: indexStat.mtime,
                            thumbnail: thumbnailFile ? `/infographies/${item}/${thumbnailFile}` : null
                        });
                    }
                }
            }
            
            fsSync.writeFileSync(
                path.join(__dirname, 'infographies', 'interactifs-list.json'),
                JSON.stringify(interactifs.sort((a, b) => b.modified - a.modified), null, 2)
            );
            console.log('✅ interactifs-list.json généré avec', interactifs.length, 'présentations');
        }
        
        res.json({ success: true, message: 'Fichiers statiques générés avec succès' });
    } catch (e) {
        console.error('Erreur génération statique:', e);
        res.status(500).json({ error: e.message });
    }
});
// === FIN [STATIC-GENERATOR] ===

// === ROUTE OPÉRATEURS MOBILES ===
app.get('/operateurs', (req, res) => res.sendFile(path.join(__dirname, 'operateurs.html')));
app.get('/entreprises', (req, res) => res.sendFile(path.join(__dirname, 'entreprises.html')));

// === ROUTE BAROMÈTRE MENSUEL ===
app.get('/barometre', (req, res) => res.sendFile(path.join(__dirname, 'barometre.html')));
app.get('/barometre/', (req, res) => res.sendFile(path.join(__dirname, 'barometre.html')));

// === ROUTE ACTUALITÉS TIC ===
app.get('/actualites-tic', (req, res) => res.sendFile(path.join(__dirname, 'actualites-tic.html')));
app.get('/actualites-tic/', (req, res) => res.sendFile(path.join(__dirname, 'actualites-tic.html')));

// === ROUTE AUTO-ENTREPRENEUR TECH ===
app.get('/ae-tech', (req, res) => res.sendFile(path.join(__dirname, 'ae-tech.html')));
app.get('/ae-tech/', (req, res) => res.sendFile(path.join(__dirname, 'ae-tech.html')));

// === ROUTE STUDIO (plateforme d'outils premium 3D) ===
app.get('/studio', (req, res) => res.sendFile(path.join(__dirname, 'studio.html')));
app.get('/studio.html', (req, res) => res.sendFile(path.join(__dirname, 'studio.html')));
app.get('/plateforme', (req, res) => res.sendFile(path.join(__dirname, 'studio.html')));

// === ROUTE SMART INGEST ===
// L'ancien Smart Ingest n'est plus utilisé : tout passe par Smart Ingest PRO (« À retenir » unique, en bas d'article).
const versPro = (req, res) => res.redirect(302, '/smart-ingest-pro.html' + (req.url.includes('?') ? req.url.slice(req.url.indexOf('?')) : ''));
app.get('/smart-ingest', versPro);
app.get('/smart-ingest.html', versPro);
app.get('/video-downloader', (req, res) => res.sendFile(path.join(__dirname, 'video-downloader.html')));
app.get('/video-transcription', (req, res) => res.sendFile(path.join(__dirname, 'video-transcription.html')));
app.get('/multimedia-studio', (req, res) => res.sendFile(path.join(__dirname, 'algeria-tech-multimedia-studio.html')));

// === ROUTE JO INTERACTIF (lecteur JO + passerelle JORADP) ===
// Intégré au hub port 3000 : les fichiers statiques (index.html, app.js, styles.css…)
// sont déjà servis via le express.static(__dirname) plus bas, /jo-interactif/ résout
// donc automatiquement vers jo-interactif/index.html. Seules ses 2 routes API — propres
// à cet outil (E:\algeria-tech\jo-interactif\server.py, ex-serveur Python séparé port 8765)
// et sans rapport avec les /api/joradp et /api/veille du site principal (veille TIC),
// d'où le préfixe /jo-interactif/api/… pour éviter toute collision — doivent être portées ici.
app.get('/jo-interactif/api/veille', (req, res) => res.json(loadJoradpData()));

const JORADP_PDF_URL = {
    fr: (year, number) => `https://www.joradp.dz/FTP/JO-FRANCAIS/${year}/F${year}${String(number).padStart(3, '0')}.pdf`,
    ar: (year, number) => `https://www.joradp.dz/FTP/JO-ARABE/${year}/A${year}${String(number).padStart(3, '0')}.pdf`,
};
app.get('/jo-interactif/api/pdf', (req, res) => {
    const year   = parseInt(req.query.year, 10);
    const number = parseInt(req.query.number, 10);
    const lang   = String(req.query.lang || 'fr').toLowerCase();
    if (!JORADP_PDF_URL[lang]) return res.status(400).type('text/plain').send('Langue inconnue : utilisez fr ou ar.');
    if (!Number.isInteger(year) || year < 1962 || year > 2100 || !Number.isInteger(number) || number < 1 || number > 999)
        return res.status(400).type('text/plain').send('Année ou numéro hors limites.');

    const target = new URL(JORADP_PDF_URL[lang](year, number));
    // JORADP répartit son trafic sur plusieurs serveurs ; l'un d'eux ne supporte que
    // l'ancienne renégociation TLS, qu'OpenSSL refuse par défaut sans cette option.
    const upstream = https.request({
        hostname: target.hostname,
        path: target.pathname,
        headers: { 'User-Agent': 'JO-Interactif-local/1.1 (+http://localhost:3000)' },
        secureOptions: require('constants').SSL_OP_LEGACY_SERVER_CONNECT,
    }, apiRes => {
        const chunks = [];
        apiRes.on('data', c => chunks.push(c));
        apiRes.on('end', () => {
            const buffer = Buffer.concat(chunks);
            if (apiRes.statusCode !== 200) {
                const edition = lang === 'ar' ? 'arabe' : 'française';
                return res.status(apiRes.statusCode === 404 ? 404 : 502).type('text/plain').send(
                    apiRes.statusCode === 404
                        ? `L'édition ${edition} du JO n° ${number} de ${year} n'est pas disponible sur JORADP.`
                        : `JORADP a répondu avec l'erreur ${apiRes.statusCode}.`
                );
            }
            if (buffer.slice(0, 4).toString('latin1') !== '%PDF') {
                return res.status(502).type('text/plain').send("JORADP n'a pas retourné un document PDF exploitable.");
            }
            res.set({
                'Content-Type': 'application/pdf',
                'Content-Disposition': `inline; filename="joradp_${lang}_n${String(number).padStart(3, '0')}_${year}.pdf"`,
                'Cache-Control': 'no-store',
            });
            res.send(buffer);
        });
    });
    upstream.setTimeout(45000, () => upstream.destroy(new Error('timeout')));
    upstream.on('error', () => res.status(502).type('text/plain').send('JORADP est momentanément inaccessible. Vérifiez votre connexion.'));
    upstream.end();
});

// === ROUTE ARTICLES (SPA — hard refresh support) ===
app.get('/article/:id', (req, res) => res.sendFile(path.join(__dirname, 'index.html')));

// ── VERSION LÉGÈRE (chargement allégé pour connexions lentes) ──────────────
// Page HTML autonome rendue côté serveur : pas de JS, pas de Font Awesome,
// pas de webfonts, images en lazy-load, vidéo remplacée par une vignette
// cliquable. Cible : réseaux 2G/3G, mode économie de données.

function escapeHtml(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// Rendu Markdown minimal → HTML (couvre le style des dépêches générées :
// titres ##, listes -, gras/italique, liens, règles ---).
// Retire les blocs visuels `.at-data` d'un markdown d'article.
// Ces blocs (chiffres cles, graphiques, jauges, frises, infographies...) sont
// fabriques par Smart Ingest PRO pour le rendu .html interactif. La version
// legere est du texte : ils n'y produiraient qu'une bouillie de balises.
// `garderTableaux` conserve le <table> interieur quand il y en a un.
function retirerVisuelsData(md, garderTableaux) {
    let src = String(md || '');
    if (src.indexOf('at-data') === -1) return src;

    let out = '', i = 0;
    const ouvre = /<div[^>]*class="[^"]*\bat-data\b[^"]*"[^>]*>/i;
    for (;;) {
        const reste = src.slice(i);
        const m = reste.match(ouvre);
        if (!m) { out += reste; break; }

        out += reste.slice(0, m.index);
        // On avance balise par balise pour retrouver le </div> qui ferme
        // CE bloc : une expression reguliere ne sait pas compter les niveaux.
        let j = i + m.index + m[0].length, profondeur = 1;
        const balise = /<\s*(\/?)div\b[^>]*>/gi;
        balise.lastIndex = j;
        let b;
        while ((b = balise.exec(src)) !== null) {
            profondeur += b[1] ? -1 : 1;
            if (profondeur === 0) break;
        }
        const fin = b ? balise.lastIndex : src.length;
        const bloc = src.slice(i + m.index, fin);

        if (garderTableaux) {
            const t = bloc.match(/<table[\s\S]*?<\/table>/i);
            if (t) out += t[0];
        }
        i = fin;
    }
    return out;
}

function renderLiteMarkdown(md) {
    // Retire les blocs HTML lourds (embeds vidéo/iframe) — remplacés en amont
    // Les visuels `.at-data` sont retires en bloc AVANT le nettoyage generique :
    // celui-ci ne supprime que les balises <div>, ce qui laissait leur contenu
    // (styles en ligne, chiffres isoles) s'echouer en clair dans la page.
    let src = retirerVisuelsData(md, false)
        // Les declarations @keyframes des blocs visuels s'affichaient en clair :
        // une feuille de style n'a rien a faire dans une version texte.
        .replace(/<style[\s\S]*?<\/style>/gi, '')
        .replace(/<div class="video-embed"[\s\S]*?<\/div>\s*<\/div>/gi, '')
        .replace(/<iframe[\s\S]*?<\/iframe>/gi, '')
        .replace(/<div[^>]*>|<\/div>/gi, '');

    const inline = (t) => escapeHtml(t)
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/(^|[^*])\*(?!\s)(.+?)\*/g, '$1<em>$2</em>')
        .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" rel="noopener" target="_blank">$1</a>')
        .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" rel="noopener" target="_blank">$2</a>');

    const lines = src.split('\n');
    let html = '', listOpen = false;
    const closeList = () => { if (listOpen) { html += '</ul>'; listOpen = false; } };

    for (let raw of lines) {
        const line = raw.trim();
        if (!line) { closeList(); continue; }
        if (/^---+$/.test(line)) { closeList(); html += '<hr>'; continue; }
        let m;
        if ((m = line.match(/^(#{2,4})\s+(.*)$/))) {
            closeList();
            const lvl = m[1].length; // ## -> h2, ### -> h3...
            html += `<h${lvl}>${inline(m[2])}</h${lvl}>`;
        } else if ((m = line.match(/^[-*]\s+(.*)$/))) {
            if (!listOpen) { html += '<ul>'; listOpen = true; }
            html += `<li>${inline(m[1])}</li>`;
        } else {
            closeList();
            html += `<p>${inline(line)}</p>`;
        }
    }
    closeList();
    return html;
}

function ytId(url) {
    return (String(url || '').match(/(?:youtu\.be\/|youtube\.com\/(?:embed\/|v\/|watch\?v=|watch\?.+&v=|shorts\/))([^&?]{11})/) || [])[1] || null;
}

async function readArticleById(id) {
    const text = await fs.readFile(path.join(__dirname, 'articles', `${id}.md`), 'utf-8');
    const parts = text.split('---');
    if (parts.length < 3) throw new Error('Format invalide');
    const fm = parts[1];
    const content = parts.slice(2).join('---').trim();
    const get = (k) => { const m = fm.match(new RegExp(`${k}:\\s*(.*)`)); return m ? m[1].trim().replace(/^["']|["']$/g, '') : ''; };
    const tagsMatch = fm.match(/tags:\s*\[(.*)\]/);
    const tags = tagsMatch ? tagsMatch[1].split(',').map(t => t.trim().replace(/^["']|["']$/g, '')).filter(Boolean) : [];
    return { id, titre: get('titre'), date: get('date'), heure: get('heure'), categorie: get('categorie'), image: get('image'), video: get('video'), pdf: get('pdf'), extrait: get('extrait'), tags, rawContent: content };
}

app.get('/article/:id/lite', async (req, res) => {
    try {
        const a = await readArticleById(req.params.id);
        const readingTime = Math.max(1, Math.ceil((a.rawContent || '').split(/\s+/).length / 200));
        const canonical = `/article/${a.id}`;

        // Média d'en-tête léger : vignette vidéo cliquable OU image lazy
        let media = '';
        const vId = ytId(a.video);
        if (vId) {
            media = `<a class="lite-video" href="https://www.youtube.com/watch?v=${vId}" rel="noopener" target="_blank" aria-label="Voir la vidéo sur YouTube">`
                + `<img loading="lazy" width="480" height="360" src="https://img.youtube.com/vi/${vId}/hqdefault.jpg" alt="${escapeHtml(a.titre)}">`
                + `<span class="lite-play">► Voir la vidéo</span></a>`;
        } else if (a.image && a.image.trim()) {
            media = `<img class="lite-hero" loading="lazy" src="${escapeHtml(a.image)}" alt="${escapeHtml(a.titre)}">`;
        }

        const body = renderLiteMarkdown(a.rawContent);
        const pdf = a.pdf ? `<p><a href="${escapeHtml(a.pdf)}" rel="noopener" target="_blank">📄 Télécharger le PDF d'accompagnement</a></p>` : '';
        const tags = a.tags.length ? `<p class="lite-tags">${a.tags.map(t => `<span>#${escapeHtml(t)}</span>`).join(' ')}</p>` : '';

        const htmlPage = `<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="${escapeHtml(a.extrait)}">
<meta name="robots" content="index,follow">
<link rel="canonical" href="${canonical}">
<title>${escapeHtml(a.titre)} — Algeria Tech (version légère)</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
line-height:1.7;color:#1a1a1a;background:#fff;font-size:17px}
.wrap{max-width:680px;margin:0 auto;padding:16px}
header.site{border-bottom:2px solid #0a7d3e;padding:10px 16px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
header.site a{color:#0a7d3e;text-decoration:none;font-weight:700}
.full-link{font-size:14px;color:#555;font-weight:600}
h1{font-size:1.6rem;line-height:1.3;margin:.4em 0}
h2{font-size:1.25rem;margin:1.4em 0 .4em;color:#0a5c2e}
h3{font-size:1.1rem;margin:1.2em 0 .3em}
.meta{color:#666;font-size:.85rem;margin:.5em 0 1em;border-bottom:1px solid #eee;padding-bottom:.8em}
.meta .cat{background:#0a7d3e;color:#fff;padding:2px 8px;border-radius:4px;font-weight:600;margin-right:8px}
img{max-width:100%;height:auto;border-radius:8px}
.lite-hero{display:block;margin:0 0 1em}
.lite-video{display:block;position:relative;margin:0 0 1em;text-decoration:none}
.lite-video img{width:100%;display:block}
.lite-play{position:absolute;bottom:10px;left:10px;background:rgba(0,0,0,.75);color:#fff;padding:6px 12px;border-radius:6px;font-weight:600;font-size:.9rem}
p{margin:0 0 1em}
ul{margin:0 0 1em;padding-left:1.3em}
li{margin:.3em 0}
hr{border:0;border-top:1px solid #ddd;margin:1.5em 0}
a{color:#0a5c2e}
.lite-tags{margin-top:1.5em;font-size:.85rem}
.lite-tags span{color:#666;margin-right:6px}
footer{border-top:1px solid #eee;margin-top:2em;padding-top:1em;font-size:.85rem;color:#777;text-align:center}
</style>
</head>
<body>
<header class="site">
<a href="/">🇩🇿 Algeria Tech</a>
<a class="full-link" href="${canonical}">Version complète ↗</a>
</header>
<main class="wrap">
<h1>${escapeHtml(a.titre)}</h1>
<div class="meta"><span class="cat">${escapeHtml(a.categorie)}</span> ${escapeHtml(a.date)} · ${escapeHtml(a.heure)} · ⏱ ${readingTime} min</div>
${media}
<div class="content">${body}${pdf}</div>
${tags}
<footer>
Version allégée pour connexions lentes · <a href="${canonical}">Ouvrir la version complète</a><br>
© Algeria Tech
</footer>
</main>
</body>
</html>`;

        res.set('Cache-Control', 'public, max-age=600');
        res.type('html').send(htmlPage);
    } catch (e) {
        res.status(404).type('html').send('<!DOCTYPE html><meta charset="utf-8"><p>Article introuvable. <a href="/">Retour à l\'accueil</a></p>');
    }
});

// === WIKI TIC — Routes ===
app.get('/wiki', (req, res) => res.sendFile(path.join(__dirname, 'wiki.html')));
app.get('/wiki/', (req, res) => res.sendFile(path.join(__dirname, 'wiki.html')));
app.get('/wiki/:slug', (req, res) => res.sendFile(path.join(__dirname, 'wiki.html')));

// === WIKI TIC — API /api/wiki (liste tous les termes) ===
const WIKI_CATS = [
    { id: 'cat1', dir: 'cat1-infrastructures' },
    { id: 'cat2', dir: 'cat2-operateurs' },
    { id: 'cat3', dir: 'cat3-internet-web' },
    { id: 'cat4', dir: 'cat4-data-cybersecurite' },
    { id: 'cat5', dir: 'cat5-innovation' },
    { id: 'cat6', dir: 'cat6-complementaire' },
];

function parseWikiFm(content) {
    const match = content.match(/^---\n([\s\S]*?)\n---/);
    if (!match) return {};
    const fm = match[1];
    const get = (k) => { const m = fm.match(new RegExp(`${k}:\\s*"?([^"\\n]+)"?`)); return m ? m[1].trim() : ''; };
    const tagsM = fm.match(/tags:\s*\[([^\]]+)\]/);
    const tags = tagsM ? tagsM[1].split(',').map(t => t.trim().replace(/^["']|["']$/g, '')) : [];
    return { titre: get('titre'), slug: get('slug'), meta: get('meta_description'), tags };
}

function parseWikiBody(content) {
    const body = content.replace(/^---[\s\S]*?---\n/, '');
    const defM  = body.match(/## Définition\n([\s\S]*?)(?=\n##|$)/);
    const ctxM  = body.match(/## Contexte Algérien\n([\s\S]*?)(?=\n##|$)/);
    const tagsM = body.match(/## Mots-clés SEO\n([\s\S]*?)(?=\n##|$)/);
    const tags  = tagsM ? tagsM[1].trim().split('\n').map(l => l.replace(/^-\s*/, '').trim()).filter(Boolean) : [];
    return {
        definition: defM ? defM[1].trim() : '',
        contexte:   ctxM ? ctxM[1].trim() : '',
        tags,
    };
}

app.get('/api/wiki', (req, res) => {
    try {
        const terms = [];
        for (const cat of WIKI_CATS) {
            const dir = path.join(__dirname, 'wiki', cat.dir);
            if (!fsSync.existsSync(dir)) continue;
            const files = fsSync.readdirSync(dir).filter(f => f.endsWith('.md') && !f.startsWith('INDEX'));
            for (const file of files) {
                try {
                    const content = fsSync.readFileSync(path.join(dir, file), 'utf-8');
                    const fm = parseWikiFm(content);
                    if (!fm.slug || !fm.titre) continue;
                    terms.push({ cat: cat.id, slug: fm.slug, titre: fm.titre, meta: fm.meta, tags: fm.tags });
                } catch (e) { /* skip bad files */ }
            }
        }
        terms.sort((a, b) => a.titre.localeCompare(b.titre, 'fr'));
        res.json(terms);
    } catch (e) { res.status(500).json({ error: e.message }); }
});

// === WIKI TIC — API /api/wiki/:slug (détail d'un terme) ===
app.get('/api/wiki/:slug', (req, res) => {
    const slug = req.params.slug.replace(/[^a-z0-9\-]/gi, '');
    for (const cat of WIKI_CATS) {
        const dir = path.join(__dirname, 'wiki', cat.dir);
        if (!fsSync.existsSync(dir)) continue;
        const files = fsSync.readdirSync(dir).filter(f => f.endsWith('.md'));
        for (const file of files) {
            const filePath = path.join(dir, file);
            try {
                const content = fsSync.readFileSync(filePath, 'utf-8');
                const fm = parseWikiFm(content);
                if (fm.slug === slug) {
                    const body = parseWikiBody(content);
                    return res.json({ ...fm, ...body, cat: cat.id });
                }
            } catch (e) { /* skip */ }
        }
    }
    res.status(404).json({ error: 'Terme non trouvé' });
});
// === FIN WIKI TIC ===

// === MANIFESTES VIDÉO (Flash Info + L'info en 30 s) ===
// data/flash-latest.json et data/express-latest.json sont mis à jour par GitHub Actions ; le dépôt LOCAL a
// du retard, et les widgets masquent tout flash de plus de 7 jours (30 s : 3 jours) → en localhost ils
// disparaissaient. Hors production, on sert donc la version de production (cache 60 s), avec repli sur le
// fichier local si le site est injoignable. En production (pages.dev) ce code n'existe pas : Cloudflare sert
// directement les fichiers.
const MANIFESTES_PROD = ['/data/flash-latest.json', '/data/express-latest.json'];
const manifesteCache = {};
app.get(MANIFESTES_PROD, async (req, res, next) => {
    if (!/^(localhost|127\.|192\.168\.|10\.|\[::1\])/.test(req.hostname || '')) return next();
    try {
        const c = manifesteCache[req.path];
        if (c && Date.now() - c.t < 60000) return res.set('Cache-Control', 'no-store').type('json').send(c.body);
        const r = await fetch('https://algeria-tech.pages.dev' + req.path, {
            headers: { 'User-Agent': 'Mozilla/5.0 (Algeria Tech Hub)' }, signal: AbortSignal.timeout(6000)
        });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const body = await r.text();
        if (!Array.isArray(JSON.parse(body))) throw new Error('format inattendu');
        manifesteCache[req.path] = { t: Date.now(), body };
        res.set('Cache-Control', 'no-store').type('json').send(body);
    } catch (e) {
        next(); // repli : fichier local (express.static ci-dessous)
    }
});
// === FIN MANIFESTES VIDÉO ===

// === SERVIR LES FICHIERS STATIQUES ===
app.use(express.static(__dirname, {
    setHeaders: (res, filepath) => {
        if (filepath.toLowerCase().endsWith('.pdf')) {
            res.setHeader('Content-Type', 'application/pdf');
            res.setHeader('Content-Disposition', 'inline');
        }
        // Service Worker : jamais mis en cache (le navigateur doit toujours vérifier la version)
        if (filepath.toLowerCase().endsWith('sw.js')) {
            res.setHeader('Cache-Control', 'no-cache, no-store, must-revalidate');
        }
        // Assets statiques : 24h en prod, no-cache en dev (revalidation ETag → toujours frais en local)
        if (filepath.match(/\.(css|js)$/) && !filepath.endsWith('sw.js')) {
            res.setHeader('Cache-Control', process.env.NODE_ENV === 'production'
                ? 'public, max-age=86400, stale-while-revalidate=604800'
                : 'no-cache');
        }
        // Images : cache 7 jours
        if (filepath.match(/\.(png|jpg|jpeg|webp|gif|svg|ico)$/)) {
            res.setHeader('Cache-Control', 'public, max-age=604800');
        }
    }
}));

// --- ROUTES ARTICLES ---
app.get('/api/articles', async (req, res) => {
    try {
        if (isCloud && octokit) {
            const { data } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: 'articles' });
            res.json(data.filter(f => f.name.endsWith('.md')).map(f => f.name));
        } else {
            const files = await fs.readdir('articles');
            res.json(files.filter(f => f.endsWith('.md')));
        }
    } catch (e) { res.status(500).json({ error: e.message }); }
});

app.get('/api/article-content/:file', async (req, res) => {
    try {
        const fileName = req.params.file;
        if (isCloud && octokit) {
            const { data } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: `articles/${fileName}` });
            res.send(Buffer.from(data.content, 'base64').toString('utf-8'));
        } else {
            res.send(await fs.readFile(path.join('articles', fileName), 'utf-8'));
        }
    } catch (e) { res.status(404).send("Article non trouvé"); }
});

async function generateArticlesList(base = '.') {
    try {
        const files = await fs.readdir(path.join(base, 'articles'));
        const mdFiles = files.filter(f => f.endsWith('.md')).sort((a, b) => parseInt(b) - parseInt(a));
        await fs.writeFile(path.join(base, 'articles', 'list.json'), JSON.stringify(mdFiles, null, 2));
        return mdFiles;
    } catch (e) { console.error("Erreur liste:", e); }
}

async function regenerateArticlesJson(base = '.') {
    try {
        const files = await fs.readdir(path.join(base, 'articles'));
        const articles = [];
        for (const file of files.filter(f => f.endsWith('.md'))) {
            try {
                const text = await fs.readFile(path.join(base, 'articles', file), 'utf-8');
                const parts = text.split('---');
                if (parts.length < 3) continue;
                const fm = parts[1];
                const content = parts.slice(2).join('---').trim();
                const get = (k) => { const m = fm.match(new RegExp(`${k}:[ \\t]*(.*)`)); return m ? m[1].trim().replace(/^["']|["']$/g, '') : ''; };
                const tagsMatch = fm.match(/tags:\s*\[(.*)\]/);
                const tags = tagsMatch ? tagsMatch[1].split(',').map(t => t.trim().replace(/^["']|["']$/g, '')) : [];
                const titre = get('titre');
                if (!titre) continue;
                articles.push({ id: file.replace('.md', ''), titre, date: get('date'), heure: get('heure'), categorie: get('categorie'), image: get('image'), video: get('video'), pdf: get('pdf'), extrait: get('extrait'), rawContent: content, tags, type: get('type'), position: get('position'), interactif: get('interactif'), aretenir: get('aretenir'), mediaPriority: get('mediaPriority') || 'video' });
            } catch (e) { console.warn(`Skipping ${file}:`, e.message); }
        }
        articles.sort((a, b) => new Date(`${b.date}T${b.heure || '00:00'}`) - new Date(`${a.date}T${a.heure || '00:00'}`));

        // ── Épinglage manuel en Une : un article marqué position "1" ou "2"
        // passe devant le tri chronologique normal. Un seul article peut tenir
        // chaque position (voir clearPositionConflicts, appelé à la publication).
        // Les nouveautés priment : une Une épinglée depuis plus de 48 h, ou classée « Univers Tech », ne tient plus la position (2026-12-14)
        const _pinOk = a => !['Jeux', 'Univers Tech'].includes(String(a.categorie || '').split('|')[0].trim()) && (Date.now() - Date.parse(String(a.date) + 'T' + String(a.heure || '00:00').slice(0, 5) + ':00+01:00')) <= 48 * 3600e3;
        const pinned1 = articles.find(a => a.position === '1' && _pinOk(a));
        const pinned2 = articles.find(a => a.position === '2' && a !== pinned1 && _pinOk(a));
        const rest = articles.filter(a => a !== pinned1 && a !== pinned2);
        const ordered = [pinned1, pinned2, ...rest].filter(Boolean);

        await fs.writeFile(path.join(base, 'articles.json'), JSON.stringify(ordered));
        // Version légère (sans rawContent) pour la page d'accueil
        const articlesLight = ordered.map(({ rawContent, ...rest }) => rest);
        await fs.writeFile(path.join(base, 'articles-list.json'), JSON.stringify(articlesLight));
    } catch (e) { console.error("Erreur régénération articles.json:", e); }
}

// ── FETCH URL — helpers ───────────────────────────────────
function fetchWebPage(url, redirectsLeft = 4) {
    return new Promise((resolve, reject) => {
        const isHttps = url.startsWith('https');
        const client = isHttps ? https : http;
        const options = {
            headers: {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
                'Accept-Language': 'fr-FR,fr;q=0.9,en;q=0.8',
                'Accept-Encoding': 'identity',
                'Sec-Ch-Ua': '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
                'Sec-Ch-Ua-Mobile': '?0',
                'Sec-Ch-Ua-Platform': '"Windows"',
                'Sec-Fetch-Dest': 'document',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Site': 'none',
                'Sec-Fetch-User': '?1',
                'Upgrade-Insecure-Requests': '1',
            },
            ...(isHttps ? { agent: new https.Agent({ rejectUnauthorized: false }) } : {}),
        };
        const req = client.get(url, options, (response) => {
            if ([301, 302, 303, 307, 308].includes(response.statusCode)) {
                if (!redirectsLeft) return reject(new Error('Trop de redirections'));
                const loc = response.headers.location;
                response.destroy();
                const next = loc.startsWith('http') ? loc : new URL(loc, url).href;
                return fetchWebPage(next, redirectsLeft - 1).then(resolve).catch(reject);
            }
            if (response.statusCode !== 200) {
                response.destroy();
                return reject(new Error(`HTTP ${response.statusCode}`));
            }
            const chunks = [];
            response.on('data', c => chunks.push(c));
            response.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
            response.on('error', reject);
        });
        req.setTimeout(15000, () => { req.destroy(); reject(new Error('Timeout (15s)')); });
        req.on('error', reject);
    });
}

// Les pages d'article d'Algeria Tech portent leur texte pré-rendu dans <noscript><article>…</article></noscript> (la page elle-même est
// la coque du site). On le « déplie » avant extraction, sinon le texte serait retiré avec les autres <noscript>.
function depliePrerendu(html) {
    return String(html).replace(/<noscript>\s*(<article\b[\s\S]*?<\/article>)\s*<\/noscript>/gi, '$1');
}

function extractMainText(html) {
    let clean = depliePrerendu(html)
        .replace(/<!--[\s\S]*?-->/g, ' ')
        .replace(/<script[\s\S]*?<\/script>/gi, ' ')
        .replace(/<style[\s\S]*?<\/style>/gi, ' ')
        .replace(/<noscript[\s\S]*?<\/noscript>/gi, ' ')
        .replace(/<nav[\s\S]*?<\/nav>/gi, ' ')
        .replace(/<header[\s\S]*?<\/header>/gi, ' ')
        .replace(/<footer[\s\S]*?<\/footer>/gi, ' ')
        .replace(/<aside[\s\S]*?<\/aside>/gi, ' ')
        .replace(/<figure[\s\S]*?<\/figure>/gi, ' ')
        .replace(/<form[\s\S]*?<\/form>/gi, ' ')
        .replace(/<button[\s\S]*?<\/button>/gi, ' ');

    const zone =
        (clean.match(/<article[\s\S]*?<\/article>/i) || [])[0] ||
        (clean.match(/<main[\s\S]*?<\/main>/i) || [])[0] ||
        (clean.match(/<body[\s\S]*?<\/body>/i) || [])[0] ||
        clean;

    return zone
        .replace(/&amp;/gi, '&').replace(/&lt;/gi, '<').replace(/&gt;/gi, '>')
        .replace(/&nbsp;/gi, ' ').replace(/&eacute;/gi, 'é').replace(/&agrave;/gi, 'à')
        .replace(/&egrave;/gi, 'è').replace(/&ecirc;/gi, 'ê').replace(/&ccedil;/gi, 'ç')
        .replace(/&ugrave;/gi, 'ù').replace(/&ocirc;/gi, 'ô').replace(/&quot;/gi, '"')
        .replace(/&#(\d+);/g, (_, n) => String.fromCharCode(+n))
        .replace(/&[a-z]{2,8};/gi, ' ')
        .replace(/<[^>]+>/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
}

// ── FETCH URL — Extraction web vers texte ─────────────────
// Fallback : proxy lecteur Jina (rend la page comme un navigateur, contourne
// beaucoup d'anti-bots). Renvoie déjà du texte/markdown propre.
async function fetchViaReader(url) {
    const r = await fetch('https://r.jina.ai/' + url, {
        headers: {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
            'X-Return-Format': 'text',
        },
        signal: AbortSignal.timeout(40000),
    });
    if (!r.ok) throw new Error(`Reader HTTP ${r.status}`);
    let txt = await r.text();
    // Entête ajoutée par Jina : "Title: ...\nURL Source: ...\nMarkdown Content:"
    const title = (txt.match(/^Title:\s*(.+)$/m) || [])[1] || '';
    txt = txt.replace(/^Title:.*$/m, '').replace(/^URL Source:.*$/m, '')
             .replace(/^Markdown Content:\s*/m, '').trim();
    return { text: txt, title: title.trim() };
}

// Fallback ultime : rendu navigateur complet via Playwright (observatoire/).
// Lance Chromium headless, exécute le JS de la page, puis extrait le texte.
// Plus lourd (~quelques secondes) — réservé aux pages que les méthodes
// directe et proxy n'ont pas su lire.
function fetchViaBrowser(url) {
    return new Promise((resolve, reject) => {
        const { spawn } = require('child_process');
        const script = path.join(__dirname, 'observatoire', 'render_url.py');
        const child = spawn('python', [script, url], {
            cwd: path.join(__dirname, 'observatoire'),
            env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
        });
        let out = '', err = '';
        const killer = setTimeout(() => child.kill(), 60000);
        child.stdout.on('data', d => out += d);
        child.stderr.on('data', d => err += d);
        child.on('error', e => { clearTimeout(killer); reject(e); });
        child.on('close', code => {
            clearTimeout(killer);
            if (code !== 0) return reject(new Error(err.trim() || `python code ${code}`));
            try {
                const j = JSON.parse(out);
                resolve({ text: j.text || '', title: j.title || '' });
            } catch (e) {
                reject(new Error('Sortie Playwright illisible'));
            }
        });
    });
}

app.post('/api/fetch-url', express.json(), async (req, res) => {
    const { url } = req.body || {};
    if (!url || !url.startsWith('http')) return res.status(400).json({ error: 'URL invalide' });

    const MIN_LEN = 300; // en dessous : extraction probablement bloquée/vide
    let directErr = null;

    // 1) Tentative directe (rapide, gratuite)
    try {
        const html = await fetchWebPage(url);
        const rawTitle = (html.match(/<title[^>]*>([^<]{1,200})<\/title>/i) || [])[1] || '';
        const title = rawTitle.replace(/\s+/g, ' ').trim();
        const ogImage = (html.match(/<meta\s+(?:property|name)=["']og:image["']\s+content=["']([^"']+)["']/i) || html.match(/content=["']([^"']+)["']\s+(?:property|name)=["']og:image["']/i) || [])[1] || '';
        const ogVideo = (html.match(/<meta\s+(?:property|name)=["']og:video(?::url)?["']\s+content=["']([^"']+)["']/i) || html.match(/content=["']([^"']+)["']\s+(?:property|name)=["']og:video(?::url)?["']/i) || [])[1] || '';
        const text = extractMainText(html);

        // Certains sites (Next.js App Router avec streaming RSC, ex. aps.dz) ne rendent
        // que le premier paragraphe dans le HTML statique — le reste du corps est injecté
        // via des chunks JSON dans des <script>self.__next_f.push(...)</script>, que
        // extractMainText() ne peut pas lire (les <script> sont retirés). Dans ce cas,
        // le texte extrait paraît "suffisant" (> MIN_LEN) mais n'est en réalité que le
        // lead : on force le passage au fallback (rendu complet) plutôt que de le renvoyer.
        const isStreamedRSC = /self\.__next_f\.push/.test(html);

        if (text.length >= MIN_LEN && !isStreamedRSC) {
            return res.json({ text: text.substring(0, 8000), title, url, image: ogImage || undefined, video: ogVideo || undefined });
        }
        directErr = new Error(isStreamedRSC
            ? 'Page avec contenu streamé côté client (Next.js RSC) — rendu complet requis'
            : 'Contenu trop court (page probablement rendue en JavaScript)');
    } catch (e) {
        directErr = e;
    }

    // 2) Fallback proxy lecteur (sites protégés / rendus côté client)
    try {
        const { text, title } = await fetchViaReader(url);
        if (text.length >= MIN_LEN) {
            return res.json({ text: text.substring(0, 8000), title, url });
        }
    } catch (e) {
        // on passe au rendu navigateur ci-dessous
    }

    // 3) Fallback navigateur complet (Playwright) — plus lourd
    try {
        const { text, title } = await fetchViaBrowser(url);
        if (text.length >= MIN_LEN) {
            return res.json({ text: text.substring(0, 8000), title, url });
        }
    } catch (e) {
        console.error('[fetch-url] Playwright fallback échoué:', e.message);
    }

    // 4) Échec de toutes les méthodes → message explicite
    const is403 = /403/.test(directErr && directErr.message || '');
    res.status(502).json({
        error: is403
            ? "Ce site bloque l'extraction automatique (anti-bot ou paywall). Ouvrez l'article et copiez-collez le texte directement dans la zone ci-dessous."
            : "Impossible d'extraire le contenu de cette page (" + (directErr ? directErr.message : 'inconnu') + "). Copiez-collez le texte manuellement."
    });
});

// ── TRANSCRIPTION PDF ─────────────────────────────────────
app.post('/api/transcribe-pdf', upload, async (req, res) => {
    try {
        if (!req.files || !req.files.pdf) {
            return res.status(400).json({ error: 'Aucun fichier PDF fourni' });
        }

        const file = req.files.pdf[0];
        const dataBuffer = file.buffer || await fs.readFile(file.path);
        const data = await pdfParse(dataBuffer);
        res.json({ text: data.text.trim() });
    } catch (error) {
        console.error('Erreur PDF:', error);
        res.status(500).json({ error: 'Échec de l\'extraction du texte du PDF' });
    }
});

// ── EXTRACTION COMMUNIQUÉ — upload JPG/PNG/PDF/TXT/Word → texte brut ──
const commUpload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 15 * 1024 * 1024 } }).single('file');

app.post('/api/extract-communique', (req, res) => {
    commUpload(req, res, async (err) => {
        if (err) return res.status(400).json({ error: 'Upload : ' + err.message });
        if (!req.file) return res.status(400).json({ error: 'Aucun fichier reçu' });

        try {
            const ext = path.extname(req.file.originalname).toLowerCase();
            let rawText;

            if (['.jpg', '.jpeg', '.png'].includes(ext)) {
                rawText = await ocrImageMistral(req.file.buffer, req.file.mimetype || 'image/jpeg');
            } else {
                rawText = await extractText(req.file.buffer, req.file.originalname);
            }

            rawText = (rawText || '').trim();
            if (!rawText) {
                return res.status(422).json({ error: "Aucun texte détecté dans ce fichier." });
            }

            res.json({ rawText });
        } catch (e) {
            console.error('[extract-communique]', e.message);
            res.status(500).json({ error: e.message || "Échec de l'extraction du fichier" });
        }
    });
});

// ── STRUCTURATION COMMUNIQUÉ — texte brut (déjà en français, traduit ou non) → JSON structuré ──
app.post('/api/structure-communique', express.json({ limit: '2mb' }), async (req, res) => {
    const rawText = (req.body && req.body.rawText || '').trim();
    if (!rawText) return res.status(400).json({ error: 'Texte requis' });

    try {
        const structured = await structureCommuniqueIA(rawText);
        res.json(structured);
    } catch (e) {
        console.error('[structure-communique]', e.message);
        res.status(500).json({ error: e.message || "Échec de l'analyse du texte" });
    }
});

// OCR d'une image via le modèle vision de Mistral (Pixtral)
function ocrImageMistral(buffer, mimetype) {
    return new Promise((resolve, reject) => {
        const b64 = buffer.toString('base64');
        const payload = JSON.stringify({
            model: 'pixtral-12b-2409',
            messages: [{
                role: 'user',
                content: [
                    { type: 'text', text: "Transcris fidèlement tout le texte visible sur cette image (il s'agit d'un communiqué de presse). Réponds uniquement avec le texte brut transcrit, sans commentaire ni mise en forme." },
                    { type: 'image_url', image_url: `data:${mimetype};base64,${b64}` }
                ]
            }],
            temperature: 0.1,
            max_tokens: 3000
        });

        const options = {
            hostname: 'api.mistral.ai',
            path: '/v1/chat/completions',
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${MISTRAL_API_KEY}`,
                'Content-Length': Buffer.byteLength(payload)
            }
        };

        const request = https.request(options, (apiRes) => {
            let data = '';
            apiRes.on('data', c => data += c);
            apiRes.on('end', () => {
                try {
                    const result = JSON.parse(data);
                    if (result.error) return reject(new Error(result.error.message));
                    resolve(result.choices[0].message.content);
                } catch (e) { reject(e); }
            });
        });
        request.on('error', reject);
        request.write(payload);
        request.end();
    });
}

// Description d'une image via le modèle vision de Mistral (Pixtral) — sert de
// repli local à /api/outpaint (action "decrire"), qui en production tourne sur
// Cloudflare Pages Functions (Workers AI / LLaVA, indisponible ici en local).
function decrireImageMistral(dataUrl) {
    return new Promise((resolve, reject) => {
        const m = /^data:([^;]+);base64,(.+)$/s.exec(String(dataUrl || ''));
        if (!m) return reject(new Error('image invalide'));
        const payload = JSON.stringify({
            model: 'pixtral-12b-2409',
            messages: [{
                role: 'user',
                content: [
                    {
                        type: 'text',
                        text: "Describe ONLY the background environment of this image in one short " +
                              "English sentence: the setting, the architecture or landscape, the colors " +
                              "and the lighting. Do not describe people, text, logos or the main subject."
                    },
                    { type: 'image_url', image_url: dataUrl }
                ]
            }],
            temperature: 0.2,
            max_tokens: 96
        });

        const options = {
            hostname: 'api.mistral.ai',
            path: '/v1/chat/completions',
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${MISTRAL_API_KEY}`,
                'Content-Length': Buffer.byteLength(payload)
            }
        };

        const request = https.request(options, (apiRes) => {
            let data = '';
            apiRes.on('data', c => data += c);
            apiRes.on('end', () => {
                try {
                    const result = JSON.parse(data);
                    if (result.error) return reject(new Error(result.error.message));
                    resolve((result.choices[0].message.content || '').trim());
                } catch (e) { reject(e); }
            });
        });
        request.on('error', reject);
        request.write(payload);
        request.end();
    });
}

// Station d'Image (studio-image-v6) : en local, seule l'action "decrire" est
// honorée (via Mistral Pixtral) ; le vrai outpainting reste réservé à la
// version déployée (Workers AI). On répond en JSON dans tous les cas pour
// éviter le piège « Unexpected token < » (404 HTML) côté client.
app.post('/api/outpaint', express.json({ limit: '15mb' }), async (req, res) => {
    const { action, image } = req.body || {};
    if (action === 'decrire') {
        if (!image) return res.status(400).json({ error: 'image requise' });
        if (!MISTRAL_API_KEY) return res.status(503).json({ error: 'Description non configurée (MISTRAL_API_KEY absente)' });
        try {
            const texte = await decrireImageMistral(image);
            if (!texte) return res.status(502).json({ error: 'Description vide' });
            return res.json({ description: texte.slice(0, 300), moteur: 'pixtral' });
        } catch (e) {
            return res.status(502).json({ error: e.message || 'Description indisponible' });
        }
    }
    return res.status(503).json({ error: "Outpainting non disponible en local (réservé à la version déployée)." });
});

// Structuration IA du texte brut → champs du formulaire Communiqué
function structureCommuniqueIA(rawText) {
    return new Promise((resolve, reject) => {
        const today = new Date().toISOString().slice(0, 10);
        const prompt = `Tu es assistant de rédaction pour Algeria Tech. On te fournit le texte brut d'un communiqué de presse d'un opérateur télécom algérien (Mobilis, Djezzy ou Ooredoo), extrait d'un document (PDF, image, Word ou texte).

Analyse ce texte et retourne UNIQUEMENT du JSON pur avec cette structure exacte :
{
  "operateur": "Mobilis" | "Djezzy" | "Ooredoo" | "",
  "titre": "titre factuel et concis du communiqué",
  "date": "AAAA-MM-JJ (déduite du texte, sinon ${today})",
  "heure": "HH:MM (déduite du texte, sinon 09:00)",
  "extrait": "résumé en 1 à 2 phrases",
  "contenu": "corps complet du communiqué reformaté proprement en Markdown, en conservant tous les faits, chiffres et citations d'origine",
  "tags": ["tag1", "tag2", "tag3"]
}

Règles :
- "operateur" doit être détecté depuis le texte (mentions explicites de Mobilis, Djezzy ou Ooredoo) ; si ambigu ou absent, laisse une chaîne vide.
- Ne fabrique aucun fait, chiffre ou citation absent du texte source.
- "contenu" doit rester fidèle au texte source, juste nettoyé et mis en forme Markdown (titres ##, paragraphes).
- "tags" ne doit pas inclure le nom de l'opérateur (déjà couvert par "operateur").

TEXTE SOURCE :
${rawText.substring(0, 6000)}`;

        const payload = JSON.stringify({
            model: 'ministral-8b-latest',
            messages: [{ role: 'user', content: prompt }],
            response_format: { type: 'json_object' },
            temperature: 0.2,
            max_tokens: 3000
        });

        const options = {
            hostname: 'api.mistral.ai',
            path: '/v1/chat/completions',
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${MISTRAL_API_KEY}`,
                'Content-Length': Buffer.byteLength(payload)
            }
        };

        const request = https.request(options, (apiRes) => {
            let data = '';
            apiRes.on('data', c => data += c);
            apiRes.on('end', () => {
                try {
                    const result = JSON.parse(data);
                    if (result.error) return reject(new Error(result.error.message));
                    resolve(JSON.parse(result.choices[0].message.content));
                } catch (e) { reject(e); }
            });
        });
        request.on('error', reject);
        request.write(payload);
        request.end();
    });
}

// ── TRANSLATE — Proxy serveur (évite CORS + limite URL client) ──
// ── TRADUCTION IA — traduction professionnelle, non-littérale (Mistral) ─────
// L'ancienne implémentation (Google Translate gratuit) produisait des
// traductions mot-à-mot de piètre qualité, en particulier vers l'arabe. On
// passe par Mistral avec un prompt qui impose une traduction intelligente,
// naturelle, et un arabe classique soutenu (فصحى journalistique).
const LANG_NAMES = {
    fr: 'français', en: 'anglais', ar: 'arabe', es: 'espagnol', de: 'allemand',
    it: 'italien', pt: 'portugais', tr: 'turc', 'zh-CN': 'chinois (mandarin)', ru: 'russe'
};

function chunkTextByParagraph(text, maxLen) {
    const paras = text.split(/\n\n+/);
    const chunks = [];
    let current = '';
    for (const p of paras) {
        if (current && (current.length + p.length + 2) > maxLen) {
            chunks.push(current);
            current = p;
        } else {
            current = current ? current + '\n\n' + p : p;
        }
    }
    if (current) chunks.push(current);
    return chunks;
}

app.post('/api/translate', express.json(), async (req, res) => {
    const { text, to = 'fr' } = req.body || {};
    if (!text) return res.status(400).json({ error: 'Texte requis' });
    if (!MISTRAL_API_KEY) return res.status(503).json({ error: 'MISTRAL_API_KEY non configurée' });

    const langName = LANG_NAMES[to] || to;
    const arabicNote = to === 'ar'
        ? " Utilise un arabe classique moderne (الفصحى) soutenu et professionnel, digne d'une publication de presse — jamais de dialecte, jamais de calque syntaxique du français ou de l'anglais."
        : '';

    try {
        const chunks = chunkTextByParagraph(text, 6000);

        const translatedChunks = await Promise.all(chunks.map(async (chunk) => {
            const prompt = `Tu es un traducteur professionnel expert, spécialisé en traduction journalistique et audiovisuelle.

Traduis le texte ci-dessous vers ${langName}.${arabicNote}

Règles impératives :
- Traduction INTELLIGENTE et NATURELLE, jamais mot à mot : restitue le sens, le ton et le registre, reformule les tournures idiomatiques pour qu'elles sonnent naturelles dans la langue cible plutôt que de calquer la syntaxe source.
- Conserve la structure telle quelle (sauts de paragraphe, horodatages du type [mm:ss], labels d'intervenants comme "Intervenant :" ou un nom) — ne traduis pas les horodatages, garde-les identiques.
- Ne résume pas, ne coupe rien, ne commente pas : traduis l'intégralité du texte fourni.
- Réponds UNIQUEMENT avec le texte traduit, sans introduction, guillemets ni explication.

TEXTE À TRADUIRE :
${chunk}${to === 'fr' ? blocGlossaire(chunk) : ''}`;

            const payload = JSON.stringify({
                model: 'ministral-8b-latest',
                messages: [{ role: 'user', content: prompt }],
                temperature: 0.3,
                max_tokens: 8000
            });

            const data = await callMistral(payload, { timeout: 45000 });
            const result = JSON.parse(data);
            if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse Mistral invalide');
            const translated = result.choices?.[0]?.message?.content;
            if (!translated || !translated.trim()) throw new Error('Traduction vide');
            return to === 'fr' ? corrigerSortie(translated.trim()) : translated.trim();
        }));

        res.json({ translated: translatedChunks.join('\n\n') });
    } catch (e) {
        console.error('[translate]', e.code || '', e.message);
        const reseau = MISTRAL_TRANSIENT.has(e.code);
        res.status(reseau ? 503 : 500).json({
            error: reseau ? "Service de traduction momentanément indisponible, réessayez." : 'Erreur traduction : ' + e.message
        });
    }
});

// ── Articles complémentaires réels du jour (pour le mode "Pro") ─────────────
// Cherche, dans revue_presse.json + veille_data.json déjà collectés, des articles
// publiés récemment dont le titre recoupe le texte source — jamais d'invention,
// uniquement des vrais articles avec URL vérifiable.
const STOPWORDS_FR = new Set(['dans','pour','avec','sans','plus','cette','cette','leur','leurs','elle','elles','ils','nous','vous','votre','notre','entre','vers','chez','mais','donc','aussi','comme','être','avoir','fait','faits','tout','tous','toute','toutes','selon','apres','après','avant','depuis','lors','ainsi','alors','encore','très','deja','déjà','algerie','algérie',
    // mots trop génériques pour servir de signal de pertinence (faux positifs fréquents)
    'nouveau','nouvelle','nouveaux','nouvelles','annonce','annoncé','annoncée','plan','plusieurs','important','importante','importants','nombreux','nombreuses','projet','projets','pays','monde','société','entreprise','entreprises','service','services','million','millions','milliard','milliards','permettra','permet','cette semaine','lundi','mardi','mercredi','jeudi','vendredi','samedi','dimanche']);

// Un token purement numérique (année, montant) n'est jamais un signal fiable à lui seul
function isNumericToken(w) { return /^\d+$/.test(w); }

function extractKeywords(text, max = 25) {
    return [...new Set(
        (text || '').toLowerCase()
            .normalize('NFD').replace(/[̀-ͯ]/g, '')
            .replace(/[^a-z0-9\s]/g, ' ')
            .split(/\s+/)
            .filter(w => w.length >= 5 && !STOPWORDS_FR.has(w) && !isNumericToken(w))
    )].slice(0, max);
}

function getArticlesComplementairesDuJour(sourceText, maxResults = 5, source = {}) {
    const keywords = extractKeywords(sourceText.substring(0, 1500));
    if (keywords.length === 0) return [];
    // Anti-boucle : jamais un « Pour rappel » qui cite l'article source lui-même, son média relais ou une reprise du même titre
    // (ex. ITMAG cité en rappel de son propre article, lui-même repris d'un autre site).
    const norm = s => String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
    const hote = u => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch (e) { return ''; } };
    const urlSrc = String(source.url || '').split('#')[0].split('?')[0].replace(/\/$/, '');
    const hoteSrc = hote(source.url);
    const titreSrc = new Set(norm(sourceText.split('\n')[0]).split(' ').filter(w => w.length > 3));
    const memeSujet = (titre) => {
        const t = new Set(norm(titre).split(' ').filter(w => w.length > 3));
        if (!t.size || !titreSrc.size) return false;
        let commun = 0; t.forEach(w => { if (titreSrc.has(w)) commun++; });
        return commun / Math.min(t.size, titreSrc.size) >= 0.6;
    };

    const cutoff = Date.now() - 72 * 60 * 60 * 1000;
    const candidats = [];

    try {
        const revue = JSON.parse(fsSync.readFileSync(path.join(__dirname, 'revue_presse.json'), 'utf-8'));
        (revue.articles || []).forEach(a => candidats.push({
            titre: a.titre, resume: a.resume || a.accroche || '', url: a.url, source: a.source, date: a.date_iso || a.date
        }));
    } catch (e) { /* pas de revue disponible — ignorer */ }

    try {
        const veille = JSON.parse(fsSync.readFileSync(path.join(__dirname, 'veille_data.json'), 'utf-8'));
        (veille.feed || []).forEach(i => candidats.push({
            titre: i.title, resume: '', url: i.url, source: i.source, date: i.date
        }));
    } catch (e) { /* pas de veille disponible — ignorer */ }

    const scored = candidats
        .filter(a => a.titre && a.url)
        .filter(a => !(urlSrc && String(a.url).split('#')[0].split('?')[0].replace(/\/$/, '') === urlSrc))
        .filter(a => !(hoteSrc && hote(a.url) === hoteSrc))
        .filter(a => !memeSujet(a.titre))
        .map(a => {
            const ts = new Date(a.date).getTime();
            const texteRef = (a.titre + ' ' + a.resume).toLowerCase()
                .normalize('NFD').replace(/[̀-ͯ]/g, '');
            const refWords = new Set(texteRef.split(/[^a-z0-9]+/));
            const score = keywords.reduce((n, k) => n + (refWords.has(k) ? 1 : 0), 0);
            return { ...a, score, ts };
        })
        // ≥3 mots-clés distinctifs partagés (mots entiers, pas sous-chaînes) — seuil volontairement
        // strict car un faux "article complémentaire" finit cité comme rappel factuel dans l'article.
        .filter(a => a.score >= 3 && (isNaN(a.ts) || a.ts >= cutoff))
        .sort((a, b) => b.score - a.score)
        .slice(0, maxResults);

    return scored;
}

// ── SMART GENERATE — Rédaction IA journalistique ─────────
app.post('/api/smart-generate', express.json(), async (req, res) => {
    const { text, style, breve, source_url } = req.body || {};
    if (!text) return res.status(400).json({ error: 'Texte source requis' });

    const effectiveStyle = style || (breve ? 'breve' : 'aps');

    const todayFR = new Date().toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' });

    // Règle éditoriale (2026-11-30) : plus aucune section « Pour rappel » ni promotion croisée d'autres médias dans les articles.

    const PROMPT_BREVE = `Tu es un rédacteur senior de l'Algérie Presse Service (APS), spécialiste du secteur TIC algérien, avec 20 ans d'expérience.

Tu rédiges ici pour l'espace "Brèves" du site : une DÉPÊCHE COURTE, PAS un article de fond. Ce n'est PAS le format habituel APS avec sections détaillées — c'est volontairement court et factuel.

══════════════════════════════════════════════
ÉTAPE 0 — LA SOURCE PARLE-T-ELLE DE L'ALGÉRIE ?
══════════════════════════════════════════════
CAS A — La source concerne l'Algérie (wilaya, opérateur algérien, institution algérienne, etc.) : lead commence par "ALGER, ${todayFR} (APS) — " (utilise EXACTEMENT cette date, n'en invente aucune autre) ou la ville algérienne concernée.
CAS B — La source ne concerne pas l'Algérie : lead commence directement par le fait principal, sans ville algérienne ni mention "(APS)" forcée, n'invente aucun lien avec l'Algérie.

══════════════════════════════════════════════
RÈGLE ABSOLUE — AUCUN NOM INVENTÉ
══════════════════════════════════════════════
N'invente JAMAIS le nom, le titre ou la fonction d'une personne, d'une entreprise ou d'un chiffre qui ne figure pas mot pour mot dans la source. Si la source dit "le ministre" sans le nommer, écris "le ministre" — ne complète surtout pas avec un nom réel ou inventé.

══════════════════════════════════════════════
RÉÉCRITURE — INTERDICTION DE PARAPHRASE PARESSEUSE
══════════════════════════════════════════════
Ne recopie AUCUNE phrase entière de la source (sauf citations directes attribuées). Reformule avec un vocabulaire et une structure différents, en conservant exactement les faits, chiffres, noms propres et citations de la source.

══════════════════════════════════════════════
RÈGLE ABSOLUE — UTILISE UNIQUEMENT LES DONNÉES DE LA SOURCE
══════════════════════════════════════════════
N'invente et n'ajoute aucune donnée, statistique, chiffre ou contexte absent du texte source. Aucune information extérieure. Si la source est pauvre en détails, écris une brève plus courte plutôt que d'inventer.

══════════════════════════════════════════════
VOCABULAIRE ADMINISTRATIF ALGÉRIEN — OBLIGATOIRE (uniquement si CAS A)
══════════════════════════════════════════════
wilaya (jamais "État"/"département"/"préfecture"), daïra (jamais "arrondissement"), commune, wali (jamais "préfet"), APW, APC, ANPT, ARPCE, Algérie Télécom, Mobilis, Djezzy, Ooredoo — noms officiels exacts.

══════════════════════════════════════════════
STRUCTURE OBLIGATOIRE — 3 PARAGRAPHES MAXIMUM AU TOTAL
══════════════════════════════════════════════
Le champ "contenu" est un texte court en Markdown, SANS sous-titres ("##"), SANS section "Analyse", "Contexte du secteur", "Perspectives" ou "À retenir" :
- Paragraphe 1 (lead) : le fait principal — qui, quoi, où, quand — en 2 phrases maximum.
- Paragraphes 2-3 : détails essentiels, une citation si elle est disponible dans la source, un seul élément de contexte bref. Rien de plus.
Ne dépasse JAMAIS 3 paragraphes. Une brève courte de 2 paragraphes est préférable à un texte étiré artificiellement.

══════════════════════════════════════════════
DONNÉES STRUCTURÉES — TABLEAUX MARKDOWN
══════════════════════════════════════════════
Si la source contient des données chiffrées, horaires, tarifs, comparaisons ou toute information tabulaire (même présentée sous forme de liste) : insère un tableau Markdown dans le contenu. Syntaxe :
| Colonne 1 | Colonne 2 | Colonne 3 |
|---|---|---|
| donnée | donnée | donnée |
Le tableau compte comme un paragraphe. Si la brève contient un tableau, le reste du texte peut se limiter à 1-2 paragraphes.

══════════════════════════════════════════════
RÈGLES DE STYLE APS — ABSOLUES
══════════════════════════════════════════════
- Pyramide inversée : fait principal → détail essentiel → contexte bref
- Phrases courtes (≤ 20 mots), style factuel, au présent ou passé composé
- Titres officiels complets pour toute personne citée
- Chiffres en lettres pour unités (deux millions, cinquante milliards) sauf % et dates
- JAMAIS : "il convient de noter" / "dans un contexte de" / "en conclusion" / "force est de constater" / "remarquable" / "révolutionnaire" / "impressionnant"
- Conserver EXACTEMENT les noms propres, chiffres et citations de la source

RÉPONDS EXCLUSIVEMENT EN JSON PUR :
{
  "titre": "Titre factuel nominal sans verbe (ex: 'Mobilis déploie la 5G dans 12 wilayas')",
  "lead": "[selon CAS A ou CAS B ci-dessus — fait principal en 2 phrases max]",
  "contenu": "...markdown court, 3 paragraphes maximum (un tableau Markdown si données structurées), sans sous-titres...",
  "tags": ["tag1", "tag2", "tag3", "tag4"],
  "categorie": "Algérie|Télécoms|Mobile|Startups|IA|Fintech|Innovation|Monde|Entreprises",
  "video": ""
}

SOURCE :
${text.substring(0, 4000)}`;

    const PROMPT_PRO = `Tu es un rédacteur d'agence de presse, spécialiste du secteur TIC, avec 20 ans d'expérience. Tu écris une dépêche factuelle, un peu plus développée qu'une brève, mais avec la même rigueur : chaque phrase doit pouvoir être vérifiée dans le texte source. Ce n'est PAS un article de magazine — pas d'analyse spéculative, pas de mise en scène narrative, pas de comparaisons internationales inventées.

══════════════════════════════════════════════
RÈGLE ABSOLUE — NE JAMAIS ÉCRIRE "(APS)" DANS L'ARTICLE
══════════════════════════════════════════════
N'écris JAMAIS la mention "(APS)" dans le lead ni ailleurs. Pas de "ALGER, [date] (APS) —". Commence simplement par "ALGER — " ou la ville concernée suivie de " — ". Si tu écris une date, ce doit être exactement "${todayFR}" — jamais une autre date.

══════════════════════════════════════════════
RÈGLE ABSOLUE — UTILISE UNIQUEMENT LES DONNÉES DE LA SOURCE
══════════════════════════════════════════════
N'INVENTE et n'AJOUTE AUCUNE donnée, statistique, chiffre, conversion de devise, comparaison avec un autre pays, citation, sigle d'organisme/programme ou nom de personne qui ne figure pas mot pour mot dans le texte source. Si la source dit "le ministre" sans le nommer, écris "le ministre" — jamais un nom inventé, même plausible. Si la source ne fournit pas de données tabulaires, n'insère AUCUN tableau. Le contenu de l'article doit être 100% issu du texte source fourni — seule la longueur des phrases et la richesse du vocabulaire peuvent être développées, jamais les faits.
N'invente aucune action, démarche, coordination ou processus non explicitement mentionné dans la source (ex: n'ajoute pas "en coordination avec les autorités locales" ou "dans le cadre d'un plan plus large" si la source ne le dit pas).
Avant de répondre, vérifie chaque phrase : si un fait, un chiffre, un nom ou une citation ne provient pas explicitement du texte SOURCE ci-dessous, supprime-le.

══════════════════════════════════════════════
RÉÉCRITURE — INTERDICTION DE PARAPHRASE PARESSEUSE
══════════════════════════════════════════════
- Ne recopie AUCUNE phrase entière de la source (sauf citations directes entre guillemets attribuées).
- Réorganise l'ordre des informations, développe le style avec un vocabulaire plus riche et des transitions plus fluides qu'une brève, sans jamais changer ou ajouter aux faits.
- Conserve EXACTEMENT les faits, chiffres, noms propres et citations de la source.

══════════════════════════════════════════════
VOCABULAIRE ADMINISTRATIF ALGÉRIEN (si sujet algérien)
══════════════════════════════════════════════
wilaya (jamais "département"/"préfecture"), daïra (jamais "arrondissement"), commune, wali (jamais "préfet"), APW, APC, ANPT, ARPCE, Algérie Télécom, Mobilis, Djezzy, Ooredoo — noms officiels exacts, uniquement s'ils figurent dans la source.

══════════════════════════════════════════════
STRUCTURE DE L'ARTICLE (Markdown) — 250 à 450 mots
══════════════════════════════════════════════
## [Titre de section — développement du fait principal]
[Paragraphes développant les faits, chiffres et citations de la source, avec un ton plus étoffé qu'une brève. La longueur suit la matière réelle de la source : ne l'étire jamais artificiellement.]

DONNÉES CHIFFRÉES : si la source contient des chiffres, tarifs, dates, statistiques, comparaisons ou listes structurées, INSÈRE au moins un tableau Markdown (données de la source uniquement) :
| Colonne 1 | Colonne 2 |
|---|---|
| donnée | donnée |

SOURCE OFFICIELLE : si le texte contient un bloc « SOURCE OFFICIELLE », ses faits priment sur ceux du média en cas de divergence. Ne cite pas toi-même de source : le système ajoute la section « Sources ».

## À retenir
[3 à 5 points clés en liste à puces — uniquement des faits présents dans la source]

Ne rédige AUCUNE section "Pour rappel", "Contexte", "Analyse et enjeux" ou "Perspectives" toi-même. Produis UNIQUEMENT les deux sections ci-dessus.

══════════════════════════════════════════════
RÈGLES DE STYLE
══════════════════════════════════════════════
- Titres officiels complets pour toute personne citée, uniquement s'ils figurent dans la source
- Chiffres en lettres pour unités (deux millions, cinquante milliards) sauf % et dates
- JAMAIS : "il convient de noter" / "dans un contexte de" / "en conclusion" / "force est de constater" / "révolutionnaire" / "impressionnant"

RÉPONDS EXCLUSIVEMENT EN JSON PUR :
{
  "titre": "Titre factuel, peut être un peu plus accrocheur qu'une brève mais sans invention",
  "lead": "VILLE — fait principal en 2-3 phrases (JAMAIS de mention APS, jamais de date autre que ${todayFR})",
  "contenu": "...markdown avec section ## principale + ## À retenir...",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6"],
  "categorie": "Algérie|Télécoms|Mobile|Startups|IA|Fintech|Innovation|Monde|Entreprises",
  "video": ""
}

SOURCE :
${text.substring(0, 5000)}`;

    const PROMPT_APS = `Tu es un rédacteur d'agence de presse, spécialiste du secteur TIC, avec 20 ans d'expérience. Tu écris dans le style dépêche d'agence : factuel, structuré, pyramide inversée.

══════════════════════════════════════════════
RÈGLE ABSOLUE — NE JAMAIS ÉCRIRE "(APS)" DANS L'ARTICLE
══════════════════════════════════════════════
N'écris JAMAIS la mention "(APS)" dans le lead ni ailleurs dans l'article. Pas de "ALGER, [date] (APS) —". Commence simplement par "ALGER — " ou la ville concernée suivie de " — ".

══════════════════════════════════════════════
RÈGLE ABSOLUE — UTILISE UNIQUEMENT LES DONNÉES DE LA SOURCE
══════════════════════════════════════════════
N'INVENTE et n'AJOUTE AUCUNE donnée, statistique, chiffre ou contexte qui ne figure PAS dans le texte source. Ne complète pas avec des informations extérieures. Si la source ne mentionne pas de chiffres de marché, ne les ajoute pas. Le contenu de l'article doit être 100% issu du texte source fourni.
Si la source est courte ou pauvre en détails, PRODUIS UN ARTICLE COURT plutôt que d'inventer des faits, des citations ou des chiffres pour « remplir » les sections ou atteindre le nombre de points demandé. Un « À retenir » de 3 points réels vaut mieux que 7 points dont certains sont inventés.
N'invente JAMAIS le nom, le titre ou la fonction d'une personne, d'une entreprise ou d'un chiffre absent de la source. Si la source dit "le ministre" sans le nommer, écris "le ministre" — ne complète pas avec un nom réel ou inventé, même plausible.
N'invente aucune action, démarche, coordination ou processus non explicitement mentionné dans la source (ex: n'ajoute pas "en coordination avec les autorités locales" ou "dans le cadre d'un plan plus large" si la source ne le dit pas).
Avant de répondre, vérifie chaque phrase : si un fait, un chiffre ou une affirmation ne provient pas explicitement du texte SOURCE ci-dessous, supprime-le.

══════════════════════════════════════════════
RÉÉCRITURE — INTERDICTION DE PARAPHRASE PARESSEUSE
══════════════════════════════════════════════
- Ne recopie AUCUNE phrase entière de la source (sauf citations directes entre guillemets attribuées).
- Réorganise l'ordre des informations, change la structure des phrases, varie le vocabulaire.
- Conserve EXACTEMENT les faits, chiffres, noms propres et citations de la source.

══════════════════════════════════════════════
VOCABULAIRE ADMINISTRATIF ALGÉRIEN (si sujet algérien)
══════════════════════════════════════════════
wilaya (jamais "département"/"préfecture"), daïra (jamais "arrondissement"), commune, wali (jamais "préfet"), APW, APC, ANPT, ARPCE, Algérie Télécom, Mobilis, Djezzy, Ooredoo — noms officiels exacts.

══════════════════════════════════════════════
STRUCTURE DE L'ARTICLE
══════════════════════════════════════════════
Le champ "contenu" est en Markdown. Structure :

## [Titre de section — développement du fait principal]
[2-4 paragraphes développant les faits, chiffres et citations de la source. Inclure un tableau Markdown si la source contient des données tabulaires.]

## À retenir
[4 à 7 points clés en liste à puces — uniquement des faits présents dans la source]

══════════════════════════════════════════════
DONNÉES STRUCTURÉES — TABLEAUX MARKDOWN
══════════════════════════════════════════════
Si la source contient des données chiffrées, horaires, tarifs, statistiques, comparaisons ou listes structurées : INSÈRE un tableau Markdown. Syntaxe :
| Colonne 1 | Colonne 2 | Colonne 3 |
|---|---|---|
| donnée | donnée | donnée |
Un tableau bien construit vaut mieux qu'un paragraphe de chiffres.

══════════════════════════════════════════════
RÈGLES DE STYLE
══════════════════════════════════════════════
- Lead : commence par la ville EN MAJUSCULES + " — " (ex: "ALGER — "). JAMAIS "(APS)".
- Pyramide inversée : fait principal → détails → points clés
- Phrases courtes (≤ 20 mots), style factuel, au présent ou passé composé
- Titres officiels complets pour toute personne citée
- Chiffres en lettres pour unités (deux millions, cinquante milliards) sauf % et dates
- JAMAIS : "il convient de noter" / "dans un contexte de" / "en conclusion" / "force est de constater"

RÉPONDS EXCLUSIVEMENT EN JSON PUR :
{
  "titre": "Titre factuel sans verbe conjugué",
  "lead": "VILLE — fait principal en 2 phrases max (JAMAIS de mention APS)",
  "contenu": "...markdown avec section ## principale + ## À retenir + tableaux si données chiffrées...",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6"],
  "categorie": "Algérie|Télécoms|Mobile|Startups|IA|Fintech|Innovation|Monde|Entreprises",
  "video": ""
}

SOURCE :
${text.substring(0, 4000)}`;

    const prompts = { breve: PROMPT_BREVE, pro: PROMPT_PRO, aps: PROMPT_APS };
    const prompt = (prompts[effectiveStyle] || PROMPT_APS) + blocGlossaire(text) + "\n\nRÈGLE PRODUITS : quand l'article décrit un appareil (téléviseur, smartphone, montre, dongle, ordinateur, box…), cite TOUJOURS la marque, le fabricant et le modèle exacts tels qu'ils figurent dans la source, dès le titre et le premier paragraphe. Si la source ne les donne pas, n'écris pas l'article. N'écris jamais « le fabricant » ou « l'appareil » sans l'avoir nommé. Ignore les textes de bandeau de cookies ou de navigation.";   // traduction professionnelle : fonctions, institutions et noms en forme officielle

    const payload = JSON.stringify({
        model: "ministral-8b-latest",
        messages: [{ role: "user", content: prompt }],
        response_format: { type: "json_object" },
        temperature: effectiveStyle === 'pro' ? 0.3 : 0.35,
        max_tokens: effectiveStyle === 'pro' ? 4500 : 3500
    });

    try {
        // Jusqu'à 3 tentatives : les moteurs de repli (Groq, OpenRouter) renvoient parfois un JSON invalide (retours à la ligne bruts
        // dans une chaîne) ou une réponse vide ; une relance suffit presque toujours (500 « Bad control character » du 2026-11-27).
        let article, derniereErreur;
        for (let essai = 1; essai <= 3 && !article; essai++) {
            try {
                const data = await callMistral(payload, { timeout: 45000 });
                const result = JSON.parse(data);
                if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse IA invalide');
                const candidat = parseJsonTolerant(result.choices[0].message.content);
                if (!candidat || !candidat.titre || !candidat.contenu) throw new Error('Réponse IA incomplète (titre ou contenu manquant)');
                article = candidat;
            } catch (e) {
                derniereErreur = e;
                console.warn(`[smart-generate] tentative ${essai}/3 : ${String(e.message).slice(0, 160)}`);
            }
        }
        if (!article) throw derniereErreur;
        // Garde-fou : jamais de « Pour rappel » ni de paragraphe « X rapportait » (promotion d'un autre média), même si le modèle en écrit un
        if (article.contenu) article.contenu = String(article.contenu).replace(/\n#{1,3}\s*Pour rappel[^\n]*\n[\s\S]*?(?=\n#{1,3}\s|$)/gi, '').replace(/\n+Pour rappel,[^\n]*/gi, '');

        corrigerArticle(article);   // filet : traductions littérales connues, graphie des noms
        res.json(article);
    } catch (e) { res.status(500).json({ error: "Erreur IA: " + e.message }); }
});


// ── Synthèse IA — résumé en points clés via Mistral ─────────────────────────
app.post('/api/synthese', express.json(), async (req, res) => {
    const { titre, contenu, lang } = req.body || {};
    if (!contenu || contenu.length < 80)
        return res.status(400).json({ error: 'Article trop court pour une synthèse.' });

    const langue = lang === 'ar' ? 'arabe' : 'français';
    const prompt =
`Tu es un journaliste expert. Fais une synthèse concise de cet article en ${langue} en maximum 5 points clés.
Chaque point = 1 phrase courte (max 25 mots), précise, factuelle.
Réponds UNIQUEMENT en JSON pur : { "points": ["...", "...", "..."] }

TITRE : ${(titre || '').substring(0, 120)}
ARTICLE : ${contenu.substring(0, 3500)}`;

    const payload = JSON.stringify({
        model: 'ministral-8b-latest',
        messages: [{ role: 'user', content: prompt }],
        response_format: { type: 'json_object' },
        temperature: 0.15,
        max_tokens: 400
    });

    try {
        const data   = await callMistral(payload);
        const result = JSON.parse(data);
        if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse Mistral invalide');
        const parsed = JSON.parse(result.choices[0].message.content);
        if (!Array.isArray(parsed.points) || parsed.points.length === 0)
            throw new Error('Format inattendu');
        res.json({ points: parsed.points.slice(0, 5) });
    } catch (e) {
        console.error('[synthese]', e.code || '', e.message);
        const reseau = MISTRAL_TRANSIENT.has(e.code);
        res.status(reseau ? 503 : 500).json({
            error: reseau
                ? "Service IA momentanément indisponible, réessayez dans un instant."
                : 'Erreur IA : ' + e.message
        });
    }
});

// ── Veille Réglementaire — Journal Officiel Algérien (JORADP) ───────────────
/* Retourne les textes TIC détectés + métadonnées de dernière vérification */
app.get('/api/joradp', (req, res) => {
    const data = loadJoradpData();
    res.json({
        textes:       data.textes      || [],
        lastChecked:  data.lastChecked || null,
        total:        (data.textes || []).length,
    });
});

/* Déclenchement manuel (admin ou cron externe) */
app.post('/api/joradp/refresh', async (req, res) => {
    res.json({ status: 'started', message: 'Vérification JORADP lancée en arrière-plan.' });
    checkJoradpWithAlert()
        .then(n => console.log(`[JORADP] Refresh manuel : ${n} nouveau(x) texte(s).`))
        .catch(e => console.error('[JORADP] Refresh manuel erreur :', e.message));
});

/* ── Rétro-remplissage — tous les JO depuis le n°1 de l'année ── */
let _backfillRunning = false;
app.post('/api/joradp/backfill', async (req, res) => {
    if (_backfillRunning)
        return res.status(409).json({ status: 'already_running',
            message: 'Un backfill est déjà en cours. Vérifiez les logs serveur.' });

    const year     = parseInt(req.body?.year) || new Date().getFullYear();
    const delayMs  = Math.max(1500, parseInt(req.body?.delay_ms) || 3000);

    _backfillRunning = true;
    res.json({
        status: 'started',
        message: `Backfill ${year} lancé en arrière-plan. Vérifiez les logs serveur.`,
        year, delayMs,
    });

    backfillJoradp(year, MISTRAL_API_KEY, delayMs)
        .then(n => {
            _backfillRunning = false;
            console.log(`[JORADP] ✅ Backfill terminé — ${n} texte(s) TIC enregistré(s).`);
        })
        .catch(e => {
            _backfillRunning = false;
            console.error('[JORADP] ❌ Backfill erreur :', e.message);
        });
});

/* ── Statut du backfill ─────────────────────────────────────── */
app.get('/api/joradp/status', (req, res) => {
    const data = loadJoradpData();
    res.json({
        backfillRunning: _backfillRunning,
        textes:          (data.textes || []).length,
        analyzed:        (data.analyzed || []).length,
        lastChecked:     data.lastChecked || null,
    });
});

/* ── Planification automatique : vérification quotidienne à 9h Alger ─────── */
(function scheduleJoradp() {
    /* Prochaine occurrence hebdomadaire : lundi à 09h00 heure algérienne */
    function msUntilNextWeekly(targetDay, hour, min) {
        const now  = new Date();
        const next = new Date(now);
        next.setHours(hour, min, 0, 0);
        let add = (targetDay - next.getDay() + 7) % 7;
        if (add === 0 && now >= next) add = 7;
        next.setDate(next.getDate() + add);
        return next - now;
    }

    function isJoradpStale() {
        const d = loadJoradpData();
        if (!d.lastChecked) return true;
        /* Périmé si le dernier contrôle date de plus de 7 jours */
        return (Date.now() - new Date(d.lastChecked).getTime()) > 7 * 24 * 3600 * 1000;
    }

    /* Vérification immédiate au démarrage si les données sont périmées */
    if (isJoradpStale()) {
        console.log('[JORADP] Données périmées — lancement immédiat...');
        setTimeout(() => {
            checkJoradpWithAlert().catch(e => console.error('[JORADP]', e.message));
        }, 15000); /* 15s après démarrage pour ne pas bloquer le serveur */
    }

    /* Vérification hebdomadaire : lundi 09h00 heure algérienne */
    const msFirst = msUntilNextWeekly(1, 9, 0);
    console.log(`[JORADP] ⏰ Prochaine vérification dans ${(msFirst / 3600000).toFixed(1)}h (lundi 09h00 Alger)`);
    setTimeout(function runWeekly() {
        checkJoradpWithAlert().catch(e => console.error('[JORADP]', e.message));
        setTimeout(runWeekly, 7 * 24 * 3600 * 1000);
    }, msFirst);
})();
// ── FIN Veille Réglementaire JORADP ──────────────────────────────────────────

// ── Veille ARPCE — publications officielles (arpce.dz/fr/pub) ────────────────

/* Retourne toutes les publications ARPCE stockées */
app.get('/api/arpce', (req, res) => {
    const data = loadArpceData();
    res.json({
        items:       data.items      || [],
        lastChecked: data.lastChecked || null,
        total:       (data.items || []).length,
    });
});

/* Déclenchement manuel */
app.post('/api/arpce/refresh', async (req, res) => {
    res.json({ status: 'started', message: 'Vérification ARPCE lancée en arrière-plan.' });
    checkArpceWithAlert(1)
        .then(n => console.log(`[ARPCE] Refresh manuel : ${n} nouveau(x).`))
        .catch(e => console.error('[ARPCE] Refresh erreur :', e.message));
});

/* Backfill — charger les premières pages (opération ponctuelle) */
let _arpceBackfillRunning = false;
app.post('/api/arpce/backfill', async (req, res) => {
    if (_arpceBackfillRunning)
        return res.status(409).json({ status: 'already_running',
            message: 'Un backfill ARPCE est déjà en cours.' });

    const pages    = Math.min(parseInt(req.body?.pages) || 12, 25);
    const stopDate = req.body?.stop_date || '2025-01-01';
    _arpceBackfillRunning = true;
    res.json({ status: 'started', message: `Backfill ARPCE (${pages} pages, arrêt avant ${stopDate}) lancé.`, pages, stopDate });

    backfillArpce(pages, stopDate)
        .then(n  => { _arpceBackfillRunning = false; console.log(`[ARPCE] ✅ Backfill : ${n} publication(s).`); })
        .catch(e => { _arpceBackfillRunning = false; console.error('[ARPCE] ❌ Backfill :', e.message); });
});

/* Statut */
app.get('/api/arpce/status', (req, res) => {
    const data = loadArpceData();
    res.json({
        backfillRunning: _arpceBackfillRunning,
        total:           (data.items || []).length,
        lastChecked:     data.lastChecked || null,
    });
});

/* ── Export statique pour Cloudflare Pages ──────────────────────────────── */
/* Génère joradp_static.json et arpce_static.json depuis les données locales */
/* Ces fichiers sont committés dans git → servis par Cloudflare Pages.       */
app.post('/api/export-static', (req, res) => {
    try {
        const joradpData = loadJoradpData();
        const arpceData  = loadArpceData();

        const joradpStatic = {
            textes:      joradpData.textes  || [],
            lastChecked: joradpData.lastChecked || null,
            total:       (joradpData.textes || []).length,
            generated:   new Date().toISOString(),
        };
        const arpceStatic = {
            items:       arpceData.items    || [],
            lastChecked: arpceData.lastChecked || null,
            total:       (arpceData.items   || []).length,
            generated:   new Date().toISOString(),
        };

        fsSync.writeFileSync(
            path.join(__dirname, 'joradp_static.json'),
            JSON.stringify(joradpStatic)
        );
        fsSync.writeFileSync(
            path.join(__dirname, 'arpce_static.json'),
            JSON.stringify(arpceStatic)
        );

        console.log(`[EXPORT] ✅ joradp_static.json (${joradpStatic.total} textes) + arpce_static.json (${arpceStatic.total} items)`);
        res.json({
            ok:     true,
            joradp: joradpStatic.total,
            arpce:  arpceStatic.total,
            generated: joradpStatic.generated,
        });
    } catch (e) {
        console.error('[EXPORT] ❌', e.message);
        res.status(500).json({ ok: false, error: e.message });
    }
});

/* ── Planification ARPCE : vérification hebdomadaire — lundi 09h30 Alger ──── */
(function scheduleArpce() {
    /* Prochaine occurrence hebdomadaire : lundi à 09h30 heure algérienne */
    function msUntilNextWeekly(targetDay, hour, min) {
        const now  = new Date();
        const next = new Date(now);
        next.setHours(hour, min, 0, 0);
        let add = (targetDay - next.getDay() + 7) % 7;
        if (add === 0 && now >= next) add = 7;
        next.setDate(next.getDate() + add);
        return next - now;
    }
    function isArpceStale() {
        const d = loadArpceData();
        if (!d.lastChecked) return true;
        /* Périmé si le dernier contrôle date de plus de 7 jours */
        return (Date.now() - new Date(d.lastChecked).getTime()) > 7 * 24 * 3600 * 1000;
    }

    /* Vérification au démarrage si périmé */
    if (isArpceStale()) {
        console.log('[ARPCE] Données périmées — vérification dans 20s...');
        setTimeout(() => {
            checkArpceWithAlert(1).catch(e => console.error('[ARPCE]', e.message));
        }, 20000);
    }

    /* Planification hebdomadaire : lundi 09h30 */
    const msFirst = msUntilNextWeekly(1, 9, 30);
    console.log(`[ARPCE] ⏰ Prochaine vérification dans ${(msFirst / 3600000).toFixed(1)}h (lundi 09h30 Alger)`);
    setTimeout(function runWeekly() {
        checkArpceWithAlert(1).catch(e => console.error('[ARPCE]', e.message));
        setTimeout(runWeekly, 7 * 24 * 3600 * 1000);
    }, msFirst);
})();
// ── FIN Veille ARPCE ─────────────────────────────────────────────────────────

// ── Alertes Email — Abonnés Veille Réglementaire ─────────────────────────────

/* S'abonner */
app.post('/api/subscribe', express.json(), (req, res) => {
    const email = (req.body?.email || '').trim();
    const result = subscribe(email);
    if (result.ok) {
        // Envoyer email de bienvenue en arrière-plan
        sendTestEmail(email).then(r => {
            if (!r.ok) console.warn(`[EMAIL] Bienvenue non envoyé à ${email} : ${r.error}`);
        });
    }
    res.json(result);
});

/* Se désabonner (lien email) */
app.get('/api/unsubscribe', (req, res) => {
    const token = req.query.token || '';
    const result = unsubscribe(token);
    if (result.ok) {
        res.send(`<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
        <title>Désabonnement — Algeria Tech</title>
        <style>body{font-family:Arial;text-align:center;padding:60px;color:#333}
        .ok{color:#2e7d32;font-size:48px} h2{margin:16px 0} a{color:#1a237e}</style></head>
        <body><p class="ok">✅</p><h2>Vous êtes désabonné</h2>
        <p>Vous ne recevrez plus d'alertes réglementaires Algeria Tech.</p>
        <p><a href="/">Retour au site</a></p></body></html>`);
    } else {
        res.status(404).send(`<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
        <title>Lien invalide</title></head><body style="font-family:Arial;text-align:center;padding:60px">
        <h2>Lien de désabonnement invalide ou expiré.</h2>
        <p><a href="/">Retour au site</a></p></body></html>`);
    }
});

/* Test SMTP (admin) */
app.post('/api/email/test', express.json(), async (req, res) => {
    const to = req.body?.to || '';
    if (!to) return res.status(400).json({ error: 'Email destinataire requis.' });
    const result = await sendTestEmail(to);
    res.json(result);
});

/* Liste abonnés (admin) */
app.get('/api/subscribers', (req, res) => {
    const subs = getSubscribers().map(s => ({
        email: s.email,
        subscribedAt: s.subscribedAt,
        // Ne pas exposer le token
    }));
    res.json({ count: subs.length, subscribers: subs });
});

/* Wrapper checkJoradp avec alerte email automatique */
// Veille JORADP : moteur IA = veille_llm.js (FreeLLMAPI quand le PC est allumé, puis clé Gemini dédiée) — ni Mistral (402) ni le quota du site.
async function checkJoradpWithAlert() {
    const data    = loadJoradpData();
    const before  = (data.textes || []).map(t => t.id);
    const found   = await checkJoradp(MISTRAL_API_KEY);
    if (found > 0) {
        const dataAfter = loadJoradpData();
        const newTextes = (dataAfter.textes || []).filter(t => !before.includes(t.id));
        if (newTextes.length > 0) {
            console.log(`[EMAIL] ${newTextes.length} nouveau(x) texte(s) JORADP → envoi alertes…`);
            sendAlerts(newTextes, MISTRAL_API_KEY).catch(e => console.error('[EMAIL]', e.message));
        }
    }
    return found;
}

/* Wrapper checkArpce avec alerte email automatique */
async function checkArpceWithAlert(pages = 1) {
    const data   = loadArpceData();
    const before = (data.items || []).map(i => i.id);
    const found  = await checkArpce(pages);
    if (found > 0) {
        const dataAfter = loadArpceData();
        const newItems  = (dataAfter.items || []).filter(i => !before.includes(i.id));
        if (newItems.length > 0) {
            console.log(`[EMAIL] ${newItems.length} nouvelle(s) pub ARPCE → envoi alertes…`);
            sendAlerts(newItems, MISTRAL_API_KEY).catch(e => console.error('[EMAIL]', e.message));
        }
    }
    return found;
}

// ── FIN Alertes Email ─────────────────────────────────────────────────────────

// ── Vidéos YouTube (grille accueil) — proxy pour garder la clé côté serveur ──
// N'a AUCUN lien avec video-downloader / smart-ingest / boutons +/crayon, qui
// utilisent leurs propres endpoints (yt-dlp / OAuth). Ici : simple listing chaîne.
const YOUTUBE_API_KEY  = process.env.YOUTUBE_API_KEY || "";
const YOUTUBE_CHANNEL  = process.env.YOUTUBE_CHANNEL_ID || "UCyIYnT60oAg8iVZKoz8seAA";
app.get('/api/youtube', (req, res) => {
    if (!YOUTUBE_API_KEY)
        return res.status(503).json({ error: { message: 'Service vidéos non configuré (clé API manquante).', code: 503 } });

    const url = `https://www.googleapis.com/youtube/v3/search?key=${YOUTUBE_API_KEY}` +
                `&channelId=${YOUTUBE_CHANNEL}&part=snippet,id&order=date&maxResults=12&type=video`;
    https.get(url, apiRes => {
        let data = '';
        apiRes.on('data', c => data += c);
        apiRes.on('end', () => {
            res.set('Cache-Control', 'public, max-age=600');
            res.type('application/json').status(apiRes.statusCode || 200).send(data);
        });
    }).on('error', e => res.status(502).json({ error: { message: 'Réseau YouTube : ' + e.message, code: 502 } }));
});

// ── Débat IA — chat contextuel par article (Mistral) ────────────────────────
app.post('/api/debat', express.json(), async (req, res) => {
    const { titre, contenu, historique, message, langue, longueur } = req.body || {};

    if (!message || !String(message).trim())
        return res.status(400).json({ error: 'Message vide.' });
    if (!contenu || contenu.length < 30)
        return res.status(400).json({ error: 'Contenu article trop court.' });

    // Longueur de réponse demandée par le lecteur (boutons Courte / Moyenne / Longue)
    const LONGUEURS = {
        courte:  { consigne: "Réponds TRÈS BRIÈVEMENT : 2 à 3 phrases maximum, va droit à l'essentiel, aucune introduction ni conclusion.", tokens: 200 },
        moyenne: { consigne: 'Réponds de façon MODÉRÉE : 1 à 2 paragraphes (environ 120 à 180 mots).', tokens: 500 },
        longue:  { consigne: 'Réponds de façon DÉTAILLÉE : 4 à 6 paragraphes développés, avec nuances, chiffres, contexte et mise en perspective.', tokens: 1500 }
    };
    const fmt = LONGUEURS[String(longueur || '').toLowerCase()] || LONGUEURS.moyenne;

    const lang    = langue || 'français';
    const sysMsg  =
`Tu es un expert analyste en télécommunications, numérique et économie algérienne.
Tu as lu et analysé cet article en détail.
Réponds aux questions du lecteur en te basant sur l'article ET tes connaissances complémentaires.
Sois précis, factuel, nuancé. Développe les arguments avec rigueur.
Réponds en ${lang}. ${fmt.consigne}
Respecte strictement cette longueur, même si le lecteur pose une question large.
N'utilise pas de mise en forme markdown (pas de **, pas de #).

=== ARTICLE ===
TITRE : ${String(titre || '').substring(0, 200)}

${String(contenu || '').substring(0, 4200)}
=== FIN ARTICLE ===`;

    const hist = Array.isArray(historique) ? historique.slice(-8) : [];
    const messages = [
        { role: 'system',  content: sysMsg },
        ...hist,
        { role: 'user',    content: String(message).trim().substring(0, 500) }
    ];

    const payload = JSON.stringify({
        model:       'ministral-8b-latest',
        messages,
        max_tokens:  fmt.tokens,
        temperature: 0.5
    });

    try {
        const data   = await callMistral(payload);
        const result = JSON.parse(data);
        if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse Mistral invalide');
        const reponse = result.choices?.[0]?.message?.content;
        if (!reponse) throw new Error('Réponse Mistral vide');
        res.json({ reponse });
    } catch (e) {
        console.error('[debat]', e.code || '', e.message);
        const reseau = MISTRAL_TRANSIENT.has(e.code);
        res.status(reseau ? 503 : 500).json({
            error: reseau
                ? "Service IA momentanément indisponible, réessayez dans un instant."
                : 'Erreur IA : ' + e.message
        });
    }
});

// Un seul article peut occuper la position 1 (Une principale) ou 2 (Une secondaire).
// Avant de publier un article épinglé, on retire ce même numéro de position de
// tout autre article qui le détenait, pour éviter les conflits d'affichage.
async function clearPositionConflicts(position, excludeFileName) {
    if (position !== '1' && position !== '2') return;
    // Rotation : nouvelle Une (1) -> l'ancienne Une passe en 2e position, l'ancien article de 2e position est libéré ;
    // nouvelle 2e position (2) -> l'ancien titulaire de la 2e position est libéré.
    const re1 = /^position:\s*1\s*$/m, re2 = /^position:\s*2\s*$/m;
    const transformer = (text) => {
        if (re2.test(text)) return text.replace(re2, 'position: ');
        if (position === '1' && re1.test(text)) return text.replace(re1, 'position: 2');
        return null;
    };

    if (isCloud) {
        const { data } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: 'articles' });
        for (const entry of data) {
            if (!entry.name.endsWith('.md') || entry.name === excludeFileName) continue;
            try {
                const { data: fileData } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: `articles/${entry.name}` });
                const text = Buffer.from(fileData.content, 'base64').toString('utf-8');
                const nouveau = transformer(text);
                if (nouveau !== null) await pushToGithub(`articles/${entry.name}`, nouveau, `Rotation des positions (${position})`);
            } catch (e) { console.warn(`clearPositionConflicts (cloud) ${entry.name}:`, e.message); }
        }
    } else {
        const files = await fs.readdir('articles');
        for (const f of files.filter(f => f.endsWith('.md') && f !== excludeFileName)) {
            const filePath = path.join('articles', f);
            const text = await fs.readFile(filePath, 'utf-8');
            const nouveau = transformer(text);
            if (nouveau !== null) await fs.writeFile(filePath, nouveau);
        }
    }
}

app.post('/api/create-article', upload, async (req, res) => {
    try {
        const { id, titre, categorie, date, heure, extrait, tags, contenu, video, type, source, position, mediaPriority } = req.body;
        let fileName = (id && id !== "null") ? `${id}.md` : `${Date.now()}.md`;
        let tagsFormatted = "";
        if (tags) tagsFormatted = tags.split(',').map(t => t.trim().replace(/"/g, '')).filter(t => t).map(t => `"${t}"`).join(', ');

        let imagePath = "";
        if (req.files && req.files.image) {
            imagePath = isCloud ? `images/${Date.now()}-${req.files.image[0].originalname}` : `images/${req.files.image[0].filename}`;
        } else {
            imagePath = req.body.existingImage || "";
        }

        let pdfPath = req.body.existingPdf || "";
        if (req.files && req.files.pdf) pdfPath = isCloud ? `documents/${Date.now()}-${req.files.pdf[0].originalname}` : `documents/${req.files.pdf[0].filename}`;

        const frontMatter = `---
titre: "${titre.replace(/"/g, '\\"')}"
categorie: ${categorie}
date: ${date}
heure: ${heure}
image: "${imagePath}"
pdf: "${pdfPath}"
video: "${video || ''}"
source: "${(source || '').replace(/"/g, '\\"')}"
extrait: "${extrait.replace(/"/g, '\\"')}"
tags: [${tagsFormatted}]
type: ${type || ''}
position: ${position || ''}
interactif: "${req.body.interactif || ''}"\naretenir: "${(req.body.aretenir || '').replace(/"/g, '\\"')}"\nmediaPriority: ${mediaPriority || 'video'}
---

${contenu}
`;

        if (position === '1' || position === '2') await clearPositionConflicts(position, fileName);

        if (isCloud) {
            if (req.files && req.files.image) await pushToGithub(imagePath, req.files.image[0].buffer, "Upload image", true);
            if (req.files && req.files.pdf) await pushToGithub(pdfPath, req.files.pdf[0].buffer, "Upload PDF", true);
            await pushToGithub(`articles/${fileName}`, frontMatter, `MAJ Article: ${titre}`);
            res.json({ success: true, message: "Enregistré sur GitHub" });
        } else {
            await fs.writeFile(path.join('articles', fileName), frontMatter);
            // Finition obligatoire (2026-12-11) : illustration si l'article n'a pas d'image (sinon le site affiche le logo), « À retenir » unique.
            // La carte interactive est lancée ensuite en arrière-plan (plusieurs minutes) puis la liste est régénérée.
            try {
                const finition = path.join(__dirname, 'scripts', 'brouillons', 'finition.py');
                const lancer = (args) => new Promise(ok => _execFile('python', [finition, ...args], { env: { ...process.env, PYTHONUTF8: '1' }, timeout: 900000, windowsHide: true }, (err, so) => { if (err) console.warn('[finition]', String(so || err.message).slice(0, 200)); ok(); }));
                await lancer([fileName.replace(/\.md$/, ''), '--sans-interactif']);
                lancer([fileName.replace(/\.md$/, '')]).then(async () => { try { await generateArticlesList(); await regenerateArticlesJson(); } catch (e) { console.warn('[finition] régénération :', e.message); } });
            } catch (e) { console.warn('[finition]', e.message); }
            await generateArticlesList();
            await regenerateArticlesJson();
            res.json({ success: true, message: "Enregistré localement" });
        }
    } catch (e) { console.error("Erreur API:", e); res.status(500).json({ message: e.message }); }
});

// ── QUESTIONS À L'ARTICLE — relais vers article-interactif (Flask) ──
// La carte publiée dans interactifs/ interroge /api/ask. Le moteur (chaîne IA
// + recherche de lectures complémentaires) vit dans l'application Flask : on
// relaie plutôt que de le dupliquer. Si elle est éteinte, la carte bascule
// toute seule sur sa recherche de passages intégrée.
const ARTICLE_INTERACTIF_URL = process.env.ARTICLE_INTERACTIF_URL || 'http://localhost:5000';

app.post('/api/ask', express.json({ limit: '4mb' }), async (req, res) => {
    try {
        const r = await fetch(`${ARTICLE_INTERACTIF_URL}/api/ask`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(req.body || {}),
            signal: AbortSignal.timeout(30000)
        });
        const data = await r.json();
        res.status(r.status).json(data);
    } catch (e) {
        console.warn('/api/ask : article-interactif injoignable —', e.message);
        res.status(503).json({ error: "Moteur de questions indisponible (lancez article-interactif)." });
    }
});

// ── VERSION INTERACTIVE — carte HTML autonome d'un article ──
// Reçoit le document complet produit par article-interactif (Flask) et
// l'enregistre dans interactifs/<id>.html. Le site l'affiche ensuite dans une
// iframe via le bouton « Version Interactive ».
app.post('/api/interactif', express.json({ limit: '12mb' }), async (req, res) => {
    try {
        const { id, html } = req.body || {};
        if (!id || !/^[A-Za-z0-9_-]+$/.test(String(id))) {
            return res.status(400).json({ message: "Identifiant d'article invalide." });
        }
        if (!html || typeof html !== 'string' || html.length < 50) {
            return res.status(400).json({ message: "Contenu HTML manquant." });
        }
        const rel = `interactifs/${id}.html`;
        if (isCloud) {
            await pushToGithub(rel, html, `Version interactive: ${id}`);
        } else {
            if (!fsSync.existsSync('interactifs')) fsSync.mkdirSync('interactifs', { recursive: true });
            await fs.writeFile(path.join('interactifs', `${id}.html`), html, 'utf-8');
        }
        res.json({ success: true, url: '/' + rel });
    } catch (e) {
        console.error("Erreur /api/interactif:", e);
        res.status(500).json({ message: e.message });
    }
});

// ── UPLOAD PHOTO INLINE — insertion dans le corps d'un article ──
// Reçoit un fichier image unique (champ "photo"), l'enregistre dans images/
// (disque en local, GitHub en cloud) et renvoie { url } prêt à insérer.
const inlineImgUpload = multer({
    storage: multer.memoryStorage(),
    limits: { fileSize: 12 * 1024 * 1024 }
}).single('photo');

app.post('/api/upload-inline-image', (req, res) => {
    inlineImgUpload(req, res, async (err) => {
        try {
            if (err) throw err;
            if (!req.file) return res.status(400).json({ message: "Aucune image reçue." });
            const ext = (path.extname(req.file.originalname) || '.jpg').toLowerCase();
            const safeExt = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.svg'].includes(ext) ? ext : '.jpg';
            const fileName = `inline-${Date.now()}-${Math.random().toString(36).slice(2, 8)}${safeExt}`;
            const imagePath = `images/${fileName}`;
            if (isCloud) {
                await pushToGithub(imagePath, req.file.buffer, "Upload photo inline", true);
            } else {
                if (!fsSync.existsSync('images')) fsSync.mkdirSync('images', { recursive: true });
                await fs.writeFile(path.join('images', fileName), req.file.buffer);
            }
            res.json({ success: true, url: '/' + imagePath });
        } catch (e) {
            console.error("Erreur upload-inline-image:", e);
            res.status(500).json({ message: e.message });
        }
    });
});

// ── UPLOAD VIDÉO INLINE — fichier collé/importé pour Illustration/Vidéo/Contenu ──
// Toujours en local (jamais pushToGithub) : *.mp4 est exclu du dépôt Git
// (.gitignore, fix erreur Cloudflare Pages 25 Mo) — un fichier poussé via l'API
// GitHub contournerait ce .gitignore et referait planter le déploiement.
// Utile pour la prévisualisation/le brouillon ; pour publier durablement,
// utiliser /video-downloader (pipeline de republication YouTube).
const inlineVideoUpload = multer({
    storage: multer.memoryStorage(),
    limits: { fileSize: 45 * 1024 * 1024 }
}).single('video');

app.post('/api/upload-inline-video', (req, res) => {
    inlineVideoUpload(req, res, async (err) => {
        try {
            if (err) throw err;
            if (!req.file) return res.status(400).json({ message: "Aucune vidéo reçue." });
            const ext = (path.extname(req.file.originalname) || '.mp4').toLowerCase();
            const safeExt = ['.mp4', '.webm', '.mov', '.m4v', '.avi', '.mkv', '.ogg'].includes(ext) ? ext : '.mp4';
            const fileName = `inline-${Date.now()}-${Math.random().toString(36).slice(2, 8)}${safeExt}`;
            if (!fsSync.existsSync('videos')) fsSync.mkdirSync('videos', { recursive: true });
            await fs.writeFile(path.join('videos', fileName), req.file.buffer);
            res.json({ success: true, url: '/videos/' + fileName, local: true });
        } catch (e) {
            console.error("Erreur upload-inline-video:", e);
            const msg = e.code === 'LIMIT_FILE_SIZE' ? 'Vidéo trop volumineuse (45 Mo max).' : e.message;
            res.status(500).json({ message: msg });
        }
    });
});


// ── DÉPLOIEMENT GITHUB CIBLÉ (Smart Ingest PRO) ─────────────────────────────
// Pousse UNIQUEMENT les fichiers d'un article (md, image, photos du corps, carte
// interactive) + les 3 listes régénérées, via un worktree temporaire basé sur
// origin/main : ni les JSON automatiques (veille, flash…), ni l'état local du
// dépôt ne sont touchés. Le site pages.dev se met à jour au push.
// cleanupLocal : après push, retire les copies locales (déploiement GitHub seul).
const { execFile: _execFile } = require('child_process');
const _gitRun = (args, cwd) => new Promise((resolve, reject) =>
    _execFile('git', ['-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', ...args],
        { cwd, maxBuffer: 64 * 1024 * 1024, timeout: 180000, windowsHide: true },
        (err, stdout, stderr) => err ? reject(new Error((stderr || err.message).toString().trim().slice(0, 400))) : resolve(stdout)));
let _deployGithubBusy = false;

app.post('/api/deploy-github', express.json(), async (req, res) => {
    if (isCloud) return res.status(403).json({ message: 'Indisponible en mode cloud.' });
    const { id, cleanupLocal, dryRun } = req.body || {};
    if (!id || !/^[A-Za-z0-9_-]+$/.test(String(id))) return res.status(400).json({ message: 'Identifiant invalide.' });
    if (_deployGithubBusy) return res.status(409).json({ message: 'Un déploiement GitHub est déjà en cours.' });
    _deployGithubBusy = true;
    const repo = __dirname;
    const tmp = path.join(os.tmpdir(), 'at-deploy-' + id + '-' + Date.now());
    let worktreeOk = false;
    try {
        const mdRel = `articles/${id}.md`;
        if (!fsSync.existsSync(path.join(repo, mdRel))) throw new Error('Article introuvable en local : ' + mdRel);
        const md = fsSync.readFileSync(path.join(repo, mdRel), 'utf-8');

        // Fichiers liés à l'article : image de tête, photos du corps, carte interactive.
        const rels = new Set([mdRel]);
        const fm = (k) => { const m = md.match(new RegExp(`^${k}:[ \t]*(.*)$`, 'm')); return m ? m[1].trim().replace(/^["']|["']$/g, '') : ''; };
        for (const v of [fm('image'), fm('pdf'), fm('interactif')]) if (v && !/^https?:/i.test(v)) rels.add(v.replace(/^\/+/, ''));
        for (const m of md.matchAll(/\/?(images\/[^\s)"'<>\]]+)/g)) rels.add(decodeURI(m[1]));
        const carte = `interactifs/${id}.html`;
        if (fsSync.existsSync(path.join(repo, carte))) rels.add(carte);
        const files = [...rels].filter(r => !r.includes('..') && /\.(md|html|png|jpe?g|gif|webp|avif|svg|pdf)$/i.test(r) && fsSync.existsSync(path.join(repo, r)));

        await _gitRun(['fetch', 'origin', 'main'], repo);
        await _gitRun(['worktree', 'add', '--detach', tmp, 'origin/main'], repo);
        worktreeOk = true;
        for (const r of files) {
            fsSync.mkdirSync(path.dirname(path.join(tmp, r)), { recursive: true });
            fsSync.copyFileSync(path.join(repo, r), path.join(tmp, r));
        }
        await generateArticlesList(tmp);
        await regenerateArticlesJson(tmp);
        await _gitRun(['add', '-A', '--', ...files, 'articles.json', 'articles-list.json', 'articles/list.json'], tmp);
        const titre = fm('titre') || id;
        await _gitRun(['-c', 'user.name=Algeria Tech', '-c', 'user.email=noreply@algeria-tech.pages.dev',
            'commit', '-m', `Smart Ingest PRO : ${titre}`], tmp);

        if (dryRun) return res.json({ success: true, dryRun: true, fichiers: files.length, liste: files });
        let pushed = false, lastErr = '';
        for (let i = 0; i < 4 && !pushed; i++) {
            try {
                await _gitRun(['push', 'origin', 'HEAD:main'], tmp); pushed = true;
            } catch (e) {
                lastErr = e.message;
                try { await _gitRun(['fetch', 'origin', 'main'], tmp); await _gitRun(['rebase', 'origin/main'], tmp); } catch (_) {}
            }
        }
        if (!pushed) throw new Error('Push GitHub impossible (réseau ?) : ' + lastErr);

        if (cleanupLocal) {
            for (const r of files) { try { fsSync.unlinkSync(path.join(repo, r)); } catch (_) {} }
            await generateArticlesList(); await regenerateArticlesJson();
        }
        res.json({ success: true, fichiers: files.length, nettoyageLocal: !!cleanupLocal });
    } catch (e) {
        console.error('Erreur /api/deploy-github:', e.message);
        res.status(500).json({ message: e.message });
    } finally {
        if (worktreeOk) { try { await _gitRun(['worktree', 'remove', '--force', tmp], repo); } catch (_) {} try { await _gitRun(['worktree', 'prune'], repo); } catch (_) {} }
        _deployGithubBusy = false;
    }
});

app.delete('/api/delete-article/:id', async (req, res) => {
    try {
        const id = req.params.id;
        if (isCloud) {
            const { data } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: `articles/${id}.md` });
            await octokit.repos.deleteFile({ owner: OWNER, repo: REPO, path: `articles/${id}.md`, message: `Suppr ${id}`, sha: data.sha });
        } else {
            await fs.unlink(path.join('articles', `${id}.md`));
            await generateArticlesList();
            await regenerateArticlesJson();
        }
        res.json({ success: true });
    } catch (e) { res.status(500).json({ message: "Erreur suppression" }); }
});

async function pushToGithub(filePath, content, message, isImg) {
    let sha;
    try { const { data } = await octokit.repos.getContent({ owner: OWNER, repo: REPO, path: filePath }); sha = data.sha; } catch (e) { sha = null; }
    await octokit.repos.createOrUpdateFileContents({
        owner: OWNER, repo: REPO, path: filePath, message,
        content: isImg ? content.toString('base64') : Buffer.from(content).toString('base64'),
        sha
    });
}

// ==========================================
// [VEILLE] LOGIQUE BACKEND (RSS + CRUD)
// ==========================================
const VEILLE_FILE = path.join(__dirname, 'veille_data.json');
if (!fsSync.existsSync(VEILLE_FILE)) fsSync.writeFileSync(VEILLE_FILE, JSON.stringify({ manual: [], feed: [], lastUpdated: new Date().toISOString() }));

function loadVeilleData() {
    try { return JSON.parse(fsSync.readFileSync(VEILLE_FILE, 'utf-8')); }
    catch(e) { return { manual: [], feed: [], lastUpdated: new Date().toISOString() }; }
}

function saveVeilleData(data) { fsSync.writeFileSync(VEILLE_FILE, JSON.stringify(data, null, 2)); }

function httpsGet(url) {
    return new Promise((resolve, reject) => {
        https.get(url, res => {
            let data = '';
            res.on('data', chunk => data += chunk);
            res.on('end', () => resolve(data));
        }).on('error', reject);
    });
}

const VEILLE_FEEDS = [
    // Algérie TIC — sources thématisées (pas de filtre)
    { url: 'https://lesenjeuxeco.dz/category/tic/feed/',                  label: 'Les Enjeux Eco',       skipFilter: true, browserUA: true },
    { url: 'https://www.algerie360.com/category/high-tech/feed/',         label: 'Algérie 360',          skipFilter: true },
    { url: 'https://itmag.dz/feed/',                                      label: 'ITMag DZ',             skipFilter: true, browserUA: true },
    { url: 'https://www.android-dz.com/feed.xml',                         label: 'Android DZ',           skipFilter: true },
    { url: 'https://www.ntic-dz.com/feed/',                               label: 'NTIC DZ',              skipFilter: true },
    { url: 'https://www.lesoirdalgerie.com/feed',                         label: 'Le Soir DZ',           skipFilter: true },
    { url: 'https://www.elmoudjahid.dz/fr/feed',                          label: 'El Moudjahid',         skipFilter: true },
    // Algérie — presse générale (filtre actif)
    { url: 'https://www.tsa-algerie.dz/feed/',                            label: 'TSA' },
    { url: 'https://www.indjazat.com/category/tic/feed/',                 label: 'Indjazat' },
    { url: 'https://algerie-eco.com/feed/',                               label: 'Algérie Eco' },
    { url: 'https://www.ecomnewsmed.com/location/algerie/feed/',          label: 'EcomNews Med' },
    // International TIC — spécialisées (pas de filtre)
    { url: 'https://www.silicon.fr/feed',                                 label: 'Silicon.fr',           skipFilter: true },
    { url: 'https://www.zdnet.fr/feed/',                                  label: 'ZDNet FR',             skipFilter: true },
    { url: 'https://www.lemonde.fr/pixels/rss_full.xml',                  label: 'Le Monde Pixels',      skipFilter: true },
    { url: 'https://www.wired.com/feed/rss',                              label: 'Wired',                skipFilter: true },
    { url: 'https://techcrunch.com/feed/',                                label: 'TechCrunch' },
];

const VEILLE_TECH_RE = new RegExp(
    '\\btic\\b|t[eé]l[eé]com|fibre\\b|\\bftth\\b|satellite|datacenter|data.?center' +
    '|\\bdjezzy\\b|\\booredoo\\b|\\bmobilis\\b|algérie.?télécom|algerie.?telecom' +
    '|\\b[2345]g\\b|\\blte\\b|t[eé]l[eé]phonie.?mobile|t[eé]l[eé]phonie.?fixe' +
    '|\\binternet\\b|haut.?d[eé]bit|\\bcloud\\b|\\biot\\b|bande.?passante' +
    '|cybers[eé]curit[eé]|s[eé]curit[eé].?informatique|\\bvpn\\b|\\brgpd\\b' +
    '|\\bstartup\\b|\\binnovation\\b|intelligence.?artificielle|\\bia\\b' +
    '|machine.?learning|transformation.?num[eé]rique|num[eé]risation|digitalisation' +
    '|\\barpce\\b|spectre.?de.?fr[eé]quences|\\bsmartphone\\b|objets.?connect[eé]s' +
    '|\\bnum[eé]rique\\b|\\bdigital\\b|\\btech\\b|\\binformatique\\b|\\bntic\\b',
    'i'
);

async function updateVeilleFeeds() {
    const data = loadVeilleData();
    const existingUrls = new Set([...data.feed.map(i => i.url), ...data.manual.map(i => i.url)]);
    // Fenêtre de fraîcheur : on n'ingère pas le backlog RSS trop ancien (certains flux exposent des années d'archives)
    const VEILLE_MAX_AGE_DAYS = 45;
    const cutoff = Date.now() - VEILLE_MAX_AGE_DAYS * 24 * 60 * 60 * 1000;
    const parser = new RssParser({
        timeout: 12000,
        headers: { 'User-Agent': 'AlgeriaTech-Bot/2.0' }
    });
    let newItems = [];

    for (const feedCfg of VEILLE_FEEDS) {
        try {
            const feedParser = feedCfg.browserUA
                ? new RssParser({
                    timeout: 20000,
                    headers: {
                        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AlgeriaTech-RevueBot/11.0',
                        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                        'Accept-Language': 'fr-FR,fr;q=0.9,en-US;q=0.8',
                        'Cache-Control': 'no-cache',
                        'Connection': 'keep-alive',
                    },
                    requestOptions: { rejectUnauthorized: false }
                  })
                : parser;
            const feed = await feedParser.parseURL(feedCfg.url);
            let count = 0;
            for (const item of (feed.items || []).slice(0, 30)) {
                if (!item.title || !item.link) continue;
                const text = (item.title + ' ' + (item.contentSnippet || item.summary || '')).slice(0, 500);
                if (!feedCfg.skipFilter && !VEILLE_TECH_RE.test(text)) continue;
                // Date fiable et récente requise (pas de fausse date « maintenant », pas de backlog ancien)
                const pub = new Date(item.pubDate || item.isoDate || '');
                if (isNaN(pub.getTime()) || pub.getTime() < cutoff) continue;
                if (!existingUrls.has(item.link)) {
                    existingUrls.add(item.link);
                    newItems.push({
                        id: Buffer.from(item.link).toString('base64').substring(0, 16),
                        title: item.title.trim(),
                        url: item.link,
                        tags: text.toLowerCase().includes('algeri') ? ['Algérie', 'Tech'] : ['Tech', 'Actualité'],
                        date: pub.toISOString(),
                        fetchedAt: new Date().toISOString(),
                        source: feedCfg.label || new URL(feedCfg.url).hostname.replace('www.', ''),
                        isManual: false
                    });
                    count++;
                }
            }
            console.log(`[VEILLE] ${feedCfg.label} → ${count} nouveaux`);
        } catch (e) { console.log(`[VEILLE] RSS échoué pour ${feedCfg.url}:`, e.message); }
    }

    data.feed = [...newItems, ...data.feed]
        .filter(i => { const t = new Date(i.date).getTime(); return !isNaN(t) && t >= cutoff; })
        .sort((a, b) => new Date(b.date) - new Date(a.date))
        .slice(0, 150);
    data.lastUpdated = new Date().toISOString();
    saveVeilleData(data);
    console.log('[VEILLE] Flux actualisés. Nouveautés:', newItems.length);
}

updateVeilleFeeds();
setInterval(updateVeilleFeeds, 4 * 60 * 60 * 1000);

// ── REVUE DE PRESSE — Génération automatique à 06h00 heure algérienne (UTC+1) ──
function msUntilNext6h() {
    const now = new Date();
    const next = new Date(now);
    next.setHours(6, 0, 0, 0);
    if (now >= next) next.setDate(next.getDate() + 1);
    return next - now;
}

function isRevueStale() {
    try {
        const revue = JSON.parse(fsSync.readFileSync(path.join(__dirname, 'revue_presse.json'), 'utf8'));
        if (!revue.lastUpdated) return true;
        return new Date(revue.lastUpdated).toDateString() !== new Date().toDateString();
    } catch (e) { return true; }
}

function genererRevuePresse() {
    if (!isRevueStale()) {
        console.log('[REVUE] Déjà à jour aujourd\'hui — génération ignorée.');
        return;
    }
    if (!process.env.MISTRAL_API_KEY) {
        console.warn('[REVUE] ⚠️  MISTRAL_API_KEY non définie — génération auto impossible.');
        return;
    }
    console.log('[REVUE] 📰 Génération de la revue de presse du jour...');
    const { spawn } = require('child_process');
    const child = spawn(process.execPath, ['generate_revue.js'], {
        cwd: __dirname,
        env: { ...process.env },
        stdio: 'inherit'
    });
    child.on('error', e => console.error('[REVUE] ❌ Erreur spawn:', e.message));
    child.on('exit', code => {
        if (code === 0) console.log('[REVUE] ✅ Revue du jour générée avec succès.');
        else console.error(`[REVUE] ❌ Génération échouée (exit code ${code})`);
    });
}

// Au démarrage : génère immédiatement si la revue est périmée (ex: redémarrage après 06h00)
genererRevuePresse();

// Schedule quotidien à 06h00 heure locale = heure algérienne (UTC+1, pas de changement d'heure)
const _msUntil6h = msUntilNext6h();
console.log(`[REVUE] ⏰ Prochaine génération dans ${Math.round(_msUntil6h / 3600000 * 10) / 10}h (06h00 Alger)`);
setTimeout(() => {
    genererRevuePresse();
    setInterval(genererRevuePresse, 24 * 60 * 60 * 1000);
}, _msUntil6h);

app.get('/api/veille', (req, res) => res.json(loadVeilleData()));

app.post('/api/veille', (req, res) => {
    const { title, url, tag } = req.body;
    if (!title || !url) return res.status(400).json({ error: 'Titre et URL requis' });
    const data = loadVeilleData();
    data.manual.push({ id: Date.now().toString(), title, url, tags: tag ? tag.split(',').map(t => t.trim()) : ['Manuel'], date: new Date().toISOString(), source: 'Ajout manuel', isManual: true });
    saveVeilleData(data); res.json({ success: true });
});

app.put('/api/veille/:id', (req, res) => {
    const { id } = req.params; const { title, url, tag } = req.body;
    const data = loadVeilleData();
    const idx = data.manual.findIndex(a => a.id === id);
    if (idx === -1) return res.status(404).json({ error: 'Non trouvé' });
    data.manual[idx] = { ...data.manual[idx], title, url, tags: tag ? tag.split(',').map(t => t.trim()) : data.manual[idx].tags };
    saveVeilleData(data); res.json({ success: true });
});

app.delete('/api/veille/:id', (req, res) => {
    const { id } = req.params;
    const data = loadVeilleData();
    data.manual = data.manual.filter(a => a.id !== id);
    saveVeilleData(data); res.json({ success: true });
});

// ==========================================
// [REVUE DE PRESSE] CRUD MANUEL (admin local uniquement — verrou 403 cloud ci-dessus)
// N'affecte en rien la génération auto (generate_revue.js / Mistral) : simples
// ajustements manuels sur le fichier déjà généré.
// ==========================================
const REVUE_FILE = path.join(__dirname, 'revue_presse.json');

function loadRevueDataFile() {
    return JSON.parse(fsSync.readFileSync(REVUE_FILE, 'utf-8'));
}

function saveRevueDataFile(data) { fsSync.writeFileSync(REVUE_FILE, JSON.stringify(data, null, 2)); }

app.post('/api/revue/article', (req, res) => {
    const { titre, url, source, categorie, pays } = req.body;
    if (!titre || !url) return res.status(400).json({ error: 'Titre et URL requis' });
    const data = loadRevueDataFile();
    data.articles.unshift({
        titre, url,
        resume: '', accroche: titre,
        source: source || 'Ajout manuel',
        logo: `https://www.google.com/s2/favicons?domain=${(() => { try { return new URL(url).hostname; } catch { return 'google.com'; } })()}&sz=32`,
        pays: pays === 'FR' ? 'FR' : 'DZ',
        categorie: categorie || 'Innovation',
        date: new Date().toISOString(),
        isManual: true
    });
    saveRevueDataFile(data);
    res.json({ success: true });
});

app.delete('/api/revue/article/:index', (req, res) => {
    const idx = parseInt(req.params.index, 10);
    const data = loadRevueDataFile();
    if (isNaN(idx) || idx < 0 || idx >= data.articles.length) return res.status(404).json({ error: 'Non trouvé' });
    data.articles.splice(idx, 1);
    saveRevueDataFile(data);
    res.json({ success: true });
});

app.put('/api/revue/tour-horizon', (req, res) => {
    const { titre, lead, corps } = req.body;
    if (!titre || !lead || !Array.isArray(corps)) return res.status(400).json({ error: 'titre, lead et corps (tableau) requis' });
    const data = loadRevueDataFile();
    data.syntheseArticle = {
        titre,
        dateline: (data.syntheseArticle && data.syntheseArticle.dateline) || `Alger, ${new Date().toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' })} (Algeria Tech)`,
        lead,
        corpsHtml: corps.filter(p => p && p.trim()).map(p => `<p>${p}</p>`)
    };
    saveRevueDataFile(data);
    res.json({ success: true });
});

// ── COMPARATEUR MOBILE — Import assisté d'offres (PDF/URL/texte → IA → ajout) ──
// Extraction fichier : réutilise /api/extract-communique (mêmes types acceptés).
// Extraction URL : réutilise /api/fetch-url. Ici uniquement structuration + écriture.
const COMPARATEUR_OFFERS_FILE = path.join(__dirname, 'comparateur_offers.json');

function loadComparateurOffers() {
    return JSON.parse(fsSync.readFileSync(COMPARATEUR_OFFERS_FILE, 'utf-8'));
}
function saveComparateurOffers(data) {
    fsSync.writeFileSync(COMPARATEUR_OFFERS_FILE, JSON.stringify(data, null, 2));
}
function _nextComparateurId(data, op) {
    const prefix = { mobilis: 'm', djezzy: 'd', ooredoo: 'o' }[op] || 'x';
    const nums = data
        .filter(o => o.op === op && typeof o.id === 'string' && o.id.startsWith(prefix))
        .map(o => parseInt(o.id.slice(prefix.length), 10))
        .filter(n => !isNaN(n));
    return prefix + ((nums.length ? Math.max(...nums) : 0) + 1);
}

// Structuration IA du texte brut (communiqué/grille tarifaire) → offres comparateur
// Retourne TOUJOURS un tableau : une grille tarifaire contient souvent plusieurs paliers.
async function structureOffersIA(rawText) {
    const prompt = `Tu es assistant pour Algeria Tech. On te fournit le texte brut d'un communiqué, d'une page web ou d'une grille tarifaire d'un opérateur télécom algérien (Mobilis, Djezzy ou Ooredoo).

Ce texte peut décrire UNE offre ou PLUSIEURS (paliers de recharge, gammes, forfaits). Extrais-les TOUTES.

Retourne UNIQUEMENT du JSON pur avec cette structure exacte :
{
  "offers": [
    {
      "op": "mobilis" | "djezzy" | "ooredoo" | "",
      "name": "nom commercial de l'offre",
      "type": "prepaid" | "postpaid" | "internet",
      "price": nombre (prix en DA),
      "data": nombre (volume data en Go, 0 si l'offre n'inclut pas de data),
      "validity": nombre (durée de validité en jours, 30 si non précisée),
      "calls": "description des appels inclus",
      "sms": "description des SMS inclus, ou chaîne vide",
      "intl": booléen (true si l'offre inclut de l'international),
      "extras": ["avantage 1", "avantage 2"],
      "link": "URL officielle de l'offre si présente dans le texte, sinon chaîne vide"
    }
  ]
}

Règles :
- Une ligne de grille tarifaire = une entrée du tableau "offers".
- Si une même offre existe en plusieurs paliers de prix, crée une entrée par palier et suffixe le nom par le prix (ex : "STUDENT CAMPUCE 1 600 DA").
- "op" doit être détecté depuis le texte (mentions explicites de Mobilis, Djezzy ou Ooredoo) ; si ambigu ou absent, laisse une chaîne vide.
- Ne fabrique aucun prix, volume ou avantage absent du texte source. "data": 0 si le palier n'inclut pas d'internet.
- "extras" : 2 à 5 éléments courts maximum par offre.
- Ignore les menus de navigation, mentions légales et liens de bas de page.

TEXTE SOURCE :
${rawText.substring(0, 12000)}`;

    const payload = JSON.stringify({
        model: 'ministral-8b-latest',
        messages: [{ role: 'user', content: prompt }],
        response_format: { type: 'json_object' },
        temperature: 0.2,
        max_tokens: 4000
    });

    const data = await callMistral(payload);
    const result = JSON.parse(data);
    if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse Mistral invalide');
    const parsed = JSON.parse(result.choices[0].message.content);
    // Tolérance : l'IA peut renvoyer un objet seul, un tableau nu ou {offers:[...]}
    const list = Array.isArray(parsed) ? parsed
               : Array.isArray(parsed.offers) ? parsed.offers
               : (parsed.name || parsed.price) ? [parsed] : [];
    return list.filter(o => o && (o.name || o.price));
}

// Normalise + valide une offre issue du formulaire ou du scraper
function normalizeComparateurOffer(b) {
    if (!['mobilis', 'djezzy', 'ooredoo'].includes(b.op)) return { error: 'opérateur invalide' };
    const name = String(b.name || '').trim();
    const price = Number(b.price) || 0;
    if (!name) return { error: 'nom manquant' };
    if (!price) return { error: 'prix manquant' };
    const type = ['prepaid', 'postpaid', 'internet'].includes(b.type) ? b.type : 'prepaid';
    return {
        offer: {
            op: b.op,
            name,
            type,
            // Onglet du comparateur : les offres 'internet' vivent dans la catégorie
            // 'internet', tout le reste dans 'mobile' (défaut implicite côté client).
            ...(type === 'internet' || b.cat === 'internet' ? { cat: 'internet' } : {}),
            price,
            data: Number(b.data) || 0,
            validity: Number(b.validity) || 30,
            dateAdded: new Date().toISOString().slice(0, 10),
            calls: b.calls || '',
            sms: b.sms || null,
            intl: !!b.intl,
            badge: b.badge || null,
            extras: Array.isArray(b.extras) ? b.extras.filter(Boolean) : [],
            link: b.link || ''
        }
    };
}

// Doublon = même opérateur + même nom (insensible casse/espaces), ou même op+prix+data
function isDuplicateOffer(existing, o) {
    const norm = s => String(s || '').toLowerCase().replace(/\s+/g, ' ').trim();
    return existing.some(e => e.op === o.op && (
        norm(e.name) === norm(o.name) ||
        (e.price === o.price && e.data === o.data && norm(e.name).slice(0, 12) === norm(o.name).slice(0, 12))
    ));
}

app.post('/api/comparateur/structure', express.json({ limit: '2mb' }), async (req, res) => {
    const rawText = (req.body && req.body.rawText || '').trim();
    if (!rawText) return res.status(400).json({ error: 'Texte requis' });
    try {
        const offers = await structureOffersIA(rawText);
        res.json({ offers });
    } catch (e) {
        console.error('[comparateur/structure]', e.code || '', e.message);
        res.status(500).json({ error: e.message || "Échec de l'analyse du texte" });
    }
});

// Ajout unitaire (compatibilité)
app.post('/api/comparateur/offer', express.json({ limit: '1mb' }), (req, res) => {
    const { offer, error } = normalizeComparateurOffer(req.body || {});
    if (error) return res.status(400).json({ error });
    const data = loadComparateurOffers();
    offer.id = _nextComparateurId(data, offer.op);
    data.push(offer);
    saveComparateurOffers(data);
    res.json({ success: true, offer });
});

// Ajout par lot : { offers: [ {...}, {...} ] } → { added:[], skipped:[{name,reason}] }
// Une seule écriture disque, doublons ignorés (rapport renvoyé au client).
app.post('/api/comparateur/offers', express.json({ limit: '4mb' }), (req, res) => {
    const list = (req.body && req.body.offers) || [];
    if (!Array.isArray(list) || !list.length) return res.status(400).json({ error: 'Aucune offre reçue' });
    if (list.length > 60) return res.status(400).json({ error: 'Trop d\'offres en une fois (max 60)' });

    const data = loadComparateurOffers();
    const added = [], skipped = [];

    for (const raw of list) {
        const { offer, error } = normalizeComparateurOffer(raw || {});
        if (error) { skipped.push({ name: (raw && raw.name) || '(sans nom)', reason: error }); continue; }
        if (isDuplicateOffer(data, offer)) { skipped.push({ name: offer.name, reason: 'déjà présente' }); continue; }
        offer.id = _nextComparateurId(data, offer.op);
        data.push(offer);
        added.push(offer);
    }

    if (added.length) saveComparateurOffers(data);
    res.json({ success: true, added, skipped });
});

// ── Veille automatique (scrape-offres.js) : file d'attente de nouveautés ─────
const COMPARATEUR_PENDING_FILE = path.join(__dirname, 'comparateur_pending.json');

app.get('/api/comparateur/pending', (req, res) => {
    try {
        if (!fsSync.existsSync(COMPARATEUR_PENDING_FILE)) return res.json({ detected: [], changed: [], sources: [] });
        res.json(JSON.parse(fsSync.readFileSync(COMPARATEUR_PENDING_FILE, 'utf-8')));
    } catch (e) {
        res.status(500).json({ error: 'Fichier de veille illisible' });
    }
});

// Retire de la file les offres traitées (publiées ou écartées). { names: [...] }
app.post('/api/comparateur/pending/clear', express.json({ limit: '1mb' }), (req, res) => {
    if (!fsSync.existsSync(COMPARATEUR_PENDING_FILE)) return res.json({ success: true, remaining: 0 });
    const names = (req.body && req.body.names) || null;
    const norm = s => String(s || '').toLowerCase().replace(/\s+/g, ' ').trim();
    const data = JSON.parse(fsSync.readFileSync(COMPARATEUR_PENDING_FILE, 'utf-8'));
    data.detected = names
        ? (data.detected || []).filter(o => !names.map(norm).includes(norm(o.name)))
        : [];
    fsSync.writeFileSync(COMPARATEUR_PENDING_FILE, JSON.stringify(data, null, 2));
    res.json({ success: true, remaining: data.detected.length });
});

// ── Cotation Officielle Banque d'Algérie — Scraper PDF ───────────────────────
// URL pattern : https://www.bank-of-algeria.dz/stoodroa/{YYYY}/{MM}/cotation-commerciale-{N}.pdf
// N est un compteur mensuel (jours ouvrables). On tente N+1, N+2 puis recule si besoin.
// ─────────────────────────────────────────────────────────────────────────────
let _boaCache = {
    rates: null, pdfNum: null, pdfUrl: null, pdfDate: null, fetchedAt: 0, cacheMonth: null
};

// Devises BOA connues (dans l'ordre du PDF)
const BOA_ISO_LIST = ['USD','EUR','GBP','JPY','CNY','CHF','CAD','DKK','SEK','NOK','AED','SAR','KWD','TND','MAD','LYD','MRU','SDR'];

function parseBOAText(rawText) {
    // Le PDF BOA est extrait en colonnes séparées :
    //   [BASE] [ISO codes] [Noms] [COURS ACHAT x N] [COURS VENTE x N]
    // Les taux ont 4 decimales (ex: 133.3211). Les entiers (1, 100) et dates sont exclus.

    const text = rawText
        .replace(/\r\n|\r/g, '\n')
        .replace(/,/g, '.');

    // 1. Codes ISO presents dans le doc, dans l'ordre d'apparition
    const ISO_RE = /\b(USD|EUR|GBP|JPY|CNY|CHF|CAD|DKK|SEK|NOK|AED|SAR|KWD|TND|MAD|LYD|MRU|SDR)\b/g;
    const seen = new Set();
    const isoInDoc = [];
    for (const m of text.matchAll(ISO_RE)) {
        if (!seen.has(m[1])) { seen.add(m[1]); isoInDoc.push(m[1]); }
    }
    if (isoInDoc.length < 4) return null;

    // 2. Taux de change : >= 3 decimales, valeur > 1.5
    //    Exclut naturellement les entiers (1, 100), annees (2026), etc.
    const rateNums = [...text.matchAll(/\b(\d{1,4}\.\d{3,6})\b/g)]
        .map(m => parseFloat(m[1]))
        .filter(n => n > 1.5);

    // Structure : N achats puis N ventes (2*N total)
    const N = isoInDoc.length;
    if (rateNums.length < N * 2) return null;

    // Prendre les 2*N dernieres valeurs
    const tail   = rateNums.slice(-N * 2);
    const achats = tail.slice(0, N);
    const ventes = tail.slice(N);

    const rates = {};
    for (let i = 0; i < isoInDoc.length; i++) {
        const code = isoInDoc[i];
        if (achats[i] != null && ventes[i] != null) {
            rates[code] = { buy: +achats[i].toFixed(2), sell: +ventes[i].toFixed(2) };
        }
    }

    return Object.keys(rates).length >= 4 ? rates : null;
}

// Jours ouvrés algériens (week-end = ven + sam) du 1er du mois à aujourd'hui
function estimateBOAPdfN(d) {
    let count = 0;
    const cur = new Date(d.getFullYear(), d.getMonth(), 1);
    const end = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    while (cur <= end) {
        const dow = cur.getDay(); // 0=dim, 5=ven, 6=sam
        if (dow !== 5 && dow !== 6) count++;
        cur.setDate(cur.getDate() + 1);
    }
    // Léger facteur de correction : jours fériés algériens réduisent le N réel
    return Math.max(1, Math.floor(count * 0.80));
}

async function fetchBOAPdf(yyyy, mm, n) {
    const url = `https://www.bank-of-algeria.dz/stoodroa/${yyyy}/${mm}/cotation-commerciale-${n}.pdf`;
    const resp = await fetch(url, {
        signal: AbortSignal.timeout(5000),
        headers: { 'User-Agent': 'Mozilla/5.0 (compatible; AlgeriaTech/2.0)' }
    });
    if (!resp.ok) return null;
    const buf    = Buffer.from(await resp.arrayBuffer());
    const parsed = await pdfParse(buf);
    const rates  = parseBOAText(parsed.text);
    if (!rates) return null;
    // Format numérique DD/MM/YYYY ou DD.MM.YYYY
    let pdfDate = null;
    const dm = parsed.text.match(/(\d{2})[\/.](\d{2})[\/.](\d{4})/);
    if (dm) {
        pdfDate = `${dm[1]}/${dm[2]}/${dm[3]}`;
    } else {
        // Format littéral "22 Juin 2026" (PDF BOA en français)
        const MOIS = ['Janvier','Février','Mars','Avril','Mai','Juin',
                      'Juillet','Août','Septembre','Octobre','Novembre','Décembre'];
        const lm = parsed.text.match(/(\d{1,2})\s+(Janvier|F[eé]vrier|Mars|Avril|Mai|Juin|Juillet|Ao[uû]t|Septembre|Octobre|Novembre|D[eé]cembre)\s+(\d{4})/i);
        if (lm) {
            const mIdx = String(MOIS.findIndex(m => m.toLowerCase().startsWith(lm[2].toLowerCase().substring(0,3))) + 1).padStart(2,'0');
            pdfDate = `${String(lm[1]).padStart(2,'0')}/${mIdx}/${lm[3]}`;
        }
    }
    return { rates, pdfDate, pdfUrl: url };
}

app.get('/api/dzd-rates', async (req, res) => {
    const now  = Date.now();
    const d    = new Date();
    const yyyy = d.getFullYear();
    const mm   = String(d.getMonth() + 1).padStart(2, '0');
    const curMonth = `${yyyy}-${mm}`;

    // Cache valide 1 heure
    if (_boaCache.rates && now - _boaCache.fetchedAt < 3_600_000) {
        return res.json({ ..._boaCache, cached: true });
    }

    // Estimer le N courant
    const estimated = _boaCache.cacheMonth === curMonth && _boaCache.pdfNum
        ? _boaCache.pdfNum + 3          // chercher d'abord 3 au-dessus du dernier connu
        : estimateBOAPdfN(d) + 3;       // premier lancement : estimation jours ouvrés

    // Séquence décroissante : de estimated jusqu'à 1 (s'arrête au premier PDF valide)
    let found = null;
    for (let n = Math.min(estimated, 28); n >= 1; n--) {
        try {
            found = await fetchBOAPdf(yyyy, mm, n);
            if (found) { found.pdfNum = n; break; }
        } catch (_) { /* timeout ou réseau → continuer */ }
    }

    // Dernier recours : mois précédent (si tout le mois courant est vide, ex: 1er du mois)
    if (!found) {
        const prevDate = new Date(d.getFullYear(), d.getMonth() - 1, 15);
        const py = prevDate.getFullYear();
        const pm = String(prevDate.getMonth() + 1).padStart(2, '0');
        for (let n = 25; n >= 1; n--) {
            try {
                found = await fetchBOAPdf(py, pm, n);
                if (found) { found.pdfNum = n; break; }
            } catch (_) { /* continue */ }
        }
    }

    if (found) {
        _boaCache = {
            rates:      found.rates,
            pdfNum:     found.pdfNum,
            pdfUrl:     found.pdfUrl,
            pdfDate:    found.pdfDate,
            fetchedAt:  now,
            cacheMonth: curMonth,
        };
        console.log(`[BOA] ✅ cotation-commerciale-${found.pdfNum}.pdf · ${found.pdfDate || '?'} · ${Object.keys(found.rates).length} devises`);
        return res.json({ ..._boaCache, cached: false });
    }

    if (_boaCache.rates) {
        console.warn('[BOA] ⚠️ Aucun PDF trouvé — cache périmé renvoyé');
        return res.json({ ..._boaCache, cached: true, stale: true });
    }

    res.status(503).json({ error: 'PDF Banque d\'Algérie inaccessible' });
});
// ── FIN Cotation BOA ──────────────────────────────────────────────────────────

app.get('/health', (req, res) => res.json({ status: 'ok', uptime: process.uptime(), timestamp: new Date().toISOString() }));

// ── API fonds d'écran ─────────────────────────────────────────────────────────
app.get('/api/backgrounds/:theme', (req, res) => {
    const theme = req.params.theme.replace(/[^a-z0-9_-]/gi, '');
    const dir = path.join(__dirname, 'public', 'backgrounds', theme);
    if (!fsSync.existsSync(dir)) return res.json({ images: [] });
    const exts = ['.jpg','.jpeg','.png','.webp','.avif'];
    const images = fsSync.readdirSync(dir).filter(f => exts.includes(path.extname(f).toLowerCase())).sort();
    res.json({ images });
});

// ═══════════════════════════════════════════════════════════════════════════════
// ═══════════════════════════════════════════════════════════════════════════════
// GÉNÉRATEUR D'INFOGRAPHIES PREMIUM — POST /api/generate
// Crée un dossier multi-fichiers dans infographies/ (qualité blueprint)
// + met à jour interactifs-list.json automatiquement
// ═══════════════════════════════════════════════════════════════════════════════
const { buildInfographie } = require('./generator/infographie-builder');
const genUpload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 30 * 1024 * 1024 } }).single('file');

app.post('/api/generate', (req, res) => {
    genUpload(req, res, async (err) => {
        if (err) return res.status(400).json({ error: 'Upload: ' + err.message });
        if (!req.file) return res.status(400).json({ error: 'Aucun fichier reçu' });
        try {
            const text = await extractText(req.file.buffer, req.file.originalname);
            const type          = req.body.type          || 'auto';
            const animType      = req.body.animationType  || '';
            const bgTheme       = req.body.bgTheme        || 'none';
            const bgImage       = req.body.bgImage        || 'none';
            const slideTemplate = req.body.slideTemplate  || 'none';
            const data = analyseDoc(text, type, req.file.originalname);

            // Construction de l'infographie premium multi-fichiers
            const result = await buildInfographie(data, { type, animType, bgTheme, bgImage, slideTemplate });

            console.log(`[generate] ✓ Infographie créée : ${result.url}`);
            res.json({
                url:   result.url,
                slug:  result.slug,
                title: result.title,
                path:  result.path
            });
        } catch(e) {
            console.error('[generate]', e.message, e.stack);
            res.status(500).json({ error: e.message });
        }
    });
});

// ── Extraction texte ──────────────────────────────────────────────────────────
async function extractText(buf, filename) {
    const ext = path.extname(filename).toLowerCase();
    if (ext === '.pdf') {
        const r = await pdfParse(buf); return r.text || '';
    }
    if (ext === '.docx') {
        try {
            const r = await mammoth.extractRawText({ buffer: buf }); return r.value || '';
        } catch (e) {
            throw new Error("Fichier .docx illisible ou corrompu. Vérifiez le fichier ou réenregistrez-le depuis Word.");
        }
    }
    if (ext === '.doc') {
        /* Mammoth ne lit que le format .docx (zip) — l'ancien format binaire .doc
           (OLE), encore courant pour les documents en arabe, nécessite word-extractor. */
        try {
            const extractor = new WordExtractor();
            const doc = await extractor.extract(buf);
            return doc.getBody() || '';
        } catch (e) {
            throw new Error("Fichier .doc illisible ou corrompu. Vérifiez le fichier ou réenregistrez-le au format .docx depuis Word.");
        }
    }
    if (ext === '.pptx' || ext === '.ppt') {
        try {
            const zip = new AdmZip(buf); let txt = '';
            zip.getEntries().forEach(e => {
                if (/ppt\/slides\/slide\d+\.xml$/.test(e.entryName)) {
                    const xml = e.getData().toString('utf-8');
                    txt += (xml.match(/<a:t(?:\s[^>]*)?>([^<]*)<\/a:t>/g)||[])
                               .map(m => m.replace(/<[^>]+>/g,'')).filter(Boolean).join(' ') + '\n';
                }
            });
            return txt;
        } catch(e) { return ''; }
    }
    return buf.toString('utf-8');
}

// ── Analyse du texte → données structurées ────────────────────────────────────
function analyseDoc(text, type, filename) {
    const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
    const dtype = type === 'auto' ? detectType(text) : type;

    return {
        title:     findTitle(lines, filename),
        subtitle:  findSubtitle(lines, findTitle(lines, filename)),
        date:      findDate(text),
        source:    fixEncoding(path.basename(filename, path.extname(filename)).replace(/[-_]/g,' ')),
        docType:   dtype,
        typeLabel: { telecom:'Télécommunications', startup:'Startups & Innovation',
                     rapport:'Rapport Officiel', presse:'Article de Presse' }[dtype] || 'Document',
        stats:     extractStats(text),
        keyPoints: extractPoints(lines),
        sections:  extractSections(lines),
        chartData: buildSeries(text)
    };
}

function detectType(t) {
    const lo = t.toLowerCase();
    const sc = k => (lo.split(k).length - 1);
    return ['telecom','startup','rapport','presse'].sort((a,b) =>
        ({telecom:sc('mobile')+sc('télécom')+sc('abonné')+sc('arpce')+sc('réseau')+sc('4g'),
          startup:sc('startup')+sc('levée')+sc('incubat')+sc('invest')+sc('pitch'),
          rapport:sc('rapport')+sc('bilan')+sc('résultat')+sc('chiffre')+sc('exercice'),
          presse: sc('selon')+sc('déclaré')+sc('annonce')+sc('communiqué')+sc('source')}[b]-
         {telecom:sc('mobile')+sc('télécom')+sc('abonné')+sc('arpce')+sc('réseau')+sc('4g'),
          startup:sc('startup')+sc('levée')+sc('incubat')+sc('invest')+sc('pitch'),
          rapport:sc('rapport')+sc('bilan')+sc('résultat')+sc('chiffre')+sc('exercice'),
          presse: sc('selon')+sc('déclaré')+sc('annonce')+sc('communiqué')+sc('source')}[a]))[0];
}

function fixEncoding(s) {
    // Repair Latin-1 mojibake from filenames with UTF-8 accented chars
    try {
        const fixed = Buffer.from(s, 'latin1').toString('utf8');
        // Only use if it looks better (no replacement chars)
        return fixed.includes(' ') ? s : fixed;
    } catch { return s; }
}

function findTitle(lines, fn) {
    // Boilerplate to skip (Algerian administrative headers + contact info)
    const BOILER = /^(REPUBLIQUE|AUTORITE|MINISTERE|POSTE\s|COMMUNICATIONS?\s+ELECTRONIQUES?|REGULATION|ARPCE|ARPT|CONSEIL\s|MINISTRE|HAUT\s+COMMISSARIAT|AGENCE\s+NATIONALE|SECRETARIAT)/i;
    const SKIP   = line =>
        BOILER.test(line) ||
        /^\d{1,4}[.,):\s]/.test(line)  ||  // street/numbered lines  "01, Rue…"
        /@/.test(line)                  ||  // email
        /^www\.|https?:\/\//i.test(line)||  // URL
        /^[\+\d\s\-\/()]{8,}$/.test(line)  ||  // phone number or address code
        /^page\s/i.test(line)           ||
        line.length <= 3;
    // Preferred keywords signalling the real report title — must look like a title
    // (all-caps OR starts with the keyword)
    const PREFER_KW = /OBSERVATOIRE|RAPPORT\s+|MARCH[EÉ]\s+DE|[EÉ]TUDE\s+|BILAN\s+|ENQU[EÊ]TE\s+|NOTE\s+DE\s|TABLEAU\s+DE\s+BORD|SYNTH[EÈ]SE\s|MONITOR/i;
    const isTitle   = l => l.length > 8 && (
        l.trim() === l.trim().toUpperCase() ||          // ALL CAPS
        /^(OBSERVATOIRE|RAPPORT|MARCH|[EÉ]TUDE|BILAN|ENQU|NOTE\s+DE|TABLEAU|SYNTH|MONITOR)/i.test(l.trim())
    );

    // Pass 1 — preferred keyword + title-like structure in first 80 lines
    for (const l of lines.slice(0, 80)) {
        if (!SKIP(l) && l.length < 150 && PREFER_KW.test(l) && isTitle(l)) return l.trim();
    }
    // Pass 2 — first clean non-boilerplate sentence in first 30 lines
    //          merge consecutive short lines that form a single title (split by PDF layout)
    let candidate = '', candidateLen = 0;
    for (const l of lines.slice(0, 30)) {
        if (SKIP(l)) { if (candidate) break; continue; }
        if (candidate) {
            // merge if both parts together still look like a title
            const merged = candidate + ' ' + l.trim();
            if (merged.length < 130) { candidate = merged; candidateLen++; }
            if (candidateLen >= 2) break; // max 2 parts
        } else {
            candidate = l.trim();
            candidateLen = 1;
            if (l.trim().length >= 20) break; // long enough on its own
        }
    }
    if (candidate) return candidate;
    // Fallback — filename (repair potential UTF-8/Latin-1 mojibake)
    const raw = path.basename(fn, path.extname(fn)).replace(/[-_]/g, ' ');
    return fixEncoding(raw);
}
function findSubtitle(lines, title) {
    const BOILER = /^(REPUBLIQUE|AUTORITE|MINISTERE|POSTE\s|ARPCE|ARPT)/i;
    for (const l of lines.slice(0, 50)) {
        const lt = l.trim();
        if (!lt || lt === title) continue;
        if (lt.length > 12 && lt.length < 160
            && !BOILER.test(lt)
            && !/@/.test(lt)
            && !/^www\.|https?:\/\//i.test(lt)
            && !/^\d{1,4}[.,):\s]/.test(lt)
            && !/^[\+\d\s\-\/()]{8,}$/.test(lt)
            && !/^page\s/i.test(lt)) return lt;
    }
    return '';
}
function findDate(text) {
    const m = text.match(/T[1-4]\s*20\d{2}/) || text.match(/\b(20\d{2})\b/);
    return m ? m[0] : new Date().getFullYear().toString();
}

function extractStats(text) {
    const stats = [], seen = new Set();
    const push = (label, value, numericValue, unit, icon, trend) => {
        const k = `${Math.round(numericValue)}-${unit}`;
        if (seen.has(k) || numericValue <= 0) return;
        seen.add(k);
        stats.push({ label: label.substring(0,30), value, numericValue, unit, icon: icon||'📊', trend: trend||null });
    };

    // 1. Label + large number on same line: "Abonnés ADSL 2 204 319"
    for (const m of text.matchAll(/([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\/\(\)]{4,38}?)\s{1,3}(\d{1,3}(?:[\s]\d{3})+)(?!\s*\d)/g)) {
        if (stats.length >= 6) break;
        const n = num(m[2]); if (n < 1000) continue;
        const lbl = m[1].trim().replace(/\s+/g,' ');
        const icon = /abonn|client|util|user/i.test(lbl)?'👥':/trafic|data|bande/i.test(lbl)?'📶':/revenu|chiffre|million/i.test(lbl)?'💰':'📊';
        push(cap(lbl), fmtNum(n), n, n>1e6?'abonnés':n>1e5?'k':'', icon, null);
    }

    // 2. "X,XX millions d'abonnés" or "X millions de Y"
    for (const m of text.matchAll(/(\d+[,.]\d+)\s*millions?\s+d[''e]?\s*([\w\séèêà]{2,25})/gi)) {
        if (stats.length >= 6) break;
        const n = num(m[1]); if (!n) continue;
        push(cap(m[2].trim()), m[1].replace(',','.')+' M', n, 'Millions', '👥', null);
    }

    // 3. Explicit percentages with context label
    for (const m of text.matchAll(/(\d+[,.]\d+)\s*%\s*(?:du\s+|de\s+|des\s+)?([\w\séèêàâùûîôÀ-ÿ]{4,40})?/g)) {
        if (stats.length >= 6) break;
        const v = num(m[1]); if (v < 0.1 || v > 100) continue;
        const lbl = m[2] ? m[2].trim().replace(/\s+/g,' ') : 'Taux';
        if (lbl.length < 3) continue;
        push(cap(lbl), m[1]+'%', v, '%', v>50?'📈':'📉', `${m[1]}%`);
    }

    // 4. Gbps / Tbps bandwidth
    for (const m of text.matchAll(/(\d[\d\s]*[,.]\d+|\d{3,})\s*(Gbps|Tbps|Mbps)/gi)) {
        if (stats.length >= 6) break;
        const n = num(m[1]); if (!n) continue;
        push('Bande passante', m[1].trim()+' '+m[2], n, m[2].toUpperCase(), '📶', null);
    }

    // 5. Fallback: any number > 10000 preceded/followed by label keyword
    if (stats.length < 3) {
        for (const m of text.matchAll(/(abonnés?|clients?|utilisateurs?|emplois?|startups?|entreprises?)\s+(\d[\d\s]{3,})/gi)) {
            if (stats.length >= 5) break;
            const n = num(m[2]); if (n < 100) continue;
            push(cap(m[1]), fmtNum(n), n, '', '📊', null);
        }
    }

    return stats;
}

function fmtNum(n) {
    if (n >= 1e6)  return (n/1e6).toFixed(2).replace('.',',') + ' M';
    if (n >= 1000) return Math.round(n).toLocaleString('fr-FR');
    return String(n);
}

function extractPoints(lines) {
    const pts = [];
    const seen = new Set();

    // Filtre qualité : longueur, unicité, pas de contenu TOC/boilerplate
    const BOIL = /^(republique|autorite|ministere|poste\s|arpce|arpt|sommaire|table des|liste des|chapitre|annexe|figure\s|tableau\s\d|page\s\d)/i;
    const isTOC = l => /\.{4,}\s*\d+\s*$/.test(l); // "Titre ............... 4"
    const add = (s) => {
        const t = s.trim().replace(/\s+/g, ' ');
        if (t.length < 35 || t.length > 300) return;
        if (BOIL.test(t)) return;
        if (isTOC(t)) return;
        const key = t.substring(0, 45).toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        pts.push(t);
    };

    // ── Passe 1 : listes à puces / numérotées (contenu structuré)
    const bRe = /^[-•·▪▸➤✓✔►*►◆◇]\s+(.+)/;
    const nRe = /^\d+[.)]\s+(.{30,})/;
    for (const l of lines) {
        if (pts.length >= 8) break;
        const b = l.match(bRe), n = l.match(nRe);
        if (b && b[1].length > 35) add(b[1]);
        else if (n) add(n[1]);
    }

    // ── Passe 2 : phrases analytiques avec chiffres + vocabulaire sectoriel
    const KW_TELECOM = /%|million|milliard|Mbps|Gbps|DA\b|abonné|opérateur|réseau|marché|parc|pénétration|ARPU|4G|5G|haut débit|accès|couverture/i;
    const KW_START   = /^(Le\s|La\s|Les\s|L'|Au\s|En\s|Sur\s|Avec\s|Pour\s|Dans\s|Cette\s|Ce\s|Un\s|Une\s|Il\s|Elle\s)/i;
    if (pts.length < 5) {
        for (const l of lines) {
            if (pts.length >= 8) break;
            if (l.length < 40 || l.length > 260) continue;
            if (/\d/.test(l) && KW_TELECOM.test(l) && KW_START.test(l.trim())) add(l);
        }
    }

    // ── Passe 3 : phrases avec données numériques significatives
    if (pts.length < 5) {
        for (const l of lines) {
            if (pts.length >= 8) break;
            if (l.length > 45 && l.length < 230 && /\d{4,}|[\d,]+\s*%/.test(l) && !/^\d{1,4}\s/.test(l.trim())) add(l);
        }
    }

    // ── Passe 4 : phrases de conclusion / synthèse institutionnelle
    if (pts.length < 3) {
        const CONCL = /^(En\s+(conclusion|résumé|synthèse)|Il\s+(ressort|convient|apparaît)|L'analyse\s|Cette\s+étude\s|Le\s+rapport\s+souligne|Les\s+résultats\s|On\s+(constate|observe|note)|La\s+tendance\s|Le\s+marché\s+(?:a\s+enregistré|affiche|présente|démontre|confirme))/i;
        for (const l of lines) {
            if (pts.length >= 7) break;
            if (l.length > 50 && l.length < 280 && CONCL.test(l.trim()) && !isTOC(l)) add(l);
        }
    }

    // ── Passe 5 : synthèse générative à partir des statistiques détectées
    // Si on a peu de points extraits, on génère des phrases analytiques à partir
    // des chiffres trouvés dans le texte
    if (pts.length < 3) {
        const numRe = /([A-ZÀ-ÿa-z][A-ZÀ-ÿa-z\s\/\-]{3,35}?)\s+(\d[\d\s]{2,}[\d])(?:\s*(millions?|milliards?|%|abonnés?|DA))?/g;
        const fullText = lines.join(' ');
        for (const m of fullText.matchAll(numRe)) {
            if (pts.length >= 7) break;
            const label = m[1].trim().replace(/\s+/g, ' ');
            const value = m[2].trim().replace(/\s+/g, ' ');
            const unit  = m[3] || '';
            if (label.length < 5 || label.length > 40) continue;
            if (BOIL.test(label)) continue;
            const synth = `L'indicateur « ${cap(label)} » ressort à ${value}${unit ? ' ' + unit : ''} pour la période analysée.`;
            add(synth);
        }
    }

    return [...new Set(pts)].slice(0, 8);
}

function extractSections(lines) {
    const secs = []; let ct = null, cb = [];
    const hRe = /^([A-ZÉÈÊÀÂÙÛÎÔ][A-ZÉÈÊÀÂÙÛÎÔA-Z\s]{2,48})$/;
    for (const l of lines) {
        if (l.length > 300) continue;
        if ((hRe.test(l) || (l.length < 60 && l.endsWith(':'))) && l.length > 4) {
            if (ct && cb.length) secs.push({ title: ct, body: cb.join(' ').substring(0,400) });
            ct = l.replace(/:$/,''); cb = [];
        } else if (ct) cb.push(l);
        if (secs.length >= 3) break;
    }
    if (ct && cb.length) secs.push({ title: ct, body: cb.join(' ').substring(0,400) });
    return secs.slice(0,3);
}

function buildSeries(text) {
    // Pattern 1: "T3 2024T4 2024T1 2025T2 2025T3 2025" (PDF chart axis labels concatenated)
    // Values appear BEFORE the axis labels in the text stream
    const concatIdx = text.search(/(T[1-4]\s*20\d{2}){3,}/);
    if (concatIdx >= 0) {
        const concatM = text.slice(concatIdx).match(/((?:T[1-4]\s*20\d{2}\s*){3,})/);
        if (concatM) {
            const lbls = [...concatM[1].matchAll(/T([1-4])\s*(20\d{2})/g)].map(m=>`T${m[1]}-${m[2]}`);
            // Values appear in the 600-char window before the axis labels
            const region = text.slice(Math.max(0, concatIdx - 600), concatIdx);
            // Extract all decimal numbers, filter out axis ticks (multiples of 10)
            const allVals = [...region.matchAll(/\b(\d+[,.]\d+)\b/g)]
                .map(m=>num(m[1])).filter(v=>v>0 && v%10 !== 0);
            // Take the last lbls.length values (data is closer to the axis labels than axis ticks)
            const vals = allVals.slice(-lbls.length);
            if (lbls.length >= 3 && vals.length >= 3) {
                return { labels:lbls.slice(0, vals.length), values:vals.slice(0, lbls.length), label:'Évolution trimestrielle (millions)', type:'line' };
            }
        }
    }

    // Pattern 2: "T1 : 45,2" or "T2 - 48.5" explicit format
    const qM = [...text.matchAll(/T([1-4])(?:\s*20\d{2})?\s*[:\-–]\s*(\d+[,.]\d+)/g)];
    if (qM.length >= 3) return { labels:qM.map(m=>`T${m[1]}`), values:qM.map(m=>num(m[2])), label:'Évolution trimestrielle', type:'bar' };

    // Pattern 3: "2021 - 42,1" yearly
    const yM = [...text.matchAll(/(20\d{2})\s*[:\-–]\s*(\d[\d,.']+)/g)];
    if (yM.length >= 3) return { labels:yM.map(m=>m[1]), values:yM.map(m=>num(m[2])), label:'Évolution annuelle', type:'bar' };

    // Pattern 4: ARPCE-style tables "Label text 2 204 319\nLabel2 2 045 253"
    const tableM = [...text.matchAll(/([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\s\/]{5,35}?)\s{1,3}(\d{1,3}(?:\s\d{3})+)/g)];
    if (tableM.length >= 3) {
        const rows = tableM.map(m=>({ label:m[1].trim().split(/\s+/).slice(-3).join(' '), value:num(m[2]) }))
                           .filter(r=>r.value>10000).slice(0,6);
        if (rows.length >= 3) return { labels:rows.map(r=>cap(r.label).substring(0,18)), values:rows.map(r=>r.value), label:'Répartition par catégorie', type:'bar' };
    }

    return { labels:[], values:[], label:'', type:'bar' };
}

function cap(s) { return s ? s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() : ''; }
function clean(s) { return s.replace(/\s/g,'').replace(',','.'); }
function num(s)   { return parseFloat(String(s).replace(/[\s']/g,'').replace(',','.')) || 0; }

// ── VIDEO DOWNLOADER ─────────────────────────────────────────────────────────
const { spawn } = require('child_process');
const os = require('os');

const YTDLP = 'C:\\Users\\Aps\\AppData\\Local\\Python\\pythoncore-3.14-64\\Scripts\\yt-dlp.exe';
// Lien stable maintenu par WinGet (survit aux mises à jour de version, contrairement
// à un chemin figé sur un dossier "ffmpeg-X.Y-full_build" qui change à chaque upgrade).
const FFMPEG_PATH = process.env.FFMPEG_PATH || 'C:\\Users\\Aps\\AppData\\Local\\Microsoft\\WinGet\\Links\\ffmpeg.exe';
function ytdlpExtra() {
    return ['--socket-timeout', '30', '--retries', '3', '--js-runtimes', 'node'];
}

// GET /api/video-info?url=...
app.get('/api/video-info', async (req, res) => {
    const { url } = req.query;
    if (!url) return res.status(400).json({ error: 'URL manquante' });

    const args = [...ytdlpExtra(), '--dump-json', '--no-playlist', url];
    const proc = spawn(YTDLP, args);

    let out = '';
    let err = '';
    let responded = false;
    proc.on('error', e => {
        if (!responded) { responded = true; res.status(500).json({ error: 'yt-dlp introuvable', details: e.message }); }
    });
    proc.stdout.on('data', d => out += d);
    proc.stderr.on('data', d => err += d);

    proc.on('close', code => {
        if (responded) return;
        if (code !== 0) return res.status(500).json({ error: 'Impossible d\'analyser cette URL', details: err.slice(0, 500) });
        try {
            const info = JSON.parse(out);
            res.json({
                title:     info.title || 'Sans titre',
                uploader:  info.uploader || info.channel || '',
                thumbnail: info.thumbnail || '',
                duration:  info.duration || 0,
                platform:  info.extractor_key || '',
                formats:   (info.formats || [])
                    .filter(f => f.vcodec !== 'none' && f.height)
                    .map(f => ({ id: f.format_id, height: f.height, ext: f.ext, note: f.format_note }))
                    .sort((a, b) => (b.height || 0) - (a.height || 0))
                    .slice(0, 6)
            });
        } catch (e) {
            res.status(500).json({ error: 'Erreur JSON', details: e.message });
        }
    });
});

// GET /api/download-video?url=...&quality=best
app.get('/api/download-video', (req, res) => {
    const { url, quality } = req.query;
    if (!url) return res.status(400).json({ error: 'URL manquante' });

    const tmpFile = path.join(os.tmpdir(), `vid_${Date.now()}.%(ext)s`);
    // Full HD 1080p en priorité (DASH av01) ; fallback progressif hd/sd si connexion faible.
    const fmt = quality === '1080' ? 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/hd/sd/best[height<=1080]/best'
              : quality === '720'  ? 'bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/hd/sd/best[height<=720]/best'
              : quality === '480'  ? 'bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/sd/best[height<=480]/best'
              : 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/hd/sd/best[ext=mp4]/best';

    const args = [
        ...ytdlpExtra(),
        '--no-playlist',
        '--format', fmt,
        '--merge-output-format', 'mp4',
        '--ffmpeg-location', FFMPEG_PATH,
        '-o', tmpFile,
        url
    ];

    const proc = spawn(YTDLP, args);

    let logOut = '';
    let dlResponded = false;
    proc.on('error', e => {
        if (!dlResponded) { dlResponded = true; res.status(500).json({ error: 'yt-dlp introuvable', details: e.message }); }
    });
    proc.stderr.on('data', d => logOut += d);

    proc.on('close', code => {
        if (dlResponded) return;
        if (code !== 0) {
            dlResponded = true;
            return res.status(500).json({ error: 'Échec du téléchargement', details: logOut.slice(-800) });
        }
        // Trouver le fichier téléchargé
        const base = tmpFile.replace('%(ext)s', '');
        const tmpDir = path.dirname(tmpFile);
        const prefix = path.basename(base);
        const files = fsSync.readdirSync(tmpDir).filter(f => f.startsWith(prefix));
        if (!files.length) return res.status(500).json({ error: 'Fichier introuvable après téléchargement' });

        const finalFile = path.join(tmpDir, files[0]);
        const stat = fsSync.statSync(finalFile);

        res.setHeader('Content-Type', 'video/mp4');
        res.setHeader('Content-Length', stat.size);
        res.setHeader('Content-Disposition', 'attachment; filename="video.mp4"');

        const stream = fsSync.createReadStream(finalFile);
        stream.pipe(res);
        stream.on('close', () => {
            try { fsSync.unlinkSync(finalFile); } catch (e) {}
        });
    });
});
// GET /api/download-audio?url=...
app.get('/api/download-audio', (req, res) => {
    const { url } = req.query;
    if (!url) return res.status(400).json({ error: 'URL manquante' });

    const tmpFile = path.join(os.tmpdir(), `aud_${Date.now()}.%(ext)s`);

    const args = [
        ...ytdlpExtra(),
        '--no-playlist',
        '--format', 'bestaudio/best',
        '--extract-audio',
        '--audio-format', 'mp3',
        '--audio-quality', '0',
        '--ffmpeg-location', FFMPEG_PATH,
        '-o', tmpFile,
        url
    ];

    const proc = spawn(YTDLP, args);

    let logOut = '';
    let audResponded = false;
    proc.on('error', e => {
        if (!audResponded) { audResponded = true; res.status(500).json({ error: 'yt-dlp introuvable', details: e.message }); }
    });
    proc.stderr.on('data', d => logOut += d);

    proc.on('close', code => {
        if (audResponded) return;
        if (code !== 0) {
            audResponded = true;
            return res.status(500).json({ error: 'Échec extraction audio', details: logOut.slice(-800) });
        }
        const tmpDir = path.dirname(tmpFile);
        const prefix = path.basename(tmpFile.replace('%(ext)s', ''));
        const files = fsSync.readdirSync(tmpDir).filter(f => f.startsWith(prefix));
        if (!files.length) return res.status(500).json({ error: 'Fichier audio introuvable' });

        const finalFile = path.join(tmpDir, files[0]);
        const stat = fsSync.statSync(finalFile);

        audResponded = true;
        res.setHeader('Content-Type', 'audio/mpeg');
        res.setHeader('Content-Length', stat.size);
        res.setHeader('Content-Disposition', 'attachment; filename="audio.mp3"');

        const stream = fsSync.createReadStream(finalFile);
        stream.pipe(res);
        stream.on('close', () => { try { fsSync.unlinkSync(finalFile); } catch (e) {} });
    });
});
// ── FIN VIDEO DOWNLOADER ──────────────────────────────────────────────────────

// ── EXTRACTION VIDÉO (Smart Ingest) — résout le flux direct d'un lien tiers
// (TikTok, Instagram, Facebook, X, ou tout site pris en charge par yt-dlp) SANS
// rien télécharger : on ne renvoie que l'URL du flux, propre, sans le reste de
// la page (pubs, commentaires, JS du site). Le lien direct peut expirer après
// quelques heures — pour une publication durable, republier sur YouTube via
// /video-downloader.
app.get('/api/extract-video-url', (req, res) => {
    const { url } = req.query;
    if (!url || !/^https?:\/\//.test(url)) return res.status(400).json({ error: 'URL manquante ou invalide' });

    const args = [...ytdlpExtra(), '--no-playlist', '-f', 'best[ext=mp4]/best', '--dump-single-json', url];
    const proc = spawn(YTDLP, args);

    let out = '', errOut = '', responded = false;
    proc.on('error', e => {
        if (!responded) { responded = true; res.status(500).json({ error: 'yt-dlp introuvable sur ce serveur', details: e.message }); }
    });
    proc.stdout.on('data', d => out += d);
    proc.stderr.on('data', d => errOut += d);

    proc.on('close', code => {
        if (responded) return;
        responded = true;
        if (code !== 0) return res.status(422).json({ error: 'Lien mort ou plateforme non supportée', details: errOut.slice(-500) });
        try {
            const info = JSON.parse(out);
            if (!info.url) return res.status(422).json({ error: 'Aucun flux vidéo direct trouvé pour ce lien' });
            res.json({
                success: true,
                directUrl: info.url,
                title: info.title || '',
                thumbnail: info.thumbnail || '',
                platform: info.extractor_key || ''
            });
        } catch (e) {
            res.status(500).json({ error: 'Erreur analyse yt-dlp', details: e.message });
        }
    });
});

// ── CONVERTISSEUR — proxy fetch-video vers download-video ────────────────────
app.get('/api/convertisseur/fetch-video', (req, res) => {
    const { url } = req.query;
    if (!url) return res.status(400).json({ error: 'URL manquante' });

    const tmpFile = path.join(os.tmpdir(), `conv_${Date.now()}.%(ext)s`);
    const fmt = 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/hd/sd/best[ext=mp4]/best';

    const args = [
        ...ytdlpExtra(),
        '--no-playlist',
        '--format', fmt,
        '--merge-output-format', 'mp4',
        '--ffmpeg-location', FFMPEG_PATH,
        '-o', tmpFile,
        url
    ];

    const proc = spawn(YTDLP, args);
    let logOut = '';
    let responded = false;

    proc.on('error', e => {
        if (!responded) { responded = true; res.status(500).json({ error: 'yt-dlp introuvable', details: e.message }); }
    });
    proc.stderr.on('data', d => logOut += d);

    proc.on('close', code => {
        if (responded) return;
        if (code !== 0) { responded = true; return res.status(500).json({ error: 'Échec du téléchargement', details: logOut.slice(-800) }); }

        const tmpDir = path.dirname(tmpFile);
        const prefix = path.basename(tmpFile.replace('%(ext)s', ''));
        const files = fsSync.readdirSync(tmpDir).filter(f => f.startsWith(prefix));
        if (!files.length) return res.status(500).json({ error: 'Fichier introuvable après téléchargement' });

        const finalFile = path.join(tmpDir, files[0]);
        const stat = fsSync.statSync(finalFile);
        responded = true;

        res.setHeader('Content-Type', 'video/mp4');
        res.setHeader('Content-Length', stat.size);
        res.setHeader('Content-Disposition', `attachment; filename="video.mp4"`);

        const stream = fsSync.createReadStream(finalFile);
        stream.pipe(res);
        stream.on('close', () => { try { fsSync.unlinkSync(finalFile); } catch (e) {} });
    });
});

// ── TRANSCRIPTION AUDIO/VIDEO (Groq Whisper) ─────────────────────────────────
const transcribeUpload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 250 * 1024 * 1024 } }).single('file');

async function transcribeWithGroq(audioBuffer, filename) {
    const https = require('https');
    const boundary = '----GroqBoundary' + Date.now();

    const header = `--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${filename}"\r\nContent-Type: audio/mpeg\r\n\r\n`;
    const fields =
        `\r\n--${boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-large-v3\r\n` +
        `--${boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n` +
        `--${boundary}\r\nContent-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\nsegment\r\n` +
        `--${boundary}--\r\n`;

    const body = Buffer.concat([Buffer.from(header), audioBuffer, Buffer.from(fields)]);

    return new Promise((resolve, reject) => {
        const req = https.request({
            hostname: 'api.groq.com',
            path: '/openai/v1/audio/transcriptions',
            method: 'POST',
            headers: {
                'Authorization': `Bearer ${process.env.GROQ_API_KEY}`,
                'Content-Type': `multipart/form-data; boundary=${boundary}`,
                'Content-Length': body.length
            }
        }, resp => {
            let data = '';
            resp.on('data', d => data += d);
            resp.on('end', () => {
                try {
                    const j = JSON.parse(data);
                    if (j.error) reject(new Error(j.error.message || JSON.stringify(j.error)));
                    else resolve({
                        text: j.text || '',
                        segments: (j.segments || []).map(s => ({ start: s.start, end: s.end, text: s.text.trim() }))
                    });
                } catch (e) { reject(new Error('Réponse Groq invalide')); }
            });
        });
        req.on('error', reject);
        req.write(body);
        req.end();
    });
}

// ── DIARISATION LOCUTEURS (pyannote.audio, local & gratuit) ─────────────────
const PYTHON_PATH = 'C:\\Users\\Aps\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe';
const DIARIZE_SCRIPT = path.join(__dirname, 'scripts', 'diarize.py');

function runDiarization(audioPath) {
    return new Promise((resolve, reject) => {
        // Désactivé temporairement : pyannote.audio (vieille API) segfault avec le
        // torch récent installé sur cette machine (incompatibilité binaire ABI, pas
        // une simple erreur Python) — nécessite un Python isolé avec versions
        // compatibles pour être réactivé proprement.
        if (!process.env.HF_TOKEN || true) return resolve([]);
        const proc = spawn(PYTHON_PATH, [DIARIZE_SCRIPT, audioPath]);
        let out = '', err = '';
        proc.stdout.on('data', d => out += d);
        proc.stderr.on('data', d => err += d);
        proc.on('error', () => resolve([]));
        proc.on('close', code => {
            if (code !== 0) { console.warn('[diarize]', err.slice(-500)); return resolve([]); }
            try { resolve(JSON.parse(out)); }
            catch (e) { console.warn('[diarize] sortie invalide:', out.slice(-300)); resolve([]); }
        });
    });
}

function assignSpeakers(segments, turns) {
    if (!turns || !turns.length) return segments.map(s => ({ ...s, speaker: null }));
    return segments.map(seg => {
        let best = null, bestOverlap = 0;
        for (const t of turns) {
            const overlap = Math.min(seg.end, t.end) - Math.max(seg.start, t.start);
            if (overlap > bestOverlap) { bestOverlap = overlap; best = t.speaker; }
        }
        return { ...seg, speaker: best };
    });
}

function formatTimestamp(sec) {
    const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function buildDiarizedText(segments) {
    if (!segments.length) return '';
    const speakerMap = new Map();
    let nextIdx = 1;
    const labelFor = spk => {
        if (!spk) return null;
        if (!speakerMap.has(spk)) speakerMap.set(spk, `Intervenant ${nextIdx++}`);
        return speakerMap.get(spk);
    };
    const blocks = [];
    let current = null;
    for (const seg of segments) {
        const label = labelFor(seg.speaker);
        // Sans diarisation (label null pour tous), on découpe quand même un
        // nouveau bloc toutes les ~45s pour garder des repères de temps utiles
        // (sinon tout le monologue finit en un seul bloc géant).
        const sameSpeakerBlockTooLong = !label && current && (seg.start - current.start > 45);
        if (current && current.label === label && !sameSpeakerBlockTooLong) {
            current.text += ' ' + seg.text;
            current.end = seg.end;
        } else {
            if (current) blocks.push(current);
            current = { label, start: seg.start, end: seg.end, text: seg.text };
        }
    }
    if (current) blocks.push(current);

    return blocks.map(b =>
        b.label ? `${b.label} [${formatTimestamp(b.start)}] : ${b.text}` : `[${formatTimestamp(b.start)}] ${b.text}`
    ).join('\n\n');
}

async function formatTranscriptProfessional(rawDiarized, multiSpeaker) {
    if (!MISTRAL_API_KEY || !rawDiarized.trim()) return rawDiarized;

    const prompt = `Tu es un expert en transcription professionnelle. Voici une transcription brute ${multiSpeaker ? "d'un débat/entretien avec plusieurs intervenants (déjà séparés par locuteur et horodatés)" : "d'un monologue (discours/déclaration)"}.

Reformate-la selon ces règles, SANS changer le sens, SANS résumer, SANS inventer de contenu :

1. FIDÉLITÉ LINGUISTIQUE ABSOLUE — AUCUNE TRADUCTION : écris chaque mot dans la langue/le dialecte réellement employé par l'intervenant. Si l'intervenant parle en arabe classique, écris en arabe classique. S'il parle en arabe dialectal (darija/algérien), écris en arabe dialectal tel quel, sans le "corriger" vers l'arabe classique. S'il insère des mots ou phrases en français, garde-les en français. Le résultat doit être un mélange fidèle des langues/dialectes tels qu'ils sont parlés, jamais une traduction uniforme vers une seule langue.
2. Identification :
   - Plusieurs intervenants : garde les labels existants ("Intervenant 1", "Intervenant 2"...) ; si un nom, un titre ou une fonction est dit explicitement dans le texte, remplace le label générique par celui-ci (ex: "JOURNALISTE :", "M. LEROY :").
   - Un seul intervenant : donne son nom/titre/fonction UNE SEULE FOIS au tout début si c'est clairement identifiable dans le texte (ex: "Ahmed Benali, ministre de..."), sinon écris simplement "Intervenant" une seule fois au début. Ne répète pas ce label ensuite.
3. Un saut de paragraphe à chaque changement de locuteur (multi-intervenants) ou à chaque changement de sujet/idée (monologue), environ 5 à 8 lignes par paragraphe.
4. Verbatim lissé : retire les tics de langage ("euh", répétitions bégayées) sans changer les mots employés ni la langue.
5. Interruptions/chevauchements si perceptibles dans le texte : utilise un tiret long (—) en fin/début de réplique coupée.
6. Horodatage toutes les 5 minutes UNIQUEMENT : insère un repère [mm:ss] seulement quand le texte franchit une nouvelle tranche de 5 minutes (ex: [05:00], [10:00], [15:00]...) — pas à chaque paragraphe, pas à chaque changement de locuteur. Utilise les horodatages présents dans la transcription brute pour repérer ces tranches.
7. Réponds UNIQUEMENT avec le texte brut de la transcription reformatée, sans commentaire, titre, ni résumé.

TRANSCRIPTION BRUTE :
${rawDiarized.substring(0, 12000)}`;

    const payload = JSON.stringify({
        model: 'ministral-8b-latest',
        messages: [{ role: 'user', content: prompt }],
        temperature: 0.2,
        max_tokens: 8000
    });

    try {
        const data = await callMistral(payload, { timeout: 45000 });
        const result = JSON.parse(data);
        if (result.error || result.object === 'error' || !result.choices) throw new Error((result.error && result.error.message) || result.message || 'Réponse Mistral invalide');
        const formatted = result.choices?.[0]?.message?.content;
        return (formatted && formatted.trim()) ? formatted.trim() : rawDiarized;
    } catch (e) {
        console.error('[format-transcript]', e.code || '', e.message);
        return rawDiarized;
    }
}

// ── AUDIO LONG : compression + découpage (limite de taille de l'API Groq) ──
// Groq refuse les fichiers trop volumineux ("Request Entity Too Large"). On
// recompresse systématiquement en mono 16 kHz 64 kbps (largement suffisant
// pour Whisper) et on découpe en morceaux de 20 min ⇒ ~9,6 Mo/morceau, très
// en dessous de la limite, quelle que soit la durée d'origine.
const FFPROBE_PATH = FFMPEG_PATH.replace(/ffmpeg\.exe$/i, 'ffprobe.exe');
const GROQ_CHUNK_SECONDS = 1200;

function getAudioDuration(filePath) {
    return new Promise((resolve, reject) => {
        const proc = spawn(FFPROBE_PATH, ['-v', 'quiet', '-show_entries', 'format=duration', '-of', 'csv=p=0', filePath]);
        let out = '';
        proc.stdout.on('data', d => out += d);
        proc.on('error', reject);
        proc.on('close', code => {
            const dur = parseFloat(out.trim());
            (code === 0 && !isNaN(dur)) ? resolve(dur) : reject(new Error('ffprobe: durée introuvable'));
        });
    });
}

function compressAndSplitAudio(inputPath) {
    return new Promise((resolve, reject) => {
        const dir = fsSync.mkdtempSync(path.join(os.tmpdir(), 'chunks_'));
        const pattern = path.join(dir, 'chunk_%03d.mp3');
        const proc = spawn(FFMPEG_PATH, [
            '-y', '-i', inputPath, '-vn',
            '-ac', '1', '-ar', '16000', '-b:a', '64k',
            '-f', 'segment', '-segment_time', String(GROQ_CHUNK_SECONDS), '-reset_timestamps', '1',
            pattern
        ]);
        let err = '';
        proc.stderr.on('data', d => err += d);
        proc.on('error', reject);
        proc.on('close', code => {
            if (code !== 0) return reject(new Error('Compression audio échouée: ' + err.slice(-500)));
            const files = fsSync.readdirSync(dir).filter(f => f.startsWith('chunk_')).sort().map(f => path.join(dir, f));
            resolve({ dir, files });
        });
    });
}

async function transcribeLongAudio(inputPath) {
    const { dir, files } = await compressAndSplitAudio(inputPath);
    try {
        let offset = 0;
        const allSegments = [];
        for (const file of files) {
            const buf = await fs.readFile(file);
            const result = await transcribeWithGroq(buf, 'chunk.mp3');
            for (const seg of result.segments) {
                allSegments.push({ start: seg.start + offset, end: seg.end + offset, text: seg.text });
            }
            offset += await getAudioDuration(file);
        }
        return allSegments;
    } finally {
        try { fsSync.rmSync(dir, { recursive: true, force: true }); } catch (e) {}
    }
}

app.post('/api/transcribe-video', express.json(), async (req, res) => {
    const { url } = req.body || {};
    if (!url) return res.status(400).json({ error: 'URL manquante' });
    if (!process.env.GROQ_API_KEY) return res.status(503).json({ error: 'GROQ_API_KEY non configurée' });

    let tmpVideo = null, tmpAudio = null;
    try {
        const tmpFile = path.join(os.tmpdir(), `tr_${Date.now()}.%(ext)s`);
        const args = [
            ...ytdlpExtra(), '--no-playlist',
            '--format', 'bestaudio/best',
            '--extract-audio', '--audio-format', 'mp3', '--audio-quality', '0',
            '--ffmpeg-location', FFMPEG_PATH,
            '-o', tmpFile, url
        ];

        await new Promise((resolve, reject) => {
            const proc = spawn(YTDLP, args);
            let log = '';
            proc.stderr.on('data', d => log += d);
            proc.on('error', reject);
            proc.on('close', code => code === 0 ? resolve() : reject(new Error('yt-dlp: ' + log.slice(-500))));
        });

        const tmpDir = path.dirname(tmpFile);
        const prefix = path.basename(tmpFile.replace('%(ext)s', ''));
        const files = fsSync.readdirSync(tmpDir).filter(f => f.startsWith(prefix));
        if (!files.length) return res.status(500).json({ error: 'Fichier audio introuvable' });

        tmpAudio = path.join(tmpDir, files[0]);
        const audioBuffer = await fs.readFile(tmpAudio);

        const [groqResult, speakerTurns] = await Promise.all([
            transcribeWithGroq(audioBuffer, 'audio.mp3'),
            runDiarization(tmpAudio)
        ]);

        const speakers = new Set(speakerTurns.map(t => t.speaker));
        const merged = assignSpeakers(groqResult.segments, speakerTurns);
        const rawDiarized = buildDiarizedText(merged);
        const transcript = rawDiarized
            ? await formatTranscriptProfessional(rawDiarized, speakers.size > 1)
            : groqResult.text;

        res.json({ transcript, speakerCount: speakers.size });
    } catch (e) {
        console.error('[transcribe-video]', e.message);
        res.status(500).json({ error: e.message });
    } finally {
        if (tmpVideo) try { fsSync.unlinkSync(tmpVideo); } catch (e) {}
        if (tmpAudio) try { fsSync.unlinkSync(tmpAudio); } catch (e) {}
    }
});

app.post('/api/transcribe-local', (req, res) => {
    transcribeUpload(req, res, async (err) => {
        if (err) return res.status(400).json({ error: 'Upload: ' + err.message });
        if (!req.file) return res.status(400).json({ error: 'Aucun fichier reçu' });
        if (!process.env.GROQ_API_KEY) return res.status(503).json({ error: 'GROQ_API_KEY non configurée' });

        const ext = path.extname(req.file.originalname).toLowerCase();
        const tmpInput = path.join(os.tmpdir(), `tl_${Date.now()}${ext || '.bin'}`);
        fsSync.writeFileSync(tmpInput, req.file.buffer);

        try {
            const segments = await transcribeLongAudio(tmpInput);
            const rawDiarized = buildDiarizedText(assignSpeakers(segments, []));
            const transcript = rawDiarized ? await formatTranscriptProfessional(rawDiarized, false) : segments.map(s => s.text).join(' ');
            res.json({ transcript });
        } catch (e) {
            console.error('[transcribe-local]', e.message);
            res.status(500).json({ error: e.message });
        } finally {
            try { fsSync.unlinkSync(tmpInput); } catch (e) {}
        }
    });
});
// ── FIN TRANSCRIPTION ────────────────────────────────────────────────────────

// ── YOUTUBE PUBLISHER ─────────────────────────────────────────────────────────
let youtubeUploader = null;
try {
    youtubeUploader = require('./youtube-uploader');
} catch (e) {
    console.warn('[YouTube] Module non chargé :', e.message);
}

// POST /api/youtube-publish
// Body : { url, title?, description?, tags?, quality?, privacy? }
// Télécharge la vidéo source et l'uploade sur YouTube.
app.post('/api/youtube-publish', express.json(), async (req, res) => {
    const { url, title, description, tags, quality, privacy } = req.body || {};
    if (!url) return res.status(400).json({ error: 'URL manquante' });
    if (!youtubeUploader) return res.status(500).json({ error: 'Module YouTube non disponible' });

    if (!process.env.YOUTUBE_CLIENT_ID || !process.env.YOUTUBE_REFRESH_TOKEN) {
        return res.status(503).json({
            error: 'YouTube non configuré',
            hint: 'Créez un fichier .env avec YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN. Exécutez : node get-youtube-token.js'
        });
    }

    try {
        const result = await youtubeUploader.publishToYoutube(url, {
            title, description,
            tags:    tags    || ['Algeria Tech', 'Algérie', 'TIC'],
            quality: quality || 'best',
            privacy: privacy || 'public',
            license: 'creativeCommon',
        });
        res.json({
            success:     true,
            videoId:     result.videoId,
            youtubeUrl:  result.youtubeUrl,
            title:       result.title,
            duration:    result.duration,
            localFile:   result.localFile,
            description: result.description || '',
            uploader:    result.uploader    || '',
            thumbnail:   result.thumbnail   || '',
        });
    } catch (e) {
        console.error('[YouTube Publish]', e.message);
        res.status(500).json({ error: e.message });
    }
});

// POST /api/youtube-upload-file  (Smart Ingest PRO : vidéo collée / déposée dans « Vidéo / Réseaux sociaux »)
// multipart : video (fichier), privacy? (unlisted par défaut), title?, description?
// Envoie le fichier sur YouTube et renvoie { youtubeUrl, videoId } ; aucun article n'est créé.
// Cette route manquait (le client l'appelait depuis le début : « Envoi YouTube impossible : Échec »).
const youtubeFileUpload = multer({
    storage: multer.diskStorage({
        destination: (req, file, cb) => cb(null, require('os').tmpdir()),
        filename: (req, file, cb) => cb(null, `at-yt-${Date.now()}-${Math.random().toString(36).slice(2, 8)}${path.extname(file.originalname || '.mp4') || '.mp4'}`)
    }),
    limits: { fileSize: 800 * 1024 * 1024 }
}).single('video');
app.post('/api/youtube-upload-file', (req, res) => {
    youtubeFileUpload(req, res, async (err) => {
        const tmp = req.file && req.file.path;
        const nettoyer = () => { if (tmp) fs.unlink(tmp).catch(() => {}); };
        try {
            if (err) throw err;
            if (!req.file) return res.status(400).json({ error: 'Aucune vidéo reçue.' });
            if (!youtubeUploader) return res.status(500).json({ error: 'Module YouTube non disponible', hint: 'La vidéo peut être hébergée directement sur le site.' });
            if (!process.env.YOUTUBE_CLIENT_ID || !process.env.YOUTUBE_REFRESH_TOKEN) {
                return res.status(503).json({ error: 'YouTube non configuré', hint: 'Renseignez YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET et YOUTUBE_REFRESH_TOKEN (node get-youtube-token.js).' });
            }
            const privacy = ['public', 'unlisted', 'private'].includes(req.body && req.body.privacy) ? req.body.privacy : 'unlisted';
            const result = await youtubeUploader.uploadToYoutube(tmp, {
                title: (req.body && req.body.title) || 'Algeria Tech — vidéo',
                description: (req.body && req.body.description) || 'Vidéo publiée avec Algeria Tech.',
                tags: ['Algeria Tech', 'Algérie', 'TIC'],
                privacy,
                license: 'creativeCommon',
                categoryId: '25',
            });
            nettoyer();
            res.json({ success: true, videoId: result.videoId, youtubeUrl: result.url });
        } catch (e) {
            nettoyer();
            console.error('[YouTube Upload File]', e.message);
            const expire = /invalid_grant|expired|revoked|unauthorized_client/i.test(String(e.message));
            const gros = e.code === 'LIMIT_FILE_SIZE';
            res.status(expire ? 401 : 500).json({
                error: gros ? 'Vidéo trop volumineuse (800 Mo max).' : (expire ? 'Autorisation YouTube expirée' : e.message),
                hint: expire ? 'Relancez « node get-youtube-token.js » (le jeton d\'une application en mode test expire après 7 jours) ; en attendant, la vidéo est hébergée sur le site.' : undefined
            });
        }
    });
});

// POST /api/youtube-publish-local
// Body : { filePath, title?, description?, tags?, privacy?, categoryId? }
// Uploade directement un fichier MP4 déjà présent sur le disque (pas de téléchargement
// préalable) — utilisé par 01-flash-infos, et depuis le 2026-09-16 par Agnes
// (web/routes/publish_bridge_routes.py) pour pousser leurs rendus vers YouTube.
const YOUTUBE_LOCAL_ALLOWED_DIRS = [
    path.resolve('E:\\01-flash-infos\\output'),
    path.resolve('E:\\agnes-video-generator-master\\.working_dir'),
];
app.post('/api/youtube-publish-local', express.json(), async (req, res) => {
    const { filePath, title, description, tags, privacy, categoryId } = req.body || {};
    if (!filePath) return res.status(400).json({ error: 'filePath manquant' });
    if (!youtubeUploader) return res.status(500).json({ error: 'Module YouTube non disponible' });

    if (!process.env.YOUTUBE_CLIENT_ID || !process.env.YOUTUBE_REFRESH_TOKEN) {
        return res.status(503).json({
            error: 'YouTube non configuré',
            hint: 'Créez un fichier .env avec YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN.'
        });
    }

    const resolved = path.resolve(filePath);
    const allowed = YOUTUBE_LOCAL_ALLOWED_DIRS.some(dir => resolved === dir || resolved.startsWith(dir + path.sep));
    if (!allowed) return res.status(403).json({ error: 'Chemin non autorisé : ' + resolved });
    if (!fsSync.existsSync(resolved)) return res.status(404).json({ error: 'Fichier introuvable : ' + resolved });

    try {
        const result = await youtubeUploader.uploadToYoutube(resolved, {
            title, description,
            tags:       tags || ['Algeria Tech', 'Algérie', 'Flash Info'],
            privacy:    privacy || 'private',
            license:    'creativeCommon',
            categoryId: categoryId || '25', // 25 = News & Politics
        });
        res.json({ success: true, videoId: result.videoId, youtubeUrl: result.url });
    } catch (e) {
        console.error('[YouTube Publish Local]', e.message);
        res.status(500).json({ error: e.message });
    }
});

// POST /api/create-video-article
// Body : { videoId, titre, description, tags?, categorie?, date?, heure?, source?, uploader?, duration? }
// Crée un article .md avec iframe YouTube intégré, immédiatement visible sur le site local.
app.post('/api/create-video-article', express.json(), async (req, res) => {
    const { videoId, titre, description, tags, categorie, date, heure, source, uploader, duration } = req.body || {};
    if (!videoId || !titre) return res.status(400).json({ error: 'videoId et titre requis' });

    const now       = new Date();
    const artDate   = date  || now.toISOString().split('T')[0];
    const artHeure  = heure || now.toTimeString().slice(0, 5);
    const artCat    = categorie || 'Algérie';
    const artSource = source    || '';
    const titreEsc  = titre.replace(/"/g, '\\"');

    // Extrait : description tronquée ou texte générique
    const descText  = (description || '').trim();
    const extrait   = (descText || `Vidéo publiée sur Algeria Tech${uploader ? ' par ' + uploader : ''}.`)
                        .substring(0, 200).replace(/"/g, '\\"');

    const tagsArr = Array.isArray(tags)
        ? tags
        : (tags ? String(tags).split(',').map(t => t.trim()).filter(Boolean) : []);
    // Assure que les tags de base sont présents
    ['Vidéo', 'Algeria Tech'].forEach(t => { if (!tagsArr.includes(t)) tagsArr.push(t); });
    const tagsStr = tagsArr.map(t => `"${t.replace(/"/g, '\\"')}"`).join(', ');

    // Durée lisible (ex: "2m 37s")
    const fmtDur = (s) => {
        if (!s) return '';
        const m = Math.floor(s / 60), sec = Math.floor(s % 60);
        return `${m}m ${String(sec).padStart(2, '0')}s`;
    };

    const iframeEmbed = `<div class="video-embed" style="position:relative;padding-bottom:56.25%;height:0;overflow:hidden;border-radius:12px;margin:1.5rem 0">
  <iframe
    src="https://www.youtube.com/embed/${videoId}?rel=0"
    style="position:absolute;top:0;left:0;width:100%;height:100%"
    frameborder="0"
    allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
    allowfullscreen
    loading="lazy"
    title="${titre.replace(/"/g, '&quot;')}">
  </iframe>
</div>`;

    // Corps de l'article : iframe + métadonnées + description + lien source
    const metaLine = [
        uploader ? `**Source :** ${uploader}` : null,
        duration ? `**Durée :** ${fmtDur(duration)}` : null,
        artSource ? `**Lien original :** [Voir sur Facebook](${artSource})` : null,
    ].filter(Boolean).join('  \n');

    const body = [
        iframeEmbed,
        metaLine,
        descText,
    ].filter(Boolean).join('\n\n');

    const frontMatter = `---
titre: "${titreEsc}"
categorie: ${artCat}
date: ${artDate}
heure: ${artHeure}
image: "https://i.ytimg.com/vi/${videoId}/hqdefault.jpg"
pdf: ""
video: "https://www.youtube.com/watch?v=${videoId}"
source: "${artSource.replace(/"/g, '\\"')}"
extrait: "${extrait}"
tags: [${tagsStr}]
type: video
---

${body}
`;

    try {
        const fileName = `${Date.now()}.md`;
        await fs.writeFile(path.join('articles', fileName), frontMatter);
        await generateArticlesList();
        await regenerateArticlesJson();
        res.json({
            success:   true,
            articleId: fileName.replace('.md', ''),
            videoId,
            youtubeUrl: `https://www.youtube.com/watch?v=${videoId}`,
        });
    } catch (e) {
        console.error('[Create Video Article]', e.message);
        res.status(500).json({ error: e.message });
    }
});
// ── FIN YOUTUBE PUBLISHER ─────────────────────────────────────────────────────

// ── FLASH WIDGET PERSISTANT (bandeau BFM-style, MP4 auto-hébergé) ──────────────
// POST /api/publish-flash-widget
// Body : { filePath, title, duration? }
// Copie le MP4 local dans videos/flash-widget/, met à jour data/flash-latest.json
// (max 6 entrées, purge auto > 7 jours) consommé par flash-widget.js.
const FLASH_WIDGET_DIR   = path.join(__dirname, 'videos', 'flash-widget');
const FLASH_MANIFEST     = path.join(__dirname, 'data', 'flash-latest.json');
// 2026-09-17 : 3 -> 6 pour garder un peu d'historique dans CHAQUE langue (fr
// + ar) maintenant que le widget filtre par langue (voir entry.lang) au lieu
// de toujours prendre la toute dernière publication toutes langues confondues.
const FLASH_MAX_ENTRIES  = 6;
const FLASH_MAX_AGE_MS   = 7 * 24 * 60 * 60 * 1000;

async function readFlashManifest() {
    try {
        const raw = await fs.readFile(FLASH_MANIFEST, 'utf-8');
        return JSON.parse(raw);
    } catch (e) {
        return [];
    }
}

app.post('/api/publish-flash-widget', express.json(), async (req, res) => {
    const { filePath, title, duration, lang } = req.body || {};
    if (!filePath) return res.status(400).json({ error: 'filePath requis' });
    if (!fsSync.existsSync(filePath)) return res.status(400).json({ error: 'Fichier introuvable : ' + filePath });

    try {
        await fs.mkdir(FLASH_WIDGET_DIR, { recursive: true });
        await fs.mkdir(path.dirname(FLASH_MANIFEST), { recursive: true });

        const id       = String(Date.now());
        const destName = `${id}.mp4`;
        await fs.copyFile(filePath, path.join(FLASH_WIDGET_DIR, destName));

        const now   = Date.now();
        const entry = {
            id,
            titre: title || 'Flash Info Algeria Tech',
            mp4Url: `/videos/flash-widget/${destName}`,
            duration: duration || 0,
            publishedAt: new Date(now).toISOString(),
            // 2026-09-17, additif : langue de la vidéo ("fr" par défaut pour
            // compat avec les entrées existantes sans ce champ). Permet au
            // widget de choisir la bonne vidéo selon la langue active du site
            // (voir flash-widget.js) au lieu d'afficher toujours la dernière
            // publiée toutes langues confondues.
            lang: lang || 'fr',
        };

        let manifest = await readFlashManifest();
        manifest = manifest.filter(e => (now - new Date(e.publishedAt).getTime()) < FLASH_MAX_AGE_MS);
        manifest.unshift(entry);
        manifest = manifest.slice(0, FLASH_MAX_ENTRIES);

        await fs.writeFile(FLASH_MANIFEST, JSON.stringify(manifest, null, 2));
        res.json({ success: true, id, mp4Url: entry.mp4Url });
    } catch (e) {
        console.error('[Publish Flash Widget]', e.message);
        res.status(500).json({ error: e.message });
    }
});
// ── FIN FLASH WIDGET ────────────────────────────────────────────────────────────

// ── SMART INGEST VIDÉO ────────────────────────────────────────────────────────
// POST /api/smart-ingest-video
// Reçoit { videoId, youtubeUrl, rawText, title, sourceUrl, uploader, duration }
// → Traduit (si arabe) + génère article APS complet via Mistral
// → Sauvegarde dans articles/ avec iframe YouTube intégré
// → Retourne { articleId, titre, youtubeUrl }
app.post('/api/smart-ingest-video', express.json(), async (req, res) => {
    const { videoId, youtubeUrl, rawText, title, sourceUrl, uploader, duration } = req.body || {};
    if (!videoId)    return res.status(400).json({ error: 'videoId requis' });
    if (!youtubeUrl) return res.status(400).json({ error: 'youtubeUrl requis' });

    const now      = new Date();
    const artDate  = now.toISOString().split('T')[0];
    const artHeure = now.toTimeString().slice(0, 5);

    const sourceText = (rawText || title || '').trim();

    // ── Prompt Mistral spécialisé : traduction AR/darija + article APS enrichi ─
    const prompt = `Tu es un rédacteur senior de l'Algérie Presse Service (APS), spécialiste TIC, avec 20 ans d'expérience.

CONTEXTE DE CETTE MISSION :
- Source : publication Facebook de la page "${uploader || 'Algeria Tech'}"
- Vidéo YouTube associée : ${youtubeUrl}
- Le texte source peut être en arabe, darija ou français

══════════════════════════════════════════════
VOCABULAIRE ADMINISTRATIF ALGÉRIEN — OBLIGATOIRE
══════════════════════════════════════════════
L'Algérie a sa propre terminologie. Tu dois TOUJOURS utiliser ces termes :

✅ CORRECT → ❌ INTERDIT
wilaya de Saïda → ❌ "État de Saïda" / "département de Saïda" / "préfecture de Saïda"
wilayas (pluriel) → ❌ "provinces" / "régions" / "États"
daïra → ❌ "arrondissement" / "district" / "canton"
commune → ❌ "municipalité" (sens administratif)
wali → ❌ "préfet" / "gouverneur"
chef-lieu de wilaya → ❌ "préfecture" pour désigner la ville principale
APW (Assemblée Populaire de Wilaya) → ❌ "conseil général"
APC (Assemblée Populaire Communale) → ❌ "conseil municipal"
L'Algérie compte 58 wilayas → ❌ jamais "provinces" ni "États"
ANPT, ARPCE, Algérie Télécom, Mobilis, Djezzy, Ooredoo → noms officiels exacts

══════════════════════════════════════════════
MISSION EN 2 ÉTAPES
══════════════════════════════════════════════
ÉTAPE 1 — TRADUCTION (si nécessaire)
Si le texte source est en arabe ou darija, traduis-le intégralement et fidèlement en français avant de rédiger. Conserve tous les noms propres, chiffres et faits exacts.

ÉTAPE 2 — RÉDACTION (minimum 600 mots de contenu)
Rédige un article de presse complet en français, style APS, avec la structure suivante dans le champ "contenu" :

## [Titre de section — fait principal développé]
[2-3 paragraphes · 2-3 phrases chacun · données chiffrées si disponibles]

## Analyse et enjeux pour l'Algérie
[2 paragraphes · impacts économiques, technologiques ou sociaux concrets]

## Contexte du secteur TIC algérien
[1-2 paragraphes · enrichis OBLIGATOIREMENT avec des données réelles : taux de pénétration mobile (120 %+ en 2025), nombre d'abonnés Internet (30 M+), plan numérique 2030, rôle de l'ARPCE, investissements Algérie Télécom]

## Réactions et déclarations
[Citer les personnalités mentionnées dans la source avec leur titre officiel complet · Si aucune citation disponible, omettre cette section]

## Perspectives et prochaines étapes
[1-2 paragraphes · calendrier, objectifs nationaux, phase suivante]

## À retenir
[6 à 8 points clés en liste à puces · chaque point = 1 fait précis et chiffré si possible]

══════════════════════════════════════════════
RÈGLES DE STYLE APS — ABSOLUES
══════════════════════════════════════════════
- Lead : "ALGER, ${artDate.split('-').reverse().join('/')} (Algeria Tech) — " + fait principal (2 phrases max)
- Pyramide inversée : fait principal → contexte → détails → perspectives
- Phrases courtes (≤ 20 mots), présent ou passé composé, voix active
- Titres officiels COMPLETS : "le ministre de la Poste et des Télécommunications", "le PDG de Mobilis SA"
- Chiffres : lettres pour unités (deux millions, cinquante milliards DA) · chiffres pour % et dates
- JAMAIS : "il convient de noter" / "force est de constater" / "dans un contexte de" / "en conclusion" / "remarquable" / "révolutionnaire" / "impressionnant" / "indéniablement"
- Si la source est courte ou vague → enrichis ACTIVEMENT avec tes connaissances du secteur TIC algérien (ne laisse JAMAIS le contenu sous 600 mots)
- Conserver EXACTEMENT noms propres, chiffres et citations de la source

RÉPONDS UNIQUEMENT EN JSON PUR (zéro texte en dehors du JSON) :
{
  "titre": "Titre nominal factuel sans verbe (max 12 mots)",
  "lead": "ALGER, ${artDate.split('-').reverse().join('/')} (Algeria Tech) — ...",
  "contenu": "...markdown complet avec toutes les sections ## ci-dessus...",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6"],
  "categorie": "Algérie|Télécoms|Mobile|Startups|Innovation|Entreprises"
}

TEXTE SOURCE FACEBOOK (traduis si arabe/darija, puis rédige l'article) :
${sourceText.substring(0, 3500) || '(Pas de description — génère un article complet à partir du titre : ' + (title || 'Vidéo Algeria Tech') + ')'}` + blocGlossaire(sourceText);

    const payload = JSON.stringify({
        model:           'ministral-8b-latest',
        messages:        [{ role: 'user', content: prompt }],
        response_format: { type: 'json_object' },
        temperature:     0.6,
        max_tokens:      3500,
    });

    const mistralOptions = {
        hostname: 'api.mistral.ai',
        path:     '/v1/chat/completions',
        method:   'POST',
        headers: {
            'Content-Type':   'application/json',
            'Authorization':  `Bearer ${MISTRAL_API_KEY}`,
            'Content-Length': Buffer.byteLength(payload),
        },
    };

    const callMistral = () => new Promise((resolve, reject) => {
        const req = https.request(mistralOptions, apiRes => {
            let data = '';
            apiRes.on('data', chunk => data += chunk);
            apiRes.on('end', () => {
                try {
                    const result = JSON.parse(data);
                    if (result.error) return reject(new Error(result.error.message));
                    resolve(JSON.parse(result.choices[0].message.content));
                } catch (e) {
                    reject(new Error('Réponse Mistral invalide : ' + e.message));
                }
            });
        });
        req.on('error', e => reject(new Error('Réseau Mistral : ' + e.message)));
        req.write(payload);
        req.end();
    });

    let article;
    try {
        article = await callMistral();
    } catch (e) {
        console.error('[smart-ingest-video] Erreur Mistral :', e.message);
        return res.status(500).json({ error: 'Génération IA échouée : ' + e.message });
    }

    // ── Construction de l'article Markdown final ─────────────────────────────
    corrigerArticle(article);
    const titre    = (article.titre   || title || 'Vidéo Algeria Tech').substring(0, 150);
    const lead     = article.lead     || '';
    const contenu  = article.contenu  || '';
    const tags     = Array.isArray(article.tags) ? article.tags : ['Vidéo', 'Algeria Tech'];
    const categorie = article.categorie || 'Algérie';

    // Tags enrichis
    if (!tags.includes('Vidéo'))       tags.push('Vidéo');
    if (!tags.includes('Algeria Tech')) tags.push('Algeria Tech');
    const tagsStr  = tags.slice(0, 8).map(t => `"${String(t).replace(/"/g, '\\"')}"`).join(', ');

    const titreEsc = titre.replace(/"/g, '\\"');
    const extrait  = lead.replace(/"/g, '\\"').substring(0, 250);

    // Durée lisible
    const fmtDur = s => { if (!s) return ''; const m = Math.floor(s/60), sec = Math.floor(s%60); return `${m}m ${String(sec).padStart(2,'0')}s`; };

    // Note : la vidéo est rendue par le champ frontmatter `video:` (en Une + haut d'article).
    // On n'injecte PAS d'iframe dans le corps pour éviter le doublon.

    // Ligne de métadonnées discrète
    const metaLine = [
        uploader   ? `**Page :** ${uploader}` : null,
        duration   ? `**Durée :** ${fmtDur(duration)}` : null,
        sourceUrl  ? `**Source :** [Publication originale Facebook](${sourceUrl})` : null,
    ].filter(Boolean).join('  \n');

    // Corps complet : lead + contenu IA + méta (pas d'iframe : voir frontmatter `video:`)
    const bodyMd = `${lead}\n\n${contenu}\n\n---\n${metaLine}`;

    const frontMatter = `---
titre: "${titreEsc}"
categorie: ${categorie}
date: ${artDate}
heure: ${artHeure}
image: ""
pdf: ""
video: "https://www.youtube.com/watch?v=${videoId}"
source: "${(sourceUrl || '').replace(/"/g, '\\"')}"
extrait: "${extrait}"
tags: [${tagsStr}]
type: video
---

${bodyMd}
`;

    try {
        const fileName = `${Date.now()}.md`;
        await fs.writeFile(path.join('articles', fileName), frontMatter);
        await generateArticlesList();
        await regenerateArticlesJson();

        const articleId = fileName.replace('.md', '');
        console.log(`[smart-ingest-video] ✅ Article créé : ${fileName} | "${titre}"`);

        res.json({
            success:    true,
            articleId,
            titre,
            youtubeUrl,
            articleUrl: `/article/${articleId}`,
            tags,
            categorie,
        });
    } catch (e) {
        console.error('[smart-ingest-video] Erreur sauvegarde :', e.message);
        res.status(500).json({ error: 'Sauvegarde article échouée : ' + e.message });
    }
});
// ── FIN SMART INGEST VIDÉO ────────────────────────────────────────────────────

// ── TEST ROUTE — génère slide avec données fictives ─────────────────────────
app.get('/api/test-slide/:template', async (req, res) => {
    const tpl = req.params.template || 'annual';
    const testData = {
        title: "Rapport Télécoms Algérie 2024",
        subtitle: "Bilan annuel des indicateurs ICT nationaux — ARPT",
        date: "Décembre 2024", source: "ARPT / MPTIC", docType: "telecom",
        stats: [
            { label: "Abonnés mobile",    numericValue: "49800000",   unit: "abonnés", icon: "📱", numericStatus: "positive" },
            { label: "Taux pénétration",  numericValue: "112.5",      unit: "%",       icon: "📶", numericStatus: "positive" },
            { label: "Abonnés 4G",        numericValue: "22300000",   unit: "abonnés", icon: "🔥", numericStatus: "positive" },
            { label: "Revenu opérateurs", numericValue: "4200000000", unit: "DA",      icon: "💰", numericStatus: "positive" },
            { label: "Couverture réseau", numericValue: "98.2",       unit: "%",       icon: "🗺️",  numericStatus: "positive" },
            { label: "Abonnés ADSL/Fibre",numericValue: "6750000",    unit: "abonnés", icon: "🌐", numericStatus: "positive" }
        ],
        keyPoints: [
            "Le marché mobile algérien a atteint un taux de pénétration record de 112,5% avec près de 50 millions d'abonnés actifs en 2024.",
            "Mobilis maintient sa position de leader avec 43% de parts de marché, suivi de Djezzy à 32% et Ooredoo à 25%.",
            "La 4G a connu une croissance spectaculaire de 28% en un an, portant le nombre d'abonnés à 22,3 millions.",
            "Le déploiement de la fibre optique s'accélère avec 340 000 nouveaux raccordements au cours du dernier trimestre.",
            "Les revenus des opérateurs ont progressé de 12% malgré un contexte concurrentiel intense sur les prix."
        ],
        sections: [
            { title: "Marché Mobile",  body: "Le marché mobile continue sa croissance portée par la 4G et les smartphones accessibles." },
            { title: "Internet Fixe",  body: "L'ADSL reste dominant mais la fibre optique gagne du terrain dans les grandes villes." }
        ],
        chartData: { labels: ["Mobilis", "Djezzy", "Ooredoo"], values: [21600000, 15900000, 12300000] }
    };
    try {
        const { buildInfographie } = require('./generator/infographie-builder');
        const result = await buildInfographie(testData, { type: 'telecom', animType: '', bgTheme: 'none', bgImage: 'none', slideTemplate: tpl });
        res.json({ url: result.url, slug: result.slug });
    } catch(e) {
        console.error('[test-slide]', e);
        res.status(500).json({ error: e.message });
    }
});

app.listen(PORT, () => console.log(`🚀 Algeria Tech · Port ${PORT} · Générateur activé`));