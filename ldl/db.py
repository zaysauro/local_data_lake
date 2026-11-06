"""Camada de persistência em SQLite.

Schema (resumo)::

    files      -> um registro por arquivo físico (metadados + status)
    tables     -> tabelas lógicas encontradas dentro do arquivo
    rows       -> linhas dessas tabelas (JSON por linha, colunas no pai)
    documents  -> textos corridos (PDF/página, TXT inteiro)
    cells      -> opcional, formato longo (coluna/valor) para BI e LLMs
    runs       -> histórico de execuções de indexação
    documents_fts -> índice FTS5 de texto completo

O banco usa WAL (leituras concorrentes durante a escrita), ``foreign_keys=ON``
e índices em todas as chaves estrangeiras. A escrita é feita em transações
curtas por arquivo, o que mantém a base consistente mesmo se o processo cair.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .logging_setup import get_logger
from .models import ExtractionResult, TableData, TextBlock

logger = get_logger("db")

SCHEMA_VERSION = 1

_DDL = """
CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    path          TEXT    NOT NULL UNIQUE,
    name          TEXT    NOT NULL,
    extension     TEXT    NOT NULL,
    size_bytes    INTEGER NOT NULL DEFAULT 0,
    mtime         REAL    NOT NULL DEFAULT 0,
    content_hash  TEXT,
    status        TEXT    NOT NULL,            -- ok | erro | ignorado | sem_texto
    message       TEXT,
    tables_found  INTEGER NOT NULL DEFAULT 0,
    rows_found    INTEGER NOT NULL DEFAULT 0,
    text_chars    INTEGER NOT NULL DEFAULT 0,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    indexed_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_ext    ON files(extension);
CREATE INDEX IF NOT EXISTS idx_files_status ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_name   ON files(name);

