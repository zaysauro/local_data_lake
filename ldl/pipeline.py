"""Orquestração da indexação.

Fluxo por arquivo:

1. *pré-checagem* (tamanho, extensão, metadados já indexados);
2. extração (pode rodar em threads paralelas — CPU/IO bound);
3. gravação transacional no SQLite (sempre na thread principal, evitando
   ``database is locked``);
4. emissão de progresso/log.

O mesmo objeto serve à GUI, à CLI e ao ``watchdog``.
"""

from __future__ import annotations

import csv
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import Config
from .db import Database
from .extractors import get_extractor
from .extractors.base import ExtractionError
from .logging_setup import get_logger
from .models import ExtractionResult, ProgressEvent
from .scanner import quick_hash, scan

logger = get_logger("pipeline")

ProgressCallback = Callable[[ProgressEvent], None]

#: Tolerância na comparação de ``mtime`` (alguns sistemas de arquivos arredondam).
_MTIME_EPSILON = 1e-6


@dataclass(slots=True)
class FileOutcome:
    """Resultado do processamento de um arquivo."""

    path: Path
    status: str
    message: str = ""
    duration_ms: int = 0
    tables: int = 0
    rows: int = 0

    @property
    def name(self) -> str:
        return self.path.name


@dataclass(slots=True)
class RunSummary:
    """Resumo de uma execução de indexação."""

    root: Path
    total: int = 0
    ok: int = 0
    errors: int = 0
    skipped: int = 0
    unchanged: int = 0
    cancelled: bool = False
    started_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    outcomes: list[FileOutcome] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        end = self.finished_at or datetime.now()
        return (end - self.started_at).total_seconds()

    @property
    def tables(self) -> int:
        return sum(o.tables for o in self.outcomes)

    @property
    def rows(self) -> int:
        return sum(o.rows for o in self.outcomes)

    def as_text(self) -> str:
        """Resumo curto em português, usado pela CLI e pela GUI."""
        return (
            f"{self.ok} arquivo(s) indexado(s) · {self.errors} erro(s) · "
            f"{self.unchanged} inalterado(s) · {self.skipped} ignorado(s) · "
            f"{self.tables} tabela(s) · {self.rows} linha(s) · "
            f"{self.duration_s:.1f}s"
        )


