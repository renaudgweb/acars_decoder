"""Vérifie la configuration, les messages payants, les positions et acarsdec.

Aucun appel réseau. Lancer : python3 test_acars_decoder.py
"""
import io
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import tomllib
from contextlib import redirect_stdout
from types import SimpleNamespace as NS
from unittest.mock import patch

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.toml"), "rb") as f:
    CONFIG = tomllib.load(f)
PROVIDERS = [name for name, value in CONFIG.items() if isinstance(value, dict)]

_tmp = tempfile.TemporaryDirectory()
os.environ["ACARS_OUTPUT_DIR"] = _tmp.name
os.environ["ACARS_LOG_FILE"] = os.path.join(_tmp.name, "decoder.log")
for name in PROVIDERS:
    os.environ[f"{name.upper()}_API_KEY"] = f"cle-{name}"

import acars_decoder as acars

RECEIVED = 1767225599.5  # 2025-12-31 23:59:59 UTC


def reply(content):
    return NS(choices=[NS(message=NS(content=content), finish_reason="length")],
              usage=NS(prompt_tokens=1, completion_tokens=1))


def msg(label, text, freq="131.725"):
    return {"label": label, "text": text, "freq": freq, "flight": "AF1234",
            "timestamp": RECEIVED}


def written():
    with open(os.path.join(_tmp.name, "decoded_2025-12-31.txt")) as f:
        return f.read()


def refused(config):
    try:
        acars.load_llm(config)
    except SystemExit as e:
        return str(e)
    raise AssertionError("configuration invalide acceptée")


# Chaque fournisseur reçoit sa propre clé, à sa propre adresse
for name in PROVIDERS:
    client, params = acars.load_llm({**CONFIG, "provider": name})
    assert client.api_key == f"cle-{name}"
    assert str(client.base_url).rstrip("/") == CONFIG[name]["base_url"].rstrip("/")
    assert params["model"] == CONFIG[name]["model"] and "base_url" not in params

# Une configuration invalide arrête le programme avec un message clair
assert "inconnu" in refused({**CONFIG, "provider": "inconnu"})
assert "model" in refused({"provider": "x", "x": {"base_url": "https://x"}})
assert "SANSCLE_API_KEY" in refused(
    {"provider": "sanscle", "sanscle": {"base_url": "https://x", "model": "m"}})

# Formats de position ACARS, collés ou séparés
for text, expected in {
    "N43.62 W001.23": (43.62, -1.23),
    "N 4337.2 W 00113.8": (43.62, -1.23),
    "43.62N 001.23W": (43.62, -1.23),
    "N4337.2W00113.8": (43.62, -1.23),
    "N43.620W001.230": (43.62, -1.23),
    "POSN43372W001138,FISTO,1432": (43.62, -1.23),
    "POSS33565,E018361": (-33.942, 18.602),
    "02XSPHLKPHL03952N07514WV136975/ARINC": (39.867, -75.233),
    "N4399W00113": None,  # 99 minutes : invalide
    "239N174DZ0232082725034819810 4490": None,
    "ETA 1432 FUEL 52": None,
}.items():
    found = acars.parse_position(text)
    assert (found and tuple(round(v, 3) for v in found)) == expected, (text, found)

# Une panne de géocodage n'est pas mise en cache, une réponse l'est
assert acars._reverse.swallow_exceptions is False
with patch.object(acars, "_reverse", side_effect=OSError("réseau")) as geo:
    assert acars.extract_location("N43.62 E001.23") == ""
    geo.side_effect = None
    geo.return_value = NS(address="Toulouse, Haute-Garonne, France")
    assert acars.extract_location("N43.62 E001.23") == "Toulouse"
    assert acars.extract_location("N43.62 E001.23") == "Toulouse"
    assert geo.call_count == 2

# Le premier message du jour supprime les fichiers trop vieux
old_file = os.path.join(_tmp.name, "decoded_2000-01-01.txt")
open(old_file, "w").close()
os.utime(old_file, (0, 0))

with patch.object(acars, "_reverse", return_value=None), \
     patch.object(acars.llm_client.chat.completions, "create", return_value=reply("ok")) as api:
    # Label de service, même avec un texte long : jamais d'appel
    acars.process_message(msg("SQ", "02XSPHLKPHL03952N07514WV136975/ARINC"))
    assert api.call_count == 0
    assert "(2025-12-31 23:59:59 UTC)" in written()
    assert not os.path.exists(old_file)

    # Retransmission, y compris sur une autre fréquence : un seul appel
    acars.process_message(msg("H1", "ENGINE REPORT 1"))
    acars.process_message(msg("H1", "ENGINE REPORT 1", "131.525"))
    assert api.call_count == 1

    # Erreur ou réponse vide : signalée dans le fichier, jamais mise en cache
    api.side_effect = RuntimeError("panne")
    acars.process_message(msg("80", "ETA 1432"))
    assert "[ERREUR API] panne" in written()
    api.side_effect = None
    api.return_value = reply("")
    acars.process_message(msg("80", "ETA 1432"))
    assert "réponse vide (finish_reason=length)" in written()
    api.return_value = reply("ok")
    acars.process_message(msg("80", "ETA 1432"))
    assert api.call_count == 4

# --stdout : le message est affiché, pas écrit dans le fichier
before = written()
with patch.object(acars, "to_stdout", True), redirect_stdout(io.StringIO()) as shown:
    acars.process_message(msg("SQ", "MESSAGE AFFICHE"))
assert "MESSAGE AFFICHE" in shown.getvalue() and written() == before

# Un acarsdec très bavard sur stderr ne bloque pas la réception, et un message
# qui arrive quand la file est pleine est écrit sans décodage
fake = os.path.join(_tmp.name, "acarsdec")
with open(fake, "w") as f:
    f.write(f"#!{sys.executable}\nimport sys\n"
            "sys.stderr.write('erreur\\n' * 30000)\n"
            "for i in 1, 2:\n"
            f"    print('{{\"label\": \"80\", \"text\": \"MSG%d\", \"timestamp\": {RECEIVED}}}' % i)\n")
os.chmod(fake, 0o755)
with patch.dict(os.environ, PATH=_tmp.name + os.pathsep + os.environ["PATH"]), \
     patch.object(acars, "message_queue", queue.Queue(maxsize=1)) as full_queue:
    reader = threading.Thread(target=acars.run_acarsdec, daemon=True)
    reader.start()
    reader.join(timeout=20)
assert not reader.is_alive(), "acarsdec bloqué"
assert full_queue.get_nowait()["text"] == "MSG1"
assert "MSG2\n--- Décodage ---\n[NON DÉCODÉ]" in written() and "MSG1" not in written()

# Ctrl+C, envoyé comme dans un terminal à tout le groupe : arrêt sans erreur
with open(fake, "w") as f:
    f.write("#!/bin/sh\n"
            """echo '{"label": "SQ", "text": "AVANT ARRET"}'\n"""
            "exec sleep 60\n")
program = subprocess.Popen(
    [sys.executable, acars.__file__, "--stdout"], text=True, start_new_session=True,
    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    env={**os.environ, "PATH": _tmp.name + os.pathsep + os.environ["PATH"]})
assert any("AVANT ARRET" in line for line in program.stdout)
os.killpg(program.pid, signal.SIGINT)
errors = program.communicate(timeout=20)[1]
assert program.returncode == 0 and "Traceback" not in errors, errors

print("OK")
