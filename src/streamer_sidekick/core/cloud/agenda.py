"""Quando o botão "Sincronizar agora" volta a funcionar (GLOSSARY.md: Sincronização).

Decisão do Ricardo: o botão tem 3 horas de espera, para ninguém ficar
apertando. A espera conta só a partir de uma sincronização pelo botão que deu
certo; se falhou (sem internet, nuvem pausada), o botão continua livre.
As sincronizações automáticas, ao abrir e ao fechar, não mexem na espera.

Python puro, sem Qt: a tela só mostra o que estas funções dizem.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional

ESPERA = timedelta(hours=3)

#: Chaves do config. Ficam só neste PC: as preferências que sobem para a nuvem
#: são uma lista fechada (ADR 0004), e "cloud" não está nela.
MODO = "cloud.mode"                # "nuvem", "local" ou vazio (ainda não escolheu)
AUTOMATICA = "cloud.auto"          # sincronizar ao abrir e ao fechar
ULTIMA_OK = "cloud.last_ok"        # última sincronização que deu certo (qualquer uma)
ULTIMA_MANUAL = "cloud.last_manual_ok"  # última pelo botão que deu certo

NUVEM = "nuvem"
LOCAL = "local"


def ler_data(valor: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(valor)) if valor else None
    except ValueError:
        return None  # valor estragado no config: como se nunca tivesse sincronizado


def faltam(ultima_manual: Optional[datetime], agora: datetime) -> timedelta:
    """Quanto falta para o botão voltar. ``timedelta(0)``: já pode."""
    if ultima_manual is None:
        return timedelta(0)
    if ultima_manual > agora:
        # Relógio do PC voltou no tempo (fuso, ajuste manual): não prende o botão.
        return timedelta(0)
    return max(timedelta(0), ultima_manual + ESPERA - agora)


def fracao_passada(ultima_manual: Optional[datetime], agora: datetime) -> float:
    """De 0 (acabou de sincronizar) a 1 (liberado), para a barra em blocos."""
    restante = faltam(ultima_manual, agora)
    return 1.0 - restante / ESPERA


def relogio(restante: timedelta) -> str:
    """``2:59:58``. Sem dias: a espera nunca passa de 3 horas."""
    segundos = max(0, int(restante.total_seconds()))
    horas, resto = divmod(segundos, 3600)
    minutos, segundos = divmod(resto, 60)
    return f"{horas}:{minutos:02d}:{segundos:02d}"


def quando(momento: Optional[datetime], agora: datetime) -> str:
    """Texto curto para o rodapé: "às 14:32", "ontem às 22:10", "12/11"."""
    if momento is None:
        return "nunca"
    if momento.date() == agora.date():
        return f"às {momento:%H:%M}"
    if (agora.date() - momento.date()).days == 1:
        return f"ontem às {momento:%H:%M}"
    return f"{momento:%d/%m}"
