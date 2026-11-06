"""Interface de linha de comando (CLI).

Exemplos::

    python main.py index --pasta "C:\\Relatorios" --saida saida
    python main.py export --db local_data_lake.db --saida saida/planilha_mestre.xlsx
    python main.py query --busca "contrato 2024"
    python main.py stats
    python main.py watch --pasta "C:\\Relatorios"
    python main.py gui
"""

from __future__ import annotations

import argparse
import contextlib
import sqlite3
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .config import DEFAULT_DB_NAME, Config
from .db import Database
from .exporter import ExportError, export
from .logging_setup import setup_logging
from .models import ProgressEvent
from .pipeline import IndexingPipeline


def build_parser() -> argparse.ArgumentParser:
    """Monta o parser com todos os subcomandos."""
    parser = argparse.ArgumentParser(
        prog="local-data-lake",
        description="Indexa PDFs, planilhas e textos em um banco SQLite consolidado.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="comando")

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--pasta", "--root", dest="pasta", type=Path, default=Path.cwd(),
                       help="pasta de origem")
        p.add_argument("--db", dest="db", type=Path, default=None,
                       help=f"arquivo SQLite (padrão: <pasta de saída>/{DEFAULT_DB_NAME})")
        p.add_argument("--saida", "--output", dest="saida", type=Path, default=None,
                       help="pasta de saída (banco, logs e relatórios)")
        p.add_argument("--sem-recursivo", dest="recursive", action="store_false",
                       help="não descer em subpastas")
        p.add_argument("--ocultos", dest="include_hidden", action="store_true",
                       help="incluir arquivos/pastas ocultos")
        p.add_argument("--workers", type=int, default=2, help="threads de extração")
        p.add_argument("--max-mb", type=int, default=200, help="tamanho máximo por arquivo (MB)")
        p.add_argument("--max-rows", type=int, default=100_000, help="linhas máximas por tabela")
        p.add_argument("--indice-longo", dest="long_index", action="store_true",
                       help="gravar também a tabela 'cells' (coluna/valor)")
        p.add_argument("-v", "--verbose", action="store_true", help="log detalhado")

    p_index = sub.add_parser("index", aliases=["scan"], help="varrer e indexar uma pasta")
    add_common(p_index)
    p_index.add_argument("--silencioso", action="store_true", help="não mostrar progresso")

    p_export = sub.add_parser("export", aliases=["exportar"], help="gerar planilha mestre")
    add_common(p_export)
    p_export.add_argument("--destino", type=Path, default=None,
                          help="arquivo .xlsx ou pasta de CSVs (padrão: <saida>/planilha_mestre.xlsx)")
    p_export.add_argument("--formato", choices=("xlsx", "csv"), default=None,
                          help="força o formato de saída")

    p_query = sub.add_parser("query", aliases=["consultar"], help="consultar o banco")
    p_query.add_argument("--db", type=Path, default=Path(DEFAULT_DB_NAME))
    p_query.add_argument("--sql", default=None, help="consulta SQL arbitrária (somente leitura)")
    p_query.add_argument("--busca", default=None, help="busca textual (FTS5)")
    p_query.add_argument("--tabelas", action="store_true", help="listar tabelas extraídas")
    p_query.add_argument("--limite", type=int, default=20, help="máximo de linhas")
    p_query.add_argument("-v", "--verbose", action="store_true")

    p_stats = sub.add_parser("stats", aliases=["estatisticas"], help="mostrar totais da base")
    p_stats.add_argument("--db", type=Path, default=Path(DEFAULT_DB_NAME))

    p_watch = sub.add_parser("watch", aliases=["monitorar"], help="monitorar a pasta em tempo real")
    add_common(p_watch)
    p_watch.add_argument("--intervalo", type=float, default=3.0, help="debounce em segundos")

    sub.add_parser("gui", help="abrir a interface gráfica (CustomTkinter)")
    return parser


def _configure_console() -> None:
    """Força UTF-8 no console do Windows (acentos e símbolos corretos)."""
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:  # noqa: BLE001 - console redirecionado/sem permissão
            pass
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]


def _make_config(args: argparse.Namespace) -> Config:
    pasta: Path = args.pasta
    output_dir: Path = args.saida or (pasta / "local_data_lake_saida")
    db_path: Path = args.db or (output_dir / DEFAULT_DB_NAME)
    return Config(
        root=pasta,
        db_path=db_path,
        output_dir=output_dir,
        recursive=getattr(args, "recursive", True),
        include_hidden=getattr(args, "include_hidden", False),
        long_index=getattr(args, "long_index", False),
        workers=getattr(args, "workers", 2),
        max_file_mb=getattr(args, "max_mb", 200),
        max_rows_per_table=getattr(args, "max_rows", 100_000),
    )


def _progress_printer() -> Any:
    """Cria um callback de progresso que reescreve a mesma linha do terminal."""
    state = {"last": 0.0}

    def callback(event: ProgressEvent) -> None:
        now = time.monotonic()
        if event.stage == "done":
            print()
            return
        if event.stage != "extract":
            return
        if now - state["last"] < 0.05 and event.current != event.total:
            return
        state["last"] = now
        percent = (event.current / event.total * 100) if event.total else 0.0
        name = Path(event.path).name if event.path else ""
        status = event.status or ""
        line = f"\r[{percent:5.1f}%] {event.current}/{event.total} {status:<10} {name[:60]:<60}"
        print(line[:150], end="", flush=True)

    return callback


