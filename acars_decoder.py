#!/usr/bin/env python3
"""Décodeur ACARS temps réel.

Lit la sortie JSON d'acarsdec (-o 4), filtre les messages techniques,
décode les labels connus localement, envoie le reste à un LLM,
géocode les positions et écrit un fichier journalier (ou, avec --stdout,
affiche les messages sur la sortie standard).
"""
import argparse
import json
import logging
import os
import queue
import re
import subprocess
import sys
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
# Écoutées en parallèle par acarsdec ; elles doivent tenir dans une bande de 2 MHz
FREQUENCIES = os.getenv(
    "ACARS_FREQUENCIES", "131.525,131.550,131.725,131.825,131.850"
).split(",")
GAIN = os.getenv("ACARS_GAIN", "40")
RTL_DEVICE = os.getenv("ACARS_RTL_DEVICE", "0")
RETENTION_DAYS = int(os.getenv("ACARS_RETENTION_DAYS", "30"))
DEBUG = os.getenv("ACARS_DEBUG", "false").lower() in ("1", "true", "yes")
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
# Politique Nominatim : 1 requête/seconde maximum.
# swallow_exceptions=False : sinon une panne est indiscernable de « aucun résultat »
_reverse = RateLimiter(geolocator.reverse, min_delay_seconds=1.1, max_retries=0,
                       swallow_exceptions=False)
_geo_cache: dict = {}

