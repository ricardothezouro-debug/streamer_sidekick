"""Aba 'Platinas': marketplace curado de guias de platina (por jogo).

Mesma engine de plugins, categoria ``platina``. A página tem busca, instala/abre/
remove guias e navega internamente para o guia aberto (sem poluir o menu do hub).
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from streamer_sidekick.ui import tokens
from streamer_sidekick.core.plugins import (
    CATEGORY_PLATINA,
    CatalogEntry,
    InstalledPlugin,
    PluginManager,
)
from streamer_sidekick.ui.components import NeonPanel, neon_qicon
from streamer_sidekick.ui.plugin_marketplace import (
    ACTION_LABELS,
    _CatalogWorker,
    _InstallWorker,
    _UninstallWorker,
    button_width_for,
    friendly_install_error,
)


class _PlatinaRow(NeonPanel):
    """Linha de um guia no marketplace de platinas."""

    install_requested = Signal(object)  # CatalogEntry
    open_requested = Signal(object)  # CatalogEntry
    remove_requested = Signal(str)  # id

    def __init__(self, entry: CatalogEntry, manager: PluginManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self.manager = manager

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)

        # Guias de platina não usam ícone — é o nome do jogo que importa.
        text_box = QVBoxLayout()
        text_box.setSpacing(4)
        self.name_label = QLabel(entry.name)
        self.name_label.setObjectName("CardTitle")
        self.name_label.setWordWrap(True)  # nome longo quebra a linha em vez de empurrar os botões
        self.desc_label = QLabel(entry.description)
        self.desc_label.setObjectName("Muted")
        self.desc_label.setWordWrap(True)
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        text_box.addWidget(self.name_label)
        text_box.addWidget(self.desc_label)
        text_box.addWidget(self.status_label)

        self.action_button = QPushButton("")
        self.action_button.setMinimumWidth(button_width_for(ACTION_LABELS))
        self.action_button.clicked.connect(self._on_action)

        self.remove_button = QPushButton("Remover")
        self.remove_button.setObjectName("DangerButton")
        self.remove_button.setMinimumWidth(button_width_for(("Remover", "Removendo…")))
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.entry.id))
        self.remove_button.setVisible(False)

        layout.addLayout(text_box, 1)
        layout.addWidget(self.action_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.remove_button, 0, Qt.AlignmentFlag.AlignTop)
        self.refresh_state()

    def _on_action(self) -> None:
        installed = self.manager.get(self.entry.id)
        if installed is None:
            self.install_requested.emit(self.entry)
        elif self.manager.has_update(self.entry):
            self.install_requested.emit(self.entry)  # atualizar = reinstalar
        else:
            self.open_requested.emit(self.entry)

    def refresh_state(self) -> None:
        installed = self.manager.get(self.entry.id)
        incompatibility = self.manager.incompatibility_reason(self.entry)
        self.remove_button.setVisible(installed is not None)
        self.remove_button.setEnabled(installed is not None)
        self.remove_button.setText("Remover")
        self.status_label.setStyleSheet("")
        self.status_label.setToolTip("")
        if installed is None and incompatibility:
            self.action_button.setText("Incompatível")
            self.action_button.setEnabled(False)
            self.status_label.setStyleSheet(f"color: {tokens.hex_('danger')};")
            self.status_label.setText(incompatibility)
        elif installed is None:
            self.action_button.setText("Instalar")
            self.action_button.setEnabled(True)
            self.status_label.setText("")
        elif self.manager.has_update(self.entry):
            self.action_button.setText("Atualizar")
            self.action_button.setEnabled(True)
            self.status_label.setStyleSheet(f"color: {tokens.hex_('success')};")
            self.status_label.setText(f"v{installed.version} → v{self.entry.version}")
        else:
            self.action_button.setText("Abrir")
            self.action_button.setEnabled(True)
            self.status_label.setText(f"Instalado (v{installed.version})")

    def set_busy(self, message: str) -> None:
        self.action_button.setEnabled(False)
        updating = self.manager.get(self.entry.id) is not None
        self.action_button.setText("Atualizando…" if updating else "Instalando…")
        self.remove_button.setEnabled(False)
        self.status_label.setStyleSheet("")
        self.status_label.setText(message)

    def set_removing(self) -> None:
        self.action_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.remove_button.setText("Removendo…")


class PlatinasPage(QWidget):
    """Página autocontida: navega entre a lista (browse) e o guia aberto."""

    def __init__(self, manager: PluginManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self._rows: list[_PlatinaRow] = []
        self._install_worker: Optional[_InstallWorker] = None
        self._active_row: Optional[_PlatinaRow] = None
        self._current_guide: Optional[InstalledPlugin] = None
        self._windows: list[QWidget] = []  # janelas de guia abertas (mantém referência)
        self._uninstall_worker: Optional[_UninstallWorker] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.browse_index = self.stack.addWidget(self._build_browse())
        self.guide_index = self.stack.addWidget(self._build_guide_host())
        self.stack.setCurrentIndex(self.browse_index)

        self._load_catalog()

    # ---- browse --------------------------------------------------------

    def _build_browse(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 22, 0)
        layout.setSpacing(14)

        title = QLabel("Guias de Platina")
        title.setObjectName("PageTitle")
        intro = QLabel("Marketplace curado de guias por jogo. Pesquise, instale e acompanhe seus troféus.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(intro)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Pesquisar jogo…")
        self.search.setAccessibleName("Pesquisar guias")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        layout.addWidget(self.search)

        self.status_label = QLabel("Carregando catálogo…")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        self.retry_button = QPushButton("Tentar de novo")
        self.retry_button.setObjectName("GhostButton")
        self.retry_button.clicked.connect(self._load_catalog)
        self.retry_button.setVisible(False)
        status_row = QHBoxLayout()
        status_row.addWidget(self.status_label, 1)
        status_row.addWidget(self.retry_button, 0)
        layout.addLayout(status_row)

        self.rows_container = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(12)
        self.rows_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.rows_container)
        layout.addWidget(scroll, 1)
        return page

    def _build_guide_host(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 22, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        back = QPushButton("Voltar aos guias")
        back.setObjectName("GhostButton")
        back.setIcon(neon_qicon("back", 16, "primary"))
        back.clicked.connect(self._show_browse)
        header.addWidget(back, 0)
        header.addStretch(1)
        self.popout_button = QPushButton("Abrir em janela")
        self.popout_button.setIcon(neon_qicon("popout", 16, "ink"))
        self.popout_button.setToolTip(
            "Abre este guia numa janela separada, que você pode manter aberta "
            "ao lado do jogo ou de outra parte do app."
        )
        self.popout_button.clicked.connect(self._open_in_window)
        header.addWidget(self.popout_button, 0)
        layout.addLayout(header)

        self.guide_host = QWidget()
        self.guide_host_layout = QVBoxLayout(self.guide_host)
        self.guide_host_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.guide_host, 1)
        return page

    def _load_catalog(self) -> None:
        self.status_label.setText("Carregando catálogo…")
        if hasattr(self, "retry_button"):
            self.retry_button.setVisible(False)
        self._catalog_worker = _CatalogWorker(self.manager, CATEGORY_PLATINA)
        self._catalog_worker.loaded.connect(self._on_catalog_loaded)
        self._catalog_worker.start()

    def _on_catalog_loaded(self, entries: list) -> None:
        for row in self._rows:
            row.setParent(None)
            row.deleteLater()
        self._rows.clear()
        if not entries:
            self.status_label.setText("Não consegui carregar o catálogo. Verifique a internet e tente de novo.")
            self.retry_button.setVisible(True)
            return
        self._catalog_total = len(entries)
        for entry in entries:
            row = _PlatinaRow(entry, self.manager)
            row.install_requested.connect(self._on_install_requested)
            row.open_requested.connect(lambda e: self._open_guide_by_id(e.id))
            row.remove_requested.connect(self._on_remove_requested)
            self._rows.append(row)
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.search.text().strip().lower()
        visible = 0
        for row in self._rows:
            text = f"{row.entry.name} {row.entry.description}".lower()
            shown = query in text
            row.setVisible(shown)
            visible += int(shown)
        if not self._rows:
            return
        if query and not visible:
            self.status_label.setText(f"Nenhum guia encontrado para “{self.search.text().strip()}”. Limpe a busca.")
        elif query:
            self.status_label.setText("1 guia encontrado." if visible == 1 else f"{visible} guias encontrados.")
        else:
            total = len(self._rows)
            self.status_label.setText("1 guia no catálogo." if total == 1 else f"{total} guias no catálogo.")

    # ---- instalar / abrir / remover ------------------------------------

    def _on_install_requested(self, entry: CatalogEntry) -> None:
        if self._install_worker is not None and self._install_worker.isRunning():
            return
        row = next((r for r in self._rows if r.entry.id == entry.id), None)
        if row is None:
            return
        self._active_row = row
        row.set_busy("Baixando…")
        worker = _InstallWorker(self.manager, entry)
        worker.progress.connect(row.set_busy)
        worker.finished_ok.connect(self._on_install_finished)
        worker.failed.connect(self._on_install_failed)
        self._install_worker = worker
        worker.start()

    def _on_install_finished(self, plugin: object) -> None:
        for row in self._rows:
            row.refresh_state()
        self._active_row = None
        if isinstance(plugin, InstalledPlugin):
            self._open_guide(plugin)

    def _on_install_failed(self, message: str) -> None:
        if self._active_row is not None:
            self._active_row.refresh_state()
            self._active_row.status_label.setStyleSheet(f"color: {tokens.hex_('danger')};")
            self._active_row.status_label.setText(friendly_install_error(message))
            self._active_row.status_label.setToolTip(f"Detalhe: {message}")
        self._active_row = None

    def _on_remove_requested(self, plugin_id: str) -> None:
        plugin = self.manager.get(plugin_id)
        name = plugin.name if plugin else plugin_id
        answer = QMessageBox.question(
            self, "Remover guia",
            f"Remover {name}? Os arquivos do guia serão apagados "
            "(seu progresso, guardado à parte, é preservado).",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        row = next((r for r in self._rows if r.entry.id == plugin_id), None)
        if row is not None:
            row.set_removing()
        worker = _UninstallWorker(self.manager, plugin_id)
        worker.done.connect(self._on_uninstalled)
        self._uninstall_worker = worker
        worker.start()

    def _on_uninstalled(self, plugin_id: str, ok: bool) -> None:
        for row in self._rows:
            row.refresh_state()
        if not ok:
            row = next((r for r in self._rows if r.entry.id == plugin_id), None)
            if row is not None:
                row.status_label.setStyleSheet(f"color: {tokens.hex_('danger')};")
                row.status_label.setText("Não foi possível remover. Feche a janela do guia e tente de novo.")

    def _open_guide_by_id(self, plugin_id: str) -> None:
        plugin = self.manager.get(plugin_id)
        if plugin is not None:
            self._open_guide(plugin)

    def _open_guide(self, plugin: InstalledPlugin) -> None:
        self._current_guide = plugin
        while self.guide_host_layout.count():
            item = self.guide_host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)  # sai da tela já; deleteLater só age no laço de eventos
                widget.deleteLater()
        self.guide_host_layout.addWidget(self._build_guide_widget(plugin))
        self.stack.setCurrentIndex(self.guide_index)

    def _open_in_window(self) -> None:
        """Abre o guia atual numa janela separada e devolve a área principal à lista.

        Assim existe só uma instância viva do guia (a da janela), sem duas cópias
        disputando o mesmo arquivo de progresso — e o hub fica livre para navegar.
        """
        plugin = self._current_guide
        if plugin is None:
            return
        window = QWidget()  # top-level (sem parent) → janela independente
        window.setObjectName("GuideWindow")
        window.setProperty("guide_id", plugin.id)
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        window.setWindowTitle(f"{plugin.name} — Streamer Sidekick")
        icon = QGuiApplication.windowIcon()
        if not icon.isNull():
            window.setWindowIcon(icon)
        layout = QVBoxLayout(window)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addWidget(self._build_guide_widget(plugin))
        # 960x820 de preferência, mas nunca maior que a tela (1366x768 cortaria o rodapé).
        window.setMinimumSize(720, 560)
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        window.resize(min(960, screen.width() - 40), min(820, screen.height() - 60))
        window.destroyed.connect(lambda: self._forget_window(window))
        self._windows.append(window)
        window.show()
        window.raise_()
        window.activateWindow()
        self._show_browse()

    def recarregar_guias_abertos(self) -> None:
        """Reconstrói os guias abertos, aqui e em janelas, a partir do disco.

        Chamado depois que a sincronização da nuvem baixou progresso. O guia lê
        o progress.json quando abre e regrava o arquivo inteiro a cada clique:
        sem reconstruir, o próximo clique apagaria o que veio do outro PC, e a
        sincronização seguinte entenderia que a pessoa desmarcou.
        """
        if self._current_guide is not None and self.stack.currentIndex() == self.guide_index:
            self._open_guide(self._current_guide)
        for window in list(self._windows):
            plugin = self.manager.get(str(window.property("guide_id") or ""))
            layout = window.layout()
            if plugin is None or layout is None:
                continue
            while layout.count():
                item = layout.takeAt(0)
                antigo = item.widget()
                if antigo is not None:
                    encerrar = getattr(antigo, "encerrar", None)
                    if callable(encerrar):
                        try:
                            encerrar()
                        except Exception:  # noqa: BLE001 -- um guia não derruba o hub
                            pass
                    antigo.setParent(None)
                    antigo.deleteLater()
            layout.addWidget(self._build_guide_widget(plugin))

    def _forget_window(self, window: QWidget) -> None:
        try:
            self._windows.remove(window)
        except ValueError:
            pass

    def _build_guide_widget(self, plugin: InstalledPlugin) -> QWidget:
        if not plugin.loaded or plugin.build_page is None:
            return self._error_widget(plugin, plugin.error or "guia não carregado")
        try:
            return plugin.build_page()
        except Exception as exc:  # guia de terceiro: nao pode derrubar o hub
            return self._error_widget(plugin, str(exc))

    def _error_widget(self, plugin: InstalledPlugin, message: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        title = QLabel(plugin.name)
        title.setObjectName("SectionTitle")
        title.setWordWrap(True)
        detail = QLabel(
            f"Não foi possível abrir este guia:\n{message}\n\n"
            "Remova e instale o guia de novo pela lista de Guias de Platina."
        )
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(detail)
        layout.addStretch(1)
        return box

    def _show_browse(self) -> None:
        self.stack.setCurrentIndex(self.browse_index)

    def refresh(self) -> None:
        """Chamado ao entrar na aba: recarrega o catálogo se ainda vazio."""
        self._show_browse()
        if not self._rows:
            self._load_catalog()
