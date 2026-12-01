# Circuit « article vidéo » — procédure de la session planifiée

Objectif : 1 brouillon d'article par créneau (matin, midi, soir) avec **vidéo Google Flow** (si possible) + **version
interactive**. Le résultat est déposé sur GitHub ; le téléphone reçoit une notification ntfy à 3 boutons
(À la Une / 2e position / Brève). Le workflow GitHub « brouillons-publier » publie selon le choix, ou À LA UNE (position 1)
après 90 min sans choix. **Ne rien publier toi-même.** Dossier : `E:\algeria-tech`.

## Règles
- Comptes Flow : **bastaps2024@gmail.com d'abord** (dans son Chrome : `https://flow.google.com/u/3/`, vérifier l'e-mail dans le menu du compte). **Si ses crédits sont épuisés (< 15) ou si Flow y est expiré / refuse : REPLI sur bastaps@gmail.com (compte Pro)** — décision de l'utilisateur du 2026-11-30 — via « Changer de compte » (déjà connecté, jamais de mot de passe ; il apparaît sous `/u/0/`). Aucun autre compte. Les accords permanents (droits d'image, « Toujours approuver dans le projet », 15 crédits max par génération) valent pour les deux.
- Ne **jamais** saisir de mot de passe ni de code. Si Google demande une connexion : arrêt + alerte (voir « Échec »).
- Budget : 1 génération par créneau, **15 crédits maximum** (une vidéo de 10 s coûte 15 crédits). Si Flow annonce plus de 15 crédits : **refuser**.
- Accepter sans demander : dialogue « Droits d'utilisation de cette image » (J'accepte), « Toujours approuver dans le projet » (consigne
  de l'utilisateur du 2026-11-24 ; à défaut « Approuver »), téléchargement du clip. Rien d'autre (pas de paiement, pas de mise à niveau).
- Navigateur : extension **Claude in Chrome** (`mcp__claude-in-chrome__*`, charger via ToolSearch). Ouvrir un nouvel onglet, le fermer à la fin.
- Console : toujours `PYTHONUTF8=1 python ...`.

## Consignes de l'utilisateur du 2026-12-01 (permanentes)
- **Comptes Flow : bastaps2024@gmail.com d'abord ; si son quota/crédits sont épuisés (< 15), ou si Flow l'a expiré ou refusé, bastaps@gmail.com (compte Pro).**
  Aucun autre compte, jamais de mot de passe.
- **Prompt Flow = TOUJOURS `job.prompt_flow` tel quel**, qui est UNIQUEMENT : « Génère une vidéo 16/9 illustrant l'idée suivante : « … » » (aucune consigne après les guillemets).
  Flow LIT le texte entre guillemets : on y met soit le titre de l'article, soit son thème / son idée générale, soit le texte écrit sur l'image
  (image qui contient déjà du texte). `redaction.politique_video` choisit déjà ce texte ; ne rien retirer ni reformuler.
- **Coût** : Flow peut proposer « Omni 1.2 Flash » à **30 crédits** (constaté le 2026-12-01) → **Refuser**, puis écrire dans le chat de Flow :
  « Relance avec le modèle Omni 1.1 Flash en 720p, 15 crédits maximum » (il propose alors 15 crédits) ; approuver à 15 crédits.
- Avec la nouvelle interface : après « Approuver », la vidéo apparaît dans l'onglet « Vidéos » (compter 3 à 6 min) ; ouvrir la tuile →
  icône de téléchargement (en haut à droite) → **720p**.
- Les vidéos de repli sans Flow (montage titre + voix off, fond IA) sont **désactivées** (demande du 2026-12-01) : sans clip Flow, article sans vidéo.

## Étape 0 (AVANT `choisir`) — file d'attente des vidéos des articles issus de mails (règle du 2026-12-01)
Les articles publiés depuis les mails des opérateurs / partenaires (Mobilis, Ooredoo, Djezzy, Huawei… via `mail-watcher`) n'ont PAS de vidéo
à la publication. Ils sont inscrits dans `E:\MonStudioIA\circuit-flow\videos_a_faire.json` ([{id, titre, ajoute}]).
**Chaque session lit ce fichier en premier** et, pour chaque entrée (2 au maximum par session, 15 crédits max par vidéo, plus anciennes d'abord) :
1. ouvrir un nouveau projet Flow, taper `Génère une vidéo 16/9 illustrant l'idée suivante : « <titre de l'article> »` (rien après les guillemets) ;
2. approuver à 15 crédits maximum (voir « Coût ») ; télécharger le clip en 720p ;
3. `PYTHONUTF8=1 python scripts/brouillons/circuit_flow.py ajouter-video "<id ou titre exact>" "<clip.mp4>"` : ajoute la vidéo à l'article en ligne
   (dépôt GitHub) et retire l'entrée de la file.
Seulement ensuite : étape 1 (`choisir`). Si Flow est indisponible (crédits des deux comptes épuisés…), laisser les entrées dans la file.

## Étapes
1. `PYTHONUTF8=1 python scripts/brouillons/circuit_flow.py choisir --slot <matin|midi|soir>`
   (matin = revue de presse ; midi/soir = flux RSS + réseaux sociaux)
   - code 3 = créneau déjà fait aujourd'hui → fin (aucune alerte) ; code 2 = rien de neuf → fin ;
   - code 0 → la dernière ligne JSON donne `ident` et `job`. Lire `job` (image_weserv, image_source, prompt_flow, dossier).
   - `choisir` prend D'ABORD les communiqués publiés par les entreprises / institutions (Djezzy, Algérie Télécom, ministères…), puis
     la presse ; il écarte tout fait déjà publié, en brouillon ou produit par l'autre circuit (anti-doublon). Rien à faire de plus.
   - **On n'anime JAMAIS une image qui montre des personnes réelles** (ministre, président, responsables : la photo EST l'information) ;
     pour ces articles, si le sujet n'est pas sensible, on génère à la place une vidéo **sans personnage** (mode `sans_personnes`).
     Lire `job.video_mode` :
     - `aucune` ou `source` → **ne pas ouvrir Flow** : aller directement à l'étape 9 avec `none` (`source` : la vidéo YouTube du média
       qui accompagne l'article est reprise automatiquement ; `raison_video` explique le choix) ;
     - `image_texte` (image sans texte, sans personne) → vidéo « image + texte » : **importer l'image** (étapes 4-5) et taper `prompt_flow`
       TEL QUEL. Recette de l'éditeur (2026-12-01) : « Génère une vidéo 16/9 illustrant l'idée suivante : « <titre, thème ou texte de l'image> » ». Le prompt exige que le
       texte soit **affiché à l'écran ET lu à voix haute** par une voix off. Ne rien retirer ni raccourcir de ce prompt ;
     - `image_anime` (l'image contient déjà du texte) → **importer l'image** et taper `prompt_flow` TEL QUEL (animation seule, texte de l'image
       conservé, pas de voix off).
     - `sans_personnes` (image avec des responsables, sujet NON sensible : présidence, ministre, dirigeant, signature…) → vidéo d'illustration
       **sans aucun personnage** : **ne PAS importer l'image** (étapes 4-5 ignorées), ouvrir un nouveau projet et taper `prompt_flow` TEL QUEL
       (texte seul : décor sans personne + titre affiché et lu en voix off). Si la vidéo générée montre une personne, un visage ou une silhouette,
       la rejeter et relancer UNE fois, sinon `none`. Les sujets sensibles (décès, accident, armée, élections, justice, corruption, santé
       publique…) restent en `aucune`.
     Après génération, **vérifier avec ffprobe qu'il y a bien une piste audio** pour `image_texte` et `sans_personnes` (la voix off) ; si la vidéo est muette ou
     sans le texte, relancer UNE fois (même prompt) si les crédits le permettent, sinon `none`. Jamais d'autre prompt avec des personnes.
2. Chrome : `tabs_context_mcp`, `tabs_create_mcp`, aller sur `https://flow.google.com/u/1/`. Ouvrir le menu du compte (avatar en haut à droite) :
   l'e-mail doit être bastaps2024@gmail.com (sauf repli décrit ci-dessus) ; **lire le solde** (« N crédits Google Flow »). Si l'e-mail est autre : « Changer de compte » →
   choisir bastaps2024 dans la liste (déjà connecté), sans mot de passe.
   **Si N < 15 sur bastaps2024 : changer de compte → bastaps@gmail.com (Pro)** et lire son solde ; si lui aussi < 15 : pas de vidéo → étape 9 avec `none`.
3. « Nouveau projet ». Les réglages de l'agent sont déjà : vidéo 16:9, ×1, Veo 3.1 Lite (à vérifier via l'icône réglages du panneau de droite).
4. Importer l'image (le sélecteur de fichiers natif est inaccessible) : dans l'onglet Flow, `javascript_tool` :
   `fetch(image_weserv)` → `blob` → `new File([blob],'image.jpg',{type:'image/jpeg'})` → `DataTransfer` → `dispatchEvent(new DragEvent('drop',{dataTransfer}))`
   sur l'élément au centre de la page (`dragenter`, `dragover`, `drop`). Si weserv échoue (403) : même chose avec `image_source`.
   Cliquer « J'accepte » dans le dialogue des droits.
5. Panneau droit : bouton « Ajouter des ingrédients au champ du prompt » → choisir l'image → « Ajouter au prompt ».
   Cliquer dans « Que voulez-vous créer ? », taper `prompt_flow` (texte entier, sans le modifier), envoyer. Flow demande « 1 vidéo, X crédits » :
   cliquer **Toujours approuver dans le projet** (consigne de l'utilisateur du 2026-11-24 ; à défaut **Approuver**) si X ≤ 15, sinon **Refuser** (→ étape 9 avec `none`).
6. Attendre la fin (pourcentage → tuile avec ▶), contrôle toutes les ~20 s, 12 min maximum (sinon → étape 9 avec `none`).
7. Ouvrir la vidéo (clic sur la tuile) → icône téléchargement (haut droite) → **720p** (le 1080p est payant : ne pas cliquer « Mettre à niveau »).
8. Le fichier arrive dans `E:\Mon_Profil\Telechargements` (gestionnaire de téléchargement : un `.tmp` est un mp4 valide).
   Prendre le plus récent (< 3 min, > 500 Ko), vérifier avec `ffprobe` (vidéo + audio, ~8 s), le copier vers `<dossier>\clip.mp4`.
9. `PYTHONUTF8=1 python scripts/brouillons/circuit_flow.py finaliser <ident> <dossier>\clip.mp4`
   (ou `... finaliser <ident> none` sans vidéo) : rédaction IA Smart Ingest PRO, carte interactive, dépôt GitHub du brouillon,
   notification ntfy avec boutons. Code 0 = terminé.
10. Fermer l'onglet ouvert. Fin. Résumer en une ligne (titre du brouillon, avec ou sans vidéo).

## Échec
À chaque blocage (connexion demandée, clip introuvable, script en erreur) :
`PYTHONUTF8=1 python scripts/brouillons/circuit_flow.py alerte "<explication courte>"` puis fermer l'onglet et s'arrêter.
Un problème de Flow seul (quota, refus, délai) n'est PAS un échec : on publie le brouillon sans vidéo (`none`).
Ne pas recommencer plus d'une fois.

## Consignes de l'utilisateur (2026-10-21, permanentes)
- Autorisation permanente d'utiliser Google Flow pour générer la vidéo quand elle est requise.
- Si l'image montre un haut responsable algérien (président, ministre, PDG) : garder l'image, PAS de vidéo (`none`), sauf si l'article/communiqué fournit déjà une vidéo.
- **Décision du 2026-11-27 (remplace « délai 0 »)** : la notification ntfy à boutons (Une / 2e position / Brève / Rejeter) est envoyée et l'utilisateur dispose de **5 minutes** ; sans réponse l'article est publié À LA UNE (position 1). `finaliser` attend la fin de la fenêtre puis lance `publier_choix.py --local` ; les workflows GitHub `brouillons-publier` et `circuit-cloud` (DELAI_MIN=5) servent de filet.
- **Chrome / Flow** : l'invite d'approbation de l'extension Claude in Chrome pour `flow.google.com` ne peut PAS être validée par la session (c'est l'utilisateur qui doit choisir « toujours autoriser ce site » dans les réglages de l'extension). Sans cela, aucune vidéo : le brouillon part sans vidéo. Les boutons DANS Flow (droits de l'image, « Toujours approuver dans le projet », téléchargement 720p) restent autorisés.
- **PC éteint** : Flow exige le Chrome du PC connecté au compte bastaps2024 ; le circuit de repli cloud (GitHub) publie alors l'article SANS vidéo Flow.

## Règles éditoriales ajoutées le 2026-10-28
- Format = Smart Ingest PRO « Générer avec IA » : le corps commence par « Alger, <date> (Algeria Tech) — <chapô> », puis le développement, « À retenir », « Sources ». Position 1.
- **Sources (règle du 2026-11-27)** : toute information tirée de la revue de presse ou de la veille réseaux sociaux se vérifie d'abord à la SOURCE (site de l'entreprise / institution : `redaction.sources_officielles` suit les liens de l'article du média vers le site officiel, puis lit la page) et l'article cite directement l'entreprise ou l'institution, jamais le média seul ; le média n'apparaît que comme « Article relayé par ». Communiqué exact introuvable mais site de l'entité confirmé : on cite son site officiel (`citation_seule`).
- Sources : on cite d'abord la publication d'ORIGINE (site de l'entreprise / institution ou page Facebook officielle). Origine introuvable avec
  plusieurs sites qui publient → « Source : Admin ». Un seul site a publié et les autres le reprennent → on cite ce site.
- Fraîcheur : toute source dont les dates citées en tête sont de plus de 5 jours est écartée (communiqués anciens listés en tête d'un site).
- Ordre des sources : (1) scoops trouvés par l'IA sur sites/pages officiels (scoops.py), (2) communiqués officiels connus (officiels.py), (3) presse.
  Les publications Facebook illisibles sont signalées par ntfy comme « pistes » (elles ne sont jamais inventées).
- Les liens externes d'un article (Sources…) s'ouvrent dans un nouvel onglet.

## Vidéo Flow : règles du 2026-11-30 (voix de Flow, 10 s, titre incrusté)
- La SEULE voix des vidéos est celle de Google Flow : le prompt (`prompt_flow`, déjà prêt) met le titre entre guillemets, dit par une voix off française, « dans les 10 secondes ». Aucune voix de synthèse ajoutée par nous ; la vidéo de repli sans Flow (`video_cloud.py`) a de la MUSIQUE (tapis du site), pas de voix.
- Durée 10 s : choisir le modèle **Omni 1.1 Flash** (paramètres de l'agent → vidéos) = 15 crédits. Omni 1.2 Flash demande 30 crédits (refuser) ; Veo 3.1 Lite fait 8 s. Omni 1.1 Flash est retiré le 5 déc. 2026 : à revoir à cette date.
- Flow ne doit écrire AUCUN texte à l'écran (il écrit mal le français accentué) : le titre est incrusté ensuite par `habillage_flow.py` (automatique dans `finaliser`).
- Test sans rien publier : `finaliser <ident> <clip> --sans-push` avec `CIRCUIT_SUITE=1` (sinon un rejet déclenche la suite automatique du créneau).
