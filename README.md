<div align="center">

# 🗄️ Local Data Lake

### Turn a messy folder of PDFs and spreadsheets into one searchable SQLite database.

Point it at a Windows folder. It extracts **text and tables** from PDF, Excel, CSV and TXT, stores everything in a queryable **SQLite** (with full-text search), and exports a **master spreadsheet**. Built to feed dashboards (Streamlit / Power BI) and AI agents.

[![CI](https://github.com/zaysauro/local_data_lake/actions/workflows/ci.yml/badge.svg)](https://github.com/zaysauro/local_data_lake/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows-0078D6.svg)](https://www.microsoft.com/windows)

</div>

---

```
source folder ──► scanner ──► extractors (pdfplumber/pandas) ──► SQLite ──► Excel/CSV
                                   │
                                   └──► per-file log (indexacao.log + relatorio_indexacao.csv)
```

## ✨ Highlights

- 📄 **PDF, Excel (`.xlsx/.xlsm/.xls`), CSV, TXT**: text *and* tables, with header normalization
- 🔎 **Full-text search** via SQLite FTS5, with snippets
- ⚡ **Incremental**: unchanged files are skipped; parallel extraction with safe serial writes
- 👀 **Watch mode**: re-indexes automatically when files change
- 🖥️ **GUI + CLI**: a CustomTkinter interface or scriptable commands
- 🤖 **AI-ready**: a read-only query script other tools and agents can call
- 📊 **Master spreadsheet**: one Excel or a set of CSVs, ready for Power BI

## 🚀 Install

Requires **Python 3.10+** (tested on 3.10.11 / Windows 11).

```powershell
cd local_data_lake
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

| Library | Used for |
|---|---|
| `pandas` | reading Excel/CSV and tabular normalization |
| `openpyxl` | `.xlsx`/`.xlsm` engine and final Excel output |
| `pdfplumber` | layout-aware text + `extract_tables()` from PDFs |
| `pypdf` | text fallback when `pdfplumber` isn't available |
| `customtkinter` | modern GUI |
| `watchdog` | real-time folder monitoring |
| `xlrd` (optional) | legacy `.xls` files |

## 🖱️ Usage

### GUI

```powershell
python main.py            # same as: python main.py gui
```

1. **Select…** the source folder (database and output paths are suggested automatically).
2. Set options: subfolders, hidden files, long index and thread count.
3. **▶ Index**: progress bar and live log; **⏹ Cancel** stops safely.
4. **📊 Export Excel** or **📄 Export CSV** writes the master spreadsheet to `saida/`.

### Command line

```powershell
# Index (creates <folder>/local_data_lake_saida/local_data_lake.db)
python main.py index --pasta "C:\Reports" --saida "C:\Reports\_index"

# Long index (cells table: one row per cell) + 4 threads
python main.py index --pasta "C:\Reports" --indice-longo --workers 4

# Master spreadsheet in Excel
python main.py export --db "C:\Reports\_index\local_data_lake.db" `
                      --saida "C:\Reports\_index\planilha_mestre.xlsx"

# Separate CSVs (arquivos.csv, consolidado.csv, textos.csv)
python main.py export --db local_data_lake.db --saida .\csv_mestre --formato csv

# Queries
python main.py stats
python main.py query --busca "contrato 2024"
python main.py query --tabelas
python main.py query --sql "SELECT name, rows_found FROM files ORDER BY rows_found DESC LIMIT 10"

# Continuous monitoring (re-index on change, 3 s debounce)
python main.py watch --pasta "C:\Reports" --intervalo 3
```

`python main.py --help` and `python main.py <command> --help` list every option.

### Query script (for other AIs and tools)

`examples/consultar_db.py` opens the database read-only and shows the three most useful query paths (metadata, text search and free SQL):

```powershell
python examples/consultar_db.py --stats
python examples/consultar_db.py --buscar "nota fiscal"
python examples/consultar_db.py --sql "SELECT * FROM v_arquivos" --csv arquivos.csv
```

## 🧱 Code structure

```
local_data_lake/
├─ main.py                  # entrypoint (CLI/GUI)
├─ ldl/
│  ├─ config.py             # Config + constants (extensions, exclusions)
│  ├─ models.py             # TableData, TextBlock, ProgressEvent, ExtractionResult
│  ├─ logging_setup.py      # rotating log (indexacao.log)
│  ├─ db.py                 # SQLite schema, transactional writes, queries, FTS5
│  ├─ scanner.py            # recursive scan with pruning + incremental hash
│  ├─ pipeline.py           # orchestration, parallelism, per-file report
│  ├─ exporter.py           # master spreadsheet (write-only Excel / CSVs)
│  ├─ watcher.py            # watchdog + debounce
│  ├─ cli.py                # argparse (index/export/query/stats/watch/gui)
│  ├─ gui.py                # CustomTkinter (thin view, thread-safe queue)
│  └─ extractors/
│     ├─ base.py            # protocol + header/cell normalization
│     ├─ spreadsheet.py     # Excel and CSV (encoding/separator detected)
│     ├─ pdf.py             # pdfplumber with pypdf fallback
│     ├─ text.py            # TXT (+ table if delimited)
│     └─ __init__.py        # extension -> extractor registry
├─ examples/consultar_db.py
├─ tests/test_smoke.py
├─ requirements.txt
└─ pyproject.toml
```

## 🗃️ Database schema

| Table / view | Contents |
|---|---|
| `files` | one row per file: path, size, `mtime`, hash, status, counters |
| `tables` | logical tables extracted (Excel sheet, PDF table, CSV) + columns as JSON |
| `rows` | rows of those tables (`data_json` aligned with `tables.columns_json`) |
| `documents` | running text per page/file |
| `documents_fts` | FTS5 index for search (`MATCH`) with *snippet* |
| `cells` | optional (`--indice-longo`): one row per cell, with converted `value_num` |
| `runs` | run history |
| `v_arquivos` | dashboard-ready view |

Possible `files.status` values: `ok`, `sem_texto` (scanned PDF), `erro`, `ignorado`.

```sql
-- files with the most extracted rows
SELECT name, tables_found, rows_found FROM files ORDER BY rows_found DESC LIMIT 20;

-- all rows of a given sheet
SELECT r.row_index, r.data_json
FROM rows r JOIN tables t ON t.id = r.table_id
WHERE t.name = 'Vendas' ORDER BY r.row_index;

-- numeric values of a column (requires --indice-longo)
SELECT table_name, row_index, value_num
FROM cells WHERE column_name = 'valor_total' AND value_num > 1000;

-- full-text search
SELECT f.name, snippet(documents_fts, 0, '[', ']', '…', 15)
FROM documents_fts JOIN documents d ON d.id = documents_fts.rowid
JOIN files f ON f.id = d.file_id
WHERE documents_fts MATCH '"contrato" AND "2024"' LIMIT 10;
```

### Streamlit in 4 lines

```python
import sqlite3, pandas as pd, streamlit as st
conn = sqlite3.connect("local_data_lake.db")
st.dataframe(pd.read_sql("SELECT * FROM v_arquivos", conn))
st.dataframe(pd.read_sql("SELECT * FROM tables ORDER BY n_rows DESC", conn))
```

## 🔬 How indexing works

* **Incremental:** if size and `mtime` didn't change (and the previous status was `ok`/`sem_texto`), the file is marked unchanged and not reopened. Files with errors are always reprocessed.
* **Parallelism:** extraction runs in `--workers` threads; SQLite writes happen serially on the main thread, avoiding `database is locked`.
* **Cooperative cancel:** the GUI signals a stop between files; the current batch is kept.
* **Normalization:** headers become identifiers (`"Valor Total (R$)"` → `valor_total_rs`), duplicates get `_2`, `_3`; dates become ISO; whole floats lose `.0`. Table values stay as faithful text (e.g. `1.234,56`); numeric conversion lives in `cells.value_num` (with `--indice-longo`).
* **Guards:** per-file size limit (`--max-mb`), rows per table (`--max-rows`), 2,000 characters per cell, 1,000,000 rows per Excel sheet.
* **Scanned PDFs** have no text layer and end up as `sem_texto`. Run OCR (e.g. `ocrmypdf in.pdf out.pdf`) and re-index.

## 📦 Package as an executable (optional)

```powershell
pip install pyinstaller
pyinstaller --noconfirm --windowed --name LocalDataLake ^
  --collect-all customtkinter ^
  --collect-data pdfplumber ^
  main.py
```

The executable ends up in `dist\LocalDataLake\`. For an installer, use Inno Setup with that folder.

## 🩺 Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `ModuleNotFoundError: pandas` | activate the venv and run `pip install -r requirements.txt` |
| `xlrd` missing for `.xls` | `pip install xlrd` |
| Excel won't open / permission denied | close the file in Excel before exporting |
| Many `sem_texto` files | scanned PDFs; apply OCR |
| Slow indexing over the network | lower `--workers` (network I/O saturates) or copy files locally |
| `database is locked` | don't open the `.db` for writing in another program; the app uses WAL and a 30 s timeout |

## 🧪 Tests

```powershell
python -m unittest discover -s tests -v
```

There's an `exemplo_dados/` folder ready to try:

```powershell
python main.py index --pasta .\exemplo_dados --saida .\exemplo_saida --indice-longo
python main.py export --db .\exemplo_saida\local_data_lake.db --saida .\exemplo_saida
```

Tests generate temporary sample files (a `cp1252` CSV, a delimited TXT, a two-sheet XLSX and a minimal PDF built byte by byte, with no extra dependencies) and check extraction, persistence, FTS search, incremental indexing and export.

## 🤝 Contributing

New extractors (DOCX, OCR, email) and Linux/macOS support are great first contributions. [Issues](https://github.com/zaysauro/local_data_lake/issues) and PRs are welcome.

<div align="center">

**If this saved you from copy-pasting reports by hand, drop a ⭐.**

</div>
