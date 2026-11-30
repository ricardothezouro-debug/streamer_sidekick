"""O modo nuvem na tela: o controle que roda a nuvem em segundo plano, o painel
das Configurações e a escolha entre modo local e modo nuvem (GLOSSARY.md).

O motor (``core/cloud``) é Python puro e bloqueia: login espera o navegador,
sincronizar faz várias chamadas de rede. Aqui tudo isso roda numa ``QThread``
e volta para a tela por ``Signal``.

Um cuidado que não aparece no motor: ao baixar preferências, a sincronização
mexe no ``ConfigStore`` do app (ADR 0004), e ele só pode ser mexido pela thread
da tela. ``ConfigDaTela`` faz cada chamada no config atravessar para lá.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from streamer_sidekick.core.cloud import (
    CONECTADA,
    DESATIVADA,
    INDISPONIVEL,
    PRECISA_ENTRAR,
    Conta,
    ErroDeLogin,
    Nuvem,
    agenda,
)
from streamer_sidekick.ui import tokens
from streamer_sidekick.ui.components import NeonPanel, NeonProgressBar, StatusChip

PRIVACIDADE = "https://github.com/ricardothezouro-debug/streamer_sidekick/blob/main/PRIVACIDADE.md"

#: Estados que só a tela conhece (os outros vêm do motor: CONECTADA etc.).
DESLIGADA = "desligada"        # modo local
ENTRANDO = "entrando"          # esperando a volta do navegador
SINCRONIZANDO = "sincronizando"


# =================================================================== ponte ==
class _Ponte(QObject):
    """Executa uma função na thread da tela e devolve o resultado para quem pediu."""

    pedido = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.pedido.connect(self._rodar, Qt.ConnectionType.BlockingQueuedConnection)

    @Slot(object)
    def _rodar(self, caixa: Any) -> None:
        funcao, args, kwargs, saida = caixa
        try:
            saida["valor"] = funcao(*args, **kwargs)
        except BaseException as erro:  # noqa: BLE001 -- devolvido para quem chamou
            saida["erro"] = erro

    def chamar(self, funcao: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if QThread.currentThread() is self.thread():
            return funcao(*args, **kwargs)  # já está na thread da tela
        saida: dict[str, Any] = {}
        self.pedido.emit((funcao, args, kwargs, saida))
        if "erro" in saida:
            raise saida["erro"]
        return saida.get("valor")


class ConfigDaTela:
    """O ``ConfigStore`` do app visto de outra thread: toda leitura e escrita
    acontece na thread da tela. Os eventos ``preferences.changed`` saem de lá,
    e quem os ouve pode mexer em widget sem medo."""

    def __init__(self, config: Any, ponte: _Ponte) -> None:
        self._config = config
        self._ponte = ponte

    def __getattr__(self, nome: str) -> Any:
        alvo = self._ponte.chamar(getattr, self._config, nome)
        if callable(alvo):
            return lambda *args, **kwargs: self._ponte.chamar(alvo, *args, **kwargs)
        return alvo


# ================================================================= tarefa ==
class _Tarefa(QThread):
    """Roda ``funcao`` fora da tela. O resultado sai junto com quem vai recebê-lo:
    o ``Signal`` liga num método do controle, e o Qt entrega na thread da tela.
    (Ligar o sinal direto numa ``lambda`` faria o Qt rodá-la nesta thread.)"""

    pronto = Signal(object)
    falhou = Signal(object)

    def __init__(self, funcao: Callable[[], Any], depois: Callable[[Any], None]) -> None:
        super().__init__()
        self._funcao = funcao
        self._depois = depois

    def run(self) -> None:
        try:
            self.pronto.emit((self._depois, self._funcao()))
        except BaseException as erro:  # noqa: BLE001 -- vira mensagem na tela
            self.falhou.emit(erro)


# ================================================================ controle ==
class ControleDaNuvem(QObject):
    """Tudo que a tela faz com a nuvem passa por aqui. Um pedido de cada vez."""

    #: (estado, conta ou None). Estado: DESLIGADA, ENTRANDO, SINCRONIZANDO ou um do motor.
    mudou = Signal(str, object)
    #: O relatório de uma sincronização que terminou (qualquer resultado).
    sincronizou = Signal(object)
    #: Uma mensagem curta para o painel ("O login foi cancelado.").
    aviso = Signal(str)
    #: (pasta, caminhos gravados) de um "Baixar tudo" que terminou.
    baixou_tudo = Signal(object, object)

    def __init__(self, config: Any, dados: Path, presets_abertos: Callable[[], Iterable[str]] = lambda: (),
                 nuvem: Optional[Any] = None, receber_codigo: Optional[Callable[..., str]] = None,
                 agora: Callable[[], datetime] = datetime.now) -> None:
        super().__init__()
        self.config = config
        self._ponte = _Ponte()
        self._nuvem = nuvem if nuvem is not None else Nuvem(Path(dados), config=ConfigDaTela(config, self._ponte))
        self._receber_codigo = receber_codigo
        self._presets_abertos = presets_abertos
        self._agora = agora
        self._ocupada = False
        self._vivas: list[_Tarefa] = []  # referência até a thread acabar
        self._login_cancelado = False
        self.estado = DESLIGADA if not self.ligada() else PRECISA_ENTRAR
        self.conta: Optional[Conta] = None

    # ------------------------------------------------------------ leitura
    def ligada(self) -> bool:
        return self.config.get(agenda.MODO, "") == agenda.NUVEM

    def escolheu(self) -> bool:
        return self.config.get(agenda.MODO, "") in (agenda.NUVEM, agenda.LOCAL)

    def automatica(self) -> bool:
        return bool(self.config.get(agenda.AUTOMATICA, True))

    def ocupada(self) -> bool:
        """Um pedido em andamento. Vira ``False`` quando o resultado chega à tela,
        não quando a thread acaba: assim o próximo pedido (sincronizar logo
        depois do login) não cai no vão entre um e outro."""
        return self._ocupada

    def ultima_ok(self) -> Optional[datetime]:
        return agenda.ler_data(self.config.get(agenda.ULTIMA_OK, ""))

    def faltam(self):
        return agenda.faltam(agenda.ler_data(self.config.get(agenda.ULTIMA_MANUAL, "")), self._agora())

    def fracao_da_espera(self) -> float:
        return agenda.fracao_passada(agenda.ler_data(self.config.get(agenda.ULTIMA_MANUAL, "")), self._agora())

    # ------------------------------------------------------------ escolhas
    def usar_nuvem(self, sim: bool) -> None:
        """Liga ou desliga a nuvem neste PC. Desligar não sai da conta: ligar de
        novo não pede login."""
        self.config.set(agenda.MODO, agenda.NUVEM if sim else agenda.LOCAL)
        if sim:
            self.verificar()
        else:
            self._mudar(DESLIGADA)

    def definir_automatica(self, sim: bool) -> None:
        self.config.set(agenda.AUTOMATICA, bool(sim))

    # ------------------------------------------------------------ ações
    def verificar(self) -> None:
        """Lê a conta (renova a sessão). Não sincroniza."""
        if not self.ligada():
            self._mudar(DESLIGADA)
            return
        self._rodar(self._nuvem.conta, self._ao_ver_conta)

    def entrar(self) -> None:
        if self.ocupada():
            return
        self._login_cancelado = False

        def receber(montar_url: Callable[[str], str]) -> str:
            if self._receber_codigo is not None:
                return self._receber_codigo(montar_url)
            from streamer_sidekick.core.cloud.login import receber_pelo_navegador

            return receber_pelo_navegador(montar_url, cancelar=lambda: self._login_cancelado)

        self._mudar(ENTRANDO)
        self._rodar(lambda: self._nuvem.entrar(receber), self._ao_entrar)

    def cancelar_login(self) -> None:
        self._login_cancelado = True

    def sair(self) -> None:
        if self.ocupada():
            return
        self._rodar(self._nuvem.sair, lambda _r: self._mudar(PRECISA_ENTRAR, None))

    def sincronizar(self, manual: bool = False) -> bool:
        """Pede uma sincronização. ``False`` se não deu para começar agora."""
        if not self.ligada() or self.ocupada():
            return False
        if manual and self.faltam().total_seconds() > 0:
            return False
        abertos = list(self._presets_abertos())
        self._mudar(SINCRONIZANDO, self.conta)
        self._rodar(lambda: self._nuvem.sincronizar(presets_abertos=abertos),
                    lambda relatorio: self._ao_sincronizar(relatorio, manual))
        return True

    def baixar_tudo(self, pasta_escolhida: Path) -> bool:
        """Salva tudo que está na nuvem numa pasta nova dentro de ``pasta_escolhida``.
        Nunca mistura com o que já está lá: cada vez é uma pasta com a data."""
        if not self.ligada() or self.ocupada():
            return False
        destino = pasta_nova(Path(pasta_escolhida), self._agora())
        self._mudar(SINCRONIZANDO, self.conta)
        self._rodar(lambda: self._nuvem.baixar_tudo(destino),
                    lambda resultado: self._ao_baixar_tudo(destino, resultado))
        return True

    def ao_fechar(self, limite: float = 8.0) -> None:
        """Sincroniza antes de o app sair, esperando no máximo ``limite`` segundos.

        Processa os eventos enquanto espera: a sincronização pode precisar da
        thread da tela para aplicar as preferências (``ConfigDaTela``). Se
        passar do limite, o app sai mesmo assim; a base não foi salva, então a
        próxima sincronização refaz o que faltou.
        """
        if not (self.ligada() and self.automatica()):
            return
        if not self.ocupada():
            self.sincronizar()
        prazo = time.monotonic() + limite
        while self.ocupada() and time.monotonic() < prazo:
            QApplication.processEvents()
            time.sleep(0.02)

    # ------------------------------------------------------------ retornos
    def _ao_ver_conta(self, conta: Conta) -> None:
        self._mudar(conta.estado, conta)

    def _ao_entrar(self, conta: Conta) -> None:
        self._mudar(conta.estado, conta)
        if conta.estado == CONECTADA:
            self.sincronizar()  # a primeira sincronização não pergunta nada

    def _ao_sincronizar(self, relatorio: Any, manual: bool) -> None:
        conta = relatorio.conta
        if conta.estado == CONECTADA:
            agora = self._agora().isoformat(timespec="seconds")
            self.config.set(agenda.ULTIMA_OK, agora)
            if manual:
                self.config.set(agenda.ULTIMA_MANUAL, agora)
        self._mudar(conta.estado, conta if conta.email or conta.estado != CONECTADA else self.conta)
        self.sincronizou.emit(relatorio)

    def _ao_baixar_tudo(self, destino: Path, resultado: Any) -> None:
        conta, gravados = resultado
        self._mudar(conta.estado, conta if conta.email else self.conta)
        if conta.estado != CONECTADA:
            self.aviso.emit("Não deu para baixar agora: a nuvem não respondeu. Nada foi gravado.")
            return
        self.baixou_tudo.emit(destino, gravados)

    def _ao_falhar(self, erro: BaseException) -> None:
        if isinstance(erro, ErroDeLogin):
            self.aviso.emit(_frase_do_login(str(erro)))
            self._mudar(PRECISA_ENTRAR, None)
        else:
            self.aviso.emit("Algo deu errado com a nuvem. Seus dados neste PC não mudaram.")
            self._mudar(INDISPONIVEL, self.conta)

    # ------------------------------------------------------------ interno
    def _rodar(self, funcao: Callable[[], Any], depois: Callable[[Any], None]) -> None:
        # Destruir uma QThread viva derruba o app: as antigas ficam na lista
        # até terminarem de fato.
        self._vivas = [tarefa for tarefa in self._vivas if tarefa.isRunning()]
        tarefa = _Tarefa(funcao, depois)
        tarefa.pronto.connect(self._entregar)
        tarefa.falhou.connect(self._entregar_falha)
        self._vivas.append(tarefa)
        self._ocupada = True
        tarefa.start()

    @Slot(object)
    def _entregar(self, pacote: Any) -> None:
        depois, resultado = pacote
        self._ocupada = False
        depois(resultado)

    @Slot(object)
    def _entregar_falha(self, erro: Any) -> None:
        self._ocupada = False
        self._ao_falhar(erro)

    def _mudar(self, estado: str, conta: Optional[Conta] = None) -> None:
        if not self.ligada() and estado not in (ENTRANDO,):
            estado = DESLIGADA
        self.estado = estado
        if conta is not None or estado in (PRECISA_ENTRAR, DESLIGADA):
            self.conta = conta
        self.mudou.emit(estado, self.conta)


def _frase_do_login(motivo: str) -> str:
    if "cancelado" in motivo:
        return "O login foi cancelado."
    if "a tempo" in motivo:
        return "O login não voltou do navegador a tempo. Tente de novo."
    if "portas" in motivo:
        return "Outro programa está usando as portas do login. Feche-o e tente de novo."
    if "indisponível" in motivo:
        return "A nuvem não respondeu. Confira a internet e tente de novo."
    return "O login não terminou. Tente de novo."


# ============================================================== textos ==
def rotulo(estado: str, conta: Optional[Conta]) -> tuple[str, str]:
    """(texto, estado do StatusChip) para o painel e o rodapé."""
    return {
        DESLIGADA: ("Modo local", "neutral"),
        ENTRANDO: ("Esperando o navegador…", "info"),
        SINCRONIZANDO: ("Sincronizando…", "info"),
        CONECTADA: ("Conectada", "ok"),
        PRECISA_ENTRAR: ("Desconectada", "warn"),
        DESATIVADA: ("Conta desativada", "error"),
        INDISPONIVEL: ("Nuvem indisponível", "warn"),
    }.get(estado, ("Nuvem", "neutral"))


def rodape(controle: ControleDaNuvem) -> tuple[str, str]:
    """Texto curto da barra lateral e o papel de cor dele (token)."""
    estado = controle.estado
    if estado == DESLIGADA:
        return "", "ink-faint"
    if estado == SINCRONIZANDO:
        return "NUVEM: SINCRONIZANDO…", "primary"
    if estado == CONECTADA:
        return f"NUVEM: {agenda.quando(controle.ultima_ok(), datetime.now()).upper()}", "success"
    if estado == ENTRANDO:
        return "NUVEM: ENTRANDO…", "primary"
    if estado == DESATIVADA:
        return "NUVEM: CONTA DESATIVADA", "danger"
    if estado == INDISPONIVEL:
        return "NUVEM: INDISPONÍVEL", "warning"
    return "NUVEM: DESCONECTADA", "warning"


# ================================================================= painel ==
class PainelDaNuvem(NeonPanel):
    """A seção "Conta e nuvem" das Configurações. Age na hora: não depende do
    botão "Salvar configurações"."""

    def __init__(self, controle: ControleDaNuvem, abrir_backup: Callable[[], None],
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.controle = controle
        self._abrir_backup = abrir_backup

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        topo = QHBoxLayout()
        titulo = QLabel("Conta e nuvem")
        titulo.setObjectName("SectionTitle")
        self.chip = StatusChip("Modo local", "neutral")
        topo.addWidget(titulo)
        topo.addStretch(1)
        topo.addWidget(self.chip)
        layout.addLayout(topo)

        explicacao = QLabel(
            "Com a nuvem, marcações, presets do Contador, progresso das platinas e "
            "preferências ficam iguais em todos os seus PCs. Chaves e senhas de "
            "plugins nunca saem deste computador."
        )
        explicacao.setObjectName("Muted")
        explicacao.setWordWrap(True)
        layout.addWidget(explicacao)

        self.usar = QCheckBox("Usar a nuvem neste PC")
        self.usar.setChecked(controle.ligada())
        self.usar.toggled.connect(self._ao_usar)
        self.auto = QCheckBox("Sincronizar ao abrir e ao fechar o app")
        self.auto.setChecked(controle.automatica())
        self.auto.toggled.connect(controle.definir_automatica)
        layout.addWidget(self.usar)
        layout.addWidget(self.auto)

        self.email = QLabel("")
        self.email.setObjectName("Muted")
        self.email.setWordWrap(True)
        layout.addWidget(self.email)

        conta = QHBoxLayout()
        self.botao_entrar = QPushButton("Entrar com Google")
        self.botao_entrar.setObjectName("PrimaryButton")
        self.botao_entrar.clicked.connect(controle.entrar)
        self.botao_cancelar = QPushButton("Cancelar")
        self.botao_cancelar.clicked.connect(controle.cancelar_login)
        self.botao_sair = QPushButton("Sair da conta")
        self.botao_sair.clicked.connect(self._confirmar_sair)
        conta.addWidget(self.botao_entrar)
        conta.addWidget(self.botao_cancelar)
        conta.addWidget(self.botao_sair)
        conta.addStretch(1)
        layout.addLayout(conta)

        # Sincronizar agora, com a espera de 3 horas em relógio e blocos.
        self.caixa_sync = QWidget()
        sync = QVBoxLayout(self.caixa_sync)
        sync.setContentsMargins(0, 4, 0, 0)
        sync.setSpacing(8)
        linha = QHBoxLayout()
        linha.setSpacing(14)
        self.botao_sync = QPushButton("Sincronizar agora")
        self.botao_sync.clicked.connect(lambda: controle.sincronizar(manual=True))
        self.relogio = QLabel("")
        self.relogio.setFont(tokens.font("numeric-md"))
        self.relogio.setStyleSheet(f"color: {tokens.hex_('primary')};")
        self.relogio.setToolTip("Tempo até o botão voltar a funcionar")
        linha.addWidget(self.botao_sync)
        linha.addWidget(self.relogio)
        linha.addStretch(1)
        sync.addLayout(linha)
        self.espera = NeonProgressBar()
        self.espera.setShowPercent(False)  # é uma espera, não trabalho feito
        sync.addWidget(self.espera)
        self.legenda = QLabel("")
        self.legenda.setObjectName("Muted")
        self.legenda.setWordWrap(True)
        sync.addWidget(self.legenda)
        layout.addWidget(self.caixa_sync)

        self.recado = QLabel("")
        self.recado.setObjectName("Muted")
        self.recado.setWordWrap(True)
        layout.addWidget(self.recado)

        rodape_ = QHBoxLayout()
        self.botao_baixar = QPushButton("Baixar tudo para uma pasta")
        self.botao_baixar.setToolTip(
            "Salva uma cópia do que está na nuvem em arquivos simples (.txt, .json, .png). "
            "Não muda nada no app."
        )
        self.botao_baixar.clicked.connect(self._escolher_pasta_e_baixar)
        rodape_.addWidget(self.botao_baixar)
        backup = QPushButton("Abrir backup da nuvem")
        backup.setToolTip("O que a sincronização substituiu neste PC fica guardado por 30 dias.")
        backup.clicked.connect(self._abrir_backup)
        privacidade = QPushButton("Política de privacidade")
        privacidade.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PRIVACIDADE)))
        rodape_.addWidget(backup)
        rodape_.addWidget(privacidade)
        rodape_.addStretch(1)
        layout.addLayout(rodape_)

        self._relogio = QTimer(self)
        self._relogio.setInterval(1000)
        self._relogio.timeout.connect(self._atualizar_espera)
        self._relogio.start()

        controle.mudou.connect(self._ao_mudar)
        controle.aviso.connect(self.recado.setText)
        controle.sincronizou.connect(self._ao_sincronizar)
        controle.baixou_tudo.connect(self._ao_baixar_tudo)
        self._ao_mudar(controle.estado, controle.conta)

    # ------------------------------------------------------------ reações
    def _ao_usar(self, sim: bool) -> None:
        self.recado.setText("")
        self.controle.usar_nuvem(sim)

    def _confirmar_sair(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        resposta = QMessageBox.question(
            self,
            "Sair da conta",
            "Sair da conta neste PC? Seus dados aqui continuam como estão. "
            "Para sincronizar de novo, é só entrar outra vez.",
        )
        if resposta == QMessageBox.StandardButton.Yes:
            self.controle.sair()

    def _ao_mudar(self, estado: str, conta: Optional[Conta]) -> None:
        texto, cor = rotulo(estado, conta)
        self.chip.set_text(texto, cor)
        ligada = self.controle.ligada()
        if self.usar.isChecked() != ligada:
            self.usar.blockSignals(True)
            self.usar.setChecked(ligada)
            self.usar.blockSignals(False)
        self.auto.setEnabled(ligada)

        conectada = estado in (CONECTADA, SINCRONIZANDO) and conta is not None and bool(conta.email)
        self.email.setVisible(ligada)
        if estado == DESATIVADA:
            self.email.setText("Esta conta foi desativada. O app segue no modo local, com tudo que está neste PC.")
        elif conectada:
            self.email.setText(f"Conectado como {conta.email}.")
        elif estado == INDISPONIVEL:
            self.email.setText("A nuvem não respondeu. O app segue funcionando com os dados deste PC.")
        elif estado == ENTRANDO:
            self.email.setText("Termine o login na página do Google que abriu no navegador.")
        else:
            self.email.setText("Entre com sua conta Google para sincronizar.")

        self.botao_entrar.setVisible(ligada and estado in (PRECISA_ENTRAR, DESATIVADA))
        self.botao_cancelar.setVisible(estado == ENTRANDO)
        self.botao_sair.setVisible(ligada and conectada)
        self.botao_sair.setEnabled(estado != SINCRONIZANDO)
        self.caixa_sync.setVisible(ligada and estado in (CONECTADA, SINCRONIZANDO, INDISPONIVEL))
        self.botao_baixar.setVisible(ligada and estado in (CONECTADA, SINCRONIZANDO))
        self.botao_baixar.setEnabled(estado == CONECTADA)
        self._atualizar_espera()

    def _escolher_pasta_e_baixar(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        pasta = QFileDialog.getExistingDirectory(self, "Onde salvar a cópia da nuvem", str(Path.home()))
        if pasta:
            self.recado.setText("Baixando…")
            self.controle.baixar_tudo(Path(pasta))

    def _ao_baixar_tudo(self, destino: Path, gravados: list) -> None:
        if not gravados:
            self.recado.setText("A nuvem está vazia: não havia nada para baixar.")
            return
        self.recado.setText(f"Salvei {len(gravados)} arquivo(s) em {destino}.")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(destino)))

    def _ao_sincronizar(self, relatorio: Any) -> None:
        if relatorio.conta.estado != CONECTADA:
            return
        mudou = sum(len(lista) for lista in (relatorio.subiu, relatorio.baixou, relatorio.juntou,
                                               relatorio.excluiu))
        self.recado.setText("Tudo igual nos dois lados." if mudou == 0 else
                            f"Sincronizado: {mudou} arquivo(s) atualizado(s).")

    def _atualizar_espera(self) -> None:
        if not self.caixa_sync.isVisible():
            return
        restante = self.controle.faltam()
        sincronizando = self.controle.estado == SINCRONIZANDO
        livre = restante.total_seconds() <= 0
        self.botao_sync.setEnabled(livre and not sincronizando and self.controle.estado == CONECTADA)
        self.espera.setIndeterminate(sincronizando)
        if not sincronizando:
            self.espera.setValue(int(round(self.controle.fracao_da_espera() * 100)))
        self.relogio.setVisible(not livre)
        self.relogio.setText(agenda.relogio(restante))
        if sincronizando:
            self.legenda.setText("Sincronizando…")
        elif livre:
            ultima = agenda.quando(self.controle.ultima_ok(), datetime.now())
            self.legenda.setText(f"Última sincronização: {ultima}.")
        else:
            volta = datetime.now() + restante
            self.legenda.setText(
                f"O botão volta às {volta:%H:%M}. Ao abrir e ao fechar o app, a sincronização "
                "segue automática."
            )


# ================================================================ escolha ==
class EscolhaDoModo(QDialog):
    """Aparece uma vez: na primeira abertura, ou para quem já usava o app."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.escolha = agenda.LOCAL
        self.setWindowTitle("Modo local ou modo nuvem")
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 22)
        layout.setSpacing(16)

        titulo = QLabel("Onde ficam os seus dados?")
        titulo.setObjectName("PageTitle")
        titulo.setWordWrap(True)
        layout.addWidget(titulo)

        sub = QLabel("Dá para mudar depois, em Configurações.")
        sub.setObjectName("Muted")
        layout.addWidget(sub)

        opcoes = QHBoxLayout()
        opcoes.setSpacing(14)
        opcoes.addWidget(self._opcao(
            "Modo local",
            "Tudo fica só neste computador. Nada sai daqui.",
            "Usar o modo local", agenda.LOCAL, principal=False,
        ), 1)
        opcoes.addWidget(self._opcao(
            "Modo nuvem",
            "Entre com o Google e tenha marcações, presets, platinas e preferências "
            "iguais em todos os seus PCs.",
            "Entrar com Google", agenda.NUVEM, principal=True,
        ), 1)
        layout.addLayout(opcoes)

        link = QPushButton("O que sobe para a nuvem")
        link.setFlat(True)
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PRIVACIDADE)))
        layout.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)

    def _opcao(self, nome: str, texto: str, botao: str, valor: str, principal: bool) -> QWidget:
        painel = NeonPanel()
        caixa = QVBoxLayout(painel)
        caixa.setContentsMargins(18, 16, 18, 16)
        caixa.setSpacing(10)
        titulo = QLabel(nome)
        titulo.setObjectName("SectionTitle")
        corpo = QLabel(texto)
        corpo.setObjectName("Muted")
        corpo.setWordWrap(True)
        # Texto quebrado em linhas precisa pedir a altura que ocupa; sem isso o
        # cartão encolhe e corta a última linha.
        corpo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.MinimumExpanding)
        corpo.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        acao = QPushButton(botao)
        if principal:
            acao.setObjectName("PrimaryButton")
        acao.clicked.connect(lambda: self._escolher(valor))
        caixa.addWidget(titulo)
        caixa.addWidget(corpo, 1)
        caixa.addWidget(acao)
        return painel

    def _escolher(self, valor: str) -> None:
        self.escolha = valor
        self.accept()


def pasta_nova(dentro_de: Path, quando: datetime) -> Path:
    """``Streamer Sidekick (nuvem) 2026-11-30``; se já existir, ganha " (2)"."""
    base = f"Streamer Sidekick (nuvem) {quando:%Y-%m-%d}"
    destino = dentro_de / base
    numero = 2
    while destino.exists():
        destino = dentro_de / f"{base} ({numero})"
        numero += 1
    return destino


def pasta_do_backup(dados: Path) -> Path:
    return Path(dados) / "cloud" / "backup"


__all__ = ["ControleDaNuvem", "ConfigDaTela", "PainelDaNuvem", "EscolhaDoModo", "rodape", "rotulo",
           "pasta_do_backup", "DESLIGADA", "ENTRANDO", "SINCRONIZANDO"]
