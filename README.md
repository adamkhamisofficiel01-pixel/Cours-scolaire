# Guiray fi Tchad : site des cours

Flask + base de données (SQLite en local, ou PostgreSQL / Supabase). Les cours sont stockés dans le backend (plus de Google Drive).
Les visiteurs n'ont ni compte ni lien de connexion ; seul l'admin ajoute/supprime.

## Installation (en local)

    python -m venv .venv && source .venv/bin/activate      # Windows : .venv\Scripts\activate
    pip install -r requirements.txt
    python app.py setup        # choisit le mot de passe admin et affiche l'adresse secrète
    python app.py              # http://127.0.0.1:5000

`setup` affiche une adresse du type `/a/AbC123xYz.../` : c'est la **seule** porte d'entrée
de l'administration (aucun lien sur le site, toute autre adresse renvoie 404), et elle demande
en plus le mot de passe. Pour la revoir : `python app.py show-url`.
Pour la changer : `python app.py setup --new-slug`.

## Base de données : SQLite ou Supabase (PostgreSQL)

Le site choisit la base selon la variable `DATABASE_URL` :

- **absente** : SQLite, fichier `data/school.db` (parfait pour travailler en local) ;
- **présente** (`postgresql://...`) : PostgreSQL, par exemple **Supabase**.

Passer sur Supabase :

1. Sur supabase.com, créez un projet (notez le mot de passe de la base).
2. Cliquez sur **Connect** et copiez la chaîne de connexion qui correspond à votre cas :

   | Votre cas | Chaîne à copier | Port |
   |---|---|---|
   | Votre ordinateur ou un serveur classique, réseau IPv4 (le plus courant) | **Session pooler** | 5432 |
   | Hébergement « serverless » (fonctions courtes, comme Vercel) | **Transaction pooler** | 6543 |
   | Serveur en IPv6, ou option IPv4 payante de Supabase | Direct connection | 5432 |

   La connexion directe n'est en IPv6 que sur l'offre gratuite : sur un réseau IPv4 seul, elle échoue.
3. Copiez `.env.example` en `.env` et collez la chaîne dans `DATABASE_URL`, en remplaçant
   `[YOUR-PASSWORD]` par votre mot de passe et en ajoutant `?sslmode=require` à la fin.
   Si le mot de passe contient des caractères spéciaux (`@ # / : ? %`), encodez-le d'abord :
   `python -c "import urllib.parse; print(urllib.parse.quote('MON_MOT_DE_PASSE', safe=''))"`.
   Le fichier `.env` est ignoré par Git : ne le publiez jamais.
4. `pip install -r requirements.txt`
5. Copiez vos données existantes : `python migrate_sqlite_to_postgres.py`
   (niveaux, cours, mot de passe et adresse admin ; la base SQLite n'est jamais modifiée.
   Relancer avec `--replace` remplace les cours déjà copiés).
6. `python app.py` : le site lit et écrit maintenant dans Supabase.

Pour revenir à SQLite : mettez `DATABASE_URL` en commentaire dans `.env`.

Sécurité propre à Supabase : tout projet Supabase possède une API publique (clé « anon ») qui peut,
selon la configuration, lire ou modifier les tables du schéma `public`. Notre site ne l'utilise pas
(il parle directement à PostgreSQL), donc au démarrage il **verrouille ses tables** : sécurité au
niveau des lignes activée et droits retirés aux rôles `anon` et `authenticated`. C'est important car la
table `settings` contient le mot de passe haché et l'adresse secrète de l'administration.
Ne mettez jamais `DATABASE_URL`, ni une clé `service_role`, dans le code ou dans Git.

À savoir :

- **Les PDF ne sont pas dans la base** : ils restent dans `data/uploads/`. Pour un hébergement sans disque
  persistant (par exemple Vercel), il faudra aussi déplacer les PDF vers un stockage de fichiers.
- **Pause des projets gratuits** : Supabase met en pause un projet de l'offre gratuite qui reçoit trop peu
  d'activité pendant 7 jours (un e-mail d'avertissement est envoyé avant). Le site renvoie alors des erreurs
  jusqu'à ce que vous cliquiez sur **Resume project** dans le tableau de bord. Un site visité chaque jour
  l'évite en général ; une offre payante ne se met jamais en pause.
