# 📡 ACARS Decoder en Temps Réel

Ce programme décode en temps réel les trames ACARS reçues par `acarsdec` (sortie JSON), avec :

* 🔄 Lecture directe de la **sortie JSON** d'`acarsdec -o 4` (parsing robuste, sans scraping texte)
* ⚡ Traitement **asynchrone** (thread worker + queue) : la lecture des trames n'est jamais bloquée par les appels réseau
* 🤖 Décodage lisible par un LLM au choix (**OpenAI, Mistral, Anthropic, OpenRouter, Gemini**), avec **retries** (gérés par le SDK) et **cache** des messages retransmis
* 🏷️ Décodage **local** des labels de service connus (SQ, Q1, 5U, …) — pas d'appel API inutile
* 🧹 Filtrage des messages vides ou techniques (**ACK, NAK, TEST, Idle**)
* 🌍 Géocodage des coordonnées **lat/lon** via `geopy` (formats décimaux et DDMM.M, collés ou séparés, hémisphères N/S/E/W), avec **rate-limiting** (politique Nominatim) et **cache**
* 🗓️ Rotation automatique des fichiers de sortie **par jour**
* 🗑️ Nettoyage automatique des fichiers anciens (**>30 jours**)
* 📜 Journalisation via `logging` avec **rotation** (5 Mo × 3)

---

## ⚙️ Prérequis

* 🐍 **Python 3.11+**
* 📡 `acarsdec` (version TLeconte, avec option `-o 4` pour la sortie JSON)
* 🔑 **Clé API** du fournisseur LLM choisi

---

## 📦 Installation

Sur Debian, Ubuntu ou Raspberry Pi OS. Les modules Python s'installent dans un environnement virtuel (`.venv`), qui fournit son propre `pip` :

```bash
sudo apt install git python3-venv
git clone https://github.com/renaudgweb/acars_decoder.git
cd acars_decoder
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Pour vérifier l'installation, sans dongle ni appel API payant :

```bash
.venv/bin/python test_acars_decoder.py   # doit afficher OK
```

Pour mettre à jour plus tard :

```bash
git pull
.venv/bin/pip install -r requirements.txt
```

---

## ⚙️ Configuration

### Fournisseur et modèle : `config.toml`

Le fournisseur se choisit avec la ligne `provider`, et le modèle dans la section correspondante :

```toml
provider = "mistral"

