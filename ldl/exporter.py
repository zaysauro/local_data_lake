"""Exportação da "planilha mestre" consolidada.

Dois formatos:

* **Excel** — um arquivo ``.xlsx`` com as abas ``Resumo``, ``Arquivos``,
  ``Consolidado`` (todas as linhas tabulares, colunas unificadas) e ``Textos``.
  A escrita usa ``openpyxl`` em modo *write-only*, então memória constante mesmo
  com centenas de milhares de linhas.
* **CSV** — uma pasta com ``arquivos.csv``, ``consolidado.csv`` e ``textos.csv``
  (UTF-8 com BOM e separador ``;``, abertos diretamente no Excel pt-BR).

As colunas do consolidado são a união de todas as tabelas; células ausentes
ficam vazias, o que permite pivotar/filtrar em Excel, Power BI ou Streamlit.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .db import Database
from .logging_setup import get_logger

logger = get_logger("exporter")

#: Limite seguro de linhas por aba (o Excel aceita 1.048.576).
MAX_EXCEL_ROWS = 1_000_000

#: Limite de caracteres por célula no Excel.
EXCEL_CELL_LIMIT = 32_000

#: Prefixo aplicado a colunas de dados que colidem com as colunas de contexto.
_RESERVED = {"arquivo", "caminho", "tabela", "local", "linha"}

CONTEXT_HEADERS: tuple[str, ...] = ("arquivo", "caminho", "tabela", "local", "linha")


class ExportError(RuntimeError):
    """Falha esperada durante a exportação (dependência ausente, arquivo aberto)."""


def _require_openpyxl() -> tuple[object, object]:
    try:
        from openpyxl import Workbook  # noqa: PLC0415
        from openpyxl.cell import WriteOnlyCell  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        raise ExportError("openpyxl não instalado. Execute: pip install openpyxl") from exc
    return Workbook, WriteOnlyCell


def consolidated_headers(data_columns: list[str]) -> tuple[list[str], dict[str, str]]:
    """Monta o cabeçalho final e o mapa coluna-original -> cabeçalho.

    Colisões com as colunas de contexto recebem o prefixo ``dado_``.
    """
    headers = list(CONTEXT_HEADERS)
    mapping: dict[str, str] = {}
    for column in data_columns:
        header = f"dado_{column}" if column in _RESERVED else column
        mapping[column] = header
        headers.append(header)
    return headers, mapping


def export_excel(
    db: Database,
    target: Path,
    *,
    progress: Callable[[str, int], None] | None = None,
) -> Path:
    """Gera o arquivo Excel consolidado.

    Args:
        db: banco já indexado.
        target: caminho ``.xlsx`` de saída.
        progress: callback opcional ``(mensagem, linhas_escritas)``.

    Returns:
        O caminho do arquivo gerado.
    """
    Workbook, WriteOnlyCell = _require_openpyxl()
    target = Path(target).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    notify = progress or (lambda message, rows: None)

    workbook = Workbook(write_only=True)

    # ------------------------------------------------------------- Resumo
    summary = workbook.create_sheet("Resumo")
    summary.append(["Local Data Lake — resumo da base"])
    summary.append(["Gerado em", datetime.now().strftime("%d/%m/%Y %H:%M:%S")])
    summary.append(["Banco", str(db.db_path)])
    summary.append([])
    summary.append(["Indicador", "Valor"])
    for key, value in db.stats().items():
        summary.append([key.replace("_", " ").title(), value])

    # ------------------------------------------------------------ Arquivos
    files_sheet = workbook.create_sheet("Arquivos")
    file_headers = ["arquivo", "caminho", "extensao", "status", "tamanho_bytes",
                    "tabelas", "linhas", "caracteres_texto", "indexado_em", "mensagem"]
    files_sheet.append(file_headers)
    for row in db.iter_file_rows():
        files_sheet.append([
            row["name"], row["path"], row["extension"], row["status"], row["size_bytes"],
            row["tables_found"], row["rows_found"], row["text_chars"], row["indexed_at"],
            row["message"],
        ])

    # ---------------------------------------------------------- Consolidado
    data_columns = db.master_columns()
    headers, mapping = consolidated_headers(data_columns)
    sheet = workbook.create_sheet("Consolidado")
    sheet.append(headers)
    rows_in_sheet = 0
    total_rows = 0
    part = 1
    for file_name, file_path, table_label, location, row_index, data in db.iter_master_rows():
        if rows_in_sheet >= MAX_EXCEL_ROWS:
            part += 1
            sheet = workbook.create_sheet(f"Consolidado_{part}")
            sheet.append(headers)
            rows_in_sheet = 0
        values = [file_name, file_path, table_label, location, row_index]
        values.extend(data.get(column) for column in data_columns)
        sheet.append(values)
        rows_in_sheet += 1
        total_rows += 1
        if total_rows % 5_000 == 0:
            notify(f"Consolidado: {total_rows:,} linha(s)…".replace(",", "."), total_rows)

    # --------------------------------------------------------------- Textos
    texts_sheet = workbook.create_sheet("Textos")
    texts_sheet.append(["arquivo", "caminho", "local", "tipo", "texto"])
    for name, path, location, kind, content in db.iter_text_rows(max_chars=EXCEL_CELL_LIMIT):
        cell = WriteOnlyCell(texts_sheet, value=content)  # type: ignore[operator]
        texts_sheet.append([name, path, location, kind, cell])

    try:
        workbook.save(target)
    except PermissionError as exc:
        raise ExportError(f"não foi possível gravar '{target}'. Feche o arquivo no Excel e tente novamente.") from exc
    except Exception as exc:
        raise ExportError(f"falha ao gerar o Excel: {exc}") from exc

    notify(f"Excel gerado: {target.name} ({total_rows:,} linha(s))".replace(",", "."), total_rows)
    logger.info("Excel consolidado salvo em %s (%d linhas)", target, total_rows)
    return target


def export_csv(db: Database, out_dir: Path) -> list[Path]:
    """Gera CSVs separados (arquivos, consolidado, textos) em ``out_dir``.

    Returns:
        Lista dos arquivos criados.
    """
    out_dir = Path(out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    files_csv = out_dir / "arquivos.csv"
    with files_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["arquivo", "caminho", "extensao", "status", "tamanho_bytes",
                         "tabelas", "linhas", "caracteres_texto", "indexado_em", "mensagem"])
        for row in db.iter_file_rows():
            writer.writerow([row["name"], row["path"], row["extension"], row["status"],
                             row["size_bytes"], row["tables_found"], row["rows_found"],
                             row["text_chars"], row["indexed_at"], row["message"]])
    created.append(files_csv)

    data_columns = db.master_columns()
    headers, _ = consolidated_headers(data_columns)
    consolidated_csv = out_dir / "consolidado.csv"
    with consolidated_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(headers)
        for file_name, file_path, table_label, location, row_index, data in db.iter_master_rows():
            writer.writerow(
                [file_name, file_path, table_label, location, row_index]
                + [data.get(column) or "" for column in data_columns]
            )
    created.append(consolidated_csv)

    texts_csv = out_dir / "textos.csv"
    with texts_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["arquivo", "caminho", "local", "tipo", "texto"])
        writer.writerows(db.iter_text_rows(max_chars=1_000_000))
    created.append(texts_csv)

    logger.info("CSVs consolidados salvos em %s", out_dir)
    return created


def export(
    db: Database,
    target: Path,
    *,
    progress: Callable[[str, int], None] | None = None,
) -> list[Path]:
    """Exporta conforme a extensão do alvo (``.xlsx`` -> Excel, senão pasta CSV)."""
    target = Path(target)
    if target.suffix.lower() in {".xlsx", ".xlsm"}:
        return [export_excel(db, target, progress=progress)]
    return export_csv(db, target)
