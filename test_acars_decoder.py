"""Vérifie quels messages déclenchent un appel OpenAI payant (API simulée).

Lancer : python3 test_acars_decoder.py
"""
import os
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import patch

_tmp = tempfile.TemporaryDirectory()
os.environ["ACARS_OUTPUT_DIR"] = _tmp.name
os.environ["ACARS_LOG_FILE"] = os.path.join(_tmp.name, "decoder.log")
os.environ["OPENAI_API_KEY"] = "test"

import acars_decoder as acars

REPLY = NS(choices=[NS(message=NS(content="ok"))],
           usage=NS(prompt_tokens=1, completion_tokens=1))


def msg(label, text, freq="131.725"):
    return {"label": label, "text": text, "freq": freq, "flight": "AF1234"}


with patch.object(acars.openai.chat.completions, "create", return_value=REPLY) as api:
    # Label de service, même avec un texte long : jamais d'appel
    acars.process_message(msg("SQ", "02XSPHLKPHL03952N07514WV136975/ARINC"))
    assert api.call_count == 0

    # Retransmission, y compris sur une autre fréquence : un seul appel
    acars.process_message(msg("H1", "ENGINE REPORT 1"))
    acars.process_message(msg("H1", "ENGINE REPORT 1", "131.525"))
    assert api.call_count == 1

    # Une erreur est écrite dans le fichier, mais jamais mise en cache
    api.side_effect = RuntimeError("panne")
    acars.process_message(msg("80", "ETA 1432"))
    with open(acars.get_output_file()) as f:
        assert "[ERREUR API] panne" in f.read()
    api.side_effect = None
    acars.process_message(msg("80", "ETA 1432"))
    assert api.call_count == 3

print("OK")
