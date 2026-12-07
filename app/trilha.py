"""Trilha de auditoria por pedido: gravada em SQLite e alimentada por um plugin do ADK."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

PASTA_VAR = Path(__file__).resolve().parent.parent / "var"
CAMINHO_TRILHA = PASTA_VAR / "trilha.db"
PEDIR_ENTRADA = "adk_request_input"


def _conectar() -> sqlite3.Connection:
    PASTA_VAR.mkdir(exist_ok=True)
    conexao = sqlite3.connect(CAMINHO_TRILHA)
    conexao.execute(
        "CREATE TABLE IF NOT EXISTS trilha ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " pedido_id TEXT NOT NULL,"
        " horario TEXT NOT NULL,"
        " etapa TEXT NOT NULL,"
        " detalhe TEXT NOT NULL)"
    )
    return conexao


def registrar(pedido_id: str, etapa: str, detalhe: Any) -> None:
    horario = datetime.now().astimezone().isoformat(timespec="milliseconds")
    with _conectar() as conexao:
        conexao.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, horario, etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
        )


def listar(pedido_id: str) -> list[dict[str, Any]]:
    with _conectar() as conexao:
        linhas = conexao.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        ).fetchall()
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]


# Etapa da trilha para a saída de cada nó do workflow.
ETAPAS_POR_NO = {
    "conferir_pedido": "pedido_estruturado",
    "calcular_acessos": "acessos_calculados_pela_politica",
    "provisionar_email": "acessos_criados",
    "provisionar_github": "acessos_criados",
    "provisionar_chat": "acessos_criados",
    "provisionar_nuvem": "acessos_criados",
    "provisionar_sensiveis": "acessos_sensiveis",
    "revogar_email": "acessos_revogados",
    "revogar_github": "acessos_revogados",
    "revogar_chat": "acessos_revogados",
    "revogar_nuvem": "acessos_revogados",
    "concluir_admissao": "pedido_concluido",
    "concluir_desligamento": "pedido_concluido",
}


def _nome_do_no(evento: Event) -> str:
    caminho = evento.node_info.path or ""
    return caminho.rsplit("/", 1)[-1].split("@", 1)[0]


class TrilhaPlugin(BasePlugin):
    """Registra na trilha o que entra pela API e o que os nós do workflow produzem.

    A saída do agente extrator não chega aqui como saída de nó; por isso o pedido
    estruturado é registrado a partir da saída de `conferir_pedido`, o nó de código
    que recebe a extração e a confere no diretório.
    """

    def __init__(self) -> None:
        super().__init__(name="trilha_de_auditoria")

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.text:
                registrar(pedido_id, "pedido_recebido", {"texto": parte.text})
            resposta = parte.function_response
            if resposta and resposta.name == PEDIR_ENTRADA:
                conteudo = resposta.response or {}
                etapa = "decisao_do_gestor" if "aprovado" in conteudo else "resposta_do_rh"
                registrar(pedido_id, etapa, {"pendencia_id": resposta.id, "resposta": conteudo})
        return None

    async def on_event_callback(
        self, *, invocation_context: InvocationContext, event: Event
    ) -> Event | None:
        pedido_id = invocation_context.session.id
        no = _nome_do_no(event)
        for chamada in event.get_function_calls():
            if chamada.name == PEDIR_ENTRADA:
                argumentos = chamada.args or {}
                payload = argumentos.get("payload") or {}
                etapa = "aprovacao_solicitada" if payload.get("tipo") == "aprovacao" else "pergunta_ao_rh"
                registrar(
                    pedido_id,
                    etapa,
                    {"pendencia_id": chamada.id, "mensagem": argumentos.get("message"), **payload},
                )
        if event.error_code:
            registrar(
                pedido_id,
                "falha_no_no",
                {"no": no, "erro": event.error_code, "mensagem": event.error_message},
            )
        elif event.output is not None and no in ETAPAS_POR_NO:
            registrar(pedido_id, ETAPAS_POR_NO[no], {"no": no, "saida": event.output})
        return None