# -------------------------------
# LABELS DE SERVICE (décodés localement, pas d'appel LLM)
# -------------------------------
SERVICE_LABELS = {
    "Q1": "Notification départ/arrivée automatique (OOOI).",
    "SQ": "Squitter — signal périodique d'une station sol.",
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
# Dixièmes de minute sans point : N43362W001138 = N4336.2W00113.8
_TENTHS_RE = re.compile(r"([NS])(\d{4})(\d)([ ,;/]*[EW])(\d{5})(\d)(?!\d)")
_POSITION_RES = [re.compile(p) for p in (
    # Formats collés, au nombre de chiffres strict pour éviter les faux positifs
    # N4336.2W00113.8 / N43.620W001.230
    r"(?P<ns>[NS])(?P<lat>\d{4}(?:\.\d+)?|\d{2}\.\d+)"
    r"(?P<ew>[EW])(?P<lon>\d{5}(?:\.\d+)?|\d{3}\.\d+)(?!\d)",
    # 03952N07514W (squitters)
    r"(?<!\d)(?P<lat>0?\d{4}(?:\.\d+)?|\d{2}\.\d+)(?P<ns>[NS])"
    r"(?P<lon>\d{5}(?:\.\d+)?|\d{3}\.\d+)(?P<ew>[EW])",
    # Formats séparés
    # N43.62 W001.23 / N 4337.2 W 00113.8
    r"(?P<ns>[NS])\s*(?P<lat>\d{1,4}(?:\.\d+)?)[ ,;/]+"
    r"(?P<ew>[EW])\s*(?P<lon>\d{1,5}(?:\.\d+)?)(?!\d)",
    # 43.62N 001.23W
    r"(?<!\d)(?P<lat>\d{1,5}(?:\.\d+)?)\s*(?P<ns>[NS])[ ,;/]+"
    r"(?P<lon>\d{1,5}(?:\.\d+)?)\s*(?P<ew>[EW])",
)]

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

def parse_position(text: str) -> tuple[float, float] | None:
    """Première position valide du texte, en degrés décimaux."""
    text = _TENTHS_RE.sub(r"\1\2.\3\4\5.\6", text)
    for pattern in _POSITION_RES:
        match = pattern.search(text)
        if not match:
            continue
        lat = _to_decimal(match["lat"], match["ns"], is_lat=True)
        lon = _to_decimal(match["lon"], match["ew"], is_lat=False)
        if lat is not None and lon is not None:
            return lat, lon
    return None

def extract_location(text: str) -> str:
    position = parse_position(text)
    if position is None:
        return ""
    lat, lon = position

    cache_key = (round(lat, 1), round(lon, 1))
    if cache_key in _geo_cache:
        return _geo_cache[cache_key]

    try:
        location = _reverse((lat, lon), language="fr", zoom=10, timeout=10)  # 10 = ville
        result = location.address.split(",")[0] if location and location.address else ""
    except Exception as e:
        logger.error("Erreur géocodage %s,%s: %s", lat, lon, e)
        return ""  # pas de mise en cache : on réessaiera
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

def received_at(msg: dict) -> datetime:
    """Heure de réception donnée par acarsdec, à défaut l'heure actuelle."""
    ts = msg.get("timestamp")
    return datetime.fromtimestamp(ts, tz=timezone.utc) if ts else now_utc()

def get_output_file(when: datetime) -> str:
    return os.path.join(OUTPUT_DIR, f"decoded_{when:%Y-%m-%d}.txt")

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

to_stdout = False  # option --stdout

def write_decoded(when: datetime, raw: str, decoded: str, location: str):
    block = (
        f"\n=== Nouveau message ({when:%Y-%m-%d %H:%M:%S} UTC) ===\n"
        f"--- Trame brute ---\n{raw}\n"
        f"--- Décodage ---\n{decoded}\n"
    )
    if location:
        block += f"--- Localisation probable ---\n{location}\n"
    block += "=" * 60 + "\n"
    if to_stdout:
        print(block, end="", flush=True)
        return
    path = get_output_file(when)
    new_day = not os.path.exists(path)
    with open(path, "a") as out:
        out.write(block)
    if new_day:
        cleanup_old_files()

# -------------------------------
# TRAITEMENT (thread worker)
# -------------------------------
message_queue: "queue.Queue[dict]" = queue.Queue(maxsize=QUEUE_SIZE)

def process_message(msg: dict):
    when = received_at(msg)
    raw = format_raw(msg)
    text = (msg.get("text") or "").strip()
    label = (msg.get("label") or "").strip()

    if should_ignore(msg):
        logger.debug("[IGNORÉ] %s", raw[:120])
        return

    # Labels de service connus : décodage local, pas d'appel API
    if label in SERVICE_LABELS:
        write_decoded(when, raw, SERVICE_LABELS[label], extract_location(text))
        logger.debug("[LOCAL] label %s décodé sans LLM", label)
        return

    try:
        decoded = decode_with_llm(label, text)
    except Exception as e:  # quoi qu'il arrive, la trame brute doit être écrite
        logger.error("Erreur API LLM: %s", e)
        decoded = f"[ERREUR API] {e}"
    location = extract_location(text)
    write_decoded(when, raw, decoded, location)

def write_undecoded(msg: dict):
    """Sauvegarde la trame brute quand la file est pleine."""
    logger.warning("Queue pleine, message écrit sans décodage (vol %s)",
                   msg.get("flight", "?"))
    try:
        if not should_ignore(msg):
            write_decoded(received_at(msg), format_raw(msg),
                          "[NON DÉCODÉ] file d'attente pleine", "")
    except Exception as e:  # ne doit pas interrompre la lecture d'acarsdec
        logger.error("Message perdu: %s", e)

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
def log_stderr(stream):
    """Lit stderr en continu : un tube plein bloquerait acarsdec."""
    for line in stream:
        logger.info("[acarsdec] %s", line.strip())

def run_acarsdec():
    """Lance acarsdec en sortie JSON (-o 4) et alimente la queue."""
    process = subprocess.Popen(
        ["acarsdec", "-o", "4", "-g", GAIN, "-r", RTL_DEVICE] + FREQUENCIES,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        bufsize=1,
    )
    stderr_thread = threading.Thread(target=log_stderr, args=(process.stderr,), daemon=True)
    stderr_thread.start()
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
                write_undecoded(msg)
    except Exception as e:
        logger.error("Erreur lecture acarsdec: %s", e)
        process.terminate()
    finally:
        rc = process.wait()
        stderr_thread.join(timeout=5)
        logger.error("acarsdec terminé (code %s)", rc)

# -------------------------------
# MAIN
# -------------------------------
def main():
    global to_stdout
    parser = argparse.ArgumentParser(description="Décodeur ACARS temps réel")
    parser.add_argument("--stdout", action="store_true",
                        help="affiche les messages au lieu de les écrire dans le fichier du jour")
    to_stdout = parser.parse_args().stdout

    # Sur stderr, pour ne laisser que les messages sur la sortie standard
    print("🚀 Décodeur ACARS (JSON, worker asynchrone, géocodage, nettoyage)...",
          file=sys.stderr)
    threading.Thread(target=worker, daemon=True, name="worker").start()
    while True:
        try:
            run_acarsdec()
        except Exception as e:
            logger.error("Crash principal: %s", e)
        time.sleep(5)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:  # Ctrl+C : arrêt demandé, pas une erreur
        pass
