"""Interface gráfica em CustomTkinter.

A GUI é uma *view* fina: toda a lógica fica no :class:`~ldl.pipeline.IndexingPipeline`,
executado em uma thread de trabalho. A comunicação com a thread principal usa
``queue.Queue`` + ``after`` (o único jeito seguro de tocar widgets Tk a partir de
threads). A interface nunca é bloqueada por extração, banco ou exportação.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import queue
import sys
import threading
from pathlib import Path
from tkinter import filedialog, messagebox

from .config import DEFAULT_DB_NAME, Config
from .db import Database
from .exporter import export_csv, export_excel
from .logging_setup import get_logger, setup_logging
from .models import ProgressEvent
from .pipeline import IndexingPipeline, RunSummary

logger = get_logger("gui")


def _enable_dpi_awareness() -> None:
    """Evita interface borrada em monitores com escala > 100% no Windows."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - sistemas antigos não têm shcore
        with contextlib.suppress(Exception):
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]


def launch(*, auto_close_ms: int | None = None) -> None:
    """Cria e executa a janela principal.

    Args:
        auto_close_ms: apenas para testes automatizados — fecha a janela após
            esse tempo (em milissegundos) sem exibi-la.
    """
    try:
        import customtkinter as ctk  # noqa: PLC0415 - import tardio para a CLI funcionar sem GUI
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ImportError("CustomTkinter não instalado. Execute: pip install customtkinter") from exc

    _enable_dpi_awareness()
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")

    class App(ctk.CTk):  # type: ignore[misc,name-defined]
        """Janela principal do Local Data Lake."""

        def __init__(self) -> None:
            super().__init__()
            self.title("Local Data Lake — indexador de relatórios")
            self.geometry("980x720")
            self.minsize(860, 620)

            self.events: queue.Queue[tuple[str, object]] = queue.Queue()
            self.cancel_event = threading.Event()
            self.worker: threading.Thread | None = None
            self.summary: RunSummary | None = None

            self.root_var = ctk.StringVar(value=str(Path.cwd()))
            self.db_var = ctk.StringVar(value=str(Path.cwd() / DEFAULT_DB_NAME))
            self.out_var = ctk.StringVar(value=str(Path.cwd() / "saida"))
            self.recursive_var = ctk.BooleanVar(value=True)
            self.hidden_var = ctk.BooleanVar(value=False)
            self.long_var = ctk.BooleanVar(value=False)
            self.workers_var = ctk.StringVar(value="2")

            self._build()
            self._refresh_stats()
            self.after(120, self._drain_events)
            self.protocol("WM_DELETE_WINDOW", self._on_close)

        # ------------------------------------------------------------- layout
        def _build(self) -> None:
            self.grid_columnconfigure(0, weight=1)
            self.grid_rowconfigure(4, weight=1)

            header = ctk.CTkLabel(
                self,
                text="Local Data Lake",
                font=ctk.CTkFont(size=24, weight="bold"),
                anchor="w",
            )
            header.grid(row=0, column=0, padx=20, pady=(18, 0), sticky="w")
            ctk.CTkLabel(
                self,
                text="Varre PDFs, planilhas e textos e consolide tudo em um banco SQLite consultável.",
                font=ctk.CTkFont(size=13),
                text_color=("gray30", "gray70"),
                anchor="w",
            ).grid(row=1, column=0, padx=20, pady=(0, 10), sticky="w")

            # ---------------------------------------------------- origem/destino
            paths = ctk.CTkFrame(self)
            paths.grid(row=2, column=0, padx=20, pady=6, sticky="ew")
            paths.grid_columnconfigure(1, weight=1)

            ctk.CTkLabel(paths, text="Pasta de origem").grid(row=0, column=0, padx=(14, 8), pady=(12, 4), sticky="w")
            ctk.CTkEntry(paths, textvariable=self.root_var).grid(row=0, column=1, pady=(12, 4), sticky="ew")
            ctk.CTkButton(paths, text="Selecionar…", width=110, command=self._pick_root).grid(
                row=0, column=2, padx=10, pady=(12, 4)
            )

            ctk.CTkLabel(paths, text="Banco de dados").grid(row=1, column=0, padx=(14, 8), pady=4, sticky="w")
            ctk.CTkEntry(paths, textvariable=self.db_var).grid(row=1, column=1, pady=4, sticky="ew")
            ctk.CTkButton(paths, text="Salvar como…", width=110, command=self._pick_db).grid(
                row=1, column=2, padx=10, pady=4
            )

            ctk.CTkLabel(paths, text="Pasta de saída").grid(row=2, column=0, padx=(14, 8), pady=(4, 12), sticky="w")
            ctk.CTkEntry(paths, textvariable=self.out_var).grid(row=2, column=1, pady=(4, 12), sticky="ew")
            ctk.CTkButton(paths, text="Selecionar…", width=110, command=self._pick_output).grid(
                row=2, column=2, padx=10, pady=(4, 12)
            )

            # ------------------------------------------------------- opções
            options = ctk.CTkFrame(self)
            options.grid(row=3, column=0, padx=20, pady=6, sticky="ew")
            ctk.CTkLabel(options, text="Opções", font=ctk.CTkFont(weight="bold")).grid(
                row=0, column=0, padx=(14, 16), pady=10, sticky="w"
            )
            ctk.CTkCheckBox(options, text="Incluir subpastas", variable=self.recursive_var).grid(
                row=0, column=1, padx=8, pady=10
            )
            ctk.CTkCheckBox(options, text="Arquivos ocultos", variable=self.hidden_var).grid(
                row=0, column=2, padx=8, pady=10
            )
            ctk.CTkCheckBox(options, text="Índice longo (células)", variable=self.long_var).grid(
                row=0, column=3, padx=8, pady=10
            )
            ctk.CTkLabel(options, text="Threads").grid(row=0, column=4, padx=(18, 4), pady=10)
            ctk.CTkOptionMenu(options, values=["1", "2", "4", "8"], width=70,
                              variable=self.workers_var).grid(row=0, column=5, padx=(0, 14), pady=10)

            # ------------------------------------------------------ log/progresso
            body = ctk.CTkFrame(self)
            body.grid(row=4, column=0, padx=20, pady=6, sticky="nsew")
            body.grid_columnconfigure(0, weight=1)
            body.grid_rowconfigure(1, weight=1)

            self.progress = ctk.CTkProgressBar(body, height=14)
            self.progress.grid(row=0, column=0, padx=14, pady=(14, 6), sticky="ew")
            self.progress.set(0)

            self.log_box = ctk.CTkTextbox(body, font=ctk.CTkFont(family="Consolas", size=12), wrap="none")
            self.log_box.grid(row=1, column=0, padx=14, pady=(0, 14), sticky="nsew")
            self.log_box.configure(state="disabled")

            # ----------------------------------------------------------- ações
            actions = ctk.CTkFrame(self, fg_color="transparent")
            actions.grid(row=5, column=0, padx=20, pady=(6, 4), sticky="ew")
            for column in range(6):
                actions.grid_columnconfigure(column, weight=0)
            actions.grid_columnconfigure(5, weight=1)

            self.btn_index = ctk.CTkButton(actions, text="▶  Indexar", height=38, command=self._start_indexing)
            self.btn_index.grid(row=0, column=0, padx=(0, 8))
            self.btn_cancel = ctk.CTkButton(
                actions, text="⏹  Cancelar", height=38, fg_color="#b3261e", hover_color="#8f1d17",
                command=self._cancel, state="disabled",
            )
            self.btn_cancel.grid(row=0, column=1, padx=8)
            self.btn_excel = ctk.CTkButton(
                actions, text="📊  Exportar Excel", height=38, fg_color="#1f6f4a", hover_color="#175638",
                command=lambda: self._export("xlsx"),
            )
            self.btn_excel.grid(row=0, column=2, padx=8)
            self.btn_csv = ctk.CTkButton(
                actions, text="📄  Exportar CSV", height=38, fg_color="#1f6f4a", hover_color="#175638",
                command=lambda: self._export("csv"),
            )
            self.btn_csv.grid(row=0, column=3, padx=8)
            self.btn_open = ctk.CTkButton(
                actions, text="📂  Abrir pasta", height=38, fg_color="gray40", hover_color="gray30",
                command=self._open_output,
            )
            self.btn_open.grid(row=0, column=4, padx=8)

            self.status = ctk.CTkLabel(self, text="Pronto.", anchor="w")
            self.status.grid(row=6, column=0, padx=22, pady=(0, 2), sticky="ew")
            self.stats_label = ctk.CTkLabel(
                self, text="", anchor="w", font=ctk.CTkFont(size=12),
                text_color=("gray35", "gray65"),
            )
            self.stats_label.grid(row=7, column=0, padx=22, pady=(0, 14), sticky="ew")

        # ------------------------------------------------------------ helpers
        def _log(self, message: str) -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", message.rstrip() + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        def _pick_root(self) -> None:
            folder = filedialog.askdirectory(initialdir=self.root_var.get() or str(Path.cwd()))
            if folder:
                self.root_var.set(folder)
                out = Path(folder) / "local_data_lake_saida"
                self.out_var.set(str(out))
                if not Path(self.db_var.get()).exists():
                    self.db_var.set(str(out / DEFAULT_DB_NAME))

        def _pick_db(self) -> None:
            path = filedialog.asksaveasfilename(
                defaultextension=".db",
                initialfile=DEFAULT_DB_NAME,
                filetypes=[("SQLite", "*.db"), ("Todos", "*.*")],
            )
            if path:
                self.db_var.set(path)

        def _pick_output(self) -> None:
            folder = filedialog.askdirectory(initialdir=self.out_var.get() or str(Path.cwd()))
            if folder:
                self.out_var.set(folder)

        def _make_config(self) -> Config:
            return Config(
                root=Path(self.root_var.get()),
                db_path=Path(self.db_var.get()),
                output_dir=Path(self.out_var.get()),
                recursive=self.recursive_var.get(),
                include_hidden=self.hidden_var.get(),
                long_index=self.long_var.get(),
                workers=int(self.workers_var.get()),
            )

        def _refresh_stats(self) -> None:
            db_path = Path(self.db_var.get())
            if not db_path.exists():
                self.stats_label.configure(text="Banco ainda não criado.")
                return
            try:
                with Database(db_path) as db:
                    stats = db.stats()
                self.stats_label.configure(
                    text=(
                        f"{stats['arquivos']} arquivo(s) · {stats['tabelas']} tabela(s) · "
                        f"{stats['linhas']:,} linha(s) · {stats['textos']} texto(s) · "
                        f"{stats['tamanho_mb']} MB · última: {stats['ultima_indexacao']}"
                    ).replace(",", ".")
                )
            except Exception as exc:  # noqa: BLE001 - apenas informativo
                self.stats_label.configure(text=f"Não foi possível ler o banco: {exc}")

        def _set_busy(self, busy: bool) -> None:
            state = "disabled" if busy else "normal"
            self.btn_index.configure(state=state)
            self.btn_excel.configure(state=state)
            self.btn_csv.configure(state=state)
            self.btn_cancel.configure(state="normal" if busy else "disabled")

        # ----------------------------------------------------------- indexação
        def _start_indexing(self) -> None:
            try:
                config = self._make_config()
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Configuração inválida", str(exc))
                return
            if not config.root.is_dir():
                messagebox.showerror("Pasta inválida", f"A pasta de origem não existe:\n{config.root}")
                return
            if not (0 < config.workers <= 16):
                messagebox.showerror("Threads inválidas", "Use um valor entre 1 e 16.")
                return

            config.ensure_dirs()
            setup_logging(config.log_path, console=False)
            self.cancel_event.clear()
            self._set_busy(True)
            self.progress.set(0)
            self.status.configure(text="Varrendo a pasta…")
            self._log(f"— Indexação iniciada —\nOrigem: {config.root}\nBanco:  {config.db_path}")

            def work() -> None:
                pipeline = IndexingPipeline(
                    config,
                    progress=lambda event: self.events.put(("progress", event)),
                    cancel_event=self.cancel_event,
                )
                try:
                    summary = pipeline.run()
                    pipeline.write_report(summary)
                    self.events.put(("done", summary))
                except Exception as exc:  # noqa: BLE001 - reporta na thread principal
                    logger.exception("Falha na indexação")
                    self.events.put(("error", f"{type(exc).__name__}: {exc}"))
                finally:
                    pipeline.close()

            self.worker = threading.Thread(target=work, name="ldl-gui-index", daemon=True)
            self.worker.start()

        def _cancel(self) -> None:
            if self.worker and self.worker.is_alive():
                self.cancel_event.set()
                self.status.configure(text="Cancelando… (o arquivo atual será concluído)")
                self._log("Cancelamento solicitado.")

        # ----------------------------------------------------------- exportação
        def _export(self, fmt: str) -> None:
            db_path = Path(self.db_var.get())
            if not db_path.exists():
                messagebox.showwarning("Banco ausente", "Indexe uma pasta antes de exportar.")
                return
            out_dir = Path(self.out_var.get())
            out_dir.mkdir(parents=True, exist_ok=True)
            self._set_busy(True)
            self.status.configure(text="Exportando…")
            self.progress.set(0.15)

            def work() -> None:
                try:
                    with Database(db_path) as db:
                        if fmt == "xlsx":
                            target = out_dir / f"planilha_mestre_{_stamp()}.xlsx"
                            created = [export_excel(
                                db, target,
                                progress=lambda message, rows: self.events.put(("log", message)),
                            )]
                        else:
                            created = export_csv(db, out_dir / f"csv_{_stamp()}")
                    self.events.put(("exported", created))
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Falha na exportação")
                    self.events.put(("error", str(exc)))

            threading.Thread(target=work, name="ldl-gui-export", daemon=True).start()

        def _open_output(self) -> None:
            path = Path(self.out_var.get())
            path.mkdir(parents=True, exist_ok=True)
            try:
                if sys.platform == "win32":
                    os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
                elif sys.platform == "darwin":
                    os.system(f'open "{path}"')
                else:
                    os.system(f'xdg-open "{path}"')
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Não foi possível abrir", str(exc))

        # ------------------------------------------------------- loop de eventos
        def _drain_events(self) -> None:
            try:
                while True:
                    kind, payload = self.events.get_nowait()
                    if kind == "progress":
                        self._on_progress(payload)  # type: ignore[arg-type]
                    elif kind == "log":
                        self._log(str(payload))
                    elif kind == "done":
                        self._on_done(payload)  # type: ignore[arg-type]
                    elif kind == "error":
                        self._on_error(str(payload))
                    elif kind == "exported":
                        self._on_exported(payload)  # type: ignore[arg-type]
            except queue.Empty:
                pass
            finally:
                self.after(120, self._drain_events)

        def _on_progress(self, event: ProgressEvent) -> None:
            if event.total:
                self.progress.set(min(1.0, event.current / event.total))
            if event.stage == "extract":
                label = f"{event.current}/{event.total} · {event.status} · {Path(event.path).name if event.path else ''}"
                self.status.configure(text=label[:140])
                if event.status in {"erro", "ignorado", "inalterado", "sem_texto"}:
                    self._log(f"[{event.status}] {event.path} {('- ' + event.message) if event.message else ''}")
            elif event.stage == "scan":
                self.status.configure(text=event.message or "Varrendo…")

        def _on_done(self, summary: RunSummary) -> None:
            self._set_busy(False)
            self.progress.set(1.0)
            self.summary = summary
            self.status.configure(text=summary.as_text())
            self._log(f"— Concluído —\n{summary.as_text()}")
            self._refresh_stats()

        def _on_exported(self, created: list[Path]) -> None:
            self._set_busy(False)
            self.progress.set(1.0)
            names = "\n".join(str(p) for p in created)
            self.status.configure(text="Exportação concluída.")
            self._log(f"Exportado:\n{names}")
            messagebox.showinfo("Exportação concluída", f"Arquivos gerados:\n{names}")

        def _on_error(self, message: str) -> None:
            self._set_busy(False)
            self.progress.set(0)
            self.status.configure(text="Falha na operação.")
            self._log(f"[erro] {message}")
            messagebox.showerror("Erro", message)

        def _on_close(self) -> None:
            if self.worker and self.worker.is_alive():
                if not messagebox.askyesno("Indexação em andamento", "Cancelar e fechar a aplicação?"):
                    return
                self.cancel_event.set()
            self.destroy()

    app = App()
    if auto_close_ms:
        app.withdraw()
        app.after(auto_close_ms, app.destroy)
    app.mainloop()


def _stamp() -> str:
    from datetime import datetime  # noqa: PLC0415

    return datetime.now().strftime("%Y%m%d_%H%M%S")
