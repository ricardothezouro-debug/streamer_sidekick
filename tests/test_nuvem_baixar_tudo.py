"""Baixar tudo para uma pasta (PRIVACIDADE.md): uma cópia simples do que está na nuvem."""
import base64

from supabase_falso import SupabaseFalso
from test_nuvem_sincronizar_marcador import EMAIL, PC

from streamer_sidekick.core.cloud import CONECTADA, PRECISA_ENTRAR, Nuvem
from streamer_sidekick.core.cloud.sync import caminho_seguro


def test_baixa_os_arquivos_vivos_como_arquivos_simples(tmp_path):
    falso = SupabaseFalso()
    pc = PC(tmp_path, falso, "pc")
    pc.escrever("dredge.txt", "[2026-10-25 10:00:00] começou\n")
    pc.escrever("zelda.txt", "[2026-10-25 11:00:00] templo\n")
    pc.sincronizar()
    (pc.marcacoes / "zelda.txt").unlink()  # apagado: sobe como exclusão
    pc.sincronizar()

    destino = tmp_path / "minha-copia"
    conta, gravados = pc.nuvem.baixar_tudo(destino)

    assert conta.estado == CONECTADA
    assert "marcador/dredge.txt" in gravados
    assert "marcador/zelda.txt" not in gravados, "arquivo apagado não pode voltar na cópia"
    assert (destino / "marcador" / "dredge.txt").read_text(encoding="utf-8") == "[2026-10-25 10:00:00] começou\n"
    assert (destino / "preferencias" / "geral.json").exists()


def test_nao_mexe_nos_dados_do_app_nem_na_base(tmp_path):
    falso = SupabaseFalso()
    pc = PC(tmp_path, falso, "pc")
    pc.escrever("dredge.txt", "[2026-10-25 10:00:00] começou\n")
    pc.sincronizar()
    base = (pc.dados / "cloud" / "base.json").read_bytes()

    pc.nuvem.baixar_tudo(tmp_path / "copia")

    assert (pc.dados / "cloud" / "base.json").read_bytes() == base
    assert pc.ler("dredge.txt") == "[2026-10-25 10:00:00] começou\n"


def test_caminho_que_sairia_da_pasta_e_ignorado(tmp_path):
    falso = SupabaseFalso()
    pc = PC(tmp_path, falso, "pc")
    usuario = falso._por_email(EMAIL)
    for caminho in ("../fora.txt", "marcador/../../fora.txt", "/etc/fora.txt", "a\\\\b.txt", "C:/fora.txt"):
        falso.arquivos[(usuario.id, caminho)] = {"path": caminho, "deleted": False, "sha256": "", "size": 1,
                                                 "content_b64": base64.b64encode(b"x").decode()}
    destino = tmp_path / "copia"
    _conta, gravados = pc.nuvem.baixar_tudo(destino)
    assert gravados == []
    assert not (tmp_path / "fora.txt").exists()


def test_desconectada_nao_grava_nada(tmp_path):
    falso = SupabaseFalso()
    nuvem = Nuvem(tmp_path / "dados", transporte=falso, url=falso.URL, chave=falso.ANON)
    conta, gravados = nuvem.baixar_tudo(tmp_path / "copia")
    assert conta.estado == PRECISA_ENTRAR and gravados == []
    assert not (tmp_path / "copia").exists()


def test_caminho_seguro():
    assert caminho_seguro("/d", "marcador/a.txt").as_posix() == "/d/marcador/a.txt"
    for ruim in ("", "../x", "a/../../x", "/x", "a\\\\x", "a//x", "./x", "C:/x"):
        assert caminho_seguro("/d", ruim) is None, ruim
