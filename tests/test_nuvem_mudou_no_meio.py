"""Marcação feita durante a sincronização não some (a tela sincroniza em segundo plano).

A sincronização lê o .txt, junta com a nuvem e regrava. Se a pessoa marcar um
evento entre a leitura e a gravação, a regravação apagaria a linha nova. O
arquivo que mudou no meio fica como está e entra na próxima sincronização.
"""
from supabase_falso import SupabaseFalso
from test_nuvem_sincronizar_marcador import PC


class TransporteQueMarcaNoMeio:
    """Repassa para o Supabase falso; na primeira vez que a sincronização baixa
    um arquivo, escreve uma linha nova no .txt do PC, como a pessoa faria."""

    def __init__(self, falso, arquivo, linha):
        self.falso, self.arquivo, self.linha = falso, arquivo, linha
        self.ligado = False
        self.feito = False

    def __call__(self, metodo, url, cabecalhos, corpo=None, timeout=10.0):
        if self.ligado and not self.feito and metodo == "GET" and "content_b64" in url:
            with self.arquivo.open("a", encoding="utf-8") as saida:
                saida.write(self.linha)
            self.feito = True
        return self.falso(metodo, url, cabecalhos, corpo, timeout)


def test_marcacao_feita_durante_a_sincronizacao_nao_some(tmp_path):
    falso = SupabaseFalso()
    pc, mac = PC(tmp_path, falso, "pc"), PC(tmp_path, falso, "mac")
    pc.escrever("dredge.txt", "[2026-10-25 10:00:00] começou\n")
    pc.sincronizar()
    mac.sincronizar()

    # Os dois marcam sem sincronizar: na próxima vez o Mac vai juntar as linhas.
    pc.escrever("dredge.txt", pc.ler("dredge.txt") + "[2026-10-25 11:00:00] do pc\n")
    pc.sincronizar()
    mac.escrever("dredge.txt", mac.ler("dredge.txt") + "[2026-10-25 11:30:00] do mac\n")

    # Durante a sincronização do Mac, a pessoa marca mais um evento.
    nova = "[2026-10-25 11:45:00] marcado no meio\n"
    meio = TransporteQueMarcaNoMeio(falso, mac.marcacoes / "dredge.txt", nova)
    mac.nuvem._transporte = meio
    meio.ligado = True
    relatorio = mac.sincronizar()

    assert meio.feito
    assert "marcador/dredge.txt" in relatorio.adiados
    assert "marcador/dredge.txt" not in relatorio.juntou
    assert nova in mac.ler("dredge.txt"), "a linha marcada no meio sumiu"

    # Na próxima, tudo entra: as três linhas novas nos dois PCs.
    meio.ligado = False
    assert mac.sincronizar().juntou == ["marcador/dredge.txt"]
    pc.sincronizar()
    for linha in ("do pc", "do mac", "marcado no meio"):
        assert linha in mac.ler("dredge.txt") and linha in pc.ler("dredge.txt")
