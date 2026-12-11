# N'djamena University : site des cours

Flask + base de données (SQLite en local, ou PostgreSQL / Neon). Les cours sont stockés dans le backend (plus de Google Drive).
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

## Base de données : SQLite ou Neon (PostgreSQL)

Le site choisit la base selon la variable `DATABASE_URL` :

- **absente** : SQLite, fichier `data/school.db` (parfait pour travailler en local) ;
- **présente** (`postgresql://...`) : PostgreSQL, par exemple **Neon**.

Passer sur Neon :

1. Sur neon.com, créez un projet, puis **Connect** et copiez la chaîne de connexion **pooled**
   (le nom d'hôte contient `-pooler`).
2. Copiez `.env.example` en `.env` et collez-y la chaîne dans `DATABASE_URL`.
   Le fichier `.env` est ignoré par Git : ne le publiez jamais, il contient le mot de passe de la base.
3. `pip install -r requirements.txt`
4. Copiez vos données existantes : `python migrate_sqlite_to_postgres.py`
   (niveaux, cours, mot de passe et adresse admin ; la base SQLite n'est jamais modifiée.
   Relancer avec `--replace` remplace les cours déjà copiés).
5. `python app.py` : le site lit et écrit maintenant dans Neon.

Pour revenir à SQLite : mettez `DATABASE_URL` en commentaire dans `.env`.

À savoir :

- **Les PDF ne sont pas dans Neon** : ils restent dans `data/uploads/` (Neon est une base de données,
  pas un stockage de fichiers). Pour un hébergement sans disque persistant (par exemple Vercel),
  il faudra aussi déplacer les PDF vers un stockage de fichiers.
- Une base Neon se **met en veille** après un moment d'inactivité : la première visite suivante
  peut prendre quelques secondes. Le site rouvre alors seul ses connexions (réserve de connexions
  testée avant chaque usage), sans erreur.
- `DB_POOL_MAX` (défaut 4) limite les connexions par processus, `DB_CONNECT_TIMEOUT` (défaut 30 s)
  laisse le temps au réveil de la base.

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
  **persistant** et **sauvegardé** (variable `DATA_DIR` pour le déplacer). Avec Neon, la base est
  sauvegardée côté Neon (voir ses options) mais `data/uploads/` reste à sauvegarder. Certains hébergeurs gratuits effacent le disque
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
