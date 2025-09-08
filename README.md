# 📡 ACARS Decoder en Temps Réel

Ce programme permet de décoder en temps réel les trames ACARS reçues par `acarsdec`, avec des fonctionnalités avancées :

* 🔄 Lecture directe des trames ACARS **sans fichier intermédiaire**
* 🤖 Décodage lisible via l’API OpenAI (**GPT-4o-mini**)
* 🧹 Filtrage des messages vides ou techniques (**ACK, NAK, TEST, Idle**)
* 🧩 Regroupement des blocs **multi-lignes** pour un décodage précis
* 🌍 Géocodage des coordonnées **lat/lon** via `geopy` (ville la plus proche)
* 🗓️ Rotation automatique des fichiers de sortie **par jour**
* 🗑️ Nettoyage automatique des fichiers anciens (**>30 jours**)
* 🐞 Mode **debug** optionnel pour tracer tous les messages

---

## ⚙️ Prérequis

* 🐍 **Python 3.9+**
* 📡 `acarsdec` installé et fonctionnel
* 🔑 Compte OpenAI et **clé API**
* 📦 Modules Python :

  ```bash
  pip install openai python-dotenv geopy
  ```
* 📄 Fichier `.env` avec la clé API :

  ```
  OPENAI_API_KEY=ta_cle_api
  ```

---

## ⚙️ Configuration

* 📁 Chemin de sortie personnalisable :

  ```python
  OUTPUT_DIR = "/var/www/html/sdr/logs/"
  LOG_FILE = "/var/www/html/sdr/decoder.log"
  ```
* 📻 Fréquences surveillées :

  ```python
  FREQUENCIES = ["131.525M", "131.550M", "131.725M", "131.750M", "131.850M"]
  ```
* 🔍 Mode debug :

  ```python
  DEBUG = True  # True pour debug, False pour production
  ```
* ⏳ Durée de conservation :

  ```python
  RETENTION_DAYS = 30
  ```

---

## 🚀 Usage

Lancer le script :

```bash
python3 acars_decoder.py
```

Le programme :

* 🧹 Nettoie les anciens fichiers (> `RETENTION_DAYS`)
* 📡 Lance `acarsdec` sur les fréquences configurées
* 📥 Lit les trames **en temps réel**
* ⚠️ Filtre les messages inutiles
* 🧩 Regroupe les blocs multi-lignes
* 🤖 Envoie chaque bloc à OpenAI pour décodage
* 📝 Génère un fichier journal quotidien (`decoded_YYYY-MM-DD.txt`)
* 🌎 Géocode les coordonnées (ville la plus proche)
* 📜 Enregistre tout dans `decoder.log` si `DEBUG` est activé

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
=== 📡 Nouveau message (2025-08-27 03:48:50 UTC) ===
--- Trame brute ---
[#3 (F:131.725 L:-53.7 E:0) 27/08/2025 03:48:50.356 --------------------------------
Mode : 2 Label : H1 Id : 4 Nak
Aircraft reg: N174DZ Flight id: DL0232
No: D89A
Sublabel: DF
Reassembly: skipped
239N174DZ0232082725034819810 4490   447389-23-52243 7212-167 27800
 251 504 0961272100B0/9WKJFKLIRN
--- Décodage ---
Message ACARS du vol **DL0232 (N174DZ)**, sous-label DF.
Reassembly skipped. Contenu technique ignoré.
--- Localisation probable ---
🗼 **Paris**
============================================================
```

---

## 💡 Notes

* ⏳ Conçu pour tourner en continu, **screen** ou **tmux** recommandé pour maintien en arrière-plan.
* 📂 Fichiers organisés par jour pour éviter un fichier massif.
* 🔍 Le mode debug trace **toutes les trames** dans `decoder.log`.
* 🗑️ Nettoyage automatique des fichiers > `RETENTION_DAYS` pour éviter que le répertoire de logs ne grossisse.

---

## 📜 Licence

🆓 **Libre** : utilisable et modifiable pour un usage personnel ou professionnel.
⚠️ **Sans garantie**.
