"""Génère les deux modules du glossaire officiel à partir de data/glossaire_dz.json (source unique) :
  - glossaire-dz.js            (CommonJS, Hub local : server.js)
  - functions/_lib/glossaire.js (module ES, Cloudflare Pages Functions : smart-generate en ligne)
Les deux contiennent les MÊMES fonctions : blocGlossaire(texteSource) → bloc de consignes à ajouter au prompt (vide si le texte n'est pas en arabe),
corrigerSortie(texteFrancais) → remplace les traductions littérales connues et fixe la graphie des noms.
À relancer après toute modification du JSON :  python scripts/glossaire_build.py"""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
R = Path(__file__).resolve().parents[1]
data = json.loads((R / "data" / "glossaire_dz.json").read_text(encoding="utf-8"))
blob = json.dumps(data, ensure_ascii=False)

CORPS = r'''
const G = __DATA__;

// Normalisation de l'arabe pour la recherche : sans voyelles brèves ni tatwil, hamzas et ya / ta marbuta unifiés
function normAr(s) {
  return String(s || '').replace(/[ً-ٰٟـ]/g, '').replace(/[أإآٱ]/g, 'ا').replace(/ى/g, 'ي').replace(/ة/g, 'ه').replace(/\s+/g, ' ');
}
const aDeLArabe = t => /[؀-ۿ]/.test(String(t || ''));
const INDEX = [];
for (const [genre, liste] of [['fonctions', G.fonctions], ['institutions', G.institutions], ['personnes', G.personnes]]) {
  for (const e of liste) INDEX.push({ genre, cles: e.cles.map(normAr), ar: e.cles[0], fr: e.fr });
}

// Bloc de consignes à ajouter au prompt de traduction / rédaction : règles générales + seules les entrées présentes dans le texte source
export function blocGlossaire(texte) {
  if (!aDeLArabe(texte)) return '';
  const t = normAr(texte);
  const trouves = INDEX.filter(e => e.cles.some(c => c && t.includes(c)));
  const lignes = [];
  const vus = new Set();
  for (const e of trouves) {
    const k = e.genre + '|' + e.fr;
    if (vus.has(k)) continue;
    vus.add(k);
    lignes.push(`- ${e.ar} → ${e.fr}`);
  }
  return '\n\n══════════════════════════════════════════════\nTRADUCTION PROFESSIONNELLE ARABE → FRANÇAIS — OBLIGATOIRE\n══════════════════════════════════════════════\n'
    + G.regles.map(r => '• ' + r).join('\n')
    + (lignes.length ? '\n\nGLOSSAIRE DE CE TEXTE (forme française officielle, à reprendre telle quelle) :\n' + lignes.join('\n') : '')
    + '\n';
}

// Filet de sécurité APRÈS la rédaction : traductions littérales connues et graphies de noms propres
const CORR = G.corrections.map(c => [new RegExp(c.re, 'gi'), c.par]);
export function corrigerSortie(s) {
  if (typeof s !== 'string' || !s) return s;
  let out = s;
  for (const [re, par] of CORR) out = out.replace(re, par);
  return out;
}
export function corrigerArticle(a) {
  if (!a || typeof a !== 'object') return a;
  for (const k of ['titre', 'lead', 'contenu']) if (typeof a[k] === 'string') a[k] = corrigerSortie(a[k]);
  if (Array.isArray(a.tags)) a.tags = a.tags.map(corrigerSortie);
  return a;
}
'''

esm = "// GÉNÉRÉ par scripts/glossaire_build.py à partir de data/glossaire_dz.json — ne pas modifier à la main.\n" + CORPS.replace("__DATA__", blob)
cjs = ("// GÉNÉRÉ par scripts/glossaire_build.py à partir de data/glossaire_dz.json — ne pas modifier à la main.\n"
       + CORPS.replace("__DATA__", blob).replace("export function", "function")
       + "\nmodule.exports = { blocGlossaire, corrigerSortie, corrigerArticle };\n")
(R / "functions" / "_lib" / "glossaire.js").write_text(esm, encoding="utf-8", newline="\n")
(R / "glossaire-dz.js").write_text(cjs, encoding="utf-8", newline="\n")
print("modules générés :", len(esm) // 1024, "Ko")
