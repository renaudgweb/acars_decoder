#!/usr/bin/env python3
"""Décodeur ACARS temps réel.

Lit la sortie JSON d'acarsdec (-o 4), filtre les messages techniques,
décode les labels connus localement, envoie le reste à un LLM,
géocode les positions et écrit un fichier journalier.
"""
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import tomllib
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from logging.handlers import RotatingFileHandler

import openai
from dotenv import load_dotenv
from geopy.extra.rate_limiter import RateLimiter
from geopy.geocoders import Nominatim

# -------------------------------
# CONFIGURATION (.env ; fournisseur et modèle LLM dans config.toml)
# -------------------------------
load_dotenv()

OUTPUT_DIR = os.getenv("ACARS_OUTPUT_DIR", "/var/www/html/sdr/logs/")
LOG_FILE = os.getenv("ACARS_LOG_FILE", "/var/www/html/sdr/logs/decoder.log")
FREQUENCIES = os.getenv(
    "ACARS_FREQUENCIES", "131.525M,131.550M,131.725M,131.750M,131.850M"
).split(",")
GAIN = os.getenv("ACARS_GAIN", "40")
RTL_DEVICE = os.getenv("ACARS_RTL_DEVICE", "0")
RETENTION_DAYS = int(os.getenv("ACARS_RETENTION_DAYS", "30"))
DEBUG = os.getenv("ACARS_DEBUG", "true").lower() in ("1", "true", "yes")
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.toml")
QUEUE_SIZE = int(os.getenv("ACARS_QUEUE_SIZE", "200"))

os.makedirs(OUTPUT_DIR, exist_ok=True)

# -------------------------------
# LOGGING
# -------------------------------
logger = logging.getLogger("acars_decoder")
logger.setLevel(logging.DEBUG if DEBUG else logging.INFO)
_handler = RotatingFileHandler(LOG_FILE, maxBytes=5_000_000, backupCount=3)
_handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s"))
logger.addHandler(_handler)

# -------------------------------
# FOURNISSEUR LLM (config.toml + clé dans .env)
# -------------------------------
def load_llm(config: dict) -> tuple[openai.OpenAI, dict]:
    """Retourne le client et les paramètres de requête du fournisseur choisi.

    Tous les fournisseurs passent par le SDK OpenAI, via leur API compatible.
    """
    name = config.get("provider")
    params = config.get(name)
    if not isinstance(params, dict):
        raise SystemExit(f"config.toml : aucune section [{name}] pour provider = {name!r}")
    for field in ("base_url", "model"):
        if not params.get(field):
            raise SystemExit(f"config.toml : {field} manquant dans [{name}]")
    key_name = f"{name.upper()}_API_KEY"
    api_key = os.getenv(key_name)
    if not api_key:
        raise SystemExit(f"{key_name} manquante dans le .env")
    params = dict(params)
    # timeout : le défaut du SDK (10 min) pourrait bloquer le worker
    client = openai.OpenAI(api_key=api_key, base_url=params.pop("base_url"), timeout=30)
    return client, params

with open(CONFIG_FILE, "rb") as _f:
    llm_client, LLM_PARAMS = load_llm(tomllib.load(_f))

# -------------------------------
# GÉOCODAGE (rate-limité + cache)
# -------------------------------
geolocator = Nominatim(user_agent="acars_decoder")
# Politique Nominatim : 1 requête/seconde maximum
_reverse = RateLimiter(geolocator.reverse, min_delay_seconds=1.1, max_retries=1)
_geo_cache: dict = {}

# -------------------------------
# LABELS DE SERVICE (décodés localement, pas d'appel LLM)
# -------------------------------
SERVICE_LABELS = {
    "Q0": "Test de liaison (link test) — aucun contenu utile.",
    "Q1": "Notification départ/arrivée automatique (OOOI).",
    "SQ": "Squitter — signal périodique d'une station sol.",
    "_d": "Accusé de réception sans données (mode demande).",
    ":;": "Commande de fréquence de la station sol.",
    "5U": "Demande météo automatique.",
}

def now_utc() -> datetime:
    return datetime.now(timezone.utc)

