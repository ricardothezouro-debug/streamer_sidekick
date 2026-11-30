"""A espera de 3 horas do botão "Sincronizar agora"."""
from datetime import datetime, timedelta

from streamer_sidekick.core.cloud import agenda

AGORA = datetime(2026, 11, 30, 14, 0, 0)


def test_nunca_sincronizou_pelo_botao_entao_esta_liberado():
    assert agenda.faltam(None, AGORA) == timedelta(0)
    assert agenda.fracao_passada(None, AGORA) == 1.0


def test_logo_depois_de_sincronizar_faltam_tres_horas():
    assert agenda.faltam(AGORA, AGORA) == timedelta(hours=3)
    assert agenda.fracao_passada(AGORA, AGORA) == 0.0


def test_conta_o_tempo_que_passou():
    ultima = AGORA - timedelta(hours=1, minutes=30)
    assert agenda.faltam(ultima, AGORA) == timedelta(hours=1, minutes=30)
    assert agenda.fracao_passada(ultima, AGORA) == 0.5


def test_depois_de_tres_horas_libera_e_nao_fica_negativo():
    assert agenda.faltam(AGORA - timedelta(hours=5), AGORA) == timedelta(0)


def test_relogio_do_pc_que_voltou_no_tempo_nao_prende_o_botao():
    assert agenda.faltam(AGORA + timedelta(hours=2), AGORA) == timedelta(0)


def test_relogio_formata_sem_dias():
    assert agenda.relogio(timedelta(hours=3)) == "3:00:00"
    assert agenda.relogio(timedelta(hours=2, minutes=59, seconds=58)) == "2:59:58"
    assert agenda.relogio(timedelta(seconds=-4)) == "0:00:00"


def test_data_estragada_no_config_vale_como_nunca():
    assert agenda.ler_data("ontem") is None
    assert agenda.ler_data("") is None
    assert agenda.ler_data(AGORA.isoformat()) == AGORA


def test_quando_curto_para_o_rodape():
    assert agenda.quando(None, AGORA) == "nunca"
    assert agenda.quando(AGORA.replace(hour=9, minute=5), AGORA) == "às 09:05"
    assert agenda.quando(AGORA - timedelta(days=1), AGORA) == "ontem às 14:00"
    assert agenda.quando(AGORA - timedelta(days=9), AGORA) == "21/11"