[mistral]
base_url = "https://api.mistral.ai/v1"
model = "ministral-8b-latest"
max_tokens = 150
```

Les autres lignes d'une section sont envoyées telles quelles à l'API (`temperature`, `reasoning_effort`, …). Pour ajouter un fournisseur compatible OpenAI, il suffit d'ajouter une section.

⚠️ Les modèles qui « raisonnent » facturent ces tokens en sortie et les comptent dans la limite de tokens. Si le journal indique `réponse vide (finish_reason=length)`, augmentez la limite ou baissez `reasoning_effort`.

### Clés API et autres réglages : `.env`

Seule la clé du fournisseur choisi est obligatoire. Les autres valeurs indiquées sont celles par défaut :

```bash
OPENAI_API_KEY=ta_cle_api                # nom de la section de config.toml + _API_KEY
MISTRAL_API_KEY=
ANTHROPIC_API_KEY=
OPENROUTER_API_KEY=
GEMINI_API_KEY=
ACARS_OUTPUT_DIR=/var/www/html/sdr/logs/ # répertoire de sortie
ACARS_LOG_FILE=/var/www/html/sdr/logs/decoder.log
ACARS_FREQUENCIES=131.525,131.550,131.725,131.825,131.850 # Europe, en MHz
ACARS_GAIN=40                            # gain RTL-SDR
ACARS_RTL_DEVICE=0                       # index du dongle
ACARS_RETENTION_DAYS=30                  # conservation des fichiers
ACARS_DEBUG=false                        # true pour tracer chaque trame
ACARS_QUEUE_SIZE=200                     # taille de la file de traitement
```

---

## 🚀 Usage

```bash
.venv/bin/python acars_decoder.py
```

Les messages sont écrits dans le fichier du jour. Pour les afficher sur la sortie standard à la place, sans rien écrire dans ce fichier :

```bash
.venv/bin/python acars_decoder.py --stdout
```

Les erreurs et les coûts restent dans `decoder.log` dans les deux cas.

Le programme :

* 📡 Lance `acarsdec -o 4` sur les fréquences configurées
* 📥 Parse chaque trame JSON **en temps réel** et l'empile dans la file
* ⚠️ Filtre les messages vides / purement techniques
* 🏷️ Décode localement les labels de service connus (aucun coût API)
* 🤖 Envoie les messages utiles au LLM choisi (3 tentatives, timeout de 30 s, réponse de 2 phrases)
* 🌎 Géocode les coordonnées en nom de ville (max 1 requête Nominatim/seconde, cache par zone)
* 📝 Génère un fichier journal quotidien (`decoded_YYYY-MM-DD.txt`), daté de l'heure de réception
* 🧹 Supprime chaque jour les anciens fichiers (> `ACARS_RETENTION_DAYS`)
* 🔁 Relance `acarsdec` automatiquement s'il s'arrête (code retour loggé)

---

## 💻 Exécution en arrière-plan

Un service **systemd** démarre le décodeur avec la machine et le relance s'il s'arrête. Créez `/etc/systemd/system/acars-decoder.service` en adaptant l'utilisateur et le chemin :

```ini
[Unit]
Description=Decodeur ACARS
Wants=network-online.target
After=network-online.target

[Service]
User=votre_utilisateur
ExecStart=/chemin/vers/acars_decoder/.venv/bin/python /chemin/vers/acars_decoder/acars_decoder.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

L'utilisateur doit pouvoir accéder au dongle RTL-SDR et écrire dans `ACARS_OUTPUT_DIR`.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now acars-decoder
systemctl status acars-decoder
```

---

## 📋 Exemple de sortie

```
=== Nouveau message (2025-08-27 03:48:50 UTC) ===
--- Trame brute ---
Vol: DL0232 | Immat: N174DZ | Label: H1 | Fréquence: 131.725 MHz
239N174DZ0232082725034819810 4490   447389-23-52243 7212-167 27800
 251 504 0961272100B0/9WKJFKLIRN
--- Décodage ---
Message ACARS du vol **DL0232 (N174DZ)**, sous-label DF.
Contenu technique de maintenance.
--- Localisation probable ---
Paris
============================================================
```

---

## 💡 Notes

* 📻 Toutes les fréquences sont écoutées en même temps. Elles doivent tenir dans une bande de 2 MHz (16 au maximum avec acarsdec 3.7).
* 📥 Si la file de traitement est pleine (API en panne, par exemple), les messages sont écrits bruts avec la mention `[NON DÉCODÉ]`.
* ⏳ Conçu pour tourner en continu, de préférence avec le service systemd ci-dessus.
* 📂 Fichiers organisés par jour pour éviter un fichier massif.
* 🔍 `ACARS_DEBUG=true` trace toutes les trames ignorées/décodées dans `decoder.log`.
* 🗑️ Nettoyage automatique des fichiers > `ACARS_RETENTION_DAYS`.
* 💰 Les labels de service (Q1, SQ, :;, 5U) sont décodés localement : la facture du LLM ne couvre que les messages à contenu réel. Un message identique (même label, même texte) n'est payé qu'une fois tant qu'il est en cache.
* 📊 Chaque appel facturé écrit une ligne `[COÛT] label=… entrée=… sortie=…` (tokens) dans `decoder.log`, pour repérer les labels les plus chers.
* 🌐 Le cache de géocodage regroupe les positions par ~10 km (arrondi à 0,1°).

---

## 📜 Licence

🆓 **Libre** : utilisable et modifiable pour un usage personnel ou professionnel.
⚠️ **Sans garantie**.
