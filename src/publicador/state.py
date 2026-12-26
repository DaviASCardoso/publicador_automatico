"""Estado mínimo: quais horários de publicação já foram atendidos hoje.

Existe só para não publicar duas vezes no mesmo horário mesmo que o tick de 1
minuto encontre esse horário mais de uma vez (por exemplo, se a primeira
tentativa falhou e o horário atual segue igual ou maior que o configurado).
O estado de dias anteriores é descartado assim que a data muda, menos a lista
de horários conhecidos: é ela que diferencia "o serviço estava fora do ar no
horário" (posta atrasado) de "o horário acabou de ser criado e já tinha
passado" (só vale a partir do dia seguinte).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path


def _carregar(state_path: Path, hoje: date) -> dict:
    try:
        dados = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"data": hoje.isoformat(), "horarios_publicados": []}
    if dados.get("data") != hoje.isoformat():
        novo = {"data": hoje.isoformat(), "horarios_publicados": []}
        if "horarios_conhecidos" in dados:
            novo["horarios_conhecidos"] = dados["horarios_conhecidos"]
        return novo
    return dados


def ja_publicou_neste_horario(state_path: Path, hoje: date, horario: str) -> bool:
    dados = _carregar(state_path, hoje)
    return horario in dados.get("horarios_publicados", [])


def _gravar(state_path: Path, dados: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(dados), encoding="utf-8")


def registrar_horarios(
    state_path: Path, hoje: date, horarios: list[str], visto_ate: str
) -> list[str]:
    """Atualiza os horários conhecidos e devolve os que acabaram de aparecer
    já vencidos (anteriores a `visto_ate`), que ficam pulados só por hoje.

    `visto_ate` é a última hora em que o config foi lido sem eles. Sem lista
    anterior (primeira execução), todos contam como já conhecidos."""
    dados = _carregar(state_path, hoje)
    conhecidos = dados.get("horarios_conhecidos")
    if conhecidos is not None and set(conhecidos) == set(horarios):
        return []
    pulados = []
    if conhecidos is not None:
        atendidos = dados.get("horarios_publicados", [])
        pulados = sorted(
            h
            for h in horarios
            if h not in conhecidos and h not in atendidos and h < visto_ate
        )
    dados["horarios_conhecidos"] = sorted(horarios)
    dados["horarios_pulados"] = sorted({*dados.get("horarios_pulados", []), *pulados})
    _gravar(state_path, dados)
    return pulados


def pulado_hoje(state_path: Path, hoje: date, horario: str) -> bool:
    return horario in _carregar(state_path, hoje).get("horarios_pulados", [])


def marcar_publicado(state_path: Path, hoje: date, horario: str) -> None:
    dados = _carregar(state_path, hoje)
    horarios = dados.setdefault("horarios_publicados", [])
    if horario not in horarios:
        horarios.append(horario)
    _gravar(state_path, dados)
