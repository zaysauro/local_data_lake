"""Ponto de entrada do Local Data Lake.

Uso::

    python main.py                # abre a interface gráfica
    python main.py index --pasta "C:\\Relatorios"
    python main.py --help         # lista os subcomandos

O módulo apenas delega para :func:`ldl.cli.main`, mantendo a CLI testável.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Permite executar o script de qualquer diretório (inclusive via atalho).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ldl.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
