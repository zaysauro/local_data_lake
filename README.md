# Local Data Lake

[![CI](https://github.com/zaysauro/local_data_lake/actions/workflows/ci.yml/badge.svg)](https://github.com/zaysauro/local_data_lake/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows-0078D6.svg)](https://www.microsoft.com/windows)

Indexador local de relatórios: varre uma pasta do Windows, extrai **texto e tabelas** de
PDF, Excel, CSV e TXT, grava tudo em um **SQLite** consultável e gera uma **planilha
mestre** (Excel ou CSV). Feito para alimentar dashboards (Streamlit/Power BI) e agentes de IA.

```
pasta de origem ──► scanner ──► extratores (pdfplumber/pandas) ──► SQLite ──► Excel/CSV
                                     │
                                     └──► log por arquivo (indexacao.log + relatorio_indexacao.csv)
```

## 1. Instalação

Requer **Python 3.10+** (testado em 3.10.11 / Windows 11).

```powershell
cd local_data_lake
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Bibliotecas usadas e por quê:

| Biblioteca | Uso |
|---|---|
| `pandas` | leitura de Excel/CSV e normalização tabular |
| `openpyxl` | engine de `.xlsx`/`.xlsm` e geração do Excel final |
| `pdfplumber` | texto com layout + `extract_tables()` em PDFs |
| `pypdf` | fallback de texto quando `pdfplumber` não está disponível |
| `customtkinter` | interface gráfica moderna |
| `watchdog` | monitoramento da pasta em tempo real |
| `xlrd` (opcional) | arquivos `.xls` antigos |

## 2. Uso

### Interface gráfica

```powershell
python main.py            # equivale a: python main.py gui
```

1. **Selecionar…** a pasta de origem (o banco e a saída são sugeridos automaticamente).
2. Ajuste as opções: subpastas, arquivos ocultos, índice longo e número de threads.
3. **▶ Indexar** — barra de progresso e log em tempo real; **⏹ Cancelar** interrompe com segurança.
4. **📊 Exportar Excel** ou **📄 Exportar CSV** gera a planilha mestre em `saida/`.

### Linha de comando

```powershell
# Indexar (cria <pasta>/local_data_lake_saida/local_data_lake.db)
python main.py index --pasta "C:\Relatorios" --saida "C:\Relatorios\_indice"

# Índice longo (tabela cells: uma linha por célula) + 4 threads
python main.py index --pasta "C:\Relatorios" --indice-longo --workers 4

# Planilha mestre em Excel
python main.py export --db "C:\Relatorios\_indice\local_data_lake.db" `
                      --saida "C:\Relatorios\_indice\planilha_mestre.xlsx"

# CSVs separados (arquivos.csv, consolidado.csv, textos.csv)
python main.py export --db local_data_lake.db --saida .\csv_mestre --formato csv

# Consultas
python main.py stats
python main.py query --busca "contrato 2024"
python main.py query --tabelas
python main.py query --sql "SELECT name, rows_found FROM files ORDER BY rows_found DESC LIMIT 10"

# Monitoramento contínuo (reindexa a cada alteração, com debounce de 3 s)
python main.py watch --pasta "C:\Relatorios" --intervalo 3
```

`python main.py --help` e `python main.py <comando> --help` trazem todas as opções.

### Script de consulta (para outras IAs/ferramentas)

`examples/consultar_db.py` abre o banco em modo somente leitura e demonstra os três
caminhos de consulta mais úteis (metadados, busca textual e SQL livre):

```powershell
python examples/consultar_db.py --stats
python examples/consultar_db.py --buscar "nota fiscal"
python examples/consultar_db.py --sql "SELECT * FROM v_arquivos" --csv arquivos.csv
```

## 3. Estrutura do código

```
local_data_lake/
├─ main.py                  # entrypoint (CLI/GUI)
├─ ldl/
│  ├─ config.py             # Config + constantes (extensões, exclusões)
│  ├─ models.py             # TableData, TextBlock, ProgressEvent, ExtractionResult
│  ├─ logging_setup.py      # log rotativo (indexacao.log)
│  ├─ db.py                 # schema SQLite, escrita transacional, consultas, FTS5
│  ├─ scanner.py            # varredura recursiva com poda + hash incremental
│  ├─ pipeline.py           # orquestração, paralelismo, relatório por arquivo
│  ├─ exporter.py           # planilha mestre (Excel write-only / CSVs)
│  ├─ watcher.py            # watchdog + debounce
│  ├─ cli.py                # argparse (index/export/query/stats/watch/gui)
│  ├─ gui.py                # CustomTkinter (view fina, fila thread-safe)
│  └─ extractors/
│     ├─ base.py            # protocolo + normalização de cabeçalhos/células
│     ├─ spreadsheet.py     # Excel e CSV (encoding/sep detectados)
│     ├─ pdf.py             # pdfplumber com fallback pypdf
│     ├─ text.py            # TXT (+ tabela se delimitado)
│     └─ __init__.py        # registro extensão -> extrator
├─ examples/consultar_db.py
├─ tests/test_smoke.py
├─ requirements.txt
└─ pyproject.toml
```

## 4. Schema do banco

| Tabela / view | Conteúdo |
|---|---|
| `files` | um registro por arquivo: caminho, tamanho, `mtime`, hash, status, contadores |
| `tables` | tabelas lógicas extraídas (aba do Excel, tabela de PDF, CSV) + colunas em JSON |
| `rows` | linhas dessas tabelas (`data_json` alinhado a `tables.columns_json`) |
| `documents` | texto corrido por página/arquivo |
| `documents_fts` | índice FTS5 para busca (`MATCH`) com *snippet* |
| `cells` | opcional (`--indice-longo`): uma linha por célula, com `value_num` convertido |
| `runs` | histórico de execuções |
| `v_arquivos` | view pronta para dashboards |

Status possíveis em `files.status`: `ok`, `sem_texto` (PDF digitalizado), `erro`, `ignorado`.

Exemplos de SQL:

```sql
-- arquivos com mais linhas extraídas
SELECT name, tables_found, rows_found FROM files ORDER BY rows_found DESC LIMIT 20;

-- todas as linhas de uma aba específica
SELECT r.row_index, r.data_json
FROM rows r JOIN tables t ON t.id = r.table_id
WHERE t.name = 'Vendas' ORDER BY r.row_index;

-- valores numéricos de uma coluna (requer --indice-longo)
SELECT table_name, row_index, value_num
FROM cells WHERE column_name = 'valor_total' AND value_num > 1000;

-- busca textual
SELECT f.name, snippet(documents_fts, 0, '[', ']', '…', 15)
FROM documents_fts JOIN documents d ON d.id = documents_fts.rowid
JOIN files f ON f.id = d.file_id
WHERE documents_fts MATCH '"contrato" AND "2024"' LIMIT 10;
```

### Integração com Streamlit

```python
import sqlite3
import pandas as pd
import streamlit as st

conn = sqlite3.connect("local_data_lake.db")
st.dataframe(pd.read_sql("SELECT * FROM v_arquivos", conn))
st.dataframe(pd.read_sql("SELECT * FROM tables ORDER BY n_rows DESC", conn))
```

## 5. Como a indexação funciona

* **Incremental:** se tamanho e `mtime` não mudaram (e o status anterior era `ok`/`sem_texto`),
  o arquivo é marcado `inalterado` e não é reaberto. Arquivos com erro são sempre reprocessados.
* **Paralelismo:** extração em `--workers` threads; escritas no SQLite acontecem em série na
  thread principal, evitando `database is locked`.
* **Cancelamento cooperativo:** a GUI sinaliza parada entre arquivos; o lote atual é preservado.
* **Normalização:** cabeçalhos viram identificadores (`"Valor Total (R$)"` → `valor_total_rs`),
  duplicados recebem `_2`, `_3`; datas viram ISO; floats inteiros perdem o `.0`.
  Os valores das tabelas continuam como texto fiel ao arquivo (ex.: `1.234,56`);
  a conversão numérica fica em `cells.value_num` (com `--indice-longo`).
* **Proteções:** limite de tamanho por arquivo (`--max-mb`), de linhas por tabela
  (`--max-rows`), de 2.000 caracteres por célula e de 1.000.000 linhas por aba no Excel.
* **PDFs digitalizados** não têm camada de texto: ficam como `sem_texto`. Rode OCR
  (ex.: `ocrmypdf entrada.pdf saida.pdf`) e reindexe.

## 6. Empacotar como executável (opcional)

```powershell
pip install pyinstaller
pyinstaller --noconfirm --windowed --name LocalDataLake ^
  --collect-all customtkinter ^
  --collect-data pdfplumber ^
  main.py
```

O executável fica em `dist\LocalDataLake\`. Para um instalador, gere o `.exe` e use o
Inno Setup com o conteúdo dessa pasta.

## 7. Solução de problemas

| Sintoma | Causa provável / solução |
|---|---|
| `ModuleNotFoundError: pandas` | ative o venv e rode `pip install -r requirements.txt` |
| `xlrd` ausente em `.xls` | `pip install xlrd` |
| Excel não abre / permissão negada | feche o arquivo no Excel antes de exportar |
| Muitos arquivos `sem_texto` | PDFs escaneados; aplique OCR |
| Indexação lenta em rede | reduza `--workers` (I/O de rede satura) ou copie os arquivos localmente |
| `database is locked` | não abra o `.db` em modo escrita em outro programa; o app usa WAL e timeout de 30 s |

## 8. Testes

```powershell
python -m unittest discover -s tests -v
```

Há uma pasta `exemplo_dados/` pronta para experimentar:

```powershell
python main.py index --pasta .\exemplo_dados --saida .\exemplo_saida --indice-longo
python main.py export --db .\exemplo_saida\local_data_lake.db --saida .\exemplo_saida
```

Os testes criam arquivos de exemplo temporários (CSV com `cp1252`, TXT delimitado, XLSX com
duas abas e um PDF mínimo gerado byte a byte, sem dependências extras) e verificam
extração, persistência, busca FTS, indexação incremental e exportação.
