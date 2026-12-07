"""Agente que lê o pedido do RH em texto livre e devolve o pedido estruturado."""

import os
from typing import Literal

from google.adk import Agent
from google.adk.models import Gemini
from google.genai import types
from pydantic import BaseModel, Field

MODELO_PADRAO = "gemini-3.1-flash-lite"


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = Field(
        default=None, description="admissao ou desligamento; null se o texto não deixa claro"
    )
    pessoa: str | None = Field(
        default=None, description="nome da pessoa como escrito no texto; null se não foi informado"
    )
    time: str | None = Field(
        default=None,
        description=(
            "na admissão, o id do time do catálogo; se o texto cita um time fora do catálogo,"
            " o nome exatamente como escrito; null se não foi informado"
        ),
    )
    cargo: str | None = Field(
        default=None,
        description=(
            "na admissão, o id do cargo do catálogo; se o texto cita um cargo fora do catálogo,"
            " o cargo exatamente como escrito; null se não foi informado"
        ),
    )
    nivel: str | None = Field(
        default=None,
        description=(
            "na admissão, o nível do catálogo; se o texto cita um nível fora do catálogo,"
            " o nível exatamente como escrito; null se não foi informado"
        ),
    )


INSTRUCAO = """Você lê pedidos do RH da Nimbus, escritos em português, e extrai os dados do pedido.

Catálogo do diretório da empresa (consultado agora no servidor MCP):
{catalogo}

Regras:
- tipo: "admissao" para entrada de alguém na empresa; "desligamento" para saída.
- pessoa: o nome da pessoa como aparece no texto.
- time, cargo e nivel só se preenchem na admissão. No desligamento, devolva null nos três.
- Use o id do catálogo quando o texto se refere claramente a um item dele, mesmo com outra
  grafia, gênero ou acento (por exemplo "engenheira de software plena" é o cargo
  engenheiro-de-software e o nível pleno; "sênior" é senior; "júnior" é junior).
- Se o texto cita um time, cargo ou nível que não corresponde a nenhum item do catálogo,
  copie o que foi escrito, sem trocar por um item parecido do catálogo.
- Se um dado não aparece no texto, devolva null. Nunca deduza nem invente um valor.
- O texto pode trazer perguntas feitas ao RH e as respostas dele. Considere tudo; quando
  uma resposta corrige um dado anterior, vale a resposta mais recente.
"""

extrator = Agent(
    name="extrator_de_pedido",
    # Repete a chamada ao Gemini em erro transitório (429, 5xx) antes de desistir.
    model=Gemini(
        model=os.environ.get("GEMINI_MODEL") or MODELO_PADRAO,
        retry_options=types.HttpRetryOptions(attempts=6, initial_delay=2, max_delay=30),
    ),
    description="Transforma o texto livre do RH em um pedido estruturado.",
    instruction=INSTRUCAO,
    output_schema=PedidoExtraido,
    generate_content_config=types.GenerateContentConfig(temperature=0),
)
