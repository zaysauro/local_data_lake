"""Contrato comum dos motores de extração e utilitários de normalização."""

from __future__ import annotations

import math
import re
import unicodedata
from abc import ABC, abstractmethod
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..models import ExtractionResult

#: Tamanho máximo de um valor textual gravado (evita linhas gigantes de PDF).
MAX_CELL_CHARS = 2_000

_SPACES = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


@runtime_checkable
class Extractor(Protocol):
    """Interface implementada por todos os extratores."""

    name: str

    def supports(self, suffix: str) -> bool:
        """Informa se o extrator atende à extensão (ex.: ``.xlsx``)."""
        ...

    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        """Extrai tabelas e textos do arquivo, sem lançar exceção de domínio."""
        ...


class ExtractionError(RuntimeError):
    """Falha esperada de extração (biblioteca ausente, formato inválido, PDF protegido)."""


class BaseExtractor(ABC):
    """Base com normalização de texto/cabeçalhos compartilhada."""

    name: str = "base"
    suffixes: frozenset[str] = frozenset()

    def supports(self, suffix: str) -> bool:
        return suffix.lower() in self.suffixes

    @abstractmethod
    def extract(self, path: Path, *, max_rows: int = 100_000) -> ExtractionResult:
        """Realiza a extração; erros de I/O devem ser levantados para o pipeline."""


# ---------------------------------------------------------------- normalização
def clean_text(value: Any, *, limit: int = MAX_CELL_CHARS) -> str | None:
    """Converte qualquer célula em texto limpo (ou ``None`` se vazia).

    Regras:
        * ``NaN``/``NaT``/``None`` -> ``None``;
        * datas -> ISO (``YYYY-MM-DD``) ou ISO com hora;
        * floats inteiros -> sem ``.0`` (planilhas costumam devolver ``1.0``);
        * espaços/quebras repetidos -> um único espaço;
        * texto acima de ``limit`` caracteres é truncado com ``…``.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(round(value, 10)).rstrip("0").rstrip(".")

    text = str(value).replace("\x00", " ").replace("\u00a0", " ")
    text = _SPACES.sub(" ", text).strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[:limit].rstrip() + " …"
    return text


def normalize_header(raw: Any) -> str:
    """Normaliza um cabeçalho para um identificador seguro e legível.

    ``"Valor Total (R$)"`` -> ``"valor_total_r"``; acentos são removidos para
    facilitar SQL, Streamlit e nomes de colunas em Excel.
    """
    text = clean_text(raw, limit=120) or ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("r$", "rs").replace("%", "pct")
    text = _NON_ALNUM.sub("_", text).strip("_")
    text = re.sub(r"_{2,}", "_", text)
    if not text:
        return ""
    if text[0].isdigit():
        text = f"col_{text}"
    return text[:64]


def normalize_headers(raw_headers: list[Any]) -> list[str]:
    """Normaliza e desduplica cabeçalhos preservando a ordem original.

    Cabeçalhos vazios viram ``coluna_N``; repetidos recebem sufixo ``_2``, ``_3``…
    """
    result: list[str] = []
    used: dict[str, int] = {}
    for index, raw in enumerate(raw_headers, start=1):
        base = normalize_header(raw) or f"coluna_{index}"
        count = used.get(base, 0) + 1
        used[base] = count
        result.append(base if count == 1 else f"{base}_{count}")
    return result


def looks_like_header(row: list[Any]) -> bool:
    """Heurística usada em tabelas de PDF (primeira linha é cabeçalho?).

    Considera cabeçalho quando há 2+ células preenchidas, todas curtas, sem
    números dominantes e sem repetição.
    """
    cells = [clean_text(c, limit=80) for c in row]
    filled = [c for c in cells if c]
    if len(filled) < 2:
        return False
    if any(len(c) > 60 for c in filled):
        return False
    numeric = sum(1 for c in filled if _is_number(c))
    if numeric > len(filled) / 3:
        return False
    return len(set(filled)) == len(filled)


def _is_number(text: str) -> bool:
    probe = text.replace("R$", "").replace("%", "").replace(".", "").replace(",", ".").strip()
    try:
        float(probe)
        return True
    except ValueError:
        return False


def to_json_safe(value: Any) -> Any:
    """Converte tipos não serializáveis em JSON (datas, ``Decimal``...)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)
