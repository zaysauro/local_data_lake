#!/usr/bin/env python
"""Consulta rápida ao banco gerado pelo Local Data Lake.

Script autônomo (só usa a biblioteca padrão), pensado para ser chamado por
outras ferramentas, agentes de IA ou pipelines de dados.

Exemplos::

    python examples/consultar_db.py --stats
    python examples/consultar_db.py --buscar "contrato 2024"
    python examples/consultar_db.py --tabelas
    python examples/consultar_db.py --sql "SELECT * FROM v_arquivos LIMIT 5"
    python examples/consultar_db.py --sql "SELECT * FROM cells WHERE column_name='valor' LIMIT 10" --csv

O banco é aberto em modo somente leitura (``mode=ro``), então este script nunca
altera a base.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

DEFAULT_DB = Path(__file__).resolve().parent.parent / "local_data_lake.db"


def _configure_console() -> None:
    """Garante acentos corretos no console do Windows."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:  # noqa: BLE001
            pass
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]


def connect(db_path: Path) -> sqlite3.Connection:
    """Abre o SQLite em modo somente leitura, com nomes de coluna acessíveis."""
    if not db_path.exists():
        raise SystemExit(f"Banco não encontrado: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def print_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], *, width: int = 48) -> None:
    """Imprime um resultado tabular legível no terminal."""
    if not rows:
        print("(sem resultados)")
        return
    widths = [
        min(width, max(len(str(header)), max(len(str(row[index])) for row in rows)))
        for index, header in enumerate(headers)
    ]
    print(" | ".join(str(h)[: widths[i]].ljust(widths[i]) for i, h in enumerate(headers)))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(" | ".join(str(value)[: widths[i]].ljust(widths[i]) for i, value in enumerate(row)))


def show_stats(conn: sqlite3.Connection) -> None:
    """Resumo da base, equivalente a ``python main.py stats``."""
    queries = {
        "arquivos": "SELECT COUNT(*) FROM files",
        "tabelas": "SELECT COUNT(*) FROM tables",
        "linhas tabulares": "SELECT COUNT(*) FROM rows",
        "documentos de texto": "SELECT COUNT(*) FROM documents",
        "caracteres indexados": "SELECT COALESCE(SUM(char_count), 0) FROM documents",
        "tamanho total (MB)": "SELECT ROUND(COALESCE(SUM(size_bytes), 0) / 1048576.0, 2) FROM files",
        "última indexação": "SELECT MAX(indexed_at) FROM files",
    }
    for label, sql in queries.items():
        value = conn.execute(sql).fetchone()[0]
        print(f"{label:<24}: {value}")


def search(conn: sqlite3.Connection, term: str, limit: int) -> list[tuple[Any, ...]]:
    """Busca textual usando FTS5; cai para ``LIKE`` se o índice não existir."""
    try:
        rows = conn.execute(
            """
            SELECT f.name, d.location, snippet(documents_fts, 0, '[', ']', '…', 20)
            FROM documents_fts
            JOIN documents d ON d.id = documents_fts.rowid
            JOIN files f ON f.id = d.file_id
            WHERE documents_fts MATCH ?
            ORDER BY bm25(documents_fts)
            LIMIT ?
            """,
            (" AND ".join(f'"{token}"' for token in term.split()), limit),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            """
            SELECT f.name, d.location, substr(d.content, 1, 400)
            FROM documents d JOIN files f ON f.id = d.file_id
            WHERE d.content LIKE ?
            LIMIT ?
            """,
            (f"%{term}%", limit),
        ).fetchall()
    return [tuple(row) for row in rows]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Consulta o banco do Local Data Lake.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="caminho do .db")
    parser.add_argument("--stats", action="store_true", help="mostrar totais")
    parser.add_argument("--tabelas", action="store_true", help="listar tabelas extraídas")
    parser.add_argument("--buscar", metavar="TERMO", help="busca textual (FTS5)")
    parser.add_argument("--sql", metavar="SELECT", help="consulta SQL somente leitura")
    parser.add_argument("--limite", type=int, default=20, help="máximo de linhas")
    parser.add_argument("--csv", metavar="ARQUIVO", help="salvar o resultado em CSV")
    args = parser.parse_args(argv)
    _configure_console()

    conn = connect(args.db)
    try:
        if args.stats:
            show_stats(conn)
            return 0

        if args.buscar:
            headers = ["arquivo", "local", "trecho"]
            rows = search(conn, args.buscar, args.limite)
        elif args.tabelas:
            headers = ["arquivo", "tabela", "origem", "linhas", "colunas"]
            rows = [
                tuple(row)
                for row in conn.execute(
                    """
                    SELECT f.name, t.name, t.origin, t.n_rows, t.n_cols
                    FROM tables t JOIN files f ON f.id = t.file_id
                    ORDER BY f.name, t.id LIMIT ?
                    """,
                    (args.limite,),
                )
            ]
        else:
            sql = args.sql or "SELECT name, path, status, tables_found, rows_found FROM v_arquivos LIMIT ?"
            params = () if args.sql else (args.limite,)
            if sql.lstrip().lower().split()[0] not in {"select", "with", "pragma", "explain"}:
                print("Apenas consultas de leitura são permitidas.", file=sys.stderr)
                return 2
            cursor = conn.execute(sql, params)
            headers = [description[0] for description in cursor.description or []]
            rows = [tuple(row) for row in cursor.fetchmany(args.limite)]

        if args.csv:
            target = Path(args.csv)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(headers)
                writer.writerows(rows)
            print(f"CSV salvo em {target} ({len(rows)} linha(s)).")
        else:
            print_table(headers, rows)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
