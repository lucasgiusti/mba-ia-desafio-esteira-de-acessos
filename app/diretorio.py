"""Cliente do diretório da Nimbus, consultado exclusivamente pelo servidor MCP."""

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL_DIRETORIO = "http://localhost:8765/mcp"


async def consultar(ferramenta: str, **argumentos: Any) -> dict[str, Any]:
    """Chama uma ferramenta do servidor MCP do diretório e devolve o resultado estruturado."""
    async with streamablehttp_client(URL_DIRETORIO) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            resultado = await sessao.call_tool(ferramenta, argumentos)
    if resultado.isError:
        raise RuntimeError(f"diretório recusou {ferramenta}: {resultado.content}")
    if resultado.structuredContent is not None:
        return resultado.structuredContent
    return json.loads(resultado.content[0].text)


async def listar_times() -> list[dict[str, Any]]:
    return (await consultar("listar_times"))["times"]


async def consultar_time(nome_ou_id: str) -> dict[str, Any]:
    return await consultar("consultar_time", nome_ou_id=nome_ou_id)


async def listar_cargos() -> dict[str, Any]:
    return await consultar("listar_cargos")


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any]:
    return await consultar("consultar_colaborador", nome_ou_email=nome_ou_email)
