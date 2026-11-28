"""inLUMEN's pipeline design and code generation agents, as a library.

- ``inlumen.contracts``: the pipeline graph model and file formats (no extra).
- ``inlumen.design``: the pipeline design agent (extra ``design``).
- ``inlumen.codegen``: the code generator (extra ``codegen``).

This package re-exports nothing, so ``import inlumen`` loads no optional
dependency. The public names are the ``__all__`` lists of the modules named in
the Stability section of the README; ``tests/test_public_api.py`` pins them.
"""

__all__: list[str] = []