# -------------------------------
# UTILITAIRES
# -------------------------------
def cleanup_old_files():
    """Supprime les fichiers de sortie plus vieux que RETENTION_DAYS."""
    cutoff = now_utc() - timedelta(days=RETENTION_DAYS)
    for f in os.listdir(OUTPUT_DIR):
        if f.startswith("decoded_") and f.endswith(".txt"):
            path = os.path.join(OUTPUT_DIR, f)
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)
                if mtime < cutoff:
                    os.remove(path)
                    logger.debug("[NETTOYAGE] suppression %s", f)
            except OSError as e:
                logger.error("Erreur suppression %s: %s", f, e)

@lru_cache(maxsize=2000)
def decode_with_llm(label: str, text: str) -> str:
    """Appel LLM, mis en cache pour ne pas repayer les retransmissions.

    Les retries sont gérés par le SDK ; une erreur est levée, donc jamais
    mise en cache.
    """
    response = llm_client.chat.completions.create(
        **LLM_PARAMS,
        messages=[
            {
                "role": "system",
                "content": (
                    "Explique ce message ACARS en français simple, en 2 phrases "
                    "maximum. Si le contenu est illisible ou propriétaire, "
                    "dis-le sans deviner."
                ),
            },
            {"role": "user", "content": f"Label: {label}\n{text}"},
        ],
    )
    logger.info("[COÛT] label=%s entrée=%d sortie=%d", label,
                response.usage.prompt_tokens, response.usage.completion_tokens)
    choice = response.choices[0]
    if not choice.message.content:
        # Typiquement : limite de tokens épuisée par le raisonnement du modèle
        raise RuntimeError(f"réponse vide (finish_reason={choice.finish_reason})")
    return choice.message.content.strip()

# -------------------------------
# EXTRACTION DE POSITION
# -------------------------------
# Hémisphère en préfixe : N43.62 W001.23 / N 4337.2 W 00113.8
_PREFIX_RE = re.compile(
    r"([NS])\s*(\d{1,4}(?:\.\d+)?)[ ,;/]+([EW])\s*(\d{1,5}(?:\.\d+)?)"
)
# Hémisphère en suffixe : 43.62N 001.23W
_SUFFIX_RE = re.compile(
    r"(\d{1,4}(?:\.\d+)?)\s*([NS])[ ,;/]+(\d{1,5}(?:\.\d+)?)\s*([EW])"
)

