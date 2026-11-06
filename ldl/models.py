"""Modelos de domínio compartilhados entre extratores, pipeline e banco."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Status = Literal["ok", "erro", "ignorado", "inalterado", "sem_texto"]


@dataclass(slots=True)
class TextBlock:
    """Trecho de texto extraído de um arquivo (página, documento inteiro...).

    Attributes:
        content: texto já normalizado (sem espaços repetidos nas pontas).
        location: rótulo legível, como ``"página 3"`` ou ``"corpo do arquivo"``.
        kind: ``"texto"`` para conteúdo corrido, ``"tabela_texto"`` para
            representação textual de uma tabela (fallback de PDF).
    """

    content: str
    location: str = "documento"
    kind: str = "texto"


@dataclass(slots=True)
class TableData:
    """Tabela tabular normalizada, pronta para persistência.

    Attributes:
        name: nome lógico (aba da planilha, ``csv``, ``pagina_3_tabela_1``...).
        origin: ``"sheet"``, ``"csv"``, ``"pdf"`` ou ``"txt"``.
        location: rótulo legível da origem (``"aba Vendas"``, ``"página 3"``).
        columns: cabeçalhos já normalizados e sem duplicidades.
        rows: linhas como listas de strings; ``None`` representa célula vazia.
    """

    name: str
    origin: str
    location: str
    columns: list[str]
    rows: list[list[str | None]] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return len(self.columns)


@dataclass(slots=True)
class ExtractionResult:
    """Resultado completo da extração de um arquivo."""

    tables: list[TableData] = field(default_factory=list)
    texts: list[TextBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.tables and not self.texts


@dataclass(slots=True)
class FileRecord:
    """Estado atual de um arquivo no banco (usado para indexação incremental)."""

    id: int
    path: Path
    mtime: float
    size_bytes: int


@dataclass(slots=True)
class ProgressEvent:
    """Evento de progresso consumido pela GUI e pela CLI.

    ``stage`` assume ``"scan"``, ``"extract"``, ``"done"`` ou ``"log"``.
    """

    stage: str
    current: int = 0
    total: int = 0
    path: str = ""
    status: str = ""
    message: str = ""
