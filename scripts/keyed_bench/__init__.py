"""Keyed benchmark: questions about the active building with answers computed outside OntoSage.

Nothing in this package imports ``orchestrator`` or ``shared``. Keys are read with plain SPARQL
and SQL, so a key cannot share a defect with the answer it is used to judge.

    python -m scripts.keyed_bench.generate --half both      # write questions and keys
    python -m scripts.keyed_bench.ask --half dev            # ask the running system
    python -m scripts.keyed_bench.score --half dev          # label the answers from the keys

See ``docs/KEYED_BENCH.md``.
"""
