import os
import re
import sys
import shutil
import subprocess
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QFont, QColor, QTextCursor
from PyQt5.QtWidgets import (
    QApplication,
    QWidget,
    QLabel,
    QLineEdit,
    QTextEdit,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QFileDialog,
    QMessageBox,
    QCheckBox,
    QFrame,
    QComboBox,
    QProgressBar,
    QGraphicsDropShadowEffect,
    QTabWidget,
    QGroupBox,
    QRadioButton,
    QButtonGroup,
)


APP_TITLE = "GitHub Uploader Pro"


def get_git_executable():
    git_path = shutil.which("git")
    if git_path and os.path.exists(git_path):
        return git_path

    possible_paths = [
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
        r"C:\Program Files (x86)\Git\bin\git.exe",
    ]

    for path in possible_paths:
        if os.path.exists(path):
            return path

    return None


@dataclass
class UploadConfig:
    folder: str
    repo_url: str
    branch: str
    commit_message: str
    create_readme: bool
    create_gitignore: bool
    create_license: bool
    license_name: str
    init_if_needed: bool
    add_all: bool
    set_main_branch: bool
    token: str
    username: str


@dataclass
class UpdateConfig:
    folder: str
    branch: str
    commit_message: str
    add_all: bool
    token: str
    username: str
    repo_url: Optional[str] = None