class IndexingPipeline:
    """Executa a indexação de uma pasta (ou de uma lista de arquivos)."""

    def __init__(
        self,
        config: Config,
        *,
        db: Database | None = None,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.config = config
        self.config.ensure_dirs()
        self._owns_db = db is None
        self.db = db or Database(config.db_path, fts_enabled=config.fts_enabled)
        self.progress = progress or (lambda event: None)
        self.cancel_event = cancel_event or threading.Event()

    # ------------------------------------------------------------------ API
    def cancel(self) -> None:
        """Solicita parada cooperativa (a GUI usa isto no botão Cancelar)."""
        self.cancel_event.set()

    def run(self, paths: Sequence[Path] | None = None) -> RunSummary:
        """Indexa ``paths`` (ou varre ``config.root`` quando omitido).

        Args:
            paths: lista explícita de arquivos — usada pelo monitor de mudanças.

        Returns:
            :class:`RunSummary` com contadores e um resultado por arquivo.
        """
        summary = RunSummary(root=self.config.root)
        started = time.perf_counter()

        files = list(paths) if paths is not None else scan(self.config)
        summary.total = len(files)
        if not files:
            logger.warning("Nenhum arquivo suportado em %s", self.config.root)
            summary.finished_at = datetime.now()
            self._emit("done", 0, 0, message="Nenhum arquivo suportado encontrado.")
            return summary

        run_id = self.db.start_run(self.config.root, len(files))
        self._emit("scan", 0, len(files), message=f"{len(files)} arquivo(s) a processar")
        logger.info("Iniciando indexação de %d arquivo(s) em %s", len(files), self.config.root)

        # --- 1. pré-checagem, em série e barata (stat + banco) ---------------
        pending: list[Path] = []
        for path in files:
            if self.cancel_event.is_set():
                summary.cancelled = True
                break
            outcome = self._precheck(path)
            if outcome is not None:
                summary.outcomes.append(outcome)
                self._count(summary, outcome)
                self._emit("extract", len(summary.outcomes), len(files), path=str(path),
                           status=outcome.status, message=outcome.message)
                continue
            pending.append(path)

        # --- 2. extração (paralelizável) e gravação (serial) -----------------
        if pending and not summary.cancelled:
            for path, result, error, elapsed in self._extract_many(pending):
                if self.cancel_event.is_set():
                    summary.cancelled = True
                    break
                outcome = self._persist(path, result, error, elapsed)
                summary.outcomes.append(outcome)
                self._count(summary, outcome)
                self._emit(
                    "extract", len(summary.outcomes), len(files),
                    path=str(path), status=outcome.status, message=outcome.message,
                )

        # --- 3. fechamento ---------------------------------------------------
        summary.finished_at = datetime.now()
        self.db.finish_run(run_id, summary.ok, summary.errors, summary.skipped + summary.unchanged)
        logger.info("Indexação concluída: %s", summary.as_text())
        self._emit("done", len(summary.outcomes), len(files), message=summary.as_text())
        logger.debug("Tempo total: %.2fs", time.perf_counter() - started)
        return summary

    def close(self) -> None:
        """Fecha a conexão criada pela instância (quando ela é dona do banco)."""
        if self._owns_db:
            self.db.close()
            self._owns_db = False

    # -------------------------------------------------------------- internos
    def _precheck(self, path: Path) -> FileOutcome | None:
        """Decide se o arquivo pode ser pulado antes de abrir o conteúdo."""
        try:
            stat = path.stat()
        except OSError as exc:
            return FileOutcome(path, "erro", f"falha ao ler metadados: {exc}")

        if get_extractor(path) is None:
            return FileOutcome(path, "ignorado", "extensão não suportada")

        limit = self.config.max_file_mb * 1024 * 1024
        if limit > 0 and stat.st_size > limit:
            return FileOutcome(path, "ignorado", f"arquivo maior que {self.config.max_file_mb} MB")

        existing = self.db.existing_file(path)
        if existing is not None and existing["status"] in {"ok", "sem_texto"}:
            same_size = int(existing["size_bytes"]) == stat.st_size
            same_time = abs(float(existing["mtime"]) - stat.st_mtime) <= _MTIME_EPSILON
            if same_size and same_time:
                return FileOutcome(path, "inalterado", "inalterado desde a última indexação")
        return None

    def _extract_many(
        self, paths: Sequence[Path]
    ) -> Iterator[tuple[Path, ExtractionResult | None, str | None, int]]:
        """Extrai em paralelo (se ``workers > 1``), entregando resultados conforme ficam prontos.

        O gerador verifica o cancelamento entre arquivos e cancela os *futures*
        pendentes quando solicitado, para que o botão "Cancelar" responda rápido.
        """
        workers = max(1, min(self.config.workers, len(paths)))

        def work(path: Path) -> tuple[Path, ExtractionResult | None, str | None, int]:
            started = time.perf_counter()
            extractor = get_extractor(path)
            if extractor is None:  # já filtrado, defensivo
                return path, None, "extensão não suportada", 0
            try:
                result = extractor.extract(path, max_rows=self.config.max_rows_per_table)
                return path, result, None, int((time.perf_counter() - started) * 1000)
            except ExtractionError as exc:
                return path, None, str(exc), int((time.perf_counter() - started) * 1000)
            except Exception as exc:  # noqa: BLE001 - isolamento por arquivo
                logger.exception("Erro inesperado em %s", path)
                return path, None, f"{type(exc).__name__}: {exc}", int((time.perf_counter() - started) * 1000)

        if workers == 1:
            for path in paths:
                if self.cancel_event.is_set():
                    return
                yield work(path)
            return

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ldl-extract") as pool:
            futures = [pool.submit(work, path) for path in paths]
            try:
                for future in as_completed(futures):
                    if self.cancel_event.is_set():
                        break
                    yield future.result()
            finally:
                for future in futures:
                    future.cancel()

    def _persist(
        self,
        path: Path,
        result: ExtractionResult | None,
        error: str | None,
        elapsed_ms: int,
    ) -> FileOutcome:
        """Grava o resultado no banco e devolve o desfecho do arquivo."""
        try:
            stat = path.stat()
        except OSError as exc:
            return FileOutcome(path, "erro", f"arquivo desapareceu: {exc}")

        if error is not None:
            message = error
            status = "erro"
            logger.error("%s: %s", path, message)
        elif result is None:
            message, status = "sem resultado", "erro"
        else:
            status = "ok" if not result.is_empty() else "sem_texto"
            message = " | ".join(result.warnings)
            level = logger.warning if status == "sem_texto" else logger.info
            level(
                "%s -> %s (%d tabela(s), %d linha(s))%s",
                path.name, status, len(result.tables),
                sum(t.n_rows for t in result.tables),
                f" · {message}" if message else "",
            )

        try:
            self.db.save_file(
                path=path,
                size_bytes=stat.st_size,
                mtime=stat.st_mtime,
                content_hash=quick_hash(path) if error is None else None,
                result=result,
                status=status,
                message=message or None,
                duration_ms=elapsed_ms,
                long_index=self.config.long_index,
            )
        except Exception as exc:  # noqa: BLE001 - falha de banco não deve parar o lote
            logger.exception("Falha ao gravar %s no banco", path)
            return FileOutcome(path, "erro", f"falha ao gravar no banco: {exc}", elapsed_ms)

        return FileOutcome(
            path=path,
            status=status,
            message=message,
            duration_ms=elapsed_ms,
            tables=len(result.tables) if result else 0,
            rows=sum(t.n_rows for t in result.tables) if result else 0,
        )

    @staticmethod
    def _count(summary: RunSummary, outcome: FileOutcome) -> None:
        if outcome.status in {"ok", "sem_texto"}:
            summary.ok += 1
        elif outcome.status == "erro":
            summary.errors += 1
        elif outcome.status == "inalterado":
            summary.unchanged += 1
        else:
            summary.skipped += 1

    def _emit(self, stage: str, current: int, total: int, **kwargs: str) -> None:
        try:
            self.progress(ProgressEvent(stage=stage, current=current, total=total, **kwargs))
        except Exception:  # noqa: BLE001 - callback da GUI nunca deve derrubar o pipeline
            logger.debug("Callback de progresso falhou", exc_info=True)

    # ------------------------------------------------------------- relatório
    def write_report(self, summary: RunSummary, path: Path | None = None) -> Path:
        """Escreve o relatório por arquivo em CSV (``relatorio_indexacao.csv``)."""
        target = path or (self.config.output_dir / "relatorio_indexacao.csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(["arquivo", "caminho", "status", "tabelas", "linhas", "duracao_ms", "mensagem"])
            for outcome in summary.outcomes:
                writer.writerow(
                    [
                        outcome.name, str(outcome.path), outcome.status, outcome.tables,
                        outcome.rows, outcome.duration_ms, outcome.message,
                    ]
                )
        logger.info("Relatório de indexação salvo em %s", target)
        return target
