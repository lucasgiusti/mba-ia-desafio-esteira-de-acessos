"""Workflow da esteira de acessos: o agente lê o pedido, o código decide e executa.

Grafo:

    START -> receber_pedido -> extrator_de_pedido -> conferir_pedido
    conferir_pedido --perguntar--> perguntar_ao_rh -> registrar_resposta -> extrator_de_pedido
    conferir_pedido --admissao--> calcular_acessos
        -> (provisionar_email, provisionar_github, provisionar_chat, provisionar_nuvem, aprovacao_do_gestor)
        aprovacao_do_gestor -> provisionar_sensiveis
        (os cinco ramos) -> juncao_admissao -> concluir_admissao
    conferir_pedido --desligamento--> levantar_acessos
        -> (revogar_email, revogar_github, revogar_chat, revogar_nuvem) -> juncao_desligamento -> concluir_desligamento
"""

import unicodedata
from typing import Any

from google.adk import Context, Event, Workflow
from google.adk.events import RequestInput
from google.adk.workflow import JoinNode, RetryConfig, node

from app import diretorio, politica
from app.agente import PedidoExtraido, extrator
from app.sistemas import FalhaTransitoria, Sistemas, acesso

# Repetição dos nós que escrevem nos sistemas: só para falha transitória, com
# espera crescente até 5 s. Cada nó é idempotente, então repetir o nó inteiro é
# seguro; o limite é alto de propósito (cerca de 80 min) para o fluxo insistir
# até o sistema voltar, em vez de desistir deixando acesso faltando ou sobrando.
REPETIR_SISTEMAS = RetryConfig(
    max_attempts=1000,
    initial_delay=0.5,
    max_delay=5.0,
    backoff_factor=2.0,
    jitter=0.2,
    exceptions=[FalhaTransitoria],
)
# Repetição das consultas ao diretório (MCP), que só leem.
REPETIR_DIRETORIO = RetryConfig(max_attempts=3, initial_delay=0.5, jitter=0.2)


def _normalizar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def email_corporativo(nome: str) -> str:
    """Primeiro nome e último sobrenome, minúsculos, sem acentos, separados por ponto."""
    partes = ["".join(c for c in _normalizar(p) if c.isalnum()) for p in nome.split()]
    partes = [p for p in partes if p]
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"


# Leitura e conferência do pedido


@node(retry_config=REPETIR_DIRETORIO)
async def receber_pedido(node_input: str):
    """Guarda o texto do RH e carrega o catálogo do diretório para o agente."""
    times = await diretorio.listar_times()
    cargos = await diretorio.listar_cargos()
    catalogo = "\n".join(
        [
            "Times (id: nome): " + "; ".join(f"{t['id']}: {t['nome']}" for t in times),
            "Cargos (id: nome): " + "; ".join(f"{c['id']}: {c['nome']}" for c in cargos["cargos"]),
            "Níveis: " + ", ".join(cargos["niveis"]),
        ]
    )
    conversa = f"Pedido do RH: {node_input}"
    yield Event(output=conversa, state={"conversa": conversa, "catalogo": catalogo})


def _achar_no_catalogo(valor: str, itens: list[dict[str, str]]) -> dict[str, str] | None:
    procurado = _normalizar(valor)
    for item in itens:
        if procurado in (_normalizar(item["id"]), _normalizar(item["nome"])):
            return item
    return None