class Worker(QThread):
    log_signal = pyqtSignal(str, str)
    progress_signal = pyqtSignal(int)
    status_signal = pyqtSignal(str)
    done_signal = pyqtSignal(bool, str)

    def __init__(self, git_cmd: str):
        super().__init__()
        self.git_cmd = git_cmd
        self.config = None
        self.update_config = None
        self.mode = "upload"  # 'upload' or 'update'

    def run(self):
        try:
            if self.mode == "upload":
                self._run_upload()
            else:
                self._run_update()
        except Exception as e:
            self.done_signal.emit(False, str(e))

    def _run_upload(self):
        config = self.config
        folder = Path(config.folder).resolve()

        if not folder.exists() or not folder.is_dir():
            raise RuntimeError("La carpeta seleccionada no existe o no es válida.")

        if not config.repo_url.strip():
            raise RuntimeError("Debes escribir la URL del repositorio GitHub.")

        self._step(3, "Validando carpeta")
        self._log(f"Carpeta: {folder}")

        git_dir = folder / ".git"
        if not git_dir.exists():
            if config.init_if_needed:
                self._step(10, "Inicializando repositorio Git")
                self._run_git(["init"], folder, "Inicializando Git")
            else:
                raise RuntimeError("La carpeta no tiene .git. Activa 'Inicializar Git si no existe'.")

        self._step(18, "Creando archivos opcionales")
        self._create_optional_files(folder)

        if config.add_all:
            self._step(30, "Agregando archivos")
            self._run_git(["add", "."], folder, "Agregando archivos al repositorio")

        self._step(42, "Verificando cambios")
        if self._has_changes(folder):
            self._step(52, "Creando commit")
            self._run_git(
                ["commit", "-m", config.commit_message],
                folder,
                f'Creando commit: "{config.commit_message}"'
            )
        else:
            self._log("No hay cambios para commitear.", "warning")

        if config.set_main_branch:
            self._step(64, "Configurando rama")
            self._run_git(
                ["branch", "-M", config.branch],
                folder,
                f"Configurando rama principal: {config.branch}"
            )

        self._step(74, "Configurando remote")
        self._configure_remote(folder, config.repo_url)

        self._step(88, "Enviando a GitHub")
        self._push(folder, config.repo_url, config.branch, config.token, config.username)

        self._step(100, "Finalizado")
        self.done_signal.emit(True, "Proyecto subido correctamente a GitHub.")

    def _run_update(self):
        config = self.update_config
        folder = Path(config.folder).resolve()

        if not folder.exists() or not folder.is_dir():
            raise RuntimeError("La carpeta seleccionada no existe o no es válida.")

        self._step(5, "Validando repositorio Git")
        git_dir = folder / ".git"
        if not git_dir.exists():
            raise RuntimeError("La carpeta no tiene un repositorio Git inicializado.")

        self._log(f"Carpeta: {folder}")

        # Obtener URL del remote si no se proporcionó
        repo_url = config.repo_url
        if not repo_url:
            repo_url = self._get_remote_url(folder)
            if not repo_url:
                raise RuntimeError("No se pudo obtener la URL del remote. Especifica la URL manualmente.")
            self._log(f"URL detectada: {repo_url}", "info")

        self._step(15, "Verificando rama actual")
        current_branch = self._get_current_branch(folder)
        if current_branch != config.branch:
            self._log(f"Cambiando de {current_branch} a {config.branch}", "warning")
            self._run_git(["checkout", config.branch], folder, f"Cambiando a rama {config.branch}")

        if config.add_all:
            self._step(30, "Agregando archivos modificados")
            self._run_git(["add", "."], folder, "Agregando archivos al repositorio")

        self._step(50, "Verificando cambios")
        if self._has_changes(folder):
            self._step(65, "Creando commit")
            self._run_git(
                ["commit", "-m", config.commit_message],
                folder,
                f'Creando commit: "{config.commit_message}"'
            )
        else:
            self._log("No hay cambios para commitear.", "warning")
            self._step(80, "No hay cambios")
            self._step(100, "Finalizado")
            self.done_signal.emit(True, "No hay cambios para subir.")
            return

        self._step(80, "Enviando cambios a GitHub")
        self._push(folder, repo_url, config.branch, config.token, config.username)

        self._step(100, "Finalizado")
        self.done_signal.emit(True, "Cambios subidos correctamente a GitHub.")

    def _get_remote_url(self, folder: Path) -> Optional[str]:
        try:
            remotes = self._run_git(["remote", "-v"], folder, capture=True)
            for line in remotes.splitlines():
                if "origin" in line and "(push)" in line:
                    # Extraer URL: origin  https://... (push)
                    parts = line.split()
                    if len(parts) >= 2:
                        return parts[1]
            return None
        except Exception:
            return None

    def _get_current_branch(self, folder: Path) -> str:
        try:
            result = self._run_git(["branch", "--show-current"], folder, capture=True)
            return result.strip()
        except Exception:
            return "main"

    def _step(self, value: int, text: str):
        self.progress_signal.emit(value)
        self.status_signal.emit(text)
        self._log(f"[{value}%] {text}")

    def _log(self, text: str, level: str = "info"):
        self.log_signal.emit(text, level)

    def _mask(self, text: str) -> str:
        if self.config and self.config.token.strip():
            text = text.replace(self.config.token, "********")
        if self.update_config and self.update_config.token.strip():
            text = text.replace(self.update_config.token, "********")
        return text

    def _run_git(self, args, cwd: Path, desc: str = "", capture=False, ignore_error=False):
        if desc:
            self._log(f"→ {desc}", "info")

        cmd_preview = " ".join([self.git_cmd] + args)
        self._log("$ " + self._mask(cmd_preview), "info")

        completed = subprocess.run(
            [self.git_cmd, *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        stdout = completed.stdout.strip()
        stderr = completed.stderr.strip()

        if stdout:
            self._log(self._mask(stdout), "info")

        if stderr:
            self._log(
                self._mask(stderr),
                "warning" if completed.returncode == 0 else "error"
            )

        if completed.returncode != 0 and not ignore_error:
            raise RuntimeError(stderr or stdout or f"Falló: {' '.join(args)}")

        if capture:
            return completed.stdout
        return ""

    def _has_changes(self, folder: Path) -> bool:
        result = self._run_git(["status", "--porcelain"], folder, capture=True)
        return bool(result.strip())

    def _configure_remote(self, folder: Path, repo_url: str):
        if not repo_url:
            raise RuntimeError("La URL del repositorio está vacía.")

        remotes = self._run_git(["remote"], folder, capture=True)
        remote_names = remotes.split()

        if "origin" in remote_names:
            current_url = self._run_git(["remote", "get-url", "origin"], folder, capture=True).strip()
            if current_url != repo_url:
                self._run_git(
                    ["remote", "set-url", "origin", repo_url],
                    folder,
                    "Actualizando remote origin"
                )
            else:
                self._log("El remote origin ya estaba configurado correctamente.", "success")
        else:
            self._run_git(
                ["remote", "add", "origin", repo_url],
                folder,
                "Agregando remote origin"
            )

    def _push(self, folder: Path, repo_url: str, branch: str, token: str, username: str):
        push_target = "origin"
        branch = branch.strip() or "main"

        if token:
            if not repo_url.lower().startswith("https://"):
                raise RuntimeError("El token solo funciona con repositorios HTTPS.")
            clean = repo_url.replace("https://", "", 1)
            user = username.strip() or "x-access-token"
            push_target = f"https://{user}:{token}@{clean}"
            self._log("Usando autenticación temporal con token.", "warning")

        self._run_git(
            ["push", "-u", push_target, branch],
            folder,
            f"Haciendo push a {branch}"
        )

    def _create_optional_files(self, folder: Path):
        config = self.config

        if config.create_readme:
            readme = folder / "README.md"
            if not readme.exists():
                readme.write_text(
                    f"# {folder.name}\n\nProyecto subido con GitHub Uploader Pro.\n",
                    encoding="utf-8"
                )
                self._log("README.md creado.", "success")
            else:
                self._log("README.md ya existe.", "warning")

        if config.create_gitignore:
            gitignore = folder / ".gitignore"
            if not gitignore.exists():
                gitignore.write_text(
                    "__pycache__/\n"
                    "*.pyc\n"
                    "*.pyo\n"
                    "*.log\n"
                    ".env\n"
                    ".venv/\n"
                    "venv/\n"
                    "env/\n"
                    "build/\n"
                    "dist/\n"
                    ".idea/\n"
                    ".vscode/\n"
                    ".pytest_cache/\n",
                    encoding="utf-8"
                )
                self._log(".gitignore creado.", "success")
            else:
                self._log(".gitignore ya existe.", "warning")

        if config.create_license:
            license_file = folder / "LICENSE"
            if not license_file.exists():
                license_file.write_text(
                    self._license_text(config.license_name),
                    encoding="utf-8"
                )
                self._log(f"LICENSE creada ({config.license_name}).", "success")
            else:
                self._log("LICENSE ya existe.", "warning")

    def _license_text(self, license_name: str) -> str:
        if license_name == "MIT":
            return (
                "MIT License\n\n"
                "Copyright (c) 2026\n\n"
                "Permission is hereby granted, free of charge, to any person obtaining a copy "
                "of this software and associated documentation files (the \"Software\"), to deal "
                "in the Software without restriction, including without limitation the rights "
                "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell "
                "copies of the Software, and to permit persons to whom the Software is "
                "furnished to do so, subject to the following conditions:\n\n"
                "The above copyright notice and this permission notice shall be included in all "
                "copies or substantial portions of the Software.\n\n"
                "THE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND.\n"
            )
        if license_name == "Apache-2.0":
            return (
                "Apache License\n"
                "Version 2.0, January 2004\n"
                "http://www.apache.org/licenses/\n"
            )
        if license_name == "GPL-3.0":
            return (
                "GNU GENERAL PUBLIC LICENSE\n"
                "Version 3, 29 June 2007\n"
            )
        return "Sin licencia específica."


class Card(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(35)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 100))
        self.setGraphicsEffect(shadow)


class GitHubUploader(QWidget):
    def __init__(self):
        super().__init__()
        self.worker = None
        self.git_cmd = None
        self.setWindowTitle(APP_TITLE)
        self.resize(1100, 850)
        self._build_ui()
        self._apply_styles()
        self._detect_git_on_start()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        # Header
        title = QLabel("GitHub Uploader Pro")
        title.setObjectName("title")

        subtitle = QLabel(
            "Sube tu proyecto a GitHub o actualiza cambios existentes con un solo clic. "
            "Progreso en tiempo real y consola interactiva."
        )
        subtitle.setWordWrap(True)
        subtitle.setObjectName("subtitle")

        root.addWidget(title)
        root.addWidget(subtitle)

        self.git_status = QLabel("Git: comprobando...")
        self.git_status.setObjectName("gitStatus")
        root.addWidget(self.git_status)

        # Main Card
        card = Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(14)

        # Tab Widget
        self.tab_widget = QTabWidget()
        self.tab_widget.setObjectName("mainTabs")

        # Pestaña SUBIR
        upload_tab = self._create_upload_tab()
        self.tab_widget.addTab(upload_tab, "🚀 Subir Proyecto")

        # Pestaña ACTUALIZAR
        update_tab = self._create_update_tab()
        self.tab_widget.addTab(update_tab, "🔄 Actualizar Cambios")

        card_layout.addWidget(self.tab_widget)

        # Status and Progress (compartidos)
        self.status_label = QLabel("Esperando...")
        self.status_label.setObjectName("statusLabel")

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")

        self.run_btn = QPushButton("Subir proyecto")
        self.run_btn.setObjectName("primaryButton")
        self.run_btn.clicked.connect(self.start_upload)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMinimumHeight(280)

        card_layout.addWidget(self.status_label)
        card_layout.addWidget(self.progress)
        card_layout.addWidget(self.run_btn)
        card_layout.addWidget(QLabel("📋 Consola de comandos"))
        card_layout.addWidget(self.log_output)

        root.addWidget(card)

        # Conectar cambio de pestaña
        self.tab_widget.currentChanged.connect(self.on_tab_changed)

    def _create_upload_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(14)

        # Carpeta
        folder_label = QLabel("📁 Carpeta del proyecto")
        self.folder_input = QLineEdit()
        self.folder_input.setPlaceholderText("Ej: C:/MiProyecto")
        self.folder_input.setText(str(Path.cwd()))
        browse_btn = QPushButton("Elegir carpeta")
        browse_btn.clicked.connect(self.choose_folder)

        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_input, 1)
        folder_row.addWidget(browse_btn)

        # Repo URL
        repo_label = QLabel("🔗 URL del repositorio GitHub")
        self.repo_input = QLineEdit()
        self.repo_input.setPlaceholderText("https://github.com/usuario/repositorio.git")

        # Rama y commit
        branch_row = QHBoxLayout()
        self.branch_input = QLineEdit("main")
        self.commit_input = QLineEdit("first commit")
        branch_row.addWidget(self._labeled_widget("🌿 Rama", self.branch_input), 1)
        branch_row.addWidget(self._labeled_widget("✏️ Mensaje del commit", self.commit_input), 2)

        # Opciones
        self.init_check = QCheckBox("Inicializar Git si no existe")
        self.init_check.setChecked(True)

        self.add_all_check = QCheckBox("Agregar todos los archivos automáticamente")
        self.add_all_check.setChecked(True)

        self.main_branch_check = QCheckBox("Forzar nombre de rama principal")
        self.main_branch_check.setChecked(True)

        self.readme_check = QCheckBox("Crear README.md si falta")
        self.readme_check.setChecked(True)

        self.gitignore_check = QCheckBox("Crear .gitignore si falta")
        self.gitignore_check.setChecked(True)

        self.license_check = QCheckBox("Crear LICENSE si falta")
        self.license_check.setChecked(False)

        self.license_combo = QComboBox()
        self.license_combo.addItems(["MIT", "Apache-2.0", "GPL-3.0"])

        license_row = QHBoxLayout()
        license_row.addWidget(self.license_check)
        license_row.addWidget(self.license_combo)
        license_row.addStretch(1)

        # Autenticación
        self.user_input = QLineEdit()
        self.user_input.setPlaceholderText("Usuario GitHub opcional")

        self.token_input = QLineEdit()
        self.token_input.setEchoMode(QLineEdit.Password)
        self.token_input.setPlaceholderText("Token PAT opcional")

        auth_row = QHBoxLayout()
        auth_row.addWidget(self._labeled_widget("👤 Usuario", self.user_input))
        auth_row.addWidget(self._labeled_widget("🔑 Token / PAT", self.token_input))

        # Agregar todo
        layout.addWidget(folder_label)
        layout.addLayout(folder_row)
        layout.addWidget(repo_label)
        layout.addWidget(self.repo_input)
        layout.addLayout(branch_row)
        layout.addWidget(self.init_check)
        layout.addWidget(self.add_all_check)
        layout.addWidget(self.main_branch_check)
        layout.addWidget(self.readme_check)
        layout.addWidget(self.gitignore_check)
        layout.addLayout(license_row)
        layout.addLayout(auth_row)
        layout.addStretch()

        return tab

    def _create_update_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(14)

        # Carpeta
        folder_label = QLabel("📁 Carpeta del proyecto")
        self.update_folder_input = QLineEdit()
        self.update_folder_input.setPlaceholderText("Ej: C:/MiProyecto")
        self.update_folder_input.setText(str(Path.cwd()))
        browse_btn = QPushButton("Elegir carpeta")
        browse_btn.clicked.connect(self.choose_update_folder)

        folder_row = QHBoxLayout()
        folder_row.addWidget(self.update_folder_input, 1)
        folder_row.addWidget(browse_btn)

        # URL (opcional)
        repo_label = QLabel("🔗 URL del repositorio (opcional - se detecta automáticamente)")
        self.update_repo_input = QLineEdit()
        self.update_repo_input.setPlaceholderText("https://github.com/usuario/repositorio.git (dejar vacío para detectar)")

        # Rama y commit
        branch_row = QHBoxLayout()
        self.update_branch_input = QLineEdit("main")
        self.update_commit_input = QLineEdit("update: cambios realizados")
        branch_row.addWidget(self._labeled_widget("🌿 Rama", self.update_branch_input), 1)
        branch_row.addWidget(self._labeled_widget("✏️ Mensaje del commit", self.update_commit_input), 2)

        # Opciones
        self.update_add_all_check = QCheckBox("Agregar todos los archivos modificados")
        self.update_add_all_check.setChecked(True)

        # Autenticación
        self.update_user_input = QLineEdit()
        self.update_user_input.setPlaceholderText("Usuario GitHub opcional")

        self.update_token_input = QLineEdit()
        self.update_token_input.setEchoMode(QLineEdit.Password)
        self.update_token_input.setPlaceholderText("Token PAT opcional")

        auth_row = QHBoxLayout()
        auth_row.addWidget(self._labeled_widget("👤 Usuario", self.update_user_input))
        auth_row.addWidget(self._labeled_widget("🔑 Token / PAT", self.update_token_input))

        # Info adicional
        info_group = QGroupBox("ℹ️ Información")
        info_layout = QVBoxLayout(info_group)
        info_label = QLabel(
            "• Esta pestaña actualiza un repositorio ya existente.\n"
            "• Hace add, commit y push de los cambios nuevos.\n"
            "• La URL se detecta automáticamente del remote 'origin'.\n"
            "• Puedes especificar una URL diferente si lo deseas."
        )
        info_label.setWordWrap(True)
        info_label.setStyleSheet("color: #9ca3af; font-size: 12px;")
        info_layout.addWidget(info_label)

        # Agregar todo
        layout.addWidget(folder_label)
        layout.addLayout(folder_row)
        layout.addWidget(repo_label)
        layout.addWidget(self.update_repo_input)
        layout.addLayout(branch_row)
        layout.addWidget(self.update_add_all_check)
        layout.addLayout(auth_row)
        layout.addWidget(info_group)
        layout.addStretch()

        return tab

    def _labeled_widget(self, label_text, widget):
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        label = QLabel(label_text)
        label.setObjectName("fieldLabel")
        box.addWidget(label)
        box.addWidget(widget)
        container = QWidget()
        container.setLayout(box)
        return container

    def _apply_styles(self):
        self.setStyleSheet(
            """
            QWidget {
                background: #0b1020;
                color: #e5e7eb;
                font-family: Segoe UI, Arial, sans-serif;
                font-size: 14px;
            }
            QLabel#title {
                font-size: 32px;
                font-weight: 800;
                color: #ffffff;
            }
            QLabel#subtitle {
                color: #9ca3af;
                font-size: 14px;
                padding-bottom: 4px;
            }
            QLabel#gitStatus {
                color: #93c5fd;
                font-size: 13px;
                font-weight: 600;
            }
            QLabel#statusLabel {
                color: #cbd5e1;
                font-size: 13px;
                font-weight: 600;
                padding: 4px 0;
            }
            QLabel#fieldLabel {
                color: #cbd5e1;
                font-size: 12px;
                font-weight: 700;
            }
            QFrame#card {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #111827, stop:1 #172554);
                border: 1px solid rgba(255,255,255,0.08);
                border-radius: 22px;
            }
            QLineEdit, QTextEdit, QComboBox {
                background: rgba(15, 23, 42, 0.98);
                border: 1px solid #334155;
                border-radius: 12px;
                padding: 10px 12px;
                color: #f8fafc;
            }
            QLineEdit:focus, QTextEdit:focus, QComboBox:focus {
                border: 1px solid #60a5fa;
            }
            QPushButton {
                background: #1f2937;
                border: 1px solid #374151;
                border-radius: 12px;
                padding: 11px 16px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #273449;
            }
            QPushButton#primaryButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #2563eb, stop:1 #7c3aed);
                border: none;
                font-size: 15px;
                padding: 14px 18px;
            }
            QPushButton#primaryButton:hover {
                background: #3b82f6;
            }
            QPushButton:disabled {
                background: #374151;
                color: #9ca3af;
            }
            QCheckBox {
                spacing: 8px;
                color: #e2e8f0;
                font-weight: 500;
            }
            QCheckBox::indicator {
                width: 18px;
                height: 18px;
            }
            QCheckBox::indicator:unchecked {
                border: 1px solid #64748b;
                border-radius: 6px;
                background: #0f172a;
            }
            QCheckBox::indicator:checked {
                border: 1px solid #60a5fa;
                border-radius: 6px;
                background: #2563eb;
            }
            QProgressBar {
                background: #0f172a;
                border: 1px solid #334155;
                border-radius: 10px;
                text-align: center;
                padding: 2px;
                min-height: 24px;
                font-weight: 700;
            }
            QProgressBar::chunk {
                border-radius: 8px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #22c55e, stop:1 #3b82f6);
            }
            QTabWidget::pane {
                background: transparent;
                border: none;
            }
            QTabBar::tab {
                background: #1e293b;
                color: #94a3b8;
                padding: 10px 24px;
                margin-right: 6px;
                border-top-left-radius: 12px;
                border-top-right-radius: 12px;
                font-weight: 600;
                font-size: 13px;
            }
            QTabBar::tab:selected {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #2563eb, stop:1 #7c3aed);
                color: white;
            }
            QTabBar::tab:hover:!selected {
                background: #334155;
                color: #e2e8f0;
            }
            QGroupBox {
                border: 1px solid #334155;
                border-radius: 12px;
                margin-top: 12px;
                padding-top: 12px;
                font-weight: 600;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 16px;
                padding: 0 8px;
            }
            """
        )

    def _detect_git_on_start(self):
        self.git_cmd = get_git_executable()
        if self.git_cmd:
            self.git_status.setText(f"✅ Git detectado: {self.git_cmd}")
            self.git_status.setStyleSheet("color: #4ade80; font-weight: 700;")
        else:
            self.git_status.setText("❌ Git no detectado - Instala Git para continuar")
            self.git_status.setStyleSheet("color: #f87171; font-weight: 700;")

    def choose_folder(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "Selecciona la carpeta del proyecto",
            self.folder_input.text() or str(Path.cwd())
        )
        if selected:
            self.folder_input.setText(selected)

    def choose_update_folder(self):
        selected = QFileDialog.getExistingDirectory(
            self,
            "Selecciona la carpeta del proyecto",
            self.update_folder_input.text() or str(Path.cwd())
        )
        if selected:
            self.update_folder_input.setText(selected)

    def _append_log(self, text: str, level: str = "info"):
        colors = {
            "info": "#cbd5e1",
            "warning": "#fbbf24",
            "error": "#f87171",
            "success": "#4ade80",
        }
        color = colors.get(level, "#cbd5e1")
        safe = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
        )
        self.log_output.append(f'<span style="color:{color}">{safe}</span>')
        self.log_output.moveCursor(QTextCursor.End)

    def _check_git_installed(self):
        self.git_cmd = get_git_executable()

        if not self.git_cmd:
            QMessageBox.critical(
                self,
                "Git no encontrado",
                "No se pudo encontrar Git.\n\nInstálalo o verifica que esté en el PATH."
            )
            self._detect_git_on_start()
            return False

        try:
            result = subprocess.run(
                [self.git_cmd, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True
            )
            self._append_log(result.stdout.strip(), "success")
            self._detect_git_on_start()
            return True
        except Exception as e:
            QMessageBox.critical(
                self,
                "Error con Git",
                f"Se encontró Git pero no se pudo ejecutar.\n\n{e}"
            )
            return False

    def on_tab_changed(self, index):
        if index == 0:
            self.run_btn.setText("🚀 Subir proyecto")
        else:
            self.run_btn.setText("🔄 Actualizar cambios")

    def start_upload(self):
        if not self._check_git_installed():
            return

        current_tab = self.tab_widget.currentIndex()

        if current_tab == 0:
            self._start_upload_tab()
        else:
            self._start_update_tab()

    def _start_upload_tab(self):
        config = UploadConfig(
            folder=self.folder_input.text().strip(),
            repo_url=self.repo_input.text().strip(),
            branch=self.branch_input.text().strip() or "main",
            commit_message=self.commit_input.text().strip() or "first commit",
            create_readme=self.readme_check.isChecked(),
            create_gitignore=self.gitignore_check.isChecked(),
            create_license=self.license_check.isChecked(),
            license_name=self.license_combo.currentText(),
            init_if_needed=self.init_check.isChecked(),
            add_all=self.add_all_check.isChecked(),
            set_main_branch=self.main_branch_check.isChecked(),
            token=self.token_input.text().strip(),
            username=self.user_input.text().strip(),
        )

        if not config.folder:
            QMessageBox.warning(self, "Falta la carpeta", "Selecciona la carpeta del proyecto.")
            return

        if not Path(config.folder).exists():
            QMessageBox.warning(self, "Carpeta inválida", "La carpeta indicada no existe.")
            return

        if not config.repo_url:
            QMessageBox.warning(self, "Falta la URL", "Escribe la URL del repositorio GitHub.")
            return

        if not re.match(r"^https://github\.com/.+/.+\.git$", config.repo_url):
            reply = QMessageBox.question(
                self,
                "Confirmar URL",
                "La URL no parece el formato típico de GitHub terminado en .git.\n\n¿Quieres continuar igual?"
            )
            if reply != QMessageBox.Yes:
                return

        self.progress.setValue(0)
        self.status_label.setText("Iniciando subida...")
        self.log_output.clear()
        self.run_btn.setEnabled(False)
        self._append_log("=== INICIO DE SUBIDA DE PROYECTO ===", "info")

        self.worker = Worker(self.git_cmd)
        self.worker.config = config
        self.worker.mode = "upload"
        self.worker.log_signal.connect(self._append_log)
        self.worker.progress_signal.connect(self.progress.setValue)
        self.worker.status_signal.connect(self.status_label.setText)
        self.worker.done_signal.connect(self.on_done)
        self.worker.start()

    def _start_update_tab(self):
        config = UpdateConfig(
            folder=self.update_folder_input.text().strip(),
            branch=self.update_branch_input.text().strip() or "main",
            commit_message=self.update_commit_input.text().strip() or "update: cambios realizados",
            add_all=self.update_add_all_check.isChecked(),
            token=self.update_token_input.text().strip(),
            username=self.update_user_input.text().strip(),
            repo_url=self.update_repo_input.text().strip() or None,
        )

        if not config.folder:
            QMessageBox.warning(self, "Falta la carpeta", "Selecciona la carpeta del proyecto.")
            return

        if not Path(config.folder).exists():
            QMessageBox.warning(self, "Carpeta inválida", "La carpeta indicada no existe.")
            return

        self.progress.setValue(0)
        self.status_label.setText("Iniciando actualización...")
        self.log_output.clear()
        self.run_btn.setEnabled(False)
        self._append_log("=== INICIO DE ACTUALIZACIÓN ===", "info")

        self.worker = Worker(self.git_cmd)
        self.worker.update_config = config
        self.worker.mode = "update"
        self.worker.log_signal.connect(self._append_log)
        self.worker.progress_signal.connect(self.progress.setValue)
        self.worker.status_signal.connect(self.status_label.setText)
        self.worker.done_signal.connect(self.on_done)
        self.worker.start()

    def on_done(self, success: bool, message: str):
        self.run_btn.setEnabled(True)
        if success:
            self.status_label.setText("✅ Completado")
            self._append_log(message, "success")
            QMessageBox.information(self, "Éxito", message)
        else:
            self.status_label.setText("❌ Error")
            self._append_log(message, "error")
            QMessageBox.critical(self, "Error", message)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    window = GitHubUploader()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()