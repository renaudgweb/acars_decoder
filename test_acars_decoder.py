"""Vérifie la configuration des fournisseurs et quels messages sont payants.

Aucun appel réseau. Lancer : python3 test_acars_decoder.py
"""
import os
import tempfile
import tomllib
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


def reply(content):
    return NS(choices=[NS(message=NS(content=content), finish_reason="length")],
              usage=NS(prompt_tokens=1, completion_tokens=1))


def msg(label, text, freq="131.725"):
    return {"label": label, "text": text, "freq": freq, "flight": "AF1234"}


def written():
    with open(acars.get_output_file()) as f:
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

with patch.object(acars.llm_client.chat.completions, "create", return_value=reply("ok")) as api:
    # Label de service, même avec un texte long : jamais d'appel
    acars.process_message(msg("SQ", "02XSPHLKPHL03952N07514WV136975/ARINC"))
    assert api.call_count == 0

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

print("OK")
