"""Política de acessos da Nimbus, aplicada em código a partir de dados/politica.json."""

import json
from pathlib import Path
from typing import Any

CAMINHO_POLITICA = Path(__file__).resolve().parent.parent / "dados" / "politica.json"

# Categorias de acesso da política e o sistema que atende cada uma.
CATEGORIAS = {"times_github": "github", "canais": "chat", "papeis_nuvem": "nuvem"}


def carregar() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def acessos_da_admissao(time: str, nivel: str) -> dict[str, Any]:
    """Soma os blocos todos, por_time[time] e por_nivel[nivel] e separa os sensíveis.

    Devolve {"email": bool, "comuns": {categoria: [...]}, "sensiveis": {categoria: [...]}}.
    """
    politica = carregar()
    blocos = (politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel])
    marcados = politica.get("sensiveis", {})
    comuns: dict[str, list[str]] = {}
    sensiveis: dict[str, list[str]] = {}
    for categoria in CATEGORIAS:
        itens = _sem_repetir([item for bloco in blocos for item in bloco.get(categoria, [])])
        comuns[categoria] = [i for i in itens if i not in marcados.get(categoria, [])]
        sensiveis[categoria] = [i for i in itens if i in marcados.get(categoria, [])]
    return {
        "email": any(bloco.get("email", False) for bloco in blocos),
        "comuns": comuns,
        "sensiveis": sensiveis,
    }


def alvos_do_desligamento() -> dict[str, list[str]]:
    """Todos os times do GitHub e canais que aparecem em qualquer bloco da política."""
    politica = carregar()
    blocos = [
        politica.get("todos", {}),
        *politica.get("por_time", {}).values(),
        *politica.get("por_nivel", {}).values(),
        politica.get("sensiveis", {}),
    ]
    return {
        categoria: _sem_repetir([item for bloco in blocos for item in bloco.get(categoria, [])])
        for categoria in ("times_github", "canais")
    }