CREATE TABLE IF NOT EXISTS tables (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    name         TEXT    NOT NULL,
    origin       TEXT    NOT NULL,
    location     TEXT,
    n_rows       INTEGER NOT NULL DEFAULT 0,
    n_cols       INTEGER NOT NULL DEFAULT 0,
    columns_json TEXT    NOT NULL DEFAULT '[]',
    created_at   TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tables_file ON tables(file_id);

CREATE TABLE IF NOT EXISTS rows (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id  INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    data_json TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rows_table ON rows(table_id, row_index);

CREATE TABLE IF NOT EXISTS documents (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id    INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    location   TEXT,
    kind       TEXT    NOT NULL,
    content    TEXT    NOT NULL,
    char_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_file ON documents(file_id);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT    NOT NULL,
    finished_at TEXT,
    root        TEXT    NOT NULL,
    total       INTEGER NOT NULL DEFAULT 0,
    ok          INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cells (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id     INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    table_id    INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    table_name  TEXT    NOT NULL,
    row_index   INTEGER NOT NULL,
    column_name TEXT    NOT NULL,
    value_text  TEXT,
    value_num   REAL
);
CREATE INDEX IF NOT EXISTS idx_cells_col  ON cells(column_name);
CREATE INDEX IF NOT EXISTS idx_cells_file ON cells(file_id);
CREATE INDEX IF NOT EXISTS idx_cells_num  ON cells(value_num);

CREATE VIEW IF NOT EXISTS v_arquivos AS
SELECT f.id, f.name, f.path, f.extension, f.status, f.size_bytes,
       f.tables_found, f.rows_found, f.text_chars, f.indexed_at, f.message
FROM files f
ORDER BY f.indexed_at DESC;
"""

_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    content,
    location UNINDEXED,
    file_id UNINDEXED
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Database:
    """Fachada fina e tipada sobre o SQLite.

    Uso::

        with Database(Path("local_data_lake.db")) as db:
            db.save_file(...)

    A conexão é vinculada à thread que a criou; crie uma instância por thread
    (o pipeline e a GUI fazem isso).
    """

    def __init__(self, db_path: Path, *, fts_enabled: bool = True) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.fts_enabled = fts_enabled
        self.conn: sqlite3.Connection = sqlite3.connect(self.db_path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self._configure()
        self.initialize()

    # ------------------------------------------------------------- lifecycle
    def _configure(self) -> None:
        cur = self.conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("PRAGMA cache_size=-40000")  # ~40 MB
        cur.close()

    def initialize(self) -> None:
        """Cria schema, índices, view e (se disponível) o índice FTS5."""
        self.conn.executescript(_DDL)
        if self.fts_enabled:
            try:
                self.conn.executescript(_FTS_DDL)
            except sqlite3.OperationalError as exc:  # FTS5 não compilado no SQLite local
                self.fts_enabled = False
                logger.warning("FTS5 indisponível (%s); busca textual usará LIKE.", exc)
        self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.conn.commit()

    def close(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        """Transação curta com rollback automático em caso de erro."""
        cur = self.conn.cursor()
        try:
            cur.execute("BEGIN")
            yield cur
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            cur.close()

    # ------------------------------------------------------------ escrita
    def existing_file(self, path: Path) -> sqlite3.Row | None:
        """Devolve metadados do arquivo já indexado (para indexação incremental)."""
        cur = self.conn.execute(
            "SELECT id, mtime, size_bytes, content_hash, status FROM files WHERE path = ?", (str(path),)
        )
        row = cur.fetchone()
        cur.close()
        return row

    def delete_file(self, path: Path) -> None:
        """Remove o arquivo e, por cascata, tudo que dele foi extraído."""
        file_id = self._file_id(str(path))
        if file_id is None:
            return
        with self.transaction() as cur:
            if self.fts_enabled:
                cur.execute(
                    "DELETE FROM documents_fts WHERE rowid IN (SELECT id FROM documents WHERE file_id = ?)",
                    (file_id,),
                )
            cur.execute("DELETE FROM rows WHERE table_id IN (SELECT id FROM tables WHERE file_id = ?)", (file_id,))
            cur.execute("DELETE FROM cells WHERE file_id = ?", (file_id,))
            cur.execute("DELETE FROM documents WHERE file_id = ?", (file_id,))
            cur.execute("DELETE FROM tables WHERE file_id = ?", (file_id,))
            cur.execute("DELETE FROM files WHERE id = ?", (file_id,))

    def _file_id(self, path: str) -> int | None:
        cur = self.conn.execute("SELECT id FROM files WHERE path = ?", (path,))
        row = cur.fetchone()
        cur.close()
        return int(row["id"]) if row else None

    def save_file(
        self,
        *,
        path: Path,
        size_bytes: int,
        mtime: float,
        content_hash: str | None,
        result: ExtractionResult | None,
        status: str,
        message: str | None,
        duration_ms: int = 0,
        long_index: bool = False,
    ) -> int:
        """Grava (substituindo) os dados de um arquivo, atomicamente.

        Args:
            path: caminho absoluto do arquivo.
            size_bytes/mtime/content_hash: metadados usados no modo incremental.
            result: resultado da extração (``None`` para erros/ignorados).
            status: ``ok``, ``erro``, ``ignorado`` ou ``sem_texto``.
            message: detalhe do status (mensagem de erro, aviso).
            duration_ms: tempo de processamento.
            long_index: também grava a tabela ``cells``.

        Returns:
            O ``id`` do registro em ``files``.
        """
        result = result or ExtractionResult()
        tables_found = len(result.tables)
        rows_found = sum(t.n_rows for t in result.tables)
        text_chars = sum(len(t.content) for t in result.texts)
        now = _utc_now()

        with self.transaction() as cur:
            old_id = self._file_id(str(path))
            if old_id is not None:
                if self.fts_enabled:
                    cur.execute(
                        "DELETE FROM documents_fts WHERE rowid IN (SELECT id FROM documents WHERE file_id = ?)",
                        (old_id,),
                    )
                cur.execute("DELETE FROM rows WHERE table_id IN (SELECT id FROM tables WHERE file_id = ?)", (old_id,))
                cur.execute("DELETE FROM cells WHERE file_id = ?", (old_id,))
                cur.execute("DELETE FROM documents WHERE file_id = ?", (old_id,))
                cur.execute("DELETE FROM tables WHERE file_id = ?", (old_id,))
                cur.execute("DELETE FROM files WHERE id = ?", (old_id,))

            cur.execute(
                """
                INSERT INTO files (path, name, extension, size_bytes, mtime, content_hash,
                                   status, message, tables_found, rows_found, text_chars,
                                   duration_ms, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(path), path.name, path.suffix.lower(), int(size_bytes), float(mtime),
                    content_hash, status, message, tables_found, rows_found, text_chars,
                    int(duration_ms), now,
                ),
            )
            file_id = int(cur.lastrowid or 0)

            for table in result.tables:
                self._insert_table(cur, file_id, table, long_index)
            for text in result.texts:
                self._insert_text(cur, file_id, text)
        return file_id

    def _insert_table(self, cur: sqlite3.Cursor, file_id: int, table: TableData, long_index: bool) -> None:
        cur.execute(
            """
            INSERT INTO tables (file_id, name, origin, location, n_rows, n_cols, columns_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id, table.name, table.origin, table.location, table.n_rows, table.n_cols,
                json.dumps(table.columns, ensure_ascii=False), _utc_now(),
            ),
        )
        table_id = int(cur.lastrowid or 0)
        row_payload = [
            (table_id, idx, json.dumps(_pad(row, len(table.columns)), ensure_ascii=False))
            for idx, row in enumerate(table.rows)
        ]
        cur.executemany("INSERT INTO rows (table_id, row_index, data_json) VALUES (?, ?, ?)", row_payload)

        if long_index and table.rows:
            cells: list[tuple[Any, ...]] = []
            for idx, row in enumerate(table.rows):
                for col_idx, column in enumerate(table.columns):
                    value = row[col_idx] if col_idx < len(row) else None
                    if value is None or str(value).strip() == "":
                        continue
                    number = _to_float(value)
                    cells.append((file_id, table_id, table.name, idx, column, str(value), number))
            cur.executemany(
                """
                INSERT INTO cells (file_id, table_id, table_name, row_index, column_name, value_text, value_num)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                cells,
            )

    def _insert_text(self, cur: sqlite3.Cursor, file_id: int, text: TextBlock) -> None:
        cur.execute(
            "INSERT INTO documents (file_id, location, kind, content, char_count) VALUES (?, ?, ?, ?, ?)",
            (file_id, text.location, text.kind, text.content, len(text.content)),
        )
        if self.fts_enabled:
            doc_id = int(cur.lastrowid or 0)
            cur.execute(
                "INSERT INTO documents_fts (rowid, content, location, file_id) VALUES (?, ?, ?, ?)",
                (doc_id, text.content, text.location, file_id),
            )

    # ------------------------------------------------------------ execuções
    def start_run(self, root: Path, total: int) -> int:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO runs (started_at, root, total) VALUES (?, ?, ?)",
                (_utc_now(), str(root), int(total)),
            )
            return int(cur.lastrowid or 0)

    def finish_run(self, run_id: int, ok: int, errors: int, skipped: int) -> None:
        with self.transaction() as cur:
            cur.execute(
                "UPDATE runs SET finished_at = ?, ok = ?, errors = ?, skipped = ? WHERE id = ?",
                (_utc_now(), ok, errors, skipped, run_id),
            )

    def flag_missing_files(self) -> int:
        """Marca como ``ignorado`` arquivos cujo caminho não existe mais."""
        rows = self.conn.execute("SELECT id, path FROM files WHERE status != 'ignorado'").fetchall()
        missing = [(row["id"],) for row in rows if not Path(row["path"]).exists()]
        if missing:
            with self.transaction() as cur:
                cur.executemany("UPDATE files SET status = 'ignorado', message = 'arquivo não existe mais' WHERE id = ?", missing)
        return len(missing)

    # ------------------------------------------------------------ leitura
    def stats(self) -> dict[str, Any]:
        """Totais consolidados para o painel da GUI / CLI."""
        def scalar(sql: str, params: Sequence[Any] = ()) -> int:
            cur = self.conn.execute(sql, params)
            value = cur.fetchone()[0]
            cur.close()
            return int(value or 0)

        return {
            "arquivos": scalar("SELECT COUNT(*) FROM files"),
            "arquivos_ok": scalar("SELECT COUNT(*) FROM files WHERE status = 'ok'"),
            "arquivos_erro": scalar("SELECT COUNT(*) FROM files WHERE status = 'erro'"),
            "tabelas": scalar("SELECT COUNT(*) FROM tables"),
            "linhas": scalar("SELECT COUNT(*) FROM rows"),
            "textos": scalar("SELECT COUNT(*) FROM documents"),
            "caracteres": scalar("SELECT COALESCE(SUM(char_count), 0) FROM documents"),
            "tamanho_mb": round(scalar("SELECT COALESCE(SUM(size_bytes), 0) FROM files") / (1024 * 1024), 2),
            "ultima_indexacao": (
                self.conn.execute("SELECT MAX(indexed_at) FROM files").fetchone()[0] or "—"
            ),
        }

    def master_columns(self) -> list[str]:
        """União ordenada das colunas de todas as tabelas (para a planilha mestre)."""
        ordered: list[str] = []
        seen: set[str] = set()
        cur = self.conn.execute(
            """
            SELECT t.columns_json
            FROM tables t
            JOIN files f ON f.id = t.file_id
            WHERE f.status IN ('ok', 'sem_texto')
            ORDER BY t.id
            """
        )
        for row in cur:
            for column in json.loads(row["columns_json"]):
                key = str(column)
                if key not in seen:
                    seen.add(key)
                    ordered.append(key)
        cur.close()
        return ordered

    def iter_master_rows(self) -> Iterator[tuple[str, str, str, str, int, dict[str, str | None]]]:
        """Itera todas as linhas tabulares com contexto do arquivo (streaming)."""
        cur = self.conn.execute(
            """
            SELECT f.name AS file_name, f.path AS file_path, t.name AS table_name,
                   t.origin, t.location, r.row_index, r.data_json, t.columns_json
            FROM rows r
            JOIN tables t ON t.id = r.table_id
            JOIN files f ON f.id = t.file_id
            WHERE f.status IN ('ok', 'sem_texto')
            ORDER BY f.path, t.id, r.row_index
            """
        )
        try:
            for row in cur:
                columns = json.loads(row["columns_json"])
                values = json.loads(row["data_json"])
                data = {
                    str(col): (values[i] if i < len(values) else None)
                    for i, col in enumerate(columns)
                }
                yield (
                    row["file_name"], row["file_path"], f"{row['origin']}:{row['table_name']}",
                    row["location"] or "", int(row["row_index"]), data,
                )
        finally:
            cur.close()

    def iter_file_rows(self) -> Iterator[sqlite3.Row]:
        cur = self.conn.execute("SELECT * FROM v_arquivos")
        try:
            yield from cur
        finally:
            cur.close()

    def iter_text_rows(self, *, max_chars: int = 32_000) -> Iterator[tuple[str, str, str, str, str]]:
        cur = self.conn.execute(
            """
            SELECT f.name, f.path, d.location, d.kind, d.content
            FROM documents d JOIN files f ON f.id = d.file_id
            ORDER BY f.path, d.id
            """
        )
        try:
            for row in cur:
                content = row["content"]
                if len(content) > max_chars:
                    content = content[:max_chars] + " …[truncado]"
                yield row["name"], row["path"], row["location"] or "", row["kind"], content
        finally:
            cur.close()

    def search(self, query: str, limit: int = 25) -> list[dict[str, Any]]:
        """Busca textual: FTS5 quando disponível, ``LIKE`` como fallback.

        Args:
            query: termo(s) de busca; a sintaxe FTS5 é aceita (ex.: ``"contrato AND 2024"``).
            limit: máximo de trechos retornados.
        """
        query = query.strip()
        if not query:
            return []
        rows: Iterable[sqlite3.Row]
        if self.fts_enabled:
            try:
                cur = self.conn.execute(
                    """
                    SELECT f.name, f.path, d.location, snippet(documents_fts, 0, '[', ']', '…', 25) AS trecho,
                           bm25(documents_fts) AS score
                    FROM documents_fts
                    JOIN documents d ON d.id = documents_fts.rowid
                    JOIN files f ON f.id = d.file_id
                    WHERE documents_fts MATCH ?
                    ORDER BY score
                    LIMIT ?
                    """,
                    (_fts_query(query), limit),
                )
                rows = cur.fetchall()
                cur.close()
                return [dict(r) for r in rows]
            except sqlite3.OperationalError as exc:
                logger.debug("FTS falhou (%s); usando LIKE.", exc)
        cur = self.conn.execute(
            """
            SELECT f.name, f.path, d.location, substr(d.content, 1, 400) AS trecho, 0 AS score
            FROM documents d JOIN files f ON f.id = d.file_id
            WHERE d.content LIKE ?
            LIMIT ?
            """,
            (f"%{query}%", limit),
        )
        rows = cur.fetchall()
        cur.close()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ helpers
def _pad(row: Sequence[str | None], width: int) -> list[str | None]:
    """Ajusta a linha ao número de colunas (evita JSON inconsistente)."""
    values = list(row[:width])
    if len(values) < width:
        values.extend([None] * (width - len(values)))
    return values


def _to_float(value: Any) -> float | None:
    """Converte valores monetários/numéricos brasileiros em ``float``."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("R$", "").replace("%", "").replace(" ", "")
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _fts_query(text: str) -> str:
    """Sanitiza a consulta do usuário para a sintaxe FTS5.

    Termos com espaços são unidos por ``AND``; aspas internas são removidas para
    não quebrar a expressão.
    """
    tokens = [t for t in text.replace('"', " ").split() if t]
    return " AND ".join(f'"{t}"' for t in tokens) if tokens else '""'
