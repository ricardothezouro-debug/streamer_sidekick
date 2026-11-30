"""O controle da nuvem na tela (ui/cloud.py), com uma nuvem falsa: sem rede."""
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from streamer_sidekick.core.cloud import CONECTADA, INDISPONIVEL, PRECISA_ENTRAR, Conta, ErroDeLogin, agenda
from streamer_sidekick.core.config import ConfigStore
from streamer_sidekick.ui import cloud


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def esperar(controle, limite=5.0):
    prazo = time.monotonic() + limite
    while controle.ocupada() and time.monotonic() < prazo:
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    assert not controle.ocupada(), "a tarefa da nuvem não terminou"


def relatorio(estado=CONECTADA, **listas):
    vazio = {nome: [] for nome in ("subiu", "baixou", "juntou", "excluiu", "adiados")}
    return SimpleNamespace(conta=Conta(estado, email="gamox@exemplo.com"), simulado=False, **{**vazio, **listas})


class NuvemFalsa:
    def __init__(self, estado=CONECTADA):
        self.estado = estado
        self.sincronizacoes = []
        self.saiu = False

    def conta(self):
        return Conta(self.estado, email="gamox@exemplo.com" if self.estado == CONECTADA else "")

    def entrar(self, receber):
        receber(lambda retorno: "https://login")
        self.estado = CONECTADA
        return self.conta()

    def sincronizar(self, presets_abertos=()):
        self.sincronizacoes.append(list(presets_abertos))
        return relatorio(self.estado)

    def sair(self):
        self.saiu = True
        self.estado = PRECISA_ENTRAR


@pytest.fixture
def config(tmp_path):
    return ConfigStore(path=tmp_path / "config.json")


def controle_com(config, nuvem, **opcoes):
    return cloud.ControleDaNuvem(config, config.path.parent, nuvem=nuvem, **opcoes)


def test_modo_local_nao_faz_nada(app, config):
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem)
    config.set(agenda.MODO, agenda.LOCAL)
    assert controle.sincronizar() is False
    assert nuvem.sincronizacoes == []