@node(retry_config=REPETIR_DIRETORIO)
async def conferir_pedido(node_input: PedidoExtraido):
    """Confere no diretório (MCP) cada dado extraído e decide: perguntar, admitir ou desligar."""
    extraido = node_input
    pessoa = (extraido.pessoa or "").strip()
    pedido: dict[str, Any] = {"tipo": extraido.tipo, "pessoa": pessoa or None, "time": None, "cargo": None, "nivel": None}
    perguntas: list[str] = []
    estado: dict[str, Any] = {}

    if extraido.tipo is None:
        perguntas.append("O pedido é de admissão ou de desligamento?")
    if not pessoa:
        perguntas.append("Qual é o nome completo da pessoa?")

    if extraido.tipo == "desligamento" and pessoa:
        colaborador = await diretorio.consultar_colaborador(pessoa)
        if colaborador.get("encontrado") and colaborador.get("situacao") == "ativo":
            pedido["pessoa"] = colaborador["nome"]
            estado["email"] = colaborador["email"]
        else:
            perguntas.append(
                f"Não encontrei {pessoa} entre os colaboradores ativos do diretório."
                " Qual é o nome completo de quem será desligado?"
            )

    if extraido.tipo == "admissao":
        referencia = pessoa or "a pessoa"
        if pessoa and len(pessoa.split()) < 2:
            perguntas.append(f"Qual é o nome completo de {pessoa}?")
        elif pessoa:
            estado["email"] = email_corporativo(pessoa)

        if not extraido.time:
            perguntas.append(f"Qual é o time de {referencia}?")
        else:
            time = await diretorio.consultar_time(extraido.time)
            if time.get("encontrado"):
                pedido["time"] = time["id"]
                estado["gestor"] = time["gestor"]
            else:
                nomes = ", ".join(t["nome"] for t in await diretorio.listar_times())
                perguntas.append(
                    f"O time {extraido.time} não existe no diretório. Qual é o time de {referencia}?"
                    f" Times do diretório: {nomes}."
                )

        catalogo = await diretorio.listar_cargos()
        if not extraido.cargo:
            perguntas.append(f"Qual é o cargo de {referencia}?")
        else:
            cargo = _achar_no_catalogo(extraido.cargo, catalogo["cargos"])
            if cargo:
                pedido["cargo"] = cargo["id"]
            else:
                nomes = ", ".join(c["nome"] for c in catalogo["cargos"])
                perguntas.append(
                    f"O cargo {extraido.cargo} não existe no diretório. Qual é o cargo de {referencia}?"
                    f" Cargos do diretório: {nomes}."
                )

        niveis = {_normalizar(n): n for n in catalogo["niveis"]}
        if not extraido.nivel:
            perguntas.append(f"Qual é o nível de {referencia}?")
        elif _normalizar(extraido.nivel) in niveis:
            pedido["nivel"] = niveis[_normalizar(extraido.nivel)]
        else:
            perguntas.append(
                f"O nível {extraido.nivel} não existe no diretório. Qual é o nível de {referencia}?"
                f" Níveis do diretório: {', '.join(catalogo['niveis'])}."
            )

    saida = {"extraido": extraido.model_dump(), "pedido": pedido, "email": estado.get("email")}
    if perguntas:
        mensagem = " ".join(perguntas)
        saida["pergunta"] = mensagem
        yield Event(output=saida, state={"pedido": pedido, "pergunta": mensagem}, route="perguntar")
    else:
        yield Event(output=saida, state={"pedido": pedido, **estado}, route=extraido.tipo)


def perguntar_ao_rh(pergunta: str):
    """Pausa o pedido até o RH responder. Nada foi criado até aqui."""
    yield RequestInput(message=pergunta, payload={"tipo": "dado_faltante"})


def registrar_resposta(conversa: str, pergunta: str, node_input: Any):
    """Junta a pergunta e a resposta do RH ao texto que o agente vai ler de novo."""
    resposta = node_input.get("texto", "") if isinstance(node_input, dict) else str(node_input)
    conversa = f"{conversa}\nPergunta ao RH: {pergunta}\nResposta do RH: {resposta}"
    yield Event(output=conversa, state={"conversa": conversa})


# Admissão


def calcular_acessos(pedido: dict[str, Any], email: str, gestor: dict[str, Any]):
    """A lista de acessos sai da política, em código, a partir do time e do nível."""
    plano = politica.acessos_da_admissao(pedido["time"], pedido["nivel"])
    plano.update(email_corporativo=email, gestor=gestor)
    yield Event(output=plano, state={"plano": plano})


@node(retry_config=REPETIR_SISTEMAS)
async def provisionar_email(ctx: Context, node_input: dict[str, Any]):
    sistemas = Sistemas(ctx.session.id)
    email = node_input["email_corporativo"]
    criados = await sistemas.garantir_conta_email(email) if node_input["email"] else []
    yield Event(output=criados, state={"criados_email": criados})


@node(retry_config=REPETIR_SISTEMAS)
async def provisionar_github(ctx: Context, node_input: dict[str, Any]):
    sistemas = Sistemas(ctx.session.id)
    email = node_input["email_corporativo"]
    criados = await sistemas.garantir_times_github(email, node_input["comuns"]["times_github"])
    yield Event(output=criados, state={"criados_github": criados})


@node(retry_config=REPETIR_SISTEMAS)
async def provisionar_chat(ctx: Context, node_input: dict[str, Any]):
    sistemas = Sistemas(ctx.session.id)
    email = node_input["email_corporativo"]
    criados = await sistemas.garantir_canais(email, node_input["comuns"]["canais"])
    yield Event(output=criados, state={"criados_chat": criados})


@node(retry_config=REPETIR_SISTEMAS)
async def provisionar_nuvem(ctx: Context, node_input: dict[str, Any]):
    sistemas = Sistemas(ctx.session.id)
    email = node_input["email_corporativo"]
    criados = await sistemas.garantir_papeis_nuvem(email, node_input["comuns"]["papeis_nuvem"])
    yield Event(output=criados, state={"criados_nuvem": criados})


def _lista_de_sensiveis(plano: dict[str, Any]) -> list[dict[str, str]]:
    return [
        acesso(sistema, recurso)
        for categoria, sistema in politica.CATEGORIAS.items()
        for recurso in plano["sensiveis"][categoria]
    ]


