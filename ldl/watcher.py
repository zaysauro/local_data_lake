"""Monitoramento contínuo de pastas com ``watchdog``.

Eventos são agrupados por um *debounce* (padrão: 3 s) para não reindexar a pasta
a cada bloco gravado por um Excel/Word em edição. Quando o temporizador dispara,
o pipeline roda de forma incremental — arquivos inalterados são descartados
apenas com ``stat`` + consulta ao banco, então o custo é baixo.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .config import Config
from .extractors import supported_extensions
from .logging_setup import get_logger
from .pipeline import IndexingPipeline, RunSummary

logger = get_logger("watcher")


class FolderWatcher:
    """Observa ``config.root`` e reindexa quando algo relevante muda.

    Args:
        config: configuração usada também pela reindexação.
        on_summary: callback opcional chamado após cada rodada.
        debounce_s: janela de silêncio antes de reindexar.
    """

    def __init__(
        self,
        config: Config,
        *,
        on_summary: Callable[[RunSummary], None] | None = None,
        debounce_s: float = 3.0,
    ) -> None:
        self.config = config
        self.on_summary = on_summary or (lambda summary: None)
        self.debounce_s = max(0.5, float(debounce_s))
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._observer = None
        self._stopped = threading.Event()
        self._allowed = supported_extensions()

    # ------------------------------------------------------------- lifecycle
    def start(self, *, blocking: bool = True) -> None:
        """Inicia a observação.

        Args:
            blocking: se ``True``, mantém a thread principal presa (Ctrl+C encerra).
        """
        try:
            from watchdog.observers import Observer  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("watchdog não instalado. Execute: pip install watchdog") from exc

        if not self.config.root.is_dir():
            raise FileNotFoundError(f"Pasta inexistente: {self.config.root}")

        handler = _build_handler(self)
        self._observer = Observer()
        self._observer.schedule(handler, str(self.config.root), recursive=self.config.recursive)
        self._observer.start()
        logger.info("Monitorando %s (debounce %.1fs)", self.config.root, self.debounce_s)

        if not blocking:
            return
        try:
            while not self._stopped.wait(0.5):
                pass
        except KeyboardInterrupt:
            logger.info("Monitoramento interrompido pelo usuário.")
        finally:
            self.stop()

    def stop(self) -> None:
        """Para o observador e cancela um debounce pendente."""
        self._stopped.set()
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        logger.info("Monitoramento encerrado.")

    # --------------------------------------------------------------- eventos
    def notify(self, path: Path) -> None:
        """Recebe um caminho alterado; agenda a reindexação se for suportado."""
        if path.suffix.lower() not in self._allowed:
            return
        if path.name.startswith("~$") or path.name.startswith(".~lock"):
            return
        if self.config.is_internal_path(path):
            return
        self._schedule()

    def _schedule(self) -> None:
        """(Re)inicia o temporizador de debounce."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.debounce_s, self._trigger)
            self._timer.daemon = True
            self._timer.start()

    def _trigger(self) -> None:
        if self._stopped.is_set():
            return
        if not self._run_lock.acquire(blocking=False):
            logger.info("Indexação já em andamento; nova rodada será agendada.")
            self._schedule()
            return
        try:
            logger.info("Mudança detectada; reindexando (incremental)…")
            config = replace(self.config)
            pipeline = IndexingPipeline(config)
            try:
                summary = pipeline.run()
                pipeline.write_report(summary)
            finally:
                pipeline.close()
            self.on_summary(summary)
        except Exception:  # noqa: BLE001 - monitor não pode morrer por um arquivo ruim
            logger.exception("Falha na reindexação automática")
        finally:
            self._run_lock.release()


def _build_handler(watcher: FolderWatcher):
    """Cria o ``FileSystemEventHandler`` do watchdog (import tardio)."""
    from watchdog.events import FileSystemEventHandler  # noqa: PLC0415

    class _Handler(FileSystemEventHandler):
        def on_created(self, event) -> None:  # noqa: ANN001
            if not event.is_directory:
                watcher.notify(Path(event.src_path))

        def on_modified(self, event) -> None:  # noqa: ANN001
            if not event.is_directory:
                watcher.notify(Path(event.src_path))

        def on_moved(self, event) -> None:  # noqa: ANN001
            if not event.is_directory:
                watcher.notify(Path(event.dest_path))

    return _Handler()
