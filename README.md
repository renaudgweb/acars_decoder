# 📡 ACARS Decoder en Temps Réel

Ce programme décode en temps réel les trames ACARS reçues par `acarsdec` (sortie JSON), avec :

* 🔄 Lecture directe de la **sortie JSON** d'`acarsdec -o 4` (parsing robuste, sans scraping texte)
* ⚡ Traitement **asynchrone** (thread worker + queue) : la lecture des trames n'est jamais bloquée par les appels réseau
* 🤖 Décodage lisible par un LLM au choix (**OpenAI, Mistral, Anthropic, OpenRouter, Gemini**), avec **retries** (gérés par le SDK) et **cache** des messages retransmis
* 🏷️ Décodage **local** des labels de service connus (Q0, SQ, _d, …) — pas d'appel API inutile
* 🧹 Filtrage des messages vides ou techniques (**ACK, NAK, TEST, Idle**)
* 🌍 Géocodage des coordonnées **lat/lon** via `geopy` (formats décimaux et DDMM.M, hémisphères N/S/E/W), avec **rate-limiting** (politique Nominatim) et **cache**
* 🗓️ Rotation automatique des fichiers de sortie **par jour**
* 🗑️ Nettoyage automatique des fichiers anciens (**>30 jours**)
* 📜 Journalisation via `logging` avec **rotation** (5 Mo × 3)

---

## ⚙️ Prérequis

* 🐍 **Python 3.11+**
* 📡 `acarsdec` (version TLeconte, avec option `-o 4` pour la sortie JSON)
* 🔑 **Clé API** du fournisseur LLM choisi
* 📦 Modules Python :

  ```bash
  pip install -r requirements.txt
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
ACARS_FREQUENCIES=131.525M,131.550M,131.725M,131.750M,131.850M
ACARS_GAIN=40                            # gain RTL-SDR
ACARS_RTL_DEVICE=0                       # index du dongle
ACARS_RETENTION_DAYS=30                  # conservation des fichiers
ACARS_DEBUG=true                         # false en production
ACARS_QUEUE_SIZE=200                     # taille de la file de traitement
```

---

## 🚀 Usage

```bash
python3 acars_decoder.py
```

Le programme :

* 🧹 Nettoie les anciens fichiers (> `ACARS_RETENTION_DAYS`)
* 📡 Lance `acarsdec -o 4` sur les fréquences configurées
* 📥 Parse chaque trame JSON **en temps réel** et l'empile dans la file
* ⚠️ Filtre les messages vides / purement techniques
* 🏷️ Décode localement les labels de service connus (aucun coût API)
* 🤖 Envoie les messages utiles au LLM choisi (3 tentatives, timeout de 30 s, réponse de 2 phrases)
* 🌎 Géocode les coordonnées (max 1 requête Nominatim/seconde, cache par zone)
* 📝 Génère un fichier journal quotidien (`decoded_YYYY-MM-DD.txt`)
* 🔁 Relance `acarsdec` automatiquement s'il s'arrête (code retour loggé)

---

## 💻 Exécution en arrière-plan

Pour maintenir le script actif même en fermant le terminal, utilisez **screen** ou **tmux**.

| Outil  | Commande                       | Description                             |
| ------ | ------------------------------ | --------------------------------------- |
| screen | `screen -S acars_decoder`      | Crée une session nommée                 |
| screen | `Ctrl + A puis D`              | Détache la session (le script continue) |
| screen | `screen -r acars_decoder`      | Revenir sur la session                  |
| screen | `screen -ls`                   | Lister toutes les sessions              |
| screen | `exit`                         | Quitter la session (arrête le script)   |
| tmux   | `tmux new -s acars_decoder`    | Crée une session nommée                 |
| tmux   | `Ctrl + B puis D`              | Détache la session                      |
| tmux   | `tmux attach -t acars_decoder` | Revenir sur la session                  |
| tmux   | `tmux ls`                      | Lister toutes les sessions              |
| tmux   | `exit`                         | Quitter la session                      |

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

* ⏳ Conçu pour tourner en continu, **screen** ou **tmux** recommandé (ou une unité systemd).
* 📂 Fichiers organisés par jour pour éviter un fichier massif.
* 🔍 `ACARS_DEBUG=true` trace toutes les trames ignorées/décodées dans `decoder.log`.
* 🗑️ Nettoyage automatique des fichiers > `ACARS_RETENTION_DAYS`.
* 💰 Les labels de service (Q0, Q1, SQ, _d, :;, 5U) sont décodés localement : la facture du LLM ne couvre que les messages à contenu réel. Un message identique (même label, même texte) n'est payé qu'une fois tant qu'il est en cache.
* 📊 Chaque appel facturé écrit une ligne `[COÛT] label=… entrée=… sortie=…` (tokens) dans `decoder.log`, pour repérer les labels les plus chers.
* 🌐 Le cache de géocodage regroupe les positions par ~10 km (arrondi à 0,1°).

---

## 📜 Licence

🆓 **Libre** : utilisable et modifiable pour un usage personnel ou professionnel.
⚠️ **Sans garantie**.
