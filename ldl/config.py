"""Configuração central da aplicação.

Todos os caminhos são resolvidos para absolutos na criação, de modo que a GUI,
a CLI e o monitor de arquivos compartilhem exatamente o mesmo estado.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

#: Extensões suportadas pelo indexador.
SUPPORTED_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".pdf", ".xlsx", ".xls", ".xlsm", ".csv", ".txt"}
)

#: Padrões de nome de arquivo que nunca devem ser indexados (locks do Office etc.).
IGNORED_NAME_PATTERNS: Final[tuple[str, ...]] = ("~$", ".~lock", "thumbs.db", "desktop.ini")

#: Diretórios ignorados na varredura recursiva.
IGNORED_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {"__pycache__", ".git", ".svn", "node_modules", "$recycle.bin", "system volume information"}
)

#: Nome padrão do banco e da pasta de saída.
DEFAULT_DB_NAME: Final[str] = "local_data_lake.db"


@dataclass(slots=True)
class Config:
    """Parâmetros de uma execução de indexação/exportação.

    Attributes:
        root: pasta de origem varrida recursivamente.
        db_path: caminho do arquivo SQLite (criado se não existir).
        output_dir: pasta onde ficam Excel/CSV/logs exportados.
        recursive: se ``False``, olha apenas o primeiro nível.
        include_hidden: inclui arquivos/pastas ocultos.
        long_index: grava também a tabela ``cells`` (formato longo), útil para
            dashboards e consultas por coluna.
        workers: número de threads de extração. Escritas no SQLite continuam
            serializadas na thread principal.
        max_file_mb: arquivos maiores são ignorados (proteção contra OOM).
        max_rows_per_table: limite de linhas por tabela extraída.
        follow_symlinks: segue atalhos/junções durante a varredura.
        fts_enabled: cria/usa o índice de texto completo FTS5.
    """

    root: Path
    db_path: Path
    output_dir: Path
    recursive: bool = True
    include_hidden: bool = False
    long_index: bool = False
    workers: int = 2
    max_file_mb: int = 200
    max_rows_per_table: int = 100_000
    follow_symlinks: bool = False
    fts_enabled: bool = True
    #: Pastas adicionais a excluir (comparadas por nome, sem diferenciar caixa).
    extra_excluded_dirs: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()
        self.db_path = Path(self.db_path).expanduser().resolve()
        self.output_dir = Path(self.output_dir).expanduser().resolve()
        self.extra_excluded_dirs = tuple(d.strip().lower() for d in self.extra_excluded_dirs if d.strip())

    # ------------------------------------------------------------------ helpers
    @property
    def log_path(self) -> Path:
        """Arquivo de log textual da execução."""
        return self.output_dir / "indexacao.log"

    def ensure_dirs(self) -> None:
        """Garante que a pasta de saída e a do banco existam."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def is_excluded_dir(self, name: str) -> bool:
        """Informa se um diretório deve ser podado na varredura."""
        lowered = name.lower()
        return lowered in IGNORED_DIR_NAMES or lowered in self.extra_excluded_dirs

    def is_internal_path(self, path: Path) -> bool:
        """Indica se o caminho pertence à própria base/saída da ferramenta.

        Sem isso, quando ``output_dir`` fica dentro de ``root`` (caso padrão da
        GUI), o ``relatorio_indexacao.csv`` gerado seria reindexado e dispararia
        o monitor de arquivos em loop.
        """
        try:
            resolved = Path(path).resolve()
        except OSError:  # pragma: no cover - caminho inacessível
            return False
        candidates = {self.db_path, Path(f"{self.db_path}-wal"), Path(f"{self.db_path}-shm")}
        if resolved in candidates:
            return True
        try:
            if resolved.is_relative_to(self.output_dir):
                return True
        except AttributeError:  # pragma: no cover - Python < 3.9 (não suportado)
            if str(resolved).startswith(str(self.output_dir)):
                return True
        return False