- Le site désactive les « requêtes préparées », ce que le mode transaction du pooler exige, et teste chaque
  connexion avant de s'en servir : si le pooler ou le serveur la coupe, le site en rouvre une neuve.
- `DB_POOL_MAX` (défaut 4) limite les connexions par processus, `DB_CONNECT_TIMEOUT` (défaut 30 s) l'attente
  d'une connexion.

## Icônes des niveaux

Les icônes sont des balises `<i class="fa-solid fa-...">` (Font Awesome Free 7, hébergé dans
`static/vendor/fontawesome/`, aucun service externe). Pour en changer une, modifiez la 3e valeur
du niveau dans la liste `LEVELS` de `app.py` (par exemple `"fa-solid fa-atom"`) et relancez le site :
la base est mise à jour toute seule. Un simple emoji (`"📖"`) fonctionne aussi. Catalogue des
icônes : fontawesome.com/search?ic=free. Licence : icônes CC BY 4.0, polices SIL OFL 1.1, code MIT
(`static/vendor/fontawesome/LICENSE.txt`).

## Utilisation

- Ajouter un cours : niveau + titre + texte (jusqu'à 20 millions de caractères) et/ou fichier (PDF ou image).
- **Import en lot** : choisissez un niveau et sélectionnez tous vos anciens fichiers Drive d'un coup
  (un cours par fichier, titre = nom du fichier).
- Supprimer : bouton rouge (supprime aussi le fichier sur le disque).
- Côté visiteur : niveau -> liste des cours -> le cours s'affiche directement dans la page, dans une grande fenêtre, avec réglage de la taille (− / +). Pas de bouton de téléchargement.
  Chaque cours a un lien partageable (`/#cours/12`), pratique pour WhatsApp.

## Mise en ligne

    gunicorn app:app          # ou le WSGI de votre hébergeur
    COOKIE_SECURE=1           # à définir dès que le site est en HTTPS

- Le dossier `data/` (fichiers PDF, clé secrète, et la base si vous restez sur SQLite) doit être
  **persistant** et **sauvegardé** (variable `DATA_DIR` pour le déplacer). Avec Supabase, la base est
  hébergée chez Supabase (voir les options de sauvegarde de votre offre) mais `data/uploads/` reste à sauvegarder. Certains hébergeurs gratuits effacent le disque
  à chaque redémarrage : vérifiez avant de choisir.
- Ne publiez jamais `data/` sur GitHub (déjà dans `.gitignore`).
- Taille max par fichier : 50 Mo (`MAX_UPLOAD_MB`).

## Affichage des cours

Les PDF sont dessinés page par page dans la fenêtre du site (bibliothèque PDF.js de Mozilla, incluse dans
`static/vendor/pdfjs/`, aucun service externe). Seules les pages proches de l'écran sont chargées : les très
longs cours restent fluides. Les fichiers ne sont servis qu'au lecteur du site : ouvrir l'adresse d'un fichier
à la main donne une page 404, et le navigateur n'en garde pas de copie.
Limite : ceci retire toute option de téléchargement, mais personne ne peut empêcher à 100 % une capture d'écran
ou un utilisateur technique de récupérer ce que son navigateur affiche.
Formats acceptés : PDF, PNG, JPG (les formats Word/PowerPoint ne peuvent pas être affichés dans la page :
convertissez-les en PDF).

## Sécurité en place

Mot de passe haché, adresse admin secrète, jeton CSRF, blocage 15 min après 5 échecs,
fichiers contrôlés (extension + contenu réel), noms aléatoires sur le disque, texte des cours
toujours échappé, en-têtes CSP/nosniff, admin non indexé.
Derrière un proxy, le blocage anti-essais voit l'IP du proxy : activez `ProxyFix` si besoin.

## Fichiers de l'ancien site

`index.html` (images en base64), `cours.html`, `prepa.html` et `style.css` sont remplacés par
`templates/` + `static/`. Les anciennes adresses `/cours.html` et `/prepa.html` sont redirigées.
