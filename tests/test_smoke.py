"""Testes de fumaça ponta a ponta (extração -> SQLite -> exportação).

Executar com::

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from ldl.config import Config
from ldl.exporter import export_csv, export_excel
from ldl.extractors.base import clean_text, normalize_header, normalize_headers
from ldl.pipeline import IndexingPipeline


def make_csv(path: Path) -> None:
    """CSV com separador ';' e acentos (formato comum de ERPs brasileiros)."""
    rows = [
        ["Cliente", "Valor Total (R$)", "Data"],
        ["Alfa Ltda", "1.234,56", "2024-01-15"],
        ["Beta S.A.", "980,00", "2024-02-03"],
        ["Gama ME", "150,90", "2024-02-20"],
    ]
    with path.open("w", encoding="cp1252", newline="") as handle:
        csv.writer(handle, delimiter=";").writerows(rows)


def make_xlsx(path: Path) -> None:
    """Planilha com duas abas, cabeçalho 'sujo' e célula vazia."""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Vendas"
    sheet.append(["Cliente", "Valor Total (R$)", "Data", "Valor Total (R$)"])
    sheet.append(["Alfa Ltda", 1234.56, "2024-01-15", 10])
    sheet.append(["Beta S.A.", 980, "2024-02-03", None])
    sheet.append([None, None, None, None])  # linha vazia deve ser descartada
    summary = workbook.create_sheet("Resumo")
    summary.append(["Indicador", "Valor"])
    summary.append(["Total", 2365.46])
    workbook.save(path)


def make_pdf(path: Path, lines: list[str]) -> None:
    """Gera um PDF 1.4 mínimo, com texto real e tabela de offsets válida.

    Evita dependência de geração de PDF em tempo de teste (reportlab/fpdf).
    """
    content_lines = ["BT /F1 12 Tf 72 740 Td 16 TL"]
    for line in lines:
        escaped = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content_lines.append(f"({escaped}) Tj T*")
    content_lines.append("ET")
    stream = "\n".join(content_lines).encode("latin-1")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    buffer = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(buffer))
        buffer += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_offset = len(buffer)
    buffer += f"xref\n0 {len(objects) + 1}\n".encode()
    buffer += b"0000000000 65535 f \n"
    for offset in offsets:
        buffer += f"{offset:010d} 00000 n \n".encode()
    buffer += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    path.write_bytes(buffer)


class NormalizationTests(unittest.TestCase):
    def test_header_normalization(self) -> None:
        self.assertEqual(normalize_header("Valor Total (R$)"), "valor_total_rs")
        self.assertEqual(normalize_header("  Situação  "), "situacao")
        self.assertEqual(normalize_header("2024"), "col_2024")
        self.assertEqual(normalize_headers(["A", "A", "", "B"]), ["a", "a_2", "coluna_3", "b"])

    def test_cell_cleaning(self) -> None:
        self.assertIsNone(clean_text(None))
        self.assertIsNone(clean_text(float("nan")))
        self.assertEqual(clean_text(3.0), "3")
        self.assertEqual(clean_text(3.25), "3.25")
        self.assertEqual(clean_text("  a\n\n b "), "a b")


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name) / "dados"
        root.mkdir()
        make_csv(root / "vendas.csv")
        make_xlsx(root / "relatorio.xlsx")
        make_pdf(root / "contrato.pdf", ["Relatorio de Vendas 2024", "Total geral 1234,56"])
        (root / "notas.txt").write_text(
            "ata;responsavel\nreuniao;ana\nentrega;bruno\n", encoding="utf-8"
        )
        (root / "ignorar.docx").write_bytes(b"nao suportado")

        cls.config = Config(
            root=root,
            db_path=Path(cls.tmp.name) / "base.db",
            output_dir=Path(cls.tmp.name) / "saida",
        )
        cls.config.ensure_dirs()
        cls.pipeline = IndexingPipeline(cls.config)
        cls.summary = cls.pipeline.run()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.pipeline.db.close()
        cls.tmp.cleanup()

    def test_summary_counts(self) -> None:
        self.assertEqual(self.summary.total, 4, "o .docx deve ser ignorado na varredura")
        self.assertEqual(self.summary.ok, 4, "\n".join(o.message for o in self.summary.outcomes))
        self.assertEqual(self.summary.errors, 0)

    def test_tables_and_texts_persisted(self) -> None:
        stats = self.pipeline.db.stats()
        self.assertGreaterEqual(stats["tabelas"], 4)  # csv, 2 abas e txt
        self.assertGreaterEqual(stats["textos"], 2)   # pdf + txt
        self.assertGreater(stats["linhas"], 5)

    def test_search(self) -> None:
        hits = self.pipeline.db.search("vendas")
        self.assertTrue(hits, "a busca textual deve encontrar 'Vendas'")
        self.assertTrue(any("pdf" in h["path"].lower() or "xlsx" in h["path"].lower() for h in hits))

    def test_incremental_second_run(self) -> None:
        again = IndexingPipeline(self.config, db=self.pipeline.db).run()
        self.assertEqual(again.unchanged, 4)
        self.assertEqual(again.ok, 0)

    def test_export_excel_and_csv(self) -> None:
        excel = export_excel(self.pipeline.db, self.config.output_dir / "mestre.xlsx")
        self.assertTrue(excel.exists() and excel.stat().st_size > 5_000)
        created = export_csv(self.pipeline.db, self.config.output_dir / "csv")
        self.assertEqual(len(created), 3)
        header = created[1].read_text(encoding="utf-8-sig").splitlines()[0]
        self.assertIn("valor_total_rs", header)


class CLIQueryTests(unittest.TestCase):
    def test_query_script_importable(self) -> None:
        import importlib.util
        import sys

        script = Path(__file__).resolve().parent.parent / "examples" / "consultar_db.py"
        spec = importlib.util.spec_from_file_location("consultar_db", script)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.main))


if __name__ == "__main__":
    unittest.main(verbosity=2)