def _to_decimal(value: str, hemisphere: str, is_lat: bool) -> float | None:
    """Convertit une coordonnée décimale ou DDMM.M en degrés décimaux signés.

    Le format DDMM.M se reconnaît au nombre de chiffres de la partie
    entière (4+ pour une latitude, 5 pour une longitude), pas à la valeur :
    "00113.8" = 1°13.8' alors que "113.8" = 113.8° décimaux.
    """
    val = float(value)
    max_deg = 90 if is_lat else 180
    int_digits = len(value.split(".")[0])
    is_ddmm = int_digits >= (4 if is_lat else 5) or val > max_deg
    if is_ddmm:
        deg = int(val // 100)
        minutes = val - deg * 100
        if minutes >= 60:
            return None
        val = deg + minutes / 60
    if val > max_deg:
        return None
    return -val if hemisphere in ("S", "W") else val

def extract_location(text: str) -> str:
    match = _PREFIX_RE.search(text)
    if match:
        lat_h, lat_v, lon_h, lon_v = match.groups()
    else:
        match = _SUFFIX_RE.search(text)
        if not match:
            return ""
        lat_v, lat_h, lon_v, lon_h = match.groups()

    lat = _to_decimal(lat_v, lat_h, is_lat=True)
    lon = _to_decimal(lon_v, lon_h, is_lat=False)
    if lat is None or lon is None:
        return ""

    cache_key = (round(lat, 1), round(lon, 1))
    if cache_key in _geo_cache:
        return _geo_cache[cache_key]

    try:
        location = _reverse((lat, lon), language="fr", timeout=10)
        result = location.address.split(",")[0] if location and location.address else ""
    except Exception as e:
        logger.error("Erreur géocodage %s,%s: %s", lat, lon, e)
        result = ""
    _geo_cache[cache_key] = result
    return result

# -------------------------------
# FILTRAGE
# -------------------------------
def should_ignore(msg: dict) -> bool:
    """Ignore les messages sans contenu exploitable."""
    text = (msg.get("text") or "").strip()
    if not text:
        return True
    # Trames purement techniques : le texte entier est un mot-clé de service
    if re.fullmatch(r"(ACK|NAK|IDLE|TEST)[\s.]*", text, re.IGNORECASE):
        return True
    return False

def get_output_file() -> str:
    today = now_utc().strftime("%Y-%m-%d")
    return os.path.join(OUTPUT_DIR, f"decoded_{today}.txt")

def format_raw(msg: dict) -> str:
    """Résumé lisible des champs JSON d'acarsdec."""
    parts = []
    if msg.get("flight"):
        parts.append(f"Vol: {msg['flight']}")
    if msg.get("tail"):
        parts.append(f"Immat: {msg['tail']}")
    if msg.get("label"):
        parts.append(f"Label: {msg['label']}")
    if msg.get("freq"):
        parts.append(f"Fréquence: {msg['freq']} MHz")
    header = " | ".join(parts)
    text = (msg.get("text") or "").strip()
    return f"{header}\n{text}" if text else header

def write_decoded(raw: str, decoded: str, location: str):
    timestamp = now_utc().strftime("%Y-%m-%d %H:%M:%S UTC")
    block = (
        f"\n=== Nouveau message ({timestamp}) ===\n"
        f"--- Trame brute ---\n{raw}\n"
        f"--- Décodage ---\n{decoded}\n"
    )
    if location:
        block += f"--- Localisation probable ---\n{location}\n"
    block += "=" * 60 + "\n"
    with open(get_output_file(), "a") as out:
        out.write(block)

# -------------------------------
# TRAITEMENT (thread worker)
# -------------------------------
message_queue: "queue.Queue[dict]" = queue.Queue(maxsize=QUEUE_SIZE)

def process_message(msg: dict):
    raw = format_raw(msg)
    text = (msg.get("text") or "").strip()
    label = (msg.get("label") or "").strip()

    if should_ignore(msg):
        logger.debug("[IGNORÉ] %s", raw[:120])
        return

    # Labels de service connus : décodage local, pas d'appel API
    if label in SERVICE_LABELS:
        write_decoded(raw, SERVICE_LABELS[label], "")
        logger.debug("[LOCAL] label %s décodé sans LLM", label)
        return

    try:
        decoded = decode_with_llm(label, text)
    except Exception as e:  # quoi qu'il arrive, la trame brute doit être écrite
        logger.error("Erreur API LLM: %s", e)
        decoded = f"[ERREUR API] {e}"
    location = extract_location(text)
    write_decoded(raw, decoded, location)

def worker():
    while True:
        msg = message_queue.get()
        try:
            process_message(msg)
        except Exception as e:
            logger.error("Erreur traitement message: %s", e)
        finally:
            message_queue.task_done()

# -------------------------------
# ACARSDEC (thread lecteur)
# -------------------------------
def run_acarsdec():
    """Lance acarsdec en sortie JSON (-o 4) et alimente la queue."""
    process = subprocess.Popen(
        ["acarsdec", "-o", "4", "-g", GAIN, "-r", RTL_DEVICE] + FREQUENCIES,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                # Bannière de démarrage ou message d'état d'acarsdec
                logger.debug("[NON-JSON] %s", line[:200])
                continue
            try:
                message_queue.put_nowait(msg)
            except queue.Full:
                logger.warning("Queue pleine, message perdu (vol %s)",
                               msg.get("flight", "?"))
    except Exception as e:
        logger.error("Erreur lecture acarsdec: %s", e)
        process.terminate()
    finally:
        stderr = process.stderr.read() if process.stderr else ""
        rc = process.wait()
        logger.error("acarsdec terminé (code %s). stderr: %s", rc, stderr[-500:])

# -------------------------------
# MAIN
# -------------------------------
def main():
    print("🚀 Décodeur ACARS (JSON, worker asynchrone, géocodage, nettoyage)...")
    threading.Thread(target=worker, daemon=True, name="worker").start()
    while True:
        try:
            cleanup_old_files()
            run_acarsdec()
        except Exception as e:
            logger.error("Crash principal: %s", e)
        time.sleep(5)

if __name__ == "__main__":
    main()
