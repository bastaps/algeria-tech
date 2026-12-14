/* ═══ Accueil PC « éditorial » (≥ 901 px) — essai réversible ═══════════════════════════════════════
   Se branche APRÈS script.js : remplace renderHero / renderGrid / renderPagination uniquement sur l'accueil
   (filtre « Tous », sans tag ni recherche). Catégories, tags, recherche, article : code d'origine, inchangé.
   Mobile (≤ 900 px) : ne fait rien. */
(function () {
  'use strict';
  if (!window.matchMedia || !window.matchMedia('(min-width: 901px)').matches) return;
  var root = document.documentElement;
  root.classList.add('dh');

  var POUR_PAGE = 24;          // 6 cartes + 18 articles « suite » par page
  var NB_CARTES = 6;
  var dhPage = 1, dhTag = false;   // dhTag : script.js ne remet jamais currentTag à zéro, on garde notre propre drapeau
  var YT = /(?:youtu\.be\/|youtube\.com\/(?:embed\/|v\/|watch\?v=|watch\?.+&v=|shorts\/))([^&?]{11})/;
  var MOIS = ['janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin', 'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.'];

  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function cat1(a) { return String(a.categorie || '').split('|')[0].trim(); }

  // ── Date : aujourd'hui « il y a x min / x h », hier « hier à HH:MM », avant « 19 oct. 2026 à 16:55 »
  function dateLabel(a) {
    var d = String(a.date || ''), hm = String(a.heure || '00:00').slice(0, 5);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return d ? d + (a.heure ? ' à ' + hm : '') : '';
    var t = new Date(d + 'T' + hm + ':00+01:00');
    var now = new Date();
    var today = now.toLocaleDateString('en-CA', { timeZone: 'Africa/Algiers' });
    var jours = Math.round((Date.parse(today + 'T00:00:00Z') - Date.parse(d + 'T00:00:00Z')) / 86400000);
    if (jours <= 0) {
      var m = Math.max(Math.floor((now - t) / 60000), 1);
      return m < 60 ? 'il y a ' + m + ' min' : 'il y a ' + Math.floor(m / 60) + ' h';
    }
    if (jours === 1) return 'hier à ' + hm;
    var p = d.split('-');
    return parseInt(p[2], 10) + ' ' + MOIS[parseInt(p[1], 10) - 1] + ' ' + p[0] + ' à ' + hm;
  }

  // ── Chapô : l'extrait sans la « ALGER — » d'ouverture, coupé proprement, terminé par « … »
  function chapo(a, n) {
    var t = String(a.extrait || '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
    t = t.replace(/^[A-ZÀ-Ý][A-ZÀ-Ý'’ .\-]{1,40}\s[—–-]\s+/, '');
    if (t.length > n) t = t.slice(0, n).replace(/\s+\S*$/, '');
    return t ? t.replace(/[\s.,;:!]+$/, '') + '…' : '';
  }

  // ── Média : vraie vidéo réduite (mp4 du site, muette, en boucle) sinon image d'origine réduite
  function imgSrc(a) {
    var v = String(a.video || ''), m = v.match(YT);
    if (m) return 'https://img.youtube.com/vi/' + m[1] + '/hqdefault.jpg';   // la vidéo prime : sa vignette, jamais l'image de l'article
    var ok = a.image && String(a.image).trim() && String(a.image).indexOf('%20%20') < 0 && !/\/$/.test(a.image);
    return ok ? a.image : '';
  }
  // Jamais le logo à la place d'une image ou d'une vidéo (2026-12-11) : si l'image de l'article est introuvable, on affiche d'abord la vignette
  // de sa vidéo YouTube ; à défaut, une carte-titre aux couleurs du site (le titre de l'article), pas le logo.
  function ph(t) { return '<div class="dh-ph"><span>' + esc(t || '') + '</span></div>'; }
  window.dhFb = function (el) {
    var p = el.parentNode; if (!p) return;
    var yt = el.getAttribute && el.getAttribute('data-yt');
    var fb = el.getAttribute && el.getAttribute('data-fb');
    if (fb && !el.getAttribute('data-fbf')) { el.setAttribute('data-fbf', '1'); el.src = fb; return; }
    if (yt && !el.getAttribute('data-ytf')) { el.setAttribute('data-ytf', '1'); el.src = 'https://img.youtube.com/vi/' + yt + '/hqdefault.jpg'; return; }
    var h = document.createElement('div'); h.innerHTML = ph(el.getAttribute && el.getAttribute('data-t'));
    p.replaceChild(h.firstChild, el);
  };
  function media(a) {
    var v = String(a.video || ''), src = imgSrc(a);
    if (v.charAt(0) === '/' && /\.mp4(\?|$)/i.test(v)) {
      return '<video src="' + esc(v) + '"' + (src ? ' poster="' + esc(src) + '"' : '') + ' data-t="' + esc(a.titre) + '"' +
        ' muted loop playsinline preload="metadata" data-dhv onerror="dhFb(this)"></video>';
    }
    var emb = (v && typeof atSocialEmbed === 'function') ? atSocialEmbed(v) : null;
    if (emb) return '<iframe src="' + esc(emb.src) + '" data-emb="1" title="" loading="lazy" tabindex="-1" aria-hidden="true" style="position:absolute;top:0;left:0;width:560px;height:315px;border:0;transform-origin:0 0;pointer-events:none;"></iframe>';
    var play = v ? '<span class="dh-play">▶</span>' : '';
    if (!src) return ph(a.titre) + play;
    var ytid = v.match(YT);
    return '<img src="' + esc(src) + '" alt="" data-t="' + esc(a.titre) + '"' + (a.image && ytid ? ' data-fb="' + esc(a.image) + '"' : '') + (ytid ? ' data-yt="' + ytid[1] + '"' : '') + ' loading="lazy" decoding="async" onerror="dhFb(this)">' + play;
  }
  function open(a) { return 'href="/article/' + esc(a.id) + '" onclick="if(event.ctrlKey||event.metaKey||event.shiftKey)return;openArticle(\'' + esc(a.id) + '\');return false;"'; }
  function catTag(a, cls) {
    var c = cat1(a); if (!c) return '';
    return '<span class="' + (cls || 'dh-cat') + '" role="link" tabindex="0" title="Voir la rubrique ' + esc(c) + '" onclick="event.preventDefault();event.stopPropagation();filterByCategory(\'' + esc(c).replace(/&#39;/g, "\\'") + '\');">' + esc(c) + '</span>';
  }

  // ── Blocs ──
  function carte(a) {
    var inter = a.interactif ? '<span class="dh-inter">Interactif</span>' : '';
    return '<a class="dh-card" ' + open(a) + '><div class="dh-im">' + media(a) + inter + catTag(a) + '</div>' +
      '<div class="dh-cb"><h3>' + esc(a.titre) + '</h3><p class="dh-m">' + esc(dateLabel(a)) + '</p></div></a>';
  }
  function vignette(a) {
    return '<a class="dh-sv" ' + open(a) + '><div class="dh-im">' + media(a) + '</div><div class="dh-cb"><h3>' + esc(a.titre) +
      '</h3><p class="dh-ex">' + esc(chapo(a, 175)) + '</p><p class="dh-m">' + catTag(a, 'dh-m dh-catl') + ' ' + esc(dateLabel(a)) + '</p></div></a>';
  }
  function texte(a) {
    return '<a class="dh-st" ' + open(a) + '><h4>' + esc(a.titre) + '</h4><p class="dh-ex">' + esc(chapo(a, 175)) +
      '</p><p class="dh-m">' + esc(cat1(a)) + ' · ' + esc(dateLabel(a)) + '</p></a>';
  }

  window.renderHero = function (arts) {
    var grid = document.getElementById('heroGrid');
    if (!grid || !arts || !arts.length) return;
    var h = arts[0], s = arts.slice(1, 3);
    grid.innerHTML = '<div class="dh-hero"><a class="dh-une" ' + open(h) + '>' + media(h) +
      '<div class="dh-tx"><span class="dh-badge">À LA UNE · ' + esc(cat1(h)).toUpperCase() + '</span><h1>' + esc(h.titre) + '</h1><p>' + esc(chapo(h, 170)) + '</p><div class="dh-meta">' + esc(dateLabel(h)) + '</div></div></a>' +
      '<div class="dh-side">' + s.map(function (a) {
        return '<a class="dh-s" ' + open(a) + '><div class="dh-si">' + media(a) + '</div><div class="dh-tx">' + catTag(a) +
          '<h3>' + esc(a.titre) + '</h3><p>' + esc(chapo(a, 130)) + '</p><p class="dh-m">' + esc(dateLabel(a)) + '</p></div></a>';
      }).join('') + '</div></div>';
    vids(grid);
    ytCartes(grid);
    quandPret(uneAnimee);
  };

  // Vidéos des articles : elles démarrent dès que la page est entièrement affichée (événement « load »), puis tournent en boucle SANS
  // jamais s'arrêter (plus de pause hors écran). Exceptions : « réduire les animations » du système, économie de données, connexion 2g.
  function vidsActives() {
    var c = navigator.connection || {};
    return !(window.matchMedia('(prefers-reduced-motion: reduce)').matches || c.saveData || /(slow-)?2g/.test(c.effectiveType || ''));
  }
  // Vidéo de repli (montage titre + voix off, plus de 15 s, titre déjà dans l'image) : jamais lue en boucle dans une carte, sinon le titre
  // s'affiche deux fois. Les clips Flow (8 à 10 s) restent lus. On garde l'affiche (photo de l'article) et le bouton lecture.
  function repliVideo(v) {
    var ar = document.createElement('span'); ar.className = 'dh-play'; ar.textContent = '▶';
    v.pause(); v.removeAttribute('autoplay'); v.removeAttribute('data-dhv'); v.loop = false; v.controls = false; v.preload = 'none';
    if (v.parentNode) v.parentNode.insertBefore(ar, v.nextSibling);
  }
  // Vignette d'abord, animation 2 secondes plus tard (2026-12-12) : la vidéo montre son affiche (image de l'article), puis démarre en boucle,
  // muette. Plus d'exception pour les vidéos longues : les vidéos « studio » (22 à 26 s) portent déjà leur titre et sont faites pour tourner.
  var DELAI_ANIM = 2000;
  function lire(v) {
    if (v.readyState < 1) { v.addEventListener('loadedmetadata', function () { lire(v); }, { once: true }); return; }
    if (v.dataset.dhprog) return;
    v.dataset.dhprog = '1';
    setTimeout(function () {
      delete v.dataset.dhprog;
      v.loop = true; v.muted = true; var p = v.play(); if (p && p.catch) p.catch(function () {});
    }, DELAI_ANIM);
  }
  function vids(scope) {
    var list = (scope || document).querySelectorAll('video[data-dhv]');
    if (!list.length || !vidsActives()) return;
    var go = function () { list.forEach(lire); };
    if (document.readyState === 'complete') setTimeout(go, 300); else window.addEventListener('load', function () { setTimeout(go, 600); }, { once: true });
  }
  document.addEventListener('visibilitychange', function () {   // onglet revenu au premier plan : on relance celles que le navigateur a suspendues
    if (!document.hidden && document.readyState === 'complete' && vidsActives()) document.querySelectorAll('video[data-dhv]').forEach(function (v) { if (v.paused) lire(v); });
  });

  function accueil() {
    return typeof currentFilter !== 'undefined' && currentFilter === 'all' && !dhTag &&
      !((document.getElementById('searchInput') || {}).value || '').trim();
  }
  function debut(page) { return 3 + (page - 1) * POUR_PAGE; }
  function nbPages() { return Math.max(1, Math.ceil((allArticles.length - 3) / POUR_PAGE)); }

  function renderAccueil() {
    var grid = document.getElementById('newsGrid'); if (!grid) return;
    var d = debut(dhPage), lot = allArticles.slice(d, d + POUR_PAGE);
    var cartes = lot.slice(0, NB_CARTES), reste = lot.slice(NB_CARTES), suite = '';
    for (var k = 0; k < reste.length; k += 3) {
      var b = reste.slice(k, k + 3);
      suite += '<div class="dh-sb">' + vignette(b[0]) + b.slice(1).map(texte).join('') + '</div>';
    }
    grid.classList.add('dh-home');
    grid.innerHTML = '<h2 class="dh-t">Plus d\'actualités</h2><div class="dh-grid">' + cartes.map(carte).join('') + '</div>' +
      (suite ? '<h2 class="dh-t">Suite de l\'actualité</h2><div class="dh-suite">' + suite + '</div>' : '');
    var sh = document.querySelector('.news-column .section-header'); if (sh) sh.style.display = 'none';
    vids(grid);
    ytCartes(grid);
  }

  ['filterByTag'].forEach(function (n) { var o = window[n]; window[n] = function () { dhTag = true; return o.apply(this, arguments); }; });
  ['filterByCategory', 'goHome'].forEach(function (n) { var o = window[n]; window[n] = function () { dhTag = false; return o.apply(this, arguments); }; });

  // ── Brèves / Les plus lus : vignette (image, vidéo animée ou logo par défaut) devant chaque titre, dates au format du site ──
  function miniatures(listId) {
    var ul = document.getElementById(listId); if (!ul) return;
    ul.querySelectorAll('li').forEach(function (li) {
      if (li.querySelector('.dh-mini')) return;
      var m = String(li.getAttribute('onclick') || '').match(/openArticle\('([^']+)'/); if (!m) return;
      var a = findArticleById(m[1]); if (!a) return;
      var box = document.createElement('div'); box.className = 'dh-mini'; box.innerHTML = media(a);
      li.insertBefore(box, li.firstChild);
      var sp = li.querySelector('.trending-content span');
      if (sp) sp.textContent = dateLabel(a);
    });
    vids(ul);
  }
  ['renderBreves', 'renderTrending'].forEach(function (n) {
    var o = window[n]; if (typeof o !== 'function') return;
    window[n] = function () { var r = o.apply(this, arguments); miniatures(n === 'renderBreves' ? 'brevesList' : 'trendingList'); return r; };
  });

  var origGrid = window.renderGrid, origPag = window.renderPagination;
  window.renderGrid = function (arts) {
    var grid = document.getElementById('newsGrid');
    if (accueil() && arts && allArticles.length && arts[0] === allArticles[0]) { renderAccueil(); return; }
    if (grid) grid.classList.remove('dh-home');
    var sh = document.querySelector('.news-column .section-header'); if (sh) sh.style.display = '';
    origGrid(arts);
  };

  window.renderPagination = function (arts) {
    var pag = document.getElementById('pagination');
    if (!(accueil() && arts === allArticles && pag)) { if (pag) pag.classList.remove('dh-pag'); return origPag(arts); }
    pag.classList.add('dh-pag');
    var n = nbPages();
    if (n < 2) { pag.innerHTML = ''; return; }
    var btns = '';
    for (var i = 1; i <= n; i++) btns += '<button type="button" data-p="' + i + '"' + (i === dhPage ? ' class="active"' : '') + '>' + i + '</button>';
    pag.innerHTML = '<div class="dh-arch"><span class="dh-arch-t">Archives</span><button type="button" class="dh-ar" data-s="-1" aria-label="Précédent">‹</button>' +
      '<div class="dh-strip">' + btns + '</div><button type="button" class="dh-ar" data-s="1" aria-label="Suivant">›</button></div>';
    var strip = pag.querySelector('.dh-strip'), on = strip.querySelector('.active');
    if (on) strip.scrollLeft = Math.max(0, on.offsetLeft - strip.clientWidth / 2);
    pag.onclick = function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.dataset.s) { strip.scrollBy({ left: strip.clientWidth * .8 * Number(b.dataset.s) }); return; }
      dhPage = Number(b.dataset.p); renderAccueil(); window.renderPagination(allArticles);
      var top = document.getElementById('newsGrid'); if (top) window.scrollTo({ top: top.getBoundingClientRect().top + window.scrollY - 90, behavior: 'smooth' });
    };
  };

  // ── En-tête : Revue de presse dans la navigation, « Explorer » à côté, outils dans le menu ──
  function entete() {
    var ul = document.querySelector('.at-mainnav > ul');
    var btn = document.getElementById('exploreBtn'), menu = document.getElementById('exploreMenu');
    if (ul && !ul.querySelector('.dh-revue')) {
      var li = document.createElement('li'); li.className = 'dh-revue';
      li.innerHTML = '<a href="#" onclick="showRevue();return false;" data-i18n-ar="مراجعة الصحافة" data-i18n-en="Press Review">Revue de presse</a>';
      ul.appendChild(li);
      if (btn) { var l2 = document.createElement('li'); l2.className = 'dh-explore-li'; l2.appendChild(btn); ul.appendChild(l2); }
    }
    var ab = { fr: 'FR', ar: 'عربي', en: 'EN' };
    document.querySelectorAll('#langToggle .lt-opt').forEach(function (o) { if (ab[o.dataset.lang]) o.textContent = ab[o.dataset.lang]; });
    if (menu && !menu.querySelector('.dh-added')) {
      menu.insertAdjacentHTML('afterbegin',
        '<a role="menuitem" class="dh-added" href="#" onclick="showComparateur();return false;" style="--chip:#fb923c"><i class="fas fa-mobile-alt"></i><span>Comparateur mobile</span></a>' +
        '<a role="menuitem" class="dh-added" href="/operateurs" style="--chip:#34d399"><i class="fas fa-signal"></i><span>Opérateurs</span></a>' +
        '<a role="menuitem" class="dh-added" href="/infographies/index.html" style="--chip:#f87171"><i class="fas fa-chart-pie"></i><span>Infographies</span></a>' +
        (document.documentElement.classList.contains('is-admin') ? '<a role="menuitem" class="dh-added" href="/assistant-vocal" style="--chip:#8b5cf6"><i class="fas fa-microphone-lines"></i><span>Basta Info</span></a>' : '') +
        '<div class="at-explore-sep dh-added" aria-hidden="true"></div>');
    }
  }

  // ── Colonne latérale : onglets « Brèves | Les plus lus » ──
  function onglets() {
    var b = document.getElementById('brevesList'), t = document.getElementById('trendingList');
    var wb = b && b.closest('.sidebar-widget'), wt = t && t.closest('.sidebar-widget');
    if (!wb || !wt || document.querySelector('.dh-tabs')) return;
    wb.parentNode.insertBefore(wt, wb.nextSibling);
    wb.classList.add('dh-tabbed'); wt.classList.add('dh-tabbed');
    var bar = document.createElement('div'); bar.className = 'dh-tabs';
    bar.innerHTML = '<button type="button" class="on" data-t="b">Brèves</button><button type="button" data-t="t">Les plus lus</button>';
    wb.parentNode.insertBefore(bar, wb);
    function show(k) {
      bar.querySelectorAll('button').forEach(function (x) { x.classList.toggle('on', x.dataset.t === k); });
      wb.classList.toggle('dh-hide', k !== 'b'); wt.classList.toggle('dh-hide', k !== 't');
    }
    bar.onclick = function (e) { var x = e.target.closest('button'); if (x) show(x.dataset.t); };
    show('b');
  }


  // ── Une animée : si la Une n'a qu'une vidéo YouTube, on la joue muette en boucle (iframe légère, chargée APRÈS la page,
  //    jamais sur connexion lente / économie de données / animations réduites) ; elle se met en pause hors écran.
  function quandPret(fn) {
    if (document.readyState === 'complete') setTimeout(fn, 1500);
    else window.addEventListener('load', function () { setTimeout(fn, 1500); }, { once: true });
  }
  // Lecteur YouTube muet en boucle DANS l'interface (Une, cartes, suite) : il ne s'arrête jamais (pas de pause hors écran) ; il n'apparaît que
  // lorsque YouTube confirme la lecture (sinon l'image reste, jamais d'écran noir) ; abandon après 15 s. Jamais sur connexion lente.
  function animerYT(box, id) {
    if (!box || !id || box.querySelector('iframe, video')) return;
    var f = document.createElement('iframe');
    f.className = 'dh-une-yt';
    f.src = 'https://www.youtube-nocookie.com/embed/' + id + '?autoplay=1&mute=1&loop=1&playlist=' + id +
      '&controls=0&modestbranding=1&rel=0&playsinline=1&disablekb=1&iv_load_policy=3&enablejsapi=1';
    f.allow = 'autoplay; encrypted-media'; f.tabIndex = -1; f.setAttribute('aria-hidden', 'true'); f.title = '';
    var lance = false;
    function ecoute(e) {
      if (e.source !== f.contentWindow) return;
      var d = e.data; if (typeof d === 'string') { try { d = JSON.parse(d); } catch (x) { return; } }
      var etat = d && d.info && (d.info.playerState != null ? d.info.playerState : null);
      if (etat == null) return;
      clearTimeout(f._t);
      if (etat === 1) { lance = true; f._t = setTimeout(function () { f.classList.add('on'); }, 3500); }   // on laisse passer les commandes YouTube du début
      else f.classList.remove('on');                                                                  // tampon / fin : on revoit l'image
    }
    window.addEventListener('message', ecoute);
    f.addEventListener('load', function () {
      try { f.contentWindow.postMessage(JSON.stringify({ event: 'listening', id: 1, channel: 'widget' }), '*'); } catch (x) {}
      setTimeout(function () { if (!lance) { window.removeEventListener('message', ecoute); f.remove(); } }, 15000);
    });
    box.insertBefore(f, box.firstChild ? box.firstChild.nextSibling : null);
  }
  function uneAnimee() {
    var h = allArticles && allArticles[0], box = document.querySelector('.dh-une');
    var m = h && String(h.video || '').match(YT);
    if (m && vidsActives()) animerYT(box, m[1]);
  }
  // Cartes (grille, suite, 2 et 3) dont la vidéo vient de YouTube : au plus 4, lancées l'une après l'autre après le chargement
  var MAX_YT = 4;
  function ytCartes(scope) {
    if (!vidsActives()) return;
    var cibles = (scope || document).querySelectorAll('.dh-card img[data-yt], .dh-sv img[data-yt], .dh-s img[data-yt]');
    Array.prototype.slice.call(cibles, 0, MAX_YT).forEach(function (img, i) {
      quandPret(function () { setTimeout(function () { animerYT(img.parentNode, img.getAttribute('data-yt')); }, i * 1500); });
    });
  }

  // ── L'info en 30 s : vidéo en boucle comme les autres, en pause hors écran (aucun fichier de plus à télécharger) ──
  function express() {
    var root = document.getElementById('expressWidget'); if (!root) return;
    function brancher() {
      var v = root.querySelector('.ew-video'); if (!v) return false;
      if (v.dataset.dh) return true; v.dataset.dh = '1'; v.loop = true; v.muted = true;
      if ('IntersectionObserver' in window) new IntersectionObserver(function (es) {
        es.forEach(function (e) { if (e.isIntersecting) { var p = v.play(); if (p && p.catch) p.catch(function () {}); } else v.pause(); });
      }, { threshold: .4 }).observe(v);
      return true;
    }
    if (!brancher()) { var mo = new MutationObserver(function () { if (brancher()) mo.disconnect(); }); mo.observe(root, { childList: true, subtree: true }); }
  }

  // ── Flash Info : les 4 derniers flashs (titre + date) au-dessus de « L'info en 30 s ». Le lecteur flottant à gauche reste inchangé. ──
  function flashTitre(x) {
    var t = String(x.titre || '').replace(/^Flash Info\s*[·—–-]\s*/, '');
    return t.split(/\s*[·—–]\s*/)[0] || t;
  }
  // Les 4 flashs bougent seulement quand ils sont visibles ; on ne boucle que sur les 7 premières secondes (≈ 3 Mo au lieu de 10 Mo par flash).
  // Connexion très lente (2g) / économie de données : image fixe, lecture au survol uniquement.
  function animerFlash(w) {
    var c = navigator.connection || {}, lent = c.saveData || /(slow-)?2g/.test(c.effectiveType || ''), moyen = /3g/.test(c.effectiveType || '');
    var calme = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    // Un seul flash s'anime tout seul (le 1er, une fois la page chargée) ; les autres ne jouent qu'au survol.
    // Avant : 4 flashs en boucle dès l'ouverture (~12 Mo) = ouverture très lente sur connexion faible.
    var vids = w.querySelectorAll('video[data-fl]');
    vids.forEach(function (v, i) {
      v.addEventListener('timeupdate', function () { if (v.currentTime > 7) v.currentTime = 0.1; });
      var btn = v.closest('button'), auto = (i === 0 && !lent && !calme && 'IntersectionObserver' in window);
      btn.addEventListener('mouseenter', function () { var p = v.play(); if (p && p.catch) p.catch(function () {}); });
      if (!auto) btn.addEventListener('mouseleave', function () { v.pause(); });
    });
    if (lent || calme || !('IntersectionObserver' in window) || !vids.length) return;
    var demarrer = function () {
      setTimeout(function () {
        var io2 = new IntersectionObserver(function (es) {
          es.forEach(function (e) { var v = e.target; if (e.isIntersecting) { var p = v.play(); if (p && p.catch) p.catch(function () {}); } else v.pause(); });
        }, { threshold: .5 });
        io2.observe(vids[0]);
      }, 3500);
    };
    if (document.readyState === 'complete') demarrer(); else window.addEventListener('load', demarrer, { once: true });
  }
  function flashInfos() {
    var side = document.querySelector('.sidebar');
    if (!side || document.getElementById('dhFlash')) return;
    fetch('/data/flash-latest.json').then(function (r) { return r.ok ? r.json() : []; }).then(function (list) {
      list = (list || []).filter(function (x) { return x && x.mp4Url; }).slice(0, 4);
      if (!list.length || document.getElementById('dhFlash')) return;
      var w = document.createElement('div'); w.className = 'sidebar-widget dh-flash'; w.id = 'dhFlash';
      w.innerHTML = '<h3 class="widget-title"><i class="fas fa-bolt"></i> Flash Info</h3><ul class="dh-fl">' + list.map(function (x, i) {
        var d = new Date(x.publishedAt), ok = isFinite(d);
        var j = ok ? d.toLocaleDateString('en-CA', { timeZone: 'Africa/Algiers' }) : '';
        var hm = ok ? d.toLocaleTimeString('fr-FR', { timeZone: 'Africa/Algiers', hour: '2-digit', minute: '2-digit' }) : '';
        return '<li><button type="button" data-i="' + i + '" title="Voir ce flash en entier"><span class="dh-fv"><video src="' + esc(x.mp4Url) + '#t=0.1" muted loop playsinline preload="metadata" data-fl></video><i></i></span>' +
          '<b>' + esc(flashTitre(x)) + '</b><span class="dh-fd">' + esc(ok ? dateLabel({ date: j, heure: hm }) : '') + '</span></button></li>';
      }).join('') + '</ul>';
      animerFlash(w);
      side.insertBefore(w, document.getElementById('expressWidget') || side.firstChild);
      w.addEventListener('click', function (e) {
        var b = e.target.closest('button[data-i]'); if (!b) return;
        var x = list[Number(b.dataset.i)], r = document.getElementById('flash-widget-root'), v = r && r.querySelector('video');
        if (v) {                       // on réutilise le lecteur flottant existant
          v.src = x.mp4Url; var p = v.play(); if (p && p.catch) p.catch(function () {});
          var t = r.querySelector('.fw-title'); if (t) t.textContent = x.titre;
          r.classList.remove('fw-hidden');
        } else window.open(x.mp4Url, '_blank', 'noopener');
      });
    }).catch(function () {});
  }

  function init() {
    entete(); onglets(); flashInfos(); express();
    // Le premier rendu a pu avoir lieu avant ce script : on le refait à l'identique avec la nouvelle mise en page
    if (typeof allArticles !== 'undefined' && allArticles.length) {
      window.renderHero(allArticles);
      window.renderGrid(allArticles.slice(0, 6));
      window.renderPagination(allArticles);
      if (window.renderBreves) window.renderBreves();
      if (window.renderTrending) window.renderTrending();
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
