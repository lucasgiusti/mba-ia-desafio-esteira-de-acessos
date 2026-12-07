"""API da esteira de acessos da Nimbus (contrato do enunciado), em http://localhost:8000."""

from dotenv import load_dotenv

load_dotenv()

import asyncio  # noqa: E402
import logging  # noqa: E402
import uuid  # noqa: E402
from typing import Any  # noqa: E402

from fastapi import FastAPI  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from google.adk.apps import App  # noqa: E402
from google.adk.runners import Runner  # noqa: E402
from google.adk.sessions import Session  # noqa: E402
from google.adk.sessions.sqlite_session_service import SqliteSessionService  # noqa: E402
from google.genai import types  # noqa: E402
from fastapi import Body  # noqa: E402
from pydantic import BaseModel, Field, ValidationError  # noqa: E402

from app import trilha  # noqa: E402
from app.workflow import esteira  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("esteira.api")

NOME_APP = "esteira_de_acessos"
USUARIO = "rh"
PEDIR_ENTRADA = trilha.PEDIR_ENTRADA

trilha.PASTA_VAR.mkdir(exist_ok=True)
sessoes = SqliteSessionService(str(trilha.PASTA_VAR / "sessoes.db"))
runner = Runner(
    app=App(name=NOME_APP, root_agent=esteira, plugins=[trilha.TrilhaPlugin()]),
    session_service=sessoes,
)
# Um pedido executa por vez: duas respostas à mesma pendência nunca retomam o workflow juntas.
execucao = asyncio.Lock()

app = FastAPI(title="Esteira de acessos da Nimbus")


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaPendencia(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


def _erro(status: int, mensagem: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"erro": mensagem})


async def _sessao(pedido_id: str) -> Session | None:
    return await sessoes.get_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)


def _pendencia(sessao: Session) -> dict[str, Any] | None:
    """A pergunta ou aprovação (RequestInput) do workflow que ainda não teve resposta."""
    abertas: dict[str, dict[str, Any]] = {}
    for evento in sessao.events:
        for chamada in evento.get_function_calls():
            if chamada.name == PEDIR_ENTRADA:
                abertas[chamada.id] = chamada.args or {}
        for resposta in evento.get_function_responses():
            if resposta.name == PEDIR_ENTRADA:
                abertas.pop(resposta.id, None)
    if not abertas:
        return None
    pendencia_id, argumentos = list(abertas.items())[-1]
    payload = argumentos.get("payload") or {}
    pendencia = {"id": pendencia_id, "tipo": payload.get("tipo"), "mensagem": argumentos.get("message")}
    if payload.get("tipo") == "aprovacao":
        pendencia["gestor"] = payload["gestor"]
        pendencia["acessos_sensiveis"] = payload["acessos_sensiveis"]
    return pendencia


def _objeto(sessao: Session) -> dict[str, Any]:
    estado = sessao.state
    pendencia = _pendencia(sessao)
    if pendencia:
        situacao = "aguardando_resposta"
    elif estado.get("situacao") == "concluido":
        situacao = "concluido"
    else:
        situacao = "falhou"
    criados = [a for chave in ("email", "github", "chat", "nuvem", "sensiveis") for a in estado.get(f"criados_{chave}", [])]
    revogados = [a for chave in ("email", "github", "chat", "nuvem") for a in estado.get(f"revogados_{chave}", [])]
    return {
        "pedido_id": sessao.id,
        "situacao": situacao,
        "pendencia": pendencia,
        "pedido": estado.get("pedido"),
        "acessos": {"criados": criados, "revogados": revogados},
    }


async def _executar(pedido_id: str, mensagem: types.Content) -> dict[str, Any]:
    """Roda o workflow até ele concluir ou parar esperando uma resposta humana."""
    try:
        async for _ in runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
            pass
    except Exception as erro:  # o pedido fica como falhou; a causa vai para a trilha e o log
        logger.exception("pedido %s falhou", pedido_id)
        trilha.registrar(pedido_id, "pedido_falhou", {"erro": repr(erro)})
    return _objeto(await _sessao(pedido_id))


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    pedido_id = uuid.uuid4().hex
    async with execucao:
        await sessoes.create_session(app_name=NOME_APP, user_id=USUARIO, session_id=pedido_id)
        mensagem = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
        return await _executar(pedido_id, mensagem)


@app.post("/pedidos/{pedido_id}/respostas", response_model=None)
async def responder(pedido_id: str, bruto: Any = Body(...)) -> dict[str, Any] | JSONResponse:
    async with execucao:
        sessao = await _sessao(pedido_id)
        if sessao is None:
            return _erro(404, "pedido não encontrado")
        try:
            corpo = RespostaPendencia.model_validate(bruto)
        except ValidationError:
            return _erro(422, 'o corpo é {"pendencia_id": "...", "resposta": {...}}')
        pendencia = _pendencia(sessao)
        if pendencia is None or pendencia["id"] != corpo.pendencia_id:
            return _erro(409, "não existe pendência com esse id nesse pedido")
        if pendencia["tipo"] == "aprovacao":
            if not isinstance(corpo.resposta.get("aprovado"), bool):
                return _erro(422, 'a resposta de uma aprovação é {"aprovado": true} ou {"aprovado": false}')
            resposta = {"aprovado": corpo.resposta["aprovado"]}
        else:
            texto = corpo.resposta.get("texto")
            if not isinstance(texto, str) or not texto.strip():
                return _erro(422, 'a resposta ao RH é {"texto": "..."}')
            resposta = {"texto": texto}
        mensagem = types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        id=pendencia["id"], name=PEDIR_ENTRADA, response=resposta
                    )
                )
            ],
        )
        return await _executar(pedido_id, mensagem)


@app.get("/pedidos/{pedido_id}", response_model=None)
async def consultar_pedido(pedido_id: str) -> dict[str, Any] | JSONResponse:
    sessao = await _sessao(pedido_id)
    if sessao is None:
        return _erro(404, "pedido não encontrado")
    return _objeto(sessao)


@app.get("/pedidos/{pedido_id}/trilha", response_model=None)
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]] | JSONResponse:
    if await _sessao(pedido_id) is None:
        return _erro(404, "pedido não encontrado")
    return trilha.listar(pedido_id)
