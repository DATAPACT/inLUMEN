"""Which STEP parameters are secrets, and how their values are kept out of storage.

A STEP stores its parameters in ``param_json`` and the names of its secret
parameters in ``secret_params_json``. Secret values are replaced by empty
strings before a STEP is stored. The graph records, plugin secret handling
(``plugins.with_plugin_secret_keys``) and the backend (node secrets, Neo4j API,
deployment export) use these helpers.
"""

from __future__ import annotations

import json
import re
from typing import Any


SENSITIVE_PARAMETER_RE = re.compile(
    r"(^|[_\-.])(api[_\-.]?key|access[_\-.]?key|client[_\-.]?secret|private[_\-.]?key|"
    r"password|passphrase|secret|token|credential|authorization)($|[_\-.])",
    re.IGNORECASE,
)


def is_sensitive_parameter_name(value: Any) -> bool:
    """Whether a parameter name looks like a credential (API key, password, token and similar).

    The word must stand alone or be separated by ``_``, ``-`` or ``.``, so
    ``api_key`` and ``db.password`` match but ``tokenizer`` does not. The name
    lower-cased, with everything but letters and digits removed, is also
    compared with a fixed list, so ``API Key`` matches.
    """
    name = str(value or "").strip()
    compact = re.sub(r"[^a-z0-9]", "", name.lower())
    return bool(SENSITIVE_PARAMETER_RE.search(name)) or compact in {
        "apikey",
        "accesskey",
        "clientsecret",
        "privatekey",
        "password",
        "passphrase",
        "secret",
        "token",
        "credential",
        "authorization",
    }


def normalize_secret_param_keys(value: Any, parameters: Any) -> list[str]:
    """Return the secret parameter names, limited to keys present in ``parameters``.

    ``value`` is a list of names or its JSON text. When it is neither (for
    example None), every parameter whose name looks sensitive is secret (see
    :func:`is_sensitive_parameter_name`). Names are stripped and duplicates
    removed; a given list keeps its order.
    """
    param_keys = {
        str(key)
        for key in (parameters.keys() if isinstance(parameters, dict) else [])
    }
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = None

    if isinstance(value, list):
        candidates = [str(item).strip() for item in value]
    else:
        candidates = [key for key in param_keys if is_sensitive_parameter_name(key)]

    result: list[str] = []
    seen: set[str] = set()
    for key in candidates:
        if not key or key not in param_keys or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def secret_params_json(value: Any, parameters: Any) -> str:
    """Return :func:`normalize_secret_param_keys` as JSON text, for ``secret_params_json``."""
    return json.dumps(
        normalize_secret_param_keys(value, parameters),
        ensure_ascii=False,
    )


def without_secret_param_values(value: Any, secret_parameters: Any) -> dict[str, Any]:
    """Return a copy of the parameters with every secret value replaced by ``""``.

    ``secret_parameters`` is read as in :func:`normalize_secret_param_keys`.
    """
    parameters = dict(value) if isinstance(value, dict) else {}
    for key in normalize_secret_param_keys(secret_parameters, parameters):
        parameters[key] = ""
    return parameters