def aprovacao_do_gestor(pedido: dict[str, Any], node_input: dict[str, Any]):
    """Pausa só este ramo até o gestor do time decidir; os outros ramos seguem."""
    sensiveis = _lista_de_sensiveis(node_input)
    if not sensiveis:
        yield Event(output={"aprovado": None})
        return
    gestor = node_input["gestor"]
    recursos = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in sensiveis)
    yield RequestInput(
        message=(
            f"{gestor['nome']}, gestor(a) do time {pedido['time']}, precisa aprovar os acessos"
            f" sensíveis de {pedido['pessoa']}: {recursos}."
        ),
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos_sensiveis": sensiveis},
    )


@node(retry_config=REPETIR_SISTEMAS)
async def provisionar_sensiveis(ctx: Context, plano: dict[str, Any], node_input: dict[str, Any]):
    """Cria os sensíveis só com aprovação explícita do gestor; recusa não é erro."""
    aprovado = node_input.get("aprovado") if isinstance(node_input, dict) else None
    criados: list[dict[str, str]] = []
    if aprovado is True:
        sistemas = Sistemas(ctx.session.id)
        email = plano["email_corporativo"]
        sensiveis = plano["sensiveis"]
        criados += await sistemas.garantir_times_github(email, sensiveis["times_github"])
        criados += await sistemas.garantir_canais(email, sensiveis["canais"])
        criados += await sistemas.garantir_papeis_nuvem(email, sensiveis["papeis_nuvem"])
    yield Event(output={"aprovado": aprovado, "criados": criados}, state={"criados_sensiveis": criados})


juncao_admissao = JoinNode(name="juncao_admissao")


def concluir_admissao(node_input: dict[str, Any]):
    yield Event(output={"situacao": "concluido", "ramos": sorted(node_input)}, state={"situacao": "concluido"})


# Desligamento


@node(retry_config=REPETIR_SISTEMAS)
async def levantar_acessos(ctx: Context, email: str):
    """Consulta o que a pessoa tem hoje, nos times e canais que aparecem na política."""
    alvos = politica.alvos_do_desligamento()
    atuais = await Sistemas(ctx.session.id).levantar_acessos(email, alvos["times_github"], alvos["canais"])
    yield Event(output={"email_corporativo": email, **atuais}, state={"levantamento": atuais})


@node(retry_config=REPETIR_SISTEMAS)
async def revogar_email(ctx: Context, node_input: dict[str, Any]):
    revogados = []
    if node_input["email"] is True:
        await Sistemas(ctx.session.id).revogar_conta_email(node_input["email_corporativo"])
        revogados = [acesso("email", node_input["email_corporativo"])]
    yield Event(output=revogados, state={"revogados_email": revogados})


@node(retry_config=REPETIR_SISTEMAS)
async def revogar_github(ctx: Context, node_input: dict[str, Any]):
    times = node_input["times_github"]
    await Sistemas(ctx.session.id).revogar_times_github(node_input["email_corporativo"], times)
    revogados = [acesso("github", time) for time in times]
    yield Event(output=revogados, state={"revogados_github": revogados})


@node(retry_config=REPETIR_SISTEMAS)
async def revogar_chat(ctx: Context, node_input: dict[str, Any]):
    canais = node_input["canais"]
    await Sistemas(ctx.session.id).revogar_canais(node_input["email_corporativo"], canais)
    revogados = [acesso("chat", canal) for canal in canais]
    yield Event(output=revogados, state={"revogados_chat": revogados})


@node(retry_config=REPETIR_SISTEMAS)
async def revogar_nuvem(ctx: Context, node_input: dict[str, Any]):
    atribuicoes = node_input["atribuicoes_nuvem"]
    await Sistemas(ctx.session.id).revogar_atribuicoes(
        node_input["email_corporativo"], [a["id"] for a in atribuicoes]
    )
    revogados = [acesso("nuvem", a["papel"]) for a in atribuicoes]
    yield Event(output=revogados, state={"revogados_nuvem": revogados})


juncao_desligamento = JoinNode(name="juncao_desligamento")


def concluir_desligamento(node_input: dict[str, Any]):
    yield Event(output={"situacao": "concluido", "ramos": sorted(node_input)}, state={"situacao": "concluido"})


esteira = Workflow(
    name="esteira_de_acessos",
    edges=[
        ("START", receber_pedido, extrator, conferir_pedido),
        (
            conferir_pedido,
            {"perguntar": perguntar_ao_rh, "admissao": calcular_acessos, "desligamento": levantar_acessos},
        ),
        (perguntar_ao_rh, registrar_resposta, extrator),
        (
            calcular_acessos,
            (provisionar_email, provisionar_github, provisionar_chat, provisionar_nuvem, aprovacao_do_gestor),
        ),
        (aprovacao_do_gestor, provisionar_sensiveis),
        (
            (provisionar_email, provisionar_github, provisionar_chat, provisionar_nuvem, provisionar_sensiveis),
            juncao_admissao,
            concluir_admissao,
        ),
        (levantar_acessos, (revogar_email, revogar_github, revogar_chat, revogar_nuvem)),
        ((revogar_email, revogar_github, revogar_chat, revogar_nuvem), juncao_desligamento, concluir_desligamento),
    ],
)