def test_entrar_sincroniza_logo_em_seguida(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa(PRECISA_ENTRAR)
    controle = controle_com(config, nuvem, receber_codigo=lambda montar: "codigo")
    controle.entrar()
    esperar(controle)
    esperar(controle)  # a sincronização que vem depois do login
    assert len(nuvem.sincronizacoes) == 1
    assert controle.estado == CONECTADA
    assert controle.conta.email == "gamox@exemplo.com"


def test_login_cancelado_volta_para_desconectada_com_aviso(app, config):
    config.set(agenda.MODO, agenda.NUVEM)

    class Cancela(NuvemFalsa):
        def entrar(self, receber):
            raise ErroDeLogin("o login foi cancelado")

    controle = controle_com(config, Cancela(PRECISA_ENTRAR))
    avisos = []
    controle.aviso.connect(avisos.append)
    controle.entrar()
    esperar(controle)
    assert controle.estado == PRECISA_ENTRAR
    assert avisos == ["O login foi cancelado."]


def test_espera_de_tres_horas_so_depois_do_botao_dar_certo(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    agora = datetime(2026, 11, 30, 14, 0, 0)
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem, agora=lambda: agora)

    # Automática (ao abrir): não mexe na espera.
    assert controle.sincronizar() is True
    esperar(controle)
    assert controle.faltam() == timedelta(0)

    # Pelo botão e deu certo: 3 horas.
    assert controle.sincronizar(manual=True) is True
    esperar(controle)
    assert controle.faltam() == timedelta(hours=3)
    assert controle.sincronizar(manual=True) is False, "o botão tinha de estar esperando"
    assert len(nuvem.sincronizacoes) == 2


def test_botao_que_falhou_nao_prende_o_botao(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa(INDISPONIVEL)
    controle = controle_com(config, nuvem)
    assert controle.sincronizar(manual=True) is True
    esperar(controle)
    assert controle.estado == INDISPONIVEL
    assert controle.faltam() == timedelta(0)
    assert config.get(agenda.ULTIMA_OK, "") == ""


def test_presets_com_overlay_aberto_vao_para_o_motor(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem, presets_abertos=lambda: ["morte"])
    controle.sincronizar()
    esperar(controle)
    assert nuvem.sincronizacoes == [["morte"]]


def test_sair_desconecta(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem)
    controle.sair()
    esperar(controle)
    assert nuvem.saiu and controle.estado == PRECISA_ENTRAR


def test_desligar_nao_sai_da_conta(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem)
    controle.usar_nuvem(False)
    assert controle.estado == cloud.DESLIGADA
    assert not nuvem.saiu, "desligar a nuvem não pode apagar a sessão"


def test_config_de_outra_thread_e_mexido_na_thread_da_tela(app, config):
    """A sincronização aplica preferências no config a partir da thread dela;
    a ponte tem de levar cada chamada para a thread da tela."""
    ponte = cloud._Ponte()
    proxy = cloud.ConfigDaTela(config, ponte)
    threads = []
    original = config.set

    def set_espiao(chave, valor):
        threads.append(QThread.currentThread())
        original(chave, valor)

    config.set = set_espiao
    resultado = {}

    def trabalho():
        proxy.set("hub.wallpaper", "liso")
        resultado["lido"] = proxy.get("hub.wallpaper")

    t = threading.Thread(target=trabalho)
    t.start()
    while t.is_alive():
        QApplication.processEvents()
        time.sleep(0.01)
    assert resultado["lido"] == "liso"
    assert threads == [ponte.thread()], "o set rodou fora da thread da tela"


def test_ao_fechar_sincroniza_e_espera(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    nuvem = NuvemFalsa()
    controle = controle_com(config, nuvem)
    controle.ao_fechar(limite=5.0)
    assert len(nuvem.sincronizacoes) == 1
    assert not controle.ocupada()


def test_ao_fechar_respeita_sincronizacao_automatica_desligada(app, config):
    config.set(agenda.MODO, agenda.NUVEM)
    config.set(agenda.AUTOMATICA, False)
    nuvem = NuvemFalsa()
    controle_com(config, nuvem).ao_fechar(limite=1.0)
    assert nuvem.sincronizacoes == []


def test_o_fim_da_sincronizacao_roda_na_thread_da_tela(app, config):
    """O registro de "sincronizou às…" mexe no config. Se o retorno da tarefa
    rodasse na thread de trabalho, mexeria fora da tela."""
    config.set(agenda.MODO, agenda.NUVEM)
    controle = controle_com(config, NuvemFalsa())
    threads = []
    original = config.set
    config.set = lambda chave, valor: (threads.append(QThread.currentThread()), original(chave, valor))
    controle.sincronizar(manual=True)
    esperar(controle)
    assert threads and all(t is app.thread() for t in threads)


def test_baixar_tudo_vai_para_uma_pasta_nova_com_a_data(app, config, tmp_path):
    config.set(agenda.MODO, agenda.NUVEM)
    agora = datetime(2026, 11, 30, 14, 0, 0)

    class ComArquivos(NuvemFalsa):
        def baixar_tudo(self, destino):
            destino.mkdir(parents=True)
            (destino / "a.txt").write_text("x")
            return Conta(CONECTADA, email="gamox@exemplo.com"), ["marcador/a.txt"]

    controle = controle_com(config, ComArquivos(), agora=lambda: agora)
    recebidos = []
    controle.baixou_tudo.connect(lambda pasta, gravados: recebidos.append((pasta, gravados)))
    (tmp_path / "Streamer Sidekick (nuvem) 2026-11-30").mkdir()  # já baixou hoje uma vez

    assert controle.baixar_tudo(tmp_path) is True
    esperar(controle)
    pasta, gravados = recebidos[0]
    assert pasta.name == "Streamer Sidekick (nuvem) 2026-11-30 (2)", "não pode misturar com a cópia anterior"
    assert gravados == ["marcador/a.txt"]
    assert controle.faltam() == timedelta(0), "baixar tudo não mexe na espera do botão"