def cmd_index(args: argparse.Namespace) -> int:
    """Executa ``index``/``scan``."""
    config = _make_config(args)
    setup_logging(config.log_path, level=10 if args.verbose else 20, console=not args.silencioso)
    pipeline = IndexingPipeline(
        config,
        progress=None if args.silencioso else _progress_printer(),
    )
    try:
        summary = pipeline.run()
    except (FileNotFoundError, NotADirectoryError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2
    finally:
        pipeline.close()
    report = pipeline.write_report(summary)
    print(f"\n{summary.as_text()}")
    print(f"Banco:      {config.db_path}")
    print(f"Relatório:  {report}")
    print(f"Log:        {config.log_path}")
    return 0 if summary.errors == 0 else 1


def cmd_export(args: argparse.Namespace) -> int:
    """Executa ``export``/``exportar``."""
    config = _make_config(args)
    setup_logging(config.log_path, level=10 if args.verbose else 20, console=True)
    if not config.db_path.exists():
        print(f"Erro: banco não encontrado em {config.db_path}. Rode 'index' primeiro.", file=sys.stderr)
        return 2

    default_target = config.output_dir / "planilha_mestre.xlsx"
    target = args.destino or default_target
    if args.formato == "csv" and target.suffix.lower() != ".csv":
        target = target.with_suffix("")  # pasta de CSVs
    elif args.formato == "xlsx":
        target = target.with_suffix(".xlsx")

    with Database(config.db_path) as db:
        try:
            created = export(db, target)
        except ExportError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 3
    for path in created:
        print(f"Gerado: {path}")
    return 0


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], *, max_col: int = 60) -> None:
    """Imprime resultado tabular simples sem dependências externas."""
    if not rows:
        print("(sem resultados)")
        return
    widths = [min(max_col, max(len(str(h)), max(len(str(r[i])) for r in rows)) if rows else len(str(h)))
              for i, h in enumerate(headers)]
    header_line = " | ".join(str(h)[:widths[i]].ljust(widths[i]) for i, h in enumerate(headers))
    print(header_line)
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(" | ".join(str(value)[: widths[i]].ljust(widths[i]) for i, value in enumerate(row)))


def cmd_query(args: argparse.Namespace) -> int:
    """Executa consultas avulsas, busca textual ou listagem de tabelas."""
    if not args.db.exists():
        print(f"Erro: banco não encontrado em {args.db}", file=sys.stderr)
        return 2
    uri = f"file:{args.db.as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        print(f"Erro ao abrir o banco: {exc}", file=sys.stderr)
        return 2
    conn.row_factory = sqlite3.Row

    try:
        if args.busca:
            with Database(args.db) as db:
                results = db.search(args.busca, limit=args.limite)
            _print_table(["arquivo", "local", "trecho"], [
                (r["name"], r["location"], " ".join(str(r["trecho"]).split())[:300]) for r in results
            ])
            return 0

        if args.tabelas:
            rows = conn.execute(
                """
                SELECT f.name AS arquivo, t.name AS tabela, t.origin AS origem,
                       t.n_rows AS linhas, t.n_cols AS colunas
                FROM tables t JOIN files f ON f.id = t.file_id
                ORDER BY f.name, t.id LIMIT ?
                """,
                (args.limite,),
            ).fetchall()
            _print_table(["arquivo", "tabela", "origem", "linhas", "colunas"],
                         [tuple(r) for r in rows])
            return 0

        if args.sql:
            statement = args.sql.strip().rstrip(";")
            if not statement.lower().startswith(("select", "with", "pragma", "explain")):
                print("Erro: apenas consultas de leitura (SELECT/WITH) são permitidas.", file=sys.stderr)
                return 2
            cursor = conn.execute(statement)
            headers = [d[0] for d in cursor.description or []]
            rows = cursor.fetchmany(args.limite)
            _print_table(headers, [tuple(r) for r in rows])
            return 0

        # Sem argumentos: visão geral
        for row in conn.execute("SELECT * FROM v_arquivos LIMIT ?", (args.limite,)):
            print(f"{row['name']:<40} {row['status']:<10} "
                  f"{row['tables_found']} tabela(s) {row['rows_found']} linha(s)")
        return 0
    except sqlite3.Error as exc:
        print(f"Erro SQL: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()


def cmd_stats(args: argparse.Namespace) -> int:
    """Mostra indicadores gerais da base."""
    if not args.db.exists():
        print(f"Erro: banco não encontrado em {args.db}", file=sys.stderr)
        return 2
    with Database(args.db) as db:
        stats = db.stats()
    width = max(len(key) for key in stats)
    for key, value in stats.items():
        print(f"{key.replace('_', ' ').ljust(width)} : {value}")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """Monitora a pasta e reindexa a cada mudança relevante."""
    from .watcher import FolderWatcher  # noqa: PLC0415 - watchdog é opcional

    config = _make_config(args)
    setup_logging(config.log_path, level=10 if args.verbose else 20, console=True)
    watcher = FolderWatcher(
        config,
        on_summary=lambda summary: print(f"[watcher] {summary.as_text()}"),
        debounce_s=args.intervalo,
    )
    try:
        watcher.start(blocking=True)
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_gui(_: argparse.Namespace) -> int:
    """Abre a interface gráfica."""
    try:
        from .gui import launch  # noqa: PLC0415
    except ImportError as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 2
    launch()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI."""
    _configure_console()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.comando or "gui"
    handlers = {
        "index": cmd_index, "scan": cmd_index,
        "export": cmd_export, "exportar": cmd_export,
        "query": cmd_query, "consultar": cmd_query,
        "stats": cmd_stats, "estatisticas": cmd_stats,
        "watch": cmd_watch, "monitorar": cmd_watch,
        "gui": cmd_gui,
    }
    handler = handlers.get(command)
    if handler is None:  # pragma: no cover - argparse já valida
        parser.print_help()
        return 2
    return handler(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
