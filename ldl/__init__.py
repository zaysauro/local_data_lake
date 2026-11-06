"""Local Data Lake — indexação local de PDFs, planilhas e textos em SQLite.

Pacote organizado em camadas:

* :mod:`ldl.config`     — configuração central (``Config``).
* :mod:`ldl.models`     — modelos de domínio imutáveis.
* :mod:`ldl.db`         — acesso ao SQLite (schema, escrita, consultas).
* :mod:`ldl.extractors` — motores de extração por tipo de arquivo.
* :mod:`ldl.scanner`    — varredura recursiva de diretórios.
* :mod:`ldl.pipeline`   — orquestração (extração -> banco -> log).
* :mod:`ldl.exporter`   — planilha mestre (Excel/CSV).
* :mod:`ldl.watcher`    — monitoramento contínuo com ``watchdog``.
* :mod:`ldl.cli`        — interface de linha de comando.
* :mod:`ldl.gui`        — interface gráfica em CustomTkinter.
"""

from __future__ import annotations

__version__ = "1.0.0"
__all__ = ["__version__"]
