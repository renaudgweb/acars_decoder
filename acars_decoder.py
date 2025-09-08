#!/usr/bin/env python3
import os
import subprocess
import openai
import time
import re
from datetime import datetime, timedelta
from dotenv import load_dotenv
from geopy.geocoders import Nominatim

# -------------------------------
# CONFIGURATION
# -------------------------------
load_dotenv()
openai.api_key = os.getenv("OPENAI_API_KEY")

OUTPUT_DIR = "/var/www/html/sdr/logs/"
LOG_FILE = "/var/www/html/sdr/logs/decoder.log"
os.makedirs(OUTPUT_DIR, exist_ok=True)

FREQUENCIES = ["131.525M", "131.550M", "131.725M", "131.750M", "131.850M"]

DEBUG = True           # ← mettre False en production
RETENTION_DAYS = 30    # durée de conservation des fichiers

geolocator = Nominatim(user_agent="acars_decoder")

# -------------------------------
# UTILITAIRES
# -------------------------------
def log_error(msg: str):
    with open(LOG_FILE, "a") as log:
        log.write(f"[{datetime.utcnow().isoformat()}] {msg}\n")

def log_debug(msg: str):
    if DEBUG:
        with open(LOG_FILE, "a") as log:
            log.write(f"[{datetime.utcnow().isoformat()}] [DEBUG] {msg}\n")

def cleanup_old_files():
    """Supprime les fichiers trop vieux"""
    now = datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    for f in os.listdir(OUTPUT_DIR):
        if f.startswith("decoded_") and f.endswith(".txt"):
            path = os.path.join(OUTPUT_DIR, f)
            try:
                mtime = datetime.utcfromtimestamp(os.path.getmtime(path))
                if mtime < cutoff:
                    os.remove(path)
                    log_debug(f"[NETTOYAGE] suppression {f}")
            except Exception as e:
                log_error(f"Erreur suppression {f}: {e}")

def decode_with_openai(message: str) -> str:
    try:
        response = openai.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "Tu es un assistant qui traduit des messages ACARS en explications simples, en français clair et compréhensible par un humain non spécialiste."},
                {"role": "user", "content": message}
            ],
            temperature=0.2,
            max_tokens=500
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        log_error(f"Erreur API OpenAI: {e}")
        return f"[ERREUR API] {e}"

def extract_location(message: str) -> str:
    pattern = re.compile(r"([NS]?\s*\d{1,2}\.\d+)[ ,;]+([EW]?\s*\d{1,3}\.\d+)")
    match = pattern.search(message)
    if not match:
        return ""
    lat, lon = match.groups()
    try:
        lat = float(lat.replace("N", "").replace("S", "-"))
        lon = float(lon.replace("E", "").replace("W", "-"))
        location = geolocator.reverse((lat, lon), language="fr", timeout=10)
        if location and location.address:
            return location.address.split(",")[0]
    except Exception as e:
        log_error(f"Erreur géocodage {lat},{lon}: {e}")
    return ""

def should_ignore(message: str) -> bool:
    useless_patterns = [
        r"^ACK", r"^NAK", r"^\s*$", r"TEST", r"^Idle",
    ]
    return any(re.search(p, message, re.IGNORECASE) for p in useless_patterns)

def get_output_file():
    today = datetime.utcnow().strftime("%Y-%m-%d")
    return os.path.join(OUTPUT_DIR, f"decoded_{today}.txt")

def write_decoded(raw: str, decoded: str, location: str):
    timestamp = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
    block = (
        f"\n=== Nouveau message ({timestamp}) ===\n"
        f"--- Trame brute ---\n{raw}\n"
        f"--- Décodage ---\n{decoded}\n"
    )
    if location:
        block += f"--- Localisation probable ---\n{location}\n"
    block += "="*60 + "\n"

    with open(get_output_file(), "a") as out:
        out.write(block)

# -------------------------------
# ACARSDEC PROCESS
# -------------------------------
def run_acarsdec():
    process = subprocess.Popen(
        ["acarsdec", "-g", "40", "-r", "0"] + FREQUENCIES,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        universal_newlines=True
    )

    buffer = []
    try:
        for line in process.stdout:
            line = line.rstrip()
            if not line:
                continue

            # Nouveau bloc
            if line.startswith("[#") and buffer:
                raw_block = "\n".join(buffer)

                if should_ignore(raw_block):
                    log_debug(f"[IGNORÉ] {raw_block[:120]}...")
                else:
                    decoded = decode_with_openai(raw_block)
                    location = extract_location(raw_block)
                    write_decoded(raw_block, decoded, location)

                buffer = []

            buffer.append(line)

        # Dernier bloc
        if buffer:
            raw_block = "\n".join(buffer)
            if should_ignore(raw_block):
                log_debug(f"[IGNORÉ] {raw_block[:120]}...")
            else:
                decoded = decode_with_openai(raw_block)
                location = extract_location(raw_block)
                write_decoded(raw_block, decoded, location)

    except Exception as e:
        log_error(f"Erreur lecture acarsdec: {e}")
        process.terminate()

# -------------------------------
# MAIN LOOP
# -------------------------------
def main():
    while True:
        try:
            print("🚀 Décodeur ACARS (rotation, géocodage, filtrage, nettoyage)...")
            cleanup_old_files()  # nettoyage avant de démarrer
            run_acarsdec()
        except Exception as e:
            log_error(f"Crash principal: {e}")
            time.sleep(5)

if __name__ == "__main__":
    main()
